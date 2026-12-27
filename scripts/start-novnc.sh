#!/usr/bin/env bash
set -euo pipefail

unset TELEGRAM_API_ID TELEGRAM_API_HASH TELEGRAM_SESSION TELEGRAM_CHAT TELEGRAM_TEST_DIR VNC_PASSWORD BACKUP_NAME BACKUP_INTERVAL BACKUP_KEEP TAILSCALE_API_KEY TAILSCALE_AUTHKEY || true

# WebSocket-to-VNC relay only; noVNC static assets are served directly by nginx
# (gzip + browser cache), which is much faster than Python's static file server.
exec /usr/bin/python3 -m websockify --heartbeat=30 127.0.0.1:6081 127.0.0.1:5901
