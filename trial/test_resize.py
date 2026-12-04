#!/usr/bin/env python3
"""Unit tests for resize.py (no desktop needed; the IPC test uses a stand-in Hyprland socket).

Run: python3 test_resize.py
"""
import json
import os
import pathlib
import socket
import tempfile
import threading
import unittest

import resize
from resize import HyprlandOutputs, Resizer, SizePolicy, clamp_size, monitor_commands, parse_size, \
    renegotiation_supported

MONITOR = {"id": 0, "name": "HEADLESS-2", "width": 1920, "height": 1080, "refreshRate": 120.0, "x": 0, "y": 0,
           "scale": 1.0}


class SizesTest(unittest.TestCase):
    def test_parse_size(self):
        self.assertEqual(parse_size("2560x1440"), (2560, 1440))
        self.assertEqual(parse_size(" 800 X 600 "), (800, 600))
        for bad in ("", "2560", "2560x", "axb", None):
            with self.assertRaises(ValueError):
                parse_size(bad)

    def test_clamp_keeps_a_normal_even_size(self):
        self.assertEqual(clamp_size(2560, 1440), (2560, 1440))

    def test_clamp_rounds_down_to_even(self):
        self.assertEqual(clamp_size(1367, 769), (1366, 768), "never larger than the window")

    def test_clamp_limits(self):
        self.assertEqual(clamp_size(100, 50), resize.MIN_SIZE)
        self.assertEqual(clamp_size(7680, 4320), resize.MAX_SIZE)
        self.assertEqual(clamp_size(5120, 1440), (3840, 1440), "each direction on its own")
        self.assertEqual(clamp_size(1000, 1000, smallest=(320, 240), largest=(999, 999)), (998, 998),
                         "an odd limit still gives an even size")

    def test_clamp_takes_floats(self):
        self.assertEqual(clamp_size(1919.6, 1080.2), (1918, 1080))


class PolicyTest(unittest.TestCase):
    def test_most_recent_request_wins(self):
        policy = SizePolicy()
        self.assertEqual(policy.request("a", (1920, 1080)), (1920, 1080))
        self.assertEqual(policy.request("b", (1280, 720)), (1280, 720))
        self.assertEqual(policy.owner, "b")
        self.assertEqual(policy.request("a", (2560, 1440)), (2560, 1440), "a viewer resizing takes it back")
        self.assertEqual(policy.owner, "a")

    def test_owner_leaving_hands_over_to_the_latest_remaining(self):
        policy = SizePolicy()
        policy.request("a", (1920, 1080))
        policy.request("b", (1280, 720))
        policy.request("c", (1600, 900))
        self.assertEqual(policy.forget("c"), (1280, 720))
        self.assertEqual(policy.owner, "b")

    def test_another_viewer_leaving_changes_nothing(self):
        policy = SizePolicy()
        policy.request("a", (1920, 1080))
        policy.request("b", (1280, 720))
        self.assertIsNone(policy.forget("a"))
        self.assertEqual(policy.owner, "b")

    def test_last_viewer_leaving_keeps_the_size(self):
        policy = SizePolicy()
        policy.request("a", (1920, 1080))
        self.assertIsNone(policy.forget("a"))
        self.assertIsNone(policy.owner)
        self.assertIsNone(policy.forget("never-seen"))


