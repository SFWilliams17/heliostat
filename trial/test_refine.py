#!/usr/bin/env python3
"""Unit tests for refine.py, with a simulated capture and encoder. Run: python3 test_refine.py"""
import unittest

from refine import (ACK_WAIT_SECONDS, CYCLE_IN_A_ROW, QUIET, QUIET_KEEPALIVE_MS, REFINE_GAP_MS, REFINE_MOST_SECONDS, REFINING,
                    SMALL_IN_A_ROW, SMALL_SHARE, STILL_SECONDS, Refiner, fps_from_caps)

BUDGET = 16000 * 125 / 120   # bytes a frame may cost at 16 Mbit/s and 120 fps


class Desktop:
    """pipewiresrc on a desktop that changes at the given times: a new frame at each change, and the last one
    again whenever keepalive_ms pass without one (the keepalive is read each time it starts waiting)."""

    def __init__(self, refiner, small_after=3, key_wanted=lambda now: False, sizes=None):
        self.refiner = refiner
        self.small_after = small_after     # the encoder's repeats come out small after this many refinements
        self.key_wanted = key_wanted
        self.sizes = sizes                 # the encoder's refinement frame sizes, in turn, instead of small_after
        self.passed = []                   # (time, kind)
        self.repeats_since_change = 0
        self.next_id = 1

    def push(self, now, fresh):
        kind = self.refiner.offer(fresh, now, self.key_wanted(now))
        if kind is None:
            return
        self.passed.append((now, kind))
        if fresh:
            self.repeats_since_change = 0
        size = BUDGET
        if kind == "refine":
            self.repeats_since_change += 1
            if self.sizes:
                size = self.sizes[(self.repeats_since_change - 1) % len(self.sizes)]
            elif self.repeats_since_change > self.small_after:
                size = BUDGET * SMALL_SHARE / 2
            else:   # spends a varying part of its budget, never in a cycle
                size = BUDGET * (0.3 + 0.7 * (self.repeats_since_change * 0.618034 % 1))
        self.refiner.on_encoded(kind, size, BUDGET, key=kind == "key")
        self.refiner.on_sent(self.next_id, now)
        self.next_id += 1

    def run(self, changes, until, ack=True):
        """changes: times of new pictures. Frames passed are acknowledged at once unless ack is False."""
        changes = sorted(changes)
        now, last_push = 0.0, None
        while now < until:
            due = last_push + self.refiner.keepalive_ms / 1000 if last_push is not None else None
            if changes and (due is None or changes[0] <= due):
                now = changes.pop(0)
                fresh = True
            elif due is not None:
                now = due
                fresh = False
            else:
                break
            if now >= until:
                break
            before = len(self.passed)
            self.push(now, fresh)
            if ack and len(self.passed) > before:
                self.refiner.on_ack(self.next_id - 1)
            last_push = now
        return self.passed

    def kinds(self, start=0.0, end=float("inf")):
        return [k for t, k in self.passed if start <= t < end]


