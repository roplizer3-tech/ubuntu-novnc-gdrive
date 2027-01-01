#!/usr/bin/env bash
set -euo pipefail

BOOT_START="$SECONDS"
echo "[entrypoint] Booting container..."
mkdir -p /run/secrets /run/cproc /run/gateway /run/persist-meta /persist /run/systemd-user-pids /var/log/systemd-user
rm -f /run/session-restore-done /run/session-keeper.pid /run/session-keeper.out 2>/dev/null || true
chmod 700 /run/secrets
chmod 755 /run/cproc
chown root:www-data /run/gateway
chmod 750 /run/gateway

# 1. Isolate secrets in /run/secrets (chmod 600)
echo "[entrypoint] Preparing Telegram persistence configuration..."
cat > /run/secrets/telegram.env <<EOF
TELEGRAM_API_ID='${TELEGRAM_API_ID:-}'
TELEGRAM_API_HASH='${TELEGRAM_API_HASH:-}'
TELEGRAM_SESSION='${TELEGRAM_SESSION:-}'
TELEGRAM_CHAT='${TELEGRAM_CHAT:-me}'
TELEGRAM_TEST_DIR='${TELEGRAM_TEST_DIR:-}'
BACKUP_NAME='${BACKUP_NAME:-default}'
BACKUP_INTERVAL='${BACKUP_INTERVAL:-43200}'
BACKUP_KEEP='${BACKUP_KEEP:-1}'
BACKUP_PART_BYTES='${BACKUP_PART_BYTES:-}'
BACKUP_ENABLED='${BACKUP_ENABLED:-true}'
EOF
chmod 600 /run/secrets/telegram.env
if [ -z "${TELEGRAM_API_ID:-}" ] || [ -z "${TELEGRAM_API_HASH:-}" ] || [ -z "${TELEGRAM_SESSION:-}" ]; then
  if [ -z "${TELEGRAM_TEST_DIR:-}" ]; then
    echo "[entrypoint] WARNING: Telegram persistence is not configured (TELEGRAM_API_ID/TELEGRAM_API_HASH/TELEGRAM_SESSION missing)." >&2
  fi
fi

VNC_PASS="${VNC_PASSWORD:-}"
if [ -z "$VNC_PASS" ]; then
  VNC_PASS="ubuntu1234"
  echo "[entrypoint] WARNING: VNC_PASSWORD not set; using default temporary password." >&2
fi

cat > /run/secrets/runtime.env <<EOF
VNC_RESOLUTION='${VNC_RESOLUTION:-1280x720}'
VNC_FPS='${VNC_FPS:-60}'
VNC_QUALITY='${VNC_QUALITY:-5}'
VNC_COMPRESSION='${VNC_COMPRESSION:-5}'
VNC_RESIZE='${VNC_RESIZE:-scale}'
PORT='${PORT:-6080}'
ISOLATE_RESOURCES='${ISOLATE_RESOURCES:-true}'
EXTRA_ROUTES='${EXTRA_ROUTES:-}'
EOF
chmod 600 /run/secrets/runtime.env

cat > /run/secrets/tailscale.env <<EOF
TAILSCALE_API_KEY='${TAILSCALE_API_KEY:-}'
TAILSCALE_AUTHKEY='${TAILSCALE_AUTHKEY:-}'
TAILSCALE_HOSTNAME='${TAILSCALE_HOSTNAME:-}'
TAILSCALE_FUNNEL='${TAILSCALE_FUNNEL:-false}'
EOF
chmod 600 /run/secrets/tailscale.env

# Unset secrets from main environment before restoring/launching services
unset TELEGRAM_API_ID TELEGRAM_API_HASH TELEGRAM_SESSION TELEGRAM_CHAT TELEGRAM_TEST_DIR \
  BACKUP_NAME BACKUP_INTERVAL BACKUP_KEEP \
  VNC_PASSWORD TAILSCALE_API_KEY TAILSCALE_AUTHKEY

