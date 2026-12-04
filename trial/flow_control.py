"""Keep the stream's delay short when the connection gets slow or uneven.

On a link that cannot keep up, frames queue up somewhere on the way, and each new frame waits behind the old ones.
The page acknowledges every frame it receives, and this module uses those acknowledgements to see the queue, to
measure what the link really delivers, and to act:

- Queue delay: how much longer acknowledgements take now than they do with nothing waiting, less the time a frame
  needs just to be sent. A key frame can be ten times a delta frame; it, and the frames right behind it, arrive later
  because of its length, not because of a queue (see _send_ms).
- Delivered rate: video bytes acknowledged per second. While a queue stands, frames arrive at the pace of the
  link, so this is what the link carries (for video, after sound, error correction and headers).
- Backlog: the age of the oldest frame not yet acknowledged, less its own send time.

Decisions:
- A cut aims at the link: the target becomes a share (CUT_SHARE) of what was delivered while the queue stood.
  After a cut the queue built at the old rate still has to drain, and every
  acknowledgement for a while still shows it. So the next cut is not made because of that queue: it waits until a
  frame sent after the cut is acknowledged with the queue gone (then the cut worked), and in the meantime cuts again
  only if the target is still above what the link is now shown to deliver (the first cut may have aimed at a rate
  measured partly before the queue began). The old rule cut
  by 0.7 every half second while the old queue drained, and one real queue took the target from 16000 to the floor.
- The ramp back up is slow near the last link rate measured, and fast once the target is well past it with no
  queue and the link has delivered well past it too (the link got faster, or the cap lifted). Fast from just past
  it overshot a real 4 Mbit/s cap by a quarter every few seconds: the link rate measured while a queue drains is a
  little low.
- Losses: frames given up with no queue to explain them cut the target, and the target at that cut is a ceiling
  until frames stop being lost: on a lossy link a bigger frame is more packets and more of them lost.
- Skipping: when the backlog passes a limit, stop sending changes (delta frames) and send a fresh key frame once
  the backlog has cleared, so the viewer jumps to the present instead of replaying the past. A skip is only worth
  it for a backlog well beyond what that key frame takes to send: on a slow link a skip for less ended in a key
  frame that queued the next skip, round and round. Once the link's rate is
  known the backlog is predicted, not waited for: the bytes still out / that rate, without key frames. Waiting for
  the oldest frame to grow old let a stream at 16 Mbit/s put seconds of video into a 1.5 Mbit/s link before the
  skip began. Key frames are left out because skipping does not make one already sent arrive sooner, and every skip
  ends in another.
- Frames lost whole are never acknowledged; when nothing at all comes back for long enough they are counted as
  given up (see _give_up_stalled), so a skip cannot wait forever.

The figures (shares, waits, steps) and why: docs/baseline.md, "Flow control on a link that is too small".
"""
import collections
import time


def _clock(now):
    return time.monotonic() if now is None else now


