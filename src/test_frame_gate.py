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
    def test_starting_below_the_maximum_leaves_room_to_rise(self):
        gate = FrameGate(16000, start_kbps=4000)
        self.assertEqual((gate.target_kbps, gate.level_kbps), (4000, 8000))
        self.assertIsNone(gate.update(4000, 0), "the level is already where update() would put it")
        self.assertIsNone(gate.update(6000, 1), "a rise within the level is no restart")
        self.assertEqual(FrameGate(16000, start_kbps=12000).level_kbps, 16000, "never above the maximum")
        gate = FrameGate(16000)
        self.assertEqual((gate.target_kbps, gate.level_kbps), (16000, 16000), "no start given: as before")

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

    def ramp(self, gate, target, t, top=16000):
        """Flow control's ramp from target: 8 percent every half second. Returns the level changes."""
        changes = []
        while target < top:
            target = min(top, int(target * 1.08 + 50))
            t += 0.5
            change = gate.update(target, t)
            if change:
                changes.append((change, target))
        return changes

    def test_a_ramp_from_a_low_level_doubles_it_each_time(self):
        # After a deep cut the target passes the lowered level long before the link is known to carry the full
        # bitrate. Each rise leaves the target at half the level, never at a sixteenth of it.
        gate = FrameGate(16000)
        hold(gate, 500, 3)
        self.assertEqual(gate.level_kbps, 1000)
        changes = self.ramp(gate, 500, 10.0)
        self.assertEqual([level for level, _ in changes][-1], 16000)
        self.assertEqual(len(changes), 4)
        for level, target in changes:
            self.assertLessEqual(level, target * 2)
        self.assertFalse(gate.gating)

    def test_a_target_that_stops_under_the_new_level_leaves_it_there(self):
        # A link that carries 3500: the target passes the level of 2000 and then goes up and down under the new one.
        gate = FrameGate(16000)
        hold(gate, 1000, 3)
        self.assertEqual(self.ramp(gate, 1000, 10.0, top=3500), [(4312, 2156)])
        t, changes = 30.0, []
        for _ in range(10):                                   # cut to 0.7, climb back, for a minute
            changes += [gate.update(2450, t + i / 4) for i in range(8)]
            changes += [c for c, _ in self.ramp(gate, 2450, t + 2, top=3500)]
            t += 6
        self.assertEqual([c for c in changes if c], [])

    def test_the_cost_of_a_frame_follows_the_level(self):
        # Frames cost the encoder's budget, 1/120 s of its level. Right after the level changes, the gate must
        # let through what the target allows at the new cost, not at the cost it learned at the old level.
        gate = FrameGate(16000)
        hold(gate, 1000, 3)                                   # level 2000
        cost = lambda _gap: gate.level_kbps / 120             # noqa: E731
        stream(gate, 60, 2, cost, start=3)
        self.assertEqual(gate.update(2100, 5.0), 4200)
        sent, t = 0.0, 5.0
        for i in range(30):                                   # the first half second at the new level
            if gate.offer(t + i / 60):
                sent += gate.level_kbps / 120
                gate.on_encoded(gate.level_kbps / 120 * 125, key=False)
        self.assertLess(sent / 0.5, 2100 * 1.25)

    def test_a_still_screen_passes_every_repeat(self):
        # The capture repeats a still screen every 200 ms while frames are being left out. Each repeat goes.
        gate = FrameGate(16000)
        stream(gate, 80, 1, 200)
        gate.update(500, 1)
        self.assertTrue(all(gate.offer(2 + i * 0.2) for i in range(20)))
        self.assertEqual(gate.dropped, 0)

    def test_a_target_of_nothing(self):
        gate = FrameGate(16000)
        stream(gate, 80, 1, 200)
        self.assertIsNone(gate.update(0, 1))
        self.assertEqual(hold(gate, 0, 2, start=1.25), [500])  # the level stops at the minimum
        passed = sum(gate.offer(4 + i / 80) for i in range(80))
        self.assertLessEqual(passed, 11)                      # only the frame every 100 ms that always goes
        self.assertGreaterEqual(passed, 9)

    def test_frames_of_no_size_and_no_frames_yet(self):
        gate = FrameGate(16000)
        gate.update(4000, 0)
        self.assertIsNone(gate.rate)
        self.assertTrue(all(gate.offer(i / 80) for i in range(80)))   # nothing known about a frame's cost: all go
        gate.on_encoded(0, key=False)
        self.assertIsNone(gate.rate)
        self.assertTrue(gate.offer(1.0))

    def test_a_long_gap_saves_up_no_more_than_the_burst(self):
        gate = FrameGate(16000)
        stream(gate, 80, 1, 200)
        gate.update(4000, 1)                                  # 20 frames a second at 200 kbit a frame
        gate.offer(1.0)
        passed = sum(gate.offer(3600 + i / 80) for i in range(8))     # an hour later, 8 frames in 100 ms
        self.assertLessEqual(passed, 4)


if __name__ == "__main__":
    unittest.main()
