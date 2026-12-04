#!/usr/bin/env python3
"""Compare the GPU's H.264, HEVC and AV1 encoders on the same desktop clips.

Each clip is drawn here, frame by frame and the same way every time, so every encoder sees identical input and
the live desktop is not touched. Frames are pushed at the stream's frame rate, as capture would deliver them.
For each clip, codec and bitrate it records:

- encode delay: wall time from a frame entering the encoder to its encoded frame leaving it;
- frame sizes: average, 95th percentile and largest (a large frame takes longer to send);
- quality: PSNR and SSIM of the decoded frames against the frames that went in.

It also writes each encoded stream with an index (`<out>/<clip>-<codec>-<kbps>.bin` and `.json`), which
`tools/codec-decode.mjs` plays in Chrome to time WebCodecs decoding.

    python3 codec_bench.py --out /tmp/codec-bench
"""
import argparse
import collections
import json
import pathlib
import re
import statistics
import time

import gi
import numpy as np
from PIL import Image, ImageDraw, ImageFont

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

W, H = 1920, 1080
FONT_DIR = "/usr/share/fonts/truetype/dejavu/"

# The settings of the live sender's vah264enc (sender_ws.py), carried over to the other two encoders: constant
# bitrate, no B-frames or reordering, one reference frame, fastest setting, one long key frame interval.
COMMON = "rate-control=cbr bitrate={kbps} key-int-max=1024 ref-frames=1 target-usage=7"
CODECS = {
    "h264-cb": dict(enc=f"vah264enc {COMMON} b-frames=0", caps="video/x-h264,profile=constrained-baseline",
                    parse="h264parse", dec="vah264dec"),
    "h264-high": dict(enc=f"vah264enc {COMMON} b-frames=0", caps="video/x-h264,profile=high",
                      parse="h264parse", dec="vah264dec"),
    "hevc": dict(enc=f"vah265enc {COMMON} b-frames=0", caps="video/x-h265,profile=main",
                 parse="h265parse", dec="vah265dec"),
    "av1": dict(enc=f"vaav1enc {COMMON} gf-group-size=1 hierarchical-level=1", caps="video/x-av1,profile=main",
                parse="av1parse", dec="vaav1dec"),
}
STREAM_CAPS = {"h264-cb": "video/x-h264,stream-format=byte-stream,alignment=au",
               "h264-high": "video/x-h264,stream-format=byte-stream,alignment=au",
               "hevc": "video/x-h265,stream-format=byte-stream,alignment=au",
               "av1": "video/x-av1,stream-format=obu-stream,alignment=tu"}


# ---- Clips ------------------------------------------------------------------------------------------------------

