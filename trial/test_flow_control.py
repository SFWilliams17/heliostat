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
    now, frame_id, pending, worst, skipped = start, flow.last_id, [], 0.0, 0   # ids go on from an earlier run
    end = start + seconds
    next_tick, asked = start, False
    while now < end:
        size = int(flow.target_kbps * 1000 / 8 / fps)
        key = frame_id % 120 == 0 or asked
        skip, ask = flow.should_skip(key, now)
        asked = asked or ask
        if skip:
            skipped += 1
        else:
            frame_id += 1
            asked = False
            flow.on_send(frame_id, size, now, key=key)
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
        self.assertLessEqual(flow.target_kbps, 1.05 * 3000)   # the ramp probes a little past the link before it cuts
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

    def test_a_skip_on_a_still_screen_asks_for_its_key_frame_from_the_tick(self):
        # No frame reaches should_skip once the screen is still: the tick must ask, or the skip never ends.
        flow = FlowControl(8000)
        flow.on_send(1, 10000, 0.0)
        skip, _ = flow.should_skip(False, 0.5)
        self.assertTrue(skip)
        self.assertFalse(flow.key_frame_due(0.55))          # backlog still standing
        flow.on_ack(1, 0.6)
        self.assertTrue(flow.key_frame_due(0.61))
        self.assertFalse(flow.key_frame_due(0.62))          # asked: not again at once
        skip, ask = flow.should_skip(False, 0.63)
        self.assertTrue(skip)
        self.assertFalse(ask)                               # should_skip shares the request
        self.assertTrue(flow.key_frame_due(10.0))           # the key frame never came: ask again
        skip, _ = flow.should_skip(True, 10.1)
        self.assertFalse(skip)
        self.assertFalse(flow.key_frame_due(10.2))          # skip over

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


def stream_into(flow, link_kbps, seconds, start=0.0, fps=60, delay=0.015, first_id=1, tick=True):
    """Frames at the flow's target into a link of link_kbps with a queue; returns (end time, next id)."""
    now, fid, free_at, acks, next_tick, key = start, first_id, start, [], start, False
    while now < start + seconds:
        size = int(flow.target_kbps * 125 / fps)
        skip, ask = flow.should_skip(key, now)
        key = key or ask
        if not skip:
            flow.on_send(fid, size, now, key=key)
            key = False
            free_at = max(now, free_at) + size * 8 / (link_kbps * 1000)
            acks.append((free_at + 2 * delay, fid))
            fid += 1
        for at, a in [x for x in acks if x[0] <= now]:
            flow.on_ack(a, at)
        acks = [x for x in acks if x[0] > now]
        if tick and now >= next_tick:
            flow.tick(now)
            next_tick += TICK_SECONDS
        now += 1 / fps
    return now, fid


