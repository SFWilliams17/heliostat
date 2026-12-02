#!/bin/bash
# Start Firefox full screen on the private Hyprland with cursors.html: twelve areas, one CSS cursor each (arrow,
# text, hand, four resize and grab kinds, wait, not-allowed, none, and a picture of the page's own). Their centres
# are the SPOTS for tools/cursor-test.mjs. WAYLAND_DEBUG=client writes what Firefox receives to /tmp/cursor-ff.log.
export XDG_RUNTIME_DIR=/run/user/$(id -u)
. ~/cursor-aq/env; export HYPRLAND_INSTANCE_SIGNATURE WAYLAND_DISPLAY
for pid in $(pgrep -x firefox-esr); do tr '\0' ' ' </proc/$pid/cmdline | grep -q cursor-aq/ff-profile && kill $pid; done
sleep 1
mkdir -p ~/cursor-aq/ff-profile
hyprctl dispatch exec "env WAYLAND_DEBUG=client firefox-esr --profile $HOME/cursor-aq/ff-profile --kiosk file://$HOME/cursor-aq/cursors.html 2>/tmp/cursor-ff.log" >/dev/null
sleep 9
hyprctl clients | grep -c "class: firefox"