# 2. Restore /persist from Telegram if a backup is available.
# The restore is staged and swapped atomically, so a failure leaves the previous
# /persist untouched. We log loudly and record the failure instead of silently
# booting on a half-restored tree.
echo "[entrypoint] Checking Telegram restore..."
RESTORE_RC=0
/system-init/scripts/telegram-persist.sh restore || RESTORE_RC=$?
if [ "$RESTORE_RC" -ne 0 ]; then
  echo "[entrypoint] WARNING: Telegram restore failed (code ${RESTORE_RC}). Existing /persist kept untouched; booting with current state." >&2
  date -Is > /run/restore_failed
else
  rm -f /run/restore_failed
fi

# 3. Persist /usr and system directories (real directories on same FS, symlinks only if separate /persist mount)
echo "[entrypoint] Preparing persistent directories..."
IMAGE_VER="$(cat /system-init/.image_version 2>/dev/null || echo 'v6.0.0-vdesk')"
PERSIST_VER="$(cat /persist/.image_version 2>/dev/null || echo '')"
SAME_FS="false"
if [ "$(stat -c %d /)" = "$(stat -c %d /persist)" ]; then
  SAME_FS="true"
fi

# One-time distro migration: pre-v5 snapshots are Ubuntu 24.04 (v4.x) and
# contain Ubuntu /usr, /etc, dpkg/apt databases and Openbox/noVNC configs.
# Restoring those over Kali would create a broken hybrid system, so keep user
# data (/root, /home, /opt) and the Tailscale node identity, and let the Kali
# base supply a clean /usr, /etc, dpkg and apt database.
if [ "$SAME_FS" = "true" ] && [ -d /persist/usr ] && [ "${PERSIST_VER#v5.}" = "$PERSIST_VER" ]; then
  echo "[entrypoint] Legacy Ubuntu snapshot (${PERSIST_VER:-unknown}) detected; migrating user data to Kali Linux base..."
  rm -rf /persist/tailscale-state.keep
  if [ -d /persist/var/lib/tailscale ]; then
    mkdir -p /persist/tailscale-state.keep
    cp -a /persist/var/lib/tailscale/. /persist/tailscale-state.keep/
  fi
  rm -rf /persist/usr /persist/var /persist/etc /persist/.image_version
  mkdir -p /persist/var/lib/tailscale
  if [ -d /persist/tailscale-state.keep ]; then
    cp -a /persist/tailscale-state.keep/. /persist/var/lib/tailscale/
    rm -rf /persist/tailscale-state.keep
  fi
  PERSIST_VER=""
fi

# Snapshot base-image accounts before /persist/etc overwrites /etc
mkdir -p /run/base-etc
cp -a /etc/passwd /run/base-etc/passwd
cp -a /etc/group /run/base-etc/group

if [ -f /persist/.backup_format ] && [ "$(cat /persist/.backup_format 2>/dev/null)" = "v2-full" ]; then
  # Full-system snapshot v2: all persistent system state (whole /var/lib,
  # service logs/spools, /srv, /boot, ...). /var/cache, /var/tmp, /run, /tmp,
  # /system-init and pseudo filesystems stay out of the archive by design.
  PERSIST_DIRS=(
    "/root"
    "/home"
    "/opt"
    "/var/lib"
    "/var/log"
    "/var/spool"
    "/var/local"
    "/var/opt"
    "/var/mail"
    "/srv"
    "/boot"
  )
else
  # Backward-compatible layout for pre-v2 archives (only selected /var/lib subdirs).
  PERSIST_DIRS=(
    "/root"
    "/home"
    "/opt"
    "/var/lib/apt"
    "/var/lib/dpkg"
    "/var/lib/tailscale"
  )
fi

