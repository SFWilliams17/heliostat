"""Tests for idle_boost.py (and FrameGate.set_max, which applies its ceiling)."""
import unittest

import idle_boost
from flow_control import FlowControl
from frame_gate import FrameGate
from idle_boost import IdleBoost, flow_clear

TICK = 0.25


def run(boost, start, end, **facts):
    """Tick from start to end; returns the ceilings returned, with their times."""
    changes = []
    t = start
    while t < end - 1e-9:
        ceiling = boost.update(t, **facts)
        if ceiling is not None:
            changes.append((round(t, 2), ceiling))
        t += TICK
    return changes


class IdleBoostTest(unittest.TestCase):
    def test_boosts_after_idle_with_a_moving_clear_stream(self):
        boost = IdleBoost(16000, 32000)
        changes = run(boost, 0.0, 10.0)
        self.assertEqual(len(changes), 1)
        at, ceiling = changes[0]
        self.assertEqual(ceiling, 32000)
        self.assertGreaterEqual(at, idle_boost.IDLE_SECONDS)
        self.assertTrue(boost.boosted)

    def test_input_keeps_it_from_starting(self):
        boost = IdleBoost(16000, 32000)
        t = 0.0
        while t < 20.0:
            if int(t * 4) % 12 == 0:   # a nudge every 3 s
                boost.on_input(t)
            self.assertIsNone(boost.update(t))
            t += TICK

    def test_still_screen_gets_no_boost(self):
        # A restart on a still screen leaves its key frame to the next change: likely the first input.
        boost = IdleBoost(16000, 32000)
        self.assertEqual(run(boost, 0.0, 30.0, moving=False), [])

    def test_trouble_on_the_link_holds_it_back(self):
        boost = IdleBoost(16000, 32000)
        self.assertEqual(run(boost, 0.0, 30.0, clear=False), [])
        # Clear again: it waits CLEAR_SECONDS first.
        changes = run(boost, 30.0, 40.0)
        self.assertEqual(len(changes), 1)
        self.assertGreaterEqual(changes[0][0], 30.0 + idle_boost.CLEAR_SECONDS)

    def test_a_measured_link_limits_the_ceiling(self):
        boost = IdleBoost(16000, 32000)
        self.assertEqual(run(boost, 0.0, 10.0, link_kbps=30000), [(5.0, 25500)])
        small = IdleBoost(16000, 32000)
        self.assertEqual(run(small, 0.0, 30.0, link_kbps=19000), [])   # 0.85 x 19000 is not 1.1 x 16000

    def test_one_input_does_not_end_it(self):
        boost = IdleBoost(16000, 32000)
        run(boost, 0.0, 10.0)
        boost.on_input(10.0)
        self.assertEqual(run(boost, 10.0, 30.0), [])
        self.assertTrue(boost.boosted)

    def test_input_with_gaps_does_not_end_it(self):
        boost = IdleBoost(16000, 32000)
        run(boost, 0.0, 10.0)
        t = 10.0
        while t < 20.0:   # a click every 1.5 s: never SUSTAINED_SECONDS without a gap
            if abs(t % 1.5) < 1e-9:
                boost.on_input(t)
            self.assertIsNone(boost.update(t))
            t += TICK

    def test_sustained_input_ends_it(self):
        boost = IdleBoost(16000, 32000)
        run(boost, 0.0, 10.0)
        t, ended = 10.0, None
        while t < 15.0 and ended is None:
            boost.on_input(t)   # input every tick
            if boost.update(t) is not None:
                ended = t
            t += TICK
        self.assertIsNotNone(ended)
        self.assertAlmostEqual(ended - 10.0, idle_boost.SUSTAINED_SECONDS, delta=TICK)
        self.assertFalse(boost.boosted)
        self.assertEqual(boost.ends["input"], 1)
        # And it comes back after IDLE_SECONDS without input (and the waits of a fresh start).
        changes = run(boost, t, t + 15.0)
        self.assertEqual(len(changes), 1)
        self.assertGreaterEqual(changes[0][0] - (t - TICK), idle_boost.IDLE_SECONDS)

    def test_drop_on_first_input(self):
        boost = IdleBoost(16000, 32000, drop="input")
        run(boost, 0.0, 10.0)
        boost.on_input(10.0)
        self.assertEqual(boost.update(10.0), 16000)

    def test_a_cut_ends_it_and_the_next_try_waits(self):
        boost = IdleBoost(16000, 32000)
        run(boost, 0.0, 10.0)
        self.assertEqual(boost.update(10.0, cut=True), 16000)
        self.assertEqual(boost.ends["cut"], 1)
        changes = run(boost, 10.25, 100.0)
        self.assertEqual(len(changes), 1)
        self.assertGreaterEqual(changes[0][0], 10.0 + idle_boost.FAILED_WAIT_SECONDS)
        # A second failure waits twice as long.
        failed_at = changes[0][0] + 1
        boost.update(failed_at, cut=True)
        changes = run(boost, failed_at + TICK, failed_at + 200.0)
        self.assertGreaterEqual(changes[0][0], failed_at + 2 * idle_boost.FAILED_WAIT_SECONDS)

    def test_a_viewer_just_connected_counts_as_input(self):
        boost = IdleBoost(16000, 32000)
        self.assertEqual(run(boost, 100.0, 100.0 + idle_boost.IDLE_SECONDS - TICK), [])

    def test_stats(self):
        boost = IdleBoost(16000, 32000)
        run(boost, 0.0, 10.0)
        stats = boost.stats(10.0)
        self.assertEqual((stats["on"], stats["ceilingKbps"], stats["boosts"]), (True, 32000, 1))


class FlowClearTest(unittest.TestCase):
    def test_flow_at_its_ceiling_with_no_queue_is_clear(self):
        flow = FlowControl(16000)
        self.assertTrue(flow_clear(flow, 0.0))

    def test_cut_draining_skipping_or_loss_is_not(self):
        flow = FlowControl(16000)
        flow.target_kbps = 12000
        self.assertFalse(flow_clear(flow, 0.0))
        flow = FlowControl(16000)
        flow.draining = True
        self.assertFalse(flow_clear(flow, 0.0))
        flow = FlowControl(16000)
        flow.skipping = True
        self.assertFalse(flow_clear(flow, 0.0))
        flow = FlowControl(16000)
        flow.note_loss(10.0)
        self.assertFalse(flow_clear(flow, 11.0))
        self.assertTrue(flow_clear(flow, 10.0 + idle_boost.CLEAR_SECONDS))

    def test_no_flow_control_is_clear(self):
        self.assertTrue(flow_clear(None, 0.0))


class GateCeilingTest(unittest.TestCase):
    def test_up_and_down(self):
        gate = FrameGate(16000)
        gate.frame_kbit = 100.0
        self.assertEqual(gate.set_max(32000, 32000), 32000)
        self.assertFalse(gate.gating)
        self.assertAlmostEqual(gate.frame_kbit, 200.0)
        self.assertEqual(gate.set_max(16000, 16000), 16000)
        self.assertFalse(gate.gating)
        self.assertIsNone(gate.set_max(16000, 16000))

    def test_down_below_a_cut_target_gates(self):
        gate = FrameGate(16000)
        gate.set_max(32000, 32000)
        self.assertEqual(gate.set_max(16000, 10000), 16000)   # flow control cut to 10000: the gate leaves frames out
        self.assertTrue(gate.gating)


if __name__ == "__main__":
    unittest.main()
