#!/bin/bash
# Start a private headless Hyprland beside the live desktop (transient user unit hypr-private), to test a Hyprland
# build without touching the live one. Runs as user dev on container 480; files live in ~/hypr057.
#
# Usage: private-start.sh <057|055> [cursor plane mode 0|1|2]
#   057: /opt/hypr-057 (Hyprland 0.57.2, aquamarine 0.16 with both patches, portal 1.5.0)
#   055: /opt/aq-rn/bin/Hyprland 0.55.2 with ~/cursor-aq/lib (aquamarine 0.11.0 with both patches), portal 1.4.1
# The cursor plane mode is AQ_HEADLESS_CURSOR_PLANE (default 1). TRACE=1 in front turns on Hyprland's trace log.
# Writes the new instance's DBUS_SESSION_BUS_ADDRESS, WAYLAND_DISPLAY and HYPRLAND_INSTANCE_SIGNATURE to ~/hypr057/env.
#
# Hyprland imports WAYLAND_DISPLAY and friends into the user's systemd environment at start, which would point the
# live desktop's services at this instance (HYPRLAND_NO_SD_VARS=1 does not stop it). So it gets a PATH whose
# systemctl and dbus-update-activation-environment do nothing. Do not remove that.
export XDG_RUNTIME_DIR=/run/user/$(id -u)
export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
VER=${1:?usage: private-start.sh 057|055 [plane mode]}
MODE=${2:-1}
D=$HOME/hypr057
case $VER in
  057) HYPR=/opt/hypr-057/bin/Hyprland; HYPRCTL=/opt/hypr-057/bin/hyprctl; XDPH=/opt/hypr-057/libexec/xdg-desktop-portal-hyprland
       LIBS= ;;
  055) HYPR=/opt/aq-rn/bin/Hyprland; HYPRCTL=/usr/bin/hyprctl; XDPH=/usr/libexec/xdg-desktop-portal-hyprland
       LIBS=$HOME/cursor-aq/lib ;;
  *) echo "unknown version $VER" >&2; exit 1 ;;
esac
cd "$D"
# 0.57 warns on screen when started without its start-hyprland wrapper; 0.55 knows no such option and would show
# a config error instead. systemd restarts Hyprland here, so the wrapper is not used.
if [ $VER = 057 ]; then echo 'misc:disable_watchdog_warning = true' > version.conf; else : > version.conf; fi
mkdir -p bin
printf '#!/bin/sh\nexit 0\n' > bin/systemctl
printf '#!/bin/sh\nexit 0\n' > bin/dbus-update-activation-environment
mkdir -p tools; ln -sf "$HYPRCTL" bin/hyprctl; ln -sf "$HYPRCTL" tools/hyprctl   # the portal's picker script calls hyprctl: the one that matches this Hyprland (tools/ is for the sender)
chmod +x bin/systemctl bin/dbus-update-activation-environment
/usr/bin/systemctl --user stop hypr-private 2>/dev/null
/usr/bin/systemctl --user reset-failed hypr-private 2>/dev/null
rm -f env
before=$(ls $XDG_RUNTIME_DIR/hypr)
systemd-run --user --unit=hypr-private --collect -p TimeoutStopSec=5 \
  env -u WAYLAND_DISPLAY -u DISPLAY -u HYPRLAND_INSTANCE_SIGNATURE \
  HYPRLAND_NO_SD_VARS=1 ${TRACE:+HYPRLAND_TRACE=1} PATH=$D/bin:$PATH XDG_CURRENT_DESKTOP=Hyprland \
  XDG_SESSION_TYPE=wayland XDG_SESSION_DESKTOP=Hyprland XDPH=$XDPH HYPR_VERSION=$VER \
  AQ_HEADLESS_RENDER_NODE=/dev/dri/renderD128 AQ_HEADLESS_CURSOR_PLANE=$MODE ${LIBS:+LD_LIBRARY_PATH=$LIBS} \
  dbus-run-session -- $HYPR -c $D/hyprland-private.conf
for i in $(seq 50); do
  sig=$(comm -13 <(echo "$before") <(ls $XDG_RUNTIME_DIR/hypr) | tail -1)
  if [ -n "$sig" ] && HYPRLAND_INSTANCE_SIGNATURE=$sig $HYPRCTL version >/dev/null 2>&1; then break; fi
  sleep 0.2
done
echo "instance: $sig"
HYPRLAND_INSTANCE_SIGNATURE=$sig $HYPRCTL output create headless HEADLESS-2
for i in $(seq 50); do [ -s env ] && break; sleep 0.2; done
cat env
sleep 2
HYPRLAND_INSTANCE_SIGNATURE=$sig $HYPRCTL version | head -1
HYPRLAND_INSTANCE_SIGNATURE=$sig $HYPRCTL monitors | grep -E "Monitor|hardwareCursors|@"