if [ "$SAME_FS" = "true" ]; then
  if [ -d /persist/usr ]; then
    if [ "$IMAGE_VER" != "$PERSIST_VER" ]; then
      echo "[entrypoint] Upgrading /persist/usr to ${IMAGE_VER} (non-destructive)..."
      cp -a --update=none /usr/. /persist/usr/
    fi
    mv /usr /usr.bak
    /persist/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2 \
      --library-path /persist/usr/lib/x86_64-linux-gnu \
      /persist/usr/bin/mv /persist/usr /usr
    rm -rf /usr.bak
  fi

  for dir in "${PERSIST_DIRS[@]}"; do
    target="/persist${dir}"
    if [ -e "$target" ]; then
      rm -rf "$dir"
      mkdir -p "$(dirname "$dir")"
      mv "$target" "$dir"
    else
      mkdir -p "$dir"
    fi
  done

  if [ -d /persist/etc ]; then
    tar -C /persist/etc --exclude=resolv.conf --exclude=hostname --exclude=hosts -cf - . \
      | tar -C /etc -xf -
    rm -rf /persist/etc
  fi

  echo "$IMAGE_VER" > /run/persist-meta/.image_version
  rm -rf /persist/var /persist/.image_version /persist/.backup_format 2>/dev/null || true
else
  # ---------------------------------------------------------------------
  # Real volume mounted at /persist: keep the whole mutable system tree on
  # it, so the container behaves like a distro installed on a real disk.
  # ---------------------------------------------------------------------
  if [ ! -e /persist/usr ]; then
    echo "[entrypoint] Seeding /persist/usr from image..."
    cp -a /usr /persist/usr
    echo "$IMAGE_VER" > /persist/.image_version
  elif [ "$IMAGE_VER" != "$PERSIST_VER" ]; then
    echo "[entrypoint] Upgrading /persist/usr to ${IMAGE_VER} (non-destructive)..."
    cp -a --update=none /usr/. /persist/usr/
    echo "$IMAGE_VER" > /persist/.image_version
  fi

  if [ ! -L /usr ]; then
    mv /usr /usr.bak
    /persist/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2 \
      --library-path /persist/usr/lib/x86_64-linux-gnu \
      /persist/usr/bin/ln -sfn /persist/usr /usr
    rm -rf /usr.bak
  fi

  # Every mutable top-level directory is a symlink onto the volume. /var and
  # /tmp are included as whole trees (not selected subdirectories), so
  # packages, logs, caches, web roots, temp files, etc. all persist.
  for dir in /root /home /opt /srv /boot /mnt /media /var /tmp; do
    target="/persist${dir}"
    if [ -L "$dir" ]; then
      continue
    fi
    if [ ! -e "$target" ]; then
      echo "[entrypoint] Seeding $target from image..."
      mkdir -p "$(dirname "$target")"
      if [ -d "$dir" ]; then
        cp -a "$dir" "$target"
      else
        mkdir -p "$target"
      fi
    elif [ "$IMAGE_VER" != "$PERSIST_VER" ]; then
      # Image upgrade: bring in new defaults without clobbering user data.
      # Legacy volumes kept /var/lib/{apt,dpkg,tailscale} as symlinks into
      # /persist/var; --update=none skips those existing targets.
      cp -a --update=none "$dir/." "$target/" 2>/dev/null || true
    fi
    rm -rf "$dir"
    mkdir -p "$(dirname "$dir")"
    ln -sfn "$target" "$dir"
  done

  # /tmp persists like a disk install, but runtime sockets and locks from the
  # previous boot must not survive (X11, ICE, font server, XDG runtime dir).
  if [ -d /persist/tmp ]; then
    rm -rf /persist/tmp/.X11-unix /persist/tmp/.ICE-unix /persist/tmp/.font-unix \
      /persist/tmp/.XIM-unix /persist/tmp/.Test-unix /persist/tmp/.X*-lock \
      /persist/tmp/runtime-root 2>/dev/null || true
    mkdir -p /persist/tmp/.X11-unix /persist/tmp/runtime-root
    chmod 1777 /persist/tmp /persist/tmp/.X11-unix
    chmod 700 /persist/tmp/runtime-root
  fi

  # /etc cannot be a symlink (the runtime bind-mounts /etc/hosts, /etc/hostname
  # and /etc/resolv.conf inside it). Seed it once, overlay persisted values on
  # every boot, then etc-persist.service mirrors every live change.
  if [ -x /system-init/scripts/etc-persist.py ]; then
    /system-init/scripts/etc-persist.py --overlay || true
  fi
  command -v ldconfig >/dev/null 2>&1 && ldconfig >/dev/null 2>&1 || true

  cp -a /persist/.image_version /run/persist-meta/.image_version 2>/dev/null || echo "$IMAGE_VER" > /run/persist-meta/.image_version
  rm -f /persist/.backup_format 2>/dev/null || true
