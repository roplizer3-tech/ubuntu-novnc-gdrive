#!/usr/bin/env bash
set -euo pipefail

# Pre-v4.2 Telegram snapshots contain real TigerVNC/noVNC files under /usr.
# Restoring /persist/usr with --update=none keeps those stale files, so
# /usr/bin/Xvnc and /usr/bin/vncpasswd can shadow KasmVNC's binaries and make
# the launcher pass KasmVNC options (-cert, -VideoOutTime, -httpd, ...) to
# TigerVNC Xvnc. Point both entrypoints at KasmVNC on every boot/start.

if [ -x /usr/bin/Xkasmvnc ]; then
  rm -f /usr/bin/Xvnc
  ln -sfn /usr/bin/Xkasmvnc /usr/bin/Xvnc
fi

if [ -x /usr/bin/kasmvncpasswd ]; then
  rm -f /usr/bin/vncpasswd
  ln -sfn /usr/bin/kasmvncpasswd /usr/bin/vncpasswd
fi

# Remove legacy/conflicting units restored from older snapshots.
rm -f /etc/systemd/system/xvnc.service /etc/systemd/system/novnc.service \
      /etc/systemd/system/multi-user.target.wants/xvnc.service \
      /etc/systemd/system/multi-user.target.wants/novnc.service
rm -f /etc/systemd/system/multi-user.target.wants/nginx.service \
      /etc/systemd/system/multi-user.target.wants/e2scrub_reap.service
exit 0
