#!/usr/bin/env python3
"""Flow control against a simulated network: the sender's loop, one bottleneck, the page's acknowledgements.

test_flow_control.py has a link with a fixed delay and capacity. This one can also lose and delay packets at random,
change its round trip or capacity mid-stream, carry other traffic, and lose acknowledgements; the stream can stop
and start (a still screen) and have frames of uneven size. The tests at the bottom are the scenarios whose results
are worth holding to; a wider sweep is run by hand with the same Sim.

Run: python3 test_flow_sim.py
"""
import collections
import heapq
import math
import random
import unittest

from flow_control import TICK_SECONDS, FlowControl
from frame_gate import KEEPALIVE_GATED_MS, KEEPALIVE_MS, FrameGate

STEP = 0.001            # seconds of simulated time per step
PAYLOAD = 1000          # as datagram_transport.py: bytes of frame per datagram
BLOCK_DATA = 24         # as datagram_transport.py: data packets per Reed-Solomon block, at most
PACKET_OVERHEAD = 60    # datagram header, QUIC, UDP and IP, bytes per packet (about)
REORDER_MS = 60         # as datagram.js: wait this long for a missing frame once a later one is complete
GIVE_UP_MS = 200        # no further progress (this model delivers the whole burst at once; see test_datagram_js.mjs)
DONE_MS = 100
STILL_FRAME_BYTES = 300  # an encoded frame of a screen that did not change
EPOCH = 1000.0          # what the sender's clock reads when the stream starts (time.monotonic() is never near 0)


def steps(*points):
    """A value that changes at set times: steps((0, 20000), (10, 4000)) is 20000 until 10 s, then 4000."""
    def value(t):
        current = points[0][1]
        for at, v in points:
            if t >= at:
                current = v
        return current
    return value


def wander(mean, spread, every=0.2, seed=7, low=0.15):
    """A capacity that drifts like Wi-Fi or a phone connection: a new value every `every` seconds, each close to
    the last, around `mean`; `spread` is how far it strays (0.5: mostly between a half and double)."""
    rng = random.Random(seed)
    values, x = [], 0.0
    for _ in range(20000):
        x = 0.9 * x + rng.gauss(0, spread * 0.45)
        values.append(max(mean * low, mean * math.exp(x)))
    return lambda t: values[int(t / every) % len(values)]


def bursts(on, off, start=0.0):
    """Content that moves for `on` seconds, then is still for `off`. Returns None while still."""
    return lambda t: 1.0 if (t - start) % (on + off) < on else None


def _of(value, t):
    return value(t) if callable(value) else value


