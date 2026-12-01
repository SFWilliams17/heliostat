#!/usr/bin/env python3
"""wayland_input.py against a real compositor: what Hyprland and a client on it receive.

This presses real keys and moves the real pointer, so it only runs when asked, on a test machine:

    HELIOSTAT_LIVE_INPUT=1 WAYLAND_DISPLAY=wayland-1 python3 -m unittest -v test_wayland_input_live

Needs Hyprland (hyprctl) and wev, the Wayland event viewer, which shows what a client under the pointer is sent.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

LIVE = (os.environ.get("HELIOSTAT_LIVE_INPUT") == "1" and os.environ.get("WAYLAND_DISPLAY")
        and shutil.which("hyprctl") and shutil.which("wev"))
KEY_A, KEY_S, KEY_LEFTSHIFT = 30, 31, 42
BTN_LEFT = 0x110


def _instance():
    """hyprctl needs to be told which Hyprland when HYPRLAND_INSTANCE_SIGNATURE is not set, as in a shell that was
    not started from the compositor: the one behind WAYLAND_DISPLAY."""
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return []
    listed = subprocess.run(["hyprctl", "instances", "-j"], capture_output=True, text=True).stdout
    try:
        found = [i["instance"] for i in json.loads(listed) if i.get("wl_socket") == os.environ.get("WAYLAND_DISPLAY")]
    except (ValueError, TypeError, KeyError):
        found = []
    return ["--instance", found[0]] if found else []


def hyprctl(*args):
    return subprocess.run(["hyprctl", *_instance(), *args], capture_output=True, text=True).stdout


def virtual_devices():
    devices = json.loads(hyprctl("-j", "devices"))
    return len(devices["keyboards"]) + len(devices["mice"])


class Wev:
    """wev in a window, and the key and button events it has printed since the last look."""

    def __init__(self):
        # wev appends through its own handle and the test reads through another: one shared handle has one file
        # position, and seeking it back to read would make wev write over its own earlier lines.
        self.file = tempfile.NamedTemporaryFile(prefix="wev-", suffix=".log")
        with open(self.file.name, "ab") as out:
            self.process = subprocess.Popen(["stdbuf", "-oL", "wev"], stdout=out, stderr=subprocess.DEVNULL)
        self.log = open(self.file.name, "rb")
        self.mark = 0
        deadline = time.monotonic() + 5
        window = None
        while window is None and time.monotonic() < deadline:
            time.sleep(0.2)
            window = next((c for c in json.loads(hyprctl("-j", "clients")) if c["pid"] == self.process.pid), None)
        if window is None:
            self.stop()
            raise RuntimeError("wev's window did not appear")
        self.center = (window["at"][0] + window["size"][0] // 2, window["at"][1] + window["size"][1] // 2)

    def text(self):
        """What wev has printed since the last look."""
        time.sleep(0.4)
        self.log.seek(self.mark)
        data = self.log.read()
        data = data[:data.rfind(b"\n") + 1]       # whole lines only
        self.mark += len(data)
        return data.decode(errors="replace")

    # wev binds another keyboard and pointer every time the seat's devices change and prints an event once for each,
    # so both of these read one object's lines only.

    def scrolled(self):
        """The axis events since the last look, as (axis, value); 15 is one wheel click."""
        found = re.findall(r"\[(\d+):\s+wl_pointer\] axis: time: \d+; axis: (\d) \(\w+\), value: (-?[\d.]+)",
                           self.text())
        first = min((int(obj) for obj, _axis, _value in found), default=0)
        return [(int(axis), float(value)) for obj, axis, value in found if int(obj) == first]

    def events(self):
        """The key and button events since the last look, as (kind, code, state)."""
        text = self.text()
        found = re.findall(r"\[(\d+):\s+wl_(keyboard|pointer)\] (?:key|button): serial: \d+; time: \d+; "
                           r"(key|button): (\d+)[^;,]*[;,] state: (\d)", text)
        first = {}
        for obj, interface, _kind, _code, _state in found:
            first[interface] = min(first.get(interface, int(obj)), int(obj))
        return [(kind, int(code) - (8 if kind == "key" else 0), int(state))
                for obj, interface, kind, code, state in found if int(obj) == first[interface]]

    def stop(self):
        self.process.terminate()
        self.process.wait()
        self.log.close()
        self.file.close()


@unittest.skipUnless(LIVE, "set HELIOSTAT_LIVE_INPUT=1 and WAYLAND_DISPLAY on a test machine with hyprctl and wev")
class LiveInputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from wayland_input import WaylandInput
        cls.WaylandInput = WaylandInput
        cls.wev = Wev()

    @classmethod
    def tearDownClass(cls):
        cls.wev.stop()

    def setUp(self):
        self.devices = virtual_devices()

    def open(self, **kwargs):
        w = self.WaylandInput(**kwargs)
        self.addCleanup(w.close)
        w.move_to(self.wev.center[0] - 40, self.wev.center[1] - 40)
        w.move_to(*self.wev.center)               # a move, so the client under the pointer is entered
        time.sleep(0.6)                           # and a moment for it to get the keyboard
        self.wev.events()
        return w

    def test_keys_arrive_and_close_releases_what_is_held(self):
        w = self.open()
        w.key(KEY_LEFTSHIFT, True)
        w.key(KEY_A, True)
        w.button(BTN_LEFT, True)
        self.assertEqual(self.wev.events(), [("key", KEY_LEFTSHIFT, 1), ("key", KEY_A, 1), ("button", BTN_LEFT, 1)])
        w.close()
        self.assertEqual(sorted(self.wev.events()),
                         [("button", BTN_LEFT, 0), ("key", KEY_A, 0), ("key", KEY_LEFTSHIFT, 0)])
        self.assertEqual(virtual_devices(), self.devices)

    def test_every_close_delivers_every_release(self):
        # The compositor throws away requests it has not read when the connection closes. Before close() waited for
        # it, 23 of 108 closes on Hyprland lost a release (every one, for a button pressed just before), and Hyprland
        # then held that button into the next session.
        for held, hold in (((None, BTN_LEFT), 0), ((KEY_A, BTN_LEFT), 0.05), ((KEY_S, None), 0)) * 5:
            w = self.open()
            presses, releases = [], []
            if held[0]:
                w.key(held[0], True)
                presses.append(("key", held[0], 1))
                releases.append(("key", held[0], 0))
            if held[1]:
                w.button(held[1], True)
                presses.append(("button", held[1], 1))
                releases.append(("button", held[1], 0))
            time.sleep(hold)
            w.close()
            self.assertEqual(self.wev.events(), presses + releases, (held, hold))

    def test_every_wheel_click_arrives_in_its_direction(self):
        # As plain axis requests in pixels, ten clicks 50 ms apart reached the client as one, and a click up or left
        # arrived as a click down or right (Hyprland 0.55.2).
        w = self.open()
        for dx, dy, axis, value in ((0, 100, 0, 15.0), (0, -100, 0, -15.0), (100, 0, 1, 15.0), (-100, 0, 1, -15.0)):
            self.wev.text()
            for _ in range(10):
                w.scroll(dx, dy)
                time.sleep(0.05)
            self.assertEqual(self.wev.scrolled(), [(axis, value)] * 10, (dx, dy))
        self.wev.text()
        for _ in range(60):             # a touchpad: 300 pixels in steps of 5
            w.scroll(0, 5)
            time.sleep(0.01)
        self.assertEqual(self.wev.scrolled(), [(0, 15.0)] * 3)

    def test_hostile_numbers_reach_nothing_and_do_not_block_the_release(self):
        w = self.open()
        w.key(KEY_S, True)
        for code in (-1, 0, 100000, 2 ** 40):
            w.key(code, True)
            w.button(code, True)
        for value in (float("nan"), float("inf"), -float("inf"), "x", None):
            w.move_to(value, value)
            w.move_by(value, 0)
            w.scroll(0, value if value is not None else "y")
        self.assertEqual(json.loads(hyprctl("-j", "cursorpos")), {"x": self.wev.center[0], "y": self.wev.center[1]})
        self.assertEqual(self.wev.events(), [("key", KEY_S, 1)])
        w.scroll(1e300, -1e300)                   # bounded, not dropped
        self.assertEqual(sorted(self.wev.scrolled()), [(0, -15.0)] * 20 + [(1, 15.0)] * 20)
        w.release_all()
        self.assertEqual(self.wev.events(), [("key", KEY_S, 0)])
        w.close()
        self.assertEqual(virtual_devices(), self.devices)

    def test_replayed_presses_and_releases_reach_the_client_once(self):
        w = self.open()
        for down in (True, True, False, False, False):
            w.key(KEY_A, down)
            w.button(BTN_LEFT, down)
        self.assertEqual(self.wev.events(), [("key", KEY_A, 1), ("button", BTN_LEFT, 1),
                                             ("key", KEY_A, 0), ("button", BTN_LEFT, 0)])

    def test_pointer_goes_where_it_is_sent_on_this_output(self):
        monitor = next(m for m in json.loads(hyprctl("-j", "monitors")) if m["focused"])
        w = self.open()
        self.assertEqual((w.width, w.height), (monitor["width"], monitor["height"]))
        for x, y in ((10, 10), (monitor["width"] - 1, monitor["height"] - 1), (monitor["width"] // 3, 200)):
            w.move_to(x, y)
            time.sleep(0.2)
            at = json.loads(hyprctl("-j", "cursorpos"))
            self.assertLessEqual(abs(at["x"] - x / monitor["scale"]) + abs(at["y"] - y / monitor["scale"]), 2,
                                 f"sent to {x},{y}, cursor at {at}")

    def test_a_session_that_ends_badly_does_not_crash_the_process(self):
        # A Wayland connection that is dropped without being disconnected takes the whole process down when Python
        # frees it (a segmentation fault in pywayland). Both of these used to leave one: a key code that does not fit
        # the protocol, which made the release at the end of the session fail, and a start that failed half way.
        for body in ("w = WaylandInput()\nw.key(-1, True)\nw.key(2 ** 40, True)\nw.button(-1, True)\nw.close()\ndel w",
                     "try:\n    WaylandInput(layout='no-such-layout')\nexcept Exception:\n    pass"):
            code = "import gc\nfrom wayland_input import WaylandInput\n" + body + "\ngc.collect()\nprint('alive')"
            done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                                  cwd=os.path.dirname(os.path.abspath(__file__)))
            self.assertEqual((done.returncode, done.stdout.strip()), (0, "alive"), body)

    def test_a_failed_start_leaves_no_devices_behind(self):
        with self.assertRaises(Exception):
            self.WaylandInput(layout="no-such-layout")
        time.sleep(0.3)
        self.assertEqual(virtual_devices(), self.devices)

    def test_twenty_sessions_leave_no_devices_and_no_search_path_entries(self):
        paths = len(sys.path)
        files = len(os.listdir("/proc/self/fd"))
        for _ in range(20):
            w = self.WaylandInput()
            w.key(KEY_A, True)
            w.close()
        time.sleep(0.3)
        self.assertEqual(virtual_devices(), self.devices)
        self.assertEqual(len(sys.path), paths)
        self.assertLessEqual(len(os.listdir("/proc/self/fd")), files)
        self.wev.events()


if __name__ == "__main__":
    unittest.main()
