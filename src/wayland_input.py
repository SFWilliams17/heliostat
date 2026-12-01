"""Inject mouse and keyboard input into a wlroots-style compositor (Hyprland) as a Wayland client.

Uses zwlr_virtual_pointer_manager_v1 (v2) and zwp_virtual_keyboard_manager_v1, which Hyprland offers. The Python
bindings for those two protocols are generated once with pywayland's scanner (see `generate_bindings`) into
`wlproto/` beside this file.

Key codes are Linux evdev codes (KEY_A = 30). Pointer positions are in screen pixels of the captured output.
"""
import math
import mmap
import os
import pathlib
import subprocess
import sys
import time

from xkbcommon import xkb

HERE = pathlib.Path(__file__).parent
PROTOCOLS = HERE / "protocols"
GENERATED = HERE / "wlproto"

BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_SIDE, BTN_EXTRA = 0x110, 0x111, 0x112, 0x113, 0x114
BUTTONS = range(0x110, 0x118)   # evdev's mouse buttons, BTN_LEFT to BTN_TASK
MAX_STEP = 32767.0              # the most one relative move may be, in pixels
WL_OUTPUT_MODE_CURRENT = 1
AXIS_VERTICAL, AXIS_HORIZONTAL = 0, 1
AXIS_SOURCE_WHEEL = 0
NOTCH_PIXELS = 100.0            # what Chrome reports for one click of a mouse wheel
NOTCH_VALUE = 15.0              # one click of a mouse wheel in Wayland's axis units
MAX_NOTCHES = 20                # the most one scroll message may turn the wheel
KEYMAP_FORMAT_XKB_V1 = 1


def generate_bindings():
    """Generate pywayland bindings for the two protocols, once."""
    if (GENERATED / "wlr_virtual_pointer_unstable_v1").is_dir():
        return
    subprocess.run([sys.executable, "-m", "pywayland.scanner", "-o", str(GENERATED), "-i",
                    "/usr/share/wayland/wayland.xml",
                    str(PROTOCOLS / "wlr-virtual-pointer-unstable-v1.xml"),
                    str(PROTOCOLS / "virtual-keyboard-unstable-v1.xml")], check=True)


def _now_ms():
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


def _finite(value):
    """value as a float, or None when it is not a finite number. What the viewer sends is checked here, the last
    stop before the compositor: NaN, infinity and text must not reach it, or raise half way through an event."""
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


