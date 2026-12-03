"""Inject mouse and keyboard input into a wlroots-style compositor (Hyprland) as a Wayland client.

Uses zwlr_virtual_pointer_manager_v1 (v2) and zwp_virtual_keyboard_manager_v1, which Hyprland offers. The Python
bindings for those two protocols are generated once with pywayland's scanner (see `generate_bindings`) into
`wlproto/` beside this file.

Key codes are Linux evdev codes (KEY_A = 30). Pointer positions are in screen pixels of the captured output.
"""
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
AXIS_VERTICAL, AXIS_HORIZONTAL = 0, 1
AXIS_SOURCE_WHEEL = 0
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


class WaylandInput:
    """A virtual pointer and keyboard on the compositor at `display_name` (default: $WAYLAND_DISPLAY)."""

    def __init__(self, display_name=None, width=1920, height=1080, layout="us"):
        generate_bindings()
        sys.path.insert(0, str(HERE))
        from pywayland.client import Display
        from pywayland.protocol.wayland import WlOutput, WlSeat
        from wlproto.virtual_keyboard_unstable_v1 import ZwpVirtualKeyboardManagerV1
        from wlproto.wlr_virtual_pointer_unstable_v1 import ZwlrVirtualPointerManagerV1

        self.width, self.height = width, height
        self.display = Display(display_name)
        self.display.connect()
        found = {}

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

        seat = bind("wl_seat", WlSeat, 1)
        pointer_manager = bind("zwlr_virtual_pointer_manager_v1", ZwlrVirtualPointerManagerV1, 2)
        if "wl_output" in found and found["zwlr_virtual_pointer_manager_v1"][1] >= 2:
            output = bind("wl_output", WlOutput, 1)
            self.pointer = pointer_manager.create_virtual_pointer_with_output(seat, output)
        else:
            self.pointer = pointer_manager.create_virtual_pointer(seat)

        keyboard_manager = bind("zwp_virtual_keyboard_manager_v1", ZwpVirtualKeyboardManagerV1, 1)
        self.keyboard = keyboard_manager.create_virtual_keyboard(seat)
        keymap = xkb.Context().keymap_new_from_names(layout=layout)
        self.xkb_state = keymap.state_new()
        self._send_keymap(keymap.get_as_bytes())
        self.pressed_keys = set()
        self.pressed_buttons = set()
        self.display.roundtrip()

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

    def move_to(self, x, y, width=None, height=None):
        """Absolute position in pixels of a width x height picture of the screen (default: the screen's size)."""
        width, height = int(width or self.width), int(height or self.height)
        x = min(max(int(x), 0), width - 1)
        y = min(max(int(y), 0), height - 1)
        now = _now_ms()
        self.pointer.motion_absolute(now, x, y, width, height)
        # Hyprland 0.55.2 sends apps no wl_pointer.frame after an absolute motion, only after a relative one, and
        # GTK apps (Firefox) act on a motion only at the frame: no hover, no change of cursor until the next click.
        # A relative motion of nothing makes it send the frame.
        self.pointer.motion(now, 0.0, 0.0)
        self.pointer.frame()
        self._flush()

    def move_by(self, dx, dy):
        """Relative motion, as from a locked pointer."""
        self.pointer.motion(_now_ms(), float(dx), float(dy))
        self.pointer.frame()
        self._flush()

    def button(self, code, pressed):
        if pressed:
            self.pressed_buttons.add(code)
        else:
            self.pressed_buttons.discard(code)
        self.pointer.button(_now_ms(), code, 1 if pressed else 0)
        self.pointer.frame()
        self._flush()

    def scroll(self, dx, dy):
        """Scroll in pixels; positive dy scrolls down, as in a browser wheel event."""
        t = _now_ms()
        self.pointer.axis_source(AXIS_SOURCE_WHEEL)
        if dy:
            self.pointer.axis(t, AXIS_VERTICAL, float(dy))
        if dx:
            self.pointer.axis(t, AXIS_HORIZONTAL, float(dx))
        self.pointer.frame()
        self._flush()

    # Keyboard

    def key(self, code, pressed):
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
        for code in list(self.pressed_keys):
            self.key(code, False)
        for code in list(self.pressed_buttons):
            self.button(code, False)

    def close(self):
        try:
            self.release_all()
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
