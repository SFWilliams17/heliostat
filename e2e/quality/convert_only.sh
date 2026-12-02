#!/bin/bash
# Compare raw pixels from the same BGRx picture. No encoder or stream tags participate. Both conversions
# use BT.709 coefficients, limited-range YUV and MPEG-2 (left) 4:2:0 siting. Fail if the VA caps don't negotiate.
set -eu
export WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-wayland-1}
export QUALITY_TOOLS="$(cd "$(dirname "$0")" && pwd)"
cd ~/quality
for try in 1 2 3 4 5 6 7 8 9 10 11 12; do
  grim -t png shot.png
  gst-launch-1.0 -q filesrc location=shot.png ! pngdec ! videoconvert ! video/x-raw,format=BGRx,colorimetry=sRGB ! tee name=rgb \
    rgb. ! queue ! vapostproc ! video/x-raw,format=NV12,colorimetry=bt709,chroma-site=mpeg2 ! filesink location=shot.nv12 \
    rgb. ! queue ! videoconvert ! video/x-raw,format=NV12,colorimetry=bt709,chroma-site=mpeg2 ! filesink location=soft.nv12 </dev/null
  python3 - <<'PY'
import os
import sys
import numpy as np
home = os.path.expanduser('~/quality/')
sys.path.insert(0, os.environ['QUALITY_TOOLS'])
import quality as q
ref = q.Reference(home + 'ref.y4m')
luma = q.W * q.H
def planes(path):
    data = np.fromfile(path, dtype=np.uint8)
    if len(data) != q.FRAME:
        raise ValueError(f'{path}: expected one tightly packed 1920x1080 NV12 frame, got {len(data)} bytes')
    return data[:luma], data[luma::2], data[luma + 1::2]

def compare(a, b):
    return ' '.join(f'{name} {q.psnr(q.mse(x, y)):5}' for name, x, y in zip('YUV', a, b))

gpu, soft = planes('shot.nv12'), planes('soft.nv12')
print('GPU vs software (raw plane PSNR):', compare(gpu, soft))
n = q.frame_number(soft[0])
if n is None or n >= ref.count or q.frame_number(gpu[0]) != n:
    print('no common reference marker'); sys.exit()
o = ref.frame(n)
original = o[:luma], o[luma:luma + luma // 4], o[luma + luma // 4:]
print(f'frame {n:3} {q.PARTS[n // q.PART]:10} vs source: GPU {compare(gpu, original)}   software {compare(soft, original)}')
PY
  python3 "$QUALITY_TOOLS/colour_ref.py" shot.png shot.nv12
  sleep 0.37
done
