#!/usr/bin/env bash
set -euo pipefail

unset RCLONE_CONFIG_BASE64 GDRIVE_TOKEN VNC_PASSWORD || true

if [ -f /run/secrets/runtime.env ]; then
  set -a
  # shellcheck disable=SC1091
  . /run/secrets/runtime.env
  set +a
fi

PORT="${PORT:-6080}"
exec /usr/bin/python3 -m websockify --web /system-init/novnc "$PORT" 127.0.0.1:5901
