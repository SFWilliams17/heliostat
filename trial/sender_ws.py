#!/usr/bin/env python3
"""Heliostat trial sender, WebCodecs version: Wayland screen -> GStreamer -> H.264 or HEVC frames to Chrome.

The browser decodes the frames itself with WebCodecs, which skips WebRTC's jitter buffer and render queue.
One viewer at a time. Serves the test page and the WebSocket on one port. The screen cast is opened for the first
viewer and kept until the sender exits (capture_keeper.py); a viewer only adds and removes its own encoder.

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
With `--chroma 444` a page that lists h264-444 (it does with `?chroma=444`) gets H.264 High 4:4:4 from x264, full
colour resolution, from a kept cast of its own converted to 4:4:4 with GL on the GPU (docs/baseline.md, 4:4:4).
"""
import argparse
import asyncio
import collections
import json
import os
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

from capture_keeper import CaptureKeeper  # noqa: E402
from portal_capture import CURSOR_HIDDEN  # noqa: E402
import web_auth  # noqa: E402
from flow_control import TICK_SECONDS, FlowControl  # noqa: E402
from frame_gate import KEEPALIVE_GATED_MS, KEEPALIVE_MS, FrameGate  # noqa: E402
from idle_boost import DROP_POLICIES, MOVING_SHARE, IdleBoost, flow_clear  # noqa: E402
from key_frames import KeyFrames  # noqa: E402
from rate_trim import MIN_FPS, WINDOW_SECONDS, RateTrim  # noqa: E402
import resize  # noqa: E402
from refine import Refiner, fps_from_caps  # noqa: E402
from filler import strip_filler  # noqa: E402

try:
    from datagram_transport import DatagramServer  # needs aioquic
except ImportError:
    DatagramServer = None

try:
    import audio_stream
except ImportError:
    audio_stream = None

try:
    import clipboard
except ImportError:
    clipboard = None

try:
    from wayland_input import WaylandInput
except ImportError:  # pywayland or xkbcommon missing: video only
    WaylandInput = None

try:
    from cursor import CursorWatcher
except ImportError:
    CursorWatcher = None

HERE = pathlib.Path(__file__).parent
# A page that sends "alive" every half second and then goes quiet this long with a key or button down has lost
# its link: let go, rather than leave the key repeating until the WebSocket's heartbeat notices (10 to 15 s).
QUIET_RELEASE_SECONDS = 2.5
# The largest message a page may send: a 1 MiB clipboard text, JSON-escaped (clipboard.py caps the text).
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
HEADER = struct.Struct("<BBHId")   # WebSocket binary messages: type (1 video, 2 audio), flags, 0, id, timestamp us
FLAG_KEY = 1
MAX_PENDING_SENDS = 4
KEY_WAIT_SECONDS = 2.0   # a key frame asked for this long ago and not seen is no longer waited for
INPUT_KINDS = {"pointer", "move", "button", "wheel", "key"}   # what counts as the viewer's input (idle_boost.py)

# A viewer's part of the pipeline. The capture part (pipewiresrc, the converter, a tee) is shared and kept between
# viewers: capture_keeper.py.
BRANCH = (
    "{encoder} name=enc "
    "! {encoded_caps} "
    "! appsink name=sink emit-signals=true sync=false async=false max-buffers=2 drop=false"
)  # async=false: a sink added to the running capture must not make the pipeline wait for its first frame


# Encoders, the converter that feeds each, and the raw caps between them. Every encoder is set for low delay:
# no B-frames, no look-ahead, constant bitrate, one long key frame interval (the page asks for a key frame when it
# needs one).
ENCODERS = {
    "x264": "x264enc tune=zerolatency speed-preset={preset} bitrate={bitrate} key-int-max=3600 {extra}",
    "va": "{va} rate-control=cbr bitrate={bitrate} key-int-max=1024 b-frames=0 ref-frames=1 target-usage=7 {extra}",
}
# HEVC needs the GPU encoder; it matches H.264 at half the bitrate or less and encodes faster (docs/baseline.md,
# Run 22). Viewers whose Chrome cannot decode it get H.264.
VA_ELEMENTS = {"h264": "vah264enc", "hevc": "vah265enc"}
ENCODED_CAPS = {"h264": "video/x-h264,profile={profile},stream-format=byte-stream,alignment=au",
                "hevc": "video/x-h265,profile=main,stream-format=byte-stream,alignment=au"}
CONVERTERS = {"x264": "videoconvert n-threads=4", "va": "vapostproc"}
CAPS = {"va": "video/x-raw(memory:VAMemory),format=NV12"}
# Full colour resolution (--chroma 444): no GPU we have encodes 4:4:4, so x264 does, and every Chrome decodes it (in
# software). vapostproc on the 780M blurs colour even when asked for Y444, so the cast is converted with GL; glupload
# cannot take pipewiresrc's DMA-BUFs itself, so vapostproc imports them first, staying in RGB (which loses nothing).
ENCODED_CAPS["h264-444"] = "video/x-h264,profile=high-4:4:4,stream-format=byte-stream,alignment=au"
CHROMA_444_CONVERT = "vapostproc ! video/x-raw,format=BGRx ! glupload ! glcolorconvert ! gldownload"
CHROMA_444_CAPS = "video/x-raw,format=Y444,colorimetry=bt709"


