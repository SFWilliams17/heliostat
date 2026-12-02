#!/usr/bin/env python3
"""Heliostat sender: Wayland screen -> GStreamer -> H.264 or HEVC frames to Chrome.

The browser decodes the frames itself with WebCodecs, which skips WebRTC's jitter buffer and render queue.
One viewer at a time: a viewer that connects takes over, and the one before is closed with TAKEN_OVER. Serves the
viewer page and the WebSocket on one port.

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
import shlex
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
import capture_clock  # noqa: E402
import connection_limit  # noqa: E402
import screen_mode  # noqa: E402
import start_rate  # noqa: E402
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
RATE_MEMORY = start_rate.RateMemory()   # where the last session's bitrate settled; the next one starts there
# Key frames asked for by the page: at most one per interval, and a request made while one is already on its way
# is the same request (the page reports a lost frame over the datagrams and over the WebSocket). The pipeline
# repeats the screen every KEEPALIVE_MS, so a key frame asked for comes out within about that long; after
# KEY_FRAME_WAIT without one the request counts as lost and the next one is passed on again.
KEY_FRAME_INTERVAL = 0.1
KEY_FRAME_WAIT = 1.5
MAX_MESSAGE_BYTES = 65536   # the page sends small JSON only; anything longer closes its socket
KEY_MAX = 0x2ff             # highest Linux evdev key or button code
# Close code for a viewer whose place a newer viewer took. The page shows it and does not reconnect: two tabs that
# both reconnected would take the desktop from each other for ever.
TAKEN_OVER = 4001
# pipewiresrc repeats the last frame after this long without a new one. Only the repeats a viewer's keepalive asks
# for (KEEPALIVE_MS, or KEEPALIVE_GATED_MS) go on; the rest are dropped at once. A viewer that connects to a still
# screen gets its first frame within this long: pipewiresrc's wait for the next frame cannot be cut short, and with
# a longer one the first frame after a reconnect came about half a second late (measured).
KEEPALIVE_TICK_MS = 100

# The capture (kept between viewers, see Capture) and the encoder (one per viewer, linked in behind the capture's
# converter). The appsink is not async: it joins a pipeline that is already playing.
CAPTURE_PIPELINE = (
    "pipewiresrc name=src {source} do-timestamp=true keepalive-time={keepalive} "
    "! {convert} name=conv ! capsfilter name=raw caps=\"{caps}\""
)
ENCODE_PIPELINE = (
    "{encoder} name=enc "
    "! {encoded_caps} "
    "! appsink name=sink emit-signals=true sync=false max-buffers=2 drop=false async=false"
)


# Encoders, the converter that feeds each, and the raw caps between them. Every encoder is set for low delay:
# no B-frames, no look-ahead, one long key frame interval (the page asks for a key frame when it needs one).
# A VA encoder is constant bitrate unless --encoder-prop sets another rate control. The extra properties used to
# be appended after rate-control=cbr, and GStreamer's parser applies each as it reads it, so the second value won
# and a constant-QP run was still CBR. The properties are now a dict, one value a name (encoder_properties), and
# the line after "encoder set:" in the log is read back from the element.
ENCODER_DEFAULTS = {
    "x264": (("tune", "zerolatency"), ("key-int-max", 3600)),
    "va": (("rate-control", "cbr"), ("key-int-max", 1024), ("b-frames", 0), ("ref-frames", 1), ("target-usage", 7)),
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


def parse_properties(text):
    """'name=value name2=value2' as [(name, value)]. ValueError for a name given twice, or a word that is not
    name=value."""
    properties, seen = [], set()
    for word in shlex.split(text):
        name, separator, value = word.partition("=")
        if not separator or not name or not value or name in seen:
            raise ValueError(f"not an encoder property, or named twice: {word!r} in {text!r}")
        seen.add(name)
        properties.append((name, value))
    return properties


def encoder_properties(encoder, codec, bitrate, preset, extra):
    """The element's name and its properties, each name once. `extra` (--encoder-prop) replaces a default of the
    same name, so rate-control=cqp replaces cbr instead of following it. With a rate control other than cbr the
    bitrate is left out, and asking for one as well is an error: a QP run that also set it was a CBR run."""
    element = "x264enc" if encoder == "x264" else VA_ELEMENTS[codec]
    properties = dict(ENCODER_DEFAULTS[encoder])
    if encoder == "x264":
        properties["speed-preset"] = preset
    properties["bitrate"] = int(bitrate)
    overrides = parse_properties(extra)
    names = {name for name, _value in overrides}
    if "bitrate" in names and any(name == "rate-control" and value != "cbr" for name, value in overrides):
        raise ValueError(f"bitrate and a rate control other than cbr, in {extra!r}")
    for name, value in overrides:
        properties[name] = int(value) if re.fullmatch(r"-?\d+", value) else value
    if properties.get("rate-control") not in (None, "cbr"):
        properties.pop("bitrate", None)
    return element, properties


def encoder_description(encoder, codec, bitrate, preset, extra, profile):
    """The encode bin's launch description. The log prints this, then the values read back from the element."""
    element, properties = encoder_properties(encoder, codec, bitrate, preset, extra)
    # GStreamer's launch syntax takes double quotes around a value with spaces in it.
    words = " ".join(f'{name}="{value}"' if re.search(r"\s", str(value)) else f"{name}={value}"
                     for name, value in properties.items())
    return ENCODE_PIPELINE.format(encoder=f"{element} {words}",
                                  encoded_caps=ENCODED_CAPS[codec].format(profile=profile))