fi

# Apply the configured timezone after /etc is restored so TZ wins over
# persisted values and is mirrored back by etc-persist.
if [ -n "${TZ:-}" ] && [ -f "/usr/share/zoneinfo/${TZ}" ]; then
  ln -sfn "/usr/share/zoneinfo/${TZ}" /etc/localtime
  echo "$TZ" > /etc/timezone
fi

# Reconcile any new system groups/users from base image missing in restored /etc
while IFS=: read -r gname _ gid _; do
  [ -z "${gname:-}" ] && continue
  if ! getent group "$gname" >/dev/null 2>&1; then
    # Regular desktop groups keep their uid/gid (vdesk = 1000); system groups
    # get a system gid.
    if [ "${gid:-0}" -ge 1000 ] 2>/dev/null; then
      groupadd -g "$gid" "$gname" 2>/dev/null || groupadd "$gname" 2>/dev/null || true
    else
      groupadd -r "$gname" 2>/dev/null || true
    fi
  fi
done < /run/base-etc/group

while IFS=: read -r uname _ uid gid _ uhome ushell; do
  [ -z "${uname:-}" ] && continue
  if ! getent passwd "$uname" >/dev/null 2>&1; then
    gname="$(awk -F: -v g="$gid" '$3==g {print $1; exit}' /run/base-etc/group)"
    if [ "${uid:-0}" -ge 1000 ] 2>/dev/null; then
      # Real login user (vdesk): keep uid 1000 when it is free, otherwise take
      # the next free uid (old Ubuntu-based snapshots already used 1000 for
      # their "ubuntu" account). The session resolves the uid at runtime.
      if getent passwd "$uid" >/dev/null 2>&1; then
        last_uid="$(awk -F: '$3>=1000 && $3<60000 {print $3}' /etc/passwd | sort -n | tail -1)"
        uid=$(( ${last_uid:-999} + 1 ))
        echo "[entrypoint] uid ${uid} for ${uname} (uid in image was taken)"
      fi
      if [ -n "$gname" ] && getent group "$gname" >/dev/null 2>&1; then
        useradd -m -u "$uid" -g "$gname" -d "${uhome:-/home/$uname}" -s "${ushell:-/bin/bash}" "$uname" || true
      else
        useradd -m -u "$uid" -U -d "${uhome:-/home/$uname}" -s "${ushell:-/bin/bash}" "$uname" || true
      fi
    elif [ -n "$gname" ] && getent group "$gname" >/dev/null 2>&1; then
      useradd -r -g "$gname" -d "${uhome:-/nonexistent}" -s "${ushell:-/usr/sbin/nologin}" -M "$uname" 2>/dev/null || true
    else
      useradd -r -d "${uhome:-/nonexistent}" -s "${ushell:-/usr/sbin/nologin}" -M "$uname" 2>/dev/null || true
    fi
  fi
done < /run/base-etc/passwd
rm -rf /run/base-etc

# v9: give the desktop its own unprivileged user and migrate the old /root
# desktop data once (see scripts/migrate-v9.sh).
if [ -x /system-init/scripts/migrate-v9.sh ]; then
  /system-init/scripts/migrate-v9.sh || true
fi

# Guard against orphaned entries in dpkg statoverride
if [ -f /var/lib/dpkg/statoverride ]; then
  tmp_so="$(mktemp)"
  while IFS=' ' read -r so_user so_group so_mode so_path; do
    [ -z "${so_user:-}" ] && continue
    if getent passwd "$so_user" >/dev/null 2>&1 && getent group "$so_group" >/dev/null 2>&1; then
      printf '%s %s %s %s\n' "$so_user" "$so_group" "$so_mode" "$so_path" >> "$tmp_so"
    else
      echo "[entrypoint] Removing orphaned dpkg statoverride entry: $so_user $so_group $so_mode $so_path"
    fi
  done < /var/lib/dpkg/statoverride
  mv "$tmp_so" /var/lib/dpkg/statoverride
  chmod 644 /var/lib/dpkg/statoverride
