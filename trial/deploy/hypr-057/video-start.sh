#!/bin/bash
# Start Firefox full screen on the private Hyprland of private-start.sh, showing the YouTube page the live desktop
# shows (served on 127.0.0.1:8090), in its own profile (transient user unit hypr-firefox). Usage: video-start.sh
export XDG_RUNTIME_DIR=/run/user/$(id -u)
LIVE_BUS=unix:path=$XDG_RUNTIME_DIR/bus
. ~/hypr057/env; export WAYLAND_DISPLAY
P=~/hypr057/ff-profile
mkdir -p $P
[ -f ~/.cache/heliostat-ff/user.js ] && cp ~/.cache/heliostat-ff/user.js $P/   # autoplay allowed, as on the live desktop
DBUS_SESSION_BUS_ADDRESS=$LIVE_BUS /usr/bin/systemctl --user stop hypr-firefox 2>/dev/null
DBUS_SESSION_BUS_ADDRESS=$LIVE_BUS /usr/bin/systemctl --user reset-failed hypr-firefox 2>/dev/null
DBUS_SESSION_BUS_ADDRESS=$LIVE_BUS systemd-run --user --unit=hypr-firefox --collect -q \
  -E DBUS_SESSION_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS" -E WAYLAND_DISPLAY=$WAYLAND_DISPLAY -E MOZ_ENABLE_WAYLAND=1 \
  firefox-esr --no-remote --profile $P --kiosk http://127.0.0.1:8090/
sleep 12
# Playing means the screen changes: two shots a second apart differ.
grim -o HEADLESS-2 /tmp/hypr057-a.png 2>/dev/null; sleep 1; grim -o HEADLESS-2 /tmp/hypr057-b.png 2>/dev/null
cmp -s /tmp/hypr057-a.png /tmp/hypr057-b.png && echo "video: screen not changing" || echo "video: playing"
