"""The remote screen's size follows the viewer's window, so the picture is shown pixel for pixel and never scaled.

The page reports the size of its video area in device pixels when it connects and after its window stops changing
size. The sender sets the headless output's mode to that size through Hyprland's IPC socket, keeping the refresh rate,
position and scale. The screen cast follows by itself: xdg-desktop-portal-hyprland renegotiates the same PipeWire
stream with the new size, pipewiresrc pushes new caps, and the converter and each viewer's encoder reconfigure, the
encoder starting with a key frame. pipewiresrc in PipeWire 1.4.x cannot follow a format change unless patched
(patches/pipewire-1.4-gst-renegotiation.patch); renegotiation_supported() says whether this one can.

xdg-desktop-portal-hyprland 1.5.0 does not follow: after a size change it runs out of buffers and stops sending
frames for good, to every cast of that output (tried on Hyprland 0.57.2 and PipeWire 1.6.12 with both pipewiresrc
1.6.12 and the patched 1.4.2). 1.4.1 works because it renegotiates again whenever it runs out of buffers; 1.5.0
dropped that. portal_follows() says whether the portal in use (the running one, else the one its unit starts) is
one that works.

Several viewers: the most recent request wins (a viewer that connects or resizes its window takes the screen). The
person changing a window is the one looking at it; a first-viewer rule would tie the screen to a window that may be
forgotten in a tab elsewhere. The others see the picture unscaled when it fits their window and scaled down when it
does not. When the viewer whose size is in force leaves, the latest request of those still connected applies.

Message from the page:  {"type": "size", "width": 2560, "height": 1440}
Message to each page:   {"type": "screen", "width": 2560, "height": 1440, "yours": true}
"""
import json
import os
import pathlib
import re
import socket
import threading

MIN_SIZE = (320, 240)
MAX_SIZE = (3840, 2160)  # within what H.264 and HEVC encoders and Chrome's decoders all take


def parse_size(text):
    """'2560x1440' -> (2560, 1440)."""
    match = re.fullmatch(r"\s*(\d+)\s*[xX]\s*(\d+)\s*", text or "")
    if not match:
        raise ValueError(f"not a size: {text!r} (expected WIDTHxHEIGHT)")
    return int(match.group(1)), int(match.group(2))


def clamp_size(width, height, smallest=MIN_SIZE, largest=MAX_SIZE):
    """The size to give the output for a window of width x height device pixels: within the limits, and even in both
    directions (4:2:0 video has one colour sample for each 2x2 block). Rounds down, so the picture is never larger
    than the window."""
    width = max(smallest[0], min(largest[0], int(width)))
    height = max(smallest[1], min(largest[1], int(height)))
    return width - width % 2, height - height % 2


class SizePolicy:
    """Which size the screen should have, from the viewers' requests: the most recent one wins."""

    def __init__(self):
        self.requests = {}  # viewer -> (order, (width, height))
        self.order = 0
        self.owner = None   # the viewer whose request is in force

    def request(self, viewer, size):
        """A viewer asks for a size. Returns the size the screen should now have."""
        self.order += 1
        self.requests[viewer] = (self.order, size)
        self.owner = viewer
        return size

    def forget(self, viewer):
        """A viewer left. Returns the size the screen should now have, or None to leave it as it is."""
        self.requests.pop(viewer, None)
        if viewer is not self.owner:
            return None
        self.owner = None
        if not self.requests:
            return None  # nobody is watching: keep the size, the next viewer asks for its own anyway
        self.owner, (_order, size) = max(self.requests.items(), key=lambda item: item[1][0])
        return size


def format_number(value):
    """120.0 -> '120', 59.94 -> '59.94', 1.25 -> '1.25'."""
    return f"{float(value):.3f}".rstrip("0").rstrip(".")


def monitor_commands(monitor, width, height):
    """Hyprland IPC commands that set this monitor's mode to width x height and keep everything else. Hyprland up to
    0.56 takes a monitor rule as a keyword; 0.57 reads its config as Lua and has no keywords, only eval. Both are
    returned, keyword first: the caller sends the first and falls back to the second if it is refused."""
    name = monitor["name"]
    rate = format_number(monitor.get("refreshRate") or 60)
    position = f"{int(monitor.get('x', 0))}x{int(monitor.get('y', 0))}"
    scale = format_number(monitor.get("scale") or 1)
    mode = f"{width}x{height}@{rate}"
    keyword = f"keyword monitor {name},{mode},{position},{scale}"
    lua = (f'eval hl.monitor({{output = "{name}", mode = "{mode}", position = "{position}", '
           f'scale = "{scale}"}})')
    return [keyword, lua]


