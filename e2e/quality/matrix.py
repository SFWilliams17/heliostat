#!/usr/bin/env python3
"""Is the stream's colour a plain linear change of the clip's (a wrong matrix, range or gain), or lost detail?

Fits decoded (Y, U, V) = M x clip (Y, U, V, 1) by least squares over frames of the two colourful parts, with Y
taken at the colour planes' resolution. Identity means the conversion's numbers are right; the PSNR left after
applying the fit is what no matrix could explain.
"""
import pathlib
import subprocess
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import quality as q

W, H = q.W, q.H
luma = W * H
wanted = set(range(20, 40, 4)) | set(range(100, 120, 4))
CLIP = str(pathlib.Path("~/quality/ref.y4m").expanduser())
reference = q.Reference(CLIP)


def planes(frame):
    y = frame[:luma].reshape(H, W).astype(np.float64)
    y = (y[0::2, 0::2] + y[0::2, 1::2] + y[1::2, 0::2] + y[1::2, 1::2]) / 4
    u = frame[luma:luma + luma // 4].reshape(H // 2, W // 2).astype(np.float64)
    v = frame[luma + luma // 4:].reshape(H // 2, W // 2).astype(np.float64)
    return [p[40:].ravel() for p in (y, u, v)]      # without the rows that hold the frame number


seen, got, want = set(), [], []
ffmpeg = subprocess.Popen(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", sys.argv[1], "-fps_mode", "passthrough",
                           "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"], stdout=subprocess.PIPE)
while True:
    raw = ffmpeg.stdout.read(q.FRAME)
    if len(raw) < q.FRAME:
        break
    frame = np.frombuffer(raw, dtype=np.uint8)
    n = q.frame_number(frame)
    if n in wanted and n not in seen:
        seen.add(n)
        got.append(planes(frame))
        want.append(planes(reference.frame(n)))
ffmpeg.wait()
got = np.concatenate([np.stack(g) for g in got], axis=1)
want = np.concatenate([np.stack(w) for w in want], axis=1)
design = np.vstack([want, np.ones(want.shape[1])]).T
np.set_printoptions(precision=4, suppress=True)
print("frames:", len(seen))
for index, name in enumerate("YUV"):
    fit, *_ = np.linalg.lstsq(design, got[index], rcond=None)
    before = np.mean((got[index] - want[index]) ** 2)
    after = np.mean((got[index] - design @ fit) ** 2)
    print(f"{name}' = {fit[0]:.4f} Y + {fit[1]:.4f} U + {fit[2]:.4f} V + {fit[3]:.2f}    "
          f"PSNR as is {q.psnr(before)} dB, after the fit {q.psnr(after)} dB")
