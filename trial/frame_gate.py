"""Lower what a VA encoder sends by leaving frames out before it, not by changing its bitrate.

On the Radeon 780M every change of a VA encoder's bitrate starts a new sequence: a key frame, and the encoder's rate
control starting over. For about 1.5 s after a change it sends only about 0.6 of its budget, whatever the buffer size
or QP limits (docs/baseline.md, Run 25). Flow control moves its target every half second when the link is uneven,
so most of a slow spell went out starved.

Passing fewer frames to the encoder lowers what it sends straight away, with no restart. FrameGate turns flow
control's target into:
- level: the bitrate the encoder is set for. It comes down only when the target stays far below it and is not
  rising (under 0.4 of it for 4 s, or under 0.2 for 1 s), to twice the target, so a ramp back up has room; when
  the target passes it, it goes to twice the target again, or the full bitrate if that is less. A short slow spell
  costs no restart; a long one costs one on the way down and one for each doubling on the way back. Straight back
  to the full bitrate is one restart at most, but on a link that stays slow the target passes a lowered level
  without the link having got any faster: the encoder's frames are then several times the size the link was
  carrying, and the restart's key frame alone is a queue. Under a real 4 Mbit/s cap the level went round every
  5 to 11 s, each round a freeze, and the target never got near what the link carries (docs/baseline.md, "Flow
  control on a link that is too small").
- a frame rate: target / what an encoded frame has really cost lately. Measured, not worked out from the encoder's
  budget: with fewer frames each one costs more (1.2 to 1.9 times its budget at 25 to 40 fps, Run 25), and how
  many frames the capture delivers moves with the picture (70 to 120 for a 60 fps film, Run 26).

A frame that comes 100 ms or more after the last one let through always goes, so typing and a mostly still screen
are never held back. The last frame of a burst can still be left out; the capture's keepalive repeats the screen,
and the sender shortens it while frames are being left out (KEEPALIVE_GATED_MS).
"""

LOW_KEEP = 0.4             # target under this share of the level for LOW_SECONDS: the level comes down
LOW_SECONDS = 4.0
VERY_LOW_KEEP = 0.2        # under this share for VERY_LOW_SECONDS: sooner
VERY_LOW_SECONDS = 1.0
IDLE_PASS_SECONDS = 0.1
BURST_FRAMES = 2.0         # frames the gate may save up, so uneven frame spacing does not cost frames
COST_WEIGHT = 0.1          # weight of each new frame in the running cost of a frame
KEEPALIVE_GATED_MS = 200
KEEPALIVE_MS = 1000


class FrameGate:
    def __init__(self, max_kbps, min_kbps=500):
        self.max_kbps = max_kbps
        self.min_kbps = min(min_kbps, max_kbps)
        self.level_kbps = max_kbps
        self.target_kbps = max_kbps
        self.frame_kbit = None     # what an encoded delta frame has cost lately
        self.tokens = BURST_FRAMES
        self.last_offer = None
        self.last_pass = None
        self.low_since = None
        self.very_low_since = None
        self.dropped = 0

    def update(self, target_kbps, now, key_wanted=False):
        """Every flow control tick. Returns the new level, or None to keep it. key_wanted: the stream needs a key
        frame anyway (flow control is skipping frames), so a restart costs nothing extra: the level comes down at
        once instead of after VERY_LOW_SECONDS, and the key frame that ends the skip is sized for the new level."""
        old = self.level_kbps
        rising = target_kbps > self.target_kbps
        self.target_kbps = target_kbps
        if target_kbps > self.level_kbps:
            self.level_kbps = min(self.max_kbps, target_kbps * 2)   # not straight to the full bitrate: see above
        keep = target_kbps / self.level_kbps
        self.low_since = (self.low_since or now) if keep < LOW_KEEP and not rising else None
        self.very_low_since = (self.very_low_since or now) if keep < VERY_LOW_KEEP and not rising else None
        if ((self.low_since is not None and now - self.low_since >= LOW_SECONDS)
                or (self.very_low_since is not None and now - self.very_low_since >= VERY_LOW_SECONDS)
                or (key_wanted and keep < LOW_KEEP)):
            self.level_kbps = max(self.min_kbps, min(self.max_kbps, target_kbps * 2))
            self.low_since = self.very_low_since = None
        if self.level_kbps != old and self.frame_kbit:
            # A frame's cost follows the level. Left to the running average, the first twenty or so frames after
            # a change would be let through at the old cost: several times the target after a rise.
            self.frame_kbit *= self.level_kbps / old
        return self.level_kbps if self.level_kbps != old else None

    def set_max(self, max_kbps, target_kbps):
        """A new ceiling (idle_boost.py). Under a lower one the level comes down to it at once (a restart the caller
        chose); with the target above the level, the level goes up as in update(). Returns the new level, or None."""
        old = self.level_kbps
        self.max_kbps = max_kbps
        self.target_kbps = target_kbps
        level = min(self.level_kbps, max_kbps)
        if target_kbps > level:
            level = min(max_kbps, target_kbps * 2)
        self.level_kbps = max(self.min_kbps, level)
        self.low_since = self.very_low_since = None
        if self.level_kbps != old and self.frame_kbit:
            self.frame_kbit *= self.level_kbps / old
        return self.level_kbps if self.level_kbps != old else None

    def on_encoded(self, size, key):
        """Every encoded frame, with its size in bytes. Key frames are left out of the running cost."""
        if key:
            return
        kbit = size * 8 / 1000
        self.frame_kbit = kbit if self.frame_kbit is None else self.frame_kbit + COST_WEIGHT * (kbit - self.frame_kbit)

    @property
    def gating(self):
        return self.target_kbps < self.level_kbps

    @property
    def rate(self):
        """Frames a second to let through while gating (none known until a frame has been encoded)."""
        return self.target_kbps / self.frame_kbit if self.frame_kbit else None

    def offer(self, now):
        """Every captured frame, before the encoder. Returns whether to let it through."""
        rate = self.rate
        if self.last_offer is not None and rate is not None:
            self.tokens = min(BURST_FRAMES, self.tokens + (now - self.last_offer) * rate)
        self.last_offer = now
        idle = self.last_pass is None or now - self.last_pass >= IDLE_PASS_SECONDS
        if self.gating and rate is not None and not idle:
            if self.tokens < 1.0:
                self.dropped += 1
                return False
            self.tokens -= 1.0
        else:
            self.tokens = max(0.0, self.tokens - 1.0)
        self.last_pass = now
        return True