class CommandsTest(unittest.TestCase):
    def test_keyword_for_hyprland_0_55(self):
        keyword, _ = monitor_commands(MONITOR, 1600, 900)
        self.assertEqual(keyword, "keyword monitor HEADLESS-2,1600x900@120,0x0,1")

    def test_lua_for_hyprland_0_57(self):
        _, lua = monitor_commands(MONITOR, 1600, 900)
        self.assertEqual(lua, 'eval hl.monitor({output = "HEADLESS-2", mode = "1600x900@120", position = "0x0", '
                              'scale = "1"})')

    def test_keeps_rate_position_and_scale(self):
        monitor = dict(MONITOR, refreshRate=59.94, x=1920, y=-200, scale=1.25)
        keyword, lua = monitor_commands(monitor, 1280, 720)
        self.assertEqual(keyword, "keyword monitor HEADLESS-2,1280x720@59.94,1920x-200,1.25")
        self.assertIn('mode = "1280x720@59.94"', lua)
        self.assertIn('scale = "1.25"', lua)

    def test_renegotiation_supported(self):
        self.assertFalse(renegotiation_supported("1.4.2"))
        self.assertFalse(renegotiation_supported("1.5.80"))
        self.assertFalse(renegotiation_supported(None))
        self.assertTrue(renegotiation_supported("1.4.2-heliostat"))
        self.assertTrue(renegotiation_supported("1.5.81"))
        self.assertTrue(renegotiation_supported("1.6.0"))

    def test_portal_follows(self):
        self.assertTrue(resize.portal_follows("1.4.1"))
        self.assertTrue(resize.portal_follows("1.3.11"))
        self.assertFalse(resize.portal_follows("1.5.0"))
        self.assertFalse(resize.portal_follows("1.6"))
        self.assertFalse(resize.portal_follows(None), "unknown: off, a wrong yes freezes the cast")

    def test_unit_portal_reads_the_drop_in_path(self):
        show = ("ExecStart={ path=/opt/hypr-057/libexec/xdg-desktop-portal-hyprland ; "
                "argv[]=/opt/hypr-057/libexec/xdg-desktop-portal-hyprland ; ignore_errors=no ; }\n")
        self.assertEqual(resize.unit_portal(show), "/opt/hypr-057/libexec/xdg-desktop-portal-hyprland")
        self.assertIsNone(resize.unit_portal("ExecStart=\n"))

    @unittest.skipUnless(hasattr(os, "getuid"), "needs a Unix /proc")
    def test_running_portals_finds_the_process_not_the_installed_file(self):
        with tempfile.TemporaryDirectory() as proc:
            def process(pid, comm, exe):
                os.makedirs(f"{proc}/{pid}")
                pathlib.Path(f"{proc}/{pid}/comm").write_text(comm + "\n")
                os.symlink(exe, f"{proc}/{pid}/exe")
            process(10, "xdg-desktop-por", "/opt/hypr-057/libexec/xdg-desktop-portal-hyprland")
            process(11, "xdg-desktop-por", "/usr/libexec/xdg-desktop-portal-gtk")
            process(12, "bash", "/usr/bin/bash")
            pathlib.Path(f"{proc}/self").write_text("")
            self.assertEqual(resize.running_portals(proc), [f"{proc}/10/exe"])


class FakeOutputs:
    """Hyprland's answers: 0.55 takes keywords; 0.57 only eval."""

    def __init__(self, version="0.55"):
        self.version = version
        self.monitor = dict(MONITOR)
        self.sent = []

    def monitors(self):
        return [dict(self.monitor)]

    def ask(self, command):
        self.sent.append(command)
        accepted = command.startswith({"0.55": "keyword", "0.57": "eval"}.get(self.version, "nothing"))
        if accepted:
            mode = command.split("mode = \"")[1] if self.version == "0.57" else command.split(",")[1]
            size = mode.split("@")[0]
            self.monitor["width"], self.monitor["height"] = map(int, size.split("x"))
            return "ok"
        return "unknown request"

    set_mode = HyprlandOutputs.set_mode