class Session:
    """One viewer: an encoder behind the shared capture, and a WebSocket."""

    def __init__(self, ws, loop, args, keeper, datagrams=None, viewer_codecs=(), local_cursor=False, resizer=None,
                 chroma444=False, refine=True):
        self.ws = ws
        self.keeper = keeper
        self.resizer = resizer  # the screen's size follows the viewers' windows (resize.py)
        self.branch = None
        self.enc = None
        self.generation = 0
        self.probes = []
        self.silent_seconds = 0
        self.capture_lock = threading.Lock()
        self.stopped = False
        self.recapturing = False
        self.heard_at = time.monotonic()   # anything from the page, on the WebSocket or as a datagram
        self.alive_seen = False            # the page sends "alive" (older pages do not: no quiet release for them)
        # Local cursor (cursor.py): the capture leaves the cursor out and the page draws it from what we send.
        self.local_cursor = local_cursor and args.capture == "portal" and CursorWatcher is not None
        self.cursor = None
        self.codec = "hevc" if args.codec == "hevc" and "hevc" in viewer_codecs else "h264"
        self.encoder = args.encoder
        if chroma444:
            self.codec, self.encoder = "h264-444", "x264"
        # Datagram path (datagram_transport.py): when the page opens a WebTransport session with the token this
        # session gives it, frames go out as datagrams with error correction instead of over the WebSocket.
        self.datagram_server = datagrams
        self.dt = None
        self.keys = KeyFrames()   # which requests for a key frame reach the encoder (key_frames.py)
        self.lost_frames = 0
        self.loop = loop
        self.args = args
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
                     if self.flow and self.encoder == "va" and args.frame_gate else None)
        self.level_kbps = args.bitrate
        # While the viewer gives no input, a higher ceiling for flow control (idle_boost.py). Needs flow control.
        self.boost = (IdleBoost(args.bitrate, args.boost_bitrate, args.boost_drop)
                      if self.flow and args.idle_boost and args.boost_bitrate > args.bitrate else None)
        self.boost_decreases = 0
        self.keepalive_ms = KEEPALIVE_MS
        self.gate_dropped_seen = {"report": 0, "trim": 0}
        self.trim_wanted = self.encoder == "va" and args.bitrate_correction
        self.trim = None
        self.trim_timer = None
        self.encoded_bytes = 0  # what the encoder handed out since the last report, sent or skipped
        self.sent_bytes = 0     # the part of it that went to the viewer
        self.key_frames = 0
        self.stats_log = open(args.stats_log, "a", buffering=1) if args.stats_log else None
        # Sound (audio_stream.py): Opus packets, the last few kept so each datagram can carry an earlier one too.
        self.audio = None
        self.audio_recent = {}
        self.clicker = None
        self.clipboard = None   # text clipboard both ways (clipboard.py)
        # Still screen (refine.py): repeats of an unchanged screen are left out, except the few that sharpen it.
        self.refiner = Refiner() if refine else None
        self.last_offset = None        # the PipeWire sequence number of the last captured frame
        self.captured = (None, True)   # (timestamp, fresh) of the frame on its way from the capture to the encoder
        self.offered_kinds = collections.deque()  # what refine.py made of each frame now in the encoder
        self.frame_fps = None          # the frame rate a frame's budget is worked out from (the encoder's caps)
        self.refine_bytes = 0
        self.filler_bytes = 0          # encoder padding taken out before sending (filler.py)

    def start_capture(self):
        """Get on the screen cast. Can wait for the portal (seconds; a minute while the desktop restarts), so the
        WebSocket handler runs it in an executor, not on the event loop every viewer shares."""
        with self.capture_lock:
            if not self.stopped:
                self.attach_capture()

    def start(self):
        """Everything else; on the event loop, after start_capture."""
        args = self.args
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
                    self.input = WaylandInput(args.wayland_display or None)
                    print("input: virtual pointer and keyboard ready", flush=True)
                except Exception as error:  # the stream still works without input
                    print(f"input: not available: {error}", flush=True)
        if args.clipboard and clipboard is not None:
            self.clipboard = clipboard.open_session(self.loop, self.ws, args.wayland_display or None)
        if self.local_cursor:
            try:
                width, height = self.keeper.size or (1920, 1080)
                self.cursor = CursorWatcher(args.wayland_display or None, self.send_json, width, height)
                self.cursor.start()
            except Exception as error:  # the page then keeps its own arrow
                print(f"cursor: not available: {error}", flush=True)
                self.cursor = None
        if self.keeper.size:
            self.on_screen_size(*self.keeper.size)
        if self.resizer:
            self.resizer.add(self, self.send_json)

    def on_screen_size(self, width, height):
        """The captured screen changed size (resize.py): input and the cursor watcher work in its pixels."""
        if self.input:
            self.input.width, self.input.height = width, height
        if self.cursor:
            self.cursor.width, self.cursor.height = width, height

    def attach_capture(self):
        """Put this viewer's encoder behind the shared capture. Called with capture_lock held."""
        args = self.args
        # A new encoder after a recapture starts where flow control is, not at the top rate: the frame gate only
        # passes on a level when it changes, so it would have stayed at --bitrate.
        with self.lock:
            self.given_kbps = self.encoder_kbps(self.level_kbps)
            bitrate = self.given_kbps
        encoder = ENCODERS[self.encoder].format(preset=args.preset, bitrate=bitrate,
                                                extra=args.x264,
                                                va=VA_ELEMENTS.get(self.codec, ""))
        description = BRANCH.format(encoder=encoder, encoded_caps=ENCODED_CAPS[self.codec].format(profile=args.profile))
        print("encoder:", description, flush=True)
        self.pipe, self.branch, self.generation = self.keeper.attach(description)
        self.enc = self.branch.get_by_name("enc")
        self.sink = self.branch.get_by_name("sink")
        self.sink.connect("new-sample", self.on_sample)
        both = Gst.PadProbeType.BUFFER | Gst.PadProbeType.BUFFER_LIST

        def probe(element, name, kinds, callback, *extra):
            pad = element.get_static_pad(name)
            self.probes.append((pad, pad.add_probe(kinds, callback, *extra)))

        conv = self.pipe.get_by_name("conv")
        probe(self.pipe.get_by_name("src"), "src", both, self.on_captured)
        probe(conv, "sink", both, self.stage_probe, "toConvert")
        probe(conv, "src", both, self.stage_probe, "converted")
        probe(self.enc, "src", both, self.stage_probe, "encoded")
        if self.trim_wanted or self.gate or self.refiner:
            probe(self.enc, "sink", Gst.PadProbeType.BUFFER, self.on_offered)
        self.keeper.size_listeners.append(self.on_screen_size)
        self.silent_seconds = 0
        self.keepalive_ms = KEEPALIVE_MS   # a new branch starts at the keeper's default
        self.keeper.start(self.branch)

    def detach_capture(self):
        """Take this viewer's encoder away; the capture stays for the next viewer. Called with capture_lock held."""
        for pad, probe_id in self.probes:
            pad.remove_probe(probe_id)
        self.probes = []
        if self.on_screen_size in self.keeper.size_listeners:
            self.keeper.size_listeners.remove(self.on_screen_size)
        if self.branch is not None:
            self.keeper.detach(self.branch)
        self.pipe = self.branch = self.enc = self.sink = None

    def _recapture_thread(self):
        try:
            self.recapture()
        except Exception as error:
            print(f"capture: recapture failed: {error!r}", flush=True)
        finally:
            self.recapturing = False

    def recapture(self):
        """The screen cast is gone (the desktop restarted): get on a new one. report() tries each second."""
        with self.capture_lock:
            if self.stopped:
                return
            self.detach_capture()
            with self.lock:
                self.trim = None
                self.last_pts = {}
                self.last_offset = None
                self.offered_kinds.clear()
            try:
                self.attach_capture()
            except Exception as error:  # the desktop or its portal is not back yet
                print(f"capture: no screen cast yet: {error}", flush=True)
                self.detach_capture()
                return
            self.reopen_cursor()
        # The virtual keyboard and pointer were bound on the old desktop's connection, where requests now vanish
        # without an error. Input is applied on the event loop, so it is reopened there.
        self.loop.call_soon_threadsafe(self.reopen_input)
        if self.resizer:  # a restarted desktop starts at its configured size
            self.resizer.reapply()

    def reopen_input(self):
        """Open the virtual keyboard and pointer again, on the desktop that is running now. On the event loop."""
        if self.stopped or self.args.input != "wayland" or WaylandInput is None:
            return
        old = self.input
        try:
            new = WaylandInput(self.args.wayland_display or None)
        except Exception as error:
            print(f"input: not back after the desktop restarted: {error}", flush=True)
            return
        if self.keeper.size:
            new.width, new.height = self.keeper.size
        elif old:
            new.width, new.height = old.width, old.height
        self.input = new
        if old:
            old.close()   # its connection is dead: this only frees it (close() swallows the errors)
        print("input: virtual pointer and keyboard reopened", flush=True)

    def reopen_cursor(self):
        """The cursor watcher's thread ends with the desktop it watched: start a new one. Called with capture_lock
        held, off the event loop (stop() waits for the old thread)."""
        old = self.cursor
        if not old:
            return
        old.stop()
        self.cursor = None
        try:
            width, height = self.keeper.size or (old.width, old.height)
            new = CursorWatcher(self.args.wayland_display or None, self.send_json, width, height)
            new.want_positions = old.want_positions
            new.start()
            self.cursor = new
        except Exception as error:  # the page then keeps its own arrow
            print(f"cursor: not back after the desktop restarted: {error}", flush=True)

    def stop(self):
        if self.stats_timer:
            GLib.source_remove(self.stats_timer)
            self.stats_timer = None
        if self.adapt_timer:
            GLib.source_remove(self.adapt_timer)
            self.adapt_timer = None
        if self.trim_timer:
            GLib.source_remove(self.trim_timer)
            self.trim_timer = None
        self.stopped = True   # recapture() and reopen_input() check it; the capture goes in stop_capture()
        if self.resizer:
            self.resizer.forget(self)
        if self.audio:
            self.audio.stop()
            self.audio = None
        if self.clicker:
            self.clicker.stop()
            self.clicker = None
        if self.input:
            self.input.close()
            self.input = None
        if self.clipboard:
            self.clipboard.stop()
            self.clipboard = None
        if self.dt:   # its WebTransport session belongs to this connection
            self.dt.close()
            self.dt = None

        if self.stats_log:
            self.stats_log.close()
            self.stats_log = None

    def stop_capture(self):
        """The slow half of stopping (unlinking the encoder waits for it to go idle, up to 2 s; the cursor watcher's
        thread up to 2 s): run in an executor after stop()."""
        with self.capture_lock:
            self.stopped = True
            self.detach_capture()
            cursor, self.cursor = self.cursor, None
        if cursor:
            cursor.stop()

    def send_json(self, message):
        """Send a text message to the page from any thread."""
        asyncio.run_coroutine_threadsafe(self.ws.send_str(json.dumps(message)), self.loop)

    def ask_key_frame(self, lost_id=None):
        """A viewer or flow control wants a key frame; key_frames.py decides whether the encoder is asked."""
        with self.lock:
            ask = self.keys.want(time.monotonic(), lost_id)
        if ask:
            GLib.idle_add(self.request_key_frame)

    def request_key_frame(self):
        if self.sink:
            event = GstVideo.video_event_new_upstream_force_key_unit(Gst.CLOCK_TIME_NONE, True, 0)
            self.sink.send_event(event)

    def heard(self):
        self.heard_at = time.monotonic()

    def release_if_quiet(self):
        """Let go of held keys and buttons when the page has gone quiet (its link dropped). On the event loop."""
        if not self.input or not self.alive_seen:
            return
        if time.monotonic() - self.heard_at < QUIET_RELEASE_SECONDS:
            return
        if self.input.pressed_keys or self.input.pressed_buttons:
            print(f"input: nothing from the page for {QUIET_RELEASE_SECONDS} s, letting go of held keys", flush=True)
            self.input.release_all()

    def handle(self, message):
        kind = message.get("type")
        if kind in INPUT_KINDS and self.boost:   # WebSocket and datagram input both come through here
            with self.lock:
                self.boost.on_input(time.monotonic())
        if kind == "alive":
            self.alive_seen = True
            return
        if kind == "keyframe":
            lost = message.get("id")
            self.ask_key_frame(int(lost) if isinstance(lost, (int, float)) else None)
            return
        if kind == "ack":
            with self.lock:
                if self.flow:
                    self.flow.on_ack(int(message["id"]))
                if self.refiner:
                    self.refiner.on_ack(int(message["id"]))
            return
        if kind == "audioprobe":  # the audio delay test: play a click into the desktop's sound output
            GLib.idle_add(self.click)
            return
        if kind == "clipboard":
            if self.clipboard:
                self.clipboard.on_message(message)
            return
        if kind == "ping":  # round trip over the same socket as video and input
            asyncio.ensure_future(self.ws.send_str(json.dumps({"type": "pong", "t": message.get("t")})))
            return
        if kind == "size":  # the page's video area in device pixels: the screen follows it (resize.py)
            if self.resizer:
                self.loop.run_in_executor(None, self.resizer.request, self,
                                          int(message["width"]), int(message["height"]))
            return
        if kind == "cursorwatch":  # the page wants the pointer's position (locked mouse, or a measurement)
            if self.cursor:
                self.cursor.watch_position(message.get("on"))
            return
        if not self.input:
            return
        if kind == "pointer":
            received = time.monotonic_ns()
            self.input.move_to(message["x"], message["y"], message.get("w"), message.get("h"))
            if message.get("probe"):
                with self.lock:
                    self.probe = {"x": int(message["x"]), "y": int(message["y"]), "received": received,
                                  "injected": time.monotonic_ns()}
        elif kind == "move":
            self.input.move_by(message["dx"], message["dy"])
            if self.cursor:
                self.cursor.moved(message["dx"], message["dy"])
        elif kind == "button":
            self.input.button(int(message["button"]), bool(message["down"]))
        elif kind == "wheel":
            self.input.scroll(message.get("dx", 0), message.get("dy", 0))
        elif kind == "key":
            self.input.key(int(message["code"]), bool(message["down"]))
        elif kind == "release":
            self.input.release_all()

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
        buffer = sample.get_buffer()
        key = not buffer.has_flags(Gst.BufferFlags.DELTA_UNIT)
        self.record_stage(sink.get_static_pad("sink"), buffer, "sent")
        ok, info = buffer.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            frame = bytes(info.data)
        finally:
            buffer.unmap(info)
        encoded = len(frame)
        if self.args.strip_filler:  # the encoder's padding: no picture in it (filler.py)
            frame = strip_filler(frame, self.codec)
        size = len(frame)
        with self.lock:
            self.encoded_bytes += encoded
            self.filler_bytes += encoded - size
            if self.trim_wanted and self.trim is None:
                self.make_trim()
            # A refinement frame is a correction to a still picture, not what a live frame costs: the trim and the
            # gate learn nothing from it. The trim compares what the encoder spent with its budget, filler
            # included; the gate and refine.py go by what is sent.
            refine_kind = self.encoded_kind(size, key)
            if self.trim and refine_kind != "refine":
                self.trim.on_frame(encoded, self.given_kbps)
            if self.gate and refine_kind != "refine":
                self.gate.on_encoded(size, key)

        # TCP delivers everything in order, so a slow link builds a queue. When it does, skip frames until the
        # next key frame rather than let delay pile up. With --adapt the page's acknowledgements show the queue;
        # without it, only frames still waiting in this process are counted.
        with self.lock:
            if self.flow:
                skip, ask = self.flow.should_skip(key)
                if skip:
                    self.keys.on_skipped(key)
                    if ask and self.keys.want(time.monotonic()):
                        GLib.idle_add(self.request_key_frame)
                    self.dropped += 1
                    return Gst.FlowReturn.OK
            elif self.pending >= MAX_PENDING_SENDS and not key:
                if not self.waiting_for_key:
                    self.waiting_for_key = True
                    # Marked as asked, so refine.py lets a repeat of a still screen through to become it.
                    self.keys.asked_at = time.monotonic()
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
            self.sent_bytes += size
            self.key_frames += key
            now = time.monotonic()
            if self.refiner:
                self.refiner.on_sent(frame_id, now)
                if refine_kind == "refine":
                    self.refine_bytes += size
            self.keys.on_sent(frame_id, key, now, self.flow.key_send_seconds(size) if self.flow else 0.0)
            if self.keys.due(now):
                GLib.idle_add(self.request_key_frame)

        dt = self.dt
        if dt is not None:
            with self.lock:
                self.pending -= 1  # no send completion to wait for on this path
                if self.flow:
                    self.flow.on_send(frame_id, len(frame), key=key)
            self.loop.call_soon_threadsafe(dt.send_frame, frame_id, frame, key, buffer.pts / 1000.0)
            return Gst.FlowReturn.OK
        payload = HEADER.pack(1, FLAG_KEY if key else 0, 0, frame_id, buffer.pts / 1000.0) + frame
        if self.flow:
            with self.lock:
                self.flow.on_send(frame_id, len(payload), key=key)
        future = asyncio.run_coroutine_threadsafe(self.ws.send_bytes(payload), self.loop)
        future.add_done_callback(self.on_sent)
        return Gst.FlowReturn.OK

    # Datagram session events (called on the event loop thread)

    def attach_datagrams(self, session):
        self.dt = session
        print("datagrams: WebTransport session open, video now goes as datagrams", flush=True)
        GLib.idle_add(self.request_key_frame)

    def detach_datagrams(self, session):
        if self.dt is session:
            self.dt = None
            print("datagrams: session closed, video back on the WebSocket", flush=True)
            GLib.idle_add(self.request_key_frame)
            # The page drops the input events this session had not acknowledged, a key-up among them perhaps.
            if self.input:
                self.input.release_all()

    def on_datagram_ack(self, frame_id):
        with self.lock:
            if self.flow:
                self.flow.on_ack(frame_id)
            if self.refiner:
                self.refiner.on_ack(frame_id)

    def on_datagram_done(self, frame_id):
        with self.lock:
            if self.flow:
                self.flow.on_done(frame_id)
            if self.refiner:
                self.refiner.on_ack(frame_id)

    def on_datagram_lost(self, frame_id):
        """The page gave up on a frame it could not rebuild: it needs a key frame to carry on."""
        with self.lock:
            self.lost_frames += 1
            if self.refiner:  # the page asks for a key frame for it; no need to send the picture again
                self.refiner.on_ack(frame_id)
            if self.flow:
                # Not an acknowledgement: the time it took to give the frame up says nothing about the link.
                self.flow.on_done(frame_id)
                self.flow.note_loss(time.monotonic())
        self.ask_key_frame(frame_id)

    def encoder_kbps(self, kbps):
        """The figure to give the encoder so it really sends kbps. Flow control and the stats work in what is sent;
        only the encoder sees the corrected number."""
        return int(round(kbps * (self.trim.scale if self.trim else 1.0)))

    def make_trim(self):
        """Called with the lock held, on the first encoded frame: read the encoder's frame rate and start the trim."""
        caps = self.enc.get_static_pad("sink").get_current_caps() if self.enc else None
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

    def on_offered(self, _pad, info):
        """Every converted frame, before the encoder: count it for the trim, let refine.py leave out repeats of a
        still screen, and let the frame gate leave it out."""
        pts, fresh = self.captured
        fresh = fresh or pts != info.get_buffer().pts   # not the frame the capture probe saw: count it as new
        now = time.monotonic()
        with self.lock:
            if self.trim and (fresh or not self.refiner):
                self.trim.on_offered()
            kind = "live"
            if self.refiner:
                asked = self.keys.asked_at
                kind = self.refiner.offer(fresh, now, asked is not None and now - asked < KEY_WAIT_SECONDS)
                keepalive = self.refiner.keepalive_ms
            if kind is not None and self.gate and not self.gate.offer(now):
                kind = None
            if kind is not None and self.refiner:
                self.offered_kinds.append(kind)
        if self.refiner:
            self.set_keepalive(keepalive)
        return Gst.PadProbeReturn.OK if kind is not None else Gst.PadProbeReturn.DROP

    def encoded_kind(self, size, key):
        """What refine.py made of the frame now leaving the encoder (frames leave in the order they went in: no
        B-frames). Called with the lock held."""
        if not self.refiner:
            return "live"
        kind = self.offered_kinds.popleft() if self.offered_kinds else "live"
        if self.frame_fps is None:
            self.frame_fps = (self.trim.nominal_fps if self.trim else
                              fps_from_caps(self.enc.get_static_pad("sink").get_current_caps().to_string()
                                            if self.enc else "") or 60)
        self.refiner.on_encoded(kind, size, self.level_kbps * 125 / self.frame_fps, key)
        return kind

    def set_keepalive(self, keepalive):
        """How often the capture repeats a still screen for this viewer. The capture is shared: the keeper repeats
        as often as the most demanding viewer wants (capture_keeper.py)."""
        branch = self.branch
        if keepalive != self.keepalive_ms and branch is not None:
            self.keepalive_ms = keepalive
            self.keeper.set_keepalive(branch, keepalive)

    def set_encoder_bitrate(self):
        """Give the encoder the corrected figure for its level. Called with the lock held."""
        self.given_kbps = self.encoder_kbps(self.level_kbps)
        if self.enc:
            self.enc.set_property("bitrate", self.given_kbps)

    def adapt(self):
        """Every quarter second: let flow control pick the bitrate."""
        level = None
        with self.lock:
            now = time.monotonic()
            new = self.flow.tick() if self.flow else None
            due = self.keys.due(now)
            if self.flow and self.flow.key_frame_due(now) and self.keys.want(now):
                due = True   # a skip on a still screen: nothing reaches should_skip to ask (flow_control.py)
            if new:
                self.target_kbps = new
            ceiling = self.boost_tick(now) if self.boost else None
            if self.gate:
                if ceiling:
                    level = self.gate.set_max(ceiling, self.target_kbps)
                else:
                    level = self.gate.update(self.target_kbps, time.monotonic(), self.flow.skipping)
                if level:
                    self.level_kbps = level
                    self.set_encoder_bitrate()
                keepalive = KEEPALIVE_GATED_MS if self.gate.gating else KEEPALIVE_MS
            elif new or ceiling:
                self.level_kbps = self.target_kbps
                self.set_encoder_bitrate()
        if due:
            GLib.idle_add(self.request_key_frame)
        if self.gate:
            # While frames are left out, the last frame of a burst may be one of them: repeat the screen sooner.
            # With refine.py the repeats follow its state instead, and its first refinement frame carries that
            # last picture.
            if not self.refiner:
                self.set_keepalive(keepalive)
            if level and self.args.log_bitrate:
                print(f"bitrate: encoder level {level} kbit/s for a target of {self.target_kbps}", flush=True)
        return True

    def boost_tick(self, now):
        """Raise or lower flow control's ceiling as idle_boost.py decides. Called with the lock held. Returns the
        new ceiling, or None."""
        flow = self.flow
        cut = flow.decreases != self.boost_decreases
        self.boost_decreases = flow.decreases
        moving = flow.sent_kbps(now) >= MOVING_SHARE * flow.target_kbps
        ceiling = self.boost.update(now, flow_clear(flow, now), moving, flow.link_kbps, cut)
        if ceiling is None:
            return None
        flow.max_kbps = ceiling
        # Up: straight to the new ceiling, one restart (a ramp would leave frames out at the gate meanwhile).
        flow.target_kbps = ceiling if self.boost.boosted else min(flow.target_kbps, ceiling)
        self.target_kbps = flow.target_kbps
        print(f"boost: ceiling {ceiling} kbit/s" + ("" if self.boost.boosted else f" (ended: {self.boost.last_end})"),
              flush=True)
        return ceiling

    def trim_rate(self):
        """Every two seconds: correct the figure the VA encoder is given so it sends what was asked."""
        with self.lock:
            gated = self.gate_dropped_since("trim") > 0
            # With refine.py a still screen's repeats never reach the encoder, so a mostly still window says
            # nothing about the frame rate. Letting it reset the pace to 1 restarted the encoder (a second of
            # starved picture and a key frame) every time motion stopped, and again when it started.
            still = self.refiner is not None and self.trim is not None and self.trim.offered < MIN_FPS * WINDOW_SECONDS
            scale = self.trim.tick(hold=gated or still) if self.trim else None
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
        if self.refiner and info.type & Gst.PadProbeType.BUFFER:
            # pipewiresrc's keepalive pushes its last buffer again, with the desktop's sequence number unchanged.
            buffer = info.get_buffer()
            offset = buffer.offset
            fresh = offset == Gst.BUFFER_OFFSET_NONE or offset != self.last_offset
            self.last_offset = offset
            self.captured = (buffer.pts, fresh)
        with self.lock:
            self.frames += 1
            probe = self.probe
        if probe is not None and info.type & Gst.PadProbeType.BUFFER:
            try:
                self.check_probe(pad, info.get_buffer(), probe)
            except Exception as error:   # this probe sits on the shared capture: an error would drop the frame
                print(f"latency probe: {error!r}", flush=True)   # for every viewer of the cast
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
                if end > start:   # a probe outside the picture (the screen changed size) finds nothing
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
        pipe = self.pipe  # a viewer leaving clears self.pipe from another thread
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
        # The capture repeats the screen at least once a second, so three seconds with nothing mean the cast is dead.
        self.silent_seconds = 0 if frames else self.silent_seconds + 1
        if self.silent_seconds >= 3 and self.branch is not None:
            self.keeper.give_up(self.generation)
        if (self.branch is None or self.keeper.stale(self.generation)) and not self.recapturing:
            # On a thread of its own: it waits on the portal, and on GLib's thread it held up every viewer's
            # reports and timers meanwhile (a page drops a socket that is silent for 3 s).
            self.recapturing = True
            threading.Thread(target=self._recapture_thread, name="recapture", daemon=True).start()
        with self.lock:
            dropped, self.dropped = self.dropped, 0
            encoded, self.encoded_bytes = self.encoded_bytes, 0
            sent, self.sent_bytes = self.sent_bytes, 0
            keys, self.key_frames = self.key_frames, 0
            filler, self.filler_bytes = self.filler_bytes, 0
        with self.lock:
            probes, self.probe_results = self.probe_results, []
        stats = {"type": "host", "capturedFps": frames, "droppedForQueue": dropped, "probes": probes,
                 "encodedKbps": round(encoded * 8 / 1000), "sentKbps": round(sent * 8 / 1000), "keyFrames": keys,
                 "fillerKbps": round(filler * 8 / 1000)}
        if self.flow:
            with self.lock:
                stats["flow"] = self.flow.stats()
        if self.boost:
            with self.lock:
                stats["boost"] = self.boost.stats(time.monotonic())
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
        if self.refiner:
            with self.lock:
                stats["refine"] = {**self.refiner.stats(), "kbps": round(self.refine_bytes * 8 / 1000)}
                self.refine_bytes = 0
        with self.lock:
            stats["keyRequests"] = self.keys.stats()
        if self.audio:
            stats["audioPackets"] = self.audio.packets
        for stage, samples in stages.items():
            samples.sort()
            stats[stage] = {
                "avg": round(statistics.fmean(samples), 2),
                "p95": round(samples[max(0, int(len(samples) * 0.95) - 1)], 2),
                "max": round(samples[-1], 2),
            }
        if self.stats_log:
            self.stats_log.write(json.dumps({"t": round(time.time(), 3), **stats}) + "\n")
        asyncio.run_coroutine_threadsafe(self.ws.send_str(json.dumps(stats)), self.loop)
        return True