TICK_SECONDS = 0.25
FLOOR_SECONDS = 10.0       # the delay with nothing waiting is the lowest smoothed delay over this long
FLOOR_RISE_MS = 5.0        # but it rises at most this many ms a second (see on_ack)
QUEUE_CUT_MS = 40          # a queue longer than this lowers the bitrate
QUEUE_LOW_MS = 10          # and one shorter than this counts as drained
JITTER_TIMES = 2.0         # both move up by this many times the delay's usual spread (see jitter_ms)
SMOOTH = 0.3               # weight of each new delay sample
PAUSE_SECONDS = 0.1        # no acknowledgement for this long: the stream paused (a still screen)
RATE_SECONDS = 0.5         # the delivered rate is measured over the acknowledgements of this long
RATE_MOST_SECONDS = 1.5    # or longer, up to this, to have RATE_ACKS of them (a slow link carries few, large frames)
RATE_ACKS = 4
RATE_MIN_SECONDS = 0.2     # and needs at least this long of them
SENT_SECONDS = 1.0         # what the stream really sends, measured over this long
SEND_HEADROOM = 1.25       # the modelled send queue drains this much faster than the stream's target
CUT_SHARE = 0.85           # a cut aims at this share of what the link delivers
CUT_LEAST = 0.9            # a cut takes at least this much off (target x this at most)
CUT_BLIND = 0.7            # a cut with no delivered rate to aim at
RECUT_SECONDS = 0.5        # while draining, the delivered rate is looked at again this often
RECUT_ABOVE = 1.1          # and the target cut again if it is this far above the aim
DRAIN_MOST_SECONDS = 4.0   # a drain that has not finished by then: the queue is not draining, aim again
RAISE_WAIT = 1.0           # after the queue has drained, wait this long before raising
RAISE_EVERY = 0.5
BELOW_STEP = 0.04          # under NEAR_FROM times the last link rate measured: this much a step
NEAR_FROM = 0.9
NEAR_STEP = 0.02           # from there to NEAR_TO times it: this much, so a queue builds slowly and is seen small
NEAR_TO = 1.1
FAST_STEP = 0.25           # past that, or with no link rate known: this much a step
USED_SHARE = 0.3           # the bitrate only goes up while the stream sends at least this share of it
LINK_FORGET_SECONDS = 60.0  # a link rate this old is forgotten
SKIP_MS = 250              # a backlog longer than this starts a skip
SKIP_KEY_TIMES = 2.0       # and longer than this many times what the key frame that ends it would take to send
BRAKE_SECONDS = 0.2        # sent more than BRAKE_TIMES what was acknowledged over this long, with the oldest frame out
BRAKE_TIMES = 2.0          # waiting past the queue threshold: the link is far smaller than the stream; skip at once
HELD_SECONDS = 0.5         # after a frame is reported lost: acknowledgements held behind it say nothing of the link
ASK_AGAIN_SECONDS = 0.5    # skipping and waiting for a key frame: ask again this often until one comes
STALL_SECONDS = 1.0        # frames out, nothing acknowledged or reported done for this long: given up
LOSS_CUT = 0.7             # LOSS_COUNT frames lost within LOSS_SECONDS: smaller frames lose fewer packets each
LOSS_COUNT = 2
LOSS_SECONDS = 2.0         # two in a tick, as it was, almost never happened at 1 to 2 losses a second
LOSS_EVERY = 1.0           # at most one loss cut this often
LOSS_QUIET_SECONDS = 10.0  # the loss limit is forgotten after this long with no frame lost
EARLY = 0.05               # ticks come every TICK_SECONDS give or take a little; a wait of n ticks allows for this


