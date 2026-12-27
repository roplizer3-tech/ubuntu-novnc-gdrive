#!/usr/bin/env bash
set -u

[ -f /run/secrets/runtime.env ] && . /run/secrets/runtime.env
[ -f /run/secrets/tailscale.env ] && . /run/secrets/tailscale.env

PORT="${PORT:-6080}"
STATE_FILE="/var/lib/tailscale/tailscaled.state"
SOCK_FILE="/var/run/tailscale/tailscaled.sock"

if [ -z "${TAILSCALE_API_KEY:-}" ] && [ -z "${TAILSCALE_AUTHKEY:-}" ] && [ ! -s "$STATE_FILE" ]; then
  echo "[tailscale] No Tailscale credentials or saved state; staying in standby."
  exec sleep infinity
fi

mkdir -p /var/lib/tailscale /var/run/tailscale /run/tailscale

echo "[tailscale] Starting tailscaled (userspace-networking)..."
/system-init/bin/tailscaled \
  --tun=userspace-networking \
  --statedir=/var/lib/tailscale \
  --socket="$SOCK_FILE" \
  --socks5-server=127.0.0.1:1055 \
  --outbound-http-proxy-listen=127.0.0.1:1056 \
  >/var/log/tailscaled.log 2>&1 &
TAILSCALED_PID=$!

cleanup() {
  kill "$TAILSCALED_PID" 2>/dev/null || true
  wait "$TAILSCALED_PID" 2>/dev/null || true
}
trap cleanup TERM INT EXIT

for _ in $(seq 1 60); do
  [ -S "$SOCK_FILE" ] && break
  if ! kill -0 "$TAILSCALED_PID" 2>/dev/null; then
    echo "[tailscale] ERROR: tailscaled exited unexpectedly." >&2
    cat /var/log/tailscaled.log >&2 || true
    exit 1
  fi
  sleep 0.5
done

if [ ! -S "$SOCK_FILE" ]; then
  echo "[tailscale] ERROR: Timed out waiting for tailscaled socket." >&2
  exit 1
fi

TS_BIN="/system-init/bin/tailscale"

# Allow brief initialization if existing state is present
BACKEND_STATE=""
for _ in $(seq 1 10); do
  BACKEND_STATE="$("$TS_BIN" --socket="$SOCK_FILE" status --json 2>/dev/null | jq -r '.BackendState // empty' 2>/dev/null || true)"
  if [ -n "$BACKEND_STATE" ] && [ "$BACKEND_STATE" != "Starting" ]; then
    break
  fi
  sleep 0.5
done

UP_ARGS=(--accept-dns=false)
if [ -n "${TAILSCALE_HOSTNAME:-}" ]; then
  UP_ARGS+=(--hostname="$TAILSCALE_HOSTNAME")
fi

if [ "$BACKEND_STATE" != "Running" ]; then
  AUTH_KEY="${TAILSCALE_AUTHKEY:-}"
  if [ -z "$AUTH_KEY" ] && [ -n "${TAILSCALE_API_KEY:-}" ]; then
    echo "[tailscale] Minting preauthorized auth key via Tailscale API..."
    KEY_JSON="$(curl -fsSL -u "${TAILSCALE_API_KEY}:" -X POST \
      -H "Content-Type: application/json" \
      -d '{"capabilities":{"devices":{"create":{"reusable":false,"ephemeral":false,"preauthorized":true}}},"expirySeconds":3600,"description":"ubuntu-novnc-telegram"}' \
      "https://api.tailscale.com/api/v2/tailnet/-/keys" 2>/dev/null || true)"
    AUTH_KEY="$(printf '%s' "$KEY_JSON" | jq -r '.key // empty' 2>/dev/null || true)"
    unset KEY_JSON
    if [ -z "$AUTH_KEY" ]; then
      echo "[tailscale] ERROR: Failed to mint Tailscale auth key via API." >&2
    fi
  fi

  UP_ARGS+=(--reset)
  if [ -n "$AUTH_KEY" ]; then
    "$TS_BIN" --socket="$SOCK_FILE" up --auth-key="$AUTH_KEY" "${UP_ARGS[@]}" >/var/log/tailscale-up.log 2>&1 || {
      cat /var/log/tailscale-up.log >&2 || true
    }
    unset AUTH_KEY
  else
    "$TS_BIN" --socket="$SOCK_FILE" up "${UP_ARGS[@]}" >/var/log/tailscale-up.log 2>&1 || {
      cat /var/log/tailscale-up.log >&2 || true
    }
  fi
