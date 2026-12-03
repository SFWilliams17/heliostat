#!/usr/bin/env python3
"""What repeating a still picture into an encoder does to its quality, frame by frame.

A still screen is sharpened by encoding the same picture again (refine.py). Whether that works, how fast, and at
what cost depends on the encoder's rate control. This pushes a screenshot through the live sender's encoder
settings as the capture would deliver it: SCROLL frames of the picture scrolling into place at 120 fps (live
motion, so the last live frame is as soft as a real one), then the still picture once more as the last live frame,
then REPEATS copies of it spaced --gap ms apart. For every frame from the last live one on it records the size,
whether it is a key frame, and PSNR and SSIM of the decoded picture against the screenshot.

--change names an encoder property to set before the first repeat (for example qpp=10 or max-qp=20), to see
whether a setting change starts a new sequence (a key frame) on that encoder.

    python3 refine_bench.py page.png --codec hevc --kbps 16000
"""
import argparse
import json
import re
import time

import gi
import numpy as np
from PIL import Image

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst, GstVideo  # noqa: E402

from codec_bench import planes, psnr, ssim, to_i420  # noqa: E402

W, H = 1920, 1080
VA_COMMON = "rate-control=cbr bitrate={kbps} key-int-max=1024 b-frames=0 ref-frames=1 target-usage=7"
ENCODERS = {
    # The live sender's settings (sender_ws.py).
    "hevc": dict(enc=f"vah265enc {VA_COMMON}", caps="video/x-h265,profile=main,stream-format=byte-stream,alignment=au",
                 dec="h265parse ! vah265dec", va=True),
    "h264": dict(enc=f"vah264enc {VA_COMMON}",
                 caps="video/x-h264,profile=constrained-baseline,stream-format=byte-stream,alignment=au",
                 dec="h264parse ! vah264dec", va=True),
    "x264": dict(enc="x264enc tune=zerolatency speed-preset=superfast bitrate={kbps} key-int-max=3600",
                 caps="video/x-h264,profile=constrained-baseline,stream-format=byte-stream,alignment=au",
                 dec="h264parse ! openh264dec", va=False),
}


def frames_for(image, scroll):
    """The picture scrolling up into place over `scroll` frames, then still."""
    rgb = np.asarray(Image.open(image).convert("RGB"))[:H, :W]
    tall = np.concatenate([rgb, rgb], axis=0)
    step = 6
    moving = [to_i420(tall[(scroll - i) * step:(scroll - i) * step + H]) for i in range(scroll)]
    return moving, to_i420(rgb)


