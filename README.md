<p align="center"><img src="assets/dev-district-logo.png" alt="Dev District" width="320"><br><a href="https://devdistrict.xyz">Website</a> | <a href="https://discord.gg/vb6ccYmbEn">Discord</a></p>

# Muse Roblox MCP

**Connect Muse to Roblox Studio — safely, read-only first.**

> **Can anyone connect with zero setup? No — and that's for your security.** Studio's MCP server only runs on your own computer, so no website or remote assistant can reach it until you start the local bridge and approve the connection. A truly zero-setup version would mean anyone could reach your Studio place. The easiest safe path is the one-click setup in Quick start below: run `setup-windows.ps1` on Windows or `setup-macos.sh` on macOS — that's as close to one-click as security allows.
> 
Roblox Studio's built-in MCP server runs locally on your computer over stdio. Muse runs somewhere else, so it cannot launch that local process directly. This project bridges the gap:

```text
Roblox Studio
    │  local stdio MCP
    ▼
bridge.py  (127.0.0.1:8765, API-key protected, read-only allowlist)
    │  Cloudflare Tunnel / ngrok HTTPS
    ▼
Muse  ── muse_client.py ──►  your Studio place
```

> **Status:** read-only by default. Muse can inspect your open place and read scripts. Write tools (`execute_luau`, `multi_edit`, `start_stop_play`) exist but are **off unless you deliberately start setup with `-AllowWrite` (Windows) / `--allow-write` (macOS)** — see Security. Publishing is never exposed.

## Why read-only?

Studio MCP is powerful. Depending on the tools exposed, an MCP client may be able to modify a place or execute code. This bridge therefore enforces a hard allowlist in two places — the bridge on your computer and the Muse-side client:

| Tool | What Muse can do |
| --- | --- |
| `list_roblox_studios` | See which Studio windows are open |
| `get_studio_state` | Check the current Studio/place state |
| `search_game_tree` | Search the place hierarchy |
| `inspect_instance` | Inspect an instance and its properties |
| `script_search` | Find scripts |
| `script_grep` | Search script contents |
| `script_read` | Read a script |
| `get_console_output` | Read Studio console output |

Everything else is blocked by default, including `execute_luau`, `multi_edit`, and play controls. `tools/list` is filtered too, so blocked tools are not advertised. With `--allow-write` those three write tools are advertised and pass; the Muse-side client still blocks them unless `BRIDGE_ALLOW_WRITE=1` is set for that call.

## Requirements

- Roblox Studio on **Windows or macOS**, updated, with a place open
- Python **3.10+**
- One tunnel option below (Cloudflare needs no account; ngrok needs a free account)
- Muse, with permission to save a custom connector credential

No Python packages need to be installed — the bridge and client use only the standard library.

## Quick start

### 1. Enable MCP in Roblox Studio

1. Update Roblox Studio and open your place.
2. Open **Assistant**.
3. Click **…** → **Settings** (older versions: **Manage MCP Servers**).
4. Open **MCP Servers**.
5. Turn on **Enable Studio as MCP server**.
6. Leave Studio and the place open.

### 2. Pick a tunnel

| Option | Account needed? | Hostname | Best for |
| --- | --- | --- | --- |
| **Cloudflare Quick Tunnel** (default) | No | Temporary; changes every restart | Fastest first setup |
| **ngrok** | Yes, free | Stable dev domain on your account | Reconnecting without changing Muse's saved host |
| **Local only** | No | `127.0.0.1` | Testing on the same computer; remote Muse cannot reach it |
| **Your own stable HTTPS hostname** | Depends | Stable | Advanced users with a named Cloudflare Tunnel, ngrok domain, or reverse proxy |

Cloudflare Quick Tunnels and ngrok create a public HTTPS URL that forwards to the bridge. The URL itself is **not** the password: every request still needs the bridge API key, failed authentication is rate-limited, and only read-only Studio tools can pass. Never port-forward port 8765 directly.

Install one tunnel tool:

- **Cloudflare:** Windows `winget install --id Cloudflare.cloudflared`; macOS `brew install cloudflared`
- **ngrok:** Windows `winget install ngrok -s msstore`; macOS `brew install ngrok`; then run `ngrok config add-authtoken <YOUR_TOKEN>` using the token from your ngrok dashboard. Never share that token.

### 3. Start the bridge

Clone or download this repository, then run the setup script for your OS.

#### Windows (PowerShell)

```powershell
git clone https://github.com/Mankey/muse-roblox-mcp.git
cd muse-roblox-mcp
.\setup-windows.ps1                 # Cloudflare (default)
.\setup-windows.ps1 -Tunnel ngrok   # ngrok (stable hostname, recommended)
.\setup-windows.ps1 -Tunnel ngrok -NgrokDomain your-name.ngrok-free.dev  # saved + reused
.\setup-windows.ps1 -Tunnel local   # same computer only
.\setup-windows.ps1 -AllowWrite     # opt-in write tools (read Security first)
```