def read_encoder(element):
    """The encoder's properties as the element holds them, not as the launch string asked: a value it refused
    shows as the one it kept. [] when the element cannot be read (a stand-in in a test)."""
    if element is None or not hasattr(element, "list_properties"):
        return []
    read = []
    for spec in element.list_properties():
        try:
            value = element.get_property(spec.name)
        except Exception:
            continue
        if value is None:
            continue
        nick = getattr(value, "value_nick", None)
        read.append(f"{spec.name}={nick if nick is not None else value}")
    return read


class Capture:
    """The screen capture and the front of the pipeline that reads it (pipewiresrc and the converter), kept from one
    viewer to the next.

    Hyprland 0.55.2 crashes in its own screen sharing code (CScreenshareFrame::copyDmabuf) when a DMA-BUF capture
    starts soon after another ended, and a capture per WebSocket made every reconnect a chance of that. So the
    portal session and its PipeWire stream stay up between viewers and only the encoder is per viewer: each
    viewer's encoder (its codec, its own rate control, a key frame to start) is linked in behind the converter while
    the viewer is connected, and taken out when it leaves. With no encoder linked, frames are dropped as they leave
    pipewiresrc, so nothing is converted or encoded for nobody.
    """

    def __init__(self, args, loop, on_dead):
        self.args, self.loop, self.on_dead = args, loop, on_dead
        self.source = PortalCapture() if args.capture == "portal" else MutterCapture()
        self.pipe = self.src = None
        self.out = None          # the converter's caps filter's source pad, where a viewer's encoder is linked
        self.watched = False
        self.size = None
        self.session = None      # the viewer whose encoder is linked; the streaming thread's probes read it
        self.encode = None
        self.dead = False
        self.last_frame = None   # hash of the last frame let through: a repeat from pipewiresrc is the same buffer
        self.repeated_at = 0.0   # when a frame was last let through (streaming thread)

    def start(self):
        args = self.args
        try:
            if args.capture == "portal":
                fd, serial, self.size = self.source.start()
                print(f"capturing through the portal: PipeWire stream {serial}, size {self.size}", flush=True)
                source = f'fd={fd} target-object={serial} stream-properties="{STREAM_PROPERTIES}"'
            else:
                node, connector = self.source.start()
                print(f"capturing {connector} from PipeWire node {node}", flush=True)
                source = f"target-object={node_serial(node)}"
            convert = args.convert or CONVERTERS[args.encoder]
            caps = args.caps or (f"video/x-raw,format={args.format}" if args.encoder == "x264" else CAPS[args.encoder])
            description = CAPTURE_PIPELINE.format(source=source, keepalive=KEEPALIVE_TICK_MS, convert=convert,
                                                  caps=caps)
            print("pipeline:", description, flush=True)
            self.play(description)
        except Exception:
            self.stop()
            raise

    def play(self, description):
        """Build the capture's pipeline (a source named src, a converter named conv, and a caps filter named raw)
        and start it. With no viewer yet, its frames are dropped. stop() cleans up after a failure here."""
        self.pipe = Gst.parse_launch(description)
        self.src = self.pipe.get_by_name("src")
        conv = self.pipe.get_by_name("conv")
        self.out = self.pipe.get_by_name("raw").get_static_pad("src")
        both = Gst.PadProbeType.BUFFER | Gst.PadProbeType.BUFFER_LIST
        self.src.get_static_pad("src").add_probe(both, self.on_captured)
        # On the converter's side: a reconfigure event that reaches pipewiresrc's pad marks it as it arrives.
        conv.get_static_pad("sink").add_probe(Gst.PadProbeType.EVENT_UPSTREAM, self.on_upstream)
        for pad, stage in (("sink", "toConvert"), ("src", "converted")):
            conv.get_static_pad(pad).add_probe(both, self.on_stage, stage)
        conv.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, self.on_offered)
        self.out.add_probe(both, self.on_out)
        bus = self.pipe.get_bus()
        bus.add_signal_watch()
        self.watched = True
        bus.connect("message::error", self.on_error)
        bus.connect("message::eos", self.on_eos)
        if self.pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("the capture pipeline did not start")

    def link(self, session, encode):
        """Put a viewer's encoder (a bin with one sink pad) behind the converter. Frames reach it from the next one
        captured; the encoder is new, so the first frame out is a key frame."""
        self.pipe.add(encode)
        encode.sync_state_with_parent()
        result = self.out.link(encode.get_static_pad("sink"))
        if result != Gst.PadLinkReturn.OK:
            encode.set_state(Gst.State.NULL)
            self.pipe.remove(encode)
            raise RuntimeError(f"the encoder does not fit the capture: {result.value_nick}")
        self.encode = encode
        self.repeated_at = 0.0     # the screen as it is now goes to the new viewer at once, repeat or not
        self.session = session

    def unlink(self, session):
        """Take a viewer's encoder out (event loop thread). Frames are dropped at the source again from the next."""
        if self.session is not session:
            return
        self.session = None
        encode, self.encode = self.encode, None
        pipe = self.pipe
        if pipe is None or encode is None:
            return
        # Unlink only between frames: an IDLE probe runs when no frame is passing the pad and holds the streaming
        # thread back until it returns. A frame that left the source before the session was cleared then meets an
        # unlinked pad, and on_out drops it; pushed into nothing, it would stop pipewiresrc for good.
        unlinked = threading.Event()
        sink = encode.get_static_pad("sink")

        def idle(pad, _info):
            pad.unlink(sink)
            unlinked.set()
            return Gst.PadProbeReturn.REMOVE
        self.out.add_probe(Gst.PadProbeType.IDLE, idle)
        if not unlinked.wait(2):
            # The streaming thread is stuck in the encoder. Taking it out from under the thread stops the stream,
            # so this capture is finished; the next viewer gets a new one.
            print("capture: the encoder did not let go of the stream in 2 s, ending the capture", flush=True)
            self.dead = True
        encode.set_state(Gst.State.NULL)
        pipe.remove(encode)

    def stop(self):
        self.session = None
        self.encode = None
        pipe, self.pipe = self.pipe, None
        if pipe is not None:
            pipe.set_state(Gst.State.NULL)
            if self.watched:
                # The watch holds the bus, and the bus two file descriptors, until it is removed.
                pipe.get_bus().remove_signal_watch()
                self.watched = False
        self.source.stop()

    # The pipeline stopping, on the GLib thread: handled on the event loop thread, like everything else that
    # starts or ends a capture.

    def on_error(self, _bus, message):
        error, debug = message.parse_error()
        print("pipeline error:", error.message, debug, flush=True)
        self.loop.call_soon_threadsafe(self.die, "the host's capture or encoder stopped")

    def on_eos(self, _bus, _message):
        print("pipeline: the stream ended", flush=True)
        self.loop.call_soon_threadsafe(self.die, "the host's capture ended")

    def die(self, reason):
        """A pipeline that has stopped sends nothing more, and the page cannot tell that from a still screen: the
        reports keep coming. Close the viewer's socket instead, with the reason: the page reconnects, and as this
        capture is given up, it gets a new one. The usual causes are the screen's mode changing, the portal
        restarting and the compositor restarting."""
        self.dead = True
        session = self.session
        if session is not None:
            session.end(reason)
        self.on_dead(self)

    # Pad probes, on the streaming thread. Each passes the frame to the viewer's session, if there is one.

    def on_captured(self, pad, info):
        session = self.session
        if session is None:
            return Gst.PadProbeReturn.DROP   # nobody watching: not converted, not encoded
        if info.type & Gst.PadProbeType.BUFFER:
            # pipewiresrc repeats a frame by pushing the same buffer again (checked on Hyprland's portal), and
            # holds that buffer until a new frame replaces it, so no other frame can have its address meanwhile.
            frame, now = hash(info.get_buffer()), time.monotonic()
            if frame == self.last_frame and now - self.repeated_at < session.keepalive_ms / 1000:
                return Gst.PadProbeReturn.DROP
            self.last_frame, self.repeated_at = frame, now
        return session.on_captured(pad, info)

    def on_stage(self, pad, info, stage):
        session = self.session
        if session is not None:
            session.stage_probe(pad, info, stage)
        return Gst.PadProbeReturn.OK

    def on_offered(self, pad, info):
        session = self.session
        return session.on_offered(pad, info) if session is not None else Gst.PadProbeReturn.OK

    @staticmethod
    def on_out(pad, _info):
        return Gst.PadProbeReturn.OK if pad.is_linked() else Gst.PadProbeReturn.DROP

    @staticmethod
    def on_upstream(_pad, info):
        """Linking an encoder sends a reconfigure event upstream. The converter acts on it (it fits its output to
        the new encoder), but it must not reach pipewiresrc: there it renegotiates the PipeWire stream, the portal
        hands the compositor a new set of DMA-BUFs, and Hyprland 0.55.2 crashed doing just that (once in 56 viewer
        reconnects before this probe), as it does when a capture starts."""
        if info.get_event().type == Gst.EventType.RECONFIGURE:
            return Gst.PadProbeReturn.DROP
        return Gst.PadProbeReturn.OK