def run(image, codec, kbps, scroll, repeats, gap_ms, change, extra=""):
    c = ENCODERS[codec]
    encoder = c["enc"].format(kbps=kbps)
    for setting in extra.split():  # a property given again replaces the live setting
        encoder = re.sub(rf"(?<![\w-]){setting.split('=')[0]}=\S+", "", encoder)
    encoder += " " + extra
    # Not vapostproc: from system memory it hands the VA encoders a picture with broken colour (the decoded chroma
    # averages what the luma does). The live capture arrives as DMA-BUF.
    convert = "videoconvert ! video/x-raw,format=NV12 ! " if c["va"] else ""
    pipe = Gst.parse_launch(
        f"appsrc name=src is-live=true format=time "
        f"caps=video/x-raw,format=I420,width={W},height={H},framerate=0/1,max-framerate=120/1 "
        f"! {convert}{encoder} name=enc ! {c['caps']} "
        f"! appsink name=sink sync=false emit-signals=true max-buffers=0")
    src, enc, sink = (pipe.get_by_name(n) for n in ("src", "enc", "sink"))
    out = []

    def on_sample(s):
        b = s.emit("pull-sample").get_buffer()
        out.append((b.extract_dup(0, b.get_size()), not b.has_flags(Gst.BufferFlags.DELTA_UNIT)))
        return Gst.FlowReturn.OK

    sink.connect("new-sample", on_sample)
    pipe.set_state(Gst.State.PLAYING)
    moving, still = frames_for(image, scroll)
    schedule = [(i / 120, f) for i, f in enumerate(moving)]
    t = scroll / 120
    schedule.append((t, still))
    first_repeat = len(schedule)
    for _ in range(repeats):
        t += gap_ms / 1000
        schedule.append((t, still))
    start = time.perf_counter() + 0.2
    for i, (at, (y, u, v)) in enumerate(schedule):
        if i == first_repeat and change:
            name, value = change.split("=")
            Gst.util_set_object_arg(enc, name, value)
        buf = Gst.Buffer.new_wrapped(y.tobytes() + u.tobytes() + v.tobytes())
        buf.pts = buf.dts = int(at * Gst.SECOND)
        wait = start + at - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        src.emit("push-buffer", buf)
    src.emit("end-of-stream")
    pipe.get_bus().timed_pop_filtered(30 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    pipe.set_state(Gst.State.NULL)
    decoded = decode(c, [d for d, _ in out])
    sy, su, sv = still
    rows = []
    for i in range(scroll, len(out)):
        dy, du, dv = planes(decoded[i], W, H)
        rows.append({"frame": i - scroll, "bytes": len(out[i][0]), "key": out[i][1],
                     "psnr_y": round(psnr(sy, dy), 2), "psnr_uv": round((psnr(su, du) + psnr(sv, dv)) / 2, 2),
                     "ssim": round(ssim(sy, dy), 5)})
    live_bytes = [len(d) for d, _ in out[scroll // 2:scroll]]
    return {"codec": codec, "kbps": kbps, "gap_ms": gap_ms, "change": change, "extra": extra,
            "live_frame_bytes": round(sum(live_bytes) / len(live_bytes)), "frames": rows}


def decode(c, encoded):
    pipe = Gst.parse_launch(f"appsrc name=src format=time caps={c['caps']} ! {c['dec']} ! videoconvert "
                            f"! video/x-raw,format=I420,width={W},height={H} "
                            f"! appsink name=sink sync=false emit-signals=true max-buffers=0")
    src, sink = pipe.get_by_name("src"), pipe.get_by_name("sink")
    frames = []

    def on_sample(s):
        sample = s.emit("pull-sample")
        frames.append(packed_i420(sample))
        return Gst.FlowReturn.OK

    sink.connect("new-sample", on_sample)
    pipe.set_state(Gst.State.PLAYING)
    for i, data in enumerate(encoded):
        b = Gst.Buffer.new_wrapped(data)
        b.pts = b.dts = i * Gst.SECOND // 120
        src.emit("push-buffer", b)
    src.emit("end-of-stream")
    pipe.get_bus().timed_pop_filtered(60 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    pipe.set_state(Gst.State.NULL)
    return frames


def packed_i420(sample):
    """The frame's three planes packed one after another, without the padding a decoder may leave in them."""
    info = GstVideo.VideoInfo.new_from_caps(sample.get_caps())
    buffer = sample.get_buffer()
    meta = GstVideo.buffer_get_video_meta(buffer)
    offsets = list(meta.offset)[:3] if meta else [info.offset[i] for i in range(3)]
    strides = list(meta.stride)[:3] if meta else [info.stride[i] for i in range(3)]
    data = np.frombuffer(buffer.extract_dup(0, buffer.get_size()), np.uint8)
    out = []
    for plane, (w, h) in enumerate(((W, H), (W // 2, H // 2), (W // 2, H // 2))):
        rows = data[offsets[plane]:offsets[plane] + strides[plane] * h].reshape(h, strides[plane])
        out.append(rows[:, :w].tobytes())
    return b"".join(out)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("image")
    parser.add_argument("--codec", choices=sorted(ENCODERS), default="hevc")
    parser.add_argument("--kbps", type=int, default=16000)
    parser.add_argument("--scroll", type=int, default=60)
    parser.add_argument("--repeats", type=int, default=12)
    parser.add_argument("--gap", type=float, default=30, help="ms between repeats")
    parser.add_argument("--change", default="", help="encoder property=value to set before the first repeat")
    parser.add_argument("--extra", default="", help="more encoder properties from the start, for example min-qp=0")
    args = parser.parse_args()
    Gst.init(None)
    print(json.dumps(run(args.image, args.codec, args.kbps, args.scroll, args.repeats, args.gap, args.change,
                         args.extra)))


if __name__ == "__main__":
    main()
