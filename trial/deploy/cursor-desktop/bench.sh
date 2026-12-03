#!/bin/bash
# bench.sh <plane mode 0|1|2> <video|local> [static]: start the private Hyprland afresh in that mode (it can crash
# when a viewer leaves), then one motion_bench run with the cursor in the video or drawn by the page.
export XDG_RUNTIME_DIR=/run/user/$(id -u)
MODE=$1; CURSOR=$2; STATIC=$3
cd ~/cursor-aq
cp hyprland-private.conf hyprland-private.conf.keep
[ -n "$STATIC" ] && sed -i '/^exec-once = foot/d' hyprland-private.conf
bash private-start.sh $MODE > /dev/null 2>&1
cp hyprland-private.conf.keep hyprland-private.conf
bash sender-start.sh --cursor local > /dev/null 2>&1
sleep 1
cd ~/trial-cursor
Q=""; [ "$CURSOR" = local ] && Q="?cursor=local"
PLANE="no cursor plane"; [ "$MODE" = 1 ] && PLANE="cursor plane"; [ "$MODE" = 2 ] && PLANE="cursor plane, frame on every move"
python3 motion_bench.py --url "ws://localhost:8087/ws$Q" --password-file ~/.config/heliostat-cursor/test-password \
  --seconds 15 --label "$PLANE; ${STATIC:+still screen; }cursor $CURSOR" \
  --compositor-pattern "hyprland-private[.]conf" --sender-pattern "sender_ws[.]py --port 8087" 2>&1 | tail -1