If PowerShell blocks local scripts, run this once for the current window and try again:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
```

#### macOS (Terminal)

```bash
git clone https://github.com/Mankey/muse-roblox-mcp.git
cd muse-roblox-mcp
chmod +x setup-macos.sh
./setup-macos.sh                    # Cloudflare (default)
./setup-macos.sh --tunnel ngrok     # ngrok (stable hostname, recommended)
./setup-macos.sh --tunnel ngrok --ngrok-domain your-name.ngrok-free.dev  # saved + reused
./setup-macos.sh --tunnel local     # same computer only
./setup-macos.sh --allow-write      # opt-in write tools (read Security first)
```

The setup script:

- checks Studio MCP, Python, and your chosen tunnel tool;
- creates or reuses a long random API key;
- stores it outside the repo in `~/.muse-roblox-mcp/api-key.txt` with owner-only permissions;
- copies it to your clipboard for Muse's secure credential page;
- starts the bridge on `127.0.0.1:8765` (warm: Studio MCP initialized + tools cached at boot);
- starts the tunnel, verifies the public URL really reaches the bridge (`/health` self-check), and prints the hostname to give Muse;
- **auto-reconnects** if the bridge or tunnel dies: restart with backoff, same API key back on your clipboard, `READY` re-printed (new hostname on Cloudflare, same on ngrok). `Ctrl+C` is the only stop.

Leave the setup terminal and Studio open while you use the connection. Press `Ctrl+C` in the terminal to stop both the bridge and tunnel.

### 4. Connect Muse

Tell Muse something like:

> Connect to my Roblox Studio MCP bridge. My tunnel hostname is `example.trycloudflare.com`. Use the read-only client from Mankey/muse-roblox-mcp.

Muse will need to:

1. Save the bridge API key through Muse's **secure connector flow** — paste it only into that secure page, never into chat.
2. Register the full tunnel hostname for provider `custom.roblox-studio`, using Bearer authentication.
3. Save only the hostname (not the key) in:

   ```text
   ~/workspace/custom-connectors/custom.roblox-studio/config.json
   ```

   ```json
   {"host": "example.trycloudflare.com"}
   ```

4. Run a harmless read test:

   ```bash
   python3 muse_client.py call-tool list_roblox_studios
   python3 muse_client.py call-tool get_studio_state
   ```

The setup script prints the hostname and saves it in `~/.muse-roblox-mcp/tunnel-host.txt`. Share the **hostname only**. Never share the API key in chat, GitHub, screenshots, or issues.

> Cloudflare Quick Tunnel hostnames change every restart, so Muse's saved host/credential registration must be updated each session. Use ngrok's stable dev domain or your own stable hostname if you reconnect often.

## How it works

- `bridge.py` launches Studio's local MCP command:
  - Windows: `cmd.exe /c %LOCALAPPDATA%\Roblox\mcp.bat`
  - macOS: `/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP`
- It exposes MCP JSON-RPC over HTTP at `POST /mcp` and an authenticated `GET /health`.
- It binds only to `127.0.0.1`; Cloudflare Tunnel, ngrok, or your own HTTPS reverse proxy forwards to it.
- Requests require `Authorization: Bearer <key>` or `X-API-Key: <key>`.
- Request bodies are capped at 2 MB.
- Only `initialize`, `ping`, `tools/list`, `tools/call`, and notifications are accepted. `initialize`/`ping` are answered locally; notifications get `202` + empty body.
- `tools/call` is checked against the allowlist before anything reaches Studio. `tools/list` is cached for 5 minutes and refreshed in the background.
- **Fast-fail timeouts:** initialize 25s, read calls 30s, write/play 60s. A hung Studio MCP is killed (whole process tree) and restarted on the next call instead of hanging for minutes; the error includes the last Studio MCP log lines.
- Request bodies are read before any rejection, so a `401` cannot poison the tunnel's reused connection.
- `muse_client.py` is single-shot (1 HTTPS round trip per call), repeats the allowlist check on Muse's side, refuses redirects, retries transient tunnel drops for read calls only (never writes, never timeouts), and treats tunnel interstitial pages as plain errors.

## Configuration

The bridge reads these environment variables:

| Variable | Default | Purpose |
| --- | --- | --- |
| `BRIDGE_API_KEY` | required | Long random key, minimum 32 characters |
| `BRIDGE_PORT` | `8765` | Localhost port for the bridge |
| `BRIDGE_ALLOW_WRITE` | unset (read-only) | `1` enables `execute_luau`/`multi_edit`/`start_stop_play` |
| `BRIDGE_INIT_TIMEOUT` / `BRIDGE_CALL_TIMEOUT` / `BRIDGE_WRITE_TIMEOUT` | `25` / `30` / `60` | Fast-fail caps in seconds |
| `STUDIO_MCP_CMD` | OS default | JSON list overriding the Studio MCP command |

Example custom Studio command:

```bash
STUDIO_MCP_CMD='["/path/to/StudioMCP"]' \
BRIDGE_API_KEY='replace-with-a-long-random-key' \
python3 bridge.py
```

If you change `BRIDGE_PORT`, pass the same port to the setup script (`-Port` on Windows, `--port` on macOS).

## Security checklist

- ✅ Keep the bridge bound to localhost.
- ✅ Use Cloudflare Tunnel, ngrok, or a properly secured HTTPS reverse proxy — never router port-forwarding.
- ✅ Use a unique, long, random API key.
- ✅ Paste the key only into Muse's secure credential page.
- ✅ Keep Studio's place saved/versioned. This is essential with `--allow-write`: anyone with the key + hostname could then run Luau in your place, so treat that key like a password and stop the tunnel when done.
- ✅ Stop the bridge/tunnel when you are done; a stopped tunnel URL reaches nothing.
- ❌ Never commit `api-key.txt`, `.env` files, tunnel hostnames you consider private, or screenshots showing a key.
- ❌ Do not remove the allowlist unless you fully understand the Studio tools you are exposing.

To stop exposing the bridge, press `Ctrl+C` in the setup terminal. That stops both the tunnel and the bridge.

To rotate the key, delete `~/.muse-roblox-mcp/api-key.txt`, re-run setup, and save the new key in Muse.

## Troubleshooting

### “Roblox Studio MCP not found”

Update Studio, open a place, enable **Enable Studio as MCP server**, then re-run setup. On Windows the expected file is `%LOCALAPPDATA%\Roblox\mcp.bat`; on macOS it is `/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP`. If Studio is installed elsewhere, set `STUDIO_MCP_CMD`.

### Tunnel tool not found

Install `cloudflared` or `ngrok` using the commands in “Pick a tunnel”, open a new terminal so PATH refreshes, and re-run setup. For ngrok, also run `ngrok config add-authtoken <YOUR_TOKEN>` once.

### Muse cannot reach the hostname

Check that:

- Studio is open with MCP enabled;
- the bridge terminal is still running;
- the setup terminal printed a tunnel hostname and is still running;
- the saved hostname exactly matches the current tunnel hostname (Quick Tunnel names change every restart).

### `401 unauthorized`

The key saved in Muse does not match `~/.muse-roblox-mcp/api-key.txt`. Re-run setup to copy the current key, then update Muse's secure credential. Do not paste the key into chat.

### Tool blocked by bridge allowlist

That is expected for edit/execute/play tools in the default read-only mode. Restart setup with `-AllowWrite` / `--allow-write` only if you want Muse to edit and run code, and set `BRIDGE_ALLOW_WRITE=1` on the Muse-side client call too.

### Call timed out / bridge unreachable

The bridge fast-fails a hung Studio MCP in ~30s and restarts it; the error shows the last Studio MCP log lines. Check Studio is open with MCP enabled and only **one** MCP client is connected to Studio at a time. If the tunnel dropped, setup auto-reconnects and re-prints `READY` — on Cloudflare the hostname changes, so give Muse the new one (ngrok's stable domain avoids this).

## Advanced: stable hostname

- **ngrok:** the free account dev domain is reused automatically. Paid/custom domains can be passed manually with `ngrok http 8765 --url https://your-domain.example`.
- **Cloudflare named tunnel:** create a tunnel in your Cloudflare account, route your hostname to `http://127.0.0.1:8765`, and run it with your tunnel token. Keep the token secret; this repo's setup scripts do not store it.
- **Own server / reverse proxy:** terminate HTTPS on a server you control and proxy only to the bridge, keeping the API key and read-only allowlist enabled. An SSH reverse tunnel to your own VPS also works.

Whatever hostname you choose, give Muse that hostname and save the bridge key through Muse's secure flow for that exact host.

## Development

Run the mock-Studio test suite:

```bash
python3 tests/test_bridge.py
```

The tests verify local initialization, filtered/cached `tools/list`, an allowed read tool, write tools blocked by default and passing with `BRIDGE_ALLOW_WRITE=1`, bad-key rejection (including keep-alive connection-poisoning regression), notification handling, and fast-fail timeout with stderr tail + recovery.

## Limitations

- Windows and macOS only; Roblox Studio does not provide the same local MCP setup on Linux.
- Your computer, Studio, the tunnel, and the bridge must stay running.
- This is an unofficial community bridge. It is not affiliated with Roblox or Meta.
- The bridge has been tested against a mock Studio MCP server; real-Studio behavior can vary by Studio version and place state.

## Contributing

Issues and pull requests are welcome. Please do not include API keys, private hostnames, place files, or other secrets in reports. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
