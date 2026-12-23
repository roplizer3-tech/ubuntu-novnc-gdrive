#!/usr/bin/env bash
set -euo pipefail

unset TELEGRAM_API_ID TELEGRAM_API_HASH TELEGRAM_SESSION TELEGRAM_CHAT TELEGRAM_TEST_DIR VNC_PASSWORD BACKUP_NAME BACKUP_INTERVAL BACKUP_KEEP TAILSCALE_API_KEY TAILSCALE_AUTHKEY || true

if [ -f /run/secrets/runtime.env ]; then
  set -a
  # shellcheck disable=SC1091
  . /run/secrets/runtime.env
  set +a
fi

PORT="${PORT:-6080}"
VNC_QUALITY="${VNC_QUALITY:-6}"
VNC_COMPRESSION="${VNC_COMPRESSION:-2}"
VNC_RESIZE="${VNC_RESIZE:-scale}"

mkdir -p /etc/nginx/conf.d /etc/port-gateway /var/log/nginx /var/lib/nginx/body
chown -R www-data:www-data /var/log/nginx /var/lib/nginx

sed -e "s|__PORT__|${PORT}|g" \
    -e "s|__VNC_QUALITY__|${VNC_QUALITY}|g" \
    -e "s|__VNC_COMPRESSION__|${VNC_COMPRESSION}|g" \
    -e "s|__VNC_RESIZE__|${VNC_RESIZE}|g" \
    /system-init/gateway/nginx.conf.template > /etc/nginx/nginx.conf

/usr/bin/python3 /system-init/gateway/port_gateway.py render
/usr/sbin/nginx -t

exec /usr/sbin/nginx -g "daemon off;"
