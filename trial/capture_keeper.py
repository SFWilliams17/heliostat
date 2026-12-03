"""One screen cast for the sender's whole life, shared by every viewer.

Hyprland 0.55.0 to 0.55.4 can crash when a screen cast ends or its buffers are freed (docs/baseline.md), and ending
one is what a viewer leaving used to do. So the sender now opens the cast when the first viewer comes and keeps it:
the capture half of the pipeline (pipewiresrc, a valve, the converter, a tee) stays, and each viewer adds its own
encoder behind the tee and takes it away again. The cast ends only when the sender exits or the desktop went away.

    pipewiresrc ! valve ! convert ! caps ! tee  -+-> encoder ! appsink   (viewer 1)
                                                 +-> encoder ! appsink   (viewer 2)

With no viewer the valve is shut, so frames are thrown away as they arrive: nothing is converted or encoded. The cast
itself keeps running. Pausing it instead would cost nothing at all, but PipeWire's session manager suspends a paused
cast after a few seconds, which frees its buffers (the crash again) and pipewiresrc then fails to resume ("unhandled
format").

When the desktop's screen changes size (resize.py), the portal renegotiates the same stream: new caps flow down the
pipeline and the converter and encoders follow them. The keeper tells its size listeners.
"""
import re
import threading

from gi.repository import Gio, GLib, Gst

from mutter_capture import MutterCapture, node_serial
from portal_capture import PORTAL, STREAM_PROPERTIES, PortalCapture

SOURCE = "pipewiresrc name=src {target} do-timestamp=true keepalive-time={keepalive}"
HEAD = "{source} ! valve name=gate drop=true ! {convert} name=conv ! {caps} ! tee name=tee allow-not-linked=true"
# With no viewer pipewiresrc repeats the last frame this often (into the shut valve), so a viewer who arrives while
# the screen is still gets a picture within this time, not after the usual keepalive.
IDLE_KEEPALIVE_MS = 50
# Portal names whose owner changes when the desktop or its portal restarts; the cast is gone then.
WATCHED_NAMES = (PORTAL, "org.freedesktop.impl.portal.desktop.hyprland")
SETTLE_SECONDS = 0.3  # between pausing the cast and ending it, so the desktop is not in the middle of a frame


