#!/usr/bin/env bash
set -euo pipefail

# Refresh the dynamic linker cache after /usr and /etc were restored from a
# Telegram snapshot: vdesk-agent links against libraries shipped by the image
# (libx264, libXdamage, libXfixes, libXtst, ...) while snapshots keep their
# own /etc/ld.so.cache.
if [ -x /sbin/ldconfig ]; then
  /sbin/ldconfig 2>/dev/null || true
fi

# Remove legacy/conflicting units restored from older snapshots
# (KasmVNC was retired in v6.0.0-vdesk; TigerVNC/noVNC are pre-v4.2).
rm -f /etc/systemd/system/kasmvnc.service \
      /etc/systemd/system/xvnc.service \
      /etc/systemd/system/novnc.service \
      /etc/systemd/system/multi-user.target.wants/kasmvnc.service \
      /etc/systemd/system/multi-user.target.wants/xvnc.service \
      /etc/systemd/system/multi-user.target.wants/novnc.service \
      /etc/systemd/system/multi-user.target.wants/nginx.service \
      /etc/systemd/system/multi-user.target.wants/e2scrub_reap.service

# Remove KasmVNC's browser backend credentials and nginx BasicAuth include
# (the vdesk agent is loopback-only and Nginx authenticates /desk/ itself).
rm -f /run/secrets/kasmpasswd /run/secrets/vncpasswd /etc/nginx/conf.d/kasm_auth.inc

# Re-apply the dynamic linker cache to the active /usr tree after the boot-time
# upgrade moved /persist/usr into place, and drop retired KasmVNC web assets
# restored from older snapshots.
if [ -x /sbin/ldconfig ]; then
  /sbin/ldconfig 2>/dev/null || true
fi
rm -rf /usr/share/kasmvnc 2>/dev/null || true
exit 0
