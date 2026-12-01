#!/usr/bin/env python3
"""Heliostat sender: Wayland screen -> GStreamer -> H.264 or HEVC frames to Chrome.

The browser decodes the frames itself with WebCodecs, which skips WebRTC's jitter buffer and render queue.
One viewer at a time. Serves the viewer page and the WebSocket on one port.

Wire format, one binary WebSocket message per encoded frame (little-endian):
    u8  kind        1 = video
    u8  flags       bit 0 = key frame
    u16 reserved
    u32 frame id
    f64 timestamp   microseconds, increasing
    ... H.264 or HEVC access unit, Annex B
Text messages carry JSON: host timings from the sender, key frame requests from the page.

Codec: the page lists what it can decode in the WebSocket URL (`/ws?codecs=hevc,h264`). With `--codec hevc` a page
that lists hevc gets HEVC; any other page gets H.264. The page reads which one from the stream itself.
"""
import argparse
import asyncio
import json
import pathlib
import re
import statistics
import struct
import threading
import time

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from aiohttp import web  # noqa: E402
from gi.repository import GLib, Gst, GstVideo  # noqa: E402

from mutter_capture import MutterCapture, node_serial  # noqa: E402
from portal_capture import STREAM_PROPERTIES, PortalCapture  # noqa: E402
import connection_limit  # noqa: E402
import web_auth  # noqa: E402
from flow_control import TICK_SECONDS, FlowControl  # noqa: E402
from frame_gate import KEEPALIVE_GATED_MS, KEEPALIVE_MS, FrameGate  # noqa: E402
from rate_trim import WINDOW_SECONDS, RateTrim  # noqa: E402

try:
    from datagram_transport import DatagramServer  # needs aioquic
except ImportError:
    DatagramServer = None

try:
    import audio_stream
except ImportError:
    audio_stream = None

try:
    from wayland_input import WaylandInput
except ImportError:  # pywayland or xkbcommon missing: video only
    WaylandInput = None

HERE = pathlib.Path(__file__).parent
HEADER = struct.Struct("<BBHId")   # WebSocket binary messages: type (1 video, 2 audio), flags, 0, id, timestamp us
FLAG_KEY = 1
MAX_PENDING_SENDS = 4
# Key frames asked for by the page: at most one per interval, and a request made while one is already on its way
# is the same request (the page reports a lost frame over the datagrams and over the WebSocket). The pipeline
# repeats the screen every KEEPALIVE_MS, so a key frame asked for comes out within about that long; after
# KEY_FRAME_WAIT without one the request counts as lost and the next one is passed on again.
KEY_FRAME_INTERVAL = 0.1
KEY_FRAME_WAIT = 1.5
MAX_MESSAGE_BYTES = 65536   # the page sends small JSON only; anything longer closes its socket
KEY_MAX = 0x2ff             # highest Linux evdev key or button code

PIPELINE = (
    "pipewiresrc name=src {source} do-timestamp=true keepalive-time={keepalive} "
    "! {convert} name=conv ! {caps} "
    "! {encoder} name=enc "
    "! {encoded_caps} "
    "! appsink name=sink emit-signals=true sync=false max-buffers=2 drop=false"
)


# Encoders, the converter that feeds each, and the raw caps between them. Every encoder is set for low delay:
# no B-frames, no look-ahead, constant bitrate, one long key frame interval (the page asks for a key frame when it
# needs one).
ENCODERS = {
    "x264": "x264enc tune=zerolatency speed-preset={preset} bitrate={bitrate} key-int-max=3600 {extra}",
    "va": "{va} rate-control=cbr bitrate={bitrate} key-int-max=1024 b-frames=0 ref-frames=1 target-usage=7 {extra}",
}
# HEVC needs the GPU encoder; it matches H.264 at half the bitrate or less and encodes faster (measured on an
# AMD Radeon 780M). Viewers whose Chrome cannot decode it get H.264.
VA_ELEMENTS = {"h264": "vah264enc", "hevc": "vah265enc"}
ENCODED_CAPS = {"h264": "video/x-h264,profile={profile},stream-format=byte-stream,alignment=au",
                "hevc": "video/x-h265,profile=main,stream-format=byte-stream,alignment=au"}
CONVERTERS = {"x264": "videoconvert n-threads=4", "va": "vapostproc"}
CAPS = {"va": "video/x-raw(memory:VAMemory),format=NV12"}


