#!/usr/bin/env bash
set -euo pipefail

unset TELEGRAM_API_ID TELEGRAM_API_HASH TELEGRAM_SESSION TELEGRAM_CHAT TELEGRAM_TEST_DIR VNC_PASSWORD BACKUP_NAME BACKUP_INTERVAL BACKUP_KEEP TAILSCALE_API_KEY TAILSCALE_AUTHKEY || true

if [ -f /run/secrets/runtime.env ]; then
  set -a
  # shellcheck disable=SC1091
  . /run/secrets/runtime.env
  set +a
fi

VNC_QUALITY="${VNC_QUALITY:-6}"
VNC_COMPRESSION="${VNC_COMPRESSION:-2}"
VNC_RESIZE="${VNC_RESIZE:-scale}"

TARGET_URL="vnc.html?path=_novnc/websockify&autoconnect=true&resize=${VNC_RESIZE}&quality=${VNC_QUALITY}&compression=${VNC_COMPRESSION}&show_dot=true&reconnect=true&reconnect_delay=1500"
cat > /system-init/novnc/index.html <<EOF
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Ubuntu Desktop - noVNC</title>
  <meta http-equiv="refresh" content="0; url=${TARGET_URL}">
  <script>
    window.location.replace("${TARGET_URL}");
  </script>
</head>
<body style="background:#11111b;color:#cdd6f4;font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;">
  Redirecting to noVNC...
</body>
</html>
EOF

exec /usr/bin/python3 -m websockify --heartbeat=30 --web /system-init/novnc 127.0.0.1:6081 127.0.0.1:5901
