"""Local cursor, host side: tell the page what the pointer looks like, so the browser draws it with no network delay.

The screen is captured with the cursor left out (the portal's "hidden" cursor mode); this module supplies what the
page then needs: the cursor's picture and hotspot each time it changes, and, on request, where the pointer is.

How the picture is found on Hyprland, where no interface hands it over (the portal has no cursor metadata, and the
cursor session of ext_image_copy_capture delivers a blank picture on Hyprland 0.55 to 0.57):

1. A cursor session (ext_image_copy_capture_cursor_session_v1) reports that the cursor changed. Should a compositor
   deliver a real picture there, it is used as it is.
2. Otherwise two small screenshots are taken around the pointer in the same compositor frame (wlr-screencopy), one
   with the cursor painted on and one without. Where they differ is the cursor.
3. The pair is checked against the cursor theme's pictures (XCursor files). A theme picture that explains every
   pixel of the difference is used, so the page gets the exact picture with its transparency. A cursor that is in
   no theme (an app's own) is cut out of the difference: right in shape, but its soft edge keeps the colour that
   was behind it and any pixel that had the colour of its background is missing. Hyprland paints an app's own
   cursor into a screenshot only once the pointer has moved after the change, so such a cursor reaches the page at
   the pointer's next move.

Messages for the page (JSON, sent over the WebSocket):
    {"type": "cursor", "id": 3, "w": 24, "h": 24, "hx": 3, "hy": 1, "png": "<base64>"}   a picture, sent once
    {"type": "cursor", "id": 3}                                                        that picture again
    {"type": "cursor", "id": 0}                                                        hidden
    {"type": "cursorpos", "x": 960, "y": 540, "ax": 12.0, "ay": -3.0}                  position (asked for with
        {"type": "cursorwatch", "on": true}); ax, ay: the relative motion applied so far, so the page can add
        what it has sent since

Needs a cursor plane on the output: on a headless output without one, Hyprland paints the cursor into every frame
and nothing can leave it out (patches/aquamarine-headless-cursor-plane.patch gives the headless output one).
Assumes one output at 0,0 with scale 1.
"""
import base64
import hashlib
import mmap
import os
import pathlib
import select
import socket
import struct
import subprocess
import sys
import threading
import time
import zlib

HERE = pathlib.Path(__file__).parent
PROTOCOLS = HERE / "protocols"
GENERATED = HERE / "wlproto"

REGION = 160                # side of the screenshots taken around the pointer, pixels
MAX_CURSOR = 128            # a difference larger than this is the screen changing, not a cursor
MIN_INTERVAL = 0.04         # seconds between looks, so an animated cursor cannot keep the compositor busy
RETRY_AFTER = 0.08          # look again this long after a look during which the pointer moved
MAX_RETRIES = 8
POSITION_INTERVAL = 0.008   # seconds between position readings while the page wants them
TOLERANCE = 3               # per colour channel, when comparing with a theme picture (the GPU rounds)

SHM_ARGB8888, SHM_XRGB8888 = 0, 1
SHM_XBGR8888, SHM_ABGR8888 = 0x34324258, 0x34324241


# Pictures

