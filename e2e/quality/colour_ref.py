#!/usr/bin/env python3
"""The GPU's RGB to NV12 conversion against a numpy BT.709 limited-range conversion of the same screenshot.

convert_only.sh compares vapostproc with videoconvert on the same pixels. This adds a reference that does not
depend on GStreamer, at two chroma sitings: the top-left sample of each 2x2 (co-sited) and the mean of the four
(centred). MPEG-2 siting is between the two (left horizontally, centred vertically), so a gap that is only siting
shows up as a difference between the rows. The time printed is numpy's, not what a converter in the pipeline
would cost.

Usage, from the directory the screenshot and the GPU's NV12 are in (convert_only.sh calls it):
    python3 colour_ref.py shot.png shot.nv12
"""
import sys
import time

import numpy as np

import quality as q


def psnr(mse):
    return q.psnr(mse)


def from_png(path):
    """The screenshot as RGB bytes, and its size. ffmpeg does the decode; the conversion under test is not this."""
    import subprocess
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height", "-of", "csv=p=0", path],
                           capture_output=True, text=True, check=True)
    width, height = (int(v) for v in probe.stdout.strip().split(","))
    raw = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", path, "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 3), width, height


# BT.709 limited range, the conversion the clip itself was made with (gen_ref.sh). Full-range RGB in, TV-range
# YUV out. The coefficients are the standard ones; the range is what makes a software conversion comparable with
# the GPU's, which tags its output as TV.
KR, KB = 0.2126, 0.0722
KG = 1 - KR - KB


def rgb_to_yuv(rgb):
    """BT.709 limited-range Y, U, V at the screenshot's resolution, as float arrays. The chroma difference is taken
    from full-range luma, not from the limited-range Y: that is the conversion, and using Y here shifts U and V."""
    r, g, b = (rgb[:, :, i].astype(np.float64) for i in range(3))
    y_full = KR * r + KG * g + KB * b
    y = 16 + (219 / 255) * y_full
    u = 128 + (224 / 255) * (b - y_full) / (2 * (1 - KB))
    v = 128 + (224 / 255) * (r - y_full) / (2 * (1 - KR))
    return y, u, v


def halve(plane, how):
    """A 4:4:4 plane as 4:2:0. 'top-left' is the top-left sample of each 2x2; 'mean' is the mean of the four."""
    if how == "top-left":
        return plane[0::2, 0::2]
    return (plane[0::2, 0::2] + plane[0::2, 1::2] + plane[1::2, 0::2] + plane[1::2, 1::2]) / 4


def score(nv12, reference, width, height, how):
    """The GPU's NV12 against one siting of the reference, in dB per plane. Luma is full resolution in both, so it
    is scored at full resolution; only the colour planes are halved, and both the same way."""
    luma = width * height
    y = nv12[:luma].reshape(height, width).astype(np.float64)
    uv = nv12[luma:luma + luma // 2].reshape(height // 2, width // 2, 2).astype(np.float64)
    ry, ru, rv = reference
    return (psnr(q.mse(y, ry)),
            psnr(q.mse(uv[:, :, 0], halve(ru, how))),
            psnr(q.mse(uv[:, :, 1], halve(rv, how))))


def main():
    if len(sys.argv) != 3:
        raise SystemExit("usage: colour_ref.py shot.png shot.nv12")
    rgb, width, height = from_png(sys.argv[1])
    started = time.perf_counter()
    reference = rgb_to_yuv(rgb)
    took_ms = (time.perf_counter() - started) * 1000
    nv12 = np.fromfile(sys.argv[2], dtype=np.uint8)
    if len(nv12) < width * height * 3 // 2:
        raise SystemExit(f"short NV12: {len(nv12)} bytes for {width}x{height}")
    print(f"{width}x{height}  numpy reference took {took_ms:.1f} ms")
    for how in ("top-left", "mean"):
        y, u, v = score(nv12, reference, width, height, how)
        print(f"  GPU against {how:8} siting:  Y {y:6}  U {u:6}  V {v:6}")


if __name__ == "__main__":
    main()
