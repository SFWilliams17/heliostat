#!/usr/bin/env python3
"""Picture quality of the sender's stream, measured against a reference clip playing on the captured screen.

The clip (gen_ref.sh) plays full screen in a loop. For each setting this starts a sender, reads its encoded video
off the WebSocket as a viewer would, decodes the recording with ffmpeg, matches every decoded frame to the clip's
frame by the number drawn in its corner, and scores the pairs: PSNR (numpy), SSIM (ffmpeg) and VMAF (the vmaf
tool, if installed). It also keeps the host's own figures for the run: bitrate, frame rate, capture to sent.

    sh e2e/quality/gen_ref.sh              once: makes ~/quality/ref.y4m (750 MB)
    sh e2e/quality/play.sh                 plays it full screen, and checks the screen against the clip
    python3 e2e/quality/quality.py         every setting; or name some (the names are in SETTINGS below)

Needs ffmpeg, mpv, grim and numpy, a headless Hyprland at 1920x1080 and a GPU encoder. Each setting starts a
sender and so a capture; read the warning at the top of e2e/smoke.py before running this on a desktop you use.
chroma.py, matrix.py and convert_only.sh look into where colour is lost: see the top of each.
"""
import argparse
import asyncio
import json
import pathlib
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

import aiohttp
import numpy as np

W, H = 1920, 1080
FRAME = W * H * 3 // 2
PART = 80          # frames in each part of the clip
PARTS = ("mandelbrot", "testsrc2", "grain")


def cbr(codec, kbps, extra=""):
    return {"codec": codec, "kbps": kbps, "extra": extra, "correct": True}


def cqp(codec, qp):
    return {"codec": codec, "kbps": 100000, "extra": f"rate-control=cqp qpi={qp} qpp={qp}", "correct": False}


SETTINGS = {}
for _kbps in (8000, 16000, 30000, 50000, 80000):
    SETTINGS[f"hevc-cbr-{_kbps // 1000}"] = cbr("hevc", _kbps)
for _kbps in (16000, 50000):
    SETTINGS[f"hevc-cbr-{_kbps // 1000}-tu4"] = cbr("hevc", _kbps, "target-usage=4")
    SETTINGS[f"hevc-cbr-{_kbps // 1000}-tu1"] = cbr("hevc", _kbps, "target-usage=1")
    SETTINGS[f"h264-cbr-{_kbps // 1000}"] = cbr("h264", _kbps)
for _qp in (10, 16, 20, 24, 28):
    SETTINGS[f"hevc-cqp-{_qp}"] = cqp("hevc", _qp)
SETTINGS["hevc-cqp-20-tu1"] = {**cqp("hevc", 20), "extra": "rate-control=cqp qpi=20 qpp=20 target-usage=1"}


class Reference:
    def __init__(self, path):
        with open(path, "rb") as f:
            header = f.readline()
        assert header.startswith(b"YUV4MPEG2") and b"W1920 H1080" in header, header
        self.start = len(header)
        self.data = np.memmap(path, dtype=np.uint8, mode="r")
        self.count = (len(self.data) - self.start) // (FRAME + 6)

    def frame(self, n):
        at = self.start + n * (FRAME + 6) + 6
        return self.data[at:at + FRAME]


def frame_number(frame):
    """The number drawn in the frame's corner, or None when the marker blocks are not where the clip has them."""
    row = 16 * W
    if frame[row + 32 * 10 + 16] < 128 or frame[row + 32 * 11 + 16] > 128:
        return None
    return sum(1 << i for i in range(10) if frame[row + 32 * i + 16] > 128)


