#!/usr/bin/env python3
"""4:2:0 against 4:4:4 on the same desktop picture: quality, encode time and CPU.

The picture is a PNG (tools/chroma-picture.mjs renders tools/chroma-page.html: small coloured text, code and a
photo). It goes in as BGRx, as the screen cast delivers it, through a converter to the format each encoder takes:
vapostproc for the VA encoders (as the sender), and for the software encoders GL on the GPU (--convert gl, the
default), the CPU (cpu) or vapostproc (va, which loses colour detail on the 780M). Two clips:

- still: the picture with a text cursor blinking twice a second. Scored on the first frame (a key frame: what the
  viewer sees the moment the screen changes) and the last (after the encoder has had time to refine it).
- scroll: the picture scrolling 6 px a frame (720 px/s at 120 fps), so every pixel moves every frame.

Each variant's frames are decoded on the CPU (gst-libav) and turned back to RGB with the colour matrix the stream
names, then compared with the source in RGB, which is where the 4:2:0 colour loss shows: PSNR over the whole picture,
over the text column and over the photo alone, SSIM of brightness and the mean SSIM of R, G and B. "none-420" and
"none-444" are the converter alone, no encoder: the best each layout can do.

For each it records the encoder delay per frame (as codec_bench.py) and the process's CPU time per second of video
(includes the converter's download and this script's frame copies; compare against the none-* rows). It writes
crops of the small red and blue text, 4x enlarged, per variant and side by side (crops-<clip>.png), and with
--save-streams the H.264 and HEVC streams for tools/chroma-decode.mjs, which times Chrome's decoding.

    python3 chroma_bench.py --picture desktop.png --out /tmp/chroma --fps 60 --kbps 8000
"""
import argparse
import collections
import json
import os
import pathlib
import statistics
import time

# GStreamer's GL elements on a headless host: EGL with no window.
os.environ.setdefault("GST_GL_PLATFORM", "egl")
os.environ.setdefault("GST_GL_WINDOW", "surfaceless")

import gi  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from codec_bench import pct, psnr, ssim  # noqa: E402

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
TEXT_COLUMN = 980   # tools/chroma-page.html: the text is left of this, the photo, colour strips and code right of it
PHOTO = (slice(14, 570), slice(998, 1902))   # the photo (rows, columns)
CROPS = [(16, 14, 336, 62), (20, 146, 340, 204), (16, 286, 336, 334)]   # red, dark and blue text lines

# Converters from the capture's BGRx to what a software encoder takes. vapostproc on the 780M blurs colour even when
# asked for Y444 (a one-pixel red/blue pattern comes out with each column a quarter of its neighbour), so a 4:4:4
# stream needs GL on the GPU or videoconvert on the CPU. The VA encoders always take vapostproc's NV12.
CONVERTERS = {"va": "vapostproc", "gl": "glupload ! glcolorconvert ! gldownload",
              "cpu": "videoconvert n-threads={threads}"}
VA = "rate-control=cbr bitrate={kbps} key-int-max=1024 b-frames=0 ref-frames=1 target-usage=7"
X264 = "x264enc tune=zerolatency speed-preset={preset} bitrate={kbps} key-int-max=3600 threads={threads}"
# name: (converter output caps, encoder, encoded caps, parser, CPU decoder)
AU = "stream-format=byte-stream,alignment=au"
VARIANTS = {
    "none-420": ("video/x-raw,format=I420", None, None, None, None),
    "none-444": ("video/x-raw,format=Y444", None, None, None, None),
    "hevc-va-420": ("video/x-raw(memory:VAMemory),format=NV12", f"vah265enc {VA}",
                    f"video/x-h265,profile=main,{AU}", "h265parse", "avdec_h265"),
    "h264-va-420": ("video/x-raw(memory:VAMemory),format=NV12", f"vah264enc {VA}",
                    f"video/x-h264,profile=constrained-baseline,{AU}", "h264parse", "avdec_h264"),
    "h264-x264-420": ("video/x-raw,format=I420", X264, f"video/x-h264,profile=high,{AU}", "h264parse", "avdec_h264"),
    "h264-x264-444": ("video/x-raw,format=Y444", X264, f"video/x-h264,profile=high-4:4:4,{AU}", "h264parse",
                      "avdec_h264"),
    "hevc-x265-444": ("video/x-raw,format=Y444",
                      "x265enc tune=zerolatency speed-preset={x265preset} bitrate={kbps} key-int-max=3600",
                      f"video/x-h265,{AU}", "h265parse", "avdec_h265"),
    "vp9-444": ("video/x-raw,format=Y444",
                "vp9enc deadline=1 cpu-used=8 end-usage=cbr target-bitrate={bps} lag-in-frames=0 row-mt=true "
                "threads={threads} keyframe-max-dist=3600", "video/x-vp9", "vp9parse", "vp9dec"),
    # av1enc did not keep to its target here (100 Mbit/s while scrolling) and is far too slow: listed for the record.
    "av1-aom-444": ("video/x-raw,format=Y444",
                    "av1enc usage-profile=realtime cpu-used=10 end-usage=cbr target-bitrate={kbps} lag-in-frames=0 "
                    "row-mt=true threads={threads} keyframe-max-dist=3600", "video/x-av1", "av1parse", "av1dec"),
}


