#!/bin/bash
# bench.sh <057|055> <plane mode 0|1|2> <video|local> [youtube]: start the private Hyprland of that version afresh, a
# test sender (--cursor local) on 8088 against it, optionally the YouTube page, then host_bench.py and
# motion_bench.py once each. "video" leaves the cursor in the video, "local" has the page draw it (needs plane 1 or 2).
export XDG_RUNTIME_DIR=/run/user/$(id -u)
VER=$1 MODE=$2 CURSOR=$3 YT=$4
H=~/hypr057
bash $H/private-start.sh $VER $MODE > /dev/null 2>&1
bash $H/sender-start.sh --cursor local > /dev/null 2>&1
[ -n "$YT" ] && bash $H/video-start.sh | tail -1
sleep 2
cd ~/trial-057
Q=""; [ "$CURSOR" = local ] && Q="?cursor=local"
LABEL="$VER plane $MODE, cursor $CURSOR, ${YT:-clock}"
PW=~/.config/heliostat-057/test-password
python3 host_bench.py --url "ws://127.0.0.1:8088/ws$Q" --password-file $PW --seconds 15 --label "still pointer: $LABEL" 2>&1 | tail -1
python3 motion_bench.py --url "ws://127.0.0.1:8088/ws$Q" --password-file $PW --seconds 15 --label "moving pointer: $LABEL" \
  --compositor-pattern "hypr057/hyprland-private[.]" --sender-pattern "sender_ws[.]py --port 8088" 2>&1 | tail -1