def to_i420(rgb):
    """RGB uint8 (h, w, 3) to I420 planes, BT.709 limited range, chroma averaged over 2x2."""
    f = rgb.astype(np.float32)
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    y = 16 + (0.1826 * r + 0.6142 * g + 0.0620 * b)
    u = 128 + (-0.1006 * r - 0.3386 * g + 0.4392 * b)
    v = 128 + (0.4392 * r - 0.3989 * g - 0.0403 * b)
    sub = lambda p: p.reshape(p.shape[0] // 2, 2, p.shape[1] // 2, 2).mean(axis=(1, 3))  # noqa: E731
    q = lambda p: np.clip(np.rint(p), 0, 255).astype(np.uint8)  # noqa: E731
    return q(y), q(sub(u)), q(sub(v))


CODE = """\
def handle_frame(self, sample):
    buffer = sample.get_buffer()
    ok, info = buffer.map(Gst.MapFlags.READ)
    if not ok:
        return Gst.FlowReturn.ERROR
    try:
        data = bytes(info.data)
        key = not buffer.has_flags(Gst.BufferFlags.DELTA_UNIT)
        self.stats.add(len(data), key)
        self.queue.put_nowait((data, key, buffer.pts))
    finally:
        buffer.unmap(info)
    return Gst.FlowReturn.OK
""".splitlines()
WORDS = ("the frame arrives at the host and is converted on the GPU before the encoder sees it; a viewer on a "
         "slow link gets fewer frames rather than late ones, and the page asks for a key frame after a loss. ").split()
PALETTE = [(220, 220, 210), (120, 200, 255), (255, 170, 90), (150, 230, 140), (240, 120, 160), (200, 160, 255)]


def editor_image(w, h, seed, dark=True):
    """A code editor's or terminal's text: monospace lines in a few colours, with line numbers."""
    rnd = np.random.default_rng(seed)
    img = Image.new("RGB", (w, h), (30, 32, 38) if dark else (250, 250, 248))
    d = ImageDraw.Draw(img)
    mono = ImageFont.truetype(FONT_DIR + "DejaVuSansMono.ttf", 15)
    y, n = 8, 1
    while y < h - 20:
        line = CODE[(n - 1) % len(CODE)]
        if n % len(CODE) == 0:
            line = "# " + " ".join(rnd.choice(WORDS, 14))
        d.text((8, y), f"{n:4d}", font=mono, fill=(110, 110, 120))
        x = 60
        for token in line.split(" "):
            colour = PALETTE[int(rnd.integers(len(PALETTE)))] if token else PALETTE[0]
            d.text((x, y), token + " ", font=mono, fill=colour if dark else tuple(c // 3 for c in colour))
            x += int(d.textlength(token + " ", font=mono))
        y += 20
        n += 1
    return np.asarray(img)


def page_image(w, h, seed):
    """A long web page: headings, proportional text, coloured panels and a picture-like gradient block."""
    rnd = np.random.default_rng(seed)
    img = Image.new("RGB", (w, h), (255, 255, 255))
    d = ImageDraw.Draw(img)
    sans = ImageFont.truetype(FONT_DIR + "DejaVuSans.ttf", 16)
    bold = ImageFont.truetype(FONT_DIR + "DejaVuSans-Bold.ttf", 28)
    y = 40
    while y < h - 200:
        d.text((300, y), " ".join(rnd.choice(WORDS, 5)).capitalize(), font=bold, fill=(20, 20, 30))
        y += 50
        for _ in range(int(rnd.integers(4, 9))):
            d.text((300, y), " ".join(rnd.choice(WORDS, 16)), font=sans, fill=(50, 50, 60))
            y += 26
        y += 20
        if rnd.random() < 0.5:
            gx = np.linspace(0, 1, 1320)[None, :, None]
            gy = np.linspace(0, 1, 240)[:, None, None]
            base = rnd.integers(0, 255, 3)[None, None, :]
            block = (base * (1 - gx) + (255 - base) * gx) * (0.6 + 0.4 * gy)
            img.paste(Image.fromarray(block.astype(np.uint8)), (300, y))
            y += 260
        else:
            d.rounded_rectangle((300, y, 1620, y + 120), 12, fill=tuple(int(c) for c in rnd.integers(200, 250, 3)))
            d.text((330, y + 45), " ".join(rnd.choice(WORDS, 12)), font=sans, fill=(30, 30, 40))
            y += 140
    return np.asarray(img)


class Clip:
    """Frames as I420 planes, made from a few pre-drawn images so each one is cheap to produce."""

    def frame(self, i):
        raise NotImplementedError


class Scroll(Clip):
    """A web page scrolled at 720 px/s (6 px a frame at 120 fps): every pixel moves every frame."""

    def __init__(self, frames, step=6):
        self.step = step
        self.y, self.u, self.v = to_i420(page_image(W, H + step * frames + 2, seed=1))

    def frame(self, i):
        o = self.step * i
        return self.y[o:o + H], self.u[o // 2:o // 2 + H // 2], self.v[o // 2:o // 2 + H // 2]


class Typing(Clip):
    """A full screen of code with one line being typed at 30 characters a second: almost nothing changes."""

    def __init__(self, frames):
        self.y, self.u, self.v = to_i420(editor_image(W, H, seed=2))
        self.bg = self.y[4, 4], self.u[2, 2], self.v[2, 2]
        self.top, self.left, self.cw = 8 + 20 * 30, 60, 9

    def frame(self, i):
        y, u, v = self.y.copy(), self.u.copy(), self.v.copy()
        x = self.left + self.cw * (i // 4)
        y[self.top:self.top + 20, x:] = self.bg[0]
        u[self.top // 2:(self.top + 20) // 2, x // 2:] = self.bg[1]
        v[self.top // 2:(self.top + 20) // 2, x // 2:] = self.bg[2]
        return y, u, v


class Drag(Clip):
    """An editor window dragged across a desktop of page content at about 8 px a frame."""

    def __init__(self, frames):
        self.y, self.u, self.v = to_i420(page_image(W, H, seed=3))
        self.wy, self.wu, self.wv = to_i420(editor_image(960, 600, seed=4))
        self.frames = frames

    def frame(self, i):
        t = i / max(1, self.frames - 1)
        x = int((W - 960) * (0.5 - 0.5 * np.cos(2 * np.pi * t))) // 2 * 2
        yy = int((H - 600) * (0.5 - 0.5 * np.cos(4 * np.pi * t))) // 2 * 2
        y, u, v = self.y.copy(), self.u.copy(), self.v.copy()
        y[yy:yy + 600, x:x + 960] = self.wy
        u[yy // 2:yy // 2 + 300, x // 2:x // 2 + 480] = self.wu
        v[yy // 2:yy // 2 + 300, x // 2:x // 2 + 480] = self.wv
        return y, u, v


class Film(Clip):
    """A stand-in for a film (tools/pan-page.html?grain=1): a photo-like picture panning a few pixels a frame, with
    grain that changes every frame. The pan alone is predicted almost perfectly from the frame before; the grain is
    what makes a film cost bits, as a real one's grain, light and motion do (idle_boost.py)."""

    def __init__(self, frames):
        rnd = np.random.default_rng(5)
        pw, ph = W + 700, H + 420
        picture = np.zeros((ph, pw, 3), np.float32)
        for n, amp in ((6, 1.0), (20, 0.55), (60, 0.3), (180, 0.17)):
            grid = rnd.random((n * ph // pw + 2, n + 1, 3)).astype(np.float32)
            picture += amp * np.asarray([np.asarray(Image.fromarray(grid[..., c], mode="F").resize((pw, ph), Image.BILINEAR))
                                         for c in range(3)]).transpose(1, 2, 0)
        picture /= 2.02
        picture = np.clip(255 * (0.15 + 0.8 * picture) + rnd.normal(0, 6, picture.shape), 0, 255).astype(np.uint8)
        self.y, self.u, self.v = to_i420(picture)
        # Grain a little coarser than a pixel, as a film's is after scaling to 1080p.
        self.grain = [np.asarray(Image.fromarray(rnd.normal(0, 5, ((H + 64) // 2, (W + 64) // 2)).astype(np.float32),
                                                 mode="F").resize((W + 64, H + 64), Image.BILINEAR)) for _ in range(8)]
        self.frames = frames

    def frame(self, i):
        x = int(340 + 330 * np.sin(i * 0.7 / 60)) // 2 * 2
        yy = int(210 + 200 * np.sin(i * 0.45 / 60)) // 2 * 2
        g = self.grain[i % 8]
        dx, dy = (i * 37) % 64, (i * 23) % 64
        y = np.clip(self.y[yy:yy + H, x:x + W] + g[dy:dy + H, dx:dx + W], 0, 255).astype(np.uint8)
        return y, self.u[yy // 2:yy // 2 + H // 2, x // 2:x // 2 + W // 2], self.v[yy // 2:yy // 2 + H // 2, x // 2:x // 2 + W // 2]


CLIPS = {"scroll": Scroll, "typing": Typing, "drag": Drag, "film": Film}


# ---- Encode -----------------------------------------------------------------------------------------------------

def encode(clip, frames, fps, codec, kbps):
    """Push the clip into the encoder at fps; return the encoded frames and per-frame encoder delays (ms)."""
    c = CODECS[codec]
    desc = (f"appsrc name=src is-live=true format=time "
            f"caps=video/x-raw,format=I420,width={W},height={H},framerate={fps}/1 "
            f"! vapostproc ! video/x-raw(memory:VAMemory),format=NV12 "
            f"! {c['enc'].format(kbps=kbps)} name=enc ! {c['caps']} ! {c['parse']} ! {STREAM_CAPS[codec]} "
            f"! appsink name=sink sync=false emit-signals=true max-buffers=0")
    pipe = Gst.parse_launch(desc)
    src, enc, sink = (pipe.get_by_name(n) for n in ("src", "enc", "sink"))
    # The VA encoders shift timestamps by 1000 hours, like x264enc, so frames are matched by order: with no
    # B-frames they leave in the order they entered.
    entered, delays, out = collections.deque(), [], []

    def on_in(_pad, _info):
        entered.append(time.perf_counter())
        return Gst.PadProbeReturn.OK

    def on_out(_pad, _info):
        if entered:
            delays.append((time.perf_counter() - entered.popleft()) * 1000)
        return Gst.PadProbeReturn.OK

    def on_sample(s):
        sample = s.emit("pull-sample")
        b = sample.get_buffer()
        out.append((b.extract_dup(0, b.get_size()), not b.has_flags(Gst.BufferFlags.DELTA_UNIT), b.pts))
        if out and len(out) == 1:
            on_sample.caps = sample.get_caps().to_string()
        return Gst.FlowReturn.OK

    enc.get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, on_in)
    enc.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, on_out)
    sink.connect("new-sample", on_sample)
    bus = pipe.get_bus()
    pipe.set_state(Gst.State.PLAYING)
    period = 1 / fps
    start = time.perf_counter() + 0.2
    for i in range(frames):
        y, u, v = clip.frame(i)
        data = y.tobytes() + u.tobytes() + v.tobytes()
        buf = Gst.Buffer.new_wrapped(data)
        buf.pts = buf.dts = i * Gst.SECOND // fps
        buf.duration = Gst.SECOND // fps
        wait = start + i * period - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        src.emit("push-buffer", buf)
    src.emit("end-of-stream")
    msg = bus.timed_pop_filtered(30 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    if msg and msg.type == Gst.MessageType.ERROR:
        err, dbg = msg.parse_error()
        pipe.set_state(Gst.State.NULL)
        raise RuntimeError(f"{codec}: {err.message} {dbg}")
    pipe.set_state(Gst.State.NULL)
    return out, delays, getattr(on_sample, "caps", "")


# ---- Quality ----------------------------------------------------------------------------------------------------

def decode(codec, encoded):
    """Decode on the GPU, return I420 frames as bytes in order, and the decoded size (width, height)."""
    c = CODECS[codec]
    pipe = Gst.parse_launch(f"appsrc name=src format=time caps={STREAM_CAPS[codec]} ! {c['parse']} ! {c['dec']} "
                            f"! videoconvert ! video/x-raw,format=I420 "
                            f"! appsink name=sink sync=false emit-signals=true max-buffers=0")
    src, sink = pipe.get_by_name("src"), pipe.get_by_name("sink")
    frames, size = [], []

    def on_sample(s):
        sample = s.emit("pull-sample")
        if not size:
            caps = sample.get_caps().to_string()
            size.extend(int(re.search(rf"{k}=\(int\)(\d+)", caps).group(1)) for k in ("width", "height"))
        b = sample.get_buffer()
        frames.append(b.extract_dup(0, b.get_size()))
        return Gst.FlowReturn.OK

    sink.connect("new-sample", on_sample)
    pipe.set_state(Gst.State.PLAYING)
    for i, (data, _key, _pts) in enumerate(encoded):
        b = Gst.Buffer.new_wrapped(data)
        b.pts = b.dts = i * Gst.SECOND // 120
        src.emit("push-buffer", b)
    src.emit("end-of-stream")
    msg = pipe.get_bus().timed_pop_filtered(60 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    pipe.set_state(Gst.State.NULL)
    if msg and msg.type == Gst.MessageType.ERROR:
        raise RuntimeError(f"decode {codec}: {msg.parse_error()[0].message}")
    return frames, tuple(size)


def planes(data, w, h):
    """The top-left W x H of a packed I420 frame of size w x h (an encoder may pad the height)."""
    d = np.frombuffer(data, np.uint8)
    cw, ch = (w + 1) // 2, (h + 1) // 2
    y = d[:w * h].reshape(h, w)[:H, :W]
    u = d[w * h:w * h + cw * ch].reshape(ch, cw)[:H // 2, :W // 2]
    v = d[w * h + cw * ch:w * h + 2 * cw * ch].reshape(ch, cw)[:H // 2, :W // 2]
    return y, u, v


def psnr(a, b):
    mse = np.mean((a.astype(np.float32) - b.astype(np.float32)) ** 2)
    return 100.0 if mse == 0 else float(10 * np.log10(255 ** 2 / mse))


def ssim(a, b):
    """SSIM of the luma plane over 8x8 windows every 4 pixels (as ffmpeg's ssim filter)."""
    a, b = a.astype(np.float64), b.astype(np.float64)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2

    def win(p):
        s = np.pad(p.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
        return (s[8::4, 8::4] - s[:-8:4, 8::4] - s[8::4, :-8:4] + s[:-8:4, :-8:4]) / 64

    ma, mb = win(a), win(b)
    va, vb, cov = win(a * a) - ma ** 2, win(b * b) - mb ** 2, win(a * b) - ma * mb
    return float(np.mean(((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma ** 2 + mb ** 2 + c1) * (va + vb + c2))))


def quality(clip, decoded, size, every):
    ps, ss = [], []
    for i in range(0, len(decoded), every):
        y, u, v = clip.frame(i)
        dy, du, dv = planes(decoded[i], *size)
        ps.append((6 * psnr(y, dy) + psnr(u, du) + psnr(v, dv)) / 8)
        ss.append(ssim(y, dy))
    return ps, ss


# ---- Main -------------------------------------------------------------------------------------------------------

def pct(values, p):
    s = sorted(values)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--fps", type=int, default=120)
    ap.add_argument("--seconds", type=float, default=3)
    ap.add_argument("--kbps", default="4000,8000,16000")
    ap.add_argument("--codecs", default=",".join(CODECS))
    ap.add_argument("--clips", default=",".join(CLIPS))
    ap.add_argument("--every", type=int, default=2, help="score every Nth frame")
    args = ap.parse_args()
    Gst.init(None)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    frames = int(args.fps * args.seconds)
    results = []
    for clip_name in args.clips.split(","):
        clip = CLIPS[clip_name](frames)
        for codec in args.codecs.split(","):
            for kbps in map(int, args.kbps.split(",")):
                encoded, delays, caps = encode(clip, frames, args.fps, codec, kbps)
                sizes = [len(d) for d, _k, _p in encoded]
                decoded, size = decode(codec, encoded)
                ps, ss = quality(clip, decoded, size, args.every)
                stem = f"{clip_name}-{codec}-{kbps}"
                index, offset = [], 0
                with open(out / f"{stem}.bin", "wb") as f:
                    for data, key, _pts in encoded:
                        f.write(data)
                        index.append([offset, len(data), int(key)])
                        offset += len(data)
                (out / f"{stem}.json").write_text(json.dumps({"codec": codec, "caps": caps, "fps": args.fps,
                                                             "frames": index}))
                r = dict(clip=clip_name, codec=codec, kbps=kbps, frames_in=frames, frames_out=len(encoded),
                         decoded=len(decoded), decoded_size=list(size), mbps=round(sum(sizes) * 8 / args.seconds / 1e6, 2),
                         enc_ms_avg=round(statistics.mean(delays), 2), enc_ms_p95=round(pct(delays, 95), 2),
                         enc_ms_max=round(max(delays), 2),
                         kb_avg=round(statistics.mean(sizes) / 1000, 1), kb_p95=round(pct(sizes, 95) / 1000, 1),
                         kb_max=round(max(sizes) / 1000, 1), kb_first=round(sizes[0] / 1000, 1),
                         psnr_avg=round(statistics.mean(ps), 2), psnr_min=round(min(ps), 2),
                         ssim_avg=round(statistics.mean(ss), 4), ssim_min=round(min(ss), 4), caps=caps)
                results.append(r)
                print(json.dumps(r), flush=True)
    (out / "results.json").write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
