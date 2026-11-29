#!/usr/bin/env python3
"""Heliostat trial sender: GNOME screen -> GStreamer -> WebRTC -> a browser tab.

One viewer at a time. Serves the test page and the signalling websocket on one port.
"""
import argparse
import asyncio
import json
import pathlib
import statistics
import threading
import time

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstSdp", "1.0")
gi.require_version("GstWebRTC", "1.0")
from aiohttp import web  # noqa: E402
from gi.repository import GLib, Gst, GstSdp, GstWebRTC  # noqa: E402

from mutter_capture import MutterCapture, node_serial  # noqa: E402

HERE = pathlib.Path(__file__).parent

PIPELINE = (
    "pipewiresrc name=src target-object={serial} do-timestamp=true keepalive-time=1000 "
    "! videoconvert name=conv n-threads=4 ! video/x-raw,format=I420 "
    "! x264enc name=enc tune=zerolatency speed-preset={preset} bitrate={bitrate} key-int-max=3600 "
    "! video/x-h264,profile=constrained-baseline "
    "! h264parse config-interval=-1 "
    "! rtph264pay name=pay aggregate-mode=zero-latency config-interval=-1 pt=96 "
    "! application/x-rtp,media=video,encoding-name=H264,payload=96 "
    "! webrtcbin name=rtc bundle-policy=max-bundle latency=0"
)


