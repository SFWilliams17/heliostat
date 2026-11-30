#!/usr/bin/env python3
"""Unit tests for flow_control.py, with a simulated link. Run: python3 test_flow_control.py"""
import unittest

from flow_control import FlowControl, TICK_SECONDS


class Link:
    """A link with a fixed one-way delay and a capacity in kbit/s; acknowledgements come straight back."""

    def __init__(self, delay_ms, kbps):
        self.delay = delay_ms / 1000
        self.kbps = kbps
        self.free_at = 0.0

    def deliver(self, now, size):
        start = max(now, self.free_at)
        self.free_at = start + size * 8 / (self.kbps * 1000)
        return self.free_at + 2 * self.delay  # acknowledgement arrives back


def run(flow, link, seconds, fps=60, start=0.0):
    """Send frames sized for the current target rate; return (worst backlog ms, frames skipped, end time)."""
    now, frame_id, pending, worst, skipped = start, 0, [], 0.0, 0
    end = start + seconds
    next_tick = start
    while now < end:
        size = int(flow.target_kbps * 1000 / 8 / fps)
        key = frame_id % 120 == 0
        skip, _ = flow.should_skip(key, now)
        if skip:
            skipped += 1
        else:
            frame_id += 1
            flow.on_send(frame_id, size, now)
            pending.append((link.deliver(now, size), frame_id))
        for at, fid in [p for p in pending if p[0] <= now]:
            flow.on_ack(fid, at)
        pending = [p for p in pending if p[0] > now]
        worst = max(worst, flow.backlog_ms(now))
        if now >= next_tick:
            flow.tick(now)
            next_tick += TICK_SECONDS
        now += 1 / fps
    return worst, skipped, now


class FlowControlTest(unittest.TestCase):
    def test_fast_link_keeps_full_rate(self):
        flow = FlowControl(8000)
        worst, skipped, _ = run(flow, Link(5, 50000), 10)
        self.assertEqual(flow.target_kbps, 8000)
        self.assertEqual(skipped, 0)
        self.assertLess(worst, 60)

    def test_slow_link_brings_rate_under_capacity(self):
        flow = FlowControl(8000)
        link = Link(15, 3000)
        _, _, t = run(flow, link, 15)
        self.assertLessEqual(flow.target_kbps, 3000)
        # After settling, the backlog stays short.
        worst, _, _ = run(flow, link, 10, start=t)
        self.assertLess(worst, 300)

    def test_skips_when_backlog_is_long_and_resumes_on_key_frame(self):
        flow = FlowControl(8000)
        now = 0.0
        flow.on_send(1, 10000, now)
        skip, _ = flow.should_skip(False, now + 0.5)       # 500 ms backlog
        self.assertTrue(skip)
        flow.on_ack(1, now + 0.6)                           # backlog clears
        skip, ask = flow.should_skip(False, now + 0.61)     # delta frame: still skipped, key frame requested
        self.assertTrue(skip)
        self.assertTrue(ask)
        skip, ask = flow.should_skip(False, now + 0.62)
        self.assertTrue(skip)
        self.assertFalse(ask)                               # asked only once
        skip, _ = flow.should_skip(True, now + 0.63)        # key frame goes out
        self.assertFalse(skip)

    def test_lost_ack_does_not_stall_the_stream(self):
        flow = FlowControl(8000)
        flow.on_send(1, 10000, 0.0)
        flow.on_send(2, 10000, 0.016)                       # the ack for 2 is lost; 1 is acked
        flow.on_ack(1, 0.05)
        skip, _ = flow.should_skip(False, 0.5)              # backlog from frame 2: skipping, nothing more is sent
        self.assertTrue(skip)
        flow.on_done(2)                                     # the page's repeated "done through 2"
        self.assertEqual(flow.backlog_ms(0.6), 0.0)
        skip, ask = flow.should_skip(False, 0.6)
        self.assertTrue(ask)                                # asks for a key frame to resume
        skip, _ = flow.should_skip(True, 0.62)
        self.assertFalse(skip)

    def test_rate_recovers_after_congestion(self):
        flow = FlowControl(8000)
        link = Link(10, 2000)
        _, _, t = run(flow, link, 10)
        low = flow.target_kbps
        link.kbps = 50000
        run(flow, link, 30, start=t)
        self.assertGreater(flow.target_kbps, low * 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
