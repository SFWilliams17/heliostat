"""Desktop sound to the viewer: capture what plays on the host, encode it as Opus, hand out small packets.

- Capture: the monitor of the desktop's sound output through PipeWire's PulseAudio interface (`pulsesrc`), so
  whatever an app plays is what the viewer hears. On a host with no sound card, PipeWire's "Dummy Output" works.
- Encode: Opus in 10 ms packets, CELT only (`restricted-lowdelay`), which adds the least delay (about 2.5 ms).
- Packets go out over the datagram session when there is one, else over the WebSocket. As datagrams, each one also
  carries the packet from two before it (REDUNDANCY_BACK), so a burst of up to two lost datagrams costs no sound,
  at the price of 20 ms more waiting when a packet is rebuilt from a copy. Opus's own in-band error correction would
  be smaller, but WebCodecs' AudioDecoder cannot use it.

Datagram layout (little-endian):
    u8  kind 9
    u32 sequence number
    f64 timestamp, microseconds
    u16 length of this packet's Opus data
    f64 timestamp of the earlier packet carried along (sequence - REDUNDANCY_BACK)
    ... this packet's Opus data, then the earlier packet's (the rest; empty for the first packets)

For the audio delay test, `Clicker` plays a short tone into the same output on request, through an ordinary
PulseAudio stream like any app's, and records when it did.
"""
import struct
import threading
import time

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

import capture_clock  # noqa: E402

KIND_AUDIO = 9
AUDIO = struct.Struct("<BIdHd")
REDUNDANCY_BACK = 2
FRAME_MS = 10
RESTART_SECONDS = 2.0   # after a pipeline error, how long to wait before capturing again

PIPELINE = (
    "pulsesrc name=asrc device={device} buffer-time=10000 latency-time=5000 do-timestamp=true "
    "! audioconvert ! audioresample ! audio/x-raw,rate=48000,channels=2 "
    "! opusenc frame-size=10 audio-type=restricted-lowdelay bitrate={bitrate} "
    "! appsink name=asink emit-signals=true sync=false max-buffers=10 drop=true"
)


def pack(seq, timestamp_us, payload, earlier=None):
    """One audio datagram: this packet, plus (if given) (timestamp, payload) of packet seq - REDUNDANCY_BACK."""
    earlier_ts, earlier_payload = earlier if earlier else (0.0, b"")
    return AUDIO.pack(KIND_AUDIO, seq, timestamp_us, len(payload), earlier_ts) + payload + earlier_payload


def unpack(data):
    """The packets in one audio datagram: [(seq, timestamp, payload), ...], this one first. (For tests; the page does
    this in JavaScript.)"""
    _kind, seq, ts, length, earlier_ts = AUDIO.unpack_from(data)
    body = data[AUDIO.size:]
    out = [(seq, ts, body[:length])]
    if len(body) > length and seq > REDUNDANCY_BACK:
        out.append((seq - REDUNDANCY_BACK, earlier_ts, body[length:]))
    return out