class SharedCapture:
    """The one capture, handed to each viewer in turn (event loop thread). It is started for the first viewer, and
    kept for --capture-linger seconds after the last one leaves, so that a page reconnecting or reloaded, or a
    second viewer taking over, does not start another; a new one is started only when it has died or lapsed."""

    def __init__(self, args):
        self.args = args
        self.capture = None
        self.viewer = None      # the session that has the desktop; websocket() hands it over
        self.timer = None
        self.closing = False
        self.screen = None      # the compositor's output, once a viewer has asked for a mode (screen_mode.py)
        self.screen_said = None

    def acquire(self, session, encode, mode=None):
        """Link a viewer's encoder to the capture, starting a capture if none is running. Returns the capture.
        `mode` is the screen mode the viewer asks for (screen_mode.Mode), if any."""
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if mode is not None:
            self.fit_screen(mode)
        capture = self.capture
        if capture is None or capture.dead:
            if capture is not None:
                self.died(capture)
            capture = Capture(self.args, session.loop, self.died)
            capture.start()
            self.capture = capture
        else:
            print("capture: the running capture is reused", flush=True)
        try:
            capture.link(session, encode)
        except Exception:
            self.linger(session.loop)
            raise
        return capture

    def fit_screen(self, mode):
        """Give the screen the viewer's mode before the viewer's capture starts (no viewer is linked here: the one
        before was stopped first). A mode change ends a running capture's stream, with an error from pipewiresrc,
        so a capture that is kept is stopped before the change and acquire() starts a new one after it. Measured
        on Hyprland 0.55.2 with the VA encoder and the pointer moving: 80 viewers one after another, each with
        another window (up to 3840x2054), 80 changes, no crash, the first frame 123 ms (median) after the viewer
        connected. If the screen cannot be set it stays as it is and the page scales the picture to fit."""
        try:
            if self.screen is None:
                self.screen = screen_mode.HyprlandScreen(getattr(self.args, "wayland_display", ""),
                                                         getattr(self.args, "output", ""))
            change = self.screen.change(mode)
            if change is None:
                return
            capture, self.capture = self.capture, None
            if capture is not None:
                capture.stop()
            print(f"screen: {self.screen.apply(change)}, for the viewer's window", flush=True)
            self.screen_said = None
        except screen_mode.ScreenError as error:
            if str(error) != self.screen_said:   # once, not at every reconnect
                self.screen_said = str(error)
                print(f"screen: left as it is: {error}", flush=True)

    def release(self, session, capture):
        capture.unlink(session)
        if capture is not self.capture:
            return
        if capture.dead:
            self.died(capture)
        elif capture.session is None:
            self.linger(session.loop)

    def linger(self, loop):
        if self.timer is not None:
            self.timer.cancel()
        self.timer = loop.call_later(0 if self.closing else self.args.capture_linger, self.lapse)

    def lapse(self):
        self.timer = None
        capture = self.capture
        if capture is not None and capture.session is None:
            if not self.closing:
                print(f"capture: no viewer for {self.args.capture_linger:g} s, the capture is released", flush=True)
            self.capture = None
            capture.stop()

    def died(self, capture):
        if self.capture is capture:
            self.capture = None
            if self.timer is not None:
                self.timer.cancel()
                self.timer = None
        capture.stop()

    def close(self):
        """Shutting down: release the capture now, and any that a viewer still leaving lets go of."""
        self.closing = True
        if self.timer is not None:
            self.timer.cancel()
        self.timer = None
        self.lapse()