class WaylandInput:
    """A virtual pointer and keyboard on the compositor at `display_name` (default: $WAYLAND_DISPLAY).

    `width` and `height` are the size of the picture the viewer's pointer positions are in. Left out, they are the
    output's current mode, which is the size a capture of that output has."""

    def __init__(self, display_name=None, width=None, height=None, layout="us"):
        generate_bindings()
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        from pywayland.client import Display

        self.display = Display(display_name)
        self.display.connect()
        try:
            self._setup(width, height, layout)
        except BaseException:
            # Or the compositor keeps this connection and its devices until the process ends.
            self.display.disconnect()
            raise

    def _setup(self, width, height, layout):
        from pywayland.protocol.wayland import WlOutput, WlSeat
        from wlproto.virtual_keyboard_unstable_v1 import ZwpVirtualKeyboardManagerV1
        from wlproto.wlr_virtual_pointer_unstable_v1 import ZwlrVirtualPointerManagerV1

        found = {}
        mode = {}

        def on_global(registry, name, interface, version):
            found.setdefault(interface, (name, version))

        registry = self.display.get_registry()
        registry.dispatcher["global"] = on_global
        self.display.roundtrip()
        for needed in ("wl_seat", "zwlr_virtual_pointer_manager_v1", "zwp_virtual_keyboard_manager_v1"):
            if needed not in found:
                raise RuntimeError(f"compositor does not offer {needed}")

        def bind(interface_name, cls, want):
            name, version = found[interface_name]
            return registry.bind(name, cls, min(version, want))

        def on_mode(_output, flags, mode_width, mode_height, _refresh):
            if flags & WL_OUTPUT_MODE_CURRENT:
                mode["size"] = (mode_width, mode_height)

        seat = bind("wl_seat", WlSeat, 1)
        pointer_manager = bind("zwlr_virtual_pointer_manager_v1", ZwlrVirtualPointerManagerV1, 2)
        if "wl_output" in found and found["zwlr_virtual_pointer_manager_v1"][1] >= 2:
            output = bind("wl_output", WlOutput, 1)
            output.dispatcher["mode"] = on_mode
            self.pointer = pointer_manager.create_virtual_pointer_with_output(seat, output)
        else:
            self.pointer = pointer_manager.create_virtual_pointer(seat)

        keyboard_manager = bind("zwp_virtual_keyboard_manager_v1", ZwpVirtualKeyboardManagerV1, 1)
        self.keyboard = keyboard_manager.create_virtual_keyboard(seat)
        keymap = xkb.Context().keymap_new_from_names(layout=layout)
        self.xkb_state = keymap.state_new()
        self.min_keycode, self.max_keycode = keymap.min_keycode(), keymap.max_keycode()
        self._send_keymap(keymap.get_as_bytes())
        self.pressed_keys = set()
        self.pressed_buttons = set()
        self.scroll_rest = [0.0, 0.0]   # by axis: pixels scrolled that have not made a whole wheel click yet
        self.scroll_last = [0.0, 0.0]   # by axis: the last amount, for its direction
        self.display.roundtrip()
        # Positions go to the compositor as a fraction of this size, so a wrong size puts every click in the wrong
        # place: with 1920x1080 assumed on a 1280x720 output, the pointer went to two thirds of where it was aimed.
        if width is None or height is None:
            width, height = mode.get("size", (1920, 1080))
        self.width, self.height = width, height

    def _send_keymap(self, data):
        if not data.endswith(b"\0"):
            data += b"\0"
        fd = os.memfd_create("heliostat-keymap", os.MFD_CLOEXEC)
        os.ftruncate(fd, len(data))
        with mmap.mmap(fd, len(data)) as m:
            m.write(data)
        self.keyboard.keymap(KEYMAP_FORMAT_XKB_V1, fd, len(data))
        os.close(fd)

    def _flush(self):
        self.display.flush()

    # Pointer

    def move_to(self, x, y):
        """Absolute position in screen pixels."""
        x, y = _finite(x), _finite(y)
        if x is None or y is None:
            return
        x = min(max(int(x), 0), self.width - 1)
        y = min(max(int(y), 0), self.height - 1)
        self.pointer.motion_absolute(_now_ms(), x, y, self.width, self.height)
        self.pointer.frame()
        self._flush()

    def move_by(self, dx, dy):
        """Relative motion, as from a locked pointer."""
        dx, dy = _finite(dx), _finite(dy)
        if dx is None or dy is None:
            return
        dx, dy = min(max(dx, -MAX_STEP), MAX_STEP), min(max(dy, -MAX_STEP), MAX_STEP)
        self.pointer.motion(_now_ms(), dx, dy)
        self.pointer.frame()
        self._flush()

    def button(self, code, pressed):
        if not isinstance(code, int) or code not in BUTTONS:
            return
        if pressed:
            if code in self.pressed_buttons:
                return  # a repeat of a press already sent
            self.pressed_buttons.add(code)
        else:
            if code not in self.pressed_buttons:
                return
            self.pressed_buttons.discard(code)
        self.pointer.button(_now_ms(), code, 1 if pressed else 0)
        self.pointer.frame()
        self._flush()

    def scroll(self, dx, dy):
        """Scroll by pixels, as in a browser wheel event (positive dy scrolls down), sent on as whole wheel clicks.

        Each click goes as one axis_discrete request. A plain axis request with its size in pixels is not a wheel
        click to Hyprland: it passed one on as a single click down or right whatever the direction, and dropped
        every further one that came within half a second. Pixels short of a click are kept for the next call, so
        a touchpad's many small steps add up."""
        dx, dy = _finite(0 if dx is None else dx), _finite(0 if dy is None else dy)
        if dx is None or dy is None:
            return
        most = MAX_NOTCHES * NOTCH_PIXELS
        t = _now_ms()
        for axis, amount in ((AXIS_VERTICAL, dy), (AXIS_HORIZONTAL, dx)):
            if not amount:
                continue
            if amount * self.scroll_last[axis] < 0:
                self.scroll_rest[axis] = 0.0    # turned round: what was left belonged to the other direction
            self.scroll_last[axis] = amount
            total = self.scroll_rest[axis] + min(max(amount, -most), most)
            clicks = int(total / NOTCH_PIXELS + math.copysign(0.5, total))   # to the nearest, so half a click counts
            self.scroll_rest[axis] = total - clicks * NOTCH_PIXELS
            step = 1 if clicks > 0 else -1
            for _ in range(abs(clicks)):
                self.pointer.axis_source(AXIS_SOURCE_WHEEL)
                self.pointer.axis_discrete(t, axis, step * NOTCH_VALUE, step)
                self.pointer.frame()
        self._flush()

    # Keyboard

    def key(self, code, pressed):
        # Only keys the keymap has (xkb codes are evdev + 8). Any other number means nothing to the compositor, and
        # one that does not fit the protocol raised after being noted as held, so it could never be let go.
        if not isinstance(code, int) or not self.min_keycode <= code + 8 <= self.max_keycode:
            return
        if pressed:
            if code in self.pressed_keys:
                return  # browser auto-repeat; the compositor repeats on its own
            self.pressed_keys.add(code)
        else:
            if code not in self.pressed_keys:
                return
            self.pressed_keys.discard(code)
        self.keyboard.key(_now_ms(), code, 1 if pressed else 0)
        # The compositor takes modifier state from us, so track it with xkbcommon (xkb codes are evdev + 8).
        changed = self.xkb_state.update_key(code + 8, xkb.XKB_KEY_DOWN if pressed else xkb.XKB_KEY_UP)
        if changed:
            self.keyboard.modifiers(
                self.xkb_state.serialize_mods(xkb.XKB_STATE_MODS_DEPRESSED),
                self.xkb_state.serialize_mods(xkb.XKB_STATE_MODS_LATCHED),
                self.xkb_state.serialize_mods(xkb.XKB_STATE_MODS_LOCKED),
                self.xkb_state.serialize_layout(xkb.XKB_STATE_LAYOUT_EFFECTIVE))
        self._flush()

    def release_all(self):
        """Let go of everything, for when the viewer disconnects or the page loses focus."""
        failed = None
        for release, held in ((self.key, self.pressed_keys), (self.button, self.pressed_buttons)):
            for code in list(held):
                try:
                    release(code, False)
                except Exception as error:  # one that cannot be released must not keep the rest held
                    held.discard(code)
                    failed = error
        if failed:
            raise failed

    def close(self):
        try:
            self.release_all()
        except Exception:
            pass
        try:
            # Wait for the compositor to have read the releases. It drops whatever it has not read yet when the
            # connection closes, and the last release was often among that: a button then stayed down in Hyprland
            # and the next viewer's pointer could not change window.
            self.display.roundtrip()
        except Exception:
            pass
        try:
            # Even if a release failed: this ends the virtual devices, and with them whatever they held.
            self.display.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    # Smoke test: move the pointer in a square and type "hi".
    w = WaylandInput()
    for x, y in ((400, 300), (1400, 300), (1400, 800), (400, 800), (960, 540)):
        w.move_to(x, y)
        time.sleep(0.2)
    for code in (35, 23):  # h, i
        w.key(code, True)
        w.key(code, False)
    w.close()
    print("ok")