fi

# 6. Ensure nginx & gateway dirs, simulated systemd tools, CLI helpers, and units
mkdir -p /etc/nginx/conf.d /etc/port-gateway /var/log/nginx /var/lib/nginx/body /run/systemd-user-pids /var/log/systemd-user /root/.config/systemd/user/default.target.wants
chown -R www-data:www-data /var/log/nginx /var/lib/nginx

# 5b. Desktop login secrets. Generated after the Telegram restore so stale
# copies restored from /etc or /run can never override the fresh values. The
# browser authenticates with VNC_PASSWORD via desktop-auth (signed cookie
# session); Nginx verifies /desk/ and /desk/ws with auth_request, while the
# vdesk-agent stays loopback-only on 127.0.0.1:6090. htpasswd is still used
# by port-gateway for optional per-route BasicAuth.
/usr/bin/python3 -c '
import base64, hashlib, sys
pw = sys.argv[1].encode("utf-8")
h = "{SHA}" + base64.b64encode(hashlib.sha1(pw).digest()).decode("ascii")
with open("/run/gateway/htpasswd", "w", encoding="utf-8") as f:
    f.write(f"admin:{h}\nroot:{h}\n")
' "$VNC_PASS"
chown root:www-data /run/gateway/htpasswd
chmod 640 /run/gateway/htpasswd

printf '%s' "$VNC_PASS" | /usr/bin/python3 -c '
import json, os, secrets, sys
pw = sys.stdin.read()
data = {"password": pw, "cookie_secret": secrets.token_hex(32)}
# A password changed in the setup wizard is stored hashed under /persist and
# wins over the VNC_PASSWORD default on every boot.
override = "/persist/vdesk/auth.json"
try:
    with open(override, "r", encoding="utf-8") as f:
        saved = json.load(f)
    if isinstance(saved.get("password_hash"), str) and saved["password_hash"]:
        data.pop("password", None)
        data["password_hash"] = saved["password_hash"]
except (OSError, ValueError):
    pass
with open("/run/secrets/auth.json", "w", encoding="utf-8") as f:
    json.dump(data, f)
'
chmod 600 /run/secrets/auth.json

# Drop KasmVNC (pre-v6) backend credentials / nginx include if restored from a
# snapshot; vdesk needs no extra backend secret.
rm -f /run/secrets/kasmpasswd /run/secrets/vncpasswd /etc/nginx/conf.d/kasm_auth.inc
unset VNC_PASS

ln -sfn /system-init/bin/systemctl /usr/bin/systemctl
ln -sfn /system-init/bin/systemctl3-core.py /system-init/bin/systemctl3.py
ln -sfn /system-init/bin/systemctl3-core.py /usr/bin/systemctl3.py
ln -sfn /system-init/bin/busctl /usr/bin/busctl
ln -sfn /system-init/bin/loginctl /usr/bin/loginctl

cat > /etc/profile.d/user-paths.sh <<'EOF'
for d in "$HOME/.openclaw/bin" "$HOME/.local/bin" "$HOME/.npm-global/bin"; do
  if [ -d "$d" ] && [[ ":$PATH:" != *":$d:"* ]]; then
    export PATH="$d:$PATH"
  fi
done
EOF
chmod 644 /etc/profile.d/user-paths.sh
ln -sfn /system-init/bin/journalctl /usr/bin/journalctl
ln -sfn /system-init/bin/systemd-tmpfiles /usr/bin/systemd-tmpfiles
ln -sfn /system-init/bin/systemd-sysusers /usr/bin/systemd-sysusers
ln -sfn /system-init/bin/hostnamectl /usr/bin/hostnamectl
ln -sfn /system-init/bin/timedatectl /usr/bin/timedatectl
ln -sfn /system-init/bin/sys-status /usr/local/bin/sys-status
ln -sfn /system-init/bin/route /usr/local/bin/route
ln -sfn /system-init/gateway/port_gateway.py /usr/local/bin/port-gateway
ln -sfn /system-init/bin/tailscale /usr/bin/tailscale
ln -sfn /system-init/bin/tailscaled /usr/sbin/tailscaled
if [ -x /usr/bin/python3.15 ]; then
  ln -sfn /usr/bin/python3.15 /usr/local/bin/python3
  ln -sfn /usr/bin/python3.15 /usr/local/bin/python