class CaptureKeeper:
    def __init__(self, args, convert, caps, keepalive_ms, cursor_mode=None):
        self.args = args
        # The portal's cursor mode for this cast; None is the portal's default, the cursor in the picture. A cast
        # has one mode for its whole life, so viewers who draw the cursor themselves get a keeper of their own.
        self.cursor_mode = cursor_mode
        self.size = None     # (width, height) of the captured screen, when the portal says
        self.convert = convert
        self.caps = caps
        self.keepalive_ms = keepalive_ms
        self.lock = threading.RLock()
        self.capture = None
        self.pipe = None
        self.tee = None
        self.gate = None
        self.src = None
        self.branches = {}   # branch bin -> the tee pad that feeds it
        self.broken = False  # the cast is known dead: open a new one for the next viewer
        self.generation = 0  # goes up with every new cast
        self.casts_opened = 0
        self.bus = None
        self.watches = []
        # Called as listener(width, height) from a streaming thread when the captured picture changes size.
        self.size_listeners = []

    # The cast

    def _source(self):
        """Ask the desktop for a screen cast; returns the source element for it (a gst-launch description)."""
        self.capture = PortalCapture() if self.args.capture == "portal" else MutterCapture()
        if self.args.capture == "portal":
            if self.cursor_mode is None:
                fd, serial, size = self.capture.start()
            else:
                fd, serial, size = self.capture.start(self.cursor_mode)
            self.size = size
            print(f"capturing through the portal: PipeWire stream {serial}, size {size}", flush=True)
            target = f'fd={fd} target-object={serial} stream-properties="{STREAM_PROPERTIES}"'
        else:
            node, connector = self.capture.start()
            print(f"capturing {connector} from PipeWire node {node}", flush=True)
            target = f"target-object={node_serial(node)}"
        return SOURCE.format(target=target, keepalive=self.keepalive_ms)

    def _open(self):
        try:
            source = self._source()
        except Exception:  # no cast (the desktop or its portal is away): leave nothing half open
            capture, self.capture = self.capture, None
            if capture is not None:
                capture.stop()
            raise
        description = HEAD.format(source=source, convert=self.convert, caps=self.caps)
        print("capture pipeline:", description, flush=True)
        self.pipe = Gst.parse_launch(description)
        self.tee = self.pipe.get_by_name("tee")
        self.gate = self.pipe.get_by_name("gate")
        self.src = self.pipe.get_by_name("src")
        # Linking a viewer's encoder, and the valve every time it opens or shuts, send a "reconfigure" event
        # upstream. pipewiresrc answers one by disconnecting from the cast and connecting again, which frees every
        # buffer: the very thing this module exists to avoid (and now and then it fails with "unhandled format").
        # What the capture delivers never depends on a viewer, so the event is dropped before it reaches pipewiresrc.
        # The probe must sit on the pad that sends it on (the valve's): a probe on pipewiresrc's own pad runs after
        # the pad has already noted the request.
        self.gate.get_static_pad("sink").add_probe(Gst.PadProbeType.EVENT_UPSTREAM, self._drop_reconfigure)
        self.src.get_static_pad("src").add_probe(Gst.PadProbeType.EVENT_DOWNSTREAM, self._on_caps)
        bus = self.pipe.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._on_error, self.pipe)
        self.broken = False
        self.generation += 1
        self.casts_opened += 1
        self._watch_portal()

    @staticmethod
    def _drop_reconfigure(_pad, info):
        if info.get_event().type == Gst.EventType.RECONFIGURE:
            return Gst.PadProbeReturn.DROP
        return Gst.PadProbeReturn.OK

    def _on_caps(self, _pad, info):
        event = info.get_event()
        if event.type == Gst.EventType.CAPS:
            size = caps_size(event.parse_caps())
            if size and size != self.size:
                self.size = size
                for listener in list(self.size_listeners):
                    listener(*size)
        return Gst.PadProbeReturn.OK

    def _watch_portal(self):
        if self.bus is not None or self.args.capture != "portal":
            return
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        for name in WATCHED_NAMES:
            self.watches.append(self.bus.signal_subscribe(
                "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged", "/org/freedesktop/DBus", name,
                Gio.DBusSignalFlags.NONE, self._on_owner_changed))

    def _on_owner_changed(self, _bus, _sender, _path, _iface, _signal, params):
        name, old, _new = params.unpack()
        if old and self.pipe is not None and not self.broken:
            print(f"capture: {name} restarted, the screen cast is gone; a new one opens for the next viewer",
                  flush=True)
            self.broken = True

    def _on_error(self, _bus, message, pipe):
        error, debug = message.parse_error()
        print("pipeline error:", error.message, debug, flush=True)
        # An encoder's error concerns one viewer. An error from the capture half ends the cast for everyone.
        if pipe == self.pipe and message.src is not None and message.src.get_parent() == pipe:
            self.broken = True

    def _close(self):
        """End the cast. Paused first and given a moment: the desktop then stops asking for frames, and the one it
        may still ask for gets finished before the buffers go (a frame left waiting on a freed buffer is what
        crashes Hyprland)."""
        pipe, capture = self.pipe, self.capture
        self.pipe = self.tee = self.gate = self.src = self.capture = None
        self.branches = {}
        if pipe is not None:
            pipe.set_state(Gst.State.PAUSED)
            pipe.get_state(Gst.SECOND)
            GLib.usleep(int(SETTLE_SECONDS * 1e6))
            pipe.get_bus().remove_signal_watch()
            pipe.set_state(Gst.State.NULL)
        if capture is not None:
            capture.stop()

    def close(self):
        with self.lock:
            self._close()
            if self.bus is not None:
                for watch in self.watches:
                    self.bus.signal_unsubscribe(watch)
                self.watches = []
                self.bus = None

    # Viewers

    def attach(self, description):
        """Add a viewer's encoder (a gst-launch description, from its encoder to its appsink) behind the tee.

        Returns (pipeline, branch, generation); find the encoder and the sink in the branch by name. Call start()
        when the viewer's probes and callbacks are in place: it sets everything playing.
        """
        with self.lock:
            if self.broken:
                self._close()
            if self.pipe is None:
                self._open()
            branch = Gst.parse_bin_from_description(description, True)
            self.pipe.add(branch)
            self.branches[branch] = self.tee.request_pad_simple("src_%u")
            return self.pipe, branch, self.generation

    def start(self, branch):
        with self.lock:
            if branch in self.branches:
                self._keepalive(self.keepalive_ms)
                self.gate.set_property("drop", False)
                # Link only once the encoder is running: a frame pushed into a stopped one comes back as an
                # error, which stops the capture for everyone.
                branch.sync_state_with_parent()
                self.branches[branch].link(branch.get_static_pad("sink"))
                self.pipe.set_state(Gst.State.PLAYING)  # stays playing from the first viewer on

    def detach(self, branch):
        """Take a viewer's encoder away. With no viewer left, shut the valve."""
        with self.lock:
            pad = self.branches.pop(branch, None)
            if pad is not None:
                self._unlink_when_idle(pad)
                self.tee.release_request_pad(pad)
                if not self.branches:
                    self.gate.set_property("drop", True)
                    self._keepalive(IDLE_KEEPALIVE_MS)
            branch.set_state(Gst.State.NULL)
            if pad is not None:
                self.pipe.remove(branch)

    def _keepalive(self, ms):
        if self.src.find_property("keepalive-time"):
            self.src.set_property("keepalive-time", ms)

    @staticmethod
    def _unlink_when_idle(pad):
        """Unlink between two frames, so the encoder is never stopped with a frame half pushed into it (that returns
        an error to the tee, which would stop the capture for everyone)."""
        done = threading.Event()

        def unlink(pad, _info):
            peer = pad.get_peer()
            if peer is not None:
                pad.unlink(peer)
            done.set()
            return Gst.PadProbeReturn.REMOVE

        pad.add_probe(Gst.PadProbeType.IDLE, unlink)
        if not done.wait(2):  # a frame has been stuck in this viewer's encoder for 2 s: unlink anyway
            print("capture: a viewer's encoder did not go idle, unlinking it anyway", flush=True)
            peer = pad.get_peer()
            if peer is not None:
                pad.unlink(peer)

    def stale(self, generation):
        """True when the cast a viewer was attached to is gone or known dead: the viewer should attach again."""
        return self.broken or generation != self.generation

    def give_up(self, generation):
        """A viewer got no frames from this cast: count it as dead, unless a newer one has already replaced it."""
        with self.lock:
            if generation == self.generation:
                self.broken = True


def caps_size(caps):
    """(width, height) of a caps, or None. This PyGObject's structures have no usable getters, so read the string."""
    text = caps.to_string() if caps is not None else ""
    width = re.search(r"(?<![\w-])width=\(int\)(\d+)", text)
    height = re.search(r"(?<![\w-])height=\(int\)(\d+)", text)
    return (int(width.group(1)), int(height.group(1))) if width and height else None
