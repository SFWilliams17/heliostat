"""Text clipboard between the viewer's Chrome and the desktop, both ways. Host side; the page's side is clipboard.js.

The desktop's clipboard is watched and set as a Wayland client through ext-data-control-v1, which Hyprland offers
(0.55.2 also offers the older wlr-data-control; the two are the same apart from their names). The Python bindings
are generated once with pywayland's scanner into `wlproto/`, like the ones for input.

Messages are JSON over the signed-in WebSocket, never datagrams: a clipboard must arrive whole. All have
type 'clipboard'.

    host -> page  {hello: true, max, available, error}    once per connection, and again if the desktop's clipboard
                                                          comes or goes: the size limit in bytes of UTF-8
    host -> page  {text, at, readMs}                      something was copied on the desktop. `at` is the host's
                                                          clock (ms) when the desktop announced it, `readMs` how long
                                                          the app took to hand the text over
    host -> page  {toobig: bytes}                         a copy on the desktop was over the limit and was not sent
    host -> page  {ack: id, at, error?}                   the desktop now holds the page's text (asked of the
                                                          compositor, not assumed), or why not
    host -> page  {clock: t, host}                        answer to a clock question, for the delay test
    page -> host  {id, text}                              something was copied on the viewer's PC
    page -> host  {clock: t}                              clock question

No echo: a selection this process set carries a private type (`MARKER`), so when the desktop announces it back it
is recognised and not sent to the page as a new copy. Text only; other kinds of copy (images, files) are left alone.
"""
import asyncio
import atexit
import json
import os
import pathlib
import secrets
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).parent
PROTOCOLS = HERE / "protocols"
GENERATED = HERE / "wlproto"

MAX_BYTES = 1024 * 1024         # of UTF-8 text, each way
READ_TIMEOUT = 5.0              # seconds an app gets to hand over what it offered
RETRY_SECONDS = 2.0             # between tries to reach the compositor again after it went away
# Types read from the desktop, best first, and the types a copy from the page is offered as.
TEXT_TYPES = ("text/plain;charset=utf-8", "UTF8_STRING", "text/plain", "TEXT", "STRING")
MARKER_PREFIX = "application/x-heliostat-source-"


def now_ms():
    return time.monotonic() * 1000


def pick_text_type(offered, own_marker=None):
    """The type to read a selection as, or None when it is our own or holds no text."""
    if own_marker is not None and own_marker in offered:
        return None
    by_lower = {name.lower(): name for name in offered}
    for wanted in TEXT_TYPES:
        if wanted.lower() in by_lower:
            return by_lower[wanted.lower()]
    return None


def page_text_to_bytes(text):
    """Text from the page as the desktop gets it: UTF-8, Windows line ends turned into Linux ones."""
    return text.replace("\r\n", "\n").encode("utf-8", "replace")


class ClipboardSession:
    """One viewer's side of the clipboard: checks what the page sends, and tells the page what the desktop copied.

    `send` takes a dict for the page. `host` is a HostClipboard, or anything with its attach, detach, set_text,
    available, error and max_bytes.
    """

    def __init__(self, send, host):
        self.send = lambda message: send({"type": "clipboard", **message})
        self.host = host
        self.to_host = 0
        self.to_page = 0

    def start(self):
        self.host.attach(self)
        self.on_host_state()

    def stop(self):
        self.host.detach(self)

    def on_host_state(self):
        self.send({"hello": True, "max": self.host.max_bytes, "available": self.host.available,
                   "error": self.host.error})

    # From the page

    def on_message(self, message):
        if "clock" in message:
            self.send({"clock": message["clock"], "host": now_ms()})
            return
        text, ident = message.get("text"), message.get("id")
        if not isinstance(text, str) or not isinstance(ident, int) or isinstance(ident, bool):
            return
        data = page_text_to_bytes(text)
        if not data:
            self.send({"ack": ident, "at": now_ms(), "error": "empty"})
        elif len(data) > self.host.max_bytes:
            self.send({"ack": ident, "at": now_ms(), "error": "toobig", "bytes": len(data)})
        elif not self.host.available:
            self.send({"ack": ident, "at": now_ms(), "error": "unavailable"})
        else:
            def done(ok):
                if ok:
                    self.to_host += 1
                    self.send({"ack": ident, "at": now_ms()})
                else:
                    self.send({"ack": ident, "at": now_ms(), "error": "unavailable"})
            self.host.set_text(data, done)

    # From the desktop

    def on_host_copy(self, data, at, read_ms):
        if len(data) > self.host.max_bytes:
            self.on_host_too_big(len(data))
            return
        if not data:
            return
        self.to_page += 1
        self.send({"text": data.decode("utf-8", "replace"), "at": round(at, 2), "readMs": round(read_ms, 2)})

    def on_host_too_big(self, size):
        self.send({"toobig": size})