class FlowControl:
    def __init__(self, max_kbps, min_kbps=500, start_kbps=None):
        self.max_kbps = max_kbps
        self.min_kbps = min(min_kbps, max_kbps)
        self.target_kbps = start_kbps or max_kbps
        self.unacked = collections.OrderedDict()   # frame id -> (sent at, bytes, ms needed just to send it, key)
        self.unacked_bytes = 0                     # bytes of the frames in unacked, key frames left out
        self.last_id = 0                           # the last frame sent
        self.recent_ms = None                      # smoothed delay, less send time
        self.spread_ms = 0.0                       # smoothed distance of each delay from recent_ms
        self.smooth_history = collections.deque()  # (at, recent_ms), for the floor
        self.floor_kept = None                     # the floor, which rises slowly (FLOOR_RISE_MS)
        self.floor_at = None
        self.raw_history = collections.deque()     # (at, delay as measured), for the shortest delay
        self.last_ack_at = None
        self.delivered = collections.deque()       # (at, bytes) of acknowledged frames, for the delivered rate
        self.sent = collections.deque()            # (at, bytes) of frames sent, for the sent rate
        self.sent_bytes = 0
        self.ahead_bytes = 0.0                     # bytes still going out ahead of the next frame, as modelled
        self.ahead_at = None
        self.key_bytes = None                      # the last key frame's size
        self.key_target_s = 0.0                    # and its size in seconds of the target it was sent at
        self.link_kbps = None                      # what the link delivered when it last had a queue
        self.link_at = None
        self.loss_kbps = None                      # a ceiling: the lowest target at which losses forced a cut lately
        self.loss_at = None
        self.draining = False                      # a cut was made and its effect has not shown yet
        self.cut_id = 0                            # the last frame sent before that cut
        self.drained_at = None
        self.last_decrease = -1e9
        self.last_increase = -1e9
        self.moved_at = None                       # when a frame was last sent, acknowledged or reported done
        self.skipping = False
        self.braked = False                        # braking() stopped a frame since the last tick
        self.asked_at = None                       # when this skip last asked for a key frame
        self.losses = 0
        self.loss_times = collections.deque()      # when frames were reported lost, for the loss rate
        self.lost_at = None                        # when the page last reported a frame given up
        self.bytes_acked = 0
        self.decreases = 0
        self.given_up = 0

    # Events

    def on_send(self, frame_id, size, now=None, key=False):
        now = _clock(now)
        self.last_id = frame_id
        self.moved_at = now
        if key:
            self.key_bytes = size
            self.key_target_s = size * 8 / (self.target_kbps * 1000)
        self.sent.append((now, size))
        self.sent_bytes += size
        self.unacked[frame_id] = (now, size, self._send_ms(size, now), key)
        self.unacked_bytes += 0 if key else size
        while len(self.unacked) > 2000:  # a viewer that stopped acknowledging; do not grow without end
            _sent, old, _send, old_key = self.unacked.popitem(last=False)[1]
            self.unacked_bytes -= 0 if old_key else old

    def _send_ms(self, size, now):
        """How long this frame needs just to be sent, counting what is still going out ahead of it, modelled as a
        queue that drains SEND_HEADROOM times faster than the target. It empties between bursts and only ever holds
        a burst (a key frame, a frame that overshot). Drained at the stream's own rate it would grow in step with a
        real queue whenever the stream sends more than the link carries, and hide it."""
        rate = SEND_HEADROOM * self.target_kbps * 125   # bytes/s
        if self.ahead_at is not None:
            self.ahead_bytes = max(0.0, self.ahead_bytes - (now - self.ahead_at) * rate)
        self.ahead_at = now
        self.ahead_bytes += size
        return self.ahead_bytes / rate * 1000

    def on_ack(self, frame_id, now=None):
        now = _clock(now)
        entry = self.unacked.get(frame_id)
        if entry is None:
            return
        acked = self._pop_through(frame_id, now)
        self.delivered.append((now, acked))
        sent, _size, send_ms, _key = entry
        delay = (now - sent) * 1000
        self.raw_history.append((now, delay))
        while self.raw_history and now - self.raw_history[0][0] > FLOOR_SECONDS:
            self.raw_history.popleft()
        # The send time is modelled at the stream's target; on a link faster than that a key frame really goes out
        # sooner, and taking the whole model off would leave less than the round trip. As a floor that made every
        # later frame look queued (a false cut each time a key frame went out on a clear link). So a sample is never
        # below the shortest delay measured.
        sample = max(delay - send_ms, min(d for _, d in self.raw_history))
        if self._held(now):
            return
        paused = self.last_ack_at is None or now - self.last_ack_at >= PAUSE_SECONDS
        self.last_ack_at = now
        # After a pause the average is of frames from before it and says nothing about the link now.
        if paused or self.recent_ms is None:
            self.recent_ms = sample
        else:
            # The spread is the link's jitter; a queue building makes each sample far from the average too, and
            # counted in, it raised the threshold as fast as the queue grew, so the queue was never seen. Left out only
            # while there is other evidence of a queue (a cut draining, a skip): left out always, a jittery link's
            # spread stayed small and its jitter read as a queue.
            floor = self.floor_ms()
            if floor is None or sample - floor <= self.queue_cut_ms() or not (self.draining or self.skipping):
                self.spread_ms = (1 - SMOOTH) * self.spread_ms + SMOOTH * abs(sample - self.recent_ms)
            self.recent_ms = (1 - SMOOTH) * self.recent_ms + SMOOTH * sample
        self.smooth_history.append((now, self.recent_ms))
        while self.smooth_history and now - self.smooth_history[0][0] > FLOOR_SECONDS:
            self.smooth_history.popleft()
        # The lowest delay of the last FLOOR_SECONDS can rise at once, but the floor follows it only slowly: a queue
        # that stands longer than that would otherwise become the floor and vanish from view. A viewer that connected
        # during a 3 s queue at a 1.5 Mbit/s cap took its floor from inside it; the floor then rose to 5 s with the
        # queue, and a 3 s queue stood unseen for 50 s. A real change in the route's delay is still taken up, slowly.
        lowest = min(d for _, d in self.smooth_history)
        if self.floor_kept is None or lowest <= self.floor_kept:
            self.floor_kept = lowest
        else:
            self.floor_kept = min(lowest, self.floor_kept + FLOOR_RISE_MS * (now - self.floor_at))
        self.floor_at = now
        if self.draining and frame_id > self.cut_id and self.queue_ms() < self.queue_low_ms():
            # A frame sent after the cut came through with nothing waiting: the cut was enough.
            self.draining = False
            self.drained_at = now

    def on_done(self, frame_id, now=None):
        """The viewer has finished with every frame up to this id (shown or given up). On the datagram path a frame's
        acknowledgement can be lost, and the page repeats this every 100 ms, so the backlog cannot stay stuck on a
        frame whose acknowledgement never came. Takes no delay sample and adds nothing to the delivered rate: the
        repeat's timing says nothing about the link, and a frame given up may not have arrived at all."""
        self._pop_through(frame_id, _clock(now))

    def _pop_through(self, frame_id, now):
        count = 0
        while self.unacked:
            fid, (_sent, size, _send, key) = next(iter(self.unacked.items()))
            if fid > frame_id:
                break
            self.unacked.popitem(last=False)
            self.unacked_bytes -= 0 if key else size
            self.bytes_acked += size
            count += size
            self.moved_at = now
        return count

    def note_loss(self, now=None):
        """A frame was lost for good on the datagram path (more loss than its error correction could repair).
        The page acknowledges frames in order, so every later frame's acknowledgement waited behind it until the
        page gave it up (60 to 200 ms): a stall that looks like a queue and a link far slower than it is."""
        self.losses += 1
        self.loss_times.append(_clock(now))
        self.lost_at = _clock(now)

    def _held(self, now):
        return self.lost_at is not None and now - self.lost_at < HELD_SECONDS

    # Signals

    def floor_ms(self):
        """The smoothed delay at its lowest lately: what a frame takes when nothing waits. The lowest single sample
        would be the luckiest of hundreds, and with jitter a typical frame sits well above it."""
        return self.floor_kept

    def queue_ms(self):
        floor = self.floor_ms()
        if floor is None or self.recent_ms is None:
            return 0.0
        return max(0.0, self.recent_ms - floor)

    def queue_cut_ms(self):
        """With jitter the smoothed delay wanders around its own lowest point; a queue is a move beyond that."""
        return QUEUE_CUT_MS + JITTER_TIMES * self.spread_ms

    def queue_low_ms(self):
        return QUEUE_LOW_MS + JITTER_TIMES * self.spread_ms

    def backlog_ms(self, now=None):
        """How long the newest frame will wait, if the link's rate is known (the bytes still out, without key
        frames, at the higher of that rate and what is being delivered now, so a link that got faster is not read
        at its old rate); otherwise the age of the oldest frame not yet acknowledged, less its own send time."""
        if not self.unacked:
            return 0.0
        age = self.waited_ms(now)
        if self.link_kbps is None:
            return age
        rate = max(self.link_kbps, self.delivered_kbps(now) or 0.0)
        return max(age, self.unacked_bytes * 8 / rate)

    def delivered_kbps(self, now=None, seconds=RATE_SECONDS):
        """Video kbit/s acknowledged over the last RATE_SECONDS (or seconds, up to RATE_MOST_SECONDS), or None with
        too little to go on."""
        now = _clock(now)
        while self.delivered and now - self.delivered[0][0] > RATE_MOST_SECONDS:
            self.delivered.popleft()
        recent = [(at, b) for at, b in self.delivered if now - at <= seconds]
        if len(recent) < RATE_ACKS:
            recent = list(self.delivered)[-RATE_ACKS:]
        if len(recent) < RATE_ACKS:
            return None
        span = recent[-1][0] - recent[0][0]
        if span < RATE_MIN_SECONDS:
            return None
        # The first acknowledgement opens the span; its bytes arrived before it.
        return sum(b for _, b in recent[1:]) * 8 / 1000 / span

    def sent_kbps(self, now=None):
        now = _clock(now)
        while self.sent and now - self.sent[0][0] > SENT_SECONDS:
            self.sent_bytes -= self.sent.popleft()[1]
        return self.sent_bytes * 8 / 1000 / SENT_SECONDS

    def send_seconds(self, size):
        """What a frame of this size takes to send on this link, as far as it is known."""
        return size * 8 / ((self.link_kbps or self.target_kbps) * 1000)

    def key_send_seconds(self, size):
        """What a key frame of this size takes to send, for spacing key frames (key_frames.py). With no limit
        measured, the link carries at least the stream's top rate: at the target instead, a 90 KB key frame at the
        500 kbit/s floor counted as 1.4 s, and on a lossy link with room every lost key frame kept the viewer
        waiting 1 s for the next (twice the freezes of the old code at 3% loss)."""
        return size * 8 / ((self.link_kbps or self.max_kbps) * 1000)

    def next_key_ms(self):
        """What a key frame sent now would take to send on this link: the last one's size, in seconds of the target
        it was sent at, scaled to the target now (the frame gate keeps the encoder's level near twice the target)."""
        return self.send_seconds(self.key_target_s * self.target_kbps * 125) * 1000

    def waited_ms(self, now=None):
        """How long the oldest frame out has waited beyond its own send time and the delay with nothing waiting."""
        if not self.unacked:
            return 0.0
        sent, _size, send_ms, _key = next(iter(self.unacked.values()))
        return max(0.0, (_clock(now) - sent) * 1000 - send_ms - (self.floor_ms() or 0.0))

    def braking(self, now=None):
        """When a link far smaller than the stream appears (a cap at a tenth of the bitrate), the backlog limit is
        reached only after its own length of waiting, and by then ten times that is in the queue: 3 s at a
        1.5 Mbit/s cap, enough for the WebSocket's heartbeat to give up. This sees it within a queue threshold. Not
        with a key frame out: braking on its burst made a skip, a key frame asked for, and another brake on that."""
        now = _clock(now)
        if self.waited_ms(now) <= self.queue_cut_ms():
            return False
        if any(key for _sent, _size, _send, key in self.unacked.values()):
            return False   # a key frame on its way is a burst the backlog limit allows for, not a smaller link
        sent = sum(b for at, b in self.sent if now - at <= BRAKE_SECONDS)
        acked = sum(b for at, b in self.delivered if now - at <= BRAKE_SECONDS)
        return sent > BRAKE_TIMES * acked

    def skip_limit_ms(self):
        floor = self.floor_ms() or 0.0
        return max(SKIP_MS, 3 * floor, SKIP_KEY_TIMES * self.next_key_ms())

    # Decisions

    def should_skip(self, key, now=None):
        """Whether to leave out this frame. Returns (skip, ask_for_key_frame)."""
        now = _clock(now)
        self._give_up_stalled(now)
        backlog = self.backlog_ms(now)
        brake = backlog <= self.skip_limit_ms() and self.braking(now)
        self.braked = self.braked or brake
        if brake or backlog > self.skip_limit_ms():
            self.skipping = True
            self.asked_at = None
            return True, False
        if self.skipping:
            if not key:
                # Backlog cleared, but a delta frame cannot be decoded after skipped ones: ask for a key frame now
                # (one asked for earlier may itself have been skipped) and skip until it comes. Asked only once,
                # a request that the key frame rules dropped (one was already on its way, then skipped) left the
                # stream skipping for good: 15 s until the run ended.
                ask = self.asked_at is None or now - self.asked_at >= ASK_AGAIN_SECONDS - EARLY
                if ask:
                    self.asked_at = now
                return True, ask
            self.skipping = False
        return False, False

    def key_frame_due(self, now=None):
        """Called every tick. While skipping, should_skip asks for the key frame that ends the skip, but only when a
        frame comes out of the encoder. On a still screen none may come (refine.py drops the repeats once its
        refinement frames are done, and those were skipped too), so the skip never ended and the viewer kept a
        picture from before it until the screen next changed. This asks on the same terms as should_skip."""
        if not self.skipping:
            return False
        now = _clock(now)
        self._give_up_stalled(now)
        if self.backlog_ms(now) > self.skip_limit_ms() or self.braking(now):
            return False
        if self.asked_at is not None and now - self.asked_at < ASK_AGAIN_SECONDS - EARLY:
            return False
        self.asked_at = now
        return True

    def _give_up_stalled(self, now):
        """On the datagram path a frame lost whole is never acknowledged or reported lost, and the page only gives it
        up once a later frame arrives. When the lost frames are the last ones sent (a still screen) and they start a
        skip, nothing later is ever sent and the picture freezes for good. So when frames are out and nothing has been
        sent, acknowledged or reported done for long enough, they count as given up. Long enough allows for what is
        still out to arrive at the link's rate: a large key frame on a slow link is silent for its whole send time
        without being lost."""
        if not self.unacked or self.moved_at is None:
            return
        out = sum(size for _sent, size, _send, _key in self.unacked.values())
        wait = max(STALL_SECONDS, 3 * (self.floor_ms() or 0.0) / 1000, 1.5 * self.send_seconds(out))
        if now - self.moved_at > wait:
            self.given_up += len(self.unacked)
            self._pop_through(next(reversed(self.unacked)), now)

    def tick(self, now=None):
        """Called every TICK_SECONDS. Returns a new bitrate in kbit/s, or None to keep the current one."""
        now = _clock(now)
        old = self.target_kbps
        queue = self.queue_ms()
        backlog = self.backlog_ms(now)
        delivered = self.delivered_kbps(now)
        while self.loss_times and now - self.loss_times[0] > LOSS_SECONDS:
            self.loss_times.popleft()
        lossy = len(self.loss_times) >= LOSS_COUNT
        self.losses = 0
        # A brake stops the queue before the acknowledgements show it, so it counts as one, except just after a loss:
        # a frame lost on its way stalls the acknowledgements just the same. Without it the first cut at a
        # 1.5 Mbit/s cap came late, the queue reached 2.9 s again and the viewer reconnected.
        queued = (queue > self.queue_cut_ms() or backlog > self.skip_limit_ms()
                  or (self.braked and not self._held(now)))
        self.braked = False
        if queued and delivered is not None and not self._held(now):
            # With a queue standing, frames arrive at the link's pace: that is what it carries.
            self.link_kbps, self.link_at = delivered, now
        if self.link_at is not None and now - self.link_at > LINK_FORGET_SECONDS:
            self.link_kbps = None
        if self.loss_kbps is not None and now - max(self.loss_at, self.lost_at or 0.0) > LOSS_QUIET_SECONDS:
            # Forgotten once frames stop being lost. On a lossy link that is rare at the limit, so the limit holds; a
            # pair of losses as a cap lifted held the target at 740 for the rest of a run with a fixed 60 s.
            self.loss_kbps = None
        if self.draining and now - self.last_decrease > DRAIN_MOST_SECONDS:
            self.draining = False   # the cut did not drain the queue; if it is still there, cut again below
        if queued and not self.draining:
            self._cut(self._aim(queued), now)
        elif queued and now - self.last_decrease >= RECUT_SECONDS - EARLY and delivered is not None:
            # Still draining the queue the old rate built, which is expected and no reason to cut. But the first
            # cut aimed at a rate measured partly before the queue began; if the target is still above what the
            # link now shows it delivers, aim again.
            aim = self._aim(queued)
            if self.target_kbps > RECUT_ABOVE * aim:
                self._cut(aim, now)
        elif lossy and not queued and not self.draining:
            # Frames lost with no queue to explain them (a queue makes frames late, and the page gives them up).
            if now - self.last_decrease >= LOSS_EVERY - EARLY:
                # The limit only comes down while it is fresh: a ramp back to it between loss cuts kept a 3% loss
                # link at 700 to 1000 kbit/s, where frames are more packets and more get lost, and froze it three
                # times as often as staying at the floor did.
                limit = self.target_kbps if self.loss_kbps is None else min(self.loss_kbps, self.target_kbps)
                self.loss_kbps, self.loss_at = limit, now
                self._cut(self.target_kbps * LOSS_CUT, now, drain=False)
        elif not queued and not self.draining and queue < self.queue_low_ms():
            self._raise(now, self.delivered_kbps(now, RATE_MOST_SECONDS))
        return self.target_kbps if self.target_kbps != old else None

    def _aim(self, queued):
        """CUT_SHARE of what the link delivers, if that was measured during this queue; otherwise a blind cut."""
        if queued and self.link_kbps is not None and self.link_at is not None:
            return self.link_kbps * CUT_SHARE
        return self.target_kbps * CUT_BLIND

    def _cut(self, kbps, now, drain=True):
        new = max(self.min_kbps, int(min(self.target_kbps * CUT_LEAST, kbps)))
        if new >= self.target_kbps:
            return
        self.target_kbps = new
        self.last_decrease = now
        self.decreases += 1
        if drain:
            self.draining = True
            self.cut_id = self.last_id

    def _raise(self, now, delivered=None):
        since = max(self.last_decrease, self.drained_at or -1e9)
        if (now - since < RAISE_WAIT or now - self.last_increase < RAISE_EVERY - EARLY
                or self.target_kbps >= self.max_kbps):
            return
        # Only while the stream is really using the bitrate: an empty queue under a still screen says nothing about
        # what the link carries.
        if self.sent_kbps(now) < USED_SHARE * self.target_kbps:
            return
        # A rate at which losses forced a cut is a limit too, and one with no fast step past it: on a lossy link more
        # bitrate is more packets a frame and more frames lost. Ramping at the fast step between loss cuts swung the
        # target from 500 to 12000 and restarted the encoder 19 times in two minutes (3% loss, in order).
        link = self.link_kbps
        if self.loss_kbps is not None and self.target_kbps >= self.loss_kbps:
            return       # no further while the limit is fresh
        if self.loss_kbps is not None and self.target_kbps >= NEAR_FROM * self.loss_kbps:
            step = NEAR_STEP
        elif link is None or (self.target_kbps >= NEAR_TO * link and delivered is not None
                              and delivered >= NEAR_TO * link and not self._held(now)):
            # Past the old limit, and the link has carried more than it did then: it got faster, or the cap lifted.
            # A target past it is no proof alone (its queue shows only an acknowledgement later): at a 1.5 Mbit/s
            # cap that took the target from 790 to 1270 in a second and queued 1.6 s. Measured over 1.5 s, not 0.5:
            # a key frame going through a capped link at its full pace showed more than the usual rate for a moment.
            step = FAST_STEP
        elif self.target_kbps >= NEAR_FROM * link:
            step = NEAR_STEP
        else:
            step = BELOW_STEP
        top = self.max_kbps if self.loss_kbps is None else min(self.max_kbps, self.loss_kbps)
        self.target_kbps = min(top, int(self.target_kbps * (1 + step) + 20))
        self.last_increase = now

    def stats(self, now=None):
        floor = self.floor_ms()
        delivered = self.delivered_kbps(now)
        return {
            "targetKbps": self.target_kbps,
            "ackFloorMs": round(floor, 1) if floor is not None else None,
            "ackMs": round(self.recent_ms, 1) if self.recent_ms is not None else None,
            "queueMs": round(self.queue_ms(), 1),
            "spreadMs": round(self.spread_ms, 1),
            "backlogMs": round(self.backlog_ms(now), 1),
            "deliveredKbps": round(delivered) if delivered is not None else None,
            "linkKbps": round(self.link_kbps) if self.link_kbps is not None else None,
            "draining": self.draining,
            "unacked": len(self.unacked),
            "skipping": self.skipping,
            "decreases": self.decreases,
            "givenUp": self.given_up,
        }