class AudioStream:
    """Captures and encodes; calls on_packet(seq, timestamp_us, opus_bytes) on a GStreamer thread.

    When the pipeline fails (the sound server restarted, the device went away) it is started again every
    RESTART_SECONDS until it runs. Sequence numbers carry on across a restart, so the page hears a gap and no more."""

    def __init__(self, on_packet, device="@DEFAULT_MONITOR@", bitrate_kbps=96):
        self.on_packet = on_packet
        self.pipe = Gst.parse_launch(PIPELINE.format(device=device, bitrate=bitrate_kbps * 1000))
        self.sink = self.pipe.get_by_name("asink")
        self.bus = self.pipe.get_bus()
        self.bus.add_signal_watch()
        self.handlers = [(self.sink, self.sink.connect("new-sample", self._sample)),
                         (self.bus, self.bus.connect("message::error", self._error))]
        self.seq = 0
        self.packets = 0
        self.restarts = 0
        self.last_us = -1.0
        self.offset_us = 0.0
        self.anchor = capture_clock.Anchor()   # the same clock as the video's timestamps (capture_clock.py)
        # stop() comes from the sender's thread, errors and restarts from the GLib main loop's.
        self.lock = threading.Lock()
        self.stopped = False
        self.failing = False
        self.restart_timer = None

    def start(self):
        self.pipe.set_state(Gst.State.PLAYING)

    def stop(self):
        with self.lock:
            if self.stopped:
                return
            self.stopped = True
            if self.restart_timer is not None:
                GLib.source_remove(self.restart_timer)
                self.restart_timer = None
        self.pipe.set_state(Gst.State.NULL)
        # The watch holds the bus (and its two file descriptors) and the handlers hold this object: without this,
        # every viewer session that ends leaves a pipeline behind.
        self.bus.remove_signal_watch()
        for owner, handler in self.handlers:
            owner.disconnect(handler)
        self.handlers = []

    def _sample(self, sink):
        sample = sink.emit("pull-sample")
        if sample is None:  # the pipeline is stopping
            return Gst.FlowReturn.OK
        buffer = sample.get_buffer()
        ok, info = buffer.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            payload = bytes(info.data)
        finally:
            buffer.unmap(info)
        self.failing = False
        self.seq = (self.seq + 1) & 0xFFFFFFFF  # u32 in the packet; the page takes a jump back as a new start
        self.packets += 1
        timestamp = self._capture_us(sink, buffer) + self.offset_us
        if timestamp <= self.last_us:  # the pipeline started again and its clock with it: keep time going forward
            self.offset_us += self.last_us + FRAME_MS * 1000 - timestamp
            timestamp = self.last_us + FRAME_MS * 1000
        self.last_us = timestamp
        self.on_packet(self.seq, timestamp, payload)
        return Gst.FlowReturn.OK

    def _capture_us(self, sink, buffer):
        """When the buffer was captured, on the clock the video's timestamps use; its pts if that cannot be had."""
        pad = sink.get_static_pad("sink")
        event = pad.get_sticky_event(Gst.EventType.SEGMENT, 0) if pad is not None else None
        if event is not None and buffer.pts != Gst.CLOCK_TIME_NONE:
            running = event.parse_segment().to_running_time(Gst.Format.TIME, buffer.pts)
            if running != Gst.CLOCK_TIME_NONE:
                us = self.anchor.us(self.pipe, running)
                if us is not None:
                    return us
        return buffer.pts / 1000.0

    def _error(self, _bus, message):
        error, debug = message.parse_error()
        with self.lock:
            if self.stopped:
                return
            if not self.failing:  # one failure posts several errors, and a retry that fails posts them again
                print("audio error:", error.message, debug, flush=True)
                print(f"audio: starting capture again every {RESTART_SECONDS:g} s until it works", flush=True)
            self.failing = True
            if self.restart_timer is None:
                self.restart_timer = GLib.timeout_add(int(RESTART_SECONDS * 1000), self._restart)

    def _restart(self):
        with self.lock:
            if self.stopped:
                self.restart_timer = None
                return False
            self.restarts += 1
            self.anchor.reset()   # a new start, a new running time
            self.pipe.set_state(Gst.State.NULL)
            if self.pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
                return True  # still not there: this timer tries again
            self.restart_timer = None
        return False


class Clicker:
    """Plays a quiet 30 ms tone (600 Hz, a fifth of full scale) into the desktop's sound output on request (for the
    audio delay test).

    Runs a silent stream all the time and unmutes it for a click, so a click does not wait for a stream to start."""

    CLICK_MS = 30

    def __init__(self):
        self.pipe = Gst.parse_launch(
            "audiotestsrc wave=sine freq=600 volume=0.2 is-live=true samplesperbuffer=240 "
            "! volume name=vol mute=true ! pulsesink buffer-time=20000 latency-time=5000")
        self.volume = self.pipe.get_by_name("vol")
        self.pipe.set_state(Gst.State.PLAYING)
        self.clicked_at = None

    def click(self):
        """Call on the GLib main loop thread."""
        self.clicked_at = time.monotonic_ns()
        self.volume.set_property("mute", False)
        GLib.timeout_add(self.CLICK_MS, self._end)
        return False

    def _end(self):
        self.volume.set_property("mute", True)
        return False

    def stop(self):
        self.pipe.set_state(Gst.State.NULL)
