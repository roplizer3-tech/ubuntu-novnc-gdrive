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
    set_prop() {
      # create the property when it does not exist yet, otherwise update it
      xfconf-query -c "$1" -p "$2" -n -t "$3" -s "$4" 2>/dev/null \
        || xfconf-query -c "$1" -p "$2" -s "$4" 2>/dev/null || true
    }
    set_prop xsettings /Net/ThemeName string "Lavanda-Dark-Compact-Tokyonight"
    set_prop xsettings /Net/IconThemeName string "Fluent-dark"
    set_prop xfwm4 /general/theme string "cirkles"
    set_prop xsettings /Gtk/FontName string "Overpass 10"
    set_prop xsettings /Gtk/MonospaceFontName string "JetBrains Mono 10"
    set_prop xfce4-panel /panels/dark-mode bool true
    ;;

  *)
    echo "usage: $0 {files|settings}" >&2
    exit 2
    ;;
esac
