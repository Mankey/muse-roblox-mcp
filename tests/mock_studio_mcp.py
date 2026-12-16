#!/usr/bin/env python3
import json, sys, time
print("mock-studio ready", file=sys.stderr, flush=True)
for line in sys.stdin:
    try: msg = json.loads(line)
    except Exception: continue
    if "id" not in msg: continue
    m = msg.get("method")
    if m == "initialize":
        result = {"protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": {"name": "mock-studio", "version": "0"}}
    elif m == "tools/list":
        result = {"tools": [{"name": n} for n in
            ["list_roblox_studios", "script_read", "execute_luau", "multi_edit"]]}
    elif m == "tools/call":
        if msg["params"]["name"] == "script_grep":
            time.sleep(30)  # hang: bridge must fast-fail, not wait 120s
        result = {"content": [{"type": "text", "text": "mock:" + msg["params"]["name"]}]}
    else:
        result = {}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
