#!/usr/bin/env python3
"""Tests for screen_mode.py: the mode worked out for a viewer's window, and setting it through a stand-in hyprctl."""
import json
import os
import types
import unittest
from unittest import mock

import screen_mode
from screen_mode import Mode, ScreenError

LIMIT = (3840, 2160, 120)


class FitTest(unittest.TestCase):
    def test_limit(self):
        self.assertEqual(screen_mode.parse_limit("3840x2160@120"), (3840, 2160, 120))
        self.assertEqual(screen_mode.parse_limit(" 1920x1080@60 "), (1920, 1080, 60))
        for bad in ("", "1920x1080", "1920x1080@", "big", "1920x1080@60;reboot", "320x200@60", "1920x1080@10"):
            with self.assertRaises(ValueError, msg=bad):
                screen_mode.parse_limit(bad)

    def test_size_step(self):
        # Checked on Hyprland 0.55.2: 1920x948 kept 1.5 and 1920x950 did not, 1910x950 kept 1.25 and 1914x950 did
        # not, 2556x1440 kept 2.25 and 2562x1440 did not.
        self.assertEqual([screen_mode.size_step(s) for s in (1, 1.25, 1.5, 1.75, 2, 2.25, 2.5, 2.75, 3)],
                         [2, 10, 6, 14, 2, 18, 10, 22, 6])

    def test_window_within_the_limit(self):
        self.assertEqual(screen_mode.fit(1920, 1080, 60, 1, LIMIT), Mode(1920, 1080, 60, 1.0))
        self.assertEqual(screen_mode.fit(1707, 933, 59.94, 1, LIMIT), Mode(1706, 932, 60, 1.0), "even sides")
        self.assertEqual(screen_mode.fit(1920, 950, 60, 1.5, LIMIT), Mode(1920, 948, 60, 1.5))
        self.assertEqual(screen_mode.fit(1914, 951, 60, 1.25, LIMIT), Mode(1910, 950, 60, 1.25))
        self.assertEqual(screen_mode.fit(2562, 1440, 144, 2.25, LIMIT), Mode(2556, 1440, 120, 2.25))
        for mode in (screen_mode.fit(w, h, 60, s, LIMIT) for w in range(1900, 1960, 7) for h in range(1000, 1050, 7)
                     for s in (1, 1.25, 1.5, 1.75, 2, 2.25, 2.5, 2.75, 3)):
            self.assertEqual((mode.width / mode.scale % 1, mode.height / mode.scale % 1), (0, 0), mode)
            self.assertEqual((mode.width % 2, mode.height % 2), (0, 0), mode)

    def test_scale_goes_in_quarters_from_one_to_three(self):
        scales = [screen_mode.fit(1920, 1080, 60, s, LIMIT).scale for s in (0, 0.8, 1.1, 1.13, 1.3333, 1.6, 2.9, 5)]
        self.assertEqual(scales, [1.0, 1.0, 1.0, 1.25, 1.25, 1.5, 3.0, 3.0])

    def test_refresh(self):
        self.assertEqual(screen_mode.fit(1920, 1080, 0, 1, LIMIT).refresh, 0, "not known: the screen keeps its own")
        self.assertEqual(screen_mode.fit(1920, 1080, 240, 1, LIMIT).refresh, 120)
        self.assertEqual(screen_mode.fit(1920, 1080, 5, 1, LIMIT).refresh, 24)
        self.assertEqual(screen_mode.fit(1920, 1080, 74.97, 1, LIMIT).refresh, 75)

    def test_window_larger_than_the_limit(self):
        # A 5K window at scale 2: its shape within the limit, and the scale down by as much.
        self.assertEqual(screen_mode.fit(5120, 2880, 60, 2, LIMIT), Mode(3840, 2160, 60, 1.5))
        tall = screen_mode.fit(2000, 4000, 60, 1, LIMIT)
        self.assertEqual(tall, Mode(1080, 2160, 60, 1.0))
        self.assertEqual(screen_mode.fit(3000, 1000, 60, 1, (1920, 1080, 60)), Mode(1920, 640, 60, 1.0))

    def test_no_screen_for_nonsense(self):
        self.assertIsNone(screen_mode.fit(200, 100, 60, 1, LIMIT))
        self.assertIsNone(screen_mode.fit(0, 0, 60, 1, LIMIT))
        self.assertIsNone(screen_mode.fit(99999, 1, 60, 1, LIMIT), "its shape within the limit is too small")
        self.assertIsNone(screen_mode.fit(1920, 1080, float("nan"), 1, LIMIT))
        self.assertIsNone(screen_mode.fit(1920, 1080, 60, float("inf"), LIMIT))

    def test_wanted(self):
        self.assertEqual(screen_mode.wanted({"screen": "2560x1291", "hz": "120", "scale": "1.25"}, LIMIT),
                         Mode(2560, 1290, 120, 1.25))
        self.assertEqual(screen_mode.wanted({"screen": "1920x1080"}, LIMIT), Mode(1920, 1080, 0, 1.0))
        self.assertIsNone(screen_mode.wanted({"codecs": "h264"}, LIMIT), "a page that asks for none")
        for bad in ({"screen": "1920x1080,0x0,1;x"}, {"screen": "1920"}, {"screen": "-1920x1080"},
                    {"screen": "1920x1080", "hz": "60hz"}, {"screen": "1920x1080", "hz": "1e9"},
                    {"screen": "1920x1080", "scale": "nan"}, {"screen": "1920x1080", "scale": "2,transform,1"},
                    {"screen": "1920x1080\n"}, {"screen": "999999x999999"}):
            self.assertIsNone(screen_mode.wanted(bad, LIMIT), bad)