def renegotiation_supported(version):
    """Whether pipewiresrc of this version follows a format change mid-stream. Fixed upstream in 1.5.81 (commit
    3c62d29a); our patched 1.4 build says '-heliostat' in its version."""
    if not version:
        return False
    if version.endswith("-heliostat"):
        return True
    numbers = [int(part) for part in re.findall(r"\d+", version)[:3]] + [0, 0, 0]
    return tuple(numbers[:3]) >= (1, 5, 81)


class HyprlandOutputs:
    """Hyprland's IPC socket, for the outputs' modes. Looked up on every call: a restarted Hyprland has a new one."""

    def __init__(self, display_name=None, runtime=None):
        self.display_name = display_name or os.environ.get("WAYLAND_DISPLAY", "")
        self.runtime = pathlib.Path(runtime or os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())) / "hypr"

    def socket_path(self):
        """The socket of the live Hyprland on our Wayland display (one whose hyprland.lock names it)."""
        try:
            folders = list(self.runtime.iterdir())
        except OSError:
            return None
        for folder in folders:
            try:
                pid, display = (folder / "hyprland.lock").read_text().split()[:2]
                os.kill(int(pid), 0)
            except (OSError, ValueError):
                continue
            if display == self.display_name and (folder / ".socket.sock").exists():
                return str(folder / ".socket.sock")
        return None

    def ask(self, command, timeout=2.0):
        path = self.socket_path()
        if path is None:
            raise OSError(f"no Hyprland on Wayland display {self.display_name!r}")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path)
            s.sendall(command.encode())
            reply = b""
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                reply += chunk
        return reply.decode(errors="replace").strip()

    def monitors(self):
        return json.loads(self.ask("j/monitors"))

    def set_mode(self, monitor, width, height):
        """Returns the command Hyprland accepted. Raises if it accepted none."""
        replies = []
        for command in monitor_commands(monitor, width, height):
            reply = self.ask(command)
            if reply == "ok":
                return command
            replies.append(reply)
        raise RuntimeError(f"Hyprland refused the mode {width}x{height}: {replies}")


class Resizer:
    """Sets the output's size from the viewers' requests. Thread-safe; calls are quick (one IPC round trip)."""

    def __init__(self, outputs, output_name=None, smallest=MIN_SIZE, largest=MAX_SIZE, log=print):
        self.outputs = outputs
        self.output_name = output_name
        self.smallest, self.largest = smallest, largest
        self.log = log
        self.policy = SizePolicy()
        self.lock = threading.Lock()
        self.listeners = {}   # viewer -> callback(message), for the "screen" messages
        self.size = None      # what we last set
        self.changes = 0

    def monitor(self):
        monitors = self.outputs.monitors()
        if self.output_name:
            for monitor in monitors:
                if monitor["name"] == self.output_name:
                    return monitor
            raise RuntimeError(f"no output {self.output_name} in {[m['name'] for m in monitors]}")
        if not monitors:
            raise RuntimeError("Hyprland has no output")
        return min(monitors, key=lambda m: m.get("id", 0))  # the portal's picker shares the first screen

    def add(self, viewer, send):
        with self.lock:
            self.listeners[viewer] = send

    def request(self, viewer, width, height):
        with self.lock:
            # The request runs in an executor: its viewer may have left meanwhile. Taken in then, a viewer that is
            # gone became the owner for good, and the screen could later go back to its size.
            if viewer not in self.listeners:
                return
            size = self.policy.request(viewer, clamp_size(width, height, self.smallest, self.largest))
            self._apply(size)

    def reapply(self):
        """Set the size in force again: a restarted Hyprland starts at its configured size."""
        with self.lock:
            if self.size and self.policy.owner is not None:
                self._apply(self.size)

    def forget(self, viewer):
        with self.lock:
            self.listeners.pop(viewer, None)
            size = self.policy.forget(viewer)
            if size:
                self._apply(size)

    def _apply(self, size):
        try:
            monitor = self.monitor()
            if (monitor["width"], monitor["height"]) != size:
                command = self.outputs.set_mode(monitor, *size)
                self.changes += 1
                self.log(f"resize: {monitor['name']} {monitor['width']}x{monitor['height']} -> "
                         f"{size[0]}x{size[1]} ({command.split()[0]})")
            self.size = size
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            self.log(f"resize: could not set {size[0]}x{size[1]}: {error}")
            return
        for viewer, send in self.listeners.items():
            try:
                send({"type": "screen", "width": size[0], "height": size[1], "yours": viewer is self.policy.owner})
            except Exception:  # a viewer on its way out
                pass


