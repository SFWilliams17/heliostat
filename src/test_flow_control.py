#!/usr/bin/env python3
"""Unit tests for flow_control.py, with a simulated link. Run: python3 test_flow_control.py"""
import random
import unittest

from flow_control import FlowControl, TICK_SECONDS


class Link:
    """A link with a fixed one-way delay and a capacity in kbit/s; acknowledgements come straight back. It keeps the
    frames on their way and the stream's frame numbering, so one stream can run over it in several stretches."""

    def __init__(self, delay_ms, kbps):
        self.delay = delay_ms / 1000
        self.kbps = kbps
        self.free_at = 0.0
        self.pending = []          # (acknowledged at, frame id, sent at)
        self.frame_id = 0
        self.since_key = None      # frames since the last key frame (None: none sent yet)
        self.key_asked = False

    def deliver(self, now, size):
        start = max(now, self.free_at)
        self.free_at = start + size * 8 / (self.kbps * 1000)
        return self.free_at + 2 * self.delay  # acknowledgement arrives back


def run(flow, link, seconds, fps=60, start=0.0, key_scale=1, key_every=120):
    """Send frames sized for the current target rate, key frames key_scale times that, every key_every frames and
    whenever flow control asks for one. Returns (worst delay ms of any frame from send to acknowledgement, frames
    skipped, end time, mean target kbit/s)."""
    now, worst, skipped = start, 0.0, 0
    end = start + seconds
    next_tick = start
    targets = []
    while now < end:
        key = link.key_asked or link.since_key is None or link.since_key >= key_every
        size = int(flow.target_kbps * 1000 / 8 / fps) * (key_scale if key else 1)
        skip, ask = flow.should_skip(key, now)
        link.key_asked = link.key_asked or ask
        if skip:
            skipped += 1
        else:
            link.frame_id += 1
            link.since_key = 0 if key else link.since_key + 1
            link.key_asked = link.key_asked and not key
            flow.on_send(link.frame_id, size, now)
            link.pending.append((link.deliver(now, size), link.frame_id, now))
        for at, fid, sent in [p for p in link.pending if p[0] <= now]:
            flow.on_ack(fid, at)
            worst = max(worst, (at - sent) * 1000)
        link.pending = [p for p in link.pending if p[0] > now]
        if now >= next_tick:
            flow.tick(now)
            targets.append(flow.target_kbps)
            next_tick += TICK_SECONDS
        now += 1 / fps
    return worst, skipped, now, sum(targets) / len(targets)


