#!/usr/bin/env bash
set -euo pipefail

unset TELEGRAM_API_ID TELEGRAM_API_HASH TELEGRAM_SESSION TELEGRAM_CHAT TELEGRAM_TEST_DIR \
  VNC_PASSWORD BACKUP_NAME BACKUP_INTERVAL BACKUP_KEEP TAILSCALE_API_KEY TAILSCALE_AUTHKEY || true

if [ -f /run/secrets/runtime.env ]; then
  set -a
  # shellcheck disable=SC1091
  . /run/secrets/runtime.env
  set +a
fi

# Repair stale TigerVNC binaries/units restored from pre-v4.2 snapshots.
/system-init/scripts/fix-desktop-runtime.sh

VNC_RESOLUTION="${VNC_RESOLUTION:-1280x720}"
VNC_FPS="${VNC_FPS:-30}"
case "$VNC_RESOLUTION" in
  [0-9]*x[0-9]*) ;;
  *) VNC_RESOLUTION="1280x720" ;;
esac
W="${VNC_RESOLUTION%x*}"
H="${VNC_RESOLUTION#*x}"
case "$W$H" in
  *[!0-9]*|'') VNC_RESOLUTION="1280x720"; W=1280; H=720 ;;
esac
case "$VNC_FPS" in
  ''|*[!0-9]*) VNC_FPS=30 ;;
esac
if [ "$VNC_FPS" -lt 5 ]; then VNC_FPS=5; fi
if [ "$VNC_FPS" -gt 60 ]; then VNC_FPS=60; fi

export HOME=/root
mkdir -p /root/.vnc /tmp/.X11-unix
chmod 1777 /tmp/.X11-unix
rm -f /tmp/.X1-lock /tmp/.X11-unix/X1 /root/.vnc/*.pid /root/.vnc/passwd 2>/dev/null || true

# Managed KasmVNC config and session startup script (refreshed every boot).
sed -e "s|__VNC_WIDTH__|${W}|g" \
    -e "s|__VNC_HEIGHT__|${H}|g" \
    -e "s|__VNC_FPS__|${VNC_FPS}|g" \
    /system-init/config/kasmvnc/kasmvnc.yaml > /root/.vnc/kasmvnc.yaml
chmod 600 /root/.vnc/kasmvnc.yaml
install -m 0755 /system-init/scripts/xstartup /root/.vnc/xstartup

if [ ! -f /run/secrets/kasmpasswd ]; then
  echo "[kasmvnc] ERROR: /run/secrets/kasmpasswd is missing." >&2
  exit 1
fi
# The launcher reads its BasicAuth users from $HOME/.kasmpasswd; refresh it
# from the boot-generated secret so a restored snapshot can never leave a stale hash.
install -m 0600 /run/secrets/kasmpasswd /root/.kasmpasswd

exec /usr/bin/kasmvncserver :1 -geometry "$VNC_RESOLUTION" -depth 24 -fg