async def websocket(request):
    # heartbeat: a viewer that vanishes without closing (sleep, network gone) is noticed within about 15 s,
    # so its session stops and any held keys are released. aiohttp closes the socket when a pong takes more than
    # half the heartbeat; at 5 s that was 2.5 s, and a slow link's queue at the start of a cap (2.9 s at 1.5 Mbit/s)
    # held the pong longer and dropped a viewer whose link was working.
    ws = web.WebSocketResponse(compress=False, max_msg_size=MAX_MESSAGE_BYTES, heartbeat=10)
    await ws.prepare(request)
    transport = request.transport
    sock = transport.get_extra_info("socket") if transport else None
    if sock is not None:
        import socket
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    datagrams = request.app.get("datagrams")
    viewer_codecs = request.query.get("codecs", "h264").split(",")
    args = request.app["args"]
    # A local-cursor viewer needs a cast without the cursor in it, so those viewers share a second kept cast.
    local_cursor = (args.cursor == "local" and request.query.get("cursor") == "local"
                    and "capture_hidden" in request.app and CursorWatcher is not None)
    keeper = request.app["capture_hidden"] if local_cursor else request.app["capture"]
    # A 4:4:4 viewer needs the cast converted to 4:4:4, so those viewers share a kept cast of their own (the cursor
    # in the picture: with the local cursor too it would take a fourth).
    chroma444 = "capture_444" in request.app and "h264-444" in viewer_codecs and not local_cursor
    if chroma444 and request.app["capture_444"].fatal:   # it cannot be built here: the usual stream instead
        print(f"chroma: 4:4:4 not available ({request.app['capture_444'].fatal}); this viewer gets 4:2:0", flush=True)
        chroma444 = False
    if chroma444:
        keeper = request.app["capture_444"]
    session = Session(ws, asyncio.get_running_loop(), args, keeper, datagrams, viewer_codecs, local_cursor,
                      resizer=request.app.get("resizer"), chroma444=chroma444,
                      refine=args.refine and request.query.get("refine") != "0")   # ?refine=0 turns it off
    auth = request.app["auth"]
    signed_in = auth.session_key(request)

    async def watch():
        """Every half second: let go of held keys if the page went quiet. Every 3 s: close the stream if its
        sign-in has ended (a new password, signed out, expired)."""
        ticks = 0
        while not ws.closed:
            await asyncio.sleep(0.5)
            session.release_if_quiet()
            ticks += 1
            if ticks % 6 == 0 and signed_in is not None and not auth.live(signed_in):
                print("auth: this stream's sign-in has ended, closing it", flush=True)
                await ws.close(code=4001, message=b"signed out")
                return

    watcher = asyncio.ensure_future(watch())
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(None, session.start_capture)
        session.start()
        if datagrams is not None:
            await ws.send_str(json.dumps({"type": "datagrams", "token": datagrams.issue_token(session)}))
        async for message in ws:
            if message.type == web.WSMsgType.TEXT:
                session.heard()
                try:
                    session.handle(json.loads(message.data))
                except Exception as error:   # one bad message must not end the viewer's session
                    print(f"bad message from the page: {error!r}", flush=True)
    finally:
        watcher.cancel()
        try:
            session.stop()
        finally:
            await loop.run_in_executor(None, session.stop_capture)
    return ws


