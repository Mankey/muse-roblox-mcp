#!/usr/bin/env python3
"""Muse-side client for the Roblox Studio bridge.

Used after the bridge API key is saved through Muse's secure connector
flow for provider custom.roblox-studio with the tunnel hostname
(ngrok, Cloudflare, or your own stable HTTPS hostname) as the
registered host, Bearer auth. The real key is swapped in by Muse
only on https requests to that host; this file never contains it.
Config (host only, no secret):
  ~/workspace/custom-connectors/custom.roblox-studio/config.json
  {"host": "example.ngrok-free.dev"}

Read-only by default, matching the bridge: write tools are blocked
client-side too unless BRIDGE_ALLOW_WRITE=1 is set deliberately for
that call AND the bridge was started with --allow-write.
"""
import gzip, http.client, json, os, sys, time, urllib.error, urllib.request
sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request, read_response_body

READ_ONLY = {"list_roblox_studios", "get_studio_state", "search_game_tree",
             "inspect_instance", "script_search", "script_grep", "script_read",
             "get_console_output"}
WRITE_TOOLS = {"execute_luau", "multi_edit", "start_stop_play"}
CONFIG = os.path.expanduser(
    "~/workspace/custom-connectors/custom.roblox-studio/config.json")
CLIENT_TIMEOUT = float(os.environ.get("BRIDGE_CLIENT_TIMEOUT", "40"))
TRANSIENT_HTTP = {502, 503, 504, 530}  # tunnel restarting / origin down

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        raise RuntimeError("redirect refused")

def parse_response(resp):
    """Notifications get 202 + empty body by design - that is success,
    not a JSON error. A non-JSON body means a tunnel interstitial
    page (localtunnel reminder, ngrok warning) answered instead of
    the bridge; say so plainly instead of 'not valid JSON'."""
    body = read_response_body(resp)
    if resp.headers.get("Content-Encoding") == "gzip" and body:
        body = gzip.decompress(body)
    if resp.status == 202 or not body.strip():
        return {}
    try:
        return json.loads(body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        snippet = " ".join(body[:200].decode("utf-8", "replace").split())
        raise RuntimeError(
            f"tunnel returned non-JSON HTTP {resp.status} "
            f"({resp.headers.get_content_type()}): {snippet!r} - a tunnel "
            "interstitial page answered instead of the bridge")

def rpc(host, payload, retry=False):
    # Auto-reconnect failsafe: tunnels drop and restart (setup
    # re-prints READY with a new hostname). Retry transient
    # disconnects for read calls only - never a write, which might
    # have landed before the disconnect, and never a TIMEOUT: the
    # bridge fast-fails hung Studio calls itself (~30s), so a client
    # timeout means tunnel/bridge trouble and retrying only
    # multiplies the silent hang (was 130s x retries).
    attempts = 2 if retry else 1
    last_error = None
    for attempt in range(attempts):
        if attempt:
            time.sleep(min(2 ** attempt, 8))
        req = urllib.request.Request(
            f"https://{host}/mcp", data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "Accept-Encoding": "gzip",
                     "Bypass-Tunnel-Reminder": "1",
                     "ngrok-skip-browser-warning": "1"})
        add_surrogate_to_request(req, "custom.roblox-studio", allowed_hosts=[host])
        # Default opener uses the environment egress proxy, which is
        # where Muse swaps the surrogate for the real key. Do NOT
        # rewrite the proxy port to 3130: that is the Tailscale
        # proxy, only for tailnet hosts, and it drops public tunnel
        # requests.
        opener = urllib.request.build_opener(NoRedirect())
        try:
            with opener.open(req, timeout=CLIENT_TIMEOUT) as resp:
                return parse_response(resp)
        except urllib.error.HTTPError as e:
            detail = " ".join(e.read(200).decode("utf-8", "replace").split())
            last_error = RuntimeError(f"HTTP {e.code} {detail}".strip())
            if e.code not in TRANSIENT_HTTP:
                break
        except TimeoutError:
            last_error = RuntimeError(
                f"no reply within {CLIENT_TIMEOUT:.0f}s (bridge "
                "fast-fails hung Studio calls at ~30s, so the "
                "tunnel/bridge itself is stuck - check the setup window)")
            break  # never retry a timeout: it only doubles the hang
        except (http.client.RemoteDisconnected, ConnectionError,
                urllib.error.URLError) as e:
            last_error = e
            if isinstance(getattr(e, "reason", None), TimeoutError):
                break
        except Exception as e:
            last_error = e
            break
    raise SystemExit(
        f"bridge unreachable at {host}: {type(last_error).__name__}: "
        f"{last_error}. The setup window may be reconnecting (it "
        "re-prints READY with a new hostname - send Muse that "
        "hostname). If this is a trycloudflare.com host, Cloudflare "
        "may be blocking Muse's egress; ngrok's stable dev domain "
        "avoids that and never changes hostname.")

def main():
    # utf-8-sig: tolerate a Windows BOM in config.json
    host = json.load(open(CONFIG, encoding="utf-8-sig"))["host"]
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list-tools"
    name = sys.argv[2] if cmd == "call-tool" and len(sys.argv) > 2 else ""
    is_write = name in WRITE_TOOLS
    if name and name not in READ_ONLY and not is_write:
        raise SystemExit(f"{name} is not on the bridge allowlist; blocked client-side too")
    if is_write and os.environ.get("BRIDGE_ALLOW_WRITE") != "1":
        raise SystemExit(
            f"{name} is a write tool; blocked client-side. Set "
            "BRIDGE_ALLOW_WRITE=1 only with the user's explicit OK "
            "and the bridge started with --allow-write.")
    # Single-shot: bridge answers initialize locally and does not
    # require it before tools/*, so skip the handshake round trips.
    # That was 3 HTTPS trips through the tunnel per call; now 1.
    t0 = time.monotonic()
    if cmd == "list-tools":
        print(json.dumps(rpc(host, {"jsonrpc": "2.0", "id": 2,
                                    "method": "tools/list"}, retry=True), indent=2))
    elif cmd == "call-tool":
        args = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
        print(json.dumps(rpc(host, {"jsonrpc": "2.0", "id": 3,
            "method": "tools/call",
            "params": {"name": name, "arguments": args}},
            retry=not is_write), indent=2))
    else:
        raise SystemExit("usage: muse_client.py list-tools | call-tool <name> [json-args]")
    print(f"[bridge {host} {(time.monotonic()-t0)*1000:.0f}ms]", file=sys.stderr)

if __name__ == "__main__":
    main()