fi

cat > /usr/local/bin/backup-now <<'EOF'
#!/usr/bin/env bash
BACKUP_FORCE=1 exec /system-init/scripts/telegram-persist.sh backup
EOF
chmod +x /usr/local/bin/backup-now

cat > /usr/local/bin/backup-status <<'EOF'
#!/usr/bin/env bash
exec /system-init/scripts/telegram-persist.sh status
EOF
chmod +x /usr/local/bin/backup-status

if [ "${ISOLATE_RESOURCES:-true}" = "true" ]; then
  touch /run/cproc/enabled
  cat > /etc/profile.d/cproc-isolation.sh <<'EOF'
if [ -f /run/cproc/enabled ] && [ -f /system-init/lib/libcgroup_proc.so ]; then
  export LD_PRELOAD=/system-init/lib/libcgroup_proc.so
fi
EOF
  chmod 644 /etc/profile.d/cproc-isolation.sh
else
  rm -f /run/cproc/enabled /etc/profile.d/cproc-isolation.sh
fi

mkdir -p /etc/systemd/system/multi-user.target.wants
# Repair stale units/files from older snapshots (KasmVNC/TigerVNC/noVNC units,
# legacy nginx/e2scrub units) and refresh the linker cache for new libraries.
/system-init/scripts/fix-desktop-runtime.sh
BACKUP_ENABLED_EFFECTIVE="${BACKUP_ENABLED:-true}"
for unit in /system-init/units/*.service /system-init/units/*.timer; do
  [ -f "$unit" ] || continue
  base="$(basename "$unit")"
  # Core units are managed by the image; always refresh them on boot.
  cp -af "$unit" "/etc/systemd/system/${base}"
  if [ "$base" = "telegram-backup.service" ] && [ "$BACKUP_ENABLED_EFFECTIVE" != "true" ]; then
    /system-init/bin/systemctl disable "$base" >/dev/null 2>&1 || true
    continue
  fi
  if [ "$base" = "etc-persist.service" ] && [ "$SAME_FS" = "true" ]; then
    /system-init/bin/systemctl disable "$base" >/dev/null 2>&1 || true
    continue
  fi
  /system-init/bin/systemctl enable "$base" >/dev/null 2>&1 || true
done

# 6a. Re-apply first-run setup choices. The wizard stores them in
# /persist/vdesk/setup.json; /etc/hostname is not part of the persisted /etc,
# so the device name and timezone are restored explicitly on every boot.
if [ -f /persist/vdesk/setup.json ]; then
  eval "$(/usr/bin/python3 - <<'PY'
import json, shlex
try:
    with open('/persist/vdesk/setup.json', 'r', encoding='utf-8') as fh:
        data = json.load(fh)
except Exception:
    data = {}
for key in ('hostname', 'timezone'):
    value = data.get(key) or ''
    if isinstance(value, str) and value:
        print(f"SETUP_{key.upper()}={shlex.quote(value)}")
PY
)"
  if [ -n "${SETUP_HOSTNAME:-}" ]; then
    printf '%s\n' "$SETUP_HOSTNAME" > /etc/hostname 2>/dev/null || true
    hostname "$SETUP_HOSTNAME" 2>/dev/null || true
  fi
  if [ -n "${SETUP_TIMEZONE:-}" ] && [ -f "/usr/share/zoneinfo/${SETUP_TIMEZONE}" ]; then
    printf '%s\n' "$SETUP_TIMEZONE" > /etc/timezone 2>/dev/null || true
    ln -sfn "/usr/share/zoneinfo/${SETUP_TIMEZONE}" /etc/localtime 2>/dev/null || true
  fi
fi

# 6b. Apply the Miserable_Xfce look (config files + xfconf channels) before the
# session starts, so xfconfd loads the theme settings on first run.
if [ -x /system-init/scripts/apply-miserable-ui.sh ]; then
  VDESK_HOME=/home/vdesk HOME=/home/vdesk /system-init/scripts/apply-miserable-ui.sh files >/dev/null 2>&1 || true
  chown -R vdesk:vdesk /home/vdesk 2>/dev/null || true
fi

# Persist every /etc change the entrypoint itself made during boot, then keep
# watching live changes with etc-persist.service.
if [ -x /system-init/scripts/etc-persist.py ] && [ "$SAME_FS" != "true" ]; then
  /system-init/scripts/etc-persist.py --sync >/dev/null 2>&1 || true
fi

# 7. Start services via simulated systemd
echo "[entrypoint] Starting simulated systemd services..."
/system-init/bin/systemctl start cproc-sync.service
sleep 1
if [ "$SAME_FS" != "true" ]; then
  /system-init/bin/systemctl start etc-persist.service || true
fi
START_UNITS="vdesk.service vdesk-sandbox.service desktop-auth.service port-gateway.service desk-bridge.service gateway-nginx.service tailscale.service"
if [ "$BACKUP_ENABLED_EFFECTIVE" = "true" ]; then
  START_UNITS="$START_UNITS telegram-backup.service"
else
  echo "[entrypoint] BACKUP_ENABLED=${BACKUP_ENABLED_EFFECTIVE}: telegram-backup.service will not start."
fi
/system-init/bin/systemctl start $START_UNITS

# Start any additional user-enabled system units
for want in /etc/systemd/system/multi-user.target.wants/*.service; do
  [ -e "$want" ] || continue
  unit_name="$(basename "$want")"
  case "$unit_name" in
    cproc-sync.service|vdesk.service|desktop-auth.service|port-gateway.service|desk-bridge.service|gateway-nginx.service|nginx.service|e2scrub_reap.service|tailscale.service|telegram-backup.service|etc-persist.service) continue ;;
    *) /system-init/bin/systemctl start "$unit_name" || true ;;
  esac
done

# Start any enabled user-scope units (~/.config/systemd/user/*.service)
for uwant in /root/.config/systemd/user/*.wants/*.service; do
  [ -e "$uwant" ] || continue
  uunit="$(basename "$uwant")"
  /system-init/bin/systemctl --user start "$uunit" || true
done

echo "[entrypoint] All services started in $((SECONDS - BOOT_START))s."

WATCHDOG_PID=""

cleanup() {
  echo "[entrypoint] Caught shutdown signal; running final backup..."
  if [ -n "${WATCHDOG_PID:-}" ]; then
    kill "$WATCHDOG_PID" 2>/dev/null || true
  fi
  if [ -x /system-init/scripts/session-keeper.py ] && [ -S /tmp/.X11-unix/X1 ]; then
    VD_UID="$(id -u vdesk 2>/dev/null || echo 1000)"
    HOME=/home/vdesk DESK_USER=vdesk DISPLAY=:1 XDG_RUNTIME_DIR="/run/user/${VD_UID}" \
      DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${VD_UID}/bus" \
      python3 /system-init/scripts/session-keeper.py --snapshot >/dev/null 2>&1 || true
  fi
  if [ "${BACKUP_ENABLED_EFFECTIVE:-true}" = "true" ]; then
    /system-init/scripts/telegram-persist.sh backup || true
  fi
  /system-init/bin/systemctl stop tailscale.service gateway-nginx.service desk-bridge.service port-gateway.service desktop-auth.service vdesk.service telegram-backup.service cproc-sync.service etc-persist.service || true
  exit 0
}
trap cleanup TERM INT

# 8. Lightweight service supervisor (restarts crashed units with backoff)
echo "[entrypoint] Starting service watchdog..."
python3 /system-init/scripts/service-watchdog.py &
WATCHDOG_PID=$!
wait "$WATCHDOG_PID" || true
