#!/bin/bash
# Start a test sender from ~/trial-057 on port 8088 against the private Hyprland of private-start.sh (transient
# user unit hypr-sender, plain HTTP on 127.0.0.1, its own --config-dir and generated test password).
# Usage: sender-start.sh [extra sender arguments]
export XDG_RUNTIME_DIR=/run/user/$(id -u)
LIVE_BUS=unix:path=$XDG_RUNTIME_DIR/bus
. ~/hypr057/env
CONF=~/.config/heliostat-057
mkdir -p $CONF
if [ ! -s $CONF/test-password ]; then
  (umask 077; head -c 18 /dev/urandom | base64 > $CONF/test-password)
  (cd ~/trial-057 && python3 sender_ws.py --config-dir $CONF --set-password < $CONF/test-password > /dev/null)
fi
DBUS_SESSION_BUS_ADDRESS=$LIVE_BUS /usr/bin/systemctl --user stop hypr-sender 2>/dev/null
DBUS_SESSION_BUS_ADDRESS=$LIVE_BUS /usr/bin/systemctl --user reset-failed hypr-sender 2>/dev/null
DBUS_SESSION_BUS_ADDRESS=$LIVE_BUS systemd-run --user --unit=hypr-sender --collect \
  -E DBUS_SESSION_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS" -E WAYLAND_DISPLAY=$WAYLAND_DISPLAY \
  -E HYPRLAND_INSTANCE_SIGNATURE=$HYPRLAND_INSTANCE_SIGNATURE -E PATH=$HOME/hypr057/tools:/usr/local/bin:/usr/bin:/bin \
  --working-directory=$HOME/trial-057 \
  /usr/bin/python3 sender_ws.py --port 8088 --bind 127.0.0.1 --insecure-http --encoder va --codec hevc \
  --bitrate 16000 --wayland-display $WAYLAND_DISPLAY --config-dir $CONF "$@"
sleep 2
DBUS_SESSION_BUS_ADDRESS=$LIVE_BUS journalctl --user -u hypr-sender -n 5 --no-pager -o cat
