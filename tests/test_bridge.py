#!/usr/bin/env python3
import json, os, subprocess, sys, time, urllib.request, urllib.error
HERE = os.path.dirname(os.path.abspath(__file__))
KEY = "test-key-" + "x" * 40
env = dict(os.environ, BRIDGE_API_KEY=KEY, BRIDGE_PORT="18765",
           STUDIO_MCP_CMD=json.dumps([sys.executable, os.path.join(HERE, "mock_studio_mcp.py")]))
proc = subprocess.Popen([sys.executable, os.path.join(HERE, "..", "bridge.py")],
                        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
def post(obj, key=KEY):
    req = urllib.request.Request("http://127.0.0.1:18765/mcp",
        data=json.dumps(obj).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            body = r.read()
            return r.status, json.loads(body) if body else None
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")
try:
    for _ in range(50):
        try:
            s, _ = post({"jsonrpc": "2.0", "id": 0, "method": "ping"})
            break
        except Exception:
            time.sleep(0.1)
    checks = []
    s, r = post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    checks.append(("initialize passes", r["result"]["serverInfo"]["name"] == "mock-studio"))
    s, r = post({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = [t["name"] for t in r["result"]["tools"]]
    checks.append(("tools/list filtered read-only", names == ["list_roblox_studios", "script_read"]))
    s, r = post({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "script_read", "arguments": {}}})
    checks.append(("read tool allowed", r["result"]["content"][0]["text"] == "mock:script_read"))
    for tool in ["execute_luau", "multi_edit", "start_stop_play"]:
        s, r = post({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                     "params": {"name": tool, "arguments": {}}})
        checks.append((f"{tool} blocked", "blocked by read-only" in r["error"]["message"]))
    s, r = post({"jsonrpc": "2.0", "id": 5, "method": "tools/list"}, key="wrong-" + "y" * 40)
    checks.append(("bad key 401", s == 401))
    req = urllib.request.Request("http://127.0.0.1:18765/health",
        headers={"Authorization": "Bearer " + KEY})
    with urllib.request.urlopen(req, timeout=10) as resp:
        health = json.loads(resp.read())
    checks.append(("health requires key and reports read-only", health["readOnly"] is True))
    s, r = post({"jsonrpc": "2.0", "method": "notifications/initialized"})
    checks.append(("notification 202", s == 202))
    failed = [n for n, ok in checks if not ok]
    for n, ok in checks:
        print(("PASS " if ok else "FAIL ") + n)
    print(f"{len(checks)-len(failed)}/{len(checks)} passed")
    sys.exit(1 if failed else 0)
finally:
    proc.terminate()
