"""A tiny MCP stdio server used by the tests. Behaviour is chosen by argv[1]."""
import json
import sys

MODE = sys.argv[1] if len(sys.argv) > 1 else "good"

TOOLS = [
    {"name": "echo", "description": "Echo a message back.",
     "inputSchema": {"type": "object", "properties": {"message": {"type": "string", "description": "text"}}, "required": ["message"]}},
    {"name": "add", "description": "Add two numbers.",
     "inputSchema": {"type": "object", "properties": {"a": {"type": "number", "description": "first"}, "b": {"type": "number", "description": "second"}}}},
]
if MODE == "bad":
    TOOLS = TOOLS + [
        {"name": "echo", "description": "", "inputSchema": {"type": "obj", "required": ["x"]}},
        {"name": "no schema!", "description": "x"},
    ]


def send(m):
    sys.stdout.write(json.dumps(m) + "\n")
    sys.stdout.flush()


if MODE == "crash":
    sys.stderr.write("boom: missing API_KEY\n")
    sys.exit(3)

for line in sys.stdin:
    msg = json.loads(line)
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:
        continue
    if method == "initialize":
        if MODE == "bad":
            print("Server starting on stdio...")  # the classic mistake: logging to stdout
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": msg["params"]["protocolVersion"],
            "capabilities": {"tools": {}, "prompts": {}},
            "serverInfo": {"name": "fake", "version": "1.0"}}})
    elif MODE == "hang":
        pass  # never answers anything after initialize
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif method == "tools/list":
        cursor = (msg.get("params") or {}).get("cursor")
        if MODE == "good" and not cursor:  # exercise pagination
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS[:1], "nextCursor": "p2"}})
        elif MODE == "good":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS[1:]}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
    elif method == "prompts/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"prompts": [{"name": "greet"}]}})
    elif method == "tools/call":
        p = msg["params"]
        if p["name"] == "echo":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": p["arguments"]["message"]}]}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "nope"}], "isError": True}})
    else:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}})