def pipewiresrc_version():
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)  # does nothing when the sender has already started GStreamer
    plugin = Gst.Registry.get().find_plugin("pipewire")
    return plugin.get_version() if plugin else None


PORTAL_NAME = "xdg-desktop-portal-hyprland"
PORTAL_PATHS = (f"/usr/libexec/{PORTAL_NAME}", f"/usr/lib/{PORTAL_NAME}")


def running_portals(proc="/proc"):
    """Executables of this user's running xdg-desktop-portal-hyprland processes, as /proc/<pid>/exe paths (which
    still run when the file on disk was replaced)."""
    found = []
    uid = os.getuid()
    try:
        entries = os.listdir(proc)
    except OSError:
        return found
    for pid in entries:
        if not pid.isdigit():
            continue
        try:
            if os.stat(f"{proc}/{pid}").st_uid != uid:
                continue
            with open(f"{proc}/{pid}/comm") as f:
                comm = f.read().strip()
        except OSError:
            continue
        if PORTAL_NAME.startswith(comm):   # comm is cut to 15 characters: "xdg-desktop-por"
            try:
                if os.path.basename(os.readlink(f"{proc}/{pid}/exe")).split(" ")[0] == PORTAL_NAME:
                    found.append(f"{proc}/{pid}/exe")
            except OSError:
                continue
    return found


def unit_portal(show=None):
    """The executable the user's portal unit starts, drop-ins included (on 480 hypr-057.conf points it at
    /opt/hypr-057), or None."""
    import subprocess
    if show is None:
        try:
            show = subprocess.run(["systemctl", "--user", "show", "-p", "ExecStart", f"{PORTAL_NAME}.service"],
                                  capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return None
    match = re.search(r"path=(\S+)", show)
    return match.group(1) if match else None


def portal_candidates():
    """Where to ask for the portal's version, best first: the one running, the one its unit starts, the one a
    distribution installs. Debian's 1.4.1 stays in /usr/libexec when a newer one is built elsewhere and run instead,
    so the installed copy alone says nothing about the one in use."""
    seen = []
    for path in [*running_portals(), unit_portal(), *PORTAL_PATHS]:
        if path and path not in seen:
            seen.append(path)
    return seen


def portal_version():
    """xdg-desktop-portal-hyprland's version, such as '1.4.1', or None when it is not found."""
    import subprocess
    for path in portal_candidates():
        try:
            out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        match = re.search(r"v?(\d+(?:\.\d+)+)", out)
        if match:
            return match.group(1)
    return None


def portal_follows(version):
    """Whether this portal keeps a cast going through a size change: 1.4.x does, 1.5.0 stalls (module notes).
    An unknown version counts as one that does not: a wrong yes freezes every cast of the output for good, a wrong
    no only keeps the screen at its size (--resize on still forces it)."""
    if not version:
        return False
    numbers = tuple(int(n) for n in version.split(".")[:3])
    return numbers < (1, 5, 0)


def make_resizer(args, log=print):
    """The sender's Resizer, or None when the screen should keep its size (--resize, the capture, pipewiresrc)."""
    def say(text):
        log(text, flush=True)

    if args.resize == "off":
        return None
    if args.capture != "portal":
        say("resize: off (only for Hyprland, through the portal capture)")
        return None
    version = pipewiresrc_version()
    if not renegotiation_supported(version):
        why = (f"pipewiresrc {version} cannot follow a size change of the screen cast; build the patched plugin with "
               "trial/deploy/pipewire-gst/build.sh")
        if args.resize == "auto":
            say(f"resize: off: {why}")
            return None
        say(f"resize: on, but {why}: every size change ends the cast and opens a new one")
    portal = portal_version()
    if not portal_follows(portal):
        why = (f"xdg-desktop-portal-hyprland {portal} stops sending frames after a size change of the screen")
        if args.resize == "auto":
            say(f"resize: off: {why}")
            return None
        say(f"resize: on, but {why}: the picture will freeze at the first change")
    resizer = Resizer(HyprlandOutputs(args.wayland_display or None), args.resize_output or None,
                      parse_size(args.resize_min), parse_size(args.resize_max), log=say)
    say(f"resize: on (pipewiresrc {version}), screen between {args.resize_min} and {args.resize_max}")
    return resizer
