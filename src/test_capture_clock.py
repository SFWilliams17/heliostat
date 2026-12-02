#!/usr/bin/env python3
"""capture_clock.py: running time of two pipelines on one clock."""
import unittest
from unittest import mock

import capture_clock


def pipe(clock_ns, base_ns):
    p = mock.Mock()
    p.get_clock.return_value.get_time.return_value = clock_ns
    p.get_base_time.return_value = base_ns
    return p


class AnchorTest(unittest.TestCase):
    def test_two_pipelines_captured_at_the_same_moment_get_the_same_timestamp(self):
        now = capture_clock.EPOCH_NS + 5_000_000_000
        video, audio = capture_clock.Anchor(), capture_clock.Anchor()
        with mock.patch("time.monotonic_ns", return_value=now):
            # Different clocks and base times; both buffers were captured 30 ms before now.
            v = video.us(pipe(900_000_000_000, 100_000_000_000), 800_000_000_000 - 30_000_000)
            a = audio.us(pipe(7_000_000_000, 2_000_000_000), 5_000_000_000 - 30_000_000)
        self.assertAlmostEqual(v, a)
        self.assertAlmostEqual(v, (now - capture_clock.EPOCH_NS - 30_000_000) / 1000)

    def test_steps_are_the_pipelines_own_once_anchored(self):
        anchor, p = capture_clock.Anchor(), pipe(10_000_000_000, 0)
        first = anchor.us(p, 9_000_000_000)
        p.get_clock.return_value.get_time.return_value = 99_000_000_000   # a later, jittery reading is not used
        self.assertAlmostEqual(anchor.us(p, 9_010_000_000) - first, 10_000)

    def test_a_new_pipeline_or_a_reset_is_anchored_again(self):
        anchor = capture_clock.Anchor()
        with mock.patch("time.monotonic_ns", return_value=capture_clock.EPOCH_NS + 1_000_000_000):
            anchor.us(pipe(10_000_000_000, 0), 10_000_000_000)
            self.assertAlmostEqual(anchor.us(pipe(5_000_000, 0), 5_000_000), 1_000_000)
        self.assertIsNone(capture_clock.Anchor().us(mock.Mock(get_clock=mock.Mock(return_value=None)), 0))


if __name__ == "__main__":
    unittest.main()
