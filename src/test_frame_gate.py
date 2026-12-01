#!/usr/bin/env python3
"""Unit tests for frame_gate.py, with a simulated encoder. Run: python3 test_frame_gate.py"""
import unittest

from frame_gate import IDLE_PASS_SECONDS, LOW_SECONDS, VERY_LOW_SECONDS, FrameGate


def stream(gate, offered_fps, seconds, frame_kbit, start=0.0):
    """Offer frames; each one let through is encoded at frame_kbit (a number, or a function of the time since the
    last frame encoded). Returns kbit/s sent over the last half."""
    sent, last = [], None
    for i in range(int(offered_fps * seconds)):
        now = start + i / offered_fps
        if gate.offer(now):
            gap = now - last if last is not None else 1 / offered_fps
            last = now
            kbit = frame_kbit(gap) if callable(frame_kbit) else frame_kbit
            gate.on_encoded(kbit * 1000 / 8, key=False)
            sent.append((now, kbit))
    half = start + seconds / 2
    return sum(k for t, k in sent if t >= half) / (seconds / 2)


def hold(gate, target, seconds, start=0.0):
    """Flow control ticks every 0.25 s at one target; return the level changes."""
    changes = [gate.update(target, start + i / 4) for i in range(int(seconds * 4))]
    return [c for c in changes if c is not None]


class FrameGateTest(unittest.TestCase):
    def test_everything_passes_at_the_full_target(self):
        gate = FrameGate(16000)
        self.assertIsNone(gate.update(16000, 0))
        self.assertAlmostEqual(stream(gate, 80, 4, 200), 16000, delta=1)

    def test_a_cut_is_met_without_changing_the_encoder(self):
        for target in (13600, 11200, 7840):
            gate = FrameGate(16000)
            stream(gate, 80, 1, 200)
            self.assertIsNone(gate.update(target, 1))
            self.assertAlmostEqual(stream(gate, 80, 4, 200, start=1), target, delta=target * 0.03)

    def test_frames_that_cost_more_when_fewer_are_sent_are_allowed_for(self):
        gate = FrameGate(16000)
        stream(gate, 80, 1, 200)
        gate.update(7000, 1)
        # A frame costs more the longer since the last one: double at 20 fps.
        cost = lambda gap: 200 * (gap * 80) ** 0.5  # noqa: E731
        self.assertAlmostEqual(stream(gate, 110, 6, cost, start=1), 7000, delta=7000 * 0.05)

    def test_a_frame_after_a_pause_always_goes(self):
        gate = FrameGate(16000)
        stream(gate, 80, 1, 200)
        gate.update(1000, 1)
        for i in range(10):  # a key pressed every 150 ms
            self.assertTrue(gate.offer(2 + i * (IDLE_PASS_SECONDS + 0.05)))

    def test_a_short_dip_keeps_the_level(self):
        gate = FrameGate(16000)
        self.assertEqual(hold(gate, 5000, LOW_SECONDS - 0.5), [])
        self.assertEqual(hold(gate, 16000, 1, start=LOW_SECONDS), [])

    def test_a_lasting_cut_lowers_the_level_once_with_room_to_climb(self):
        gate = FrameGate(16000)
        self.assertEqual(hold(gate, 5000, LOW_SECONDS + 3), [10000])

    def test_a_deep_cut_lowers_the_level_sooner(self):
        gate = FrameGate(16000)
        self.assertEqual(hold(gate, 2000, VERY_LOW_SECONDS + 0.5), [4000])

    def test_a_rising_target_keeps_the_level(self):
        gate = FrameGate(16000)
        hold(gate, 3000, 0.75)
        target, changes, t = 3000, [], 1.0
        while target < 16000:  # flow control's ramp: 8 percent every half second
            target = min(16000, int(target * 1.08 + 50))
            for tick in (t, t + 0.25):
                change = gate.update(target, tick)
                if change:
                    changes.append(change)
            t += 0.5
        self.assertEqual(changes, [])

    def test_a_ramp_from_a_lowered_level_costs_one_change(self):
        gate = FrameGate(16000)
        hold(gate, 5000, LOW_SECONDS + 1)
        target, changes, t = 5000, [], 10.0
        while target < 16000:
            target = min(16000, int(target * 1.08 + 50))
            t += 0.5
            change = gate.update(target, t)
            if change:
                changes.append(change)
        self.assertEqual(changes, [16000])
        self.assertFalse(gate.gating)

    def test_never_below_the_minimum(self):
        gate = FrameGate(16000, min_kbps=500)
        hold(gate, 500, 20)
        self.assertEqual(gate.level_kbps, 1000)


if __name__ == "__main__":
    unittest.main()