def _number(value, limit):
    """A finite number from the page, no larger than limit either way; ValueError otherwise. JSON's true and false
    are numbers to Python, and 1e999 parses to infinity."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not -limit <= value <= limit:
        raise ValueError(f"not a number within {limit}: {value!r}")
    return value


class Session:
    """One viewer: a capture, a pipeline and a WebSocket."""

    def __init__(self, ws, loop, args, datagrams=None, viewer_codecs=()):
        self.ws = ws
        self.codec = "hevc" if args.codec == "hevc" and "hevc" in viewer_codecs else "h264"
        # Datagram path (datagram_transport.py): when the page opens a WebTransport session with the token this
        # session gives it, frames go out as datagrams with error correction instead of over the WebSocket.
        self.datagram_server = datagrams
        self.dt = None
        self.key_asked = 0.0        # when the encoder was last asked for a key frame on the page's behalf
        self.key_due = False        # asked, and no key frame has come out of the encoder since
        self.key_timer = None
        self.bad_messages = 0
        self.stopped = False
        self.lost_frames = 0
        self.loop = loop
        self.args = args
        self.capture = PortalCapture() if args.capture == "portal" else MutterCapture()
        self.pipe = None
        self.sink = None
        self.frame_id = 0
        self.pending = 0
        self.waiting_for_key = False
        self.frames = 0
        self.dropped = 0
        self.last_pts = {}
        self.stage_ms = {}
        self.lock = threading.Lock()
        self.stats_timer = None
        self.input = None
        # Host side of the input-to-display test: a pointer move marked as a probe, and how long until a captured
        # frame shows the cursor at its target.
        self.probe = None
        self.probe_results = []
        # Connection health: acknowledgements from the page drive the bitrate and frame skipping (flow_control.py).
        self.flow = FlowControl(args.bitrate, min_kbps=args.min_bitrate) if args.adapt else None
        self.adapt_timer = None
        # What should really be sent (flow control moves it), and the correction that makes a VA encoder send it
        # (rate_trim.py): the encoder is given target times trim.scale. The trim needs the frame rate in the
        # encoder's caps, so it is made when the first frame comes out.
        self.target_kbps = args.bitrate
        self.given_kbps = args.bitrate
        # With a VA encoder, flow control lowers the output by leaving frames out before the encoder, and changes
        # the encoder's bitrate (its level) only for a big, lasting move: every change starves the picture for
        # about 1.5 s (frame_gate.py).
        self.gate = (FrameGate(args.bitrate, args.min_bitrate)
                     if self.flow and args.encoder == "va" and args.frame_gate else None)
        self.level_kbps = args.bitrate
        self.keepalive_ms = KEEPALIVE_MS
        self.gate_dropped_seen = {"report": 0, "trim": 0}
        self.trim_wanted = args.encoder == "va" and args.bitrate_correction
        self.trim = None
        self.trim_timer = None
        self.encoded_bytes = 0  # what the encoder handed out since the last report, sent or skipped
        # Sound (audio_stream.py): Opus packets, the last few kept so each datagram can carry an earlier one too.
        self.audio = None
        self.audio_recent = {}
        self.clicker = None

    def start(self):
        args = self.args
        size = None
        if args.capture == "portal":
            fd, serial, size = self.capture.start()
            print(f"capturing through the portal: PipeWire stream {serial}, size {size}", flush=True)
            source = f'fd={fd} target-object={serial} stream-properties="{STREAM_PROPERTIES}"'
        else:
            node, connector = self.capture.start()
            print(f"capturing {connector} from PipeWire node {node}", flush=True)
            source = f"target-object={node_serial(node)}"
        encoder = ENCODERS[args.encoder].format(preset=args.preset, bitrate=self.encoder_kbps(args.bitrate),
                                                extra=args.x264,
                                                va=VA_ELEMENTS[self.codec])
        convert = args.convert or CONVERTERS[args.encoder]
        caps = args.caps or (f"video/x-raw,format={args.format}" if args.encoder == "x264" else CAPS[args.encoder])
        description = PIPELINE.format(source=source, keepalive=KEEPALIVE_MS, convert=convert, caps=caps,
                                      encoder=encoder,
                                      encoded_caps=ENCODED_CAPS[self.codec].format(profile=args.profile))
        print("pipeline:", description, flush=True)
        self.pipe = Gst.parse_launch(description)
        self.sink = self.pipe.get_by_name("sink")
        self.sink.connect("new-sample", self.on_sample)
        both = Gst.PadProbeType.BUFFER | Gst.PadProbeType.BUFFER_LIST
        self.pipe.get_by_name("src").get_static_pad("src").add_probe(both, self.on_captured)
        for element, pad, stage in (("conv", "sink", "toConvert"), ("conv", "src", "converted"),
                                    ("enc", "src", "encoded")):
            self.pipe.get_by_name(element).get_static_pad(pad).add_probe(both, self.stage_probe, stage)
        if self.trim_wanted or self.gate:
            self.pipe.get_by_name("conv").get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, self.on_offered)
        self.pipe.get_bus().add_signal_watch()
        self.pipe.get_bus().connect("message::error", self.on_error)
        self.pipe.get_bus().connect("message::eos", self.on_eos)
        self.pipe.set_state(Gst.State.PLAYING)
        self.stats_timer = GLib.timeout_add(1000, self.report)
        if self.flow:
            self.adapt_timer = GLib.timeout_add(int(TICK_SECONDS * 1000), self.adapt)
        if self.trim_wanted:
            self.trim_timer = GLib.timeout_add(int(WINDOW_SECONDS * 1000), self.trim_rate)
        if args.audio:
            if audio_stream is None:
                print("audio: audio_stream.py could not load, no sound", flush=True)
            else:
                try:
                    self.audio = audio_stream.AudioStream(self.on_audio, args.audio_device, args.audio_bitrate)
                    self.audio.start()
                    print(f"audio: Opus {args.audio_bitrate} kbit/s from {args.audio_device}", flush=True)
                except Exception as error:  # the stream still works without sound
                    print(f"audio: not available: {error}", flush=True)
                    self.audio = None
        if args.input == "wayland":
            if WaylandInput is None:
                print("input: pywayland or xkbcommon not installed, input is off", flush=True)
            else:
                try:
                    # Pointer positions from the page are in the stream's pixels, so the virtual pointer needs the
                    # captured screen's size (the portal gives it; without it, WaylandInput uses the output's mode).
                    extent = tuple(int(v) for v in size) if size and len(size) == 2 else ()
                    self.input = WaylandInput(args.wayland_display or None, *extent)
                    print("input: virtual pointer and keyboard ready", flush=True)
                except Exception as error:  # the stream still works without input
                    print(f"input: not available: {error}", flush=True)

    def stop(self):
        # The datagram session ends with the session it belongs to (event loop thread). Left open, it went on taking
        # input and key frame requests after the WebSocket had closed, also after a sign-out, until the page closed
        # it or QUIC timed out.
        self.stopped = True
        dt, self.dt = self.dt, None
        if dt is not None:
            dt.protocol.close()
        if self.stats_timer:
            GLib.source_remove(self.stats_timer)
            self.stats_timer = None
        if self.adapt_timer:
            GLib.source_remove(self.adapt_timer)
            self.adapt_timer = None
        if self.trim_timer:
            GLib.source_remove(self.trim_timer)
            self.trim_timer = None
        with self.lock:
            key_timer, self.key_timer = self.key_timer, None
        if key_timer:
            GLib.source_remove(key_timer)
        if self.pipe:
            self.pipe.set_state(Gst.State.NULL)
            # The watch holds the bus, and the bus two file descriptors, until it is removed.
            self.pipe.get_bus().remove_signal_watch()
            self.pipe = None
            self.sink = None
        if self.audio:
            self.audio.stop()
            self.audio = None
        if self.clicker:
            self.clicker.stop()
            self.clicker = None
        if self.input:
            self.input.close()
            self.input = None
        self.capture.stop()

    def request_key_frame(self):
        sink = self.sink  # stop() clears it from another thread
        if sink:
            event = GstVideo.video_event_new_upstream_force_key_unit(Gst.CLOCK_TIME_NONE, True, 0)
            sink.send_event(event)
        return False

    def want_key_frame(self):
        """The page needs a key frame (any thread). Passed on to the encoder at most once per KEY_FRAME_INTERVAL,
        so a page that keeps asking cannot turn the stream into key frames. A request that comes too soon is kept
        and served when the interval ends, never dropped: the page asks again because the last one did not help."""
        with self.lock:
            now = time.monotonic()
            if self.key_timer is not None or (self.key_due and now - self.key_asked < KEY_FRAME_WAIT):
                return
            wait = self.key_asked + KEY_FRAME_INTERVAL - now
            if wait > 0:
                self.key_timer = GLib.timeout_add(max(1, int(wait * 1000)), self.key_frame_timer)
                return
            self.key_asked, self.key_due = now, True
        GLib.idle_add(self.request_key_frame)

    def key_frame_timer(self):
        with self.lock:
            self.key_timer = None
            self.key_asked, self.key_due = time.monotonic(), True
        return self.request_key_frame()

    def handle(self, message):
        """One JSON message from the page, off the WebSocket or an input datagram (event loop thread). The page is
        signed in, but what it sends is still checked here: a wrong type or a value out of range is dropped, so it
        can neither raise into the socket's loop (which would end the session) nor reach the compositor."""
        try:
            self.apply(message)
        except (KeyError, TypeError, ValueError, OverflowError, AttributeError) as error:
            self.bad_messages += 1
            if self.bad_messages <= 5:
                print(f"viewer: dropped a bad message: {type(error).__name__}: {error}", flush=True)

    def apply(self, message):
        if self.stopped:
            return
        kind = message.get("type")
        if kind == "keyframe":
            self.want_key_frame()
            return
        if kind == "ack":
            if self.flow:
                frame_id = int(_number(message["id"], 0xffffffff))
                with self.lock:
                    self.flow.on_ack(frame_id)
            return
        if kind == "audioprobe":  # the audio delay test: play a click into the desktop's sound output
            GLib.idle_add(self.click)
            return
        if kind == "ping":  # round trip over the same socket as video and input
            sent = message.get("t")
            self.send_json({"type": "pong", "t": sent if isinstance(sent, (int, float)) else None})
            return
        if not self.input:
            return
        if kind == "pointer":
            received = time.monotonic_ns()
            x, y = int(_number(message["x"], 1e6)), int(_number(message["y"], 1e6))
            self.input.move_to(x, y)
            if message.get("probe"):
                with self.lock:
                    self.probe = {"x": x, "y": y, "received": received, "injected": time.monotonic_ns()}
        elif kind == "move":
            self.input.move_by(_number(message["dx"], 1e5), _number(message["dy"], 1e5))
        elif kind == "button":
            self.input.button(self.evdev_code(message["button"]), bool(message["down"]))
        elif kind == "wheel":
            self.input.scroll(_number(message.get("dx", 0), 1e5), _number(message.get("dy", 0), 1e5))
        elif kind == "key":
            self.input.key(self.evdev_code(message["code"]), bool(message["down"]))
        elif kind == "release":
            self.input.release_all()

    @staticmethod
    def evdev_code(value):
        """A Linux key or button code, 1 to KEY_MAX. Before codes were checked here, one too large for the Wayland
        message raised with the key already noted as held; the virtual keyboard's connection was then never closed,
        and the sender crashed a few sessions later."""
        code = _number(value, KEY_MAX)
        if code < 1 or code != int(code):
            raise ValueError(f"not a key or button code: {value!r}")
        return int(code)

    def send_json(self, data):
        """Queue one JSON message for the page, from any thread. A socket that has closed is not an error here."""
        asyncio.run_coroutine_threadsafe(self.ws.send_str(json.dumps(data)), self.loop)

    def on_error(self, _bus, message):
        error, debug = message.parse_error()
        print("pipeline error:", error.message, debug, flush=True)
        self.end("the host's capture or encoder stopped")

    def on_eos(self, _bus, _message):
        print("pipeline: the stream ended", flush=True)
        self.end("the host's capture ended")

    def end(self, reason):
        """A pipeline that has stopped sends nothing more, and the page cannot tell that from a still screen: the
        reports keep coming. Close the socket instead, with the reason: the page reconnects, which starts a new
        capture and a new pipeline."""
        asyncio.run_coroutine_threadsafe(self.ws.close(code=1011, message=reason.encode()), self.loop)

    def click(self):
        if audio_stream is None:
            return False
        if self.clicker is None:
            self.clicker = audio_stream.Clicker()  # the first click of a test may come late while its stream starts
        return self.clicker.click()

    # Sending

    def on_audio(self, seq, timestamp_us, payload):
        """One Opus packet, on a GStreamer thread."""
        self.audio_recent[seq] = (timestamp_us, payload)
        self.audio_recent.pop(seq - audio_stream.REDUNDANCY_BACK - 1, None)
        dt = self.dt
        if dt is not None:
            packet = audio_stream.pack(seq, timestamp_us, payload,
                                       self.audio_recent.get(seq - audio_stream.REDUNDANCY_BACK))
            self.loop.call_soon_threadsafe(dt.send_packet, packet)
            return
        message = HEADER.pack(2, 0, 0, seq, timestamp_us) + payload
        asyncio.run_coroutine_threadsafe(self.ws.send_bytes(message), self.loop)

    def on_sample(self, sink):
        sample = sink.emit("pull-sample")
        if sample is None:  # the sink is stopping
            return Gst.FlowReturn.OK
        buffer = sample.get_buffer()
        key = not buffer.has_flags(Gst.BufferFlags.DELTA_UNIT)
        self.record_stage(sink.get_static_pad("sink"), buffer, "sent")
        with self.lock:
            if key:
                self.key_due = False
            self.encoded_bytes += buffer.get_size()
            if self.trim_wanted and self.trim is None:
                self.make_trim()
            if self.trim:
                self.trim.on_frame(buffer.get_size(), self.given_kbps)
            if self.gate:
                self.gate.on_encoded(buffer.get_size(), key)

        # TCP delivers everything in order, so a slow link builds a queue. When it does, skip frames until the
        # next key frame rather than let delay pile up. With --adapt the page's acknowledgements show the queue;
        # without it, only frames still waiting in this process are counted.
        with self.lock:
            if self.flow:
                skip, ask = self.flow.should_skip(key)
                if skip:
                    if ask:
                        GLib.idle_add(self.request_key_frame)
                    self.dropped += 1
                    return Gst.FlowReturn.OK
            elif self.pending >= MAX_PENDING_SENDS and not key:
                if not self.waiting_for_key:
                    self.waiting_for_key = True
                    GLib.idle_add(self.request_key_frame)
                self.dropped += 1
                return Gst.FlowReturn.OK
            if self.waiting_for_key and not key:
                self.dropped += 1
                return Gst.FlowReturn.OK
            if not self.flow:
                self.waiting_for_key = False
            self.pending += 1
            self.frame_id += 1
            frame_id = self.frame_id

        ok, info = buffer.map(Gst.MapFlags.READ)
        if not ok:
            with self.lock:
                self.pending -= 1  # counted above, and nothing will be sent
            return Gst.FlowReturn.OK
        try:
            frame = bytes(info.data)
        finally:
            buffer.unmap(info)
        dt = self.dt
        if dt is not None:
            with self.lock:
                self.pending -= 1  # no send completion to wait for on this path
                if self.flow:
                    self.flow.on_send(frame_id, len(frame))
            self.loop.call_soon_threadsafe(dt.send_frame, frame_id, frame, key, buffer.pts / 1000.0)
            return Gst.FlowReturn.OK
        payload = HEADER.pack(1, FLAG_KEY if key else 0, 0, frame_id, buffer.pts / 1000.0) + frame
        if self.flow:
            with self.lock:
                self.flow.on_send(frame_id, len(payload))
        future = asyncio.run_coroutine_threadsafe(self.ws.send_bytes(payload), self.loop)
        future.add_done_callback(self.on_sent)
        return Gst.FlowReturn.OK

    # Datagram session events (called on the event loop thread)

    def attach_datagrams(self, session):
        if self.stopped:  # the token was redeemed after its WebSocket had closed
            session.protocol.close()
            return
        self.dt = session
        print("datagrams: WebTransport session open, video now goes as datagrams", flush=True)
        GLib.idle_add(self.request_key_frame)

    def detach_datagrams(self, session):
        if self.dt is session:
            self.dt = None
            print("datagrams: session closed, video back on the WebSocket", flush=True)
            if self.flow:
                # Frames sent into a session that died are never acknowledged. Left as they are, the backlog
                # they show never clears, every later frame is skipped for it, and nothing is sent that the
                # page could acknowledge: the picture stays frozen for good.
                with self.lock:
                    self.flow.on_done(self.frame_id)
            # Input in flight on the dead session never arrives, a key release included, and the page sends what
            # follows over the WebSocket. Let go of what is held; a key still down comes back with its next repeat.
            if self.input:
                try:
                    self.input.release_all()
                except Exception as error:
                    print(f"input: release failed: {error}", flush=True)
            GLib.idle_add(self.request_key_frame)

    def on_datagram_ack(self, frame_id):
        if self.flow:
            with self.lock:
                self.flow.on_ack(frame_id)

    def on_datagram_done(self, frame_id):
        if self.flow:
            with self.lock:
                self.flow.on_done(frame_id)

    def on_datagram_lost(self, frame_id):
        """The page gave up on a frame it could not rebuild: it needs a key frame to carry on."""
        with self.lock:
            self.lost_frames += 1
            if self.flow:
                # Done with, but no delay sample: the page gives up 60 to 200 ms after the frame should have come,
                # and that wait is its own timeout, not a queue. note_loss is how loss reaches the bitrate.
                self.flow.on_done(frame_id)
                self.flow.note_loss()
        self.want_key_frame()

    def encoder_kbps(self, kbps):
        """The figure to give the encoder so it really sends kbps. Flow control and the stats work in what is sent;
        only the encoder sees the corrected number."""
        return int(round(kbps * (self.trim.scale if self.trim else 1.0)))

    def make_trim(self):
        """Called with the lock held, on the first encoded frame: read the encoder's frame rate and start the trim."""
        caps = self.pipe.get_by_name("enc").get_static_pad("sink").get_current_caps() if self.pipe else None
        # The capture's caps say framerate=0/1 (frames come when the screen changes) and max-framerate=120/1; the
        # encoder budgets each frame for the maximum. This PyGObject's structures have no get_fraction, so read the
        # caps string.
        text = caps.to_string() if caps else ""
        num, den = 0, 1
        for name in ("framerate", "max-framerate"):
            found = re.search(r"(?<![\w-])" + name + r"=\(fraction\)(\d+)/(\d+)", text)
            if found and int(found.group(1)) > 0:
                num, den = int(found.group(1)), int(found.group(2))
                break
        if num > 0 and den > 0:
            self.trim = RateTrim(num / den)
            print(f"bitrate: correcting for {num / den:g} fps in the encoder's caps", flush=True)
        else:
            self.trim_wanted = False
            print(f"bitrate: the encoder's caps give no frame rate, no bitrate correction: {text}", flush=True)

    def on_offered(self, _pad, _info):
        """Every converted frame, before the encoder: count it for the trim, and let the frame gate leave it out."""
        with self.lock:
            if self.trim:
                self.trim.on_offered()
            if self.gate and not self.gate.offer(time.monotonic()):
                return Gst.PadProbeReturn.DROP
        return Gst.PadProbeReturn.OK

    def set_encoder_bitrate(self):
        """Give the encoder the corrected figure for its level. Called with the lock held."""
        self.given_kbps = self.encoder_kbps(self.level_kbps)
        pipe = self.pipe  # stop() clears it from another thread
        if pipe:
            pipe.get_by_name("enc").set_property("bitrate", self.given_kbps)

    def adapt(self):
        """Every quarter second: let flow control pick the bitrate."""
        level = None
        with self.lock:
            # Frames lost whole on the datagram path are never acknowledged; flow control decides when silence
            # means lost and not late (see give_up_stalled). The next frame out is then a key frame.
            given_up = self.flow.give_up_stalled(time.monotonic()) if self.flow and self.dt is not None else 0
            if given_up:
                print(f"datagrams: {given_up} frames never acknowledged, given up as lost", flush=True)
            new = self.flow.tick() if self.flow else None
            if new:
                self.target_kbps = new
            if self.gate:
                level = self.gate.update(self.target_kbps, time.monotonic())
                if level:
                    self.level_kbps = level
                    self.set_encoder_bitrate()
                keepalive = KEEPALIVE_GATED_MS if self.gate.gating else KEEPALIVE_MS
            elif new:
                self.level_kbps = new
                self.set_encoder_bitrate()
        if self.gate:
            # While frames are left out, the last frame of a burst may be one of them: repeat the screen sooner.
            pipe = self.pipe
            if keepalive != self.keepalive_ms and pipe:
                self.keepalive_ms = keepalive
                pipe.get_by_name("src").set_property("keepalive-time", keepalive)
            if level and self.args.log_bitrate:
                print(f"bitrate: encoder level {level} kbit/s for a target of {self.target_kbps}", flush=True)
        return True

    def trim_rate(self):
        """Every two seconds: correct the figure the VA encoder is given so it sends what was asked."""
        with self.lock:
            gated = self.gate_dropped_since("trim") > 0
            scale = self.trim.tick(hold=gated) if self.trim else None
            if scale:
                self.set_encoder_bitrate()
                given, level = self.given_kbps, self.level_kbps
        if scale and self.args.log_bitrate:
            print(f"bitrate: encoder given {given} kbit/s to send {level} (x{scale:.2f})", flush=True)
        return True

    def gate_dropped_since(self, reader):
        """Frames the gate left out since this reader last asked. Called with the lock held."""
        if not self.gate:
            return 0
        count = self.gate.dropped - self.gate_dropped_seen[reader]
        self.gate_dropped_seen[reader] = self.gate.dropped
        return count

    def on_sent(self, _future):
        with self.lock:
            self.pending -= 1

    # Host-side timing: how long after capture a frame reaches each stage.

    def on_captured(self, pad, info):
        with self.lock:
            self.frames += 1
            probe = self.probe
        if probe is not None and info.type & Gst.PadProbeType.BUFFER:
            self.check_probe(pad, info.get_buffer(), probe)
        return Gst.PadProbeReturn.OK

    def check_probe(self, pad, buffer, probe):
        """Look for the cursor at the probe's target in a captured frame (system-memory BGRx/BGRA frames only)."""
        arrived = time.monotonic_ns()
        caps = pad.get_current_caps()
        if caps is None or caps.get_features(0).contains("memory:DMABuf"):
            return
        video_info = GstVideo.VideoInfo.new_from_caps(caps)
        if video_info is None or video_info.finfo.n_planes != 1:
            return
        stride, box = video_info.stride[0], 12
        ok, mapped = buffer.map(Gst.MapFlags.READ)
        if not ok:
            return
        try:
            data = mapped.data
            peak = 0
            for y in range(max(0, probe["y"] - box), min(video_info.height, probe["y"] + box)):
                row = y * stride
                start = row + max(0, probe["x"] - box) * 4
                end = row + min(video_info.width, probe["x"] + box) * 4
                peak = max(peak, max(data[start:end]))
        finally:
            buffer.unmap(mapped)
        if peak > 150:
            with self.lock:
                if self.probe is probe:
                    self.probe = None
                    self.probe_results.append({
                        "handleMs": round((probe["injected"] - probe["received"]) / 1e6, 2),
                        "injectToCaptureMs": round((arrived - probe["injected"]) / 1e6, 2)})

    def stage_probe(self, pad, info, stage):
        if info.type & Gst.PadProbeType.BUFFER_LIST:
            buffers = info.get_buffer_list()
            buffer = buffers.get(0) if buffers.length() else None
        else:
            buffer = info.get_buffer()
        if buffer is not None:
            self.record_stage(pad, buffer, stage)
        return Gst.PadProbeReturn.OK

    def record_stage(self, pad, buffer, stage):
        """Capture stamps each frame with the pipeline's running time; x264enc shifts timestamps, so the pad's
        segment turns a timestamp back into running time before comparing it with the clock."""
        pipe = self.pipe
        clock = pipe.get_clock() if pipe else None
        segment_event = pad.get_sticky_event(Gst.EventType.SEGMENT, 0)
        if clock is None or segment_event is None or buffer.pts == Gst.CLOCK_TIME_NONE:
            return
        if self.last_pts.get(stage) == buffer.pts:
            return
        self.last_pts[stage] = buffer.pts
        stamped = segment_event.parse_segment().to_running_time(Gst.Format.TIME, buffer.pts)
        elapsed = (clock.get_time() - pipe.get_base_time() - stamped) / 1e6
        with self.lock:
            self.stage_ms.setdefault(stage, []).append(elapsed)

    def report(self):
        with self.lock:
            stages, self.stage_ms = self.stage_ms, {}
            frames, self.frames = self.frames, 0
            dropped, self.dropped = self.dropped, 0
            encoded, self.encoded_bytes = self.encoded_bytes, 0
        with self.lock:
            probes, self.probe_results = self.probe_results, []
        stats = {"type": "host", "capturedFps": frames, "droppedForQueue": dropped, "probes": probes,
                 "encodedKbps": round(encoded * 8 / 1000)}
        if self.flow:
            with self.lock:
                stats["flow"] = self.flow.stats()
        if self.gate:
            with self.lock:
                stats["encoderLevelKbps"] = self.level_kbps
                stats["gateFps"] = round(self.gate.rate, 1) if self.gate.gating and self.gate.rate else None
                stats["gated"] = self.gate_dropped_since("report")
        if self.trim:
            stats["encoderScale"] = round(self.trim.scale, 2)
            stats["encoderPace"] = round(self.trim.pace, 2)
        stats["transport"] = "datagram" if self.dt else "websocket"
        if self.dt:
            try:
                stats["datagrams"] = self.dt.stats()
            except Exception as error:  # a reading of aioquic internals; never let it break the report
                stats["datagrams"] = {"error": str(error)}
        stats["lostFrames"] = self.lost_frames
        if self.audio:
            stats["audioPackets"] = self.audio.packets
        for stage, samples in stages.items():
            samples.sort()
            stats[stage] = {
                "avg": round(statistics.fmean(samples), 2),
                "p95": round(samples[max(0, int(len(samples) * 0.95) - 1)], 2),
                "max": round(samples[-1], 2),
            }
        self.send_json(stats)
        return True


