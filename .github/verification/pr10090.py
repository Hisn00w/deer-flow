"""One-off integration test for PR 10090. Synthetic data only."""
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import ToolMessage
from deerflow.agents.middlewares import tool_output_budget_middleware as mw
from deerflow.config.tool_output_config import ToolOutputConfig
from deerflow.storage.backends.local_fs import LocalFsBlobStore

assert os.geteuid() == 0, "must run as real root"
os.umask(0o022)
IMAGE = "enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:1.11.0"
CONTENT = "cross-UID synthetic tool output\n" * 1000
DATA = CONTENT.encode()
ENV = "DEER_FLOW_TOOL_OUTPUT_OWNER_UID"
def command(*args, **kwargs):
    return subprocess.run(args, check=True, timeout=90, **kwargs)

def make_outputs(root):
    storage = root / ".tool-results"
    storage.mkdir(mode=0o755, exist_ok=True)
    os.environ.pop(ENV, None)
    baseline = mw._externalize(CONTENT, tool_name="control", tool_call_id="baseline", outputs_path=str(root), storage_subdir=".tool-results")
    assert baseline is not None
    os.environ[ENV] = "1000"
    with tempfile.TemporaryDirectory() as blob_dir:
        store = LocalFsBlobStore(Path(blob_dir))
        mw.get_blob_store_if_enabled = lambda: store
        runtime = SimpleNamespace(state={"thread_data":{"outputs_path":str(root)}}, context={"thread_id":"thread-1"}, config={})
        req = SimpleNamespace(tool_call={"name":"example","id":"new"}, runtime=runtime)
        middleware = mw.ToolOutputBudgetMiddleware(config=ToolOutputConfig(externalize_min_chars=1000))
        msg = middleware.wrap_tool_call(req, lambda _: ToolMessage(content=CONTENT, name="example", tool_call_id="new"))
        payload = msg.additional_kwargs[mw.TOOL_OUTPUT_BLOB_KEY]
        fixed = payload["virtual_path"]
        # Restore the same recorded blob onto another mounted directory.
        consumer = root / "restored"
        consumer.mkdir(mode=0o755)
        middleware.wrap_model_call(ModelRequest(model=None, messages=[msg], tools=[], state={"thread_data":{"outputs_path":str(consumer)}}), lambda _: [])
        restored = "/mnt/user-data/outputs/restored/" + fixed.split("/outputs/", 1)[1]
        paths = {"disabled": baseline, "new": fixed, "restored": restored}
        for name, virtual in paths.items():
            host = root / virtual.split("/outputs/", 1)[1]
            info = host.stat()
            assert info.st_uid == (0 if name == "disabled" else 1000), (name, info.st_uid)
            assert stat.S_IMODE(info.st_mode) == 0o600, (name, info.st_mode)
            assert host.read_bytes() == DATA
            print(f"{name}: uid={info.st_uid} mode={stat.S_IMODE(info.st_mode):04o}, bytes={info.st_size}", flush=True)
        return paths

def docker_cat(root, paths):
    for name, virtual in paths.items():
        for uid in (1000, 1001):
            result = subprocess.run(["docker", "run", "--rm", "--network", "none", "--user", f"{uid}:{uid}", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "-v", f"{root}:/mnt/user-data/outputs:ro", "alpine:3.20", "cat", virtual], capture_output=True, timeout=60)
            allowed = name != "disabled" and uid == 1000
            assert (result.returncode == 0 and result.stdout == DATA) if allowed else (result.returncode == 1 and result.stdout == b"" and b"Permission denied" in result.stderr), (name, uid, result.returncode, result.stderr)
            print(f"Docker {name}: reader UID {uid}, {'exact bytes' if allowed else 'permission denied'}, exit={result.returncode}", flush=True)

def aio_read(root):
    from deerflow.community.aio_sandbox.aio_sandbox import AioSandbox
    from deerflow.community.aio_sandbox.backend import wait_for_sandbox_ready
    from deerflow.sandbox.read_failure import ReadFailureText
    container = "deerflow-uid-verification"
    command("docker", "run", "--rm", "-d", "--name", container, "--cap-drop=ALL", "--cap-add=CHOWN", "--cap-add=FOWNER", "--cap-add=SETUID", "--cap-add=SETGID", "--cap-add=DAC_OVERRIDE", "--security-opt", "no-new-privileges", "--security-opt", "seccomp=unconfined", "-p", "127.0.0.1::8080", "-v", f"{root}:/mnt/user-data/outputs", IMAGE)
    try:
        addr = command("docker", "port", container, "8080/tcp", capture_output=True, text=True).stdout.strip().splitlines()[0]
        url = f"http://{addr}"
        assert wait_for_sandbox_ready(url, timeout=90), "AIO did not become ready"
        command("docker", "exec", container, "id", "-u", "gem")
        # Start AIO first so its startup cannot repair the baseline control.
        paths = make_outputs(root)
        sandbox = AioSandbox("uid-verification", url, lark_cli_broker=False)
        try:
            for name, path in paths.items():
                result = sandbox.read_file(path)
                if name == "disabled":
                    assert isinstance(result, ReadFailureText), repr(result)[:200]
                else:
                    assert result == CONTENT, repr(result)[:200]
                print(f"AIO read_file {name}: {'denied' if name == 'disabled' else 'exact bytes'}", flush=True)
        finally:
            sandbox.close()
        docker_cat(root, paths)
    finally:
        subprocess.run(["docker","logs","--tail","35",container],timeout=20,check=False)
        subprocess.run(["docker","rm","-f",container],timeout=30,check=False)

with tempfile.TemporaryDirectory(prefix="deerflow-uid-") as directory:
    root = Path(directory)
    root.chmod(0o755)
    if sys.argv[1] == "docker":
        paths = make_outputs(root)
        docker_cat(root, paths)
    elif sys.argv[1] == "aio":
        aio_read(root)
    else:
        raise ValueError(sys.argv[1])
