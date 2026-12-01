"""Where a stream's bitrate starts.

Before the page's first acknowledgement the sender cannot know the link, and the first key frame and the dozen or so
frames after it go out at whatever bitrate the stream started at. At --bitrate (16 Mbit/s on the usual host) that was
2.2 s of a 4 Mbit/s link, and the picture then ran 0.8 to 1.8 s behind for the first seconds.

So a stream starts lower:
- A viewer that reconnects starts where the last session ended: the target flow control had settled on. That is the
  target as it was SETTLE_SECONDS before, not the last one: a link that fails (a laptop closed, Wi-Fi gone) takes
  flow control's target down for the 5 to 10 s the heartbeat needs to notice, and the next session, on a link that
  is back, should not start from that. On a link at its limit the target hunts up and down, and this takes a point
  of that. It is kept in the sender process only, not on disk, and counts for REMEMBER_SECONDS after the session
  last had one. A link
  changes (a laptop moved to another network, a Wi-Fi that was crowded and is not), and a figure from another hour is
  worth less than a cautious start. Ten minutes covers a page reload, a wake from sleep and a short break.
- With no history, or an old one, it starts at a quarter of --bitrate, but not below FIRST_START_KBPS (so --bitrate
  8000 starts at 2000, 16000 at 4000). Flow control then raises it by about 8 % every half second while the stream
  uses it: from 4000 to 16000 takes 8.5 s, from 2000 to 8000 8 s, on a link that has room. The first burst is a
  quarter of what it was, and a link that carries a quarter of the maximum takes it without a queue. Lower would
  leave a good link on a blurry picture for longer. The sender knows nothing about this viewer's link yet, so this is
  a guess, not a measurement.

Measured with the VA HEVC encoder at --bitrate 16000 on a 60 fps moving picture, a viewer that acknowledges every
frame, three runs of each (the figures are for the first stream after the sender starts):
- Fast link (loopback). Starting at the maximum, as before, gave 592 to 600 frames in the first 10 s and 16 Mbit/s
  from the second second. Starting at a quarter gives about 492: the target climbs for 9 s, and at about 4 s it passes
  the gate's level (8000), the encoder's level doubles once to 16000, and for about 4 s the picture runs at 37 to 52
  frames a second. No gap between frames above 40 ms, so it is a lower frame rate, not a stall. A reconnect on this
  link starts at the remembered 16000 and is as good as the old start (597 frames, nothing below 55 fps).
- Slow link (4 Mbit/s, 40 ms round trip, netem). Starting at the maximum queued up to 720 ms behind, with gaps up to
  560 ms, for about 5 s (196 frames in 10 s). Starting at a quarter was never behind (lag 0, largest gap 37 to 48 ms,
  423 frames in 10 s). One 26 s run had a 545 ms gap after 20 s, when the level changed.
- Not as good: a start at half the maximum (no encoder level change on a fast link, 578 frames, full rate at 4 s) is
  as late and as stalled on the slow link as the old start (lag 426 ms, gap 561 ms). Starting at a quarter with the
  gate's level at the maximum leaves frames out instead of changing the level; it was no better on a fast link (489
  frames) and worse on the slow one (330 frames, gaps of 300 ms at each level change).
So on a fast link a fresh first stream gives up about a sixth of its first 10 s of frames, and on a 4 Mbit/s link it
gets rid of the 5 s of lag.
"""

import collections

REMEMBER_SECONDS = 600
SETTLE_SECONDS = 10         # the figure remembered is the target as it was this long ago
FIRST_START_KBPS = 2000


class RateMemory:
    """The target of the last session that settled, and when it last settled."""

    def __init__(self):
        self.kbps = None
        self.at = 0.0

    def remember(self, kbps, now):
        self.kbps, self.at = kbps, now

    def recall(self, now):
        """The remembered figure, or None if there is none or it is too old."""
        if self.kbps is None or now - self.at > REMEMBER_SECONDS:
            return None
        return self.kbps


class Lagged:
    """A session's target as it was SETTLE_SECONDS ago. Call observe() every tick."""

    def __init__(self):
        self.history = collections.deque()

    def observe(self, kbps, now):
        """Note the target now; returns the target from SETTLE_SECONDS ago, or None in the first SETTLE_SECONDS."""
        self.history.append((now, kbps))
        while len(self.history) > 1 and self.history[1][0] <= now - SETTLE_SECONDS:
            self.history.popleft()
        then, figure = self.history[0]
        return figure if then <= now - SETTLE_SECONDS else None


def start_kbps(max_kbps, min_kbps, remembered=None):
    """The bitrate a new stream starts at, between the lowest and the highest flow control may use."""
    wanted = remembered if remembered is not None else max(FIRST_START_KBPS, max_kbps // 4)
    return int(max(min(min_kbps, max_kbps), min(max_kbps, wanted)))
