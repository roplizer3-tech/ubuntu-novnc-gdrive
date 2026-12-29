#!/usr/bin/env bash
set -euo pipefail

PYTHON_BIN="/usr/bin/python3"
HELPER="/system-init/scripts/telegram_persist.py"
TELEGRAM_ENV="/run/secrets/telegram.env"
PERSIST_DIR="/persist"
META_DIR="/run/persist-meta"
LOCK_FILE="/run/backup.lock"
LOG_TAG="[telegram-persist]"

if [ -f "$TELEGRAM_ENV" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$TELEGRAM_ENV"
  set +a
fi

TELEGRAM_CHAT="${TELEGRAM_CHAT:-me}"
BACKUP_NAME="${BACKUP_NAME:-default}"
BACKUP_INTERVAL="${BACKUP_INTERVAL:-43200}"
BACKUP_KEEP="${BACKUP_KEEP:-1}"

REMOTE_ARCHIVE="${BACKUP_NAME}.tar.zst"

is_configured() {
  if [ -n "${TELEGRAM_TEST_DIR:-}" ]; then
    return 0
  fi
  [ -n "${TELEGRAM_API_ID:-}" ] && [ -n "${TELEGRAM_API_HASH:-}" ] && [ -n "${TELEGRAM_SESSION:-}" ]
}

run_helper() {
  "$PYTHON_BIN" "$HELPER" "$@"
}

sync_etc_to_persist() {
  mkdir -p "${PERSIST_DIR}/etc"
  tar -C /etc --exclude=resolv.conf --exclude=hostname --exclude=hosts -cf - . \
    | tar -C "${PERSIST_DIR}/etc" -xf -
}

do_restore() {
  if ! is_configured; then
    echo "$LOG_TAG No Telegram credentials configured; skipping restore."
    return 0
  fi

  local tmp rc=0
  tmp="$(mktemp /tmp/telegram-restore.XXXXXX.tar.zst)"

  set +e
  run_helper download "$REMOTE_ARCHIVE" "$tmp"
  rc=$?
  set -e

  if [ "$rc" -eq 3 ]; then
    echo "$LOG_TAG No existing backup '${REMOTE_ARCHIVE}' found in chat '${TELEGRAM_CHAT}'; starting fresh."
    rm -f "$tmp"
    return 0
  fi
  if [ "$rc" -ne 0 ]; then
    echo "$LOG_TAG Restore download failed (exit ${rc}); continuing with current state." >&2
    rm -f "$tmp"
    return 1
  fi

  echo "$LOG_TAG Restoring '${REMOTE_ARCHIVE}' to ${PERSIST_DIR}..."
  mkdir -p "$PERSIST_DIR"

  local rcs zrc trc
  set +e
  zstd -dc "$tmp" | tar -xf - -C "$PERSIST_DIR"
  rcs=("${PIPESTATUS[@]}")
  set -e
  zrc="${rcs[0]:-1}"
  trc="${rcs[1]:-1}"
  rm -f "$tmp"

  if [ "$zrc" -ne 0 ] || [ "$trc" -ne 0 ]; then
    echo "$LOG_TAG Restore failed (zstd=${zrc}, tar=${trc})." >&2
    return 1
  fi

  date -Is > /run/last_restore
  echo "$LOG_TAG Restore complete."
}

do_backup() {
  if ! is_configured; then
    echo "$LOG_TAG No Telegram credentials configured; skipping backup."
    return 0
  fi

  exec 200>"$LOCK_FILE"
  if ! flock -n 200; then
    echo "$LOG_TAG Another backup is already running; skipping."
    return 0
  fi

  local tmp tar_rc=0 upload_rc=0
  tmp="$(mktemp /tmp/telegram-backup.XXXXXX.tar.zst)"
  local excludes=(
    --exclude='./etc/resolv.conf'
    --exclude='./etc/hostname'
    --exclude='./etc/hosts'
    --exclude='./root/.cache'
    --exclude='./root/.npm'
    --exclude='./root/.local/share/Trash'
    --exclude='./var/lib/apt/lists'
  )

  if [ -d "$PERSIST_DIR" ] && [ "$(stat -c %d /)" != "$(stat -c %d "$PERSIST_DIR")" ]; then
    echo "$LOG_TAG Syncing /etc and archiving ${PERSIST_DIR} -> '${REMOTE_ARCHIVE}'..."
    sync_etc_to_persist
    printf '%s\n' "v2-full" > "${PERSIST_DIR}/.backup_format"
    set +e
    tar --warning=no-file-changed --ignore-failed-read \
      "${excludes[@]}" \
      -I 'zstd -T2 -3' -cf "$tmp" -C "$PERSIST_DIR" .
    tar_rc=$?
    set -e
  else
    echo "$LOG_TAG Archiving full system state -> '${REMOTE_ARCHIVE}'..."
    mkdir -p "$META_DIR" /var/lib/tailscale
    if [ ! -f "${META_DIR}/.image_version" ]; then
      cp -a /system-init/.image_version "${META_DIR}/.image_version" 2>/dev/null || echo "v5.0.1-kali" > "${META_DIR}/.image_version"
    fi
    printf '%s\n' "v2-full" > "${META_DIR}/.backup_format"
    local paths=()
    local d
    for d in usr root home opt etc srv boot media mnt var/lib var/log var/spool var/local var/opt var/mail; do
      if [ -e "/$d" ]; then
        paths+=("./$d")
      fi
    done
    set +e
    tar --warning=no-file-changed --ignore-failed-read \
      "${excludes[@]}" \
      -I 'zstd -T2 -3' -cf "$tmp" \
      -C "$META_DIR" ./.image_version ./.backup_format \
      -C / "${paths[@]}"
    tar_rc=$?
    set -e
  fi

  if { [ "$tar_rc" -ne 0 ] && [ "$tar_rc" -ne 1 ]; } || [ ! -s "$tmp" ]; then
    echo "$LOG_TAG Backup archive creation failed (tar=${tar_rc}); previous backup preserved." >&2
    rm -f "$tmp"
    return 1
  fi

  local size_h
  size_h="$(du -h "$tmp" | cut -f1)"
  echo "$LOG_TAG Uploading archive (${size_h}) to Telegram chat '${TELEGRAM_CHAT}' as '${REMOTE_ARCHIVE}'..."
  set +e
  run_helper upload "$tmp" "$REMOTE_ARCHIVE"
  upload_rc=$?
  set -e
  rm -f "$tmp"

  if [ "$upload_rc" -ne 0 ]; then
    echo "$LOG_TAG Backup upload failed (exit ${upload_rc}); previous backup preserved." >&2
    return 1
  fi

  date -Is > /run/last_backup
  echo "$LOG_TAG Backup saved to Telegram as '${REMOTE_ARCHIVE}'."
}

do_daemon() {
  echo "$LOG_TAG Daemon started (interval: ${BACKUP_INTERVAL}s, chat: ${TELEGRAM_CHAT}, archive: ${REMOTE_ARCHIVE})."
  while true; do
    sleep "$BACKUP_INTERVAL"
    do_backup || true
  done
}

do_status() {
  echo "Target chat    : ${TELEGRAM_CHAT}"
  echo "Archive name   : ${REMOTE_ARCHIVE}"
  echo "Backup interval: ${BACKUP_INTERVAL}s"
  echo "Backups kept   : ${BACKUP_KEEP}"
  if [ -n "${TELEGRAM_TEST_DIR:-}" ]; then
    echo "Credentials    : local test dir (${TELEGRAM_TEST_DIR})"
  elif [ -n "${TELEGRAM_API_ID:-}" ] && [ -n "${TELEGRAM_API_HASH:-}" ] && [ -n "${TELEGRAM_SESSION:-}" ]; then
    echo "Credentials    : configured (Telegram MTProto session)"
  else
    echo "Credentials    : NOT configured (set TELEGRAM_API_ID, TELEGRAM_API_HASH, TELEGRAM_SESSION, TELEGRAM_CHAT)"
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
