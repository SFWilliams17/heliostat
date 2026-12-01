#!/usr/bin/env python3
"""Unit tests for rate_trim.py, with a simulated encoder. Run: python3 test_rate_trim.py"""
import unittest

from rate_trim import DEADBAND, PACE_LIMIT, PICTURE_LIMITS, WINDOW_SECONDS, RateTrim

NOMINAL = 120


class Encoder:
    """Spends `overshoot` times its per-frame budget (given bitrate / NOMINAL fps), as VA encoders on an AMD Radeon 780M do."""

    def __init__(self, overshoot=1.0):
        self.overshoot = overshoot
        self.kbps = 16000

    def window(self, trim, fps, start=False):
        """One window of frames at fps; returns kbit/s really sent."""
        frames = int(fps * WINDOW_SECONDS)
        spend = 0.5 if start else self.overshoot
        size = self.kbps * 125 / NOMINAL * spend
        for _ in range(frames):
            trim.on_frame(size, self.kbps)
        return size * frames * 8 / 1000 / WINDOW_SECONDS


def run(trim, enc, target, fps_list):
    """Drive the trim the way sender_ws.py does; return what was sent in each window."""
    sent = []
    for i, fps in enumerate(fps_list):
        sent.append(enc.window(trim, fps, start=i == 0 and trim.windows == 0))
        if trim.tick() is not None:
            enc.kbps = target * trim.scale
    return sent


