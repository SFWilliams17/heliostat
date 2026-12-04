#!/usr/bin/env python3
"""The whole loop against a simulated link that is too small: capture, frame gate, encoder, flow control, the key
frame rules, a link with a queue, and the page. Run: python3 test_flow_sim.py (or with -v to print each run).

The model, kept close to what Run 31 measured on the real thing (docs/baseline.md):
- The capture offers 100 frames a second. The frame gate (frame_gate.py) lets frames through to meet flow control's
  target; the encoder makes each frame level / 120 kbit (a VA encoder budgets every frame for the caps' 120 fps),
  20 percent more while frames are left out, and a key frame KEY_TIMES that. It makes a key frame when asked, when its
  level changes (a restart) and every 1024 frames.
- On the wire a frame costs WIRE_TIMES its size (error correction, headers) and sound takes SOUND_KBPS of the link
  all the time. The link sends one thing at a time at its rate, then adds a fixed delay each way; its queue has no
  limit (netem's held 1000 packets and dropped none in any run).
- The page hands frames on in order, acknowledges each when it has all of it, and loses a frame when its packets are
  lost beyond what the error correction rebuilds (loss is per packet, so a larger frame is lost more often).
  A frame lost is given up once a later one is complete; the page then asks for a key frame, and shows nothing until
  one comes.
"""
import random
import sys
import unittest

from flow_control import TICK_SECONDS, FlowControl
from frame_gate import FrameGate
from key_frames import KeyFrames

KEY_TIMES = 8.0
WIRE_TIMES = 1.35
SOUND_KBPS = 400
CAPTURE_FPS = 100
STEP = 0.001
VERBOSE = "-v" in sys.argv


