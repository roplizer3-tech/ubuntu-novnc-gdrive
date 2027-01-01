#!/usr/bin/env bash
# One-time v9 migration: give the desktop a real unprivileged user (vdesk).
#
# Before v9 everything (X session, apps, browser) ran as root, which forces
# Chromium/Electron to use --no-sandbox. v9 moves the whole user session to
# uid 1000 (like a real Linux install) and copies the existing user data from
# /root once, so nothing is lost.
set -euo pipefail

USER_NAME="${VDESK_USER:-vdesk}"
USER_HOME="/home/${USER_NAME}"

if ! id "$USER_NAME" >/dev/null 2>&1; then
  # Safety net: the entrypoint reconciliation normally creates the user from the
  # image's /etc/passwd. If it could not (uid conflict, unusual snapshot),
  # create it here with the next free uid.
  echo "[migrate-v9] creating missing desktop user ${USER_NAME}"
  getent group "$USER_NAME" >/dev/null 2>&1 || groupadd "$USER_NAME" || true
  useradd -m -g "$USER_NAME" -d "$USER_HOME" -s /bin/bash "$USER_NAME" || true
fi
if ! id "$USER_NAME" >/dev/null 2>&1; then
  echo "[migrate-v9] ERROR: desktop user ${USER_NAME} still missing" >&2
  exit 0
fi
USER_UID="$(id -u "$USER_NAME")"
USER_GID="$(id -g "$USER_NAME")"

# Distribution identity (also mirrored to the persisted /etc overlay).
cat > /etc/os-release <<'OSR'
PRETTY_NAME="vdesk OS 10.0 (Debian 13 base)"
NAME="vdesk OS"
VERSION_ID="10.0"
VERSION="10.0 (trixie)"
VERSION_CODENAME=trixie
ID=vdesk
ID_LIKE=debian
DEBIAN_CODENAME=trixie
HOME_URL="https://github.com/roplizer3-tech/ubuntu-novnc-gdrive"
SUPPORT_URL="https://github.com/roplizer3-tech/ubuntu-novnc-gdrive/issues"
BUG_REPORT_URL="https://github.com/roplizer3-tech/ubuntu-novnc-gdrive/issues"
OSR
chmod 644 /etc/os-release
if [ -d /persist/etc ]; then
  cp -f /etc/os-release /persist/etc/os-release 2>/dev/null || true
fi

mkdir -p "$USER_HOME/Desktop" "$USER_HOME/Documents" "$USER_HOME/Downloads" \
         "$USER_HOME/Pictures" "$USER_HOME/Music" "$USER_HOME/Videos" \
         "$USER_HOME/Templates" "$USER_HOME/Public" "$USER_HOME/.config" "$USER_HOME/.cache"

MARKER="$USER_HOME/.vdesk-v9-migrated"
if [ ! -f "$MARKER" ]; then
  echo "[migrate-v9] copying desktop data from /root to ${USER_HOME}"
  for d in Desktop Documents Downloads Pictures Music Videos Templates Public; do
    if [ -d "/root/$d" ]; then
      # Never overwrite files the new home already has.
      cp -an "/root/$d/." "$USER_HOME/$d/" 2>/dev/null || true
    fi
  done
  for d in .config .local/share/keyrings .local/share/backgrounds .local/share/fonts \
           .local/share/applications .local/share/themes .local/share/icons .mozilla; do
    if [ -d "/root/$d" ]; then
      mkdir -p "$USER_HOME/$d"
      cp -an "/root/$d/." "$USER_HOME/$d/" 2>/dev/null || true
    fi
  done
  for f in .bashrc .profile .bash_aliases .gitconfig .vimrc .npmrc; do
    if [ -f "/root/$f" ]; then
      cp -an "/root/$f" "$USER_HOME/" 2>/dev/null || true
    fi
  done
  # Browser profiles can be huge; leave them behind (sign in again).
  rm -rf "$USER_HOME/.config/chromium" "$USER_HOME/.config/google-chrome" \
         "$USER_HOME/.config/BraveSoftware" "$USER_HOME/.config/microsoft-edge" 2>/dev/null || true
  # The old root session snapshot points at root-only paths; start clean once.
  rm -f /persist/session/session.json 2>/dev/null || true
  touch "$MARKER"
fi

chown -R "$USER_UID:$USER_GID" "$USER_HOME" 2>/dev/null || true
echo "[migrate-v9] ${USER_NAME} (uid ${USER_UID}) home ready at ${USER_HOME}"