async def websocket(request):
    # heartbeat: a viewer that vanishes without closing (sleep, network gone) is noticed within about 10 s,
    # so its session stops and any held keys are released.
    ws = web.WebSocketResponse(compress=False, max_msg_size=MAX_MESSAGE_BYTES, heartbeat=5)
    await ws.prepare(request)
    transport = request.transport
    sock = transport.get_extra_info("socket") if transport else None
    if sock is not None:
        import socket
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    datagrams = request.app.get("datagrams")
    viewer_codecs = request.query.get("codecs", "h264").split(",")
    session = Session(ws, asyncio.get_running_loop(), request.app["args"], datagrams, viewer_codecs)
    request.app["sessions"].add(session)
    try:
        try:
            session.start()
        except Exception as error:  # the portal refused, an encoder is missing, ...
            # Close with the reason, so the page can show why there is no picture instead of only retrying.
            print(f"session: could not start: {error}", flush=True)
            await ws.close(code=1011, message=f"the host could not start the stream: {error}"
                           .encode("ascii", "replace")[:120])
            return ws
        if datagrams is not None:
            offer = {"type": "datagrams", "token": datagrams.issue_token(session)}
            if datagrams.certificate_hashes():
                # QUIC has a self-signed certificate, which Chrome takes only by hash. It goes to the page here,
                # on the signed-in socket, and nowhere else, so a network attacker cannot make the page pin his.
                offer["certHashes"] = datagrams.certificate_hashes()
            await ws.send_str(json.dumps(offer))
        async for message in ws:
            if message.type == web.WSMsgType.TEXT:
                try:
                    data = json.loads(message.data)
                except ValueError:
                    continue
                session.handle(data)
    finally:
        request.app["sessions"].discard(session)
        session.stop()
    return ws


