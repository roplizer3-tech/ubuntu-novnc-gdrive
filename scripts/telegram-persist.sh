#!/usr/bin/env bash
set -euo pipefail

PYTHON_BIN="/usr/bin/python3"
HELPER="/system-init/scripts/telegram_persist.py"
TELEGRAM_ENV="/run/secrets/telegram.env"
PERSIST_DIR="/persist"
META_DIR="/run/persist-meta"
LOCK_FILE="/run/backup.lock"
HISTORY_FILE="/var/log/backup-history.jsonl"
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
BACKUP_INITIAL_DELAY="${BACKUP_INITIAL_DELAY:-300}"
BACKUP_ENABLED="${BACKUP_ENABLED:-true}"

REMOTE_ARCHIVE="${BACKUP_NAME}.tar.zst"
export BACKUP_IMAGE_VERSION="$(cat /system-init/.image_version 2>/dev/null || echo unknown)"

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

record_history() {
  # record_history <status> <duration_s> <size_bytes> [detail]
  local status="$1" dur="${2:-0}" size="${3:-0}" detail="${4:-}"
  [ -d "$(dirname "$HISTORY_FILE")" ] || return 0
  printf '{"ts":"%s","status":"%s","duration_s":%s,"size":%s,"detail":"%s"}\n' \
    "$(date -Is)" "$status" "$dur" "$size" "$detail" >> "$HISTORY_FILE" 2>/dev/null || true
}

# Exit codes: 0 ok, 3 no backup (fresh start), 4 verification failed, 5 extract failed, 1 download failed.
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
  if [ "$rc" -eq 4 ]; then
    echo "$LOG_TAG Restore aborted: archive failed integrity verification (sha256/manifest mismatch)." >&2
    rm -f "$tmp"
    return 4
  fi
  if [ "$rc" -ne 0 ]; then
    echo "$LOG_TAG Restore download failed (exit ${rc}); continuing with current state." >&2
    rm -f "$tmp"
    return 1
  fi

  echo "$LOG_TAG Restoring '${REMOTE_ARCHIVE}' to ${PERSIST_DIR} (staged)..."
  local staging="${PERSIST_DIR}.restore"
  rm -rf "$staging"
  mkdir -p "$staging"

  local rcs zrc trc
  set +e
  zstd -dc "$tmp" | tar -xf - -C "$staging"
  rcs=("${PIPESTATUS[@]}")
  set -e
  zrc="${rcs[0]:-1}"
  trc="${rcs[1]:-1}"
  rm -f "$tmp"

  if [ "$zrc" -ne 0 ] || [ "$trc" -ne 0 ]; then
    echo "$LOG_TAG Restore failed while extracting (zstd=${zrc}, tar=${trc}); previous state kept." >&2
    rm -rf "$staging"
    return 5
  fi

  # Atomic swap: the previous /persist stays untouched until the new tree is ready.
  local old="${PERSIST_DIR}.old"
  rm -rf "$old"
  if [ -e "$PERSIST_DIR" ] && mv "$PERSIST_DIR" "$old" 2>/dev/null; then
    if ! mv "$staging" "$PERSIST_DIR"; then
      echo "$LOG_TAG Could not activate restored tree; rolling back." >&2
      mv "$old" "$PERSIST_DIR" 2>/dev/null || true
      rm -rf "$staging"
      return 5
    fi
    rm -rf "$old"
  else
    # /persist is a mount point (or rename failed): copy in place as a fallback.
    if ! cp -a "$staging/." "$PERSIST_DIR/"; then
      echo "$LOG_TAG Could not copy restored tree into ${PERSIST_DIR}." >&2
      rm -rf "$staging"
      return 5
    fi
    rm -rf "$staging"
  fi

  date -Is > /run/last_restore
  echo "$LOG_TAG Restore complete."
}

# True when something under the backed-up paths changed since the last good backup.
# Volatile caches and log directories are ignored so that routine log rotation
# does not trigger a full backup on every tick.
changed_since_last_backup() {
  local marker="/run/last_backup"
  [ -f "$marker" ] || return 0
  local d
  for d in /usr /root /home /opt /etc /srv /boot /var/lib /var/spool /var/local /var/opt /var/mail; do
    [ -e "$d" ] || continue
    if [ -n "$(find "$d" -xdev \
        \( -name .cache -o -name .npm -o -name Trash -o -name logs -o -path '*/apt/lists' \) -prune -o \
        -newer "$marker" -print -quit 2>/dev/null)" ]; then
      return 0
    fi
  done
  return 1
}

