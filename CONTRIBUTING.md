# Contributing

Thanks for helping improve Muse Roblox MCP.

## Before opening a pull request

1. Keep the bridge read-only unless a change explicitly designs and documents a
   safe write-access model.
2. Do not weaken localhost binding, API-key authentication, or the tool allowlist.
3. Run the tests:

   ```bash
   python3 tests/test_bridge.py
   ```

4. Update the README when setup, configuration, or security behavior changes.
5. Never include API keys, private hostnames, place files, or account details.

## Bug reports

Include your OS, Python version, Studio version if known, the exact setup step
that failed, and sanitized terminal output. Remove keys and private hostnames.
