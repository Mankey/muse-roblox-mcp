#!/usr/bin/env bash
# Muse Roblox MCP bridge setup (macOS, read-only by default)
# Examples:
#   ./setup-macos.sh                    # Cloudflare Quick Tunnel (default, no account)
#   ./setup-macos.sh --tunnel ngrok     # ngrok (stable dev domain, free account)
#   ./setup-macos.sh --tunnel ngrok --ngrok-domain your-name.ngrok-free.dev
#   ./setup-macos.sh --tunnel local     # this computer only
#   ./setup-macos.sh --allow-write      # ALSO allow execute_luau/multi_edit/play (see README)
set -uo pipefail

TUNNEL="cloudflare"
PORT="8765"
NGROK_DOMAIN=""
ALLOW_WRITE=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --tunnel) TUNNEL="${2:-}"; shift 2 ;;
    --port) PORT="${2:-}"; shift 2 ;;
    --ngrok-domain) NGROK_DOMAIN="${2:-}"; shift 2 ;;
    --allow-write) ALLOW_WRITE=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
case "$TUNNEL" in cloudflare|ngrok|local) ;; *) echo "Tunnel must be cloudflare, ngrok, or local" >&2; exit 2 ;; esac

cd "$(dirname "$0")"
if [[ ! -f bridge.py ]]; then
  echo "bridge.py not found next to this script. Unzip/clone the whole repo, then re-run." >&2
  exit 1
fi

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
[[ $? -eq 0 ]] || exit 1

if [[ "$TUNNEL" == "cloudflare" ]] && ! command -v cloudflared >/dev/null 2>&1; then
  echo "cloudflared is not installed." >&2
  echo "Install it with: brew install cloudflared" >&2
  echo "Tip: ngrok (--tunnel ngrok) gives a stable hostname and avoids Quick Tunnel rate limits / egress blocks." >&2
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
  API_KEY="$(tr -d '\r\n' < "$KEY_FILE" | sed 's/^\xef\xbb\xbf//')"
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

# Reserved ngrok domain: pass --ngrok-domain once, it is saved and
# reused, so the hostname (and Muse's saved credential) never changes.
NGROK_DOMAIN_FILE="$KEY_DIR/ngrok-domain.txt"
if [[ -n "$NGROK_DOMAIN" ]]; then
  printf '%s' "$NGROK_DOMAIN" > "$NGROK_DOMAIN_FILE"
elif [[ -f "$NGROK_DOMAIN_FILE" ]]; then
  NGROK_DOMAIN="$(tr -d '\r\n' < "$NGROK_DOMAIN_FILE")"
fi

export BRIDGE_API_KEY="$API_KEY"
export BRIDGE_PORT="$PORT"
if [[ "$ALLOW_WRITE" == "1" ]]; then
  export BRIDGE_ALLOW_WRITE=1
  echo "WRITE ENABLED: Muse will be able to execute Luau, edit scripts, and start/stop play. Keep your place saved/versioned."
else
  unset BRIDGE_ALLOW_WRITE || true
  echo "Read-only mode (default). Add --allow-write only if you want Muse to edit/run code."
fi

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
BRIDGE_PID=""
TUNNEL_PID=""
cleanup() {
  [[ -n "$TUNNEL_PID" ]] && kill "$TUNNEL_PID" 2>/dev/null || true
  [[ -n "$BRIDGE_PID" ]] && kill "$BRIDGE_PID" 2>/dev/null || true
}
trap 'cleanup; exit 0' INT TERM

health_ok() {
  "$PYTHON_BIN" - "$PORT" "$API_KEY" <<'PY'
import sys, urllib.request
req = urllib.request.Request(
    f"http://127.0.0.1:{sys.argv[1]}/health",
    headers={"Authorization": "Bearer " + sys.argv[2]})
with urllib.request.urlopen(req, timeout=2) as response:
    raise SystemExit(0 if response.status == 200 else 1)
PY
}