else
  if [ -n "${TAILSCALE_HOSTNAME:-}" ]; then
    "$TS_BIN" --socket="$SOCK_FILE" up "${UP_ARGS[@]}" >/dev/null 2>&1 || true
  fi
fi

# Wait for Tailscale IPv4 address
TS_IP=""
for _ in $(seq 1 60); do
  TS_IP="$("$TS_BIN" --socket="$SOCK_FILE" ip -4 2>/dev/null | head -n1 | tr -d '\r\n' || true)"
  [ -n "$TS_IP" ] && break
  sleep 0.5
done

# Wait for local Nginx before configuring Funnel
for _ in $(seq 1 40); do
  if curl -s -o /dev/null "http://127.0.0.1:${PORT}/_novnc/v17/vnc.html"; then
    break
  fi
  sleep 0.5
done

FUNNEL_ON="false"
case "${TAILSCALE_FUNNEL:-false}" in
  true|TRUE|1|yes|YES)
    echo "[tailscale] Configuring Tailscale Funnel -> http://127.0.0.1:${PORT} ..."
    if ! "$TS_BIN" --socket="$SOCK_FILE" funnel --bg --yes "http://127.0.0.1:${PORT}" >/var/log/tailscale-funnel.log 2>&1; then
      "$TS_BIN" --socket="$SOCK_FILE" funnel --bg "http://127.0.0.1:${PORT}" >>/var/log/tailscale-funnel.log 2>&1 || true
    fi
    cat /var/log/tailscale-funnel.log || true
    FUNNEL_ON="true"
    ;;
esac

TS_DNS="$("$TS_BIN" --socket="$SOCK_FILE" status --json 2>/dev/null | jq -r '.Self.DNSName // empty' 2>/dev/null | sed 's/\.$//' || true)"
TS_DIRECT_URL=""
TS_FUNNEL_URL=""
TS_PROXY_URL=""

NOVNC_QUERY="path=_novnc/websockify&autoconnect=true&resize=${VNC_RESIZE:-scale}&quality=${VNC_QUALITY:-5}&compression=${VNC_COMPRESSION:-5}"

if [ -n "$TS_IP" ]; then
  TS_DIRECT_URL="http://${TS_IP}:${PORT}/_novnc/v17/vnc.html?${NOVNC_QUERY}"
fi

if [ -n "$TS_DNS" ] && [ "$FUNNEL_ON" = "true" ]; then
  TS_FUNNEL_URL="https://${TS_DNS}/_novnc/v17/vnc.html?${NOVNC_QUERY}"
  TS_PROXY_URL="https://${TS_DNS}/_proxy/"
fi

cat > /run/tailscale/info.env <<EOF
TS_IP='${TS_IP}'
TS_DNS='${TS_DNS}'
TS_DIRECT_URL='${TS_DIRECT_URL}'
TS_FUNNEL_URL='${TS_FUNNEL_URL}'
TS_PROXY_URL='${TS_PROXY_URL}'
EOF
chmod 644 /run/tailscale/info.env

echo "[tailscale] Tailscale IP : ${TS_IP:-pending}"
echo "[tailscale] Tailscale DNS: ${TS_DNS:-pending}"
[ -n "$TS_DIRECT_URL" ] && echo "[tailscale] Direct URL   : $TS_DIRECT_URL"
[ -n "$TS_FUNNEL_URL" ] && echo "[tailscale] Funnel URL   : $TS_FUNNEL_URL"

wait "$TAILSCALED_PID"