async def record(smoke, sender, password, setting, seconds, warmup, path):
    arguments = ["--encoder", "va", "--codec", setting["codec"], "--bitrate", str(setting["kbps"]), "--no-adapt",
                 "--no-audio", "--no-datagrams"]
    if not setting["correct"]:
        arguments.append("--no-bitrate-correction")
    if setting["extra"]:
        arguments += ["--x264", setting["extra"]]
    await sender.start(arguments)
    reports, frames, sizes = [], 0, []
    jar = aiohttp.CookieJar(unsafe=True)
    async with aiohttp.ClientSession(cookie_jar=jar, connector=aiohttp.TCPConnector(ssl=False)) as http:
        async with http.post(sender.url + "/login", data={"password": password}, allow_redirects=False) as response:
            assert response.status == 302, response.status
        codecs = "hevc,h264" if setting["codec"] == "hevc" else "h264"
        ws = await http.ws_connect(sender.url.replace("https", "wss") + f"/ws?codecs={codecs}", origin=sender.url,
                                   max_msg_size=0)
        started = time.monotonic()
        asked = recording = None
        with open(path, "wb") as out:
            while True:
                message = await asyncio.wait_for(ws.receive(), 10)
                now = time.monotonic()
                if message.type == aiohttp.WSMsgType.BINARY and message.data[0] == 1:
                    data = message.data
                    await ws.send_str(json.dumps({"type": "ack", "id": int.from_bytes(data[4:8], "little")}))
                    if asked is None and now - started >= warmup:
                        asked = now
                        await ws.send_str(json.dumps({"type": "keyframe"}))
                    elif asked is not None and recording is None and data[1] & 1:
                        recording = now
                    if recording is not None:
                        if now - recording >= seconds:
                            break
                        out.write(data[16:])
                        frames += 1
                        sizes.append(len(data) - 16)
                elif message.type == aiohttp.WSMsgType.TEXT:
                    report = json.loads(message.data)
                    if report.get("type") == "host" and recording is not None:
                        reports.append(report)
                elif message.type != aiohttp.WSMsgType.BINARY:
                    raise RuntimeError(f"the socket closed: {message}")
        await ws.close()
    encoder = [line for line in sender.log().splitlines() if line.startswith("encoder:")]
    await sender.stop()
    sent = [r["sent"] for r in reports if r.get("sent")]
    return {"frames": frames, "seconds": seconds, "kbps": round(sum(sizes) * 8 / seconds / 1000),
            "fps": round(frames / seconds, 1), "largest_frame_kb": round(max(sizes) / 1000),
            "capture_to_sent_avg_ms": round(sum(s["avg"] for s in sent) / len(sent), 2) if sent else None,
            "capture_to_sent_p95_ms": max(s["p95"] for s in sent) if sent else None,
            "encoder": encoder[-1] if encoder else ""}


def mse(a, b):
    d = a.astype(np.int16) - b
    return float(np.mean(d * d, dtype=np.float64))


def psnr(value):
    return round(10 * np.log10(255 * 255 / value), 2) if value > 0 else 99.0