public_health_ok() {  # unauthenticated /health through tunnel must answer 401
  "$PYTHON_BIN" - "$1" <<'PY'
import sys, urllib.error, urllib.request
req = urllib.request.Request(sys.argv[1] + "/health",
    headers={"ngrok-skip-browser-warning": "1"})
try:
    urllib.request.urlopen(req, timeout=5)
    raise SystemExit(0)
except urllib.error.HTTPError as e:
    raise SystemExit(0 if e.code == 401 else 1)
except Exception:
    raise SystemExit(1)
PY
}

# Auto-reconnect failsafe: if bridge/tunnel dies, restart with backoff
# (5s -> 60s), key unchanged and back on the clipboard, READY
# re-printed. Ctrl+C is the only stop.
BACKOFF=5
while true; do
  : > "$BRIDGE_LOG"; : > "$TUNNEL_LOG"
  echo
  echo "== Starting bridge on 127.0.0.1:$PORT =="
  "$PYTHON_BIN" bridge.py >"$BRIDGE_LOG" 2>&1 &
  BRIDGE_PID=$!

  healthy=0
  for _ in $(seq 1 50); do
    kill -0 "$BRIDGE_PID" 2>/dev/null || break
    if health_ok; then healthy=1; break; fi
    sleep 0.2
  done

  URL=""
  if [[ "$healthy" == "1" ]]; then
    echo "== Starting $TUNNEL tunnel =="
    if [[ "$TUNNEL" == "cloudflare" ]]; then
      echo "No account needed. Hostname changes every restart; ngrok avoids that."
      cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$PORT" >"$TUNNEL_LOG" 2>&1 &
      PATTERN='https://[a-z0-9-]+\.trycloudflare\.com'
    else
      if [[ -n "$NGROK_DOMAIN" ]]; then
        ngrok http "$PORT" --url "https://$NGROK_DOMAIN" --log=stdout --log-format=json >"$TUNNEL_LOG" 2>&1 &
      else
        ngrok http "$PORT" --log=stdout --log-format=json >"$TUNNEL_LOG" 2>&1 &
      fi
      PATTERN='https://[a-z0-9.-]+\.ngrok(-free)?\.(app|dev)'
    fi
    TUNNEL_PID=$!
    for _ in $(seq 1 150); do
      kill -0 "$TUNNEL_PID" 2>/dev/null || break
      URL="$(grep -Eo "$PATTERN" "$TUNNEL_LOG" | head -1 || true)"
      [[ -n "$URL" ]] && break
      sleep 0.2
    done
  fi

  if [[ -n "$URL" ]]; then
    reachable=0
    for _ in $(seq 1 25); do
      if public_health_ok "$URL"; then reachable=1; break; fi
      sleep 0.5
    done
    if [[ "$reachable" == "1" ]]; then
      HOST_NAME="${URL#https://}"
      printf '%s' "$HOST_NAME" > "$KEY_DIR/tunnel-host.txt"
      printf '%s' "$API_KEY" | pbcopy
      echo
      echo "============================================================"
      echo "READY - tell Muse this hostname (not the API key):"
      echo "$HOST_NAME"
      echo "Full bridge URL: $URL/mcp"
      echo "The API key is on your clipboard for Muse's secure page."
      echo "Keep Studio and this terminal open. Ctrl+C stops bridge + tunnel."
      echo "If anything disconnects, this script auto-reconnects and re-prints READY."
      echo "============================================================"
      BACKOFF=5
      while kill -0 "$BRIDGE_PID" 2>/dev/null && kill -0 "$TUNNEL_PID" 2>/dev/null; do
        sleep 1
      done
      echo "Bridge or tunnel stopped - auto-reconnecting in ${BACKOFF}s (Ctrl+C to stop)..."
    else
      echo "Tunnel URL $URL did not reach the bridge (public /health check failed)." >&2
      tail -10 "$TUNNEL_LOG" >&2 || true
    fi
  else
    echo "Bridge/tunnel failed to start. Logs:" >&2
    tail -10 "$BRIDGE_LOG" >&2 || true
    tail -10 "$TUNNEL_LOG" >&2 || true
    echo "Retrying in ${BACKOFF}s (Ctrl+C to stop)..."
  fi

  cleanup
  BRIDGE_PID=""; TUNNEL_PID=""
  sleep "$BACKOFF"
  BACKOFF=$(( BACKOFF * 2 )); [[ $BACKOFF -gt 60 ]] && BACKOFF=60
done
