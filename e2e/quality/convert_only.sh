#!/bin/bash
# The GPU's RGB to NV12 conversion by itself, with no encoder: screenshots of the playing clip go through
# vapostproc as the sender's capture does, and the result is scored against the clip's frame of that number.
export WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-wayland-1}
export QUALITY_TOOLS="$(cd "$(dirname "$0")" && pwd)"
cd ~/quality
for try in 1 2 3 4 5 6 7 8 9 10 11 12; do
  grim -t png shot.png
  gst-launch-1.0 -q filesrc location=shot.png ! pngdec ! videoconvert ! video/x-raw,format=BGRx ! vapostproc ! video/x-raw,format=NV12 ! filesink location=shot.nv12 </dev/null
  ffmpeg -nostdin -loglevel error -y -i shot.png -vf "scale=in_range=pc:out_range=tv:out_color_matrix=bt709,format=yuv420p" -f rawvideo shot.yuv
  python3 - <<'PY'
import os
import sys
import numpy as np
home = os.path.expanduser('~/quality/')
sys.path.insert(0, os.environ['QUALITY_TOOLS'])
import quality as q
ref = q.Reference(home + 'ref.y4m')
luma = q.W * q.H
nv12 = np.fromfile(home + 'shot.nv12', dtype=np.uint8)
soft = np.fromfile(home + 'shot.yuv', dtype=np.uint8)
n = q.frame_number(soft)
if n is None or len(nv12) < q.FRAME:
    print('no frame number, or a short file:', n, len(nv12)); sys.exit()
o = ref.frame(n)
oy, ou, ov = o[:luma], o[luma:luma + luma // 4], o[luma + luma // 4:]
uv = nv12[luma:luma + luma // 2].reshape(-1, 2)
part = q.PARTS[n // q.PART]
print(f"frame {n:3} {part:10} GPU: Y {q.psnr(q.mse(nv12[:luma], oy)):5} U {q.psnr(q.mse(uv[:, 0], ou)):5} V {q.psnr(q.mse(uv[:, 1], ov)):5}"
      f"   ffmpeg: Y {q.psnr(q.mse(soft[:luma], oy)):5} U {q.psnr(q.mse(soft[luma:luma + luma // 4], ou)):5} V {q.psnr(q.mse(soft[luma + luma // 4:], ov)):5}")
PY
  sleep 0.37
done
