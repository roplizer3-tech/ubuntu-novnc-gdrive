#!/usr/bin/env bash
set -euo pipefail

# Never leak application secrets into the desktop session or the agent.
unset TELEGRAM_API_ID TELEGRAM_API_HASH TELEGRAM_SESSION TELEGRAM_CHAT TELEGRAM_TEST_DIR \
  VNC_PASSWORD BACKUP_NAME BACKUP_INTERVAL BACKUP_KEEP TAILSCALE_API_KEY TAILSCALE_AUTHKEY || true

if [ -f /run/secrets/runtime.env ]; then
  set -a
  # shellcheck disable=SC1091
  . /run/secrets/runtime.env
  set +a
fi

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
# Xvfb works best with even dimensions; keep the desktop inside sane bounds.
W=$(( W / 2 * 2 ))
H=$(( H / 2 * 2 ))
if [ "$W" -lt 640 ]; then W=640; fi
if [ "$H" -lt 360 ]; then H=360; fi
if [ "$W" -gt 2560 ]; then W=2560; fi
if [ "$H" -gt 1600 ]; then H=1600; fi
VNC_RESOLUTION="${W}x${H}"

case "$VNC_FPS" in
  ''|*[!0-9]*) VNC_FPS=30 ;;
esac
if [ "$VNC_FPS" -lt 5 ]; then VNC_FPS=5; fi
if [ "$VNC_FPS" -gt 60 ]; then VNC_FPS=60; fi

# Optional encoder tuning (defaults chosen for 2 vCPU / 2 GiB containers:
# single-thread ultrafast Main keeps ~30 fps encode times well under budget;
# IDR frames are produced on demand for new clients, 0 = no periodic IDR).
VDESK_PRESET="${VDESK_PRESET:-ultrafast}"
VDESK_CRF="${VDESK_CRF:-22}"
VDESK_MAXRATE_KBPS="${VDESK_MAXRATE_KBPS:-6000}"
VDESK_THREADS="${VDESK_THREADS:-1}"
VDESK_KEYINT="${VDESK_KEYINT:-0}"
VDESK_PORT="${VDESK_PORT:-6090}"

DISPLAY_NUM="${VDESK_DISPLAY:-:1}"
export HOME=/root
mkdir -p /root/.vnc /tmp/.X11-unix
chmod 1777 /tmp/.X11-unix

# Refresh the session startup script from the image on every boot.
install -m 0755 /system-init/scripts/xstartup /root/.vnc/xstartup

# Clean up leftovers from a previous (crashed) instance.
pkill -x vdesk-agent 2>/dev/null || true
pkill -x Xvfb 2>/dev/null || true
sleep 0.2
DISP_NUM="${DISPLAY_NUM#:}"
DISP_NUM="${DISP_NUM%%.*}"
rm -f "/tmp/.X${DISP_NUM}-lock" "/tmp/.X11-unix/X${DISP_NUM}" 2>/dev/null || true

XVFB_PID=""
SESSION_PID=""
AGENT_PID=""
cleanup() {
  trap - EXIT TERM INT
  if [ -n "$AGENT_PID" ]; then kill "$AGENT_PID" 2>/dev/null || true; fi
  if [ -n "$SESSION_PID" ]; then kill "$SESSION_PID" 2>/dev/null || true; fi
  if [ -n "$XVFB_PID" ]; then kill "$XVFB_PID" 2>/dev/null || true; fi
  wait 2>/dev/null || true
}
trap cleanup EXIT TERM INT

echo "[vdesk] starting Xvfb ${DISPLAY_NUM} ${W}x${H}x24"
Xvfb "$DISPLAY_NUM" -screen 0 "${W}x${H}x24" -dpi 96 -nolisten tcp -ac \
  +extension DAMAGE +extension MIT-SHM +extension XFIXES +extension XTEST +extension RANDR \
  -noreset >/dev/null 2>&1 &
XVFB_PID=$!

X_OK=0
for _ in $(seq 1 75); do
  if ! kill -0 "$XVFB_PID" 2>/dev/null; then
    echo "[vdesk] ERROR: Xvfb exited during startup" >&2
    exit 1
  fi
  if DISPLAY="$DISPLAY_NUM" xdpyinfo >/dev/null 2>&1; then
    X_OK=1
    break
  fi
  sleep 0.2
done
if [ "$X_OK" != "1" ]; then
  echo "[vdesk] ERROR: Xvfb did not become ready on ${DISPLAY_NUM}" >&2
  exit 1
fi

echo "[vdesk] starting XFCE session"
DISPLAY="$DISPLAY_NUM" /root/.vnc/xstartup &
SESSION_PID=$!
sleep 1

echo "[vdesk] starting vdesk-agent on 127.0.0.1:${VDESK_PORT}"
/system-init/bin/vdesk-agent \
  --display "$DISPLAY_NUM" \
  --listen "127.0.0.1:${VDESK_PORT}" \
  --fps "$VNC_FPS" \
  --preset "$VDESK_PRESET" \
  --crf "$VDESK_CRF" \
  --maxrate "$VDESK_MAXRATE_KBPS" \
  --threads "$VDESK_THREADS" \
  --keyint "$VDESK_KEYINT" &
AGENT_PID=$!

# If the agent exits (crash or stop), tear the display down so the supervisor
# can restart the whole unit cleanly.
set +e
wait "$AGENT_PID"
RC=$?
set -e
AGENT_PID=""
echo "[vdesk] agent exited with status ${RC}; stopping display"
exit "$RC"
