#!/usr/bin/env python3
"""Compare page screenshots with the host's screen (tools/still-test.mjs writes both).

For each <name>.page.png (or <name>-<ms>.page.png from a series) against <name>.host.png: PSNR over R, G and B,
SSIM of the luma, the largest difference, and the share of pixels that are exact or within 2 levels in every
channel. "ceiling" is the host's screen sent through 4:2:0 and back (BT.709, limited range, chroma averaged over 2x2
and spread back bilinearly, about what Chrome does): no stream in 4:2:0 can do better than that.

    python3 still_compare.py <dir> [--crop x,y,w,h]   (--crop also writes <name>.crop.png: host | page, 3x)
"""
import argparse
import json
import pathlib
import re

import numpy as np
from PIL import Image


def load(path):
    return np.asarray(Image.open(path).convert("RGB")).astype(np.float64)


def psnr(a, b):
    mse = np.mean((a - b) ** 2)
    return 100.0 if mse == 0 else float(10 * np.log10(255 ** 2 / mse))


def luma(rgb):
    return 0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]


def ssim(a, b):
    """SSIM over 8x8 windows every 4 pixels (as ffmpeg's ssim filter), on luma."""
    a, b = luma(a), luma(b)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2

    def win(p):
        s = np.pad(p.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
        return (s[8::4, 8::4] - s[:-8:4, 8::4] - s[8::4, :-8:4] + s[:-8:4, :-8:4]) / 64

    ma, mb = win(a), win(b)
    va, vb, cov = win(a * a) - ma ** 2, win(b * b) - mb ** 2, win(a * b) - ma * mb
    return float(np.mean(((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma ** 2 + mb ** 2 + c1) * (va + vb + c2))))


def through_420(rgb):
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    y = 16 + (0.1826 * r + 0.6142 * g + 0.0620 * b)
    u = 128 + (-0.1006 * r - 0.3386 * g + 0.4392 * b)
    v = 128 + (0.4392 * r - 0.3989 * g - 0.0403 * b)
    q = lambda p: np.clip(np.rint(p), 0, 255)  # noqa: E731
    y = q(y)
    h, w = y.shape

    def down_up(p):
        small = q(p.reshape(h // 2, 2, w // 2, 2).mean(axis=(1, 3)))
        return np.asarray(Image.fromarray(small.astype(np.float32), mode="F").resize((w, h), Image.BILINEAR))

    u, v = down_up(u) - 128, down_up(v) - 128
    y = (y - 16) * 255 / 219
    u, v = u * 255 / 224, v * 255 / 224
    out = np.stack([y + 1.5748 * v, y - 0.1873 * u - 0.4681 * v, y + 1.8556 * u], axis=-1)
    return q(out)


def compare(host, page):
    diff = np.abs(host - page).max(axis=-1)
    return {"psnr": round(psnr(host, page), 2), "ssim": round(ssim(host, page), 5), "max": int(diff.max()),
            "exact": round(float(np.mean(diff == 0)), 4), "within2": round(float(np.mean(diff <= 2)), 4)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("dir")
    parser.add_argument("--crop", default="")
    args = parser.parse_args()
    folder = pathlib.Path(args.dir)
    ceilings = {}
    for page_path in sorted(folder.glob("*.page.png")):
        stem = page_path.name[:-len(".page.png")]
        name = re.sub(r"-\d+$", "", stem) if not (folder / f"{stem}.host.png").exists() else stem
        host_path = folder / f"{name}.host.png"
        if not host_path.exists():
            continue
        host, page = load(host_path), load(page_path)
        row = {"shot": stem, **compare(host, page)}
        if name not in ceilings:
            ceilings[name] = compare(host, through_420(host))
        row["ceiling"] = ceilings[name]
        print(json.dumps(row))
        if args.crop:
            x, y, w, h = (int(v) for v in args.crop.split(","))
            pair = np.concatenate([host[y:y + h, x:x + w], np.full((h, 4, 3), 255.0), page[y:y + h, x:x + w]], axis=1)
            Image.fromarray(pair.astype(np.uint8)).resize((pair.shape[1] * 3, h * 3), Image.NEAREST).save(
                folder / f"{stem}.crop.png")


if __name__ == "__main__":
    main()