class RateTrimTest(unittest.TestCase):
    def test_slow_frames_get_the_full_target(self):
        trim, enc = RateTrim(NOMINAL), Encoder()
        sent = run(trim, enc, 16000, [80] * 6)
        self.assertAlmostEqual(sent[-1], 16000, delta=16000 * 0.04)
        self.assertAlmostEqual(trim.pace, 1.5)

    def test_frames_at_the_nominal_rate_are_left_alone(self):
        trim, enc = RateTrim(NOMINAL), Encoder()
        run(trim, enc, 16000, [120] * 6)
        self.assertEqual(trim.scale, 1.0)

    def test_a_flat_picture_is_brought_down(self):
        trim, enc = RateTrim(NOMINAL), Encoder(1.3)
        sent = run(trim, enc, 16000, [120] * 8)
        self.assertLess(sent[-1], 16000 * (1 + DEADBAND))  # within the deadband of the target
        self.assertGreater(sent[-1], 16000 * 0.96)

    def test_comes_back_up_when_the_flat_picture_gives_way(self):
        trim, enc = RateTrim(NOMINAL), Encoder(1.3)
        run(trim, enc, 16000, [120] * 8)
        enc.overshoot = 1.0
        sent = run(trim, enc, 16000, [120] * 6)
        self.assertEqual(trim.picture, 1.0)
        self.assertAlmostEqual(sent[-1], 16000, delta=16000 * 0.04)

    def test_never_raises_for_a_picture_that_spends_less(self):
        trim, enc = RateTrim(NOMINAL), Encoder(0.5)
        run(trim, enc, 16000, [120] * 8)
        self.assertEqual(trim.picture, 1.0)

    def test_a_still_screen_does_not_raise_the_figure(self):
        trim, enc = RateTrim(NOMINAL), Encoder()
        run(trim, enc, 16000, [2] * 6)
        self.assertEqual(trim.scale, 1.0)

    def test_motion_after_a_still_screen_starts_at_the_target(self):
        trim, enc = RateTrim(NOMINAL), Encoder()
        sent = run(trim, enc, 16000, [60] * 4 + [2] * 2 + [120])
        self.assertLessEqual(sent[-1], 16000 * 1.01)

    def test_small_frame_rate_wobble_leaves_the_encoder_alone(self):
        trim, enc = RateTrim(NOMINAL), Encoder()
        run(trim, enc, 16000, [60] * 4)
        changes = 0
        for fps in (58, 62, 57, 66, 60, 55):
            enc.window(trim, fps)
            changes += trim.tick() is not None
        self.assertEqual(changes, 0)

    def test_pace_is_capped(self):
        trim, enc = RateTrim(NOMINAL), Encoder()
        run(trim, enc, 16000, [25] * 4)
        self.assertEqual(trim.pace, PACE_LIMIT)

    def test_the_start_teaches_nothing(self):
        trim = RateTrim(NOMINAL)
        Encoder().window(trim, 120, start=True)
        trim.tick()
        self.assertEqual(trim.picture, 1.0)

    def test_a_target_change_inside_a_window_is_measured_right(self):
        trim, enc = RateTrim(NOMINAL), Encoder()
        run(trim, enc, 16000, [120] * 2)
        for kbps in (16000, 11200):  # flow control cuts the target halfway through the window
            for _ in range(120):
                trim.on_frame(kbps * 125 / NOMINAL, kbps)
        trim.tick()
        self.assertEqual(trim.picture, 1.0)

    def test_frames_left_out_before_the_encoder_do_not_raise_the_figure(self):
        trim, enc = RateTrim(NOMINAL), Encoder()
        for _ in range(4):  # 120 fps captured, half left out by the frame gate
            for i in range(int(NOMINAL * WINDOW_SECONDS)):
                trim.on_offered()
                if i % 2 == 0:
                    trim.on_frame(enc.kbps * 125 / NOMINAL, enc.kbps)
            trim.tick()
        self.assertEqual(trim.pace, 1.0)
        self.assertEqual(trim.scale, 1.0)

    def test_nothing_changes_while_the_gate_leaves_frames_out(self):
        trim, enc = RateTrim(NOMINAL), Encoder()
        run(trim, enc, 16000, [80] * 4)
        for _ in range(4):  # the gate passes 40 of the 116 frames captured a second, each costing double
            for i in range(int(116 * WINDOW_SECONDS)):
                trim.on_offered()
                if i % 3 == 0:
                    trim.on_frame(enc.kbps * 125 / NOMINAL * 2, enc.kbps)
            self.assertIsNone(trim.tick(hold=True))
        self.assertAlmostEqual(trim.pace, 1.5)
        self.assertEqual(trim.picture, 1.0)

    def test_picture_stays_within_limits(self):
        trim, enc = RateTrim(NOMINAL), Encoder(8.0)
        run(trim, enc, 16000, [120] * 30)
        self.assertEqual(trim.picture, PICTURE_LIMITS[0])

    def test_the_window_after_a_change_does_not_take_it_back(self):
        # The encoder sends almost nothing for a second after its bitrate changes, so the window after a change
        # reads as a picture that spends about half its budget. A flat picture, 1.3 times over, must be brought
        # down once and left there.
        trim, enc = RateTrim(NOMINAL), Encoder(1.3)
        changes, restarted = [], True
        for _ in range(12):
            frames = int(NOMINAL * WINDOW_SECONDS)
            for i in range(frames):
                starved = restarted and i < frames // 2
                trim.on_frame(enc.kbps * 125 / NOMINAL * (0.05 if starved else enc.overshoot), enc.kbps)
            scale = trim.tick()
            restarted = scale is not None
            if restarted:
                changes.append(round(scale, 2))
                enc.kbps = 16000 * scale
        self.assertEqual(changes, [0.8])

    def test_a_figure_of_nothing_teaches_nothing(self):
        trim = RateTrim(NOMINAL)
        Encoder().window(trim, 120, start=True)
        trim.tick()
        for _ in range(240):
            trim.on_frame(2000, 0)                            # the encoder was given 0 kbit/s: no budget to compare
        self.assertIsNone(trim.tick())
        self.assertEqual(trim.picture, 1.0)

    def test_an_empty_window(self):
        trim, enc = RateTrim(NOMINAL), Encoder()
        run(trim, enc, 16000, [60] * 4)
        self.assertAlmostEqual(trim.scale, 2.0)
        self.assertEqual(trim.tick(), 1.0)                    # no frames at all: a still screen, back to the target
        self.assertIsNone(trim.tick())

    def test_an_encoder_far_under_its_figure_is_left_alone(self):
        trim, enc = RateTrim(NOMINAL), Encoder(0.05)
        run(trim, enc, 16000, [120] * 8)
        self.assertEqual(trim.scale, 1.0)

    def test_frames_faster_than_the_nominal_rate(self):
        trim, enc = RateTrim(NOMINAL), Encoder()
        run(trim, enc, 16000, [150] * 4)
        self.assertEqual(trim.pace, 1.0)
        self.assertEqual(trim.scale, 1.0)

    def test_a_held_window_is_thrown_away_whole(self):
        # While the gate leaves frames out nothing is learned, and nothing of that window leaks into the next.
        trim, enc = RateTrim(NOMINAL), Encoder()
        run(trim, enc, 16000, [120] * 3)
        for _ in range(240):
            trim.on_offered()
        for _ in range(60):
            trim.on_frame(enc.kbps * 125 / NOMINAL * 4, enc.kbps)
        self.assertIsNone(trim.tick(hold=True))
        self.assertEqual((trim.bytes, trim.budget, trim.frames, trim.offered), (0, 0.0, 0, 0))
        run(trim, enc, 16000, [120] * 2)
        self.assertEqual(trim.scale, 1.0)


if __name__ == "__main__":
    unittest.main()
