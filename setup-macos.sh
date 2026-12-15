#!/usr/bin/env bash
# Muse Roblox MCP bridge setup (macOS, read-only)
# Examples:
#   ./setup-macos.sh                    # Cloudflare Quick Tunnel (default)
#   ./setup-macos.sh --tunnel ngrok     # ngrok (stable dev domain)
#   ./setup-macos.sh --tunnel local     # this computer only
set -euo pipefail

TUNNEL="cloudflare"
PORT="8765"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --tunnel) TUNNEL="${2:-}"; shift 2 ;;
    --port) PORT="${2:-}"; shift 2 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
case "$TUNNEL" in cloudflare|ngrok|local) ;; *) echo "Tunnel must be cloudflare, ngrok, or local" >&2; exit 2 ;; esac

cd "$(dirname "$0")"

echo "== Checking prerequisites =="
STUDIO_MCP="/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP"
if [[ ! -x "$STUDIO_MCP" ]]; then
  echo "Roblox Studio MCP not found at $STUDIO_MCP" >&2
  echo "Update Studio, open a place, then: Assistant -> ... -> Settings -> MCP Servers -> enable 'Enable Studio as MCP server'. Re-run this." >&2
  exit 1
fi
echo "Studio MCP found: $STUDIO_MCP"

PYTHON_BIN="$(command -v python3 || true)"
if [[ -z "$PYTHON_BIN" ]]; then
  echo "Install Python 3.10+ from python.org, then re-run." >&2
  exit 1
fi
"$PYTHON_BIN" - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit("Python 3.10+ is required")
PY

if [[ "$TUNNEL" == "cloudflare" ]] && ! command -v cloudflared >/dev/null 2>&1; then
  echo "cloudflared is not installed." >&2
  echo "Install it with: brew install cloudflared" >&2
  echo "Then re-run this setup." >&2
  exit 1
fi
if [[ "$TUNNEL" == "ngrok" ]] && ! command -v ngrok >/dev/null 2>&1; then
  echo "ngrok is not installed." >&2
  echo "Install it with: brew install ngrok" >&2
  echo "Then add your free account token: ngrok config add-authtoken <YOUR_TOKEN>" >&2
  exit 1
fi

echo
echo "== API key =="
KEY_DIR="$HOME/.muse-roblox-mcp"
KEY_FILE="$KEY_DIR/api-key.txt"
mkdir -p "$KEY_DIR"
chmod 700 "$KEY_DIR"
if [[ -f "$KEY_FILE" ]]; then
  API_KEY="$(tr -d '\r\n' < "$KEY_FILE")"
  if [[ ${#API_KEY} -lt 32 ]]; then
    echo "Existing key is too short. Delete $KEY_FILE and re-run to generate a safe key." >&2
    exit 1
  fi
  echo "Reusing existing key in $KEY_FILE"
else
  API_KEY="$("$PYTHON_BIN" -c 'import secrets; print(secrets.token_urlsafe(32))')"
  umask 077
  printf '%s' "$API_KEY" > "$KEY_FILE"
  echo "New key saved (only you can read it): $KEY_FILE"
fi
chmod 600 "$KEY_FILE"
printf '%s' "$API_KEY" | pbcopy
echo "Key copied to clipboard. Paste it ONLY into Muse's secure sign-in page when Muse asks - never in chat."

export BRIDGE_API_KEY="$API_KEY"
export BRIDGE_PORT="$PORT"

if [[ "$TUNNEL" == "local" ]]; then
  echo
  echo "== Local-only mode =="
  echo "Bridge: http://127.0.0.1:$PORT/mcp"
  echo "Only software on this computer can reach it. Remote Muse cannot connect in local mode."
  echo "Keep Studio open. Ctrl+C stops the bridge."
  exec "$PYTHON_BIN" bridge.py
fi

LOG_DIR="$KEY_DIR/logs"
mkdir -p "$LOG_DIR"
BRIDGE_LOG="$LOG_DIR/bridge.log"
TUNNEL_LOG="$LOG_DIR/tunnel.log"
: > "$BRIDGE_LOG"
: > "$TUNNEL_LOG"

BRIDGE_PID=""
TUNNEL_PID=""
cleanup() {
  [[ -n "$TUNNEL_PID" ]] && kill "$TUNNEL_PID" 2>/dev/null || true
  [[ -n "$BRIDGE_PID" ]] && kill "$BRIDGE_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo
echo "== Starting read-only bridge on 127.0.0.1:$PORT =="
"$PYTHON_BIN" bridge.py >"$BRIDGE_LOG" 2>&1 &
BRIDGE_PID=$!

healthy=0
for _ in $(seq 1 50); do
  if ! kill -0 "$BRIDGE_PID" 2>/dev/null; then break; fi
  if "$PYTHON_BIN" - "$PORT" "$API_KEY" <<'PY'
import sys, urllib.request
req = urllib.request.Request(
    f"http://127.0.0.1:{sys.argv[1]}/health",
    headers={"Authorization": "Bearer " + sys.argv[2]})
with urllib.request.urlopen(req, timeout=2) as response:
    raise SystemExit(0 if response.status == 200 else 1)
PY
  then healthy=1; break; fi
  sleep 0.2
done
if [[ "$healthy" != "1" ]]; then
  echo "Bridge did not become healthy. Check $BRIDGE_LOG" >&2
  tail -20 "$BRIDGE_LOG" >&2 || true
  exit 1
fi

echo
if [[ "$TUNNEL" == "cloudflare" ]]; then
  echo "== Starting Cloudflare Quick Tunnel =="
  echo "No Cloudflare account or domain needed. The hostname changes every restart."
  cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$PORT" >"$TUNNEL_LOG" 2>&1 &
  PATTERN='https://[a-z0-9-]+\.trycloudflare\.com'
else
  echo "== Starting ngrok tunnel =="
  echo "Your free ngrok dev domain should stay stable between restarts."
  ngrok http "$PORT" --log=stdout --log-format=json >"$TUNNEL_LOG" 2>&1 &
  PATTERN='https://[a-z0-9.-]+\.ngrok(-free)?\.(app|dev)'
fi
TUNNEL_PID=$!

URL=""
for _ in $(seq 1 150); do
  if ! kill -0 "$TUNNEL_PID" 2>/dev/null; then break; fi
  URL="$(grep -Eo "$PATTERN" "$TUNNEL_LOG" | head -1 || true)"
  [[ -n "$URL" ]] && break
  sleep 0.2
done
if [[ -z "$URL" ]]; then
  echo "Tunnel did not return a URL. Check $TUNNEL_LOG" >&2
  tail -20 "$TUNNEL_LOG" >&2 || true
  exit 1
fi

HOST_NAME="${URL#https://}"
printf '%s' "$HOST_NAME" > "$KEY_DIR/tunnel-host.txt"
echo
echo "============================================================"
echo "READY - tell Muse this hostname (not the API key):"
echo "$HOST_NAME"
echo "Full bridge URL: $URL/mcp"
echo "The API key is on your clipboard for Muse's secure page."
echo "Keep Studio and this terminal open. Ctrl+C stops bridge + tunnel."
echo "============================================================"

while kill -0 "$BRIDGE_PID" 2>/dev/null && kill -0 "$TUNNEL_PID" 2>/dev/null; do
  sleep 1
done
echo "Bridge or tunnel stopped. Check logs in $LOG_DIR" >&2
