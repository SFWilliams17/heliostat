"""Keep the stream's delay short when the connection gets slow or uneven.

The stream runs over TCP, which never drops data: on a link that cannot keep up, frames queue up, and each new frame
waits behind the old ones. The delay keeps growing until the link recovers. The page acknowledges every frame it
receives, and this module uses those acknowledgements to see the queue and act on it:

- Queue delay: how much longer acknowledgements take now than the fastest seen in the last few seconds. That
  extra time is frames waiting somewhere on the way.
- Backlog: the age of the oldest frame not yet acknowledged.

Two things look like a queue and are not one:
- Jitter. The fastest acknowledgement in ten seconds is the luckiest of several hundred, about three standard
  deviations below a typical one: at 35 +/- 12 ms each way that alone reads as 40 ms of queue, and the bitrate went
  to the minimum on a link with room to spare. So the queue is measured from the lowest the smoothed delay has
  been (see jitter_ms), which is what a typical frame takes when nothing is waiting.
- A longer path. When the round trip steps up and stays there (a VPN falling back from a direct path to a relay),
  the old floor stays in the window for ten seconds, and the difference reads as a queue the whole time. A queue
  of this stream's own drains once the bitrate is cut; one that stays level through a cut is the path, and the
  floor moves up to it (see _follow_path).

Both leave out the time a frame needs just to be sent (`send_ms`): a key frame can be ten or more times the size of
a delta frame, and it, and the frames right behind it, take longer to arrive because of its length, not because of
a queue. Without this a link with room to spare reads key frames as congestion and cuts bitrate it could carry.

Two actions:
- Rate: lower the bitrate quickly when the queue grows, raise it slowly when the queue is empty and the stream is
  using what it has (a still screen proves nothing about the link). With a VA encoder the sender meets the target
  by leaving frames out (frame_gate.py) rather than by changing the encoder's bitrate.
- Skipping: when the backlog passes a limit, stop sending changes (delta frames) and send a fresh key frame once
  the backlog has cleared, so the viewer jumps to the present instead of replaying the past.
"""
import collections
import time


def _clock(now):
    return time.monotonic() if now is None else now

TICK_SECONDS = 0.25
SEND_RATE_SECONDS = 1.0   # what the stream has really been sending, measured over this long (see _send_ms)
SEND_HEADROOM = 1.25      # the modelled send queue drains this much faster than the stream sends (see _send_ms)
PAUSE_SECONDS = 0.1       # no acknowledgement for this long: the stream paused (a still screen)
USED_SHARE = 0.25         # the bitrate only goes up while the stream sends at least this share of it (see tick)
KEY_COST_ROOM = 1.5       # behind a key frame, a skip begins only at this many times what a key frame costs,
KEY_COST_SETTLE = 4.0     # "behind" lasting this many times what it costs (see skip_limit_ms)
KEY_COST_LIMIT_MS = 1000  # the most a key frame's cost counts for there
STALL_SECONDS = 1.0       # frames out, and nothing sent or acknowledged for this long: see give_up_stalled
STALL_SECONDS_MOST = 8.0  # however large the frame waited for
QUEUE_CUT_MS = 40         # a queue longer than this lowers the bitrate
QUEUE_LOW_MS = 10         # and one shorter than this lets it rise
FLOOR_SECONDS = 10.0      # the floor is the quickest acknowledgement over this long
SMOOTH_SAMPLES = 5        # the smoothed delay counts for jitter_ms once it has taken this many samples since a pause
SMOOTH_HISTORY = 3.0      # and once it has this many seconds of history
TREND_SECONDS = 1.0       # the queue's trend is measured over at most this long since the last cut or skip
TREND_MIN_SECONDS = 0.2   # and at least this long
RISING_MS_PER_S = 30      # a queue growing faster than this is a queue, however much jitter there is
PATH_WAIT = 0.5           # after a cut, how long before a queue that has not moved is taken for the path
PATH_LEVEL_MS = 10        # not moved: the lowest reading in each half of that time within this of each other