class Sim:
    """A sender driven the way sender_ws.py drives flow control, a bottleneck link, and a viewer that acknowledges
    as datagram.js does (or, with tcp=True, as the WebSocket does: nothing lost, everything in order).

    capacity (kbit/s), delay_ms (one way) and cross_kbps (other traffic through the same bottleneck) may each be a
    number or a function of time. jitter_ms is the spread of a normal distribution around the delay, per packet, as
    tc netem's is. loss and ack_loss are per packet, and may be functions of time too. content(t) gives a frame's size as a multiple of its budget, or
    None when the screen is still; uneven is the spread of frame sizes around that."""

    def __init__(self, flow, fps=60, capacity=20000, delay_ms=10, jitter_ms=0.0, loss=0.0, ack_loss=0.0,
                 cross_kbps=0, buffer_ms=None, tcp=False, key_scale=10, key_min_bytes=0, content=None, uneven=0.0,
                 gate=None, nominal_fps=None, gap_cost=0.5, lost_is_ack=False, stall_rule="flow", seed=1):
        self.flow, self.gate = flow, gate
        self.fps, self.capacity, self.delay_ms, self.jitter_ms = fps, capacity, delay_ms, jitter_ms
        self.loss, self.ack_loss, self.cross_kbps, self.buffer_ms, self.tcp = loss, ack_loss, cross_kbps, buffer_ms, tcp
        self.key_scale, self.key_min_bytes, self.content, self.uneven = key_scale, key_min_bytes, content, uneven
        # With a gate (a VA encoder): the frame rate in the encoder's caps, which sets a frame's budget, and how
        # much more a frame costs when frames come less often (0.5: double at a quarter of the frames; 0: the same,
        # as with a picture of noise).
        self.nominal_fps, self.gap_cost = nominal_fps or fps, gap_cost
        self.lost_is_ack = lost_is_ack       # the sender before on_datagram_lost stopped taking a delay sample
        # What the sender does on the datagram path about frames never acknowledged: "flow" asks flow control every
        # tick (give_up_stalled); "sender" counts them done once nothing has been sent for a second; None: nothing.
        self.stall_rule = stall_rule
        self.last_sent = 0.0
        self.rng = random.Random(seed)
        self.now = 0.0
        self.step = 0
        # Sender
        self.frame_id = 0
        self.next_capture = 0.0
        self.last_capture = None             # last frame offered to the encoder
        self.last_encoded = None
        self.key_wanted = True
        self.last_key_request = -1.0
        self.next_tick = 0.0
        self.level_kbps = flow.max_kbps
        self.restart_until = -1.0            # a VA encoder sends less for a while after its bitrate changes
        # Link
        self.queue = collections.deque()     # [bytes left, frame or None for other traffic]
        self.queue_bytes = 0.0
        self.credit = 0.0
        self.last_arrival = 0.0              # tcp: nothing overtakes
        self.last_ack_arrival = 0.0
        # Viewer
        self.arrivals = []                   # (at, order, frame)
        self.to_sender = []                  # (at, order, kind, frame id)
        self.order = 0
        self.complete = {}                   # frame id -> (frame, completed at)
        self.partial = {}                    # frame id -> first packet at, for frames that will never complete
        self.next_id = None
        self.need_key = True
        self.last_done = 0.0
        self.shown_capture = None            # capture time of the newest frame shown
        self.captures = collections.deque()  # capture times of screens the viewer has not shown yet
        # Results
        self.targets = []                    # (at, target kbit/s), every tick
        self.lag_ms = []                     # every step: how far behind the viewer is, beyond the link's delay
        self.sent_bytes = 0
        self.sent_frames = self.skipped = self.gated = self.lost_frames = self.keys = self.given_up = 0
        self.frame_delays = []               # (sent at, ms from send to arrival beyond the link's delay)

    # Sender

    def capture(self):
        t, clock = self.now, self.now + EPOCH
        scale = 1.0 if self.content is None else self.content(t)
        if scale is None:
            keepalive = (KEEPALIVE_GATED_MS if self.gate and self.gate.gating else KEEPALIVE_MS) / 1000
            if self.last_capture is not None and t - self.last_capture < keepalive:
                return
        else:
            self.captures.append(t)          # the screen changed: the viewer is behind until it shows this or later
        self.last_capture = t
        if self.gate and not self.gate.offer(clock):
            self.gated += 1
            return
        key = self.key_wanted
        if self.gate:   # a VA encoder: frames sized for its level, costing more when they come less often
            gap = t - self.last_encoded if self.last_encoded is not None else 1 / self.fps
            budget = self.level_kbps * 125 / self.nominal_fps * min(3.0, max(1.0, gap * self.fps) ** self.gap_cost)
            if t < self.restart_until:
                budget *= 0.6
        else:
            budget = self.flow.target_kbps * 125 / self.fps
        if key:
            size = max(self.key_min_bytes, budget * self.key_scale)
        elif scale is None:
            size = STILL_FRAME_BYTES
        else:
            size = max(STILL_FRAME_BYTES, budget * scale * math.exp(self.rng.gauss(0, self.uneven)))
        size = int(size)
        self.last_encoded = t
        if self.gate:
            self.gate.on_encoded(size, key)
        skip, ask = self.flow.should_skip(key, clock)
        if ask:
            self.key_wanted = True
        if skip:
            self.skipped += 1
            return
        self.key_wanted = self.key_wanted and not key
        self.keys += key
        self.frame_id += 1
        frame = {"id": self.frame_id, "size": size, "key": key, "sent": t, "captured": t, "lost": False}
        self.flow.on_send(self.frame_id, size, clock)
        self.last_sent = t
        self.sent_bytes += size
        self.sent_frames += 1
        self.enqueue(frame)

    def tick(self):
        if not self.tcp and self.stall_rule == "flow":
            self.given_up += self.flow.give_up_stalled(self.now + EPOCH)
        elif not self.tcp and self.stall_rule == "sender" and self.flow.unacked and self.now - self.last_sent > 1:
            self.given_up += len(self.flow.unacked)
            self.flow.on_done(self.frame_id, self.now + EPOCH)
        new = self.flow.tick(self.now + EPOCH)
        if self.gate:
            level = self.gate.update(self.flow.target_kbps, self.now + EPOCH)
            if level:
                self.level_kbps = level
                self.key_wanted = True
                self.restart_until = self.now + 1.5
        self.targets.append((self.now, self.flow.target_kbps))
        return new

    def from_viewer(self, kind, frame_id):
        if kind == "ack":
            self.flow.on_ack(frame_id, self.now + EPOCH)
        elif kind == "done":
            self.flow.on_done(frame_id, self.now + EPOCH)
        else:  # lost
            if self.lost_is_ack:
                self.flow.on_ack(frame_id, self.now + EPOCH)
            else:
                self.flow.on_done(frame_id, self.now + EPOCH)
            self.flow.note_loss()
            if self.now - self.last_key_request > 0.1:
                self.last_key_request = self.now
                self.key_wanted = True

    # Link

    def enqueue(self, frame):
        packets = max(1, -(-frame["size"] // PAYLOAD))
        # As datagram_transport.py: the data packets dealt into interleaved blocks of at most BLOCK_DATA, each with a
        # fifth of its size plus one in parity packets (one more for a key frame).
        blocks = -(-packets // BLOCK_DATA)
        largest = -(-packets // blocks)
        rows = 0 if self.tcp else -(-largest // 5) + (2 if frame["key"] else 1)
        parity = blocks * rows
        wire = frame["size"] + parity * PAYLOAD + (packets + parity) * PACKET_OVERHEAD
        frame["packets"], frame["blocks"], frame["rows"] = packets, blocks, rows
        dropped = 0
        if self.buffer_ms is not None and not self.tcp:
            room = _of(self.capacity, self.now) * 125 * self.buffer_ms / 1000 - self.queue_bytes
            if wire > room:   # the bottleneck's buffer is full: the end of the frame is dropped
                dropped = min(packets + parity, int((wire - max(0.0, room)) / (PAYLOAD + PACKET_OVERHEAD)) + 1)
                wire = max(0.0, min(wire, room))
        frame["dropped"] = dropped
        self.queue.append([wire, frame])
        self.queue_bytes += wire

    def serve(self):
        t = self.now
        cross = _of(self.cross_kbps, t) * 125 * STEP
        if cross:
            if self.buffer_ms is not None:
                cross = max(0.0, min(cross, _of(self.capacity, t) * 125 * self.buffer_ms / 1000 - self.queue_bytes))
            if self.queue and self.queue[-1][1] is None:
                self.queue[-1][0] += cross
            else:
                self.queue.append([cross, None])
            self.queue_bytes += cross
        self.credit = min(self.credit, 0.0) + _of(self.capacity, t) * 125 * STEP
        while self.queue and self.credit > 0:
            head = self.queue[0]
            took = min(head[0], self.credit)
            head[0] -= took
            self.credit -= took
            self.queue_bytes -= took
            if head[0] <= 1e-9:
                self.queue.popleft()
                if head[1] is not None:
                    self.sent_over_link(head[1])
        if not self.queue:
            self.credit = 0.0

    def sent_over_link(self, frame):
        """The frame's last byte has left the bottleneck: work out when the viewer has it whole, or that it is lost."""
        t = self.now
        delay, jitter = _of(self.delay_ms, t) / 1000, self.jitter_ms / 1000
        blocks = frame["blocks"]
        count = frame["packets"] + blocks * frame["rows"]
        late = 0.0
        if jitter:   # the frame is whole when its slowest packet is in
            late = max(self.rng.gauss(0, jitter) for _ in range(min(count, 40)))
        arrive = t + max(0.0, delay + late)
        if self.tcp:
            loss = _of(self.loss, t)
            if loss:   # a lost packet is sent again about a round trip later, and holds up what follows
                for _ in range(frame["packets"]):
                    if self.rng.random() < loss:
                        arrive += 2 * delay + 0.01
            arrive = self.last_arrival = max(arrive, self.last_arrival)
        else:
            # Data packet i is in block i % blocks, and parity packets follow the data, row by row, one per block.
            # Reed-Solomon rebuilds a block from any of its packets as many as its data: it is lost only when it
            # loses more than its parity.
            lost_in_block = [0] * blocks
            loss = _of(self.loss, t)
            for i in range(count):
                if i >= count - frame["dropped"] or (loss and self.rng.random() < loss):
                    lost_in_block[(i if i < frame["packets"] else i - frame["packets"]) % blocks] += 1
            frame["lost"] = any(n > frame["rows"] for n in lost_in_block)
            frame["none"] = sum(lost_in_block) == count
        frame["base"] = delay
        self.order += 1
        heapq.heappush(self.arrivals, (arrive, self.order, frame))

    # Viewer

    def tell(self, kind, frame_id):
        ack_loss = _of(self.ack_loss, self.now)
        if not self.tcp and ack_loss and self.rng.random() < ack_loss:
            return
        delay = _of(self.delay_ms, self.now) / 1000
        at = self.now + max(0.0, delay + (self.rng.gauss(0, self.jitter_ms / 1000) if self.jitter_ms else 0.0))
        if self.tcp:
            at = self.last_ack_arrival = max(at, self.last_ack_arrival)
        self.order += 1
        heapq.heappush(self.to_sender, (at, self.order, kind, frame_id))

    def show(self, frame):
        if self.need_key and not frame["key"]:
            return
        self.need_key = False
        self.shown_capture = frame["captured"]
        while self.captures and self.captures[0] <= frame["captured"]:
            self.captures.popleft()

    def arrived(self, frame):
        self.frame_delays.append((frame["sent"], (self.now - frame["sent"] - frame["base"]) * 1000))
        if self.tcp:
            self.tell("ack", frame["id"])
            self.show(frame)
            return
        if self.next_id is None:
            self.next_id = frame["id"]
        if frame["id"] < self.next_id:
            return
        if frame["lost"]:
            if not frame["none"]:
                self.partial[frame["id"]] = self.now
        else:
            self.complete[frame["id"]] = (frame, self.now)
        self.flush()

    def flush(self):
        """datagram.js flush(): hand frames on in order, give up on one that is not coming."""
        while self.next_id is not None:
            done = self.complete.pop(self.next_id, None)
            if done:
                self.tell("ack", self.next_id)
                self.show(done[0])
                self.next_id += 1
                continue
            later = min((at for fid, (_f, at) in self.complete.items() if fid > self.next_id), default=None)
            first = self.partial.get(self.next_id)
            stuck = first is not None and (self.now - first) * 1000 > GIVE_UP_MS
            if (later is not None and (self.now - later) * 1000 > REORDER_MS) or stuck:
                self.partial.pop(self.next_id, None)
                self.lost_frames += 1
                self.need_key = True
                self.tell("lost", self.next_id)
                self.next_id += 1
                continue
            break

    # The loop

    def run(self, seconds):
        """Carry the stream on for `seconds`. Returns self, so results can be read off the call."""
        end = self.now + seconds
        while self.now < end - 1e-9:
            t = self.now
            if t >= self.next_capture - 1e-9:
                self.capture()
                self.next_capture += 1 / self.fps
            self.serve()
            while self.arrivals and self.arrivals[0][0] <= t:
                self.arrived(heapq.heappop(self.arrivals)[2])
            if not self.tcp and self.step % 10 == 0:
                self.flush()
                if self.next_id is not None and self.next_id > 0 and (t - self.last_done) * 1000 >= DONE_MS:
                    self.last_done = t
                    self.tell("done", self.next_id - 1)
            while self.to_sender and self.to_sender[0][0] <= t:
                _at, _order, kind, frame_id = heapq.heappop(self.to_sender)
                self.from_viewer(kind, frame_id)
            if t >= self.next_tick - 1e-9:
                self.tick()
                self.next_tick += TICK_SECONDS
            # How far behind the viewer is: the age of the oldest screen it has not shown, less the link's delay.
            behind = (t - self.captures[0]) * 1000 - _of(self.delay_ms, t) if self.captures else 0.0
            self.lag_ms.append(max(0.0, behind))
            self.step += 1
            self.now = self.step * STEP
        return self

    # Results

    def target_at(self, t):
        return [k for at, k in self.targets if at <= t][-1]

    def mean_target(self, since=0.0, until=None):
        values = [k for at, k in self.targets if at >= since and (until is None or at < until)]
        return sum(values) / len(values)

    def lag(self, share, since=0.0, until=None):
        """The lag that `share` of the time stays under (0.95: the 95th percentile), in ms."""
        values = sorted(self.lag_ms[int(since / STEP):None if until is None else int(until / STEP)])
        return values[min(len(values) - 1, int(share * len(values)))]

    def seconds_behind(self, ms, since=0.0, until=None):
        """Seconds in which the viewer was more than `ms` behind."""
        values = self.lag_ms[int(since / STEP):None if until is None else int(until / STEP)]
        return sum(1 for v in values if v > ms) * STEP


# As measured with a real VA encoder (HEVC, 1080p, a picture of noise) through tc netem: key frames of 130 to
# 230 kB whatever the bitrate, delta frames at the budget for the 120 fps in the encoder's caps however many of the
# 60 captured a second are let through, over the WebSocket.
VA_MEASURED = dict(key_min_bytes=160000, nominal_fps=120, gap_cost=0.0, tcp=True, delay_ms=15)


class SimTest(unittest.TestCase):
    def test_a_new_stream_into_a_slow_link_catches_up(self):
        # 16 Mbit/s into 4: the first frames out cannot be taken back, but once they have drained the viewer
        # must be level, not seconds behind with the backlog taken for the link's round trip.
        sim = Sim(FlowControl(16000), capacity=4000, delay_ms=15).run(20)
        self.assertLess(sim.seconds_behind(1000), 3)
        self.assertLess(sim.lag(0.95, since=10), 100)

    def test_a_new_stream_into_a_very_slow_link_catches_up(self):
        # 1800, not 1500: at the 500 kbit/s minimum a frame is two data packets, and Reed-Solomon gives each block
        # at least two full parity packets, so the stream puts about 1600 kbit/s on the wire and 1500 cannot carry it.
        sim = Sim(FlowControl(16000), capacity=1800, delay_ms=15).run(30)
        self.assertLess(sim.seconds_behind(250, since=15), 1)

    def test_motion_after_a_still_screen_starts_where_it_left_off(self):
        # 5 s of motion, 15 s still, on a 4 Mbit/s link. The bitrate found during the motion must still be there
        # when the picture moves again, not raised under the still screen.
        sim = Sim(FlowControl(16000), capacity=4000, delay_ms=15, content=bursts(5, 15)).run(50)
        self.assertEqual(sim.target_at(39.9), sim.target_at(25.5))
        self.assertLess(sim.seconds_behind(100, since=20), 0.5)

    def test_a_va_encoder_on_a_slow_link_settles(self):
        # Every key frame is 0.3 s of a 4 Mbit/s link. The encoder's level must come to rest, not go round:
        # up to the full bitrate when the target passes it, a key frame, a backlog, a skip and another key
        # frame, the target cut to the minimum, the level down again.
        flow, gate = FlowControl(16000), FrameGate(16000)
        sim = Sim(flow, gate=gate, capacity=4000, **VA_MEASURED).run(45)
        self.assertLess(sim.seconds_behind(100, since=15), 2)
        self.assertLessEqual(sim.keys, 6)
        self.assertLess(gate.level_kbps, 16000)

    def test_a_capacity_step_down_and_back(self):
        sim = Sim(FlowControl(16000), capacity=steps((0, 40000), (10, 5000), (25, 40000))).run(50)
        self.assertLess(sim.mean_target(15, 25), 5000)
        self.assertLess(sim.lag(0.95, 15, 25), 100)
        self.assertEqual(sim.flow.target_kbps, 16000)

    def test_other_traffic_through_the_same_link(self):
        sim = Sim(FlowControl(16000), capacity=25000, cross_kbps=steps((0, 0), (10, 15000), (25, 0))).run(40)
        self.assertLess(sim.mean_target(15, 25), 10000)
        self.assertLess(sim.seconds_behind(250), 1)
        self.assertEqual(sim.flow.target_kbps, 16000)

    def test_a_capacity_that_drifts(self):
        sim = Sim(FlowControl(16000), capacity=wander(25000, 0.5), delay_ms=5, jitter_ms=2).run(40)
        self.assertLess(sim.seconds_behind(250), 1)
        self.assertGreater(sim.mean_target(), 8000)

    def test_slow_link_at_30_and_120_fps(self):
        for fps in (30, 120):
            sim = Sim(FlowControl(16000), capacity=6000, fps=fps).run(25)
            self.assertLess(sim.seconds_behind(250, since=15), 0.5)
            self.assertLess(sim.mean_target(since=15), 4800)
            self.assertGreater(sim.mean_target(since=15), 2000)

    def test_jitter_and_light_loss_keep_the_full_rate(self):
        flow = FlowControl(16000)
        sim = Sim(flow, capacity=50000, delay_ms=4, jitter_ms=3, loss=0.002).run(20)
        self.assertEqual((sim.mean_target(), sim.skipped, flow.decreases), (16000, 0, 0))

    def test_uneven_frame_sizes_keep_the_full_rate(self):
        flow = FlowControl(16000)
        sim = Sim(flow, capacity=32000, uneven=0.6).run(30)     # parity is 25 to 30 percent of a frame
        self.assertEqual((sim.mean_target(), sim.skipped), (16000, 0))

    def test_loss_without_a_queue(self):
        # Up to 3 percent of packets lost on a fast link costs no frames and no bitrate: Reed-Solomon rebuilds them.
        # At 10 percent frames are lost several times a second and the bitrate comes down, since a smaller frame is
        # fewer packets and is lost less often, but it settles well above the minimum.
        for loss in (0.005, 0.03):
            flow = FlowControl(16000)
            sim = Sim(flow, capacity=50000, delay_ms=15, loss=loss).run(30)
            self.assertEqual((flow.decreases, sim.lost_frames), (0, 0))
        flow = FlowControl(16000)
        sim = Sim(flow, capacity=50000, delay_ms=15, loss=0.1).run(30)
        self.assertLess(sim.mean_target(), 16000)
        self.assertGreater(min(k for _at, k in sim.targets), 2000)

    def test_lost_acknowledgements(self):
        sim = Sim(FlowControl(16000), capacity=8000, ack_loss=0.3).run(30)
        self.assertLess(sim.seconds_behind(250, since=15), 0.5)
        self.assertLess(sim.mean_target(since=15), 6350)

    def test_a_break_in_the_connection_does_not_freeze_the_picture(self):
        # 0.6 s with every packet lost, both ways. The frames lost whole are never acknowledged or reported;
        # without giving them up the stream skips for good.
        def broken(t):
            return 1.0 if 10 <= t < 10.6 else 0.0
        frozen = Sim(FlowControl(16000), capacity=50000, loss=broken, ack_loss=broken, stall_rule=None).run(20)
        self.assertGreater(frozen.lag_ms[-1], 9000)
        flow = FlowControl(16000)
        sim = Sim(flow, capacity=50000, loss=broken, ack_loss=broken).run(20)
        self.assertLess(sim.seconds_behind(250), 2.5)
        self.assertLess(sim.lag_ms[-1], 50)
        self.assertGreater(flow.target_kbps, 8000)

    def test_a_slow_link_is_not_taken_for_a_break(self):
        # A new stream into 4 Mbit/s over datagrams: the first frames take over two seconds to arrive, with
        # nothing sent meanwhile. They are late, not lost. Giving them up after a second of not sending puts a
        # key frame on top of the queue: 6.8 s more than a second behind in the first 30, against 1.5.
        sim = Sim(FlowControl(16000), capacity=4000, delay_ms=15).run(20)
        self.assertEqual(sim.given_up, 0)
        hasty = Sim(FlowControl(16000), capacity=4000, delay_ms=15, stall_rule="sender").run(20)
        self.assertGreater(hasty.seconds_behind(1000), sim.seconds_behind(1000) + 2)

    def test_a_long_round_trip_costs_no_bitrate(self):
        flow = FlowControl(16000)
        sim = Sim(flow, capacity=50000, delay_ms=200).run(10)
        self.assertEqual(flow.decreases, 0)
        self.assertLess(sim.skipped, 20)                      # the frames behind the first key frame, once

    def test_jitter_alone_keeps_the_rate(self):
        # 35 +/- 12 ms each way and nothing else wrong with the link. Measured from the quickest acknowledgement
        # in ten seconds, the luckiest of several hundred, jitter alone read as 40 ms of queue: over datagrams 5 cuts
        # in these 30 s. In the first 3 s the jitter is not yet measured (see jitter_ms) and it can still cost a cut
        # or two, which the bitrate makes up.
        for tcp in (False, True):
            flow = FlowControl(16000)
            sim = Sim(flow, capacity=30000, delay_ms=35, jitter_ms=12, tcp=tcp).run(30)
            self.assertLessEqual(flow.decreases, 2)
            self.assertEqual(sim.mean_target(since=20), 16000)

    def test_jitter_does_not_hide_a_queue(self):
        sim = Sim(FlowControl(16000), capacity=steps((0, 30000), (10, 5000)), delay_ms=35, jitter_ms=12).run(25)
        self.assertLess(sim.mean_target(15, 25), 5000)
        self.assertLess(sim.lag(0.95, 15, 25), 100)

    def test_a_longer_round_trip_mid_stream(self):
        # 10 ms each way, then 60 (a VPN falling back from a direct path to a relay). With the old floor left in
        # the window for ten seconds this was 14 cuts, down to the minimum. One cut shows the delay is not the
        # stream's own, and the bitrate is back within a few seconds.
        for tcp in (False, True):
            flow = FlowControl(16000)
            sim = Sim(flow, capacity=40000, delay_ms=steps((0, 10), (10, 60)), tcp=tcp).run(20)
            self.assertLessEqual(flow.decreases, 1)
            self.assertEqual(sim.target_at(16), 16000)

    def test_a_round_trip_past_the_skip_limit_mid_stream(self):
        # 10 ms each way, then 110: every frame now takes longer than the skip limit, so the stream skips until the
        # floor follows. Before, that went on for ten seconds: 14 cuts, a mean of 1012 kbit/s from 20 to 30 s, and
        # 39 key frames over datagrams.
        for tcp in (False, True):
            flow = FlowControl(16000)
            sim = Sim(flow, capacity=40000, delay_ms=steps((0, 10), (10, 110)), tcp=tcp).run(30)
            self.assertLessEqual(flow.decreases, 5)
            self.assertGreater(sim.mean_target(20, 30), 10000)
            self.assertLess(sim.keys, 15)

    def test_a_queue_after_a_longer_round_trip_is_still_seen(self):
        sim = Sim(FlowControl(16000), capacity=steps((0, 40000), (20, 5000)), delay_ms=steps((0, 10), (10, 60))).run(35)
        self.assertLess(sim.mean_target(25, 35), 5000)
        self.assertLess(sim.lag(0.95, 25, 35), 100)


if __name__ == "__main__":
    unittest.main()
