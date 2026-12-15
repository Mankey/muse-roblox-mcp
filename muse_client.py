#!/usr/bin/env python3
"""Muse-side client for the Roblox Studio bridge (read-only).

Used after the bridge API key is saved through Muse's secure connector
flow for provider custom.roblox-studio with the tunnel hostname
(Cloudflare, ngrok, or your own stable HTTPS hostname) as the registered
host, Bearer placement.
The real key is swapped in by Muse only on https requests to that host;
this file never contains it. Config (host only, no secret):
  ~/workspace/custom-connectors/custom.roblox-studio/config.json
  {"host": "example.trycloudflare.com"}
"""
import json, os, sys, urllib.request
sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request, read_json_response

READ_ONLY = {"list_roblox_studios", "get_studio_state", "search_game_tree",
             "inspect_instance", "script_search", "script_grep", "script_read",
             "get_console_output"}
CONFIG = os.path.expanduser(
    "~/workspace/custom-connectors/custom.roblox-studio/config.json")

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        raise RuntimeError("redirect refused")

def rpc(host, payload):
    req = urllib.request.Request(
        f"https://{host}/mcp", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    add_surrogate_to_request(req, "custom.roblox-studio", allowed_hosts=[host])
    proxy = os.environ["HTTPS_PROXY"].rsplit(":", 1)[0] + ":3130"
    opener = urllib.request.build_opener(
        NoRedirect(), urllib.request.ProxyHandler({"https": proxy}))
    with opener.open(req, timeout=130) as resp:
        return read_json_response(resp)

def main():
    host = json.load(open(CONFIG))["host"]
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list-tools"
    rpc(host, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "muse", "version": "1"}}})
    rpc(host, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    if cmd == "list-tools":
        print(json.dumps(rpc(host, {"jsonrpc": "2.0", "id": 2,
                                    "method": "tools/list"}), indent=2))
    elif cmd == "call-tool":
        name = sys.argv[2]
        if name not in READ_ONLY:
            raise SystemExit(f"{name} is not read-only; blocked client-side too")
        args = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
        print(json.dumps(rpc(host, {"jsonrpc": "2.0", "id": 3,
            "method": "tools/call",
            "params": {"name": name, "arguments": args}}), indent=2))
    else:
        raise SystemExit("usage: muse_client.py list-tools | call-tool <name> [json-args]")

if __name__ == "__main__":
    main()
