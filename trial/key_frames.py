"""Decide which requests for a key frame the encoder really gets.

A viewer that loses a frame cannot decode anything after it until the next key frame, so it asks for one. On a link
that is too small the requests came in storms: the page asked over the WebSocket and again by datagram for the same
lost frame, again for every later frame it gave up while the key frame was still on its way, and flow control asked
after every skip. Each key frame is several times a delta frame, and at a low bitrate the key frames themselves were
the overload that made the page give up the next frame (docs/baseline.md, Run 31: 2 to 4 key frames in one second at
500 kbit/s, which went out at 2 to 3 Mbit/s).

Rules:
- A request for a lost frame that a key frame sent after it already cures is dropped: that key frame is on its way.
- A request made while one already asked has not come out of the encoder yet is dropped, for up to ASK_AGAIN_SECONDS
  (the encoder may have missed the first, or the frame gate held it back that long).
- Key frames asked for by anyone are at least MIN_GAP_SECONDS apart, and further apart when the last one took long to
  arrive: a key frame cannot be followed usefully by another before the first has been sent. A request that comes
  too soon is kept and granted when the gap has passed (due()), since the viewer that made it shows nothing new
  until it gets one.
A key frame the encoder makes on its own (a restart at a new bitrate, its regular one) counts as sent like any other.
"""
ASK_AGAIN_SECONDS = 0.5
MIN_GAP_SECONDS = 0.2
GAP_KEY_TIMES = 1.0        # and at least this many times the last key frame's send time
MAX_GAP_SECONDS = 1.0      # but never more: the send time comes from a link rate that a stall can make tiny, and a
                           # 400 KB key frame at such a rate kept a stalled viewer waiting for good (netem bad)


class KeyFrames:
    def __init__(self):
        self.last_key_id = None
        self.last_key_at = None
        self.key_send_s = 0.0        # what the last key frame took to send, as flow control knows it
        self.asked_at = None         # a request passed to the encoder that has not come out yet
        self.pending = False         # a request kept until the gap after the last key frame has passed
        self.asked = 0
        self.granted = 0
        self.dropped = 0

    def on_sent(self, frame_id, key, now, send_s=0.0):
        """Every frame sent to the viewer. send_s: how long a key frame of this size takes on the link."""
        if key:
            self.last_key_id = frame_id
            self.last_key_at = now
            self.key_send_s = send_s
            self.asked_at = None
            self.pending = False

    def on_skipped(self, key):
        """A frame the encoder made was left out (flow control skipped it). If it was the key frame asked for, it never
        reached the viewer, so the next request must not be dropped as already on its way."""
        if key:
            self.asked_at = None

    def want(self, now, lost_id=None):
        """A request for a key frame (lost_id: the frame given up, if known). Returns whether to ask the encoder."""
        self.asked += 1
        if lost_id is not None and self.last_key_id is not None and self.last_key_id > lost_id:
            self.dropped += 1
            return False
        if self.asked_at is not None and now - self.asked_at < ASK_AGAIN_SECONDS:
            self.dropped += 1
            return False
        if self._too_soon(now):
            self.pending = True
            return False
        return self._grant(now)

    def due(self, now):
        """Called often (every frame, every tick): whether a kept request should go to the encoder now."""
        if self.pending and not self._too_soon(now):
            return self._grant(now)
        return False

    def _too_soon(self, now):
        gap = min(MAX_GAP_SECONDS, max(MIN_GAP_SECONDS, GAP_KEY_TIMES * self.key_send_s))
        return self.last_key_at is not None and now - self.last_key_at < gap

    def _grant(self, now):
        self.pending = False
        self.asked_at = now
        self.granted += 1
        return True

    def stats(self):
        return {"asked": self.asked, "granted": self.granted, "dropped": self.dropped, "pending": self.pending}