class SmallLinkDecisionsTest(unittest.TestCase):
    def test_a_cut_aims_at_what_the_link_delivers(self):
        flow = FlowControl(16000)
        t, fid = stream_into(flow, 50000, 3)
        t, fid = stream_into(flow, 3000, 3, start=t, first_id=fid)
        # Not 16000 x 0.7 x 0.7 ... to the floor: near 85 percent of the 3000 the link carries.
        self.assertGreater(flow.target_kbps, 0.6 * 3000)
        self.assertLess(flow.target_kbps, 3000)
        self.assertLessEqual(flow.decreases, 3)

    def test_no_second_cut_while_the_old_queue_drains(self):
        flow = FlowControl(16000)
        t, fid = stream_into(flow, 50000, 3)
        flow.link_kbps, flow.link_at = 3000, t
        # A queue is there, and the first cut has been made at the right rate.
        flow._cut(2550, t)
        cuts = flow.decreases
        # For the next second the acknowledgements still show the old queue, while the link delivers 3000.
        for i in range(40):
            now = t + i * 0.025
            flow.recent_ms = 300 - i * 5
            flow.delivered.append((now, 3000 * 125 * 0.025))
            flow.tick(now) if i % 10 == 0 else None
        self.assertEqual(flow.decreases, cuts)

    def test_a_key_frame_on_a_fast_link_is_not_a_queue(self):
        flow = FlowControl(4000)
        t, fid = stream_into(flow, 100000, 3)
        # A key frame ten times a delta frame: modelled at the target it takes 100 ms to send; the link sends it in 1.
        flow.on_send(fid, 83000, t)
        flow.on_ack(fid, t + 0.031)
        for i in range(1, 6):
            flow.on_send(fid + i, 8300, t + i / 60)
            flow.on_ack(fid + i, t + i / 60 + 0.031)
        self.assertLess(flow.queue_ms(), 10)
        self.assertIsNone(flow.tick(t + 0.2))

    def test_skip_is_predicted_from_the_link_rate(self):
        flow = FlowControl(16000)
        flow.link_kbps, flow.link_at = 1000, 0.0
        for i in range(10):                       # 10 frames of 10 KB: 800 ms at 1000 kbit/s
            flow.on_send(i + 1, 10000, i * 0.01)
        skip, _ = flow.should_skip(False, 0.1)    # the oldest is only 100 ms old
        self.assertTrue(skip)

    def test_a_key_frame_in_flight_does_not_start_a_skip(self):
        flow = FlowControl(2000)
        flow.link_kbps, flow.link_at = 2000, 0.0
        flow.on_send(1, 75000, 0.0, key=True)     # 300 ms on this link; skipping would only queue another
        flow.on_send(2, 4000, 0.02)
        skip, _ = flow.should_skip(False, 0.05)
        self.assertFalse(skip)

    def test_the_skip_limit_allows_for_the_key_frame_that_ends_it(self):
        flow = FlowControl(1000)
        flow.link_kbps, flow.link_at = 1000, 0.0
        flow.on_send(1, 25000, 0.0, key=True)     # a key frame is 200 ms of this target
        flow.on_ack(1, 0.25)
        self.assertGreaterEqual(flow.skip_limit_ms(), 2 * 200)

    def test_frames_lost_whole_do_not_stall_a_skip(self):
        flow = FlowControl(8000)
        flow.on_send(1, 5000, 0.0)
        flow.on_send(2, 5000, 0.016)              # both lost whole: never acknowledged, never reported
        skip, _ = flow.should_skip(False, 0.5)
        self.assertTrue(skip)
        skip, ask = flow.should_skip(False, 1.2)  # nothing came back for over a second: given up
        self.assertTrue(skip)
        self.assertTrue(ask)
        skip, _ = flow.should_skip(True, 1.25)
        self.assertFalse(skip)
        self.assertEqual(flow.given_up, 2)

    def test_raise_is_slow_below_the_last_link_rate_and_fast_past_it(self):
        flow = FlowControl(16000, start_kbps=2000)
        flow.link_kbps, flow.link_at = 3000, 0.0
        t, _ = stream_into(flow, 100000, 3)
        slow = flow.target_kbps
        self.assertLess(slow, 3000 * 1.1)
        t, _ = stream_into(flow, 100000, 10, start=t, first_id=10000)  # 3000 to 16000 in about 7 s
        self.assertEqual(flow.target_kbps, 16000)

    def test_skipping_asks_again_until_a_key_frame_comes(self):
        flow = FlowControl(8000)
        flow.on_send(1, 10000, 0.0)
        skip, _ = flow.should_skip(False, 0.5)    # backlog: skipping
        self.assertTrue(skip)
        flow.on_ack(1, 0.55)
        skip, ask = flow.should_skip(False, 0.6)
        self.assertTrue(skip and ask)
        skip, ask = flow.should_skip(False, 0.7)
        self.assertTrue(skip and not ask)
        skip, ask = flow.should_skip(False, 1.1)  # the key frame never came: ask again
        self.assertTrue(skip and ask)

    def test_a_queue_that_stands_does_not_become_the_floor(self):
        flow = FlowControl(16000, start_kbps=1000)
        flow.on_send(1, 100, 0.0)
        flow.on_ack(1, 0.3)                       # the first frame already waited in a queue: 300 ms
        for i in range(2, 600):                   # and the queue grows to 2 s and stands for 30 s
            at = i * 0.05
            flow.on_send(i, 100, at)
            flow.on_ack(i, at + min(2.0, 0.3 + i * 0.01))
        self.assertLess(flow.floor_ms(), 500)
        self.assertGreater(flow.queue_ms(), 1500)

    def test_the_floor_follows_a_slower_route_in_time(self):
        flow = FlowControl(16000, start_kbps=1000)
        for i in range(1, 2000):                  # 20 ms, then 80 ms from 10 s on
            at = i * 0.02
            flow.on_send(i, 100, at)
            flow.on_ack(i, at + (0.02 if at < 10 else 0.08))
        self.assertGreater(flow.floor_ms(), 75)

    def test_the_loss_limit_holds_while_losses_go_on_and_goes_once_they_stop(self):
        flow = FlowControl(16000, start_kbps=2000)
        t, fid = stream_into(flow, 100000, 2)
        for _ in range(8):                        # a frame lost every 0.8 s for 6.4 s
            flow.note_loss(t)
            t, fid = stream_into(flow, 100000, 0.8, start=t, first_id=fid)
        limit = flow.loss_kbps
        self.assertIsNotNone(limit)
        self.assertLessEqual(flow.target_kbps, limit)
        t, fid = stream_into(flow, 100000, 30, start=t, first_id=fid)
        self.assertIsNone(flow.loss_kbps)
        self.assertEqual(flow.target_kbps, 16000)

    def test_key_frame_send_time_uses_the_link_or_the_top_rate(self):
        flow = FlowControl(16000, start_kbps=500)
        self.assertLess(flow.key_send_seconds(90000), 0.1)   # no limit seen: not 1.4 s at the target
        flow.link_kbps, flow.link_at = 1000, 0.0
        self.assertAlmostEqual(flow.key_send_seconds(90000), 0.72)


if __name__ == "__main__":
    unittest.main(verbosity=2)