class RefinerTest(unittest.TestCase):
    def test_every_new_picture_passes(self):
        d = Desktop(Refiner())
        d.run([i / 120 for i in range(240)], 2.0)
        self.assertEqual(d.kinds(0, 2.0).count("live"), 240)

    def test_repeats_before_the_screen_counts_as_still_are_left_out(self):
        d = Desktop(Refiner())
        d.run([0.0, 0.05, 0.1], 0.1 + STILL_SECONDS - 0.01)
        self.assertEqual(d.kinds(), ["live", "live", "live"])

    def test_a_still_screen_is_sharpened_then_sends_nothing(self):
        r = Refiner()
        d = Desktop(r, small_after=3)
        d.run([0.0], 60.0)
        refines = [t for t, k in d.passed if k == "refine"]
        self.assertEqual(len(refines), 3 + SMALL_IN_A_ROW)
        self.assertAlmostEqual(refines[0], STILL_SECONDS, delta=0.01)
        self.assertLess(refines[-1], 1.0)
        self.assertEqual(r.state, QUIET)
        self.assertEqual(d.kinds(1.0), [])                 # nothing at all for the rest of the minute
        self.assertEqual(r.keepalive_ms, QUIET_KEEPALIVE_MS)

    def test_an_encoder_going_round_in_a_cycle_ends_the_refinement(self):
        r = Refiner()
        d = Desktop(r, sizes=[0.5 * BUDGET, 0.2 * BUDGET])   # never small, but the same two sizes over and over
        d.run([0.0], 5.0)
        self.assertEqual(d.kinds().count("refine"), 2 + CYCLE_IN_A_ROW)
        self.assertEqual(r.state, QUIET)

    def test_a_full_frame_then_an_empty_one_is_a_cycle(self):
        r = Refiner()   # what the 780M does on a still natural picture: a frame of its budget, then nothing
        d = Desktop(r, sizes=[1.26 * BUDGET, 0.013 * BUDGET, 1.26 * BUDGET, 0.011 * BUDGET, 1.19 * BUDGET,
                              0.008 * BUDGET, 1.22 * BUDGET, 0.006 * BUDGET] * 3)
        d.run([0.0], 5.0)
        self.assertEqual(d.kinds().count("refine"), 2 + CYCLE_IN_A_ROW)
        self.assertEqual(r.state, QUIET)

    def test_frames_of_the_same_size_are_not_a_cycle(self):
        r = Refiner()   # a slow refinement at a low bitrate: the whole budget every time
        d = Desktop(r, sizes=[BUDGET])
        d.run([0.0], STILL_SECONDS + 0.3)
        self.assertEqual(r.state, REFINING)

    def test_frames_still_shrinking_are_not_a_cycle(self):
        r = Refiner()
        d = Desktop(r, sizes=[BUDGET * 0.9 ** i for i in range(40)])
        d.run([0.0], STILL_SECONDS + 0.3)
        self.assertEqual(r.state, REFINING)

    def test_refinement_frames_are_spaced(self):
        d = Desktop(Refiner(), small_after=50)
        d.run([0.0], 2.0)
        refines = [t for t, k in d.passed if k == "refine"]
        gaps = [b - a for a, b in zip(refines, refines[1:])]
        self.assertGreaterEqual(min(gaps), REFINE_GAP_MS / 1000 - 0.003)

    def test_refinement_that_never_converges_ends(self):
        r = Refiner()
        d = Desktop(r, small_after=10 ** 6)
        d.run([0.0], REFINE_MOST_SECONDS + 5)
        refines = [t for t, k in d.passed if k == "refine"]
        self.assertLessEqual(refines[-1], STILL_SECONDS + REFINE_MOST_SECONDS)
        self.assertLessEqual(len(refines), REFINE_MOST_SECONDS * 1000 / REFINE_GAP_MS + 1)
        self.assertEqual(r.state, QUIET)

    def test_a_change_during_refinement_goes_live_at_once(self):
        r = Refiner()
        d = Desktop(r, small_after=50)
        change = STILL_SECONDS + 0.3
        d.run([0.0, change], change + 0.05)
        self.assertEqual(d.passed[-1], (change, "live"))
        self.assertEqual(d.kinds(change), ["live"])        # no refinement frame after it until still again

    def test_typing_starts_a_new_refinement_each_pause(self):
        r = Refiner()
        d = Desktop(r, small_after=1)
        keys = [1.0, 2.0, 3.0]
        d.run([0.0] + keys, 5.0)
        self.assertEqual(r.refines, 4)
        for k in keys:   # the first refinement frame STILL_SECONDS after each key
            first = next(t for t, kind in d.passed if kind == "refine" and t > k)
            self.assertAlmostEqual(first - k, STILL_SECONDS, delta=0.01)

    def test_a_key_frame_asked_for_on_a_quiet_screen_gets_a_frame(self):
        r = Refiner()
        asked = [False]
        d = Desktop(r, small_after=1, key_wanted=lambda now: asked[0])
        d.run([0.0], 10.0)
        self.assertEqual(r.state, QUIET)
        asked[0] = True
        d.push(10.0, False)
        self.assertEqual(d.passed[-1], (10.0, "key"))

    def test_a_key_frame_on_a_still_screen_is_refined_again(self):
        r = Refiner()
        asked = [False]
        d = Desktop(r, small_after=1, key_wanted=lambda now: asked[0])
        d.run([0.0], 10.0)
        asked[0] = True
        d.push(10.0, False)
        asked[0] = False
        self.assertEqual(r.state, "live")
        d.passed.clear()
        last = 10.0
        while last < 12.0:   # the capture's repeats from here on
            last += r.keepalive_ms / 1000
            d.push(last, False)
        refines = [t for t, k in d.passed if k == "refine"]
        self.assertAlmostEqual(refines[0] - 10.0, STILL_SECONDS, delta=0.01)
        self.assertEqual(r.state, QUIET)

    def test_a_last_frame_never_acknowledged_is_sent_once_more(self):
        r = Refiner()
        d = Desktop(r, small_after=1)
        d.run([0.0], 5.0, ack=False)
        resends = [t for t, k in d.passed if k == "resend"]
        self.assertEqual(len(resends), 1)   # once per still spell, even if that one is never acknowledged either
        last_refine = max(t for t, k in d.passed if k == "refine")
        self.assertGreaterEqual(resends[0] - last_refine, ACK_WAIT_SECONDS)
        self.assertLess(resends[0] - last_refine, ACK_WAIT_SECONDS + QUIET_KEEPALIVE_MS / 1000 + 0.01)

    def test_an_acknowledged_last_frame_is_not_sent_again(self):
        d = Desktop(Refiner(), small_after=1)
        d.run([0.0], 5.0, ack=True)
        self.assertNotIn("resend", d.kinds())

    def test_keepalive_follows_the_state(self):
        r = Refiner()
        r.offer(True, 0.0)
        self.assertEqual(r.keepalive_ms, round(STILL_SECONDS * 1000))
        self.assertEqual(r.offer(False, STILL_SECONDS), "refine")
        self.assertEqual(r.state, REFINING)
        self.assertEqual(r.keepalive_ms, REFINE_GAP_MS)

    def test_a_key_frame_during_refinement_does_not_count_as_converged(self):
        r = Refiner()
        r.offer(True, 0.0)
        r.offer(False, STILL_SECONDS)
        for _ in range(SMALL_IN_A_ROW + 1):
            r.on_encoded("key", 10, BUDGET)
        self.assertEqual(r.state, REFINING)

    def test_frame_rate_from_caps(self):
        self.assertEqual(fps_from_caps("video/x-raw, framerate=(fraction)0/1, max-framerate=(fraction)120/1"), 120)
        self.assertEqual(fps_from_caps("video/x-raw, framerate=(fraction)60/1"), 60)
        self.assertIsNone(fps_from_caps("video/x-raw, format=(string)NV12"))


if __name__ == "__main__":
    unittest.main()