def is_loopback(address):
    import ipaddress
    if address == "localhost":
        return True
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


async def index(_request):
    return web.FileResponse(HERE / "webcodecs.html")


async def datagram_script(_request):
    return web.FileResponse(HERE / "datagram.js", headers={"Content-Type": "text/javascript"})


async def audio_script(_request):
    return web.FileResponse(HERE / "audio.js", headers={"Content-Type": "text/javascript"})


async def audio_worklet_script(_request):
    return web.FileResponse(HERE / "audio-worklet.js", headers={"Content-Type": "text/javascript"})


async def clipboard_script(_request):
    return web.FileResponse(HERE / "clipboard.js", headers={"Content-Type": "text/javascript"})


async def cursor_script(_request):
    return web.FileResponse(HERE / "cursor.js", headers={"Content-Type": "text/javascript"})


async def resize_script(_request):
    return web.FileResponse(HERE / "resize.js", headers={"Content-Type": "text/javascript"})


async def input_script(_request):
    return web.FileResponse(HERE / "input.js", headers={"Content-Type": "text/javascript"})


async def render_script(_request):
    return web.FileResponse(HERE / "render.js", headers={"Content-Type": "text/javascript"})


async def render_worker_script(_request):
    return web.FileResponse(HERE / "render-worker.js", headers={"Content-Type": "text/javascript"})


