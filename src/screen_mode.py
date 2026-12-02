"""The host's screen takes the viewer's size, refresh rate and scale (Hyprland, headless outputs only).

Nobody looks at the host's own screen: Hyprland runs headless and the only display is the viewer's browser window.
So the screen is given that window's mode: its size in device pixels, so the picture is shown pixel for pixel and
not scaled to fit; its display's refresh rate, so no frame is drawn that cannot be shown; and its scale (the page's
devicePixelRatio), so things are as large as in the viewer's other windows.

The page gives these in the WebSocket's URL (`/ws?codecs=hevc,h264&screen=2560x1291&hz=120&scale=1.25`), and the
sender sets the mode before that viewer's capture starts. A page whose window changes reconnects with the new
figures. A mode change ends a running capture (pipewiresrc: format negotiation fails), so sender_ws.SharedCapture
stops the capture first and starts a new one after.

A real monitor is left alone: it has its own modes, and somebody may be looking at it.
"""
import collections
import json
import math
import os
import re
import subprocess
import time
from fractions import Fraction

# refresh 0: as the screen has it now.
Mode = collections.namedtuple("Mode", "width height refresh scale")

MIN_WIDTH, MIN_HEIGHT = 640, 360
MIN_REFRESH = 24
# Scales go in quarters, as desktops offer them: Hyprland takes a scale only if the screen's size in pixels divides
# by it into whole numbers, and with a finer scale the size that does can be far from the window's.
SCALE_STEP = 4
MAX_SCALE = 3
APPLY_SECONDS = 2.0     # how long the compositor is given to show the mode it was asked for


class ScreenError(RuntimeError):
    pass


def parse_limit(text):
    """'3840x2160@120' as (width, height, refresh): the most a viewer is given. ValueError otherwise."""
    found = re.fullmatch(r"(\d{3,5})x(\d{3,5})@(\d{2,3})", text.strip())
    if not found:
        raise ValueError(f"not a mode like 3840x2160@120: {text!r}")
    width, height, refresh = (int(v) for v in found.groups())
    if width < MIN_WIDTH or height < MIN_HEIGHT or refresh < MIN_REFRESH:
        raise ValueError(f"smaller than {MIN_WIDTH}x{MIN_HEIGHT}@{MIN_REFRESH}: {text!r}")
    return width, height, refresh


def size_step(scale):
    """Sizes in pixels that Hyprland keeps `scale` for are multiples of this: the scale's numerator as a fraction
    (5 for 1.25 = 5/4, so that 4 pixels in 5 is a whole number), doubled if odd, because the encoder's picture has
    even sides. With any other size Hyprland picks another scale (1920x950 at 1.5 became 1.67; 0.55.2)."""
    numerator = Fraction(scale).limit_denominator(SCALE_STEP).numerator
    return numerator if numerator % 2 == 0 else numerator * 2


