#!/usr/bin/env bash
# Apply the Miserable_Xfce (Serenade) look to the root session.
#
#   apply-miserable-ui.sh files     -> copy themes/icons/fonts/config into /root
#   apply-miserable-ui.sh settings  -> apply xfconf settings (needs the session bus)
#
# Assets are staged in /system-init/ui/miserable by the image build; nothing is
# downloaded at runtime.
set -euo pipefail

SRC="/system-init/ui/miserable"
ROOT="/root"

case "${1:-settings}" in
  files)
    [ -d "$SRC" ] || exit 0
    mkdir -p "$ROOT/.config" "$ROOT/.themes" "$ROOT/.local/share/icons" "$ROOT/.local/share/fonts"

    for d in gtk-3.0 gtk-4.0 Kvantum rofi; do
      if [ -d "$SRC/$d" ]; then
        mkdir -p "$ROOT/.config/$d"
        cp -a "$SRC/$d/." "$ROOT/.config/$d/" 2>/dev/null || true
      fi
    done

    if [ -f "$SRC/picom.conf" ]; then
      cp -f "$SRC/picom.conf" "$ROOT/.config/picom.conf"
    fi

    # Themes, icons and fonts are installed system-wide by the image build
    # (/usr/share/themes, /usr/share/icons, /usr/local/share/fonts), so only
    # the small config files are copied here at boot.
    ;;

  settings)
    xfconf-query -c xsettings -p /Net/ThemeName -s "Lavanda-Dark-Compact-Tokyonight" 2>/dev/null || true
    xfconf-query -c xsettings -p /Net/IconThemeName -s "Fluent-dark" 2>/dev/null || true
    xfconf-query -c xfwm4 -p /general/theme -s "cirkles" 2>/dev/null || true
    xfconf-query -c xsettings -p /Gtk/FontName -s "Overpass 10" 2>/dev/null || true
    xfconf-query -c xsettings -p /Gtk/MonospaceFontName -s "JetBrains Mono 10" 2>/dev/null || true
    xfconf-query -c xfce4-panel -p /panels/dark-mode -n -t bool -s true 2>/dev/null || true
    ;;

  *)
    echo "usage: $0 {files|settings}" >&2
    exit 2
    ;;
esac