async def probe_worker_script(_request):
    return web.FileResponse(HERE / "probe-worker.js", headers={"Content-Type": "text/javascript"})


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
    parser.add_argument("--strip-filler", action=argparse.BooleanOptionalAction, default=True,
                        help="take the encoder's filler data (padding to a constant bitrate) out before sending")
    parser.add_argument("--refine", action=argparse.BooleanOptionalAction, default=True,
                        help="send nothing while the screen is still, and sharpen the still picture (refine.py)")
    parser.add_argument("--idle-boost", action=argparse.BooleanOptionalAction, default=True,
                        help="while the viewer gives no input, let flow control go up to --boost-bitrate (idle_boost.py)")
    parser.add_argument("--boost-bitrate", type=int, default=0,
                        help="kbit/s; the ceiling while the viewer gives no input (default: twice --bitrate)")
    parser.add_argument("--boost-drop", choices=DROP_POLICIES, default="sustained",
                        help="what ends a boost: sustained input (default) or the first input")
    parser.add_argument("--log-bitrate", action="store_true", help="print every change of the encoder's figure")
    parser.add_argument("--stats-log", default="",
                        help="append each second's host figures to this file, one JSON object a line, for tests")
    parser.add_argument("--datagrams", action=argparse.BooleanOptionalAction, default=True,
                        help="offer video over WebTransport datagrams with error correction (needs HTTPS and aioquic)")
    parser.add_argument("--quic-congestion", default="heliostat-steady",
                        help="QUIC congestion control for datagrams: heliostat-steady (no shrinking on loss) or reno")
    parser.add_argument("--audio", action=argparse.BooleanOptionalAction, default=True,
                        help="send the desktop's sound (Opus, from PipeWire through its PulseAudio interface)")
    parser.add_argument("--audio-device", default="@DEFAULT_MONITOR@",
                        help="PulseAudio source to capture; default: the monitor of the default output")
    parser.add_argument("--audio-bitrate", type=int, default=96, help="kbit/s for Opus")
    parser.add_argument("--clipboard", action=argparse.BooleanOptionalAction, default=True,
                        help="share the text clipboard with the viewer, both ways (clipboard.py; Hyprland)")
    parser.add_argument("--adapt", action=argparse.BooleanOptionalAction, default=True,
                        help="adjust bitrate and skip frames from the page's acknowledgements (--no-adapt: fixed)")
    parser.add_argument("--capture", choices=["portal", "mutter"], default="portal",
                        help="portal: the desktop portal (Hyprland, GNOME, KDE); mutter: GNOME's own interface")
    parser.add_argument("--input", choices=["wayland", "none"], default="wayland",
                        help="wayland: inject mouse and keyboard through the compositor's virtual input protocols")
    parser.add_argument("--cursor", choices=["video", "local"], default="video",
                        help="video: the cursor is part of the picture; local: a page opened with ?cursor=local "
                             "draws it itself and the capture leaves it out (cursor.py; needs a cursor plane)")
    parser.add_argument("--resize", choices=["auto", "on", "off"], default="auto",
                        help="set the desktop's screen to the size of the viewer's window (resize.py; Hyprland). auto: "
                             "on when pipewiresrc can follow a size change (PipeWire 1.5.81 or later, or the patched 1.4)")
    parser.add_argument("--resize-min", default="x".join(map(str, resize.MIN_SIZE)), help="smallest screen, WxH")
    parser.add_argument("--resize-max", default="x".join(map(str, resize.MAX_SIZE)), help="largest screen, WxH")
    parser.add_argument("--resize-output", default="", help="Hyprland output to resize (default: the first)")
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
    parser.add_argument("--chroma", choices=["420", "444"], default="420",
                        help="444: full colour resolution (H.264 High 4:4:4 from x264) for viewers that ask with "
                             "?chroma=444; others get the usual stream")
    parser.add_argument("--profile", default="constrained-baseline", help="H.264 profile to ask the encoder for")
    parser.add_argument("--x264", default="", help="extra encoder properties, for example 'threads=4'")
    args = parser.parse_args()
    args.boost_bitrate = args.boost_bitrate or 2 * args.bitrate
    if args.codec == "hevc" and args.encoder != "va":
        parser.error("--codec hevc needs --encoder va")
    if args.insecure_http and not is_loopback(args.bind):
        parser.error(f"--insecure-http sends the password and the session cookie unencrypted; it needs --bind "
                     f"127.0.0.1 (reached through an SSH forward), not {args.bind}")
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
    # One screen cast for the sender's whole life: ending one can crash Hyprland (capture_keeper.py).
    convert = args.convert or CONVERTERS[args.encoder]
    caps = args.caps or (f"video/x-raw,format={args.format}" if args.encoder == "x264" else CAPS[args.encoder])
    app["capture"] = CaptureKeeper(args, convert, caps, KEEPALIVE_MS)
    if args.cursor == "local" and args.capture == "portal":
        # Viewers who draw the cursor themselves need a cast without it. Opened when the first of them comes.
        app["capture_hidden"] = CaptureKeeper(args, convert, caps, KEEPALIVE_MS, CURSOR_HIDDEN)
    if args.chroma == "444":
        # GL with no window, on the render device: a headless host has no display for it.
        os.environ.setdefault("GST_GL_PLATFORM", "egl")
        os.environ.setdefault("GST_GL_WINDOW", "surfaceless")
        app["capture_444"] = CaptureKeeper(args, CHROMA_444_CONVERT, CHROMA_444_CAPS, KEEPALIVE_MS)

    resizer = resize.make_resizer(args)
    if resizer:
        app["resizer"] = resizer

    async def close_capture(_app):
        for name in ("capture", "capture_hidden", "capture_444"):
            if name in _app:
                _app[name].close()
    app.on_cleanup.append(close_capture)
    page = (HERE / "webcodecs.html").read_text(encoding="utf-8")
    web_auth.install(app, auth, tls=ssl_context is not None,
                     inline_scripts=re.findall(r"<script[^>]*>(.*?)</script>", page, re.S))
    if ssl_context is not None and args.datagrams:
        if DatagramServer is None:
            print("datagrams: aioquic not installed, video stays on the WebSocket", flush=True)
        else:
            # Same port number as the web server, on UDP: the page's own origin, so its security policy allows it.
            app["datagrams"] = DatagramServer(args.bind, args.port, str(cert), key_file, args.quic_congestion)

            async def start_datagrams(_app):
                await _app["datagrams"].start()
                print(f"datagrams: WebTransport on udp {args.bind}:{args.port}", flush=True)
            app.on_startup.append(start_datagrams)
    app.add_routes([web.get("/", index), web.get("/input.js", input_script), web.get("/datagram.js", datagram_script),
                    web.get("/audio.js", audio_script), web.get("/audio-worklet.js", audio_worklet_script),
                    web.get("/clipboard.js", clipboard_script),
                    web.get("/cursor.js", cursor_script),
                    web.get("/resize.js", resize_script),
                    web.get("/render.js", render_script), web.get("/render-worker.js", render_worker_script),
                    web.get("/probe-worker.js", probe_worker_script),
                    web.get("/ws", websocket)])
    scheme = "https" if ssl_context else "http"
    web.run_app(app, host=args.bind, port=args.port, ssl_context=ssl_context,
                print=lambda *_: print(f"listening on {scheme}://{args.bind}:{args.port}", flush=True))


if __name__ == "__main__":
    main()
