#!/bin/bash
# Play the reference clip full screen in a loop on the headless Hyprland, and check what the screen shows.
export WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-wayland-1}
export QUALITY_TOOLS="$(cd "$(dirname "$0")" && pwd)"
export HYPRLAND_INSTANCE_SIGNATURE=$(hyprctl instances -j | python3 -c "import json,sys; print(json.load(sys.stdin)[0]['instance'])")
cd ~/quality
pkill -x mpv; sleep 0.5
setsid nohup mpv --fs --no-audio --no-osc --no-osd-bar --osd-level=0 --no-input-default-bindings --cursor-autohide=always --hwdec=no --loop-file=inf --no-terminal --log-file=mpv.log ref.y4m >/dev/null 2>&1 &
sleep 4
hyprctl dispatch movecursor 1919 1079 >/dev/null
hyprctl clients -j | python3 -c "import json,sys; [print(c['class'], c['size'], 'fullscreen', c['fullscreen']) for c in json.load(sys.stdin)]"
grep -iE "VO: \[|colormatrix|Dropped|drop" mpv.log | head -5
# What the screen shows: a screenshot, turned back into 4:2:0 BT.709, against the clip's frame of the same number.
grim -t png shot.png && ffmpeg -nostdin -loglevel error -y -i shot.png -vf "scale=in_range=pc:out_range=tv:out_color_matrix=bt709,format=yuv420p" -f rawvideo shot.yuv
python3 - <<'PY'
import os
import sys
import numpy as np
home = os.path.expanduser('~/quality/')
sys.path.insert(0, os.environ['QUALITY_TOOLS'])
import quality as q
ref = q.Reference(home + 'ref.y4m')
shot = np.fromfile(home + 'shot.yuv', dtype=np.uint8)
n = q.frame_number(shot)
print('screenshot shows clip frame', n, 'of', ref.count)
if n is not None:
    luma = q.W * q.H
    o = ref.frame(n)
    print('screen against clip: PSNR Y', q.psnr(q.mse(shot[:luma], o[:luma])), 'U', q.psnr(q.mse(shot[luma:luma + luma // 4], o[luma:luma + luma // 4])))
PY
