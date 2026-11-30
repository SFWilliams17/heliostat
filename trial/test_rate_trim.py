#!/usr/bin/env python3
"""Unit tests for rate_trim.py, with a simulated encoder. Run: python3 test_rate_trim.py"""
import unittest

from rate_trim import LIMITS, WINDOW_SECONDS, RateTrim


class Encoder:
    """Sends `factor` times the bitrate it is given, as the 780M's VA encoders do on a given picture."""

    def __init__(self, factor):
        self.factor = factor
        self.kbps = 0

    def window(self, trim, fps):
        frames = int(fps * WINDOW_SECONDS)
        size = self.kbps * self.factor * 1000 / 8 * WINDOW_SECONDS / frames if frames else 0
        for _ in range(frames):
            trim.on_frame(size)


def run(factor, target, windows=12, fps=60):
    """Drive the trim the way sender_ws.py does; return the kbit/s really sent in the last window."""
    trim, enc = RateTrim(), Encoder(factor)
    enc.kbps = target
    for _ in range(windows):
        enc.window(trim, fps)
        if trim.tick(target) is not None:
            enc.kbps = target * trim.scale
            trim.restart()
    return enc.kbps * factor, trim


class RateTrimTest(unittest.TestCase):
    def test_never_raises_for_a_picture_that_needs_fewer_bits(self):
        _, trim = run(0.2, 16000)
        self.assertEqual(trim.scale, 1.0)

    def test_comes_back_up_when_a_flat_picture_gives_way(self):
        trim, enc = RateTrim(), Encoder(1.3)
        enc.kbps = 16000
        for factor in (1.3,) * 12 + (0.2,) * 12:
            enc.factor = factor
            enc.window(trim, 60)
            if trim.tick(16000) is not None:
                enc.kbps = 16000 * trim.scale
                trim.restart()
        self.assertEqual(trim.scale, 1.0)

    def test_reaches_target_when_encoder_overshoots(self):
        sent, _ = run(1.3, 16000)
        self.assertAlmostEqual(sent, 16000, delta=16000 * 0.04)

    def test_leaves_an_accurate_encoder_alone(self):
        _, trim = run(1.0, 16000)
        self.assertEqual(trim.scale, 1.0)

    def test_learns_nothing_from_few_frames(self):
        _, trim = run(1.3, 16000, fps=5)
        self.assertEqual(trim.scale, 1.0)

    def test_ignores_a_window_whose_frame_rate_jumped(self):
        trim = RateTrim()
        enc = Encoder(1.3)
        enc.kbps = 16000
        enc.window(trim, 30)
        self.assertIsNone(trim.tick(16000))
        enc.window(trim, 60)
        self.assertIsNone(trim.tick(16000))

    def test_one_window_moves_the_scale_at_most_a_quarter(self):
        trim = RateTrim()
        enc = Encoder(10)
        enc.kbps = 16000
        enc.window(trim, 60)
        trim.tick(16000)
        enc.window(trim, 60)
        self.assertEqual(trim.tick(16000), 0.8)

    def test_scale_stays_within_limits(self):
        _, trim = run(8.0, 16000, windows=40)
        self.assertGreaterEqual(trim.scale, LIMITS[0])
        self.assertLess(trim.scale, LIMITS[0] * 1.05)


if __name__ == "__main__":
    unittest.main()
