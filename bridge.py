#!/usr/bin/env python3
"""HTTP bridge for Roblox Studio's local stdio MCP server.

Security model:
- binds to 127.0.0.1 only (a tunnel such as ngrok/Cloudflare forwards to it)
- requires a long API key (Bearer or X-API-Key), constant-time compared,
  failed auth rate-limited
- READ-ONLY by default: hard tool allowlist enforced server-side,
  tools/list filtered. Write tools (execute_luau / multi_edit /
  start_stop_play) pass ONLY with --allow-write / BRIDGE_ALLOW_WRITE=1
  set deliberately on this computer. Never enable write on a tunnel
  hostname you do not control.
Stdlib only. Python 3.10+.

Reliability (fixes learned running a personal multi-server hub):
- warm start: Studio MCP is started + initialized + tools cached at
  boot in the background, so the first real call pays no cold start
- fast-fail timeouts: initialize 25s, read calls 30s, write/play 60s
  (env-overridable). A hung Studio MCP used to hang a call for 120s
  here plus client retries = minutes of silence.
- timeout kills the whole process tree (taskkill /T on Windows,
  killpg elsewhere) so no orphan holds Studio's MCP socket; the
  next call starts fresh instead of queueing behind the hung one
- Studio MCP stderr is captured: last log lines ride along in error
  messages instead of a blank "timed out"
- request body is read BEFORE any rejection: replying 401/404 with
  the body unread poisons the tunnel's reused origin connection
  (leftover JSON parsed as the next request line)
- tools/list cached 5 min, refreshed in the background when stale
- initialize/ping answered locally; notifications get 202 + empty
"""
import collections, gzip, hmac, json, os, queue, signal, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

READ_ONLY_TOOLS = {
    "list_roblox_studios", "get_studio_state", "search_game_tree",
    "inspect_instance", "script_search", "script_grep", "script_read",
    "get_console_output",
}
WRITE_TOOLS = {"execute_luau", "multi_edit", "start_stop_play"}
ALLOW_WRITE = (os.environ.get("BRIDGE_ALLOW_WRITE") == "1"
               or "--allow-write" in sys.argv[1:])