class ResizerTest(unittest.TestCase):
    def make(self, version="0.55"):
        outputs = FakeOutputs(version)
        logged = []
        resizer = Resizer(outputs, log=logged.append)
        return resizer, outputs, logged

    def test_sets_the_mode_and_tells_every_viewer(self):
        resizer, outputs, _ = self.make()
        told = {"a": [], "b": []}
        resizer.add("a", told["a"].append)
        resizer.add("b", told["b"].append)
        resizer.request("a", 1601, 901)
        self.assertEqual((outputs.monitor["width"], outputs.monitor["height"]), (1600, 900))
        self.assertEqual(told["a"], [{"type": "screen", "width": 1600, "height": 900, "yours": True}])
        self.assertEqual(told["b"], [{"type": "screen", "width": 1600, "height": 900, "yours": False}])

    def test_falls_back_to_eval_on_hyprland_0_57(self):
        resizer, outputs, _ = self.make("0.57")
        resizer.add("a", lambda _m: None)
        resizer.request("a", 1280, 720)
        self.assertEqual(outputs.monitor["width"], 1280)
        self.assertTrue(outputs.sent[0].startswith("keyword"))
        self.assertTrue(outputs.sent[1].startswith("eval"))

    def test_same_size_sends_no_command(self):
        resizer, outputs, _ = self.make()
        resizer.request("a", 1920, 1080)
        self.assertEqual(outputs.sent, [])
        self.assertEqual(resizer.changes, 0)

    def test_owner_leaving_hands_the_screen_over(self):
        resizer, outputs, _ = self.make()
        resizer.add("a", lambda _m: None)
        resizer.add("b", lambda _m: None)
        resizer.request("a", 1280, 720)
        resizer.request("b", 1600, 900)
        resizer.forget("b")
        self.assertEqual(outputs.monitor["width"], 1280)
        resizer.forget("a")
        self.assertEqual(outputs.monitor["width"], 1280, "nobody left: the size stays")

    def test_reapply_after_a_desktop_restart(self):
        resizer, outputs, _ = self.make()
        resizer.add("a", lambda _m: None)
        resizer.request("a", 1280, 720)
        outputs.monitor.update(width=1920, height=1080)  # Hyprland came back at its configured size
        resizer.reapply()
        self.assertEqual(outputs.monitor["width"], 1280)

    def test_a_request_from_a_viewer_that_left_is_ignored(self):
        # The request runs in an executor; its viewer may have left by then. It must not become the owner.
        resizer, outputs, _ = self.make()
        resizer.add("a", lambda _m: None)
        resizer.forget("a")
        resizer.request("a", 1280, 720)
        self.assertEqual(outputs.monitor["width"], 1920)
        self.assertIsNone(resizer.policy.owner)

    def test_refused_mode_is_logged_not_raised(self):
        resizer, outputs, logged = self.make("none")
        told = []
        resizer.add("a", told.append)
        resizer.request("a", 1280, 720)
        self.assertEqual(told, [])
        self.assertIn("could not set 1280x720", logged[-1])


@unittest.skipUnless(hasattr(socket, "AF_UNIX") and os.name == "posix", "needs Unix sockets")
class IpcTest(unittest.TestCase):
    """HyprlandOutputs against a stand-in for Hyprland's socket, laid out as Hyprland lays it out."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        runtime = pathlib.Path(self.tmp.name)
        # A dead instance on the same display, and the live one.
        dead = runtime / "hypr" / "dead"
        dead.mkdir(parents=True)
        (dead / "hyprland.lock").write_text("999999999\nwayland-1\n")
        live = runtime / "hypr" / "live"
        live.mkdir()
        (live / "hyprland.lock").write_text(f"{os.getpid()}\nwayland-1\n")
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(live / ".socket.sock"))
        self.server.listen()
        self.received = []
        threading.Thread(target=self.serve, daemon=True).start()
        self.outputs = HyprlandOutputs("wayland-1", runtime=runtime)

    def tearDown(self):
        self.server.close()
        self.tmp.cleanup()

    def serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                command = connection.recv(4096).decode()
                self.received.append(command)
                reply = json.dumps([MONITOR]) if command == "j/monitors" else "ok"
                connection.sendall(reply.encode())

    def test_finds_the_live_instance_and_asks(self):
        self.assertTrue(self.outputs.socket_path().endswith("live/.socket.sock"))
        self.assertEqual(self.outputs.monitors()[0]["name"], "HEADLESS-2")
        command = self.outputs.set_mode(MONITOR, 1280, 720)
        self.assertTrue(command.startswith("keyword monitor HEADLESS-2,1280x720@120"))

    def test_other_display_finds_nothing(self):
        outputs = HyprlandOutputs("wayland-9", runtime=self.outputs.runtime.parent)
        self.assertIsNone(outputs.socket_path())
        with self.assertRaises(OSError):
            outputs.monitors()


if __name__ == "__main__":
    unittest.main()