def score(recording, reference, work):
    """Decode, pair each frame with the clip's, score. Returns the figures overall and for each part of the clip."""
    decoded, paired = work / "dec.yuv", work / "ref.yuv"
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=codec_name,profile,pix_fmt,color_range,color_space,color_transfer,color_primaries",
                            "-of", "json", str(recording)], capture_output=True, text=True).stdout
    stream = (json.loads(probe).get("streams") or [{}])[0]
    ffmpeg = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-i", str(recording), "-fps_mode", "passthrough",
                               "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"], stdout=subprocess.PIPE)
    numbers, planes, unmatched = [], [], 0
    luma = W * H
    with open(decoded, "wb") as dec, open(paired, "wb") as ref:
        while True:
            raw = ffmpeg.stdout.read(FRAME)
            if len(raw) < FRAME:
                break
            frame = np.frombuffer(raw, dtype=np.uint8)
            n = frame_number(frame)
            if n is None or n >= reference.count:
                unmatched += 1
                continue
            original = reference.frame(n)
            numbers.append(n)
            planes.append((mse(frame[:luma], original[:luma]),
                           mse(frame[luma:luma + luma // 4], original[luma:luma + luma // 4]),
                           mse(frame[luma + luma // 4:], original[luma + luma // 4:])))
            dec.write(raw)
            ref.write(original.tobytes())
    ffmpeg.wait()
    result = {"stream": stream, "matched": len(numbers), "unmatched": unmatched,
              "distinct": len(set(numbers)), "repeats": len(numbers) - len(set(numbers))}
    if not numbers:
        return result
    raw_input = ["-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{W}x{H}", "-r", "60"]
    ssim_log = work / "ssim.log"
    subprocess.run(["ffmpeg", "-loglevel", "error", *raw_input, "-i", str(decoded), *raw_input, "-i", str(paired),
                    "-lavfi", f"ssim=stats_file={ssim_log}", "-f", "null", "-"], check=True, cwd=work)
    ssim = [float(re.search(r" Y:([0-9.]+)", line).group(1)) for line in ssim_log.read_text().splitlines()]
    vmaf = None
    if shutil.which("vmaf"):
        out = work / "vmaf.json"
        subprocess.run(["vmaf", "-r", str(paired), "-d", str(decoded), "-w", str(W), "-h", str(H), "-p", "420",
                        "-b", "8", "--threads", "4", "--json", "-o", str(out), "-q"], check=True)
        vmaf = [f["metrics"]["vmaf"] for f in json.loads(out.read_text())["frames"]]
    numbers = np.array(numbers)
    planes = np.array(planes)

    def figures(mask):
        if not mask.any():
            return None
        y, u, v = planes[mask].mean(axis=0)
        figure = {"frames": int(mask.sum()), "psnr_y": psnr(y), "psnr_u": psnr(u), "psnr_v": psnr(v),
                  "psnr_y_worst": psnr(planes[mask][:, 0].max()),
                  "ssim_y": round(float(np.mean(np.array(ssim)[mask])), 4)}
        if vmaf:
            figure["vmaf"] = round(float(np.mean(np.array(vmaf)[mask])), 1)
            figure["vmaf_worst"] = round(float(np.min(np.array(vmaf)[mask])), 1)
        return figure

    result["all"] = figures(np.ones(len(numbers), dtype=bool))
    for index, part in enumerate(PARTS):
        result[part] = figures(numbers // PART == index)
    decoded.unlink()
    paired.unlink()
    return result


async def run(args):
    sys.path.insert(0, str(pathlib.Path(args.e2e).expanduser()))
    import smoke
    smoke.SRC = pathlib.Path(args.src).expanduser().resolve()
    reference = Reference(pathlib.Path(args.ref).expanduser())
    out = pathlib.Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    work = pathlib.Path(tempfile.mkdtemp(prefix="quality-", dir=out))
    password = secrets.token_urlsafe(18)
    sender = smoke.Sender(work, smoke.free_port(), smoke.wayland_display())
    sender.set_password(password)
    try:
        for name in args.names or list(SETTINGS):
            setting = SETTINGS[name]
            recording = out / f"{name}.{'h265' if setting['codec'] == 'hevc' else 'h264'}"
            try:
                result = {"name": name, **setting,
                          **await record(smoke, sender, password, setting, args.seconds, args.warmup, recording)}
                result.update(score(recording, reference, work))
            except Exception as error:
                result = {"name": name, "error": f"{type(error).__name__}: {error}",
                          "log": sender.log()[-600:]}
            finally:
                await sender.stop()
            if not args.keep:
                recording.unlink(missing_ok=True)
            with open(out / "results.jsonl", "a") as f:
                f.write(json.dumps(result) + "\n")
            a = result.get("all") or {}
            print(f"{name:20} {result.get('kbps', '-'):>7} kbit/s {result.get('fps', '-'):>5} fps  "
                  f"PSNR-Y {a.get('psnr_y', '-')}  SSIM {a.get('ssim_y', '-')}  VMAF {a.get('vmaf', '-')}  "
                  f"sent {result.get('capture_to_sent_avg_ms', '-')} ms  matched {result.get('matched', '-')}"
                  f"{'  ' + result['error'] if 'error' in result else ''}", flush=True)
            await asyncio.sleep(args.pause)
    finally:
        sender.kill()
        shutil.rmtree(work, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("names", nargs="*")
    here = pathlib.Path(__file__).resolve().parent
    parser.add_argument("--src", default=str(here.parent.parent / "src"), help="directory with sender_ws.py")
    parser.add_argument("--e2e", default=str(here.parent), help="directory with smoke.py (its Sender is used)")
    parser.add_argument("--ref", default="~/quality/ref.y4m")
    parser.add_argument("--out", default="~/quality/out")
    parser.add_argument("--seconds", type=float, default=6)
    parser.add_argument("--warmup", type=float, default=4)
    parser.add_argument("--pause", type=float, default=8, help="seconds between senders (each starts a capture)")
    parser.add_argument("--keep", action="store_true", help="keep the recordings")
    args = parser.parse_args()
    unknown = [n for n in args.names if n not in SETTINGS]
    if unknown:
        parser.error(f"no such setting: {unknown}; there are {', '.join(SETTINGS)}")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