def fit(width, height, refresh, scale, limit):
    """The mode to give the screen for a viewer's window of width x height device pixels on a display of `refresh`
    Hz (0: not known) at `scale`. None if the window is too small to be a screen.

    The size is rounded down to one the scale allows (see size_step), by 21 pixels at the most: the page then shows
    the picture pixel for pixel with that much of the window left over. A window larger than the limit gets a
    screen of its shape within the limit, and the scale goes down with it so that things stay the same size once
    the page has scaled the picture up."""
    max_width, max_height, max_refresh = limit
    if not all(math.isfinite(v) for v in (width, height, refresh, scale)):
        return None
    scale = min(max(scale, 1.0), MAX_SCALE)
    shrink = min(1.0, max_width / max(width, 1), max_height / max(height, 1))
    scale = max(1.0, round(scale * shrink * SCALE_STEP) / SCALE_STEP)
    step = size_step(scale)
    width, height = (int(side * shrink + 1e-6) // step * step for side in (width, height))
    if width < MIN_WIDTH or height < MIN_HEIGHT:
        return None
    refresh = min(max(round(refresh), MIN_REFRESH), max_refresh) if refresh > 0 else 0
    return Mode(width, height, refresh, scale)


def wanted(query, limit):
    """The mode a viewer asks for in its WebSocket URL's query, fitted to the limit; None if it asks for none or
    for nonsense. Only numbers made here reach the compositor's command line."""
    size = re.fullmatch(r"(\d{1,5})x(\d{1,5})", query.get("screen", ""))
    if not size:
        return None
    numbers = []
    for name, default in (("hz", "0"), ("scale", "1")):
        text = query.get(name, default)
        if not re.fullmatch(r"\d{1,4}(\.\d{1,6})?", text):
            return None
        numbers.append(float(text))
    return fit(int(size.group(1)), int(size.group(2)), numbers[0], numbers[1], limit)


class HyprlandScreen:
    """One Hyprland output, through hyprctl: the output named, or the only one, or with several the focused one."""

    def __init__(self, wayland_display="", output="", run=subprocess.run, clock=time.monotonic, sleep=time.sleep):
        self.wayland_display = wayland_display or os.environ.get("WAYLAND_DISPLAY", "")
        self.output = output
        self.run, self.clock, self.sleep = run, clock, sleep
        # What the last change asked for and what the compositor made of it. If it settled on another scale than
        # asked, asking again would end the capture again for nothing.
        self.settled = None

    def hyprctl(self, *args):
        try:
            done = self.run(["hyprctl", *self.instance(), *args], capture_output=True, text=True, timeout=2)
        except (OSError, subprocess.SubprocessError) as error:
            raise ScreenError(f"hyprctl {args[-1]}: {error}") from error
        return done.stdout

    def instance(self):
        """hyprctl has to be told which Hyprland when HYPRLAND_INSTANCE_SIGNATURE is not set, as under systemd: the
        one behind the Wayland display the sender uses."""
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            return []
        try:
            listed = self.run(["hyprctl", "instances", "-j"], capture_output=True, text=True, timeout=2).stdout
            found = [i["instance"] for i in json.loads(listed) if i.get("wl_socket") == self.wayland_display]
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError) as error:
            raise ScreenError(f"hyprctl instances: {error}") from error
        if not found:
            raise ScreenError(f"no Hyprland behind the Wayland display {self.wayland_display!r}")
        return ["--instance", found[0]]

    def monitor(self):
        """The output's state as hyprctl gives it. ScreenError if there is none to set or it is a real monitor."""
        text = self.hyprctl("-j", "monitors")
        try:
            monitors = [m for m in json.loads(text) if not m.get("disabled")]
            if self.output:
                monitors = [m for m in monitors if m["name"] == self.output]
            elif len(monitors) > 1:
                monitors = [m for m in monitors if m.get("focused")]
            if not monitors:
                raise ScreenError(f"no output {self.output or 'in use'}")
            found = monitors[0]
            state = (found["name"], int(found["width"]), int(found["height"]), float(found["refreshRate"]),
                     float(found["scale"]), int(found["x"]), int(found["y"]))
        except (ValueError, TypeError, KeyError) as error:
            raise ScreenError(f"hyprctl monitors: {type(error).__name__}: {error}: {text[:80]!r}") from error
        if not state[0].startswith("HEADLESS-"):
            raise ScreenError(f"{state[0]} is a real monitor, only a headless output takes the viewer's mode")
        return state

    @staticmethod
    def matches(state, mode, refresh):
        _name, width, height, has_refresh, scale, _x, _y = state
        return ((width, height) == (mode.width, mode.height) and abs(has_refresh - refresh) < 0.5
                and abs(scale - mode.scale) < 0.011)   # hyprctl gives the scale to two places

    def change(self, mode):
        """What apply() needs to give the screen this mode, or None if it has it. ScreenError as monitor()."""
        state = self.monitor()
        name, _width, _height, has_refresh, _scale, x, y = state
        refresh = mode.refresh or max(round(has_refresh), MIN_REFRESH)
        spec = f"{name},{mode.width}x{mode.height}@{refresh},{x}x{y},{mode.scale:g}"
        if self.matches(state, mode, refresh) or self.settled == (spec, state[:5]):
            return None
        return spec, mode, refresh

    def apply(self, change):
        """Set the mode and wait until the compositor has it: it answers ok at once, to anything, and changes the
        mode a moment later. Returns the mode as text. ScreenError if the size or refresh rate did not come."""
        spec, mode, refresh = change
        self.hyprctl("keyword", "monitor", spec)
        deadline = self.clock() + APPLY_SECONDS
        while True:
            state = self.monitor()
            if self.matches(state, mode, refresh):
                break
            if self.clock() >= deadline:
                _name, width, height, has_refresh, scale, _x, _y = state
                if (width, height) != (mode.width, mode.height) or abs(has_refresh - refresh) >= 0.5:
                    raise ScreenError(f"asked for {spec}, the screen is {width}x{height}@{has_refresh:g}")
                break   # the compositor chose another scale for this size: the picture is still pixel for pixel
            self.sleep(0.02)
        self.settled = (spec, state[:5])
        return f"{state[0]} {state[1]}x{state[2]}@{state[3]:g} scale {state[4]:g}"