class Session:
    """One viewer: a capture, a pipeline and a WebRTC connection."""

    def __init__(self, ws, loop, args):
        self.ws = ws
        self.loop = loop
        self.args = args
        self.capture = MutterCapture()
        self.pipe = None
        self.rtc = None
        self.channel = None
        self.last_pts = {}
        self.stage_ms = {}
        self.frames = 0
        self.lock = threading.Lock()
        self.stats_timer = None

    def send(self, message):
        asyncio.run_coroutine_threadsafe(self.ws.send_str(json.dumps(message)), self.loop)

    def start(self):
        node, connector = self.capture.start()
        print(f"capturing {connector} from PipeWire node {node}", flush=True)
        self.pipe = Gst.parse_launch(PIPELINE.format(serial=node_serial(node), preset=self.args.preset, bitrate=self.args.bitrate))
        self.rtc = self.pipe.get_by_name("rtc")
        self.rtc.connect("on-negotiation-needed", self.on_negotiation_needed)
        self.rtc.connect("on-ice-candidate", self.on_ice_candidate)
        self.pipe.get_by_name("src").get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, self.on_captured)
        both = Gst.PadProbeType.BUFFER | Gst.PadProbeType.BUFFER_LIST
        for element, stage in (("conv", "converted"), ("enc", "encoded"), ("pay", "packetized")):
            self.pipe.get_by_name(element).get_static_pad("src").add_probe(both, self.stage_probe, stage)
        self.pipe.get_bus().add_signal_watch()
        self.pipe.get_bus().connect("message::error", self.on_error)
        self.pipe.set_state(Gst.State.READY)
        self.channel = self.rtc.emit("create-data-channel", "control", None)
        self.pipe.set_state(Gst.State.PLAYING)
        self.stats_timer = GLib.timeout_add(1000, self.report)

    def stop(self):
        if self.stats_timer:
            GLib.source_remove(self.stats_timer)
            self.stats_timer = None
        if self.pipe:
            self.pipe.set_state(Gst.State.NULL)
            self.pipe = None
        self.capture.stop()

    # Signalling

    def on_negotiation_needed(self, _rtc):
        print("negotiation needed", flush=True)
        self.rtc.emit("create-offer", None, Gst.Promise.new_with_change_func(self.on_offer, None))

    def on_offer(self, promise, _data):
        # Keep the reply referenced: the offer inside it is only valid while the reply is alive.
        reply = promise.get_reply()
        offer = reply.get_value("offer")
        sdp = offer.sdp.as_text()
        self.rtc.emit("set-local-description", offer, Gst.Promise.new())
        print("offer created,", len(sdp), "bytes", flush=True)
        self.send({"type": "offer", "sdp": sdp})

    def on_ice_candidate(self, _rtc, mline, candidate):
        self.send({"type": "ice", "sdpMLineIndex": mline, "candidate": candidate})

    def handle(self, message):
        print("from browser:", message["type"], flush=True)
        if message["type"] == "answer":
            _result, sdp = GstSdp.SDPMessage.new_from_text(message["sdp"])
            answer = GstWebRTC.WebRTCSessionDescription.new(GstWebRTC.WebRTCSDPType.ANSWER, sdp)
            self.rtc.emit("set-remote-description", answer, Gst.Promise.new())
        elif message["type"] == "ice" and message.get("candidate"):
            self.rtc.emit("add-ice-candidate", message["sdpMLineIndex"], message["candidate"])

    def on_error(self, _bus, message):
        error, debug = message.parse_error()
        print("pipeline error:", error.message, debug, flush=True)
        self.send({"type": "error", "message": error.message})

    # Host-side timing: from a frame leaving capture to its first packet leaving the packetizer.

    def on_captured(self, _pad, _info):
        with self.lock:
            self.frames += 1
        return Gst.PadProbeReturn.OK

    def stage_probe(self, pad, info, stage):
        """Record how long after capture a frame reaches this point in the pipeline.

        Capture stamps each frame with the pipeline's running time. Later elements may shift timestamps (x264enc
        adds 1000 hours), so the pad's own segment is used to turn a timestamp back into running time.
        """
        if info.type & Gst.PadProbeType.BUFFER_LIST:
            buffers = info.get_buffer_list()
            buffer = buffers.get(0) if buffers.length() else None
        else:
            buffer = info.get_buffer()
        clock = self.pipe.get_clock() if self.pipe else None
        segment_event = pad.get_sticky_event(Gst.EventType.SEGMENT, 0)
        if buffer is None or clock is None or segment_event is None or buffer.pts == Gst.CLOCK_TIME_NONE:
            return Gst.PadProbeReturn.OK
        if self.last_pts.get(stage) == buffer.pts:
            return Gst.PadProbeReturn.OK
        self.last_pts[stage] = buffer.pts
        stamped = segment_event.parse_segment().to_running_time(Gst.Format.TIME, buffer.pts)
        elapsed = (clock.get_time() - self.pipe.get_base_time() - stamped) / 1e6
        with self.lock:
            self.stage_ms.setdefault(stage, []).append(elapsed)
        return Gst.PadProbeReturn.OK

    def report(self):
        with self.lock:
            stages, self.stage_ms = self.stage_ms, {}
            frames, self.frames = self.frames, 0
        stats = {"type": "host", "capturedFps": frames, "samples": len(stages.get("packetized", []))}
        for stage, samples in stages.items():
            samples.sort()
            stats[stage] = {
                "avg": round(statistics.fmean(samples), 2),
                "p95": round(samples[max(0, int(len(samples) * 0.95) - 1)], 2),
                "max": round(samples[-1], 2),
            }
        if self.channel and self.channel.get_property("ready-state") == GstWebRTC.WebRTCDataChannelState.OPEN:
            self.channel.emit("send-string", json.dumps(stats))
        return True


async def websocket(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    session = Session(ws, asyncio.get_running_loop(), request.app["args"])
    try:
        session.start()
        async for message in ws:
            session.handle(json.loads(message.data))
    finally:
        session.stop()
    return ws


async def index(_request):
    return web.FileResponse(HERE / "index.html")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--bitrate", type=int, default=8000, help="kbit/s")
    parser.add_argument("--preset", default="superfast")
    args = parser.parse_args()

    Gst.init(None)
    threading.Thread(target=GLib.MainLoop().run, daemon=True).start()
    app = web.Application()
    app["args"] = args
    app.add_routes([web.get("/", index), web.get("/ws", websocket)])
    web.run_app(app, port=args.port, print=lambda *_: print(f"listening on :{args.port}", flush=True))


if __name__ == "__main__":
    main()