async def close_viewers(app):
    """Shutting down (SIGTERM): close the viewers' sockets. The web server otherwise waits for each socket's handler
    to end by itself, which it does only when the viewer leaves."""
    for session in list(app["sessions"]):
        await session.ws.close(code=1001, message=b"the host is shutting down")


async def index(_request):
    return web.FileResponse(HERE / "webcodecs.html")


async def datagram_script(_request):
    return web.FileResponse(HERE / "datagram.js", headers={"Content-Type": "text/javascript"})


async def audio_script(_request):
    return web.FileResponse(HERE / "audio.js", headers={"Content-Type": "text/javascript"})


async def audio_worklet_script(_request):
    return web.FileResponse(HERE / "audio-worklet.js", headers={"Content-Type": "text/javascript"})


async def input_script(_request):
    return web.FileResponse(HERE / "input.js", headers={"Content-Type": "text/javascript"})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8082)
    parser.add_argument("--bind", default="0.0.0.0",
                        help="address to listen on; 127.0.0.1 keeps it off the LAN (Tailscale in userspace mode still reaches it)")
    parser.add_argument("--set-password", action="store_true",
                        help="set the sign-in password (asks twice, or reads one line from stdin) and exit")
    parser.add_argument("--config-dir", default=str(web_auth.default_config_dir()),
                        help="where the password hash and the self-signed certificate are kept")
    parser.add_argument("--cert", default="", help="TLS certificate (PEM); default: a self-signed one")
    parser.add_argument("--key", default="", help="TLS private key (PEM) for --cert")
    parser.add_argument("--insecure-http", action="store_true",
                        help="plain HTTP, no TLS; only for testing through an SSH forward to localhost")
    parser.add_argument("--bitrate", type=int, default=8000, help="kbit/s; the most flow control will use")
    parser.add_argument("--min-bitrate", type=int, default=500, help="kbit/s; the least flow control will go to")
    parser.add_argument("--bitrate-correction", action=argparse.BooleanOptionalAction, default=True,
                        help="measure what a VA encoder really sends and correct the figure it is given (rate_trim.py)")
    parser.add_argument("--frame-gate", action=argparse.BooleanOptionalAction, default=True,
                        help="with a VA encoder, lower the output by leaving frames out rather than by changing the "
                             "encoder's bitrate, which starves the picture for about 1.5 s (frame_gate.py)")
    parser.add_argument("--log-bitrate", action="store_true", help="print every change of the encoder's figure")
    parser.add_argument("--datagrams", action=argparse.BooleanOptionalAction, default=True,
                        help="offer video over WebTransport datagrams with error correction (needs HTTPS and aioquic)")
    parser.add_argument("--quic-congestion", default="heliostat-steady",
                        help="QUIC congestion control for datagrams: heliostat-steady (no shrinking on loss) or reno")
    parser.add_argument("--quic-cert-lifetime", type=int, default=0, metavar="SECONDS",
                        help="without --cert: how long each of QUIC's own certificates lasts (default 10 days; Chrome "
                             "takes at most under 14 days). Shorter is for testing the replacement")
    parser.add_argument("--audio", action=argparse.BooleanOptionalAction, default=True,
                        help="send the desktop's sound (Opus, from PipeWire through its PulseAudio interface)")
    parser.add_argument("--audio-device", default="@DEFAULT_MONITOR@",
                        help="PulseAudio source to capture; default: the monitor of the default output")
    parser.add_argument("--audio-bitrate", type=int, default=96, help="kbit/s for Opus")
    parser.add_argument("--adapt", action=argparse.BooleanOptionalAction, default=True,
                        help="adjust bitrate and skip frames from the page's acknowledgements (--no-adapt: fixed)")
    parser.add_argument("--capture", choices=["portal", "mutter"], default="portal",
                        help="portal: the desktop portal (Hyprland, GNOME, KDE); mutter: GNOME's own interface")
    parser.add_argument("--input", choices=["wayland", "none"], default="wayland",
                        help="wayland: inject mouse and keyboard through the compositor's virtual input protocols")
    parser.add_argument("--wayland-display", default="",
                        help="compositor socket to inject input into (default: $WAYLAND_DISPLAY)")
    parser.add_argument("--encoder", choices=sorted(ENCODERS), default="x264",
                        help="x264 on the CPU, or va for the GPU through VA-API (AMD, Intel)")
    parser.add_argument("--preset", default="superfast", help="x264 speed preset")
    parser.add_argument("--convert", default="",
                        help="GStreamer element (with properties) that converts the captured frames; "
                             "default depends on the encoder")
    parser.add_argument("--format", default="I420", help="raw format handed to x264")
    parser.add_argument("--caps", default="", help="raw caps between converter and encoder; overrides --format")
    parser.add_argument("--codec", choices=["h264", "hevc"], default="h264",
                        help="hevc (needs --encoder va): HEVC for viewers whose Chrome decodes it, H.264 for the rest")
    parser.add_argument("--profile", default="constrained-baseline", help="H.264 profile to ask the encoder for")
    parser.add_argument("--x264", default="", help="extra encoder properties, for example 'threads=4'")
    args = parser.parse_args()
    if args.codec == "hevc" and args.encoder != "va":
        parser.error("--codec hevc needs --encoder va")
    if bool(args.cert) != bool(args.key):
        parser.error("--cert and --key go together")
    if args.quic_cert_lifetime and not 6 <= args.quic_cert_lifetime <= 13 * 86400:
        parser.error("--quic-cert-lifetime must be from 6 seconds to 13 days")
    if not 0 < args.port < 65536:
        parser.error("--port must be from 1 to 65535")
    for name in ("bitrate", "min_bitrate", "audio_bitrate"):
        if getattr(args, name) <= 0:
            parser.error(f"--{name.replace('_', '-')} must be more than 0")
    config_dir = pathlib.Path(args.config_dir)
    if args.set_password:
        web_auth.set_password(config_dir)
        return
    auth = web_auth.Auth(config_dir)
    ssl_context = None
    if not args.insecure_http:
        ssl_context, cert, fingerprint = web_auth.tls_context(config_dir, args.cert or None, args.key or None)
        print(f"HTTPS with {cert} ({fingerprint})", flush=True)
        key_file = args.key or str(cert).replace(".crt", ".key")

    Gst.init(None)
    threading.Thread(target=GLib.MainLoop().run, daemon=True).start()
    app = web.Application()
    app["args"] = args
    app["sessions"] = set()
    app.on_shutdown.append(close_viewers)
    web_auth.install(app, auth, tls=ssl_context is not None)
    if ssl_context is not None and args.datagrams:
        if DatagramServer is None:
            print("datagrams: aioquic not installed, video stays on the WebSocket", flush=True)
        else:
            # Same port number as the web server, on UDP: the page's own origin, so its security policy allows it.
            # Self-signed HTTPS (no --cert): QUIC makes its own short-lived certificate, see DatagramServer.
            app["datagrams"] = DatagramServer(args.bind, args.port, str(cert) if args.cert else None,
                                              key_file if args.cert else None, args.quic_congestion,
                                              args.quic_cert_lifetime)

            async def start_datagrams(_app):
                await _app["datagrams"].start()
                print(f"datagrams: WebTransport on udp {args.bind}:{args.port}", flush=True)
            app.on_startup.append(start_datagrams)
    app.add_routes([web.get("/", index), web.get("/input.js", input_script), web.get("/datagram.js", datagram_script),
                    web.get("/audio.js", audio_script), web.get("/audio-worklet.js", audio_worklet_script),
                    web.get("/ws", websocket)])
    scheme = "https" if ssl_context else "http"
    asyncio.run(connection_limit.serve(
        app, args.bind, args.port, ssl_context, auth.valid,
        announce=lambda port: print(f"listening on {scheme}://{args.bind}:{port}", flush=True)))


if __name__ == "__main__":
    main()
