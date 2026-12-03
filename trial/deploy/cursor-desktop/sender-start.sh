#!/bin/bash
# Start the local-cursor test sender on 8087 against the private Hyprland (transient unit cursor-sender).
# Usage: sender-start.sh [extra sender arguments]
export XDG_RUNTIME_DIR=/run/user/$(id -u)
LIVE_BUS=unix:path=$XDG_RUNTIME_DIR/bus
. ~/cursor-aq/env
CONF=~/.config/heliostat-cursor
mkdir -p $CONF
if [ ! -s $CONF/test-password ]; then
  (umask 077; head -c 18 /dev/urandom | base64 > $CONF/test-password)
  (cd ~/trial-cursor && python3 sender_ws.py --config-dir $CONF --set-password < $CONF/test-password > /dev/null)
fi
DBUS_SESSION_BUS_ADDRESS=$LIVE_BUS /usr/bin/systemctl --user stop cursor-sender 2>/dev/null
DBUS_SESSION_BUS_ADDRESS=$LIVE_BUS /usr/bin/systemctl --user reset-failed cursor-sender 2>/dev/null
DBUS_SESSION_BUS_ADDRESS=$LIVE_BUS systemd-run --user --unit=cursor-sender --collect \
  -E DBUS_SESSION_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS" -E WAYLAND_DISPLAY=$WAYLAND_DISPLAY \
  -E HYPRLAND_INSTANCE_SIGNATURE=$HYPRLAND_INSTANCE_SIGNATURE --working-directory=$HOME/trial-cursor \
  /usr/bin/python3 sender_ws.py --port 8087 --bind 127.0.0.1 --insecure-http --encoder va --codec hevc \
  --bitrate 16000 --wayland-display $WAYLAND_DISPLAY --config-dir $CONF "$@"
sleep 2
DBUS_SESSION_BUS_ADDRESS=$LIVE_BUS journalctl --user -u cursor-sender -n 5 --no-pager -o cat