class FlowControl:
    def __init__(self, max_kbps, min_kbps=500, start_kbps=None):
        self.max_kbps = max_kbps
        self.min_kbps = min(min_kbps, max_kbps)
        self.target_kbps = start_kbps or max_kbps
        self.unacked = collections.OrderedDict()       # frame id -> (sent at, bytes, ms needed just to send it)
        self.ack_delays = collections.deque()          # (at, delay ms, send ms), last 10 s, for the floor
        self.recent_ms = None                          # smoothed acknowledgement delay
        self.recent_queue_ms = None                    # smoothed queue delay of each acknowledged frame
        self.smoothed_since_pause = 0                  # samples in recent_queue_ms since the last pause
        self.smooth_delays = collections.deque()       # (at, floor + recent_queue_ms), last 10 s, for jitter_ms
        self.queue_samples = collections.deque()       # (at, queue ms) since the last cut or skip, for the trend
        self.path_check = False                        # a cut was made and _follow_path has not looked at it yet
        self.sent_at_cut = 0.0                         # bytes a second sent when the last cut was made
        self.sent_recently = collections.deque()       # (at, bytes) over the last SEND_RATE_SECONDS
        self.sent_recently_bytes = 0
        self.ahead_bytes = 0.0                         # bytes still going out ahead of the next frame, as modelled
        self.ahead_at = None
        self.last_decrease = 0.0
        self.last_increase = 0.0
        self.skipping = False
        self.skip_limit_held = 0.0                     # the skip limit when the current skip began
        self.key_next = False                          # the next frame sent is a key frame
        self.key_ends_skip = False                     # and this module asked for it, to end a skip
        self.key_id = None                             # the last key frame sent, until it is acknowledged
        self.key_delay_ms = None                       # how long the last key frame acknowledged took
        self.key_room_from = None                      # when the last key frame no skip asked for went out
        self.asked_since_clear = False
        self.moved_at = None                           # when a frame was last sent, acknowledged or reported done
        self.losses = 0                                # frames the viewer could not rebuild, since the last tick
        self.bytes_acked = 0
        self.decreases = 0
        self.floor_followed = 0.0     # how far the floor last moved up (_follow_path), so a test can tell a path from a transfer

    # Events

    def on_send(self, frame_id, size, now=None):
        now = _clock(now)
        self.moved_at = now
        if self.key_next:
            self.key_id, self.key_next = frame_id, False
            self.key_room_from = None if self.key_ends_skip else now
        self.unacked[frame_id] = (now, size, self._send_ms(size, now))
        while len(self.unacked) > 2000:  # a viewer that stopped acknowledging; do not grow without end
            self.unacked.popitem(last=False)

    def _send_ms(self, size, now):
        """How long this frame needs just to be sent, counting what is still going out ahead of it: the frames
        before it, modelled as a queue. The model drains SEND_HEADROOM times faster than the stream sends (its
        target or, if higher, what really went out in the last second, key frames included), so it empties between
        bursts and only ever holds a burst. Drained at exactly the stream's rate it would never empty, and would grow
        in step with a real queue whenever the stream sends more than the link carries, hiding it."""
        self.sent_recently.append((now, size))
        self.sent_recently_bytes += size
        rate = SEND_HEADROOM * max(self.target_kbps * 125, self._sent_rate(now))  # bytes/s
        if self.ahead_at is not None:
            self.ahead_bytes = max(0.0, self.ahead_bytes - (now - self.ahead_at) * rate)
        self.ahead_at = now
        self.ahead_bytes += size
        return self.ahead_bytes / rate * 1000

    def _sent_rate(self, now):
        """Bytes a second the stream has really sent, over the last SEND_RATE_SECONDS."""
        while self.sent_recently and now - self.sent_recently[0][0] > SEND_RATE_SECONDS:
            self.sent_recently_bytes -= self.sent_recently.popleft()[1]
        return self.sent_recently_bytes / SEND_RATE_SECONDS

    def on_ack(self, frame_id, now=None):
        now = _clock(now)
        entry = self.unacked.get(frame_id)
        if entry is None:
            return
        # Everything up to this id has arrived too (TCP keeps order).
        while self.unacked:
            fid, (sent, size, _send) = next(iter(self.unacked.items()))
            if fid > frame_id:
                break
            self.unacked.popitem(last=False)
            self.bytes_acked += size
        delay, send = (now - entry[0]) * 1000, entry[2]
        self.moved_at = now
        before = self.ack_delays[-1] if self.ack_delays else None
        if self.skipping and before is not None and delay <= self.floor_ms():
            # Delays that are not rising are not a backlog: the link is long, not slow (see skip_limit_ms).
            self.skip_limit_held = float("inf")
        if frame_id == self.key_id:
            self.key_delay_ms, self.key_id = delay, None
        self.ack_delays.append((now, delay, send))
        while self.ack_delays and now - self.ack_delays[0][0] > FLOOR_SECONDS:
            self.ack_delays.popleft()
        self.recent_ms = delay if self.recent_ms is None else 0.7 * self.recent_ms + 0.3 * delay
        # Queue: the delay beyond the quickest one lately, less the send time beyond what that quickest frame
        # needed. The floor is the quickest delay as measured, never less its send time: the send time is worked out
        # at the stream's rate, and on a faster link it is more than the frame really took. Taken off a key frame's
        # delay, that leaves a figure below the link's round trip, which as a floor would make every later
        # frame look queued.
        _at, floor, floor_send = min(self.ack_delays, key=lambda e: e[1])
        queue = max(0.0, delay - floor - max(0.0, send - floor_send))
        # After a pause the average is of frames from before it and says nothing about the link now. A still
        # screen sends a frame a second: averaged in, a queue that emptied when the stream stopped would go on
        # reading as a queue, and go on lowering the bitrate, for several seconds.
        paused = before is None or now - before[0] >= PAUSE_SECONDS
        self.recent_queue_ms = queue if paused or self.recent_queue_ms is None else (
            0.7 * self.recent_queue_ms + 0.3 * queue)
        # The smoothed delay, for jitter_ms: only once it averages several frames. The first sample after a pause
        # is a single frame's delay, as lucky or unlucky as any.
        self.smoothed_since_pause = 1 if paused else self.smoothed_since_pause + 1
        if self.smoothed_since_pause >= SMOOTH_SAMPLES:
            self.smooth_delays.append((now, floor + self.recent_queue_ms))
        while self.smooth_delays and now - self.smooth_delays[0][0] > FLOOR_SECONDS:
            self.smooth_delays.popleft()
        self.queue_samples.append((now, queue))
        while now - self.queue_samples[0][0] > TREND_SECONDS:
            self.queue_samples.popleft()

    def on_done(self, frame_id, now=None):
        """The viewer has finished with every frame up to this id (shown or given up). On the datagram path a frame's
        acknowledgement can be lost, and the page repeats this every 100 ms, so the backlog cannot stay stuck on a
        frame whose acknowledgement never came (that would stall the stream: skipping until the backlog clears,
        with nothing sent that could clear it). Takes no delay sample: the repeat's timing says nothing about the link."""
        while self.unacked:
            fid, (_sent, size, _send) = next(iter(self.unacked.items()))
            if fid > frame_id:
                break
            self.unacked.popitem(last=False)
            self.bytes_acked += size
            self.moved_at = _clock(now)

    def give_up_stalled(self, now=None):
        """For the datagram path, every tick. A frame lost whole is one the page never saw: it cannot acknowledge
        it or report it lost, and only gives it up once a later frame arrives. When the lost frames are the last
        ones sent (a break in the connection, or one repeat of a still screen) and they are old enough to start a
        skip, no later frame is ever sent and the picture freezes for good. So when frames are out and nothing has
        been sent, acknowledged or reported done for long enough, they are counted as lost, and the skip ends with
        the next key frame. Returns how many frames were given up.

        Long enough is STALL_SECONDS, or six times the floor on a long link, or the time the oldest frame out
        would take at the lowest bitrate the stream may use, if that is longer (up to STALL_SECONDS_MOST): a key
        frame into a slow link is silent for seconds without being lost, and a key frame sent on top of it would
        only add to the queue. The same makes the wait longer after each key frame sent into a link that is
        down. Acknowledgements still coming in, however slowly, are a queue draining and not a stall.

        Not for the WebSocket: TCP delivers every frame in the end, and silence there is a stalled link."""
        now = _clock(now)
        if not self.unacked:
            return 0
        oldest_bytes = next(iter(self.unacked.values()))[1]
        wait = max(STALL_SECONDS, 6 * (self.floor_ms() or 0.0) / 1000,
                   min(STALL_SECONDS_MOST, oldest_bytes / (self.min_kbps * 125)))
        if now - self.moved_at <= wait:
            return 0
        count = len(self.unacked)
        self.on_done(next(reversed(self.unacked)), now)
        return count

    # Signals

    def floor_ms(self):
        """The quickest acknowledgement lately: the link's round trip with no queue."""
        return min((d for _, d, _s in self.ack_delays), default=None)

    def queue_ms(self):
        """The smoothed queue delay, less what jitter alone puts there."""
        return max(0.0, (self.recent_queue_ms or 0.0) - self.jitter_ms())

    def jitter_ms(self):
        """How far the lowest smoothed delay of the last ten seconds is above the floor. The floor is one lucky
        frame; the smoothed delay at its lowest is what a frame takes with nothing waiting. On a steady link the two
        are within a millisecond or two; with jitter they are apart by one and a half to two times its spread
        (measured: 18 ms at 12 ms), all of which would otherwise read as a queue. A queue of this stream's own does
        not raise it: between bursts the smoothed delay comes down to the floor. Not trusted on a short history (the
        start, or just after a skip, when the history holds a queue draining)."""
        floor = self.floor_ms()
        if floor is None or not self.smooth_delays or (
                self.smooth_delays[-1][0] - self.smooth_delays[0][0] < SMOOTH_HISTORY):
            return 0.0
        return max(0.0, min(d for _at, d in self.smooth_delays) - floor)

    def _queue_rising(self):
        """Whether the queue samples since the last cut or skip are growing faster than RISING_MS_PER_S (least
        squares). Jitter moves single samples a long way but hardly moves the slope over a fraction of a second, so
        this catches a queue starting to build before the jitter allowance is used up."""
        s = self.queue_samples
        if len(s) < 6 or s[-1][0] - s[0][0] < TREND_MIN_SECONDS:
            return False
        mean_at = sum(at for at, _q in s) / len(s)
        mean_q = sum(q for _at, q in s) / len(s)
        spread = sum((at - mean_at) ** 2 for at, _q in s)
        return spread > 0 and sum((at - mean_at) * (q - mean_q) for at, q in s) / spread > RISING_MS_PER_S

    def _follow_path(self, now):
        """After a cut, a queue of this stream's own drains: the stream now sends less than the link carries. If
        instead every frame since the cut still reads as queued, by about the same amount, and the stream did send
        less, the delay is the path's (a longer route), not a queue, and the floor moves up to it. Left in the
        window, the old floor would read as a queue for ten seconds and cut the bitrate every half second. Frames
        skipped count as sending less: a step past the skip limit makes the stream skip until the floor follows.

        A queue mistaken for the path costs little: its frames are the new floor only until a frame comes through
        quicker, and the floor is the quickest."""
        if not self.path_check or now - self.last_decrease < max(PATH_WAIT, 2 * (self.floor_ms() or 0.0) / 1000 + 0.25):
            return
        self.path_check = False
        # The delays as measured, not less the send time: the send time is worked out at the stream's rate, so
        # behind a key frame on a fast link it is too long and the queue readings scatter. The quickest frame in
        # each half is one that waited behind nothing.
        s = [(at, delay) for at, delay, _send in self.ack_delays if at >= self.last_decrease]
        if len(s) < 6 or s[-1][0] - s[0][0] < PATH_WAIT / 2:
            return
        middle = (s[0][0] + s[-1][0]) / 2
        before = min(d for at, d in s if at <= middle)
        after = min(d for at, d in s if at > middle)
        if min(before, after) - self.floor_ms() <= QUEUE_CUT_MS or abs(after - before) > PATH_LEVEL_MS:
            return
        sent = self._sent_rate(now)
        if sent > 0.9 * self.sent_at_cut and sent >= USED_SHARE * self.target_kbps * 125:
            return
        old = self.floor_ms()
        while self.ack_delays and self.ack_delays[0][0] < self.last_decrease:
            self.ack_delays.popleft()
        while self.smooth_delays and self.smooth_delays[0][0] < self.last_decrease:
            self.smooth_delays.popleft()
        shift = self.floor_ms() - old
        self.queue_samples = collections.deque((at, max(0.0, q - shift)) for at, q in self.queue_samples)
        self.recent_queue_ms = max(0.0, self.recent_queue_ms - shift)
        # A competing transfer that holds the queue flat and then stops looks like a longer path. If the floor
        # moved, the stream will not cut again for that queue, so the competing-transfer test has to see this.
        self.floor_followed = shift

    def backlog_ms(self, now=None):
        """Age of the oldest frame not yet acknowledged, less the time it needed just to be sent."""
        if not self.unacked:
            return 0.0
        sent, _size, send_ms = next(iter(self.unacked.values()))
        return max(0.0, (_clock(now) - sent) * 1000 - send_ms)

    def skip_limit_ms(self, now=None):
        floor = self.floor_ms() or 0.0
        limit = max(150.0, 3 * floor)
        # A key frame hardly shrinks with the bitrate: on a slow link it takes several times the limit to send,
        # and the frames behind it wait for it. When the encoder sends one that no skip asked for (it restarted
        # at a new bitrate, its regular one came up, the page asked after a loss), a skip then would end in
        # another key frame as long, with the frames behind that one waiting in turn. So for a while after such
        # a key frame the backlog must pass what a key frame costs (what the last one acknowledged took beyond
        # the round trip) before a skip begins. A key frame that ends a skip gets no such room: the link was
        # over its rate a moment ago and may still be.
        if self.key_delay_ms is not None and self.key_room_from is not None:
            cost = min(KEY_COST_LIMIT_MS, self.key_delay_ms - floor)
            if (_clock(now) - self.key_room_from) * 1000 < KEY_COST_SETTLE * cost:
                limit = max(limit, KEY_COST_ROOM * cost)
        # While frames are being skipped, the limit that began the skip is the most it can be. The frames
        # acknowledged during a skip waited in the backlog; when they are the only samples there are (a new
        # connection, whose first frame is a key frame sent into a link slower than the starting bitrate), their
        # delay becomes the floor, and three times that would end the skip with the backlog still there.
        return min(limit, self.skip_limit_held) if self.skipping else limit

    # Decisions

    def should_skip(self, key, now=None):
        """Whether to leave out this frame. Returns (skip, ask_for_key_frame)."""
        backlog = self.backlog_ms(now)
        limit = self.skip_limit_ms(now)
        if backlog > limit:
            self.skip_limit_held = limit
            self.skipping = True
            self.asked_since_clear = False
            return True, False
        ends_skip = self.skipping
        if self.skipping:
            if not key:
                # Backlog cleared, but a delta frame cannot be decoded after skipped ones: ask for a key frame now
                # (one asked for earlier may itself have been skipped) and skip until it comes.
                ask = not self.asked_since_clear
                self.asked_since_clear = True
                return True, ask
            self.skipping = False
            # What was measured before is a backlog that has been thrown away: it says nothing about the trend from
            # here, and the smoothed delays it held would pass for jitter.
            self.queue_samples.clear()
            self.smooth_delays.clear()
        self.key_next, self.key_ends_skip = key, ends_skip
        return False, False

    def note_loss(self):
        """A frame was lost for good on the datagram path (more loss than its error correction could repair)."""
        self.losses += 1

    def tick(self, now=None):
        """Called every TICK_SECONDS. Returns a new bitrate in kbit/s, or None to keep the current one."""
        now = _clock(now)
        self._follow_path(now)
        queue = self.queue_ms()
        backlog = self.backlog_ms(now)
        old = self.target_kbps
        # Two or more unrepairable frames in a quarter second: smaller frames lose fewer packets each.
        lossy = self.losses >= 2
        self.losses = 0
        # A queue past the limit with the jitter taken off, or one growing that is past it before (the jitter
        # allowance would otherwise delay the cut by as much as the allowance).
        rising = (self.recent_queue_ms or 0.0) > QUEUE_CUT_MS and self._queue_rising()
        if ((queue > QUEUE_CUT_MS or rising or backlog > self.skip_limit_ms(now) or lossy)
                and now - self.last_decrease > 0.5):
            self.target_kbps = max(self.min_kbps, int(self.target_kbps * 0.7))
            self.last_decrease = now
            self.decreases += 1
            # The trend from here shows whether the cut was enough (see _queue_rising and _follow_path).
            self.queue_samples.clear()
            self.path_check, self.sent_at_cut = True, self._sent_rate(now)
        elif (queue < QUEUE_LOW_MS and now - self.last_decrease > 2 and now - self.last_increase > 0.5
              and self._sent_rate(now) >= USED_SHARE * self.target_kbps * 125):
            # Only while the stream is really using the bitrate: an empty queue under a still screen says nothing
            # about what the link carries. Raised then, the bitrate is back at the maximum by the time the picture
            # moves again, and on a link that was slow a minute ago the first second of motion goes out far over
            # what it carries.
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
            "jitterMs": round(self.jitter_ms(), 1),
            "backlogMs": round(self.backlog_ms(now), 1),
            "unacked": len(self.unacked),
            "skipping": self.skipping,
            "decreases": self.decreases,
            "floorFollowedMs": round(self.floor_followed, 1),
        }