def generate_bindings():
    """Generate pywayland bindings for ext-data-control-v1, once."""
    if (GENERATED / "ext_data_control_v1").is_dir():
        return
    subprocess.run([sys.executable, "-m", "pywayland.scanner", "-o", str(GENERATED), "-i",
                    "/usr/share/wayland/wayland.xml", str(PROTOCOLS / "ext-data-control-v1.xml")], check=True)


class HostClipboard:
    """The desktop's clipboard, as a Wayland client on the asyncio loop.

    One per sender, shared by its viewers and kept open between them: a selection lives only as long as the
    client that set it, so text pasted in from a viewer would vanish from the desktop the moment that viewer's
    connection dropped if each connection had its own.
    """

    def __init__(self, loop, display_name=None, max_bytes=MAX_BYTES):
        self.loop = loop
        self.display_name = display_name
        self.max_bytes = max_bytes
        self.marker = MARKER_PREFIX + secrets.token_hex(8)
        self.sessions = []
        self.error = None
        # pywayland keeps only weak references to protocol objects, and frees one on this side as soon as Python
        # collects it, while the compositor still uses it. Everything in use is therefore held here: a source
        # that was collected stopped answering, and apps pasted nothing.
        self.display = None
        self.registry = None
        self.seat = None
        self.manager = None
        self.device = None
        self.offers = []          # announced and not yet destroyed
        self.sources = []         # our selections: the current one, and older ones not yet cancelled
        self.reading = None
        self.writing = {}         # fd -> what is left to write to an app that asked for our text
        self.waiting = {}         # set_text calls the compositor has not confirmed yet: done -> its sync callback
        self.current = None       # the text the desktop's clipboard holds, when we know it
        self.ours = None          # the text of our own latest set_text
        self.settling = False
        self.retry = None
        self.unsupported = False  # the compositor has no ext-data-control (GNOME): trying again will not help

    @property
    def available(self):
        return self.display is not None

    def attach(self, session):
        self.sessions.append(session)
        if self.display is None and self.retry is None and not self.unsupported:
            self.connect(announce=False)   # the session says hello itself

    def detach(self, session):
        if session in self.sessions:
            self.sessions.remove(session)

    # Connection

    def connect(self, announce=True):
        self.retry = None
        try:
            generate_bindings()
            if str(HERE) not in sys.path:
                sys.path.insert(0, str(HERE))
            from pywayland.client import Display
            from pywayland.protocol.wayland import WlSeat
            from wlproto.ext_data_control_v1 import ExtDataControlManagerV1

            display = Display(self.display_name)
            display.connect()
            self.display = display
            found = {}
            # Kept for as long as the connection: pywayland finds the display for an object that arrives in an
            # event (every data offer) through a live registry, and fails with "Cannot find display" without one.
            registry = self.registry = display.get_registry()
            registry.dispatcher["global"] = lambda _r, name, interface, version: found.setdefault(interface, name)
            display.roundtrip()
            for needed in ("wl_seat", "ext_data_control_manager_v1"):
                if needed not in found:
                    self.unsupported = True
                    raise RuntimeError(f"compositor does not offer {needed}")
            self.seat = registry.bind(found["wl_seat"], WlSeat, 1)
            self.manager = registry.bind(found["ext_data_control_manager_v1"], ExtDataControlManagerV1, 1)
            self.device = self.manager.get_data_device(self.seat)
            self.device.dispatcher["data_offer"] = self.on_data_offer
            self.device.dispatcher["selection"] = self.on_selection
            self.device.dispatcher["primary_selection"] = self.on_primary_selection
            # Not from inside the dispatch that delivers it: lost() closes the connection.
            self.device.dispatcher["finished"] = lambda _device: self.loop.call_soon(
                self.lost, "the compositor ended the clipboard device")
            # The compositor announces what the clipboard holds now. That is not a new copy: do not send it.
            self.settling = True
            display.roundtrip()
            self.settling = False
            self.loop.add_reader(display.get_fd(), self.on_display_readable)
        except Exception as error:
            first = self.error is None
            self.drop()
            self.error = str(error) or type(error).__name__
            if first:
                print(f"clipboard: not available: {self.error}", flush=True)
            self.retry_later()
            return False
        print("clipboard: watching the desktop's clipboard", flush=True)
        self.error = None
        if announce:
            for session in list(self.sessions):
                session.on_host_state()
        return True

    def retry_later(self):
        if self.sessions and self.retry is None and not self.unsupported:
            self.retry = self.loop.call_later(RETRY_SECONDS, self.connect)

    def lost(self, error):
        """The compositor went away (Hyprland restarted). Try again for as long as somebody is watching."""
        if self.display is None:
            return
        self.unsupported = False   # whatever starts in its place may differ
        print(f"clipboard: lost the compositor: {error}", flush=True)
        self.drop()
        self.error = str(error)
        for session in list(self.sessions):
            session.on_host_state()
        self.retry_later()

    def drop(self):
        self.cancel_read()
        for fd in list(self.writing):
            self.end_write(fd)
        waiting, self.waiting = self.waiting, {}
        for done in waiting:
            done(False)
        if self.display is not None:
            try:
                self.loop.remove_reader(self.display.get_fd())
                self.display.disconnect()
            except Exception:
                pass
        self.display = self.registry = self.seat = self.manager = self.device = None
        self.offers = []
        self.sources = []
        self.current = None
        self.settling = False

    def close(self):
        if self.retry is not None:
            self.retry.cancel()
            self.retry = None
        self.drop()

    def on_display_readable(self):
        try:
            self.display.read()
            self.display.dispatch(block=False)
            self.display.flush()
        except Exception as error:
            self.lost(error)

    # The desktop copied something

    def on_data_offer(self, _device, offer):
        # pywayland ties an object that arrives in an event to the first display it finds, which in the sender
        # can be the input injector's connection. Tie it to ours, so it is cleaned up with the right one.
        if offer._display is not self.display:
            offer._display._children.discard(offer)
            offer._display = self.display
            self.display._children.add(offer)
        offer.user_data = []
        offer.dispatcher["offer"] = lambda this, name: this.user_data.append(name)
        self.offers.append(offer)

    def release(self, offer):
        if offer in self.offers:
            self.offers.remove(offer)
            if not offer.destroyed:
                offer.destroy()

    def on_primary_selection(self, _device, offer):
        if offer is not None:   # text that is only highlighted is not a copy
            self.release(offer)

    def on_selection(self, _device, offer):
        at = now_ms()
        self.cancel_read()
        if offer is None:       # the clipboard was emptied
            self.current = None
            return
        types = offer.user_data or []
        if self.marker in types:   # our own set_text, announced back
            self.current = self.ours
            self.release(offer)
            return
        self.current = None
        kind = None if self.settling or not self.sessions else pick_text_type(types)
        if kind is None:
            self.release(offer)
            return
        read_end, write_end = os.pipe()
        try:
            offer.receive(kind, write_end)
            self.display.flush()
        finally:
            os.close(write_end)
        os.set_blocking(read_end, False)
        self.reading = {"fd": read_end, "offer": offer, "chunks": [], "size": 0, "at": at,
                        "timer": self.loop.call_later(READ_TIMEOUT, self.cancel_read)}
        self.loop.add_reader(read_end, self.on_text_readable, self.reading)

    def on_text_readable(self, reading):
        try:
            chunk = os.read(reading["fd"], 262144)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        if chunk:
            reading["chunks"].append(chunk)
            reading["size"] += len(chunk)
            if reading["size"] > self.max_bytes:   # stop reading: the app sees its pipe close
                self.cancel_read()
                for session in list(self.sessions):
                    session.on_host_too_big(reading["size"])
            return
        self.cancel_read()
        data = b"".join(reading["chunks"])
        self.current = data
        took = now_ms() - reading["at"]
        for session in list(self.sessions):
            session.on_host_copy(data, reading["at"], took)

    def cancel_read(self):
        reading, self.reading = self.reading, None
        if reading is None:
            return
        reading["timer"].cancel()
        self.loop.remove_reader(reading["fd"])
        os.close(reading["fd"])
        try:
            self.release(reading["offer"])
        except Exception:
            pass

    # The page copied something

    def set_text(self, data, done=None):
        """Put text (UTF-8 bytes) on the desktop's clipboard. `done(ok)` is called once the compositor has it."""
        done = done or (lambda ok: None)
        if self.display is None:
            done(False)
            return
        if data == self.current:
            # The desktop already holds exactly this, perhaps with richer forms beside the text (a copied file,
            # formatted text). Replacing it with plain text would lose those.
            done(True)
            return
        try:
            source = self.manager.create_data_source()
            for name in (self.marker,) + TEXT_TYPES:
                source.offer(name)
            source.dispatcher["send"] = lambda _source, _name, fd: self.start_write(fd, data)
            source.dispatcher["cancelled"] = self.on_cancelled
            self.sources.append(source)
            self.device.set_selection(source)
            self.current = self.ours = data
            callback = self.display.sync()   # answered after the compositor has handled set_selection
            callback.dispatcher["done"] = lambda _callback, _serial: self.confirmed(done)
            self.waiting[done] = callback
            self.display.flush()
        except Exception as error:
            if self.waiting.pop(done, None) is not None:
                done(False)
            self.lost(error)

    def on_cancelled(self, source):
        """Something else was copied since: this selection of ours is over."""
        if source in self.sources:
            self.sources.remove(source)
        if not source.destroyed:
            source.destroy()

    def confirmed(self, done):
        if self.waiting.pop(done, None) is not None:
            done(True)

    def start_write(self, fd, data):
        """An app pasted: write our text into the pipe it gave, without blocking on a slow reader."""
        os.set_blocking(fd, False)
        self.writing[fd] = memoryview(data)
        try:
            self.loop.add_writer(fd, self.write_some, fd)
        except (OSError, ValueError):   # not something the loop can wait on (a plain file): write it in one go
            try:
                os.set_blocking(fd, True)
                os.write(fd, data)
            except OSError:
                pass
            self.writing.pop(fd, None)
            os.close(fd)

    def write_some(self, fd):
        left = self.writing[fd]
        try:
            left = left[os.write(fd, left[:262144]):]
        except BlockingIOError:
            return
        except OSError:                 # the app closed its end
            left = b""
        if len(left):
            self.writing[fd] = left
        else:
            self.end_write(fd)

    def end_write(self, fd):
        self.writing.pop(fd, None)
        try:
            self.loop.remove_writer(fd)
        except Exception:
            pass
        os.close(fd)


_shared = {}


def open_session(loop, ws, display_name=None):
    """A started ClipboardSession for the viewer on WebSocket `ws`, on the sender's one HostClipboard."""
    host = _shared.get(display_name)
    if host is None:
        host = _shared[display_name] = HostClipboard(loop, display_name)
        # Left open, the connection is torn down in the wrong order when Python exits, and the sender ends with
        # a segmentation fault instead of a clean stop.
        atexit.register(host.close)

    async def send_text(text):
        try:
            await ws.send_str(text)
        except Exception:   # the viewer has gone
            pass

    session = ClipboardSession(lambda message: asyncio.ensure_future(send_text(json.dumps(message, ensure_ascii=False))),
                               host)
    session.start()
    return session
