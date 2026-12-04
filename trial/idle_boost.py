"""A better picture while the viewer only watches: a higher bitrate ceiling while no input comes.

With no input for a while (a film, a video call, someone reading along), delay matters less than the picture, so
the ceiling flow control may use goes up from --bitrate to --boost-bitrate. Flow control still owns the target
within that ceiling: a queue or a loss cuts it as before, and a cut ends the boost.

What it costs: on the 780M every change of a VA encoder's bitrate starts a new sequence, a key frame (up to about
500 KB) and about 1.5 s at 0.6 of the budget (docs/baseline.md, Run 25). So a boost is one restart up and one down,
and the question is where the one down falls. Dropping back on the first input puts that key frame right behind
the first input after an idle stretch, the worst moment for it. So the first input does not end a boost; input that
goes on (SUSTAINED_SECONDS with no gap over INPUT_GAP_SECONDS) does, and the restart comes once the user is already
busy. The numbers behind that: docs/baseline.md, "Idle boost".

When a boost starts:
- no input for IDLE_SECONDS;
- the stream is moving (sending at least MOVING_SHARE of its target) for MOVING_SECONDS: on a still screen a
  restart leaves its key frame to the next change, which is likely the first input;
- flow control is at the ceiling with nothing wrong for CLEAR_SECONDS: no queue, no cut draining, no skip, no
  frame lost;
- the link has room: if flow control measured the link (it only does while a queue stands), the boost aims at
  CUT_SHARE of it, and does not start unless that is MIN_GAIN above the usual ceiling;
- a boost that flow control had to cut waits FAILED_WAIT_SECONDS before the next try, doubling each time.
"""

IDLE_SECONDS = 5.0           # no input this long: the viewer is watching
MOVING_SECONDS = 2.0         # and the picture has been moving this long
MOVING_SHARE = 0.3           # moving: the stream sends at least this share of its target
CLEAR_SECONDS = 5.0          # no queue, cut, skip or lost frame for this long
SUSTAINED_SECONDS = 2.0      # input that goes on this long ends a boost
INPUT_GAP_SECONDS = 1.0      # and a gap longer than this starts the count again
CUT_SHARE = 0.85             # with the link's rate known, a boost aims at this share of it (flow_control.py's cut)
MIN_GAIN = 1.1               # a boost smaller than this times the usual ceiling is not worth two restarts
FAILED_WAIT_SECONDS = 60.0   # a boost flow control had to cut: wait this long before the next, doubling each time
FAILED_WAIT_MOST = 1800.0

DROP_POLICIES = ("sustained", "input")


def flow_clear(flow, now):
    """Whether flow control shows nothing wrong right now: at the ceiling, no queue, no cut draining, no skip."""
    if flow is None:
        return True
    return (flow.target_kbps >= flow.max_kbps and not flow.draining and not flow.skipping
            and flow.queue_ms() < flow.queue_low_ms() and flow.loss_kbps is None
            and (flow.lost_at is None or now - flow.lost_at >= CLEAR_SECONDS))


class IdleBoost:
    def __init__(self, base_kbps, boost_kbps, drop="sustained", idle_seconds=IDLE_SECONDS):
        if drop not in DROP_POLICIES:
            raise ValueError(f"drop must be one of {DROP_POLICIES}")
        self.base_kbps = base_kbps
        self.boost_kbps = boost_kbps
        self.drop = drop
        self.idle_seconds = idle_seconds
        self.ceiling_kbps = base_kbps
        self.input_at = None          # the last input
        self.active_since = None      # when the current run of input began
        self.started_at = None        # when this session began (counts as input: a viewer just connected)
        self.moving_since = None
        self.clear_since = None
        self.boost_at = None          # when the boost now in force began
        self.wait_until = None        # no boost before this (after a failed one)
        self.failed_wait = FAILED_WAIT_SECONDS
        self.boosts = 0
        self.ends = {"input": 0, "cut": 0}
        self.last_end = None

    @property
    def boosted(self):
        return self.ceiling_kbps > self.base_kbps

    def on_input(self, now):
        """Any pointer, key, button or wheel event from the viewer (WebSocket or datagram)."""
        if self.input_at is None or now - self.input_at > INPUT_GAP_SECONDS:
            self.active_since = now
        self.input_at = now

    def idle_for(self, now):
        since = self.input_at if self.input_at is not None else self.started_at
        return None if since is None else now - since

    def update(self, now, clear=True, moving=True, link_kbps=None, cut=False):
        """Every flow control tick. clear: flow_clear(); moving: the stream sends at least MOVING_SHARE of its
        target; link_kbps: the link's rate if flow control measured one; cut: flow control lowered its target since
        the last call. Returns the new ceiling, or None to keep it."""
        if self.started_at is None:
            self.started_at = now
        if not moving:
            self.moving_since = None
        elif self.moving_since is None:
            self.moving_since = now
        if not clear or cut:
            self.clear_since = None
        elif self.clear_since is None:
            self.clear_since = now
        if self.boosted:
            if cut:
                # Flow control had to cut: the link does not carry the boost. Back to the usual ceiling, and the
                # next try waits.
                self.wait_until = now + self.failed_wait
                self.failed_wait = min(FAILED_WAIT_MOST, self.failed_wait * 2)
                return self._end(now, "cut")
            if self.input_at is not None and self.input_at > self.boost_at:
                if self.drop == "input":
                    return self._end(now, "input")
                if now - self.active_since >= SUSTAINED_SECONDS and now - self.input_at <= INPUT_GAP_SECONDS:
                    return self._end(now, "input")
            return None
        idle = self.idle_for(now)
        if idle is None or idle < self.idle_seconds:
            return None
        if self.moving_since is None or now - self.moving_since < MOVING_SECONDS:
            return None
        if self.clear_since is None or now - self.clear_since < CLEAR_SECONDS:
            return None
        if self.wait_until is not None and now < self.wait_until:
            return None
        ceiling = self.boost_kbps
        if link_kbps is not None:
            ceiling = min(ceiling, int(link_kbps * CUT_SHARE))
        if ceiling < MIN_GAIN * self.base_kbps:
            return None
        self.ceiling_kbps = ceiling
        self.boost_at = now
        self.boosts += 1
        return ceiling

    def _end(self, now, why):
        self.ceiling_kbps = self.base_kbps
        self.ends[why] += 1
        self.last_end = why
        self.moving_since = self.clear_since = None
        return self.base_kbps

    def stats(self, now):
        idle = self.idle_for(now)
        return {"on": self.boosted, "ceilingKbps": self.ceiling_kbps, "idleS": round(idle, 1) if idle is not None else None,
                "boosts": self.boosts, "endedByInput": self.ends["input"], "endedByCut": self.ends["cut"]}
