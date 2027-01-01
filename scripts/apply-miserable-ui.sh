#!/usr/bin/env bash
# Apply the Miserable_Xfce (Serenade) look to the desktop user session.
#
#   apply-miserable-ui.sh files     -> copy themes/icons/fonts/config into $HOME
#   apply-miserable-ui.sh settings  -> apply xfconf settings (needs the session bus)
#
# Assets are staged in /system-init/ui/miserable by the image build; nothing is
# downloaded at runtime.
set -euo pipefail

SRC="/system-init/ui/miserable"
# Target home: the desktop user by default (the script is run as root at boot
# with HOME=/home/vdesk, or as vdesk inside the session).
ROOT="${VDESK_HOME:-${HOME:-/root}}"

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

    # xfconf channels written directly: xfconf-query inside the session is not
    # always able to create new properties, and these must exist before the
    # session starts.
    xfdir="$ROOT/.config/xfce4/xfconf/xfce-perchannel-xml"
    mkdir -p "$xfdir"
    cat > "$xfdir/xsettings.xml" <<'XML'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xsettings" version="1.0">
  <property name="Net" type="empty">
    <property name="ThemeName" type="string" value="Lavanda-Dark-Compact-Tokyonight"/>
    <property name="IconThemeName" type="string" value="Fluent-dark"/>
  </property>
  <property name="Gtk" type="empty">
    <property name="FontName" type="string" value="Overpass 10"/>
    <property name="MonospaceFontName" type="string" value="JetBrains Mono 10"/>
  </property>
</channel>
XML
    cat > "$xfdir/xfwm4.xml" <<'XML'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfwm4" version="1.0">
  <property name="general" type="empty">
    <property name="theme" type="string" value="cirkles"/>
    <property name="use_compositing" type="bool" value="false"/>
  </property>
</channel>
XML
    WALLPAPER=""
    for w in /usr/share/backgrounds/miserable/desinight.png /usr/share/backgrounds/miserable/wave.png; do
      [ -f "$w" ] && { WALLPAPER="$w"; break; }
    done
    if [ -n "$WALLPAPER" ]; then
      cat > "$xfdir/xfce4-desktop.xml" <<XML
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfce4-desktop" version="1.0">
  <property name="backdrop" type="empty">
    <property name="screen0" type="empty">
      <property name="monitorscreen" type="empty">
        <property name="workspace0" type="empty">
          <property name="last-image" type="string" value="$WALLPAPER"/>
          <property name="image-style" type="int" value="5"/>
        </property>
        <property name="workspace1" type="empty">
          <property name="last-image" type="string" value="$WALLPAPER"/>
          <property name="image-style" type="int" value="5"/>
        </property>
        <property name="workspace2" type="empty">
          <property name="last-image" type="string" value="$WALLPAPER"/>
          <property name="image-style" type="int" value="5"/>
        </property>
        <property name="workspace3" type="empty">
          <property name="last-image" type="string" value="$WALLPAPER"/>
          <property name="image-style" type="int" value="5"/>
        </property>
      </property>
      <property name="monitor0" type="empty">
        <property name="workspace0" type="empty">
          <property name="last-image" type="string" value="$WALLPAPER"/>
          <property name="image-style" type="int" value="5"/>
        </property>
      </property>
    </property>
  </property>
</channel>
XML
    fi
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
