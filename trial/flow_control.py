"""Keep the stream's delay short when the connection gets slow or uneven.

The stream runs over TCP, which never drops data: on a link that cannot keep up, frames queue up, and each new frame
waits behind the old ones. The delay keeps growing until the link recovers. The page acknowledges every frame it
receives, and this module uses those acknowledgements to see the queue and act on it:

- Queue delay: how much longer acknowledgements take now than the fastest seen in the last few seconds. That
  extra time is frames waiting somewhere on the way.
- Backlog: the age of the oldest frame not yet acknowledged.

Two actions:
- Rate: lower the bitrate quickly when the queue grows, raise it slowly when the queue is empty. With a VA encoder
  the sender meets the target by leaving frames out (frame_gate.py) rather than by changing the encoder's bitrate.
- Skipping: when the backlog passes a limit, stop sending changes (delta frames) and send a fresh key frame once
  the backlog has cleared, so the viewer jumps to the present instead of replaying the past.
"""
import collections
import time


def _clock(now):
    return time.monotonic() if now is None else now

TICK_SECONDS = 0.25


class FlowControl:
    def __init__(self, max_kbps, min_kbps=500, start_kbps=None):
        self.max_kbps = max_kbps
        self.min_kbps = min(min_kbps, max_kbps)
        self.target_kbps = start_kbps or max_kbps
        self.unacked = collections.OrderedDict()       # frame id -> (sent at, bytes)
        self.ack_delays = collections.deque()          # (at, delay ms), last 10 s, for the floor
        self.recent_ms = None                          # smoothed acknowledgement delay
        self.last_decrease = 0.0
        self.last_increase = 0.0
        self.skipping = False
        self.asked_since_clear = False
        self.losses = 0                                # frames the viewer could not rebuild, since the last tick
        self.bytes_acked = 0
        self.decreases = 0

    # Events

    def on_send(self, frame_id, size, now=None):
        self.unacked[frame_id] = (_clock(now), size)
        while len(self.unacked) > 2000:  # a viewer that stopped acknowledging; do not grow without end
            self.unacked.popitem(last=False)

    def on_ack(self, frame_id, now=None):
        now = _clock(now)
        entry = self.unacked.get(frame_id)
        if entry is None:
            return
        # Everything up to this id has arrived too (TCP keeps order).
        while self.unacked:
            fid, (sent, size) = next(iter(self.unacked.items()))
            if fid > frame_id:
                break
            self.unacked.popitem(last=False)
            self.bytes_acked += size
        delay = (now - entry[0]) * 1000
        self.ack_delays.append((now, delay))
        while self.ack_delays and now - self.ack_delays[0][0] > 10:
            self.ack_delays.popleft()
        self.recent_ms = delay if self.recent_ms is None else 0.7 * self.recent_ms + 0.3 * delay

    def on_done(self, frame_id):
        """The viewer has finished with every frame up to this id (shown or given up). On the datagram path a frame's
        acknowledgement can be lost, and the page repeats this every 100 ms, so the backlog cannot stay stuck on a
        frame whose acknowledgement never came (that stalled the stream once: skipping until the backlog clears,
        with nothing sent that could clear it). Takes no delay sample: the repeat's timing says nothing about the link."""
        while self.unacked:
            fid, (_sent, size) = next(iter(self.unacked.items()))
            if fid > frame_id:
                break
            self.unacked.popitem(last=False)
            self.bytes_acked += size

    # Signals

    def floor_ms(self):
        return min((d for _, d in self.ack_delays), default=None)

    def queue_ms(self):
        floor = self.floor_ms()
        if floor is None or self.recent_ms is None:
            return 0.0
        return max(0.0, self.recent_ms - floor)

    def backlog_ms(self, now=None):
        if not self.unacked:
            return 0.0
        oldest = next(iter(self.unacked.values()))[0]
        return (_clock(now) - oldest) * 1000

    def skip_limit_ms(self):
        floor = self.floor_ms() or 0.0
        return max(150.0, 3 * floor)

    # Decisions

    def should_skip(self, key, now=None):
        """Whether to leave out this frame. Returns (skip, ask_for_key_frame)."""
        backlog = self.backlog_ms(now)
        if backlog > self.skip_limit_ms():
            self.skipping = True
            self.asked_since_clear = False
            return True, False
        if self.skipping:
            if not key:
                # Backlog cleared, but a delta frame cannot be decoded after skipped ones: ask for a key frame now
                # (one asked for earlier may itself have been skipped) and skip until it comes.
                ask = not self.asked_since_clear
                self.asked_since_clear = True
                return True, ask
            self.skipping = False
        return False, False

    def note_loss(self):
        """A frame was lost for good on the datagram path (more loss than its error correction could repair)."""
        self.losses += 1

    def tick(self, now=None):
        """Called every TICK_SECONDS. Returns a new bitrate in kbit/s, or None to keep the current one."""
        now = _clock(now)
        queue = self.queue_ms()
        backlog = self.backlog_ms(now)
        old = self.target_kbps
        # Two or more unrepairable frames in a quarter second: smaller frames lose fewer packets each.
        lossy = self.losses >= 2
        self.losses = 0
        if (queue > 40 or backlog > self.skip_limit_ms() or lossy) and now - self.last_decrease > 0.5:
            self.target_kbps = max(self.min_kbps, int(self.target_kbps * 0.7))
            self.last_decrease = now
            self.decreases += 1
        elif queue < 10 and now - self.last_decrease > 2 and now - self.last_increase > 0.5:
            self.target_kbps = min(self.max_kbps, int(self.target_kbps * 1.08 + 50))
            self.last_increase = now
        return self.target_kbps if self.target_kbps != old else None

    def stats(self, now=None):
        floor = self.floor_ms()
        return {
            "targetKbps": self.target_kbps,
            "ackFloorMs": round(floor, 1) if floor is not None else None,
            "ackMs": round(self.recent_ms, 1) if self.recent_ms is not None else None,
            "queueMs": round(self.queue_ms(), 1),
            "backlogMs": round(self.backlog_ms(now), 1),
            "unacked": len(self.unacked),
            "skipping": self.skipping,
            "decreases": self.decreases,
        }
