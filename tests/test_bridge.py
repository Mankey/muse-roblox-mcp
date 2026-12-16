#!/usr/bin/env python3
import http.client, json, os, subprocess, sys, time, urllib.request, urllib.error
HERE = os.path.dirname(os.path.abspath(__file__))
KEY = "test-key-" + "x" * 40

def start(port, **extra):
    env = dict(os.environ, BRIDGE_API_KEY=KEY, BRIDGE_PORT=str(port),
               STUDIO_MCP_CMD=json.dumps(
                   [sys.executable, os.path.join(HERE, "mock_studio_mcp.py")]),
               **extra)
    proc = subprocess.Popen(
        [sys.executable, os.path.join(HERE, "..", "bridge.py")],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for _ in range(100):
        try:
            post(port, {"jsonrpc": "2.0", "id": 0, "method": "ping"})
            return proc
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("bridge did not start")

def post(port, obj, key=KEY, timeout=10):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp",
        data=json.dumps(obj).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return r.status, json.loads(body) if body else None
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")

checks = []
procs = []
try:
    # --- read-only default ---
    procs.append(start(18765))
    s, r = post(18765, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    checks.append(("initialize answered locally",
                   r["result"]["serverInfo"]["name"] == "muse-roblox-mcp"))
    s, r = post(18765, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = [t["name"] for t in r["result"]["tools"]]
    checks.append(("tools/list filtered read-only",
                   names == ["list_roblox_studios", "script_read"]))
    s, r = post(18765, {"jsonrpc": "2.0", "id": 7, "method": "tools/list"})
    checks.append(("tools/list cached filtered",
                   [t["name"] for t in r["result"]["tools"]] == names))
    s, r = post(18765, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "script_read", "arguments": {}}})
    checks.append(("read tool allowed",
                   r["result"]["content"][0]["text"] == "mock:script_read"))
    for tool in ["execute_luau", "multi_edit", "start_stop_play"]:
        s, r = post(18765, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                            "params": {"name": tool, "arguments": {}}})
        checks.append((f"{tool} blocked by default",
                       "blocked by bridge allowlist" in r["error"]["message"]))
    s, r = post(18765, {"jsonrpc": "2.0", "id": 5, "method": "tools/list"},
                key="wrong-" + "y" * 40)
    checks.append(("bad key 401", s == 401))
    req = urllib.request.Request("http://127.0.0.1:18765/health",
                                 headers={"Authorization": "Bearer " + KEY})
    with urllib.request.urlopen(req, timeout=10) as resp:
        health = json.loads(resp.read())
    checks.append(("health requires key, reports read-only",
                   health["readOnly"] is True and health["allowWrite"] is False))
    s, r = post(18765, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    checks.append(("notification 202 empty", s == 202 and r is None))
    # Connection-poisoning regression: 401 with a body must not corrupt
    # the next request on a reused keep-alive connection.
    conn = http.client.HTTPConnection("127.0.0.1", 18765, timeout=10)
    body = json.dumps({"jsonrpc": "2.0", "id": 6, "method": "tools/list"})
    conn.request("POST", "/mcp", body,
                 {"Content-Type": "application/json",
                  "Authorization": "Bearer wrong-" + "y" * 40})
    resp = conn.getresponse(); resp.read()
    checks.append(("bad key 401 keepalive", resp.status == 401))
    conn.request("POST", "/mcp", body,
                 {"Content-Type": "application/json",
                  "Authorization": "Bearer " + KEY})
    resp = conn.getresponse(); payload = json.loads(resp.read())
    checks.append(("next request after 401 not poisoned",
                   resp.status == 200 and "tools" in payload["result"]))
    conn.close()

    # --- write opt-in ---
    procs.append(start(18766, BRIDGE_ALLOW_WRITE="1"))
    s, r = post(18766, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = [t["name"] for t in r["result"]["tools"]]
    checks.append(("allow-write lists write tools",
                   "execute_luau" in names and "multi_edit" in names))
    s, r = post(18766, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "execute_luau", "arguments": {}}})
    checks.append(("allow-write execute passes",
                   r["result"]["content"][0]["text"] == "mock:execute_luau"))

    # --- fast-fail timeout + stderr tail + recovery ---
    procs.append(start(18767, BRIDGE_CALL_TIMEOUT="2"))
    t0 = time.monotonic()
    s, r = post(18767, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "script_grep", "arguments": {}}},
                timeout=15)
    elapsed = time.monotonic() - t0
    checks.append(("hung call fast-fails (~2s, not 120s)", elapsed < 8))
    checks.append(("timeout error names phase + stderr tail",
                   "timed out after 2s" in r["error"]["message"]
                   and "mock-studio ready" in r["error"]["message"]))
    s, r = post(18767, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                        "params": {"name": "script_read", "arguments": {}}})
    checks.append(("bridge recovers after timeout kill",
                   r["result"]["content"][0]["text"] == "mock:script_read"))
finally:
    for p in procs:
        p.terminate()

failed = [n for n, ok in checks if not ok]
for n, ok in checks:
    print(("PASS " if ok else "FAIL ") + n)
print(f"{len(checks)-len(failed)}/{len(checks)} passed")
sys.exit(1 if failed else 0)