ALLOWED_TOOLS = READ_ONLY_TOOLS | (WRITE_TOOLS if ALLOW_WRITE else set())
MAX_BODY = 2_000_000
INIT_TIMEOUT = float(os.environ.get("BRIDGE_INIT_TIMEOUT", "25"))
CALL_TIMEOUT = float(os.environ.get("BRIDGE_CALL_TIMEOUT", "30"))
WRITE_TIMEOUT = float(os.environ.get("BRIDGE_WRITE_TIMEOUT", "60"))
TOOLS_CACHE_TTL = float(os.environ.get("BRIDGE_TOOLS_CACHE_TTL", "300"))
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
        self.lock = threading.Lock()        # seq/pending only, never held during a call
        self.write_lock = threading.Lock()  # one stdin line at a time
        self.init_lock = threading.Lock()   # serialize start+initialize only
        self.seq = 0
        self.pending = {}
        self.proc = None
        self.ready = False
        self._stderr_tail = collections.deque(maxlen=30)
        self._tools_cache = None
        self._tools_at = 0.0
        self._refreshing = False
        self._tools_error = None
        self._tools_error_at = 0.0

    def _start(self):
        # Own process group/session so a timeout kill takes the whole
        # tree: killing only the wrapper orphans its child, which
        # keeps holding Studio's MCP socket.
        kw = {} if os.name == "nt" else {"start_new_session": True}
        self.proc = subprocess.Popen(
            studio_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, bufsize=1, **kw)
        self.ready = False
        self._tools_cache = None; self._tools_at = 0.0; self._tools_error = None
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
        threading.Thread(target=self._drain_stderr, args=(self.proc,), daemon=True).start()

    def _drain_stderr(self, proc):
        try:
            for line in proc.stderr:
                line = line.rstrip()
                if line:
                    self._stderr_tail.append(line)
                    sys.stderr.write(f"[studio] {line}\n")
        except Exception:
            pass

    def _log_tail(self):
        tail = " | ".join(list(self._stderr_tail)[-3:])[:500]
        return f" Last Studio MCP log: {tail}" if tail else ""

    def _kill(self, proc):
        if proc is None or proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=5)
            else:
                os.killpg(proc.pid, signal.SIGTERM)
                try: proc.wait(timeout=2)
                except Exception: os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            try: proc.kill()
            except Exception: pass

    def _reader(self, proc):
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue  # log noise on stdout
                q = self.pending.pop(msg.get("id"), None)
                if q:
                    q.put(msg)
        except Exception:
            pass
        if self.proc is proc:  # a restarted replacement owns state now
            self.ready = False
            for q in list(self.pending.values()):
                q.put(None)
            self.pending.clear()

    def _raw(self, msg, timeout, phase="call"):
        proc = self.proc
        with self.lock:
            self.seq += 1
            iid = self.seq
            q = queue.Queue(maxsize=1)
            self.pending[iid] = q
        try:
            with self.write_lock:
                proc.stdin.write(json.dumps(dict(msg, id=iid)) + "\n")
                proc.stdin.flush()
        except Exception as e:
            self.pending.pop(iid, None)
            raise RuntimeError(f"Studio MCP write failed: {e}.{self._log_tail()}")
        try:
            resp = q.get(timeout=timeout)
        except queue.Empty:
            self.pending.pop(iid, None)
            # Poisoned: kill the tree so queued requests do not pile
            # up behind this one; next call starts fresh.
            self.ready = False
            self._kill(proc)
            raise RuntimeError(
                f"Studio MCP {phase} timed out after {timeout:.0f}s "
                "(process restarted; is Studio open with MCP enabled, "
                f"and only ONE MCP client connected?).{self._log_tail()}")
        if resp is None:
            raise RuntimeError(
                f"Studio MCP process exited (is Studio open with MCP "
                f"enabled?).{self._log_tail()}")
        return resp

    def _ensure_ready(self):
        if self.proc is not None and self.proc.poll() is None and self.ready:
            return
        # Bounded wait: never queue behind a hung initialize for minutes.
        if not self.init_lock.acquire(timeout=INIT_TIMEOUT + 5):
            raise RuntimeError(
                f"Studio MCP still starting after {INIT_TIMEOUT + 5:.0f}s; retry shortly")
        try:
            if self.proc is not None and self.proc.poll() is None and self.ready:
                return
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            resp = self._raw({"jsonrpc": "2.0", "method": "initialize", "params": {
                "protocolVersion": "2025-03-26", "capabilities": {},
                "clientInfo": {"name": "muse-roblox-mcp", "version": "0.2"}}},
                timeout=INIT_TIMEOUT, phase="initialize")
            if resp.get("error"):
                raise RuntimeError(
                    f"Studio MCP initialize error: {resp['error']}.{self._log_tail()}")
            with self.write_lock:
                self.proc.stdin.write(json.dumps(
                    {"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
                self.proc.stdin.flush()
            self.ready = True
        finally:
            self.init_lock.release()

    def call(self, method, params=None, timeout=None):
        self._ensure_ready()
        if timeout is None:
            timeout = CALL_TIMEOUT
        return self._raw({"jsonrpc": "2.0", "method": method,
                          "params": params or {}}, timeout=timeout,
                         phase=method)

    def tools(self, force=False):
        now = time.monotonic()
        if self._tools_cache is not None and not force:
            if now - self._tools_at < TOOLS_CACHE_TTL:
                return list(self._tools_cache)
            if not self._refreshing:
                self._refreshing = True
                threading.Thread(target=self._refresh_tools, daemon=True).start()
            return list(self._tools_cache)  # stale beats slow
        if (not force and self._tools_error
                and now - self._tools_error_at < 60):
            raise RuntimeError(f"Studio MCP unavailable: {self._tools_error}")
        return self._fetch_tools()

    def _refresh_tools(self):
        try: self._fetch_tools()
        except Exception: pass

    def _fetch_tools(self):
        self._refreshing = True
        try:
            resp = self.call("tools/list", timeout=max(CALL_TIMEOUT, 25.0))
        except Exception as e:
            self._tools_error = str(e) or type(e).__name__
            self._tools_error_at = time.monotonic()
            raise
        finally:
            self._refreshing = False
        tools = [t for t in (resp.get("result") or {}).get("tools", [])
                 if t.get("name") in ALLOWED_TOOLS]
        self._tools_cache = tools
        self._tools_at = time.monotonic()
        self._tools_error = None
        return list(tools)

    def warm(self):
        t0 = time.monotonic()
        try:
            n = len(self.tools(force=True))
            sys.stderr.write(f"[bridge] warm: {n} tools in "
                             f"{time.monotonic()-t0:.1f}s\n")
        except Exception as e:
            sys.stderr.write(f"[bridge] warm failed ({e}); "
                             "will retry on first call\n")

API_KEY = os.environ.get("BRIDGE_API_KEY", "")
if len(API_KEY) < 32:
    raise SystemExit("BRIDGE_API_KEY must be set and at least 32 characters")
STUDIO = Studio()

def rpc_error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}
def rpc_result(rid, result):
    return {"jsonrpc": "2.0", "id": rid, "result": result}

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    def log_message(self, fmt, *args):
        pass
    def _send(self, status, obj=None, close=False):
        body = b"" if obj is None else json.dumps(obj, separators=(",", ":")).encode()
        gz = len(body) > 1024 and "gzip" in self.headers.get("Accept-Encoding", "")
        if gz:
            body = gzip.compress(body, 6)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if close:  # only when we refuse to read a body (413)
            self.send_header("Connection", "close")
            self.close_connection = True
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
        if self.path != "/health":
            return self._send(404, {"error": "not found"})
        if not self._authed():
            return self._send(429 if self._auth_rate_limited() else 401,
                              {"error": "unauthorized"})
        return self._send(200, {
            "ok": True, "readOnly": not ALLOW_WRITE, "allowWrite": ALLOW_WRITE,
            "tools": sorted(ALLOWED_TOOLS),
            "warm": bool(STUDIO.ready and STUDIO._tools_cache is not None),
            "running": bool(STUDIO.proc is not None and STUDIO.proc.poll() is None),
            "lastToolsError": STUDIO._tools_error})
    def do_POST(self):
        # Read the body BEFORE any rejection (see module docstring).
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length < 0 or length > MAX_BODY:
            return self._send(413, {"error": "bad body size"}, close=True)
        raw = self.rfile.read(length) if length else b""
        if self.path != "/mcp":
            return self._send(404, {"error": "not found"})
        if not self._authed():
            return self._send(429 if self._auth_rate_limited() else 401,
                              {"error": "unauthorized"})
        if length <= 0:
            return self._send(413, {"error": "bad body size"})
        try:
            msg = json.loads(raw)
        except Exception:
            return self._send(400, rpc_error(None, -32700, "parse error"))
        if not isinstance(msg, dict):
            return self._send(400, rpc_error(None, -32600, "batch not supported"))
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if method and method.startswith("notifications/"):
            return self._send(202)  # notifications have no reply, by design
        if method == "initialize":
            # Answered locally: the bridge owns the real Studio
            # initialize (warm start), so clients skip a slow round
            # trip and a hung Studio cannot block the handshake.
            threading.Thread(target=STUDIO.warm, daemon=True).start()
            return self._send(200, rpc_result(rid, {
                "protocolVersion": params.get("protocolVersion", "2025-03-26"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "muse-roblox-mcp", "version": "0.2"}}))
        if method == "ping":
            return self._send(200, rpc_result(rid, {}))
        if method == "tools/list":
            try:
                return self._send(200, rpc_result(rid, {"tools": STUDIO.tools()}))
            except RuntimeError as e:
                return self._send(200, rpc_error(rid, -32000, str(e)))
        if method == "tools/call":
            name = params.get("name", "")
            if name not in ALLOWED_TOOLS:
                hint = (" Write tools are disabled by default; restart "
                        "setup with --allow-write only if you understand "
                        "that Muse could then edit/run code in your place."
                        if name in WRITE_TOOLS else "")
                return self._send(200, rpc_error(
                    rid, -32001, f"tool blocked by bridge allowlist: {name}.{hint}"))
            sys.stderr.write(f"[bridge] call {name}\n")  # name only, never arguments
            try:
                resp = STUDIO.call("tools/call", {
                    "name": name, "arguments": params.get("arguments") or {}},
                    timeout=WRITE_TIMEOUT if name in WRITE_TOOLS else CALL_TIMEOUT)
            except RuntimeError as e:
                return self._send(200, rpc_error(rid, -32000, str(e)))
            resp["id"] = rid
            return self._send(200, resp)
        return self._send(200, rpc_error(
            rid, -32601, f"method not supported by bridge: {method}"))

def main():
    port = int(os.environ.get("BRIDGE_PORT", "8765"))
    mode = "WRITE ENABLED (--allow-write)" if ALLOW_WRITE else "read-only"
    print(f"Roblox Studio bridge ({mode}) on http://127.0.0.1:{port}/mcp", flush=True)
    print("Expose via ngrok or Cloudflare Tunnel; never port-forward this port.", flush=True)
    threading.Thread(target=STUDIO.warm, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()

if __name__ == "__main__":
    main()
