# A private Hyprland on container 480 for the local cursor

A second Hyprland beside the live one, with a cursor plane on its headless output, so the local cursor can be tested
without restarting the live desktop. Everything lives in `~dev/cursor-aq/` on 480 and runs as user `dev`.

- `private-start.sh [0|1|2]`: starts it as the transient unit `cursor-hypr` (socket `wayland-2`, its own D-Bus session
  and portal). The number is `AQ_HEADLESS_CURSOR_PLANE`: 0 no cursor plane (as the live desktop is today), 1 cursor
  plane, 2 cursor plane and a frame on every pointer move. `TRACE=1` in front turns on Hyprland's trace log.
- `sender-start.sh [sender arguments]`: a test sender from `~dev/trial-cursor` on port 8087 against it (unit
  `cursor-sender`, plain HTTP on 127.0.0.1, its own `--config-dir` and generated test password).
- `bench.sh <0|1|2> <video|local> [static]`: restarts both and runs `motion_bench.py` once.
- `firefox-start.sh`: Firefox with `cursors.html`, a page with one CSS cursor per area.
- `hyprland-private.conf`: its config.

The library: aquamarine 0.11.0 with both patches from `patches/` (`aquamarine-headless-render-node.patch`, then
`aquamarine-headless-cursor-plane.patch`), built with cmake in `~dev/cursor-aq/src/build`, and `libaquamarine.so*`
copied to `~dev/cursor-aq/lib`. `private-start.sh` puts that directory in `LD_LIBRARY_PATH` and runs
`/opt/aq-rn/bin/Hyprland`, so `/opt/aq-rn` itself is unchanged.

Stop it with `systemctl --user stop cursor-sender cursor-hypr`. Hyprland 0.55.2 can crash when a viewer leaves
(`docs/baseline.md`, Run 16); `bench.sh` starts it afresh before every run for that reason.

`private-start.sh` hides `systemctl` and `dbus-update-activation-environment` from this Hyprland. Do not remove that:
without it Hyprland writes its own `WAYLAND_DISPLAY` into the user's systemd environment and the live desktop's
services start against the wrong desktop.
