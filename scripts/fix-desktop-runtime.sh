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

# KasmVNC 1.5.2's stock web client allows software H.265/HEVC video streaming
# and WebP encoding, which starves a 2-vCPU CPU-only container (~4 FPS). The
# image ships a patched client (stream mode pinned to JPEG/WEBP, WebP off),
# but Telegram snapshots restore /usr with --update=none, so an older snapshot
# keeps its unpatched bundle. Enforce the lightweight flags on every boot/start.
UIJS="$(ls /usr/share/kasmvnc/www/assets/ui-*.js 2>/dev/null | head -n1 || true)"
if [ -n "$UIJS" ]; then
  if grep -q 'initSetting("enable_webp"' "$UIJS" 2>/dev/null \
     || grep -q 'initSetting(_t\.STREAM_MODE,Ee\.pseudoEncodingStreamingModeJpegWebp)' "$UIJS" 2>/dev/null; then
    sed -i \
      -e 's|o\.initSetting("enable_webp",!0)|o.forceSetting("enable_webp",!1)|g' \
      -e 's|o\.initSetting("enable_webp",!1)|o.forceSetting("enable_webp",!1)|g' \
      -e 's|o\.initSetting(_t\.STREAM_MODE,Ee\.pseudoEncodingStreamingModeJpegWebp)|o.forceSetting(_t.STREAM_MODE,Ee.pseudoEncodingStreamingModeJpegWebp)|g' \
      "$UIJS"
  fi
fi

# Remove legacy/conflicting units restored from older snapshots.
rm -f /etc/systemd/system/xvnc.service /etc/systemd/system/novnc.service \
      /etc/systemd/system/multi-user.target.wants/xvnc.service \
      /etc/systemd/system/multi-user.target.wants/novnc.service
rm -f /etc/systemd/system/multi-user.target.wants/nginx.service \
      /etc/systemd/system/multi-user.target.wants/e2scrub_reap.service
exit 0
