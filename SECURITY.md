# Security

This bridge can expose information about an open Roblox Studio place to an
authenticated client through a public tunnel URL. Treat the API key like a password.

## Safe operation

- Keep the bridge bound to `127.0.0.1`.
- Expose it only through Cloudflare Tunnel, ngrok, or a secured HTTPS reverse proxy. Never use public port-forwarding.
- A tunnel URL is not a password; the API key and tool allowlist are the protection.
- Read-only is the default. `--allow-write` / `-AllowWrite` additionally exposes `execute_luau`, `multi_edit`, and `start_stop_play`: anyone with the key and hostname could then run code in your open place. Enable it only on a hostname you control, keep the place saved/versioned, and stop the tunnel when done.
- Never commit or share `api-key.txt`.
- Paste the key only into Muse's secure credential flow.
- Stop the bridge and tunnel when not in use.
- Rotate the key immediately if it may have been exposed.

## Reporting a vulnerability

Please open a GitHub issue with a minimal description and reproduction steps.
Do not include API keys, private tunnel hostnames, place files, account
details, or other secrets. If the issue is actively exploitable, avoid posting
full exploit details until a fix is available.