do_backup() {
  if [ "${BACKUP_ENABLED}" != "true" ]; then
    echo "$LOG_TAG Backup disabled (BACKUP_ENABLED=${BACKUP_ENABLED}); skipping."
    return 0
  fi
  if ! is_configured; then
    echo "$LOG_TAG No Telegram credentials configured; skipping backup."
    return 0
  fi

  exec 200>"$LOCK_FILE"
  if ! flock -n 200; then
    echo "$LOG_TAG Another backup is already running; skipping."
    return 75
  fi

  if [ "${BACKUP_FORCE:-0}" != "1" ] && ! changed_since_last_backup; then
    echo "$LOG_TAG No changes since the last backup; skipping."
    record_history "skipped" 0 0 "no-changes"
    return 75
  fi

  local started tmp tar_rc=0 upload_rc=0
  started="$(date +%s)"
  tmp="$(mktemp /tmp/telegram-backup.XXXXXX.tar.zst)"
  local excludes=(
    --exclude='./etc/resolv.conf'
    --exclude='./etc/hostname'
    --exclude='./etc/hosts'
    --exclude='./root/.cache'
    --exclude='./root/.npm'
    --exclude='./root/.local/share/Trash'
    --exclude='./var/lib/apt/lists'
    --exclude='*/Cache'
    --exclude='*/Code Cache'
    --exclude='*/GPUCache'
    --exclude='*/DawnCache'
    --exclude='*/DawnGraphiteCache'
    --exclude='*/DawnWebGPUCache'
    --exclude='*/Service Worker/CacheStorage'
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
    for d in usr root home opt etc srv boot var/lib var/log var/spool var/local var/opt var/mail; do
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
    record_history "failed" "$(( $(date +%s) - started ))" 0 "tar=${tar_rc}"
    return 1
  fi

  local size size_h
  size="$(stat -c %s "$tmp")"
  size_h="$(du -h "$tmp" | cut -f1)"
  echo "$LOG_TAG Uploading archive (${size_h}) to Telegram chat '${TELEGRAM_CHAT}' as '${REMOTE_ARCHIVE}'..."
  set +e
  run_helper upload "$tmp" "$REMOTE_ARCHIVE"
  upload_rc=$?
  set -e
  rm -f "$tmp"

  if [ "$upload_rc" -ne 0 ]; then
    echo "$LOG_TAG Backup upload failed (exit ${upload_rc}); previous backup preserved." >&2
    record_history "failed" "$(( $(date +%s) - started ))" "$size" "upload=${upload_rc}"
    return 1
  fi

  date -Is > /run/last_backup
  record_history "ok" "$(( $(date +%s) - started ))" "$size" ""
  echo "$LOG_TAG Backup saved to Telegram as '${REMOTE_ARCHIVE}'."
}

do_daemon() {
  if [ "${BACKUP_ENABLED}" != "true" ]; then
    echo "$LOG_TAG Backup disabled (BACKUP_ENABLED=${BACKUP_ENABLED}); daemon exiting."
    return 0
  fi
  echo "$LOG_TAG Daemon started (interval: ${BACKUP_INTERVAL}s, initial delay: ${BACKUP_INITIAL_DELAY}s, chat: ${TELEGRAM_CHAT}, archive: ${REMOTE_ARCHIVE})."
  sleep "$BACKUP_INITIAL_DELAY"
  do_backup || true
  while true; do
    sleep "$BACKUP_INTERVAL"
    do_backup || true
  done
}

do_status() {
  echo "Target chat    : ${TELEGRAM_CHAT}"
  echo "Archive name   : ${REMOTE_ARCHIVE}"
  echo "Backup interval: ${BACKUP_INTERVAL}s"
  echo "Backup enabled : ${BACKUP_ENABLED}"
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
  if [ -f "$HISTORY_FILE" ]; then
    echo "Last run       : $(tail -n 1 "$HISTORY_FILE" 2>/dev/null || true)"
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
