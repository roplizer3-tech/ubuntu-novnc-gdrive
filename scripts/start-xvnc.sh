#!/usr/bin/env bash
set -euo pipefail

unset TELEGRAM_API_ID TELEGRAM_API_HASH TELEGRAM_SESSION TELEGRAM_CHAT TELEGRAM_TEST_DIR VNC_PASSWORD BACKUP_NAME BACKUP_INTERVAL BACKUP_KEEP TAILSCALE_API_KEY TAILSCALE_AUTHKEY || true

if [ -f /run/secrets/runtime.env ]; then
  set -a
  # shellcheck disable=SC1091
  . /run/secrets/runtime.env
  set +a
fi

VNC_RESOLUTION="${VNC_RESOLUTION:-1280x720}"
VNC_FPS="${VNC_FPS:-30}"

rm -f /tmp/.X1-lock /tmp/.X11-unix/X1 || true

/usr/bin/Xvnc :1 \
  -geometry "$VNC_RESOLUTION" \
  -depth 24 \
  -dpi 96 \
  -localhost yes \
  -AlwaysShared=0 \
  -DisconnectClients=1 \
  -AcceptSetDesktopSize=1 \
  -FrameRate="$VNC_FPS" \
  -CompareFB=0 \
  -SendCutText=1 \
  -AcceptCutText=1 \
  -rfbauth /run/secrets/vncpasswd \
  -rfbport 5901 \
  -SecurityTypes VncAuth &
XVNC_PID=$!

for _ in $(seq 1 30); do
  if [ -S /tmp/.X11-unix/X1 ]; then
    break
  fi
  sleep 0.2
done

/system-init/scripts/xstartup &
XSTARTUP_PID=$!

trap 'kill "$XSTARTUP_PID" "$XVNC_PID" 2>/dev/null || true; exit 0' TERM INT

wait "$XVNC_PID"
