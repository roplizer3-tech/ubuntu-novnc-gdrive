#!/usr/bin/env bash
set -euo pipefail

unset TELEGRAM_API_ID TELEGRAM_API_HASH TELEGRAM_SESSION TELEGRAM_CHAT TELEGRAM_TEST_DIR \
  VNC_PASSWORD BACKUP_NAME BACKUP_INTERVAL BACKUP_KEEP TAILSCALE_API_KEY TAILSCALE_AUTHKEY || true

# Cookie-session login gate for KasmVNC. Credentials/secrets are read directly
# from /run/secrets/auth.json (mode 600) by the Python service.
exec /usr/bin/python3 /system-init/scripts/desktop_auth.py