# ---- Clips ------------------------------------------------------------------------------------------------------

def load_picture(path, w, h):
    """The picture as RGB (h, w, 3); a size other than its own repeats it (for timing larger screens)."""
    rgb = np.asarray(Image.open(path).convert("RGB"))
    if rgb.shape[:2] != (h, w):
        rgb = np.pad(rgb, ((0, max(0, h - rgb.shape[0])), (0, max(0, w - rgb.shape[1])), (0, 0)), mode="wrap")[:h, :w]
    return np.ascontiguousarray(rgb)


def bgrx(rgb):
    out = np.empty(rgb.shape[:2] + (4,), np.uint8)
    out[..., 0], out[..., 1], out[..., 2], out[..., 3] = rgb[..., 2], rgb[..., 1], rgb[..., 0], 255
    return out


class Still:
    """The picture with a 2 px text cursor blinking every quarter second at the end of the first line."""

    def __init__(self, rgb, fps):
        on = rgb.copy()
        on[16:30, 600:602] = 0
        self.rgb = [rgb, on]
        self.bytes = [bgrx(rgb).tobytes(), bgrx(on).tobytes()]
        self.period = max(1, fps // 4)

    def frame(self, i):
        return self.bytes[(i // self.period) % 2]

    def source(self, i):
        return self.rgb[(i // self.period) % 2]


class Scroll:
    """The picture scrolling 6 px a frame, wrapping round."""

    def __init__(self, rgb, fps, step=6):
        self.h = rgb.shape[0]
        self.step = step
        self.tall = np.concatenate([rgb, rgb])
        self.tall_bgrx = bgrx(self.tall)

    def frame(self, i):
        o = (self.step * i) % self.h
        return self.tall_bgrx[o:o + self.h].tobytes()

    def source(self, i):
        o = (self.step * i) % self.h
        return self.tall[o:o + self.h]


CLIPS = {"still": Still, "scroll": Scroll}


# ---- Encode and decode ------------------------------------------------------------------------------------------

def run_variant(clip, frames, fps, w, h, name, kbps, threads, preset, x265preset, convert="gl", keep=None):
    """Push the clip through converter and encoder at fps. Returns encoded frames (for none-*, the raw ones in keep,
    others None: a 3 GB container cannot hold them all), the encoder delays in ms, the CPU seconds the process used,
    and the caps that came out."""
    conv_caps, enc, enc_caps, parse, _dec = VARIANTS[name]
    converter = "vapostproc" if "VAMemory" in conv_caps else CONVERTERS[convert].format(threads=threads or 4)
    if enc:
        enc = enc.format(kbps=kbps, bps=kbps * 1000, threads=threads, preset=preset, x265preset=x265preset)
        tail = f"! {enc} name=enc ! {enc_caps} ! {parse} "
    else:   # back to RGB here: the converter's raw frames are padded, and only its video meta says how
        tail = "! videoconvert ! video/x-raw,format=RGB "
    # A queue of at most about 20 frames: an encoder that cannot keep up makes the push wait (wall_over grows)
    # instead of filling the container's memory.
    desc = (f"appsrc name=src is-live=true format=time block=true max-bytes={w * h * 4 * 20} "
            f"caps=video/x-raw,format=BGRx,width={w},height={h},framerate={fps}/1,colorimetry=sRGB "
            f"! {converter} ! {conv_caps},colorimetry=bt709 {tail}"
            f"! appsink name=sink sync=false emit-signals=true max-buffers=0")
    pipe = Gst.parse_launch(desc)
    src, sink = pipe.get_by_name("src"), pipe.get_by_name("sink")
    enc_el = pipe.get_by_name("enc")
    entered, delays, out, caps = collections.deque(), [], [], []

    def on_in(_pad, _info):
        entered.append(time.perf_counter())
        return Gst.PadProbeReturn.OK

    def on_out(_pad, info):
        buf = info.get_buffer()
        if entered and not buf.has_flags(Gst.BufferFlags.HEADER):
            delays.append((time.perf_counter() - entered.popleft()) * 1000)
        return Gst.PadProbeReturn.OK

    def on_sample(s):
        sample = s.emit("pull-sample")
        if not caps:
            caps.append(sample.get_caps().to_string())
        b = sample.get_buffer()
        if enc_el is None and keep is not None and len(out) not in keep:
            out.append((b"", True))
        else:
            out.append((b.extract_dup(0, b.get_size()), not b.has_flags(Gst.BufferFlags.DELTA_UNIT)))
        return Gst.FlowReturn.OK

    if enc_el is not None:
        enc_el.get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, on_in)
        enc_el.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, on_out)
    sink.connect("new-sample", on_sample)
    bus = pipe.get_bus()
    pipe.set_state(Gst.State.PLAYING)
    period = 1 / fps
    cpu0 = os.times()
    start = time.perf_counter() + 0.2
    for i in range(frames):
        buf = Gst.Buffer.new_wrapped(clip.frame(i))
        buf.pts = buf.dts = i * Gst.SECOND // fps
        buf.duration = Gst.SECOND // fps
        wait = start + i * period - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        src.emit("push-buffer", buf)
    src.emit("end-of-stream")
    msg = bus.timed_pop_filtered(120 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    wall = time.perf_counter() - start
    cpu1 = os.times()
    pipe.set_state(Gst.State.NULL)
    if msg and msg.type == Gst.MessageType.ERROR:
        err, dbg = msg.parse_error()
        raise RuntimeError(f"{name}: {err.message} {dbg}")
    cpu = (cpu1.user - cpu0.user) + (cpu1.system - cpu0.system)
    return out, delays, cpu, wall, caps[0] if caps else ""


def to_rgb(name, encoded, caps, w, h, keep):
    """Decode on the CPU (a 4:4:4 stream cannot use the AMD decoder) and convert to RGB as the stream says.
    Returns {frame index: RGB} for the frames in keep."""
    _conv, enc, _ec, parse, dec = VARIANTS[name]
    if not enc:
        return {i: np.frombuffer(encoded[i][0], np.uint8).reshape(h, w, 3) for i in keep}
    pipe = Gst.parse_launch(f"appsrc name=src format=time ! {parse} ! {dec} ! videoconvert ! video/x-raw,format=RGB "
                            f"! appsink name=sink sync=false emit-signals=true max-buffers=0")
    src, sink = pipe.get_by_name("src"), pipe.get_by_name("sink")
    src.set_property("caps", Gst.Caps.from_string(caps))
    frames, count = {}, [0]

    def on_sample(s):
        sample = s.emit("pull-sample")
        i = count[0]
        count[0] += 1
        if i in keep:
            b = sample.get_buffer()
            stride = b.get_size() // h
            frames[i] = (np.frombuffer(b.extract_dup(0, b.get_size()), np.uint8).reshape(h, stride)[:, :w * 3]
                         .reshape(h, w, 3))
        return Gst.FlowReturn.OK

    sink.connect("new-sample", on_sample)
    pipe.set_state(Gst.State.PLAYING)
    for i, (data, _key) in enumerate(encoded):
        b = Gst.Buffer.new_wrapped(data)
        b.pts = b.dts = i * Gst.SECOND // 60
        src.emit("push-buffer", b)
    src.emit("end-of-stream")
    msg = pipe.get_bus().timed_pop_filtered(120 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    pipe.set_state(Gst.State.NULL)
    if msg and msg.type == Gst.MessageType.ERROR:
        raise RuntimeError(f"decode {name}: {msg.parse_error()[0].message}")
    return frames


# ---- Scores -----------------------------------------------------------------------------------------------------

def luma(rgb):
    f = rgb.astype(np.float32)
    return 0.2126 * f[..., 0] + 0.7152 * f[..., 1] + 0.0722 * f[..., 2]


def score(src, dec):
    return dict(psnr=psnr(src, dec), psnr_text=psnr(src[:, :TEXT_COLUMN], dec[:, :TEXT_COLUMN]),
                psnr_photo=psnr(src[PHOTO], dec[PHOTO]),
                ssim_y=ssim(luma(src), luma(dec)),
                ssim_rgb=statistics.mean(ssim(src[..., c], dec[..., c]) for c in range(3)))


def crop_sheet(rows, path, scale=4):
    """rows: [(label, rgb frame)]; each row shows the CROPS side by side, enlarged without smoothing."""
    font = ImageFont.truetype(FONT, 18)
    tiles = []
    for label, frame in rows:
        parts = [Image.fromarray(np.ascontiguousarray(frame[y0:y1, x0:x1]))
                 .resize(((x1 - x0) * scale, (y1 - y0) * scale), Image.NEAREST)
                 for x0, y0, x1, y1 in CROPS]
        width = sum(p.width for p in parts) + 10 * (len(parts) - 1)
        tile = Image.new("RGB", (width, max(p.height for p in parts) + 28), (255, 255, 255))
        ImageDraw.Draw(tile).text((4, 2), label, font=font, fill=(0, 0, 0))
        x = 0
        for p in parts:
            tile.paste(p, (x, 28))
            x += p.width + 10
        tiles.append(tile)
    sheet = Image.new("RGB", (max(t.width for t in tiles), sum(t.height + 8 for t in tiles)), (200, 200, 200))
    y = 0
    for t in tiles:
        sheet.paste(t, (0, y))
        y += t.height + 8
    sheet.save(path)


# ---- Main -------------------------------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--picture")
    ap.add_argument("--out")
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--seconds", type=float, default=3)
    ap.add_argument("--kbps", default="8000")
    ap.add_argument("--variants", default=",".join(VARIANTS))
    ap.add_argument("--clips", default=",".join(CLIPS))
    ap.add_argument("--threads", type=int, default=0, help="encoder threads (0: the encoder decides)")
    ap.add_argument("--preset", default="superfast", help="x264 speed preset")
    ap.add_argument("--x265-preset", default="ultrafast")
    ap.add_argument("--convert", default="gl", choices=sorted(CONVERTERS),
                    help="converter for the software encoders and the none-* rows")
    ap.add_argument("--every", type=int, default=10, help="scroll: score every Nth frame")
    ap.add_argument("--no-score", action="store_true", help="timing only")
    ap.add_argument("--save-streams", action="store_true",
                    help="write each H.264 or HEVC stream as <clip>-<variant>-<kbps>.bin/.json for "
                         "tools/chroma-decode.mjs run")
    ap.add_argument("--compare", nargs=2, metavar=("SOURCE", "SHOWN"),
                    help="only score SHOWN against SOURCE (PNGs, for example a host screenshot and the frame a "
                         "viewer showed, from tools/chroma-test.mjs) and print the result")
    ap.add_argument("--mask", default="", help="with --compare: x0,y0,x1,y1 left out of the scores (the cursor)")
    args = ap.parse_args()
    if args.compare:
        src, shown = (np.asarray(Image.open(p).convert("RGB")).copy() for p in args.compare)
        if args.mask:
            x0, y0, x1, y1 = map(int, args.mask.split(","))
            shown[y0:y1, x0:x1] = src[y0:y1, x0:x1]
        print(json.dumps({k: round(v, 4 if k.startswith("ssim") else 2) for k, v in score(src, shown).items()}))
        return
    if not args.picture or not args.out:
        ap.error("--picture and --out are needed")
    Gst.init(None)
    w, h = map(int, args.size.split("x"))
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rgb = load_picture(args.picture, w, h)
    frames = int(args.fps * args.seconds)
    results = []
    for clip_name in args.clips.split(","):
        clip = CLIPS[clip_name](rgb, args.fps)
        sheet = [("source", clip.source(frames - 1))]
        for name in args.variants.split(","):
            kbps_list = [0] if name.startswith("none") else map(int, args.kbps.split(","))
            for kbps in kbps_list:
                keep = ({0, frames - 1} if clip_name == "still" else set(range(0, frames, args.every)))
                try:
                    encoded, delays, cpu, wall, caps = run_variant(clip, frames, args.fps, w, h, name, kbps,
                                                                  args.threads, args.preset, args.x265_preset,
                                                                  args.convert, keep)
                except RuntimeError as error:
                    print(json.dumps(dict(clip=clip_name, variant=name, kbps=kbps, error=str(error)[:300])),
                          flush=True)
                    continue
                seconds = frames / args.fps
                sizes = [len(d) for d, _k in encoded]
                if args.save_streams and name.startswith(("h264", "hevc")):
                    stem, index, offset = f"{clip_name}-{name}-{kbps}", [], 0
                    with open(out / f"{stem}.bin", "wb") as f:
                        for data, key in encoded:
                            f.write(data)
                            index.append([offset, len(data), int(key)])
                            offset += len(data)
                    (out / f"{stem}.json").write_text(json.dumps({"codec": "sps", "fps": args.fps, "frames": index}))
                r = dict(clip=clip_name, variant=name, kbps=kbps, size=args.size, fps=args.fps,
                         convert="va" if name.startswith(("hevc-va", "h264-va")) else args.convert,
                         preset=args.preset if "x264" in name else None,
                         frames_in=frames, frames_out=len(encoded), cpu_cores=round(cpu / wall, 2),
                         cpu_ms_per_frame=round(cpu * 1000 / frames, 2), wall_over=round(wall - seconds, 2))
                if delays:
                    r.update(enc_ms_avg=round(statistics.mean(delays), 2), enc_ms_p95=round(pct(delays, 95), 2),
                             enc_ms_max=round(max(delays), 2),
                             enc_ms_last10=round(statistics.mean(delays[-10:]), 2),
                             mbps=round(sum(sizes) * 8 / seconds / 1e6, 2), kb_first=round(sizes[0] / 1000, 1))
                if not args.no_score and args.size == "1920x1080":
                    decoded = to_rgb(name, encoded, caps, w, h, keep)
                    if clip_name == "still":
                        for tag, i in (("key", 0), ("last", frames - 1)):
                            for k, v in score(clip.source(i), decoded[i]).items():
                                r[f"{tag}_{k}"] = round(v, 4 if k.startswith("ssim") else 2)
                        sheet.append((f"{name} {kbps or ''}", decoded[frames - 1]))
                        if name.endswith("444") or name.endswith("420"):
                            sheet_key = out / f"key-{name}-{kbps}.png"
                            crop_sheet([("source", clip.source(0)), (f"{name} {kbps} key frame", decoded[0])],
                                       sheet_key)
                    else:
                        s = [score(clip.source(i), decoded[i]) for i in sorted(decoded)]
                        for k in s[0]:
                            vals = [x[k] for x in s]
                            nd = 4 if k.startswith("ssim") else 2
                            r[f"avg_{k}"], r[f"min_{k}"] = round(statistics.mean(vals), nd), round(min(vals), nd)
                    r["caps"] = caps.split(",")[0] + ("," + caps.split("profile=")[1].split(",")[0]
                                                      if "profile=" in caps else "")
                results.append(r)
                print(json.dumps(r), flush=True)
        if len(sheet) > 1:
            crop_sheet(sheet, out / f"crops-{clip_name}-{args.convert}.png")
    results_file = f"results-{args.size}-{args.fps}-{args.convert}-{args.preset}.json"
    (out / results_file).write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
