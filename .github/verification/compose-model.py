"""Deterministic OpenAI-compatible model for the Compose integration test only."""
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROWS = [f"DF_PAYLOAD_ROW_{i:03d}|" + "z" * 70 for i in range(180)]
BEGIN, END = "DF_PAYLOAD_BEGIN", "DF_PAYLOAD_END"
PAYLOAD = "\n".join([BEGIN, *ROWS, END])
COMMAND = "python -c " + __import__("shlex").quote("print('DF_PAYLOAD_BEGIN'); [print(f'DF_PAYLOAD_ROW_{i:03d}|'+'z'*70) for i in range(180)]; print('DF_PAYLOAD_END')")
PATH = re.compile(r"(/mnt/user-data/outputs/\.tool-results/[a-zA-Z0-9_.-]+\.(?:txt|log))")
def text(message):
    content = message.get("content")
    return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)

def answer(req):
    messages = req.get("messages", [])
    cases = [text(m) for m in messages if m.get("role") == "user" and ("DF_COMPOSE_CREATE" in text(m) or "DF_COMPOSE_RESTORE" in text(m))]
    tools = {x.get("function", {}).get("name") for x in req.get("tools", [])}
    if not cases or "read_file" not in tools:
        return {"role":"assistant","content":"Compose fixture conversation"}, "stop"
    phase = "restore" if "DF_COMPOSE_RESTORE" in cases[-1] else "create"
    outputs = {m.get("tool_call_id"):text(m) for m in messages if m.get("role") == "tool"}
    read_id = "df-read-" + phase
    def tool(name, call_id, args):
        print(f"Fixture {phase}: call {name}", flush=True)
        return {"role":"assistant","content":None,"tool_calls":[{"id":call_id,"type":"function","function":{"name":name,"arguments":json.dumps(args)}}]}, "tool_calls"
    if read_id in outputs:
        result = outputs[read_id]
        match = BEGIN in result and END in result and all(row in result for row in ROWS)
        print(f"Fixture {phase}: read complete={match} rows={sum(row in result for row in ROWS)}/{len(ROWS)} chars={len(result)}", flush=True)
        return {"role":"assistant","content":("DF_COMPOSE_" + phase.upper() + "_PASS" if match else "DF_COMPOSE_" + phase.upper() + "_FAIL_READ")}, "stop"
    if "df-bash-create" not in outputs:
        if phase == "restore" or "bash" not in tools:
            return {"role":"assistant","content":"DF_COMPOSE_FAIL_MISSING_PRIOR_BASH"}, "stop"
        return tool("bash","df-bash-create",{"command":COMMAND,"description":"Return deterministic synthetic data beyond the externalization budget"})
    match = PATH.search(outputs["df-bash-create"])
    if not match:
        print("Fixture: bash result lacks a tool-output file path", repr(outputs["df-bash-create"][:300]), flush=True)
        return {"role":"assistant","content":"DF_COMPOSE_FAIL_NO_PATH"}, "stop"
    return tool("read_file",read_id,{"path":match.group(1),"description":"Read the privately mounted full output"})
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.end_headers()
        self.wfile.write(b'{"data":[{"id":"fixture","object":"model"}],"object":"list"}')
    def do_POST(self):
        try:
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            msg, reason = answer(req)
            created = int(time.time())
            common = {"id":"chatcmpl-fixture","created":created,"model":req.get("model","fixture")}
            if req.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type","text/event-stream")
                self.send_header("Cache-Control","no-cache")
                self.end_headers()
                delta = dict(msg)
                if "tool_calls" in delta:
                    delta["tool_calls"] = [{"index":i,**v} for i,v in enumerate(delta["tool_calls"])]
                for d, finish in [(delta,None),({},reason)]:
                    item = {**common,"object":"chat.completion.chunk","choices":[{"index":0,"delta":d,"finish_reason":finish}]}
                    self.wfile.write(("data: "+json.dumps(item)+"\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
            else:
                value = {**common,"object":"chat.completion","choices":[{"index":0,"message":msg,"finish_reason":reason}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())
        except Exception as err:
            print("Fixture error", repr(err),flush=True)
            raise
if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0",8111), Handler).serve_forever()