class Session:
    """One viewer: its encoder on the shared capture, its WebSocket, input and sound."""

    def __init__(self, ws, loop, args, datagrams=None, viewer_codecs=(), captures=None, screen=None):
        self.ws = ws
        self.screen = screen    # the screen mode the viewer's window asks for (screen_mode.Mode), or None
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
        self.captures = captures
        self.capture = None
        self.pipe = None        # the capture's pipeline, while this session's encoder is in it
        self.encoder = None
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
        # A new stream starts below the maximum (start_rate.py): the first key frame and the frames before the first
        # acknowledgement go out at this figure.
        self.settling = start_rate.Lagged()
        start = (start_rate.start_kbps(args.bitrate, args.min_bitrate, RATE_MEMORY.recall(time.monotonic()))
                 if args.adapt else args.bitrate)
        self.flow = FlowControl(args.bitrate, min_kbps=args.min_bitrate, start_kbps=start) if args.adapt else None
        self.adapt_timer = None
        # What should really be sent (flow control moves it), and the correction that makes a VA encoder send it
        # (rate_trim.py): the encoder is given target times trim.scale. The trim needs the frame rate in the
        # encoder's caps, so it is made when the first frame comes out.
        self.target_kbps = start
        # A VA encoder told to use another rate control (--encoder-prop rate-control=cqp) has no bitrate to move or
        # correct, so the frame gate, the trim and bitrate changes are off; flow control can still skip frames.
        rate_control = dict(parse_properties(getattr(args, "x264", "") or "")).get("rate-control", "cbr")
        self.constant_bitrate = args.encoder != "va" or rate_control == "cbr"
        # With a VA encoder, flow control lowers the output by leaving frames out before the encoder, and changes
        # the encoder's bitrate (its level) only for a big, lasting move: every change starves the picture for
        # about 1.5 s (frame_gate.py).
        self.gate = (FrameGate(args.bitrate, args.min_bitrate, start_kbps=start)
                     if self.flow and args.encoder == "va" and args.frame_gate and self.constant_bitrate else None)
        self.level_kbps = self.gate.level_kbps if self.gate else start
        self.given_kbps = self.level_kbps
        self.keepalive_ms = KEEPALIVE_MS
        self.gate_dropped_seen = {"report": 0, "trim": 0}
        self.trim_wanted = args.encoder == "va" and args.bitrate_correction and self.constant_bitrate
        self.trim = None
        self.trim_timer = None
        self.encoded_bytes = 0  # what the encoder handed out since the last report, sent or skipped
        self.encoder_properties = None  # VA property readback on the first frame; not the bitstream's QPs
        self.clock_anchor = capture_clock.Anchor()   # frame timestamps on the sound's clock (capture_clock.py)
        # Sound (audio_stream.py): Opus packets, the last few kept so each datagram can carry an earlier one too.
        self.audio = None
        self.audio_recent = {}
        self.clicker = None

    def start(self):
        args = self.args
        description = encoder_description(args.encoder, self.codec, self.encoder_kbps(self.level_kbps),
                                          args.preset, args.x264, args.profile)
        print("encoder:", description, flush=True)
        encode = Gst.parse_bin_from_description(description, True)
        self.encoder = encode.get_by_name("enc")
        read_back = read_encoder(self.encoder)
        if read_back:
            print("encoder set:", " ".join(read_back), flush=True)
        self.sink = encode.get_by_name("sink")
        self.sink.connect("new-sample", self.on_sample)
        self.capture = self.captures.acquire(self, encode, self.screen)
        self.pipe = self.capture.pipe
        size = self.capture.size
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
        # it or QUIC timed out. A session taken over is stopped by the viewer after it, and again when its own
        # socket's handler ends; the second time there is nothing left to do.
        if self.stopped:
            return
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
        capture, self.capture = self.capture, None
        if capture is not None:
            self.captures.release(self, capture)
        self.pipe = None
        self.encoder = None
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

    def end(self, reason, code=1011):
        """Close the page's socket with the reason, from any thread. With 1011 the page reconnects; with TAKEN_OVER
        it shows the reason and stays closed."""
        asyncio.run_coroutine_threadsafe(self.ws.close(code=code, message=reason.encode()), self.loop)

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
        captured_ns = self.record_stage(sink.get_static_pad("sink"), buffer, "encoded")
        with self.lock:
            if key:
                self.key_due = False
            self.encoded_bytes += buffer.get_size()
            encoder = self.encoder
            if self.args.encoder == "va" and self.encoder_properties is None and encoder is not None:
                properties = {}
                for name in ("rate-control", "target-usage", "bitrate", "qpi", "qpp"):
                    if encoder.find_property(name) is not None:
                        value = encoder.get_property(name)
                        properties[name] = getattr(value, "value_nick", value)
                self.encoder_properties = properties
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
        # The page keys each frame by this timestamp, so it is running time, not the encoder's raw one: VA and
        # x264 shift timestamps (by 1000 hours, measured), and once the shift changes two frames share a key.
        timestamp_us = self.frame_timestamp(sample, buffer)
        dt = self.dt
        if dt is not None:
            with self.lock:
                self.pending -= 1  # no send completion to wait for on this path
                if self.flow:
                    self.flow.on_send(frame_id, len(frame))
            self.loop.call_soon_threadsafe(self.send_datagram_frame, dt, frame_id, frame, key, timestamp_us,
                                           captured_ns)
            return Gst.FlowReturn.OK
        payload = HEADER.pack(1, FLAG_KEY if key else 0, 0, frame_id, timestamp_us) + frame
        if self.flow:
            with self.lock:
                self.flow.on_send(frame_id, len(payload))
        future = asyncio.run_coroutine_threadsafe(self.ws.send_bytes(payload), self.loop)
        future.add_done_callback(lambda done: self.on_sent(done, captured_ns))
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
                # Done with, but no delay sample: the page's reassembly timeout is not a queue.
                # note_loss is how loss reaches the bitrate.
                self.flow.on_done(frame_id)
                self.flow.note_loss()
        self.want_key_frame()

    def encoder_kbps(self, kbps):
        """The figure to give the encoder so it really sends kbps. Flow control and the stats work in what is sent;
        only the encoder sees the corrected number."""
        return int(round(kbps * (self.trim.scale if self.trim else 1.0)))

    def make_trim(self):
        """Called with the lock held, on the first encoded frame: read the encoder's frame rate and start the trim."""
        encoder = self.encoder  # stop() clears it from another thread
        caps = encoder.get_static_pad("sink").get_current_caps() if encoder else None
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
        encoder = self.encoder  # stop() clears it from another thread
        if encoder and self.constant_bitrate:
            encoder.set_property("bitrate", self.given_kbps)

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
            if self.flow:
                now = time.monotonic()
                settled = self.settling.observe(self.target_kbps, now)
                if settled and self.flow.bytes_acked:
                    RATE_MEMORY.remember(settled, now)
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
            # The capture reads this for each repeat it is offered (Capture.on_captured).
            self.keepalive_ms = keepalive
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

    def record_handoff(self, captured_ns):
        if captured_ns is not None:
            elapsed = (time.monotonic_ns() - captured_ns) / 1e6
            with self.lock:
                self.stage_ms.setdefault("handoff", []).append(elapsed)

    def send_datagram_frame(self, dt, frame_id, frame, key, timestamp_us, captured_ns):
        if dt.send_frame(frame_id, frame, key, timestamp_us):
            self.record_handoff(captured_ns)

    def on_sent(self, future, captured_ns):
        with self.lock:
            self.pending -= 1
        if not future.cancelled() and future.exception() is None:
            self.record_handoff(captured_ns)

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

    def frame_timestamp(self, sample, buffer):
        """When the frame was captured, for the page: running time from the segment the buffer was produced under
        (the sample's, else the sink pad's sticky one), as record_stage does for the host's own timing, then put on
        the clock the sound's timestamps use (capture_clock.py), so the page can compare the two."""
        pts = buffer.pts
        if pts == Gst.CLOCK_TIME_NONE:
            return 0.0
        segment = sample.get_segment()
        if segment is None:
            pad = self.sink.get_static_pad("sink") if self.sink else None
            event = pad.get_sticky_event(Gst.EventType.SEGMENT, 0) if pad else None
            segment = event.parse_segment() if event else None
        if segment is not None:
            running = segment.to_running_time(Gst.Format.TIME, pts)
            if running != Gst.CLOCK_TIME_NONE:
                us = self.clock_anchor.us(self.pipe, running)
                if us is not None:
                    return us
                pts = running
        return pts / 1000.0

    def record_stage(self, pad, buffer, stage):
        """Capture stamps each frame with the pipeline's running time; x264enc shifts timestamps, so the pad's
        segment turns a timestamp back into running time before comparing it with the clock."""
        pipe = self.pipe
        clock = pipe.get_clock() if pipe is not None else None
        segment_event = pad.get_sticky_event(Gst.EventType.SEGMENT, 0)
        if pipe is None or clock is None or segment_event is None or buffer.pts == Gst.CLOCK_TIME_NONE:
            return
        stamped = segment_event.parse_segment().to_running_time(Gst.Format.TIME, buffer.pts)
        if stamped == Gst.CLOCK_TIME_NONE:
            return
        if self.last_pts.get(stage) == buffer.pts:
            return
        self.last_pts[stage] = buffer.pts
        elapsed_ns = clock.get_time() - pipe.get_base_time() - stamped
        captured_ns = time.monotonic_ns() - elapsed_ns  # carry only a timestamp across threads, not the Gst buffer
        with self.lock:
            self.stage_ms.setdefault(stage, []).append(elapsed_ns / 1e6)
        return captured_ns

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
        if self.screen is not None:
            # The mode asked for, next to anything a click test reads from this report: the corners miss when the
            # scale the compositor settled on and the page's devicePixelRatio differ (screen_mode.py).
            stats["screen"] = {"width": self.screen.width, "height": self.screen.height,
                               "refresh": self.screen.refresh, "scale": self.screen.scale}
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
        if self.encoder_properties is not None:
            stats["encoderAtFirstFrame"] = self.encoder_properties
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
                "count": len(samples),
                "avg": round(statistics.fmean(samples), 2),
                "p95": round(samples[(95 * len(samples) - 1) // 100], 2),  # nearest rank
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
    captures = request.app["captures"]
    args = request.app["args"]
    # The viewer's window: with --match-viewer the screen takes its size, refresh rate and scale (screen_mode.py).
    screen = (screen_mode.wanted(request.query, args.match_limit)
              if getattr(args, "match_viewer", False) else None)
    session = Session(ws, asyncio.get_running_loop(), args, datagrams, viewer_codecs, captures, screen)
    request.app["sessions"].add(session)
    try:
        # The newest viewer takes over. The one before is stopped first, so its encoder leaves the capture before
        # this one's joins (with nothing awaited in between, the capture is not let go of meanwhile), and its page
        # is told why, so that it does not reconnect and take the desktop back.
        previous, captures.viewer = captures.viewer, session
        if previous is not None:
            print("viewer: a new viewer takes over from the one connected", flush=True)
            previous.stop()
            previous.end("another viewer took over", TAKEN_OVER)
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
        if captures.viewer is session:
            captures.viewer = None
        session.stop()
    return ws


async def close_viewers(app):
    """Shutting down (SIGTERM): close the viewers' sockets. The web server otherwise waits for each socket's handler
    to end by itself, which it does only when the viewer leaves. Then let go of the capture."""
    for session in list(app["sessions"]):
        await session.ws.close(code=1001, message=b"the host is shutting down")
    app["captures"].close()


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
    parser.add_argument("--bind", default="127.0.0.1",
                        help="address to listen on (default 127.0.0.1, off the LAN; Tailscale in userspace mode still "
                             "reaches it); 0.0.0.0 listens on every address")
    parser.add_argument("--set-password", action="store_true",
                        help="set the sign-in password (asks twice, or reads one line from stdin) and exit")
    parser.add_argument("--config-dir", default=str(web_auth.default_config_dir()),
                        help="where the password hash and the self-signed certificate are kept")
    parser.add_argument("--cert", default="", help="TLS certificate (PEM); default: a self-signed one")
    parser.add_argument("--key", default="", help="TLS private key (PEM) for --cert")
    parser.add_argument("--insecure-http", action="store_true",
                        help="plain HTTP, no TLS; only for testing through an SSH forward to localhost")
    parser.add_argument("--bitrate", type=int, default=16000, help="kbit/s; the most flow control will use")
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
    parser.add_argument("--capture-linger", type=float, default=600, metavar="SECONDS",
                        help="keep the screen capture this long after the last viewer leaves, so a reconnect does "
                             "not start a new one (Hyprland 0.55.2 can crash when one starts soon after another "
                             "ended); 0 lets it go at once")
    parser.add_argument("--match-viewer", action=argparse.BooleanOptionalAction, default=True,
                        help="give a headless Hyprland screen the size, refresh rate and scale of the viewer's "
                             "window, so the picture is shown pixel for pixel (screen_mode.py); a real monitor is "
                             "never changed. --no-match-viewer leaves the screen as it is")
    parser.add_argument("--match-limit", default="3840x2160@120", metavar="WxH@HZ",
                        help="the largest screen and highest refresh rate --match-viewer sets; a larger window "
                             "gets a screen of its shape within this")
    parser.add_argument("--output", default="",
                        help="the Hyprland output --match-viewer sets, which should be the one captured "
                             "(default: the only output, or with several the focused one)")
    parser.add_argument("--input", choices=["wayland", "none"], default="wayland",
                        help="wayland: inject mouse and keyboard through the compositor's virtual input protocols")
    parser.add_argument("--wayland-display", default="",
                        help="compositor socket to inject input into (default: $WAYLAND_DISPLAY)")
    parser.add_argument("--encoder", choices=sorted(ENCODER_DEFAULTS), default="x264",
                        help="x264 on the CPU (for testing on a machine with no GPU), or va for the GPU through "
                             "VA-API, the encoder the project is built for")
    parser.add_argument("--preset", default="superfast", help="x264 speed preset")
    parser.add_argument("--convert", default="",
                        help="GStreamer element (with properties) that converts the captured frames; "
                             "default depends on the encoder")
    parser.add_argument("--format", default="I420", help="raw format handed to x264")
    parser.add_argument("--caps", default="", help="raw caps between converter and encoder; overrides --format")
    parser.add_argument("--codec", choices=["h264", "hevc"], default="h264",
                        help="hevc (needs --encoder va): HEVC for viewers whose Chrome decodes it, H.264 for the rest")
    parser.add_argument("--profile", default="constrained-baseline", help="H.264 profile to ask the encoder for")
    parser.add_argument("--encoder-prop", "--x264", dest="x264", default="",
                        help="encoder properties, for example 'target-usage=4' or 'rate-control=cqp qpi=20 qpp=20'; "
                             "a name already set is replaced, not appended, and naming one twice is an error "
                             "(--x264 is the old name)")
    args = parser.parse_args()
    try:
        encoder_properties(args.encoder, args.codec, args.bitrate, args.preset, args.x264)
    except ValueError as error:
        parser.error(f"--encoder-prop: {error}")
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
    if not 0 <= args.capture_linger < 1e9:
        parser.error("--capture-linger must be 0 or more")
    try:
        args.match_limit = screen_mode.parse_limit(args.match_limit)
    except ValueError as error:
        parser.error(f"--match-limit: {error}")
    if args.capture != "portal":
        args.match_viewer = False   # the output's name and mode are asked of Hyprland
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
    app["captures"] = SharedCapture(args)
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
