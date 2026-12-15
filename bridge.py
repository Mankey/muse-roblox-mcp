#!/usr/bin/env python3
"""Read-only HTTP bridge for Roblox Studio's local stdio MCP server.

Security model:
- binds to 127.0.0.1 only (a tunnel such as Cloudflare/ngrok forwards to it)
- requires a long API key (Bearer or X-API-Key), constant-time compared
- hard read-only tool allowlist enforced server-side, tools/list filtered
- no execute_luau / multi_edit / play control can pass, even if asked
Stdlib only. Python 3.10+.
"""
import collections, hmac, json, os, queue, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

READ_ONLY_TOOLS = {
    "list_roblox_studios", "get_studio_state", "search_game_tree",
    "inspect_instance", "script_search", "script_grep", "script_read",
    "get_console_output",
}
ALLOWED_METHODS = {"initialize", "ping", "tools/list", "tools/call"}
MAX_BODY = 2_000_000
TIMEOUT = 120
AUTH_FAILURE_LIMIT = 60
AUTH_FAILURE_WINDOW = 60
_auth_failures = collections.deque()
_auth_lock = threading.Lock()

def studio_command():
    raw = os.environ.get("STUDIO_MCP_CMD", "").strip()
    if raw:
        cmd = json.loads(raw)
        if not isinstance(cmd, list) or not all(isinstance(x, str) for x in cmd):
            raise SystemExit("STUDIO_MCP_CMD must be a JSON list of strings")
        return cmd
    if sys.platform.startswith("win"):
        bat = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Roblox", "mcp.bat")
        return ["cmd.exe", "/c", bat]
    if sys.platform == "darwin":
        return ["/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP"]
    raise SystemExit("Set STUDIO_MCP_CMD (JSON list) on this platform")

class Studio:
    def __init__(self):
        self.lock = threading.Lock()
        self.seq = 0
        self.pending = {}
        self.proc = None
        self.start()

    def start(self):
        self.proc = subprocess.Popen(
            studio_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1)
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                q = self.pending.pop(msg.get("id"), None)
                if q:
                    q.put(msg)
        except Exception:
            pass
        for q in list(self.pending.values()):
            q.put(None)
        self.pending.clear()

    def call(self, msg):
        with self.lock:
            if self.proc.poll() is not None:
                self.start()
            self.seq += 1
            internal_id = self.seq
            q = queue.Queue(maxsize=1)
            self.pending[internal_id] = q
            wire = dict(msg, id=internal_id)
            try:
                self.proc.stdin.write(json.dumps(wire) + "\n")
                self.proc.stdin.flush()
            except Exception as e:
                self.pending.pop(internal_id, None)
                raise RuntimeError(f"Studio MCP write failed: {e}")
            try:
                resp = q.get(timeout=TIMEOUT)
            except queue.Empty:
                self.pending.pop(internal_id, None)
                raise RuntimeError("Studio MCP timed out (is Studio open with MCP enabled?)")
            if resp is None:
                raise RuntimeError("Studio MCP process exited (is Studio open with MCP enabled?)")
            resp["id"] = msg.get("id")
            return resp

    def notify(self, msg):
        with self.lock:
            if self.proc.poll() is None:
                self.proc.stdin.write(json.dumps(msg) + "\n")
                self.proc.stdin.flush()

API_KEY = os.environ.get("BRIDGE_API_KEY", "")
if len(API_KEY) < 32:
    raise SystemExit("BRIDGE_API_KEY must be set and at least 32 characters")
STUDIO = None

def rpc_error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    def log_message(self, fmt, *args):
        sys.stderr.write("[bridge] " + (fmt % args) + "\n")
    def _send(self, status, obj=None):
        body = b"" if obj is None else json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if body:
            self.wfile.write(body)
    def _authed(self):
        supplied = self.headers.get("X-API-Key", "")
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
        if supplied and hmac.compare_digest(supplied, API_KEY):
            return True
        now = time.monotonic()
        with _auth_lock:
            while _auth_failures and now - _auth_failures[0] > AUTH_FAILURE_WINDOW:
                _auth_failures.popleft()
            _auth_failures.append(now)
        return False

    def _auth_rate_limited(self):
        now = time.monotonic()
        with _auth_lock:
            while _auth_failures and now - _auth_failures[0] > AUTH_FAILURE_WINDOW:
                _auth_failures.popleft()
            return len(_auth_failures) >= AUTH_FAILURE_LIMIT
    def do_GET(self):
        if self.path == "/health":
            if self._authed():
                return self._send(200, {"ok": True, "readOnly": True,
                                        "tools": sorted(READ_ONLY_TOOLS)})
            if self._auth_rate_limited():
                return self._send(429, {"error": "too many failed authentication attempts"})
            return self._send(401, {"error": "unauthorized"})
        return self._send(404, {"error": "not found"})
    def do_POST(self):
        if self.path != "/mcp":
            return self._send(404, {"error": "not found"})
        if not self._authed():
            if self._auth_rate_limited():
                return self._send(429, {"error": "too many failed authentication attempts"})
            return self._send(401, {"error": "unauthorized"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            return self._send(413, {"error": "bad body size"})
        try:
            msg = json.loads(self.rfile.read(length))
        except Exception:
            return self._send(400, rpc_error(None, -32700, "parse error"))
        if not isinstance(msg, dict):
            return self._send(400, rpc_error(None, -32600, "batch not supported"))
        method, rid = msg.get("method"), msg.get("id")
        if method and method.startswith("notifications/"):
            try:
                STUDIO.notify(msg)
            except Exception:
                pass
            return self._send(202)
        if method not in ALLOWED_METHODS:
            return self._send(200, rpc_error(rid, -32601, f"method blocked by read-only bridge: {method}"))
        if method == "tools/call":
            name = (msg.get("params") or {}).get("name", "")
            if name not in READ_ONLY_TOOLS:
                return self._send(200, rpc_error(rid, -32001,
                    f"tool blocked by read-only bridge: {name}. Write tools are intentionally disabled in this read-only bridge."))
        try:
            resp = STUDIO.call(msg)
        except RuntimeError as e:
            return self._send(200, rpc_error(rid, -32000, str(e)))
        if method == "tools/list" and isinstance(resp.get("result"), dict):
            tools = resp["result"].get("tools", [])
            resp["result"]["tools"] = [t for t in tools if t.get("name") in READ_ONLY_TOOLS]
        return self._send(200, resp)

def main():
    global STUDIO
    port = int(os.environ.get("BRIDGE_PORT", "8765"))
    STUDIO = Studio()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Roblox Studio read-only bridge on http://127.0.0.1:{port}/mcp", flush=True)
    print("Expose via Cloudflare Tunnel or ngrok; never port-forward this port.", flush=True)
    server.serve_forever()

if __name__ == "__main__":
    main()