class FlowControlTest(unittest.TestCase):
    def test_fast_link_keeps_full_rate(self):
        flow = FlowControl(8000)
        worst, skipped, _, _ = run(flow, Link(5, 50000), 10)
        self.assertEqual(flow.target_kbps, 8000)
        self.assertEqual(skipped, 0)
        self.assertLess(worst, 60)

    def test_slow_link_brings_rate_under_capacity(self):
        flow = FlowControl(8000)
        link = Link(15, 3000)
        _, _, t, _ = run(flow, link, 15)
        # After settling, the rate stays under the link's (on average: it saws up and down) and delay stays short.
        worst, _, _, mean = run(flow, link, 10, start=t)
        self.assertLessEqual(mean, 3000)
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

    def test_large_key_frames_on_a_fast_link_are_not_a_queue(self):
        # A key frame ten times the size of a delta frame takes ~110 ms to send at 25 Mbit/s, and the frames right
        # after it wait behind it. That is the frame's length, not a queue: the link carries the 16 Mbit/s stream
        # with room to spare, and the rate should stay where it is.
        flow = FlowControl(16000)
        link = Link(10, 25000)
        _, _, t, _ = run(flow, link, 10, key_scale=10)
        _, skipped, _, mean = run(flow, link, 40, start=t, key_scale=10)
        self.assertEqual(flow.decreases, 0)
        self.assertEqual(skipped, 0)
        self.assertEqual(mean, 16000)

    def test_large_key_frames_do_not_hide_a_real_queue(self):
        # Key frames every half second push what the stream sends past the link's 12 Mbit/s at any target over
        # about 9.2 Mbit/s. That queue is real: the rate must stay under it and delay must stay short.
        flow = FlowControl(16000)
        link = Link(10, 12000)
        _, _, t, _ = run(flow, link, 10, key_scale=10, key_every=30)
        worst, _, _, mean = run(flow, link, 40, start=t, key_scale=10, key_every=30)
        self.assertLess(mean, 12000 * 30 / 39)
        self.assertLess(worst, 250)

    def test_rate_recovers_after_congestion(self):
        flow = FlowControl(8000)
        link = Link(10, 2000)
        _, _, t, _ = run(flow, link, 10)
        low = flow.target_kbps
        link.kbps = 50000
        run(flow, link, 30, start=t)
        self.assertGreater(flow.target_kbps, low * 3)

    def start(self, flow, t, frames=40, key_bytes=300000, delta_bytes=33000):
        """A new stream at 60 fps: a key frame, then delta frames until flow control skips. Returns when each
        frame that went out was sent."""
        sent = {}
        for i in range(frames):
            now = t + i / 60
            skip, _ = flow.should_skip(i == 0, now)
            if skip:
                break
            flow.on_send(i + 1, key_bytes if i == 0 else delta_bytes, now)
            sent[i + 1] = now
        return sent

    def test_a_slow_first_key_frame_does_not_end_the_skip_it_caused(self):
        # A new stream into a link far slower than the starting bitrate. The first acknowledgement is the key
        # frame's, 900 ms late, and it is the only sample: as the floor it would put the skip limit at 2.7 s and
        # sending would start again into the backlog.
        flow = FlowControl(16000)
        t = 100.0
        sent = self.start(flow, t)
        self.assertTrue(flow.skipping)
        flow.on_ack(1, t + 0.9)
        self.assertEqual(flow.skip_limit_ms(t + 0.91), 150)
        self.assertEqual(flow.should_skip(False, t + 0.91), (True, False))
        for fid in sorted(sent)[1:]:                          # the rest arrive one by one, each later than the last
            flow.on_ack(fid, t + 0.9 + (fid - 1) * 0.07)
            last = t + 0.9 + (fid - 1) * 0.07
        self.assertEqual(flow.should_skip(False, last + 0.01), (True, True))   # cleared: now ask for a key frame
        self.assertEqual(flow.should_skip(True, last + 0.03), (False, False))

    def test_a_long_round_trip_at_the_start_is_not_held_as_a_backlog(self):
        # The same start on a fast link 400 ms away: the second acknowledgement is no later than the first, so
        # nothing is waiting, and the skip ends there rather than when the last frame sent is acknowledged.
        flow = FlowControl(16000)
        t = 100.0
        sent = self.start(flow, t)
        self.assertTrue(flow.skipping)
        flow.on_ack(1, sent[1] + 0.43)
        self.assertEqual(flow.should_skip(False, sent[1] + 0.431), (True, False))
        flow.on_ack(2, sent[2] + 0.4)
        self.assertGreater(len(flow.unacked), 10)
        self.assertEqual(flow.should_skip(False, sent[2] + 0.401), (True, True))
        self.assertEqual(flow.should_skip(True, sent[2] + 0.42), (False, False))

    def test_a_queue_from_before_a_pause_is_forgotten(self):
        # The screen goes still while a queue is read. The queue empties, but the only frames that could show it
        # are the capture's repeats, one a second.
        flow = FlowControl(8000)
        t = 100.0
        for i in range(60):
            flow.on_send(i + 1, 16000, t + i / 60)
            flow.on_ack(i + 1, t + i / 60 + (0.02 if i < 30 else 0.02 + (i - 29) * 0.01))
        self.assertGreater(flow.queue_ms(), 100)
        flow.on_send(61, 300, t + 3.0)
        flow.on_ack(61, t + 3.02)
        self.assertLess(flow.queue_ms(), 10)
        before = flow.target_kbps
        flow.tick(t + 3.1)
        self.assertEqual(flow.target_kbps, before)

    def test_the_bitrate_only_rises_while_it_is_used(self):
        flow = FlowControl(16000, start_kbps=4000)
        t, fid = 100.0, 0
        for quarter in range(80):                             # 20 s of a still screen: one small frame a second
            now = t + quarter / 4
            if quarter % 4 == 0:
                fid += 1
                flow.on_send(fid, 300, now)
                flow.on_ack(fid, now + 0.02)
            flow.tick(now + 0.1)
        self.assertEqual(flow.target_kbps, 4000)
        t += 20
        for i in range(300):                                  # 5 s of motion at the target
            now = t + i / 60
            fid += 1
            flow.on_send(fid, flow.target_kbps * 125 // 60, now)
            flow.on_ack(fid, now + 0.02)
            if i % 15 == 0:
                flow.tick(now + 0.001)
        self.assertGreater(flow.target_kbps, 5000)

    def key_frame(self, flow, fid, at, acked_after=None):
        flow.should_skip(True, at)
        flow.on_send(fid, 200000, at)
        if acked_after is not None:
            flow.on_ack(fid, at + acked_after)

    def test_frames_behind_a_key_frame_no_skip_asked_for_do_not_start_one(self):
        # On a 4 Mbit/s link a 200 kB key frame takes 400 ms. One the encoder sent of its own accord holds up
        # the frames behind it for about that long; skipping them would only bring the next key frame.
        flow = FlowControl(4000)
        t = 100.0
        flow.on_send(1, 2000, t)
        flow.on_ack(1, t + 0.03)                              # the round trip: 30 ms
        self.key_frame(flow, 2, t + 1, acked_after=0.43)      # what a key frame costs here: 400 ms
        self.key_frame(flow, 3, t + 6)
        flow.on_send(4, 8000, t + 6.016)
        self.assertGreater(flow.backlog_ms(t + 6.6), 150)
        self.assertEqual(flow.should_skip(False, t + 6.6), (False, False))
        self.assertTrue(flow.should_skip(False, t + 7.2)[0])  # but not without end: 1.5 times the cost

    def test_a_key_frame_that_ends_a_skip_gets_no_extra_room(self):
        flow = FlowControl(4000)
        t = 100.0
        flow.on_send(1, 2000, t)
        flow.on_ack(1, t + 0.03)
        self.key_frame(flow, 2, t + 1, acked_after=0.43)
        flow.on_send(3, 8000, t + 6)
        self.assertTrue(flow.should_skip(False, t + 6.3)[0])  # a backlog: skipping
        flow.on_ack(3, t + 6.4)
        self.assertEqual(flow.should_skip(False, t + 6.41), (True, True))
        self.key_frame(flow, 4, t + 6.43)                     # the key frame asked for, into a link still slow
        flow.on_send(5, 8000, t + 6.446)
        self.assertTrue(flow.should_skip(False, t + 7.03)[0])

    def test_acknowledgements_out_of_order(self):
        # On the datagram path an acknowledgement can overtake the one before it. The late one is for a frame
        # already counted as arrived and is ignored.
        flow = FlowControl(8000)
        for fid in (1, 2, 3, 4):
            flow.on_send(fid, 10000, fid / 60)
        flow.on_ack(3, 0.1)
        self.assertEqual(list(flow.unacked), [4])
        samples = len(flow.ack_delays)
        flow.on_ack(2, 0.11)
        flow.on_ack(1, 0.12)
        self.assertEqual(len(flow.ack_delays), samples)
        self.assertEqual(flow.bytes_acked, 30000)
        self.assertLess(flow.backlog_ms(0.12), 54)            # frame 4 alone, sent 53 ms ago

    def test_nothing_known_yet(self):
        flow = FlowControl(8000)
        self.assertIsNone(flow.tick(100.0))
        self.assertEqual(flow.should_skip(False, 100.0), (False, False))
        flow.on_ack(7, 100.0)                                 # an acknowledgement for a frame never sent
        flow.on_done(7)
        self.assertIsNone(flow.floor_ms())
        self.assertEqual(flow.stats(100.0)["queueMs"], 0.0)

    def test_done_past_the_last_frame_clears_everything(self):
        # When a datagram session ends the transport reports every frame done at once, up to the last id it sent.
        flow = FlowControl(8000)
        for fid in range(1, 6):
            flow.on_send(fid, 10000, fid / 60)
        self.assertTrue(flow.should_skip(False, 1.0)[0])
        flow.on_done(5)
        self.assertEqual(flow.backlog_ms(1.0), 0.0)
        self.assertIsNone(flow.floor_ms())                    # and it is no delay sample
        self.assertEqual(flow.should_skip(False, 1.01), (True, True))
        self.assertEqual(flow.should_skip(True, 1.03), (False, False))

    def test_frames_lost_whole_are_given_up(self):
        # The last frames sent never arrive, so the page never learns of them: no acknowledgement, no report.
        flow = FlowControl(8000)
        t = 100.0
        flow.on_send(1, 16000, t)
        flow.on_ack(1, t + 0.03)
        for fid in range(2, 7):
            flow.on_send(fid, 16000, t + fid / 60)
        self.assertTrue(flow.should_skip(False, t + 0.5)[0])  # a backlog: nothing more is sent
        self.assertEqual(flow.give_up_stalled(t + 0.9), 0)
        self.assertEqual(flow.give_up_stalled(t + 1.2), 5)
        self.assertEqual(flow.should_skip(False, t + 1.21), (True, True))
        self.assertEqual(flow.should_skip(True, t + 1.23), (False, False))
        self.assertEqual(flow.give_up_stalled(t + 5), 0)      # nothing out: nothing to give up

    def test_a_queue_that_is_draining_is_not_given_up(self):
        flow = FlowControl(16000)
        t = 100.0
        sent = self.start(flow, t)
        for fid in sorted(sent):                              # one acknowledgement every 300 ms: slow, not lost
            at = t + 0.9 + (fid - 1) * 0.3
            self.assertEqual(flow.give_up_stalled(at - 0.01), 0)
            flow.on_ack(fid, at)

    def test_a_key_frame_into_a_slow_link_is_given_time(self):
        # 300 kB is 4.8 s at the 500 kbit/s the stream may go down to. Silence for 2 s is not yet a loss.
        flow = FlowControl(16000)
        flow.should_skip(True, 100.0)
        flow.on_send(1, 300000, 100.0)
        self.assertEqual(flow.give_up_stalled(102.0), 0)
        self.assertEqual(flow.give_up_stalled(104.9), 1)

    def test_a_long_round_trip_is_given_time(self):
        flow = FlowControl(8000)
        flow.on_send(1, 16000, 100.0)
        flow.on_ack(1, 100.4)                                 # 400 ms there and back
        flow.on_send(2, 16000, 101.0)
        self.assertEqual(flow.give_up_stalled(102.3), 0)
        self.assertEqual(flow.give_up_stalled(103.5), 1)

    def test_jitter_is_not_a_queue(self):
        # Acknowledgements 40 ms apart from sending, give or take 12. The quickest of ten seconds of them is about
        # 38 ms under a typical one: as a floor it reads as a queue over the limit with nothing waiting.
        flow = FlowControl(8000)
        rng = random.Random(1)
        t = 100.0
        for i in range(600):
            flow.on_send(i + 1, 16000, t + i / 60)
            flow.on_ack(i + 1, t + i / 60 + 0.04 + rng.gauss(0, 0.012))
            if i >= 240 and i % 15 == 0:                      # from 4 s on: the jitter needs a few seconds to show
                flow.tick(t + i / 60)
        self.assertEqual(flow.decreases, 0)
        self.assertGreater(flow.recent_queue_ms, 40)
        self.assertLess(flow.queue_ms(), 40)
        for i in range(600, 660):                             # then 60 ms more, and it stays: a queue
            flow.on_send(i + 1, 16000, t + i / 60)
            flow.on_ack(i + 1, t + i / 60 + 0.1 + rng.gauss(0, 0.012))
        flow.tick(t + 11.0)
        self.assertEqual(flow.decreases, 1)

    def test_a_longer_round_trip_is_not_a_queue(self):
        # The path goes from 10 to 60 ms each way mid-stream. One cut, the delay does not move, and the floor
        # follows it; before, the old floor stayed for ten seconds and the bitrate went to the minimum.
        flow = FlowControl(8000)
        link = Link(10, 50000)
        _, _, t, _ = run(flow, link, 10)
        link.delay = 0.06
        _, _, t, _ = run(flow, link, 2, start=t)
        self.assertEqual(flow.decreases, 1)
        self.assertGreater(flow.floor_ms(), 120)
        run(flow, link, 5, start=t)
        self.assertEqual((flow.decreases, flow.target_kbps), (1, 8000))

    def test_the_send_model_empties_over_a_pause(self):
        flow = FlowControl(8000)
        flow.on_send(1, 400000, 100.0)                        # a large key frame
        flow.on_send(2, 300, 105.0)                           # five seconds on: nothing is still going out
        self.assertLess(flow.unacked[2][2], 1.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
