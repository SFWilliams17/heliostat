#!/bin/bash
# Start the private Hyprland (transient user unit cursor-hypr). Usage: private-start.sh [cursor plane mode: 0, 1 or 2]
export XDG_RUNTIME_DIR=/run/user/$(id -u)
export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
MODE=${1:-1}
cd ~/cursor-aq
# Hyprland imports WAYLAND_DISPLAY and friends into the user's systemd environment at start, which would point the
# live desktop's services at this instance. Give it commands that do nothing instead.
mkdir -p bin
printf '#!/bin/sh
exit 0
' > bin/systemctl
printf '#!/bin/sh
exit 0
' > bin/dbus-update-activation-environment
chmod +x bin/systemctl bin/dbus-update-activation-environment
/usr/bin/systemctl --user stop cursor-hypr 2>/dev/null
/usr/bin/systemctl --user reset-failed cursor-hypr 2>/dev/null
rm -f env
before=$(ls $XDG_RUNTIME_DIR/hypr)
systemd-run --user --unit=cursor-hypr --collect -p TimeoutStopSec=5 \
  env -u WAYLAND_DISPLAY -u DISPLAY -u HYPRLAND_INSTANCE_SIGNATURE \
  HYPRLAND_NO_SD_VARS=1 ${TRACE:+HYPRLAND_TRACE=1} PATH=$HOME/cursor-aq/bin:$PATH XDG_CURRENT_DESKTOP=Hyprland XDG_SESSION_TYPE=wayland XDG_SESSION_DESKTOP=Hyprland \
  AQ_HEADLESS_RENDER_NODE=/dev/dri/renderD128 AQ_HEADLESS_CURSOR_PLANE=$MODE LD_LIBRARY_PATH=$HOME/cursor-aq/lib \
  dbus-run-session -- /opt/aq-rn/bin/Hyprland -c $HOME/cursor-aq/hyprland-private.conf
for i in $(seq 50); do
  sig=$(comm -13 <(echo "$before") <(ls $XDG_RUNTIME_DIR/hypr) | tail -1)
  if [ -n "$sig" ] && HYPRLAND_INSTANCE_SIGNATURE=$sig hyprctl version >/dev/null 2>&1; then break; fi
  sleep 0.2
done
echo "instance: $sig"
HYPRLAND_INSTANCE_SIGNATURE=$sig hyprctl output create headless HEADLESS-2
for i in $(seq 50); do [ -s env ] && break; sleep 0.2; done
cat env
sleep 2
HYPRLAND_INSTANCE_SIGNATURE=$sig hyprctl monitors | grep -E "Monitor|hardwareCursors|@"