def png(rgba, width, height):
    """A PNG file from straight-alpha RGBA bytes."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\0" + rgba[y * width * 4:(y + 1) * width * 4] for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def straight_rgba(bgra):
    """Premultiplied BGRA (as Wayland and XCursor store pictures) to straight-alpha RGBA (as PNG stores them)."""
    out = bytearray(len(bgra))
    for i in range(0, len(bgra), 4):
        a = bgra[i + 3]
        if a == 0:
            continue
        if a == 255:
            out[i], out[i + 1], out[i + 2] = bgra[i + 2], bgra[i + 1], bgra[i]
        else:
            out[i] = min(255, (bgra[i + 2] * 255 + a // 2) // a)
            out[i + 1] = min(255, (bgra[i + 1] * 255 + a // 2) // a)
            out[i + 2] = min(255, (bgra[i] * 255 + a // 2) // a)
        out[i + 3] = a
    return bytes(out)


def difference_box(with_cursor, without, width, height, stride):
    """The box (x0, y0, x1, y1), end exclusive, around the pixels that differ between two BGRX pictures, or None."""
    x0, y0, x1, y1 = width, height, 0, 0
    for y in range(height):
        row = y * stride
        a, b = with_cursor[row:row + width * 4], without[row:row + width * 4]
        if a == b:
            continue
        first = next(x for x in range(width) if a[x * 4:x * 4 + 3] != b[x * 4:x * 4 + 3])
        last = next(x for x in range(width - 1, -1, -1) if a[x * 4:x * 4 + 3] != b[x * 4:x * 4 + 3])
        x0, x1 = min(x0, first), max(x1, last + 1)
        y0, y1 = min(y0, y), y + 1
    return (x0, y0, x1, y1) if x1 > x0 else None


def cut_out(with_cursor, without, stride, box):
    """The cursor as straight-alpha RGBA, cut out of a screenshot pair: opaque where the two differ."""
    x0, y0, x1, y1 = box
    out = bytearray((x1 - x0) * (y1 - y0) * 4)
    at = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            i = y * stride + x * 4
            if with_cursor[i:i + 3] != without[i:i + 3]:
                out[at], out[at + 1], out[at + 2], out[at + 3] = with_cursor[i + 2], with_cursor[i + 1], with_cursor[i], 255
            at += 4
    return bytes(out)


# Cursor themes

class ThemeCursor:
    """One picture from a cursor theme: premultiplied BGRA, as XCursor files hold it."""

    def __init__(self, name, width, height, hx, hy, bgra):
        self.name, self.width, self.height, self.hx, self.hy, self.bgra = name, width, height, hx, hy, bgra
        self.box = None     # around the pixels that are not fully transparent
        for y in range(height):
            for x in range(width):
                if bgra[(y * width + x) * 4 + 3]:
                    b = self.box or (x, y, x + 1, y + 1)
                    self.box = (min(b[0], x), min(b[1], y), max(b[2], x + 1), max(b[3], y + 1))

    def explains(self, with_cursor, without, width, height, stride, left, top, tolerance=TOLERANCE):
        """True if painting this picture over `without` with its corner at left, top gives `with_cursor`."""
        bgra = self.bgra
        for cy in range(self.height):
            y = top + cy
            for cx in range(self.width):
                x = left + cx
                at = (cy * self.width + cx) * 4
                alpha = bgra[at + 3]
                if not (0 <= x < width and 0 <= y < height):
                    continue
                i = y * stride + x * 4
                for c in range(3):
                    want = bgra[at + c] + (without[i + c] * (255 - alpha) + 127) // 255
                    if abs(with_cursor[i + c] - want) > tolerance:
                        return False
        return True


def read_xcursor(data):
    """The pictures in one XCursor file: (nominal size, width, height, hotspot x, hotspot y, delay ms, BGRA)."""
    if data[:4] != b"Xcur":
        return []
    count = struct.unpack_from("<I", data, 12)[0]
    images = []
    for n in range(count):
        kind, _subtype, position = struct.unpack_from("<III", data, 16 + n * 12)
        if kind != 0xFFFD0002:
            continue
        _header, _kind, nominal, _version, width, height, hx, hy, delay = struct.unpack_from("<IIIIIIIII", data, position)
        if not (0 < width <= 512 and 0 < height <= 512):
            continue
        pixels = data[position + 36:position + 36 + width * height * 4]
        if len(pixels) == width * height * 4:
            images.append((nominal, width, height, hx, hy, delay, pixels))
    return images


def theme_folders(theme, bases=None):
    """The cursor folders of a theme and the themes it inherits from, nearest first."""
    if bases is None:
        home = pathlib.Path.home()
        bases = [home / ".icons", home / ".local/share/icons", pathlib.Path("/usr/share/icons"),
                 pathlib.Path("/usr/share/pixmaps")]
    folders, todo, seen = [], [theme], set()
    while todo:
        name = todo.pop(0)
        if name in seen:
            continue
        seen.add(name)
        for base in bases:
            folder = pathlib.Path(base) / name
            if (folder / "cursors").is_dir():
                folders.append(folder / "cursors")
            for index in ("cursor.theme", "index.theme"):
                try:
                    text = (folder / index).read_text(errors="replace")
                except OSError:
                    continue
                for line in text.splitlines():
                    if line.strip().startswith("Inherits"):
                        todo.extend(part.strip() for part in line.split("=", 1)[1].replace(";", ",").split(",")
                                    if part.strip())
    return folders


def load_theme(theme=None, size=None, bases=None):
    """Every distinct picture of a cursor theme at one size, each frame of an animated cursor included."""
    theme = theme or os.environ.get("XCURSOR_THEME") or "default"
    size = size or int(os.environ.get("XCURSOR_SIZE") or 24)
    cursors, seen_files, seen_pictures = [], set(), set()
    for folder in theme_folders(theme, bases):
        for path in sorted(folder.iterdir()):
            try:
                real = path.resolve()
                if real in seen_files or not real.is_file():
                    continue
                seen_files.add(real)
                images = read_xcursor(real.read_bytes())
            except OSError:
                continue
            if not images:
                continue
            nearest = min(abs(image[0] - size) for image in images)
            for nominal, width, height, hx, hy, _delay, pixels in images:
                key = (width, height, hx, hy, pixels)
                if abs(nominal - size) == nearest and key not in seen_pictures:
                    seen_pictures.add(key)
                    cursors.append(ThemeCursor(path.name, width, height, hx, hy, pixels))
    return cursors


def find_cursor(with_cursor, without, width, height, stride, pointer, theme, slack=0, largest=MAX_CURSOR):
    """What a screenshot pair shows. `pointer` is where the pointer was in the pictures; `slack` is how many
    pixels that may be off (the pointer was moving). Returns None when the pictures do not differ (no cursor), else
    {"w", "h", "hx", "hy", "rgba", "exact"}, or "busy" when the difference is too large to be a cursor."""
    box = difference_box(with_cursor, without, width, height, stride)
    if box is None:
        return None
    x0, y0, x1, y1 = box
    if x1 - x0 > largest or y1 - y0 > largest:
        return "busy"
    px, py = pointer
    for cursor in theme:
        if cursor.box is None:
            continue
        bx0, by0, bx1, by1 = cursor.box
        if bx1 - bx0 < x1 - x0 or by1 - by0 < y1 - y0:
            continue        # the difference is larger than this picture
        offsets = sorted(((dx, dy) for dx in range(-slack, slack + 1) for dy in range(-slack, slack + 1)),
                         key=lambda d: abs(d[0]) + abs(d[1]))
        for dx, dy in offsets:
            left, top = px - cursor.hx + dx, py - cursor.hy + dy
            if left + bx0 > x0 or top + by0 > y0 or left + bx1 < x1 or top + by1 < y1:
                continue    # the difference does not lie inside this picture's visible part
            if cursor.explains(with_cursor, without, width, height, stride, left, top):
                return {"w": cursor.width, "h": cursor.height, "hx": cursor.hx, "hy": cursor.hy,
                        "rgba": straight_rgba(cursor.bgra), "exact": True, "name": cursor.name, "picture": cursor}
    return {"w": x1 - x0, "h": y1 - y0, "hx": px - x0, "hy": py - y0,
            "rgba": cut_out(with_cursor, without, stride, box), "exact": False, "name": ""}


# The page keeps at most this many pictures and then forgets them all (cursor.js, SHAPES_KEPT); the host forgets
# what it sent at the same point, so a picture the page dropped is sent again rather than named by number only.
SHAPES_KEPT = 300


class Shapes:
    """Numbers each distinct cursor picture and builds the messages for one page: a picture goes once, after that
    only its number."""

    def __init__(self):
        self.ids = {}
        self.sent = set()
        self.current = None

    def message(self, shape):
        """The message for this shape (None: hidden), or None when the page already shows it."""
        if shape is None:
            number = 0
        else:
            key = hashlib.sha1(struct.pack("<4i", shape["w"], shape["h"], shape["hx"], shape["hy"])
                               + shape["rgba"]).digest()
            number = self.ids.setdefault(key, len(self.ids) + 1)
        if number == self.current:
            return None
        self.current = number
        message = {"type": "cursor", "id": number}
        if number and number not in self.sent:
            if len(self.sent) > SHAPES_KEPT:
                self.sent.clear()
            self.sent.add(number)
            message.update(w=shape["w"], h=shape["h"], hx=shape["hx"], hy=shape["hy"], exact=shape["exact"],
                           png=base64.b64encode(png(shape["rgba"], shape["w"], shape["h"])).decode())
        return message


# Hyprland's own socket, for the pointer's position: the cursor session reports it only when the screen is redrawn.

class HyprlandIpc:
    def __init__(self, display_name):
        self.path = None
        runtime = pathlib.Path(os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())) / "hypr"
        name = display_name or os.environ.get("WAYLAND_DISPLAY", "")
        try:
            for folder in runtime.iterdir():
                try:
                    pid, display = (folder / "hyprland.lock").read_text().split()[:2]
                    os.kill(int(pid), 0)
                except (OSError, ValueError):
                    continue
                if display == name and (folder / ".socket.sock").exists():
                    self.path = str(folder / ".socket.sock")
        except OSError:
            pass

    def cursor_position(self):
        if not self.path:
            return None
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.2)
                s.connect(self.path)
                s.sendall(b"cursorpos")
                x, y = s.recv(64).decode().split(",")
                return int(x), int(y)
        except (OSError, ValueError):
            return None


# The watcher

def generate_bindings():
    """Generate pywayland bindings for the capture protocols, once."""
    if (GENERATED / "wlr_screencopy_unstable_v1").is_dir() and (GENERATED / "ext_image_copy_capture_v1").is_dir():
        return
    subprocess.run([sys.executable, "-m", "pywayland.scanner", "-o", str(GENERATED), "-i",
                    "/usr/share/wayland/wayland.xml",
                    str(PROTOCOLS / "ext-foreign-toplevel-list-v1.xml"),
                    str(PROTOCOLS / "ext-image-capture-source-v1.xml"),
                    str(PROTOCOLS / "ext-image-copy-capture-v1.xml"),
                    str(PROTOCOLS / "wlr-screencopy-unstable-v1.xml")], check=True)


class _Buffer:
    """A shared-memory picture the compositor can copy into."""

    def __init__(self, shm, width, height, stride, fmt):
        self.width, self.height, self.stride, self.format = width, height, stride, fmt
        size = stride * height
        fd = os.memfd_create("heliostat-cursor", os.MFD_CLOEXEC)
        os.ftruncate(fd, size)
        self.map = mmap.mmap(fd, size)
        pool = shm.create_pool(fd, size)
        self.buffer = pool.create_buffer(0, width, height, stride, fmt)
        pool.destroy()
        os.close(fd)

    def bgrx(self, flip):
        """The picture's bytes as BGRX rows, top row first."""
        data = bytearray(self.map[:self.stride * self.height])
        if self.format in (SHM_XBGR8888, SHM_ABGR8888):
            data[0::4], data[2::4] = data[2::4], data[0::4]
        if flip:
            rows = [data[y * self.stride:(y + 1) * self.stride] for y in range(self.height - 1, -1, -1)]
            data = bytearray(b"".join(rows))
        return bytes(data)


