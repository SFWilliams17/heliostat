#!/usr/bin/env python3
"""Which way of making 4:2:0 colour planes out of the screen's picture does the sender's stream match best?

Takes a recording at the best setting, and the clip turned into 4:4:4 (as the screen shows it). For frames of the
two colourful parts it compares the decoded U and V planes with three ways of halving the 4:4:4 planes: the clip's
own planes (samples sited at the left, filtered), the mean of each 2x2 (sited in the middle), and the top left
sample of each 2x2 (no filter).
"""
import pathlib
import subprocess
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import quality as q

W, H = q.W, q.H
wanted = set(range(20, 40)) | set(range(100, 120))
CLIP = str(pathlib.Path("~/quality/ref.y4m").expanduser())
reference = q.Reference(CLIP)

decoded = {}
ffmpeg = subprocess.Popen(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", sys.argv[1], "-fps_mode", "passthrough",
                           "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"], stdout=subprocess.PIPE)
while True:
    raw = ffmpeg.stdout.read(q.FRAME)
    if len(raw) < q.FRAME:
        break
    frame = np.frombuffer(raw, dtype=np.uint8)
    n = q.frame_number(frame)
    if n in wanted and n not in decoded:
        decoded[n] = frame.copy()
ffmpeg.wait()

full = subprocess.Popen(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", CLIP, "-vf",
                         "scale=flags=bicubic+accurate_rnd+full_chroma_int,format=yuv444p", "-f", "rawvideo", "-"],
                        stdout=subprocess.PIPE)
luma = W * H
sums = {}
for n in range(reference.count):
    raw = full.stdout.read(luma * 3)
    if len(raw) < luma * 3:
        break
    if n not in decoded:
        continue
    got = decoded[n]
    original = reference.frame(n)
    for plane, name in ((1, "U"), (2, "V")):
        big = np.frombuffer(raw, dtype=np.uint8)[luma * plane:luma * (plane + 1)].reshape(H, W).astype(np.float64)
        mine = got[luma + (plane - 1) * luma // 4:luma + plane * luma // 4].reshape(H // 2, W // 2).astype(np.float64)
        ways = {
            "the clip's own plane (left, filtered)":
                original[luma + (plane - 1) * luma // 4:luma + plane * luma // 4].reshape(H // 2, W // 2),
            "mean of each 2x2 (middle)": (big[0::2, 0::2] + big[0::2, 1::2] + big[1::2, 0::2] + big[1::2, 1::2]) / 4,
            "mean of each pair across, top row": (big[0::2, 0::2] + big[0::2, 1::2]) / 2,
            "top left sample (no filter)": big[0::2, 0::2],
        }
        part = "mandelbrot" if n < 80 else "testsrc2"
        for way, plane_values in ways.items():
            d = mine - plane_values
            sums.setdefault((part, name, way), []).append(float(np.mean(d * d)))
full.kill()
print("frames compared:", len(decoded))
for (part, name, way), values in sorted(sums.items()):
    print(f"{part:11} {name}  {q.psnr(sum(values) / len(values)):6} dB  against {way}")
