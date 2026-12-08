#!/usr/bin/env bash
set -euo pipefail

RCLONE_BIN="/system-init/bin/rclone"
RCLONE_CONF="/run/secrets/rclone.conf"
BACKUP_ENV="/run/secrets/backup.env"
PERSIST_DIR="/persist"
META_DIR="/run/persist-meta"
LOCK_FILE="/run/backup.lock"

if [ -f "$BACKUP_ENV" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$BACKUP_ENV"
  set +a
fi

GDRIVE_REMOTE="${GDRIVE_REMOTE:-gdrive}"
GDRIVE_FOLDER="${GDRIVE_FOLDER:-ubuntu-novnc-backups}"
BACKUP_NAME="${BACKUP_NAME:-default}"
BACKUP_INTERVAL="${BACKUP_INTERVAL:-10800}"

REMOTE_BASE="${GDRIVE_REMOTE}:${GDRIVE_FOLDER}"
REMOTE_ARCHIVE="${REMOTE_BASE}/${BACKUP_NAME}.tar.zst"
REMOTE_TMP="${REMOTE_ARCHIVE}.tmp"

has_rclone_config() {
  [ -s "$RCLONE_CONF" ]
}

sync_etc_to_persist() {
  mkdir -p "${PERSIST_DIR}/etc"
  tar -C /etc --exclude=resolv.conf --exclude=hostname --exclude=hosts -cf - . \
    | tar -C "${PERSIST_DIR}/etc" -xf -
}

do_restore() {
  if ! has_rclone_config; then
    echo "[gdrive-persist] No Google Drive credentials configured; skipping restore."
    return 0
  fi

  local found
  found="$("$RCLONE_BIN" lsf --config "$RCLONE_CONF" "$REMOTE_ARCHIVE" 2>/dev/null || true)"
  if [ -z "$found" ]; then
    echo "[gdrive-persist] No existing backup '${BACKUP_NAME}.tar.zst' found on ${REMOTE_BASE}; starting fresh."
    return 0
  fi

  echo "[gdrive-persist] Restoring '${REMOTE_ARCHIVE}' to ${PERSIST_DIR}..."
  mkdir -p "$PERSIST_DIR"
  if "$RCLONE_BIN" cat --config "$RCLONE_CONF" --buffer-size 4M "$REMOTE_ARCHIVE" \
      | tar -I zstd -xf - -C "$PERSIST_DIR"; then
    date -Is > /run/last_restore
    echo "[gdrive-persist] Restore complete."
  else
    echo "[gdrive-persist] Restore failed." >&2
    return 1
  fi
}

do_backup() {
  if ! has_rclone_config; then
    echo "[gdrive-persist] No Google Drive credentials configured; skipping backup."
    return 0
  fi

  exec 200>"$LOCK_FILE"
  if ! flock -n 200; then
    echo "[gdrive-persist] Another backup is already running; skipping."
    return 0
  fi

  local TAR_RC=0
  local RCLONE_RC=0

  if [ -d "$PERSIST_DIR" ] && [ "$(stat -c %d /)" != "$(stat -c %d "$PERSIST_DIR")" ]; then
    echo "[gdrive-persist] Syncing /etc and streaming backup to '${REMOTE_ARCHIVE}'..."
    sync_etc_to_persist

    "$RCLONE_BIN" mkdir --config "$RCLONE_CONF" "$REMOTE_BASE" >/dev/null 2>&1 || true

    set +e
    tar --warning=no-file-changed --ignore-failed-read \
      -I 'zstd -T0 -3' -cf - -C "$PERSIST_DIR" . \
      | "$RCLONE_BIN" rcat --config "$RCLONE_CONF" \
          --buffer-size 4M --transfers 1 --drive-chunk-size 16M \
          "$REMOTE_TMP"
    PIPE_RCS=("${PIPESTATUS[@]}")
    TAR_RC="${PIPE_RCS[0]:-1}"
    RCLONE_RC="${PIPE_RCS[1]:-1}"
    set -e
  else
    echo "[gdrive-persist] Streaming real-directory backup to '${REMOTE_ARCHIVE}'..."
    mkdir -p "$META_DIR" /var/lib/tailscale
    if [ ! -f "${META_DIR}/.image_version" ]; then
      cp -a /system-init/.image_version "${META_DIR}/.image_version" 2>/dev/null || echo "v2.10" > "${META_DIR}/.image_version"
    fi

    "$RCLONE_BIN" mkdir --config "$RCLONE_CONF" "$REMOTE_BASE" >/dev/null 2>&1 || true

    set +e
    tar --warning=no-file-changed --ignore-failed-read \
      -I 'zstd -T0 -3' -cf - \
      --exclude='./etc/resolv.conf' \
      --exclude='./etc/hostname' \
      --exclude='./etc/hosts' \
      -C "$META_DIR" ./.image_version \
      -C / \
      ./usr ./root ./home ./opt ./var/lib/apt ./var/lib/dpkg ./var/lib/tailscale ./etc \
      | "$RCLONE_BIN" rcat --config "$RCLONE_CONF" \
          --buffer-size 4M --transfers 1 --drive-chunk-size 16M \
          "$REMOTE_TMP"
    PIPE_RCS=("${PIPESTATUS[@]}")
    TAR_RC="${PIPE_RCS[0]:-1}"
    RCLONE_RC="${PIPE_RCS[1]:-1}"
    set -e
  fi

  if { [ "$TAR_RC" -eq 0 ] || [ "$TAR_RC" -eq 1 ]; } && [ "$RCLONE_RC" -eq 0 ]; then
    "$RCLONE_BIN" moveto --config "$RCLONE_CONF" "$REMOTE_TMP" "$REMOTE_ARCHIVE"
    date -Is > /run/last_backup
    echo "[gdrive-persist] Backup saved atomically to '${REMOTE_ARCHIVE}'."
  else
    "$RCLONE_BIN" deletefile --config "$RCLONE_CONF" "$REMOTE_TMP" >/dev/null 2>&1 || true
    echo "[gdrive-persist] Backup upload failed (tar=${TAR_RC}, rclone=${RCLONE_RC}); previous backup preserved." >&2
    return 1
  fi
}

do_daemon() {
  echo "[gdrive-persist] Daemon started (interval: ${BACKUP_INTERVAL}s, target: ${REMOTE_ARCHIVE})."
  while true; do
    sleep "$BACKUP_INTERVAL"
    do_backup || true
  done
}

do_status() {
  echo "Target archive : ${REMOTE_ARCHIVE}"
  echo "Backup interval: ${BACKUP_INTERVAL}s"
  if has_rclone_config; then
    echo "Credentials    : configured (${RCLONE_CONF})"
  else
    echo "Credentials    : NOT configured (set RCLONE_CONFIG_BASE64 or GDRIVE_TOKEN)"
  fi
  if [ -f /run/last_restore ]; then
    echo "Last restore   : $(cat /run/last_restore)"
  else
    echo "Last restore   : none"
  fi
  if [ -f /run/last_backup ]; then
    echo "Last backup    : $(cat /run/last_backup)"
  else
    echo "Last backup    : none yet"
  fi
}

case "${1:-}" in
  restore) do_restore ;;
  backup)  do_backup ;;
  daemon)  do_daemon ;;
  status)  do_status ;;
  *)
    echo "Usage: $0 {restore|backup|daemon|status}" >&2
    exit 1
    ;;
esac