class Link:
    def __init__(self, kbps, delay_ms=15, jitter_ms=0.0, loss=0.0, seed=1):
        self.kbps = kbps
        self.delay = delay_ms / 1000
        self.jitter = jitter_ms / 1000
        self.loss = loss
        self.free_at = 0.0
        self.random = random.Random(seed)

    def send(self, now, size, key=False):
        """Returns when the whole frame has arrived at the page (or would have), and whether it was lost."""
        video_kbps = max(50, self.kbps - SOUND_KBPS)
        start = max(now, self.free_at)
        self.free_at = start + size * WIRE_TIMES * 8 / (video_kbps * 1000)
        return self.free_at + self.delay + max(0.0, self.random.gauss(0, self.jitter)), self.frame_lost(size, key)

    def frame_lost(self, size, key=False):
        """loss is per packet. As datagram_transport.py sends them: 1000 bytes a packet, one XOR parity packet for
        each group of up to 5 (2 in a key frame), interleaved; a frame is lost when a group loses two of its
        packets."""
        if not self.loss:
            return False
        data = max(1, -(-size // 1000))
        groups = max(1, -(-data // (2 if key else 5)))
        for g in range(groups):
            members = len(range(g, data, groups)) + 1
            if sum(self.random.random() < self.loss for _ in range(members)) > 1:
                return True
        return False


class Run:
    """One stream through the loop. schedule: [(from second, link kbps)]."""

    def __init__(self, schedule, max_kbps=16000, delay_ms=15, jitter_ms=0.0, loss=0.0):
        self.schedule = schedule
        self.link = Link(schedule[0][1], delay_ms, jitter_ms, loss)
        self.flow = FlowControl(max_kbps)
        self.gate = FrameGate(max_kbps)
        self.keys = KeyFrames()
        self.level = max_kbps
        self.force_key = True
        self.encoded = 0
        self.frame_id = 0
        self.events = []                # (at, kind, frame id)
        self.page_next = 1
        self.page_done = {}             # frame id -> arrived (None: lost)
        self.page_need_key = True
        self.page_shown = []            # times frames went on screen
        self.second = {}                # second -> counters
        self.level_changes = []

    def count(self, now, name, amount=1):
        row = self.second.setdefault(int(now), {"sent": 0, "skips": 0, "keys": 0, "lost": 0, "target": 0, "shown": 0,
                                                "queue": 0.0})
        if name == "queue":
            row[name] = max(row[name], amount)
        else:
            row[name] += amount

    def encode(self, now):
        key = self.force_key or self.encoded % 1024 == 0
        self.force_key = False
        self.encoded += 1
        kbit = self.level / 120 * (1.2 if self.gate.gating else 1.0) * (KEY_TIMES if key else 1.0)
        size = int(kbit * 1000 / 8)
        self.gate.on_encoded(size, key)
        skip, ask = self.flow.should_skip(key, now)
        if skip:
            self.count(now, "skips")
            self.keys.on_skipped(key)
            if ask and self.keys.want(now):
                self.force_key = True
            return
        self.frame_id += 1
        self.flow.on_send(self.frame_id, size, now, key=key)
        self.keys.on_sent(self.frame_id, key, now, self.flow.key_send_seconds(size))
        if self.keys.due(now):
            self.force_key = True
        self.count(now, "sent", size * 8 / 1000)
        self.count(now, "keys", int(key))
        arrived, lost = self.link.send(now, size, key)
        self.count(now, "queue", self.link.free_at - now)
        self.events.append((arrived, "arrive", self.frame_id, key, lost))

    def page(self, now):
        """Hand frames on in order; give up a lost one once a later frame is complete."""
        while True:
            state = self.page_done.get(self.page_next)
            if state is None:
                return
            _at, key, lost = state
            if lost:
                later = [a for fid, (a, _k, l) in self.page_done.items() if fid > self.page_next and not l]
                if later and now - min(later) > 0.06:
                    self.give_up(now, self.page_next)
                    continue
                return
            del self.page_done[self.page_next]
            self.events.append((now + self.link.delay, "ack", self.page_next, key, False))
            if key:
                self.page_need_key = False
            if not self.page_need_key:
                self.page_shown.append(now)
                self.count(now, "shown")
            self.page_next += 1

    def give_up(self, now, frame_id):
        self.page_done.pop(frame_id, None)
        self.page_need_key = True
        self.count(now, "lost")
        self.events.append((now + self.link.delay, "lost", frame_id, False, False))
        self.page_next += 1

    def go(self, seconds):
        now, next_frame, next_tick = 0.0, 0.0, 0.0
        schedule = list(self.schedule)
        while now < seconds:
            if schedule and now >= schedule[0][0]:
                self.link.kbps = schedule.pop(0)[1]
            due = [e for e in self.events if e[0] <= now]
            if due:
                self.events = [e for e in self.events if e[0] > now]
                for at, kind, fid, key, lost in sorted(due):
                    if kind == "arrive":
                        self.page_done[fid] = (at, key, lost)
                    elif kind == "ack":
                        self.flow.on_ack(fid, at)
                    elif kind == "lost":
                        self.flow.on_done(fid, at)
                        self.flow.note_loss(at)
                        if self.keys.want(at, fid):
                            self.force_key = True
                self.page(now)
            if now >= next_frame:
                next_frame += 1 / CAPTURE_FPS
                if self.gate.offer(now):
                    self.encode(now)
            if now >= next_tick:
                next_tick += TICK_SECONDS
                self.flow.tick(now)
                level = self.gate.update(self.flow.target_kbps, now, self.flow.skipping)
                if level:
                    self.level = level
                    self.force_key = True
                    self.level_changes.append(now)
                self.count(now, "target", self.flow.target_kbps / 4)
                if self.keys.due(now):
                    self.force_key = True
            now += STEP
        if VERBOSE:
            for s in sorted(self.second):
                r = self.second[s]
                print(f"{s:4d} target {r['target']:6.0f} sent {r['sent']:6.0f} skips {r['skips']:3d} "
                      f"keys {r['keys']:2d} lost {r['lost']:2d} shown {r['shown']:3d} queue {r['queue'] * 1000:5.0f}", file=sys.stderr)
        return self

    # Figures over [start, end) seconds

    def rows(self, start, end):
        return [self.second.get(s, {"sent": 0, "skips": 0, "keys": 0, "lost": 0, "target": 0, "shown": 0, "queue": 0.0})
                for s in range(start, end)]

    def sent_kbps(self, start, end):
        return sum(r["sent"] for r in self.rows(start, end)) / (end - start)

    def total(self, name, start, end):
        return sum(r[name] for r in self.rows(start, end))

    def freezes(self, start, end, ms=250):
        shown = [t for t in self.page_shown if start <= t < end]
        return sum(1 for a, b in zip(shown, shown[1:]) if b - a > ms / 1000)

    def targets(self, start, end):
        return [r["target"] for r in self.rows(start, end)]

    def level_changes_in(self, start, end):
        return sum(1 for t in self.level_changes if start <= t < end)


def video_room(kbps):
    """The video a link of this rate has room for, in this model."""
    return (kbps - SOUND_KBPS) / WIRE_TIMES


class SmallLinkTest(unittest.TestCase):
    def check_holds(self, cap, run, start=10, end=40):
        room = video_room(cap)
        sent = run.sent_kbps(start + 5, end)
        if VERBOSE:
            print(f"cap {cap}: room {room:.0f}, sent {sent:.0f}, freezes {run.freezes(start, end)}, "
                  f"skips {run.total('skips', start, end)}, keys {run.total('keys', start, end)}, "
                  f"lost {run.total('lost', start, end)}, level changes {run.level_changes_in(start, end)}, "
                  f"queue most {max(r['queue'] for r in run.rows(start, end)) * 1000:.0f} ms",
                  file=sys.stderr)
        self.assertLess(sent, room)                       # under the link
        self.assertGreater(sent, 0.6 * room)              # and using most of it
        # The queue built before the first cut takes its time to drain (at 1.5 Mbit/s, seconds: 16 Mbit/s was going
        # in); after that, nothing.
        self.assertLessEqual(run.freezes(start + 6, end), 1)
        self.assertEqual(run.total("skips", start + 6, end), 0)
        self.assertEqual(run.total("lost", start, end), 0)
        self.assertLessEqual(run.level_changes_in(start, end), 2)
        # No cycling: once settled, the target stays within a band, never back near the floor.
        settled = run.targets(start + 5, end)
        self.assertGreater(min(settled), 0.5 * room)

    def test_a_4_mbit_cap_mid_stream_is_held(self):
        run = Run([(0, 100000), (10, 4000)]).go(40)
        self.check_holds(4000, run)

    def test_a_1_5_mbit_cap_mid_stream_is_held(self):
        run = Run([(0, 100000), (10, 1500)]).go(40)
        self.check_holds(1500, run)

    def test_the_first_cut_lands_near_the_link(self):
        run = Run([(0, 100000), (10, 4000)]).go(14)
        room = video_room(4000)
        # Within 2 s of the cap the target is near what the link carries, and it never went far below it.
        self.assertLess(run.targets(12, 14)[-1], room)
        self.assertGreater(min(run.targets(10, 14)), 0.4 * room)

    def test_full_quality_soon_after_the_cap_lifts(self):
        run = Run([(0, 100000), (10, 4000), (40, 100000)]).go(60)
        back = next((s for s in range(40, 60) if run.targets(s, s + 1)[0] >= 16000), None)
        if VERBOSE:
            print(f"back at full target {back - 40 if back else None} s after the cap lifts", file=sys.stderr)
        self.assertIsNotNone(back)
        self.assertLessEqual(back - 40, 10)
        self.assertEqual(run.freezes(40, 60), 0)

    def test_a_clear_link_keeps_the_full_rate(self):
        run = Run([(0, 100000)]).go(20)
        self.assertEqual(min(run.targets(1, 20)), 16000)
        self.assertEqual(run.total("skips", 0, 20), 0)
        self.assertEqual(run.level_changes_in(0, 20), 0)

    def test_jitter_on_a_clear_link_is_not_a_queue(self):
        run = Run([(0, 100000)], delay_ms=60, jitter_ms=25).go(30)
        if VERBOSE:
            print(f"jitter: mean target {sum(run.targets(5, 30)) / 25:.0f}", file=sys.stderr)
        self.assertGreater(sum(run.targets(5, 30)) / 25, 0.7 * 16000)

    def test_loss_with_room_keeps_the_picture_going(self):
        run = Run([(0, 100000)], delay_ms=60, jitter_ms=25, loss=0.02).go(30)
        lost = run.total("lost", 0, 30)
        keys = run.total("keys", 0, 30)
        # Every frame lost costs at most one key frame, and losses that a key frame on its way cures cost none.
        self.assertLessEqual(keys, lost + 3)
        # Smaller frames lose fewer packets each: the rate comes down until frames are rarely lost (the version that
        # cut only on two losses in one tick lost 2 frames a second here and froze 28 times a minute).
        self.assertLess(lost / 30, 1.0)
        self.assertGreater(len(run.page_shown) / 30, 30)


if __name__ == "__main__":
    unittest.main(argv=[a for a in sys.argv if a != "-v"], verbosity=2)