class Hyprctl:
    """hyprctl and the compositor behind it: `keyword monitor` answers ok and the mode changes `lag` reads later."""

    def __init__(self, monitors, lag=2, sockets=("wayland-1",)):
        self.monitors, self.lag, self.sockets = monitors, lag, sockets
        self.calls, self.pending, self.refuse_scale = [], None, None
        self.now = 0.0

    def run(self, command, **_kwargs):
        self.calls.append(command[1:])
        args = [a for a in command[1:] if a not in ("--instance",) and not a.startswith("sig")]
        if args == ["instances", "-j"]:
            out = json.dumps([{"instance": f"sig{i}", "wl_socket": s} for i, s in enumerate(self.sockets)])
        elif args == ["-j", "monitors"]:
            if self.pending:
                self.pending[0] -= 1
                if self.pending[0] <= 0:
                    self.pending[1]()
                    self.pending = None
            out = json.dumps(self.monitors)
        elif args[:2] == ["keyword", "monitor"]:
            name, mode, at, scale = args[2].split(",")
            size, refresh = mode.split("@")
            width, height = (int(v) for v in size.split("x"))
            x, y = (int(v) for v in at.split("x"))
            found = [m for m in self.monitors if m["name"] == name]

            def change():
                if found and width <= 4096:     # larger than the stand-in will do
                    found[0].update(width=width, height=height, refreshRate=float(refresh), x=x, y=y,
                                    scale=self.refuse_scale or float(scale))
            self.pending = [self.lag, change]
            out = "ok"
        else:
            raise AssertionError(command)
        return types.SimpleNamespace(stdout=out)

    def sleep(self, seconds):
        self.now += seconds


def monitor(name="HEADLESS-2", width=1920, height=1080, refresh=120.0, scale=1.0, focused=True, x=0, y=0):
    return {"id": 0, "name": name, "width": width, "height": height, "refreshRate": refresh, "x": x, "y": y,
            "scale": scale, "focused": focused, "disabled": False}


class HyprlandScreenTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"})
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)

    def screen(self, hyprctl, **kwargs):
        return screen_mode.HyprlandScreen(run=hyprctl.run, clock=lambda: hyprctl.now, sleep=hyprctl.sleep, **kwargs)

    def test_sets_the_mode_and_waits_for_it(self):
        hyprctl = Hyprctl([monitor()], lag=4)
        screen = self.screen(hyprctl)
        change = screen.change(Mode(2560, 1290, 60, 1.25))
        self.assertEqual(change[0], "HEADLESS-2,2560x1290@60,0x0,1.25")
        self.assertEqual(screen.apply(change), "HEADLESS-2 2560x1290@60 scale 1.25")
        self.assertEqual(hyprctl.monitors[0]["width"], 2560)
        self.assertGreater(hyprctl.now, 0, "it waited while the compositor still showed the old mode")
        self.assertIsNone(screen.change(Mode(2560, 1290, 60, 1.25)), "the screen has it: nothing to do")
        self.assertIsNone(screen.change(Mode(2560, 1290, 0, 1.25)), "refresh rate not known: as it is")
        self.assertIsNotNone(screen.change(Mode(2560, 1290, 120, 1.25)), "another refresh rate alone is a change")
        self.assertIsNotNone(screen.change(Mode(2560, 1290, 60, 1.0)), "and so is another scale")

    def test_refresh_not_known_keeps_the_screens_own(self):
        hyprctl = Hyprctl([monitor(refresh=120.0, x=1920)])
        screen = self.screen(hyprctl)
        self.assertEqual(screen.change(Mode(1600, 900, 0, 1.0))[0], "HEADLESS-2,1600x900@120,1920x0,1")

    def test_instance(self):
        hyprctl = Hyprctl([monitor()], sockets=("wayland-0", "wayland-1"))
        self.screen(hyprctl).monitor()
        self.assertEqual(hyprctl.calls[-1], ["--instance", "sig1", "-j", "monitors"])
        with self.assertRaisesRegex(ScreenError, "no Hyprland behind"):
            self.screen(hyprctl, wayland_display="wayland-7").monitor()
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "abc"}):
            self.screen(hyprctl).monitor()
        self.assertEqual(hyprctl.calls[-1], ["-j", "monitors"])

    def test_which_output(self):
        two = [monitor("HEADLESS-2", focused=False), monitor("HEADLESS-3", width=1280, height=720)]
        self.assertEqual(self.screen(Hyprctl(two)).monitor()[0], "HEADLESS-3", "with several, the focused one")
        self.assertEqual(self.screen(Hyprctl(two), output="HEADLESS-2").monitor()[0], "HEADLESS-2")
        with self.assertRaisesRegex(ScreenError, "no output HEADLESS-9"):
            self.screen(Hyprctl(two), output="HEADLESS-9").monitor()
        with self.assertRaisesRegex(ScreenError, "no output"):
            self.screen(Hyprctl([])).monitor()

    def test_a_real_monitor_is_left_alone(self):
        hyprctl = Hyprctl([monitor("DP-1")])
        with self.assertRaisesRegex(ScreenError, "DP-1 is a real monitor"):
            self.screen(hyprctl).change(Mode(1600, 900, 60, 1.0))
        self.assertFalse([c for c in hyprctl.calls if "keyword" in c])

    def test_mode_that_does_not_come(self):
        hyprctl = Hyprctl([monitor()])
        screen = self.screen(hyprctl)
        with self.assertRaisesRegex(ScreenError, "asked for HEADLESS-2,5000x2000@60,0x0,1, the screen is 1920x1080"):
            screen.apply(screen.change(Mode(5000, 2000, 60, 1.0)))
        self.assertGreaterEqual(hyprctl.now, screen_mode.APPLY_SECONDS)
        self.assertIsNotNone(screen.change(Mode(5000, 2000, 60, 1.0)), "still a change the next time")

    def test_compositor_that_picks_another_scale_is_not_asked_again(self):
        hyprctl = Hyprctl([monitor()])
        hyprctl.refuse_scale = 1.67
        screen = self.screen(hyprctl)
        self.assertEqual(screen.apply(screen.change(Mode(1920, 948, 60, 1.5))), "HEADLESS-2 1920x948@60 scale 1.67")
        self.assertIsNone(screen.change(Mode(1920, 948, 60, 1.5)), "asking again would end the capture for nothing")
        hyprctl.monitors[0]["width"] = 1280     # somebody else changed the screen since
        self.assertIsNotNone(screen.change(Mode(1920, 948, 60, 1.5)))

    def test_hyprctl_missing_or_stuck(self):
        def missing(*_args, **_kwargs):
            raise FileNotFoundError("hyprctl")
        with self.assertRaisesRegex(ScreenError, "hyprctl"):
            screen_mode.HyprlandScreen(run=missing).change(Mode(1600, 900, 60, 1.0))

        def garbage(*_args, **_kwargs):
            return types.SimpleNamespace(stdout="HYPRLAND_INSTANCE_SIGNATURE not set! (is hyprland running?)")
        with self.assertRaises(ScreenError):
            screen_mode.HyprlandScreen(run=garbage).change(Mode(1600, 900, 60, 1.0))


if __name__ == "__main__":
    unittest.main()
