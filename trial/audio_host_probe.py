#!/usr/bin/env python3
"""How long the host's own sound path takes: from playing a click into the desktop's output to the sender's capture
seeing it, before encoding. Run on the host, in the desktop session (needs its PipeWire).

    python3 audio_host_probe.py [--clicks 20] [--source @DEFAULT_MONITOR@] [--capture-buffer-us 10000]
        [--capture-latency-us 5000]

Uses the same click player as the audio delay test (audio_stream.Clicker) and the sender's capture settings.
"""
import argparse
import statistics
import threading
import time

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

import audio_stream  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--clicks", type=int, default=20)
    parser.add_argument("--source", default="@DEFAULT_MONITOR@")
    parser.add_argument("--capture-buffer-us", type=int, default=10000)
    parser.add_argument("--capture-latency-us", type=int, default=5000)
    args = parser.parse_args()
    Gst.init(None)
    threading.Thread(target=GLib.MainLoop().run, daemon=True).start()
    capture = Gst.parse_launch(
        f"pulsesrc device={args.source} buffer-time={args.capture_buffer_us} latency-time={args.capture_latency_us} "
        "! audioconvert ! audio/x-raw,format=F32LE,rate=48000,channels=2 "
        "! appsink name=s emit-signals=true sync=false max-buffers=50 drop=true")
    state = {"armed": False, "seen": None}

    def sample(sink):
        buf = sink.emit("pull-sample").get_buffer()
        if state["armed"]:
            ok, info = buf.map(Gst.MapFlags.READ)
            if ok:
                try:
                    data = memoryview(info.data).cast("f")
                    if any(abs(x) > 0.1 for x in data):
                        state["seen"] = time.monotonic_ns()
                        state["armed"] = False
                finally:
                    buf.unmap(info)
        return Gst.FlowReturn.OK

    capture.get_by_name("s").connect("new-sample", sample)
    capture.set_state(Gst.State.PLAYING)
    clicker = audio_stream.Clicker()
    time.sleep(1.0)
    results = []
    for i in range(args.clicks + 1):
        state["seen"] = None
        state["armed"] = True
        GLib.idle_add(clicker.click)
        deadline = time.monotonic() + 1.0
        while state["seen"] is None and time.monotonic() < deadline:
            time.sleep(0.001)
        if i > 0 and state["seen"] is not None and clicker.clicked_at is not None:
            results.append((state["seen"] - clicker.clicked_at) / 1e6)
        time.sleep(0.25)
    capture.set_state(Gst.State.NULL)
    clicker.stop()
    results.sort()
    if not results:
        print("no clicks seen")
        return
    print(f"click to capture: n={len(results)} min {results[0]:.1f} median {statistics.median(results):.1f} "
          f"p95 {results[int(len(results) * 0.95) - 1]:.1f} max {results[-1]:.1f} ms")


if __name__ == "__main__":
    main()