class CursorWatcher:
    """Watches the compositor's cursor on its own thread and hands messages for the page to `send`."""

    def __init__(self, display_name, send, width=1920, height=1080, theme=None, log=print):
        self.display_name = display_name or None
        self.send = send
        self.width, self.height = width, height
        self.theme_name = theme
        self.log = log
        self.shapes = Shapes()
        self.thread = None
        self.running = False
        self.want_positions = False
        self.applied = [0.0, 0.0]       # relative motion applied so far (moved())
        self.stats = {"looks": 0, "exact": 0, "cutOut": 0, "hidden": 0, "busy": 0, "lastLookMs": None}

    # Called from the sender's thread

    def start(self):
        generate_bindings()
        self.running = True
        self.thread = threading.Thread(target=self._run, name="cursor", daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread:
            self.thread.join(timeout=2)
            self.thread = None

    def watch_position(self, on):
        self.want_positions = bool(on)

    def moved(self, dx, dy):
        self.applied = [self.applied[0] + dx, self.applied[1] + dy]

    # The watcher's thread

    def _run(self):
        try:
            self._connect()
            self._loop()
        except Exception as error:  # the stream works without it: the page keeps its own arrow
            self.log(f"cursor: stopped: {error!r}", flush=True)
        finally:
            try:
                self.display.disconnect()
            except Exception:
                pass

    def _connect(self):
        sys.path.insert(0, str(HERE))
        from pywayland.client import Display
        from wlproto.ext_image_capture_source_v1 import ExtOutputImageCaptureSourceManagerV1
        from wlproto.ext_image_copy_capture_v1 import ExtImageCopyCaptureManagerV1
        from wlproto.wayland import WlOutput, WlSeat, WlShm
        from wlproto.wlr_screencopy_unstable_v1 import ZwlrScreencopyManagerV1

        self.display = Display(self.display_name)
        self.display.connect()
        found = {}

        def on_global(_registry, name, interface, version):
            found.setdefault(interface, (name, version))

        registry = self.display.get_registry()
        registry.dispatcher["global"] = on_global
        self.display.roundtrip()
        for needed in ("wl_shm", "wl_output", "zwlr_screencopy_manager_v1"):
            if needed not in found:
                raise RuntimeError(f"compositor does not offer {needed}")

        def bind(interface, cls, want):
            name, version = found[interface]
            return registry.bind(name, cls, min(version, want))

        self.shm = bind("wl_shm", WlShm, 1)
        self.output = bind("wl_output", WlOutput, 1)
        self.screencopy = bind("zwlr_screencopy_manager_v1", ZwlrScreencopyManagerV1, 3)
        self.screencopy_version = min(found["zwlr_screencopy_manager_v1"][1], 3)
        self.ipc = HyprlandIpc(self.display_name)
        self.theme = load_theme(self.theme_name)
        self.position = (self.width // 2, self.height // 2)
        self.hotspot = (0, 0)
        self.session = None
        self.session_buffer = None
        self.session_size = None
        self.session_frame = None
        if ("ext_image_copy_capture_manager_v1" in found and "ext_output_image_capture_source_manager_v1" in found
                and "wl_seat" in found):
            seat = bind("wl_seat", WlSeat, 1)
            source = bind("ext_output_image_capture_source_manager_v1", ExtOutputImageCaptureSourceManagerV1,
                          1).create_source(self.output)
            manager = bind("ext_image_copy_capture_manager_v1", ExtImageCopyCaptureManagerV1, 1)
            self.cursor_session = manager.create_pointer_cursor_session(source, seat.get_pointer())
            self.cursor_session.dispatcher["position"] = self._on_session_position
            self.cursor_session.dispatcher["hotspot"] = self._on_session_hotspot
            self.session = self.cursor_session.get_capture_session()
            self.session.dispatcher["buffer_size"] = self._on_session_size
            self.session.dispatcher["done"] = self._on_session_done
        self.log(f"cursor: watching ({len(self.theme)} theme pictures, change events "
                 f"{'on' if self.session else 'off'}, position from {'Hyprland' if self.ipc.path else 'the session'})",
                 flush=True)

    def _pointer(self):
        return self.ipc.cursor_position() or self.position

    def _loop(self):
        self.dirty = True
        self.pair = None            # the screenshot pair in flight
        self.buffers = {}
        self.next_look = 0.0
        self.retries = 0
        self.changed_at = time.monotonic()
        self.may_recheck = True     # one more look is allowed after the pointer next moves
        self.recheck_from = None    # where the pointer was when that look was asked for
        last_sent_position = None
        last_poll = 0.0
        next_position = 0.0
        while self.running:
            now = time.monotonic()
            if not self.session and not self.pair and now - last_poll > 0.25:
                last_poll = now     # no change events: look four times a second
                self.dirty = True
            if self.recheck_from is not None and not self.dirty and not self.pair and self._pointer() != self.recheck_from:
                self.recheck_from = None
                self.dirty = True
                self.changed_at = now
                self.retries = 0
            if self.dirty and not self.pair and now >= self.next_look:
                self._look()
            if self.want_positions and now >= next_position:
                next_position = now + POSITION_INTERVAL
                position = self._pointer()
                state = (position, tuple(self.applied))
                if state != last_sent_position:
                    last_sent_position = state
                    self.send({"type": "cursorpos", "x": position[0], "y": position[1],
                               "ax": self.applied[0], "ay": self.applied[1]})
            self.display.flush()
            wait = POSITION_INTERVAL if self.want_positions else (0.02 if self.dirty or self.pair else 0.25)
            readable, _, _ = select.select([self.display.get_fd()], [], [], wait)
            if readable:
                self.display.dispatch(block=True)
            if self.pair and time.monotonic() - self.pair["started"] > 1.0:
                self._end_pair()    # the compositor never answered
                self.dirty = True

    # Change events and, on a compositor that delivers one, the picture itself

    def _on_session_position(self, _session, x, y):
        self.position = (x, y)

    def _on_session_hotspot(self, _session, x, y):
        self.hotspot = (x, y)
        self._changed()

    def _on_session_size(self, _session, width, height):
        self.session_size = (width, height)

    def _on_session_done(self, _session):
        width, height = self.session_size or (0, 0)
        if not (width and height):
            return
        if not self.session_buffer or (self.session_buffer.width, self.session_buffer.height) != (width, height):
            self.session_buffer = _Buffer(self.shm, width, height, width * 4, SHM_ARGB8888)
        self._changed()
        if self.session_frame is None:
            self._next_session_frame()

    def _next_session_frame(self):
        frame = self.session.create_frame()
        self.session_frame = frame
        frame.dispatcher["ready"] = self._on_session_ready
        frame.dispatcher["failed"] = self._on_session_failed
        frame.attach_buffer(self.session_buffer.buffer)
        frame.damage_buffer(0, 0, self.session_buffer.width, self.session_buffer.height)
        frame.capture()

    def _on_session_ready(self, frame):
        frame.destroy()
        self.session_frame = None
        self._changed()
        self._next_session_frame()  # answered when the cursor next changes

    def _on_session_failed(self, frame, _reason):
        frame.destroy()             # the cursor's size changed: a new size and "done" follow
        self.session_frame = None
        self._changed()

    def _changed(self):
        if not self.dirty:
            self.changed_at = time.monotonic()
        self.dirty = True
        self.retries = 0
        self.may_recheck = True

    # Screenshot pairs

    def _look(self):
        self.dirty = False
        self.stats["looks"] += 1
        picture = self._session_picture()
        if picture:
            self._publish(picture)
            return
        px, py = self._pointer()
        size = min(REGION, self.width, self.height)
        left = min(max(px - size // 2, 0), self.width - size)
        top = min(max(py - size // 2, 0), self.height - size)
        self.pair = {"started": time.monotonic(), "pointer": (px, py), "origin": (left, top), "frames": [],
                     "ready": 0, "failed": False}
        for overlay in (1, 0):
            frame = self.screencopy.capture_output_region(overlay, self.output, left, top, size, size)
            entry = {"frame": frame, "buffer": None, "flip": False, "index": overlay}
            self.pair["frames"].append(entry)
            frame.dispatcher["buffer"] = lambda f, fmt, w, h, stride, e=entry: self._on_frame_buffer(e, fmt, w, h, stride)
            frame.dispatcher["buffer_done"] = lambda f, e=entry: self._copy(e)
            frame.dispatcher["flags"] = lambda f, flags, e=entry: e.__setitem__("flip", bool(flags & 1))
            frame.dispatcher["ready"] = lambda f, hi, lo, nsec: self._on_frame_ready()
            frame.dispatcher["failed"] = lambda f: self._on_frame_failed()

    def _session_picture(self):
        """The cursor session's own picture, if the compositor fills it in (Hyprland up to 0.57 leaves it blank)."""
        b = self.session_buffer
        if not b:
            return None
        bgra = bytes(b.map[:b.stride * b.height])
        if not any(bgra[3::4]):
            return None
        return {"w": b.width, "h": b.height, "hx": self.hotspot[0], "hy": self.hotspot[1],
                "rgba": straight_rgba(bgra), "exact": True, "name": "session"}

    def _on_frame_buffer(self, entry, fmt, width, height, stride):
        if fmt not in (SHM_ARGB8888, SHM_XRGB8888, SHM_XBGR8888, SHM_ABGR8888):
            return
        key = (entry["index"], fmt, width, height, stride)   # the two pictures of a pair need a buffer each
        if key not in self.buffers:
            self.buffers[key] = _Buffer(self.shm, width, height, stride, fmt)
        entry["buffer"] = self.buffers[key]
        if self.screencopy_version < 3:
            self._copy(entry)

    def _copy(self, entry):
        if entry["buffer"] is None:
            self._on_frame_failed()
        elif not entry.get("copied"):
            entry["copied"] = True
            entry["frame"].copy(entry["buffer"].buffer)

    def _on_frame_ready(self):
        if not self.pair:
            return
        self.pair["ready"] += 1
        if self.pair["ready"] == 2:
            self._finish_pair()

    def _on_frame_failed(self):
        if self.pair:
            self._end_pair()
            self.dirty = True
            self.next_look = time.monotonic() + RETRY_AFTER

    def _end_pair(self):
        for entry in self.pair["frames"]:
            entry["frame"].destroy()
        self.pair = None

    def _finish_pair(self):
        pair = self.pair
        with_entry, without_entry = pair["frames"]
        a, b = with_entry["buffer"], without_entry["buffer"]
        with_cursor, without = a.bgrx(with_entry["flip"]), b.bgrx(without_entry["flip"])
        self._end_pair()
        after = self._pointer()
        before = pair["pointer"]
        moved = max(abs(after[0] - before[0]), abs(after[1] - before[1]))
        pointer = (after[0] - pair["origin"][0], after[1] - pair["origin"][1])
        found = find_cursor(with_cursor, without, a.width, a.height, a.stride, pointer, self.theme, min(moved, 8))
        self.next_look = time.monotonic() + MIN_INTERVAL
        if found == "busy" or (moved and not (found and found["exact"])):
            # The screen changed between the two pictures, or the pointer moved and no theme picture pins the
            # hotspot down: look again. A cut-out taken while moving is still shown meanwhile.
            self.stats["busy"] += found == "busy"
            self.retries += 1
            if self.retries <= MAX_RETRIES:
                self.dirty = True
                self.next_look = time.monotonic() + RETRY_AFTER
            if found == "busy":
                return
        if found and found["exact"]:
            # Start the next search at this picture: an animated cursor's next frame follows it in the list.
            at = self.theme.index(found["picture"])
            self.theme = self.theme[at:] + self.theme[:at]
        if self.may_recheck and self.session and not (found and found["exact"]):
            # Hyprland 0.55.2 sizes the cursor it paints into a screenshot only when the pointer moves. Until
            # then a cursor an app has just set as its own picture is missing, or drawn at the last one's size.
            # So after a change that gave no cursor or no theme picture, look once more when the pointer moves.
            self.recheck_from = after
        self.may_recheck = False
        self._publish(found)

    def _publish(self, found):
        self.stats["exact" if found and found["exact"] else "cutOut" if found else "hidden"] += 1
        message = self.shapes.message(found)
        if message:
            message["ms"] = round((time.monotonic() - self.changed_at) * 1000, 1)
            self.stats["lastLookMs"] = message["ms"]
            self.send(message)


if __name__ == "__main__":
    # Print the cursor messages for a few seconds: python3 cursor.py [wayland display] [seconds]
    def show(message):
        print({k: (v if k != "png" else f"<{len(v)} chars>") for k, v in message.items()}, flush=True)

    watcher = CursorWatcher(sys.argv[1] if len(sys.argv) > 1 else None, show)
    watcher.start()
    watcher.watch_position(os.environ.get("POSITIONS") == "1")
    time.sleep(float(sys.argv[2]) if len(sys.argv) > 2 else 10)
    watcher.stop()
    print(watcher.stats)
