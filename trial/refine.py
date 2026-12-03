"""Send nothing while the screen is still, and sharpen the last picture once it stops changing.

The desktop only delivers a frame when something on the screen changed. When nothing does, pipewiresrc repeats its
last frame every keepalive-time ms: the same buffer again, with the same PipeWire sequence number in its offset
(docs/baseline.md, "Still screen"). Before this module every repeat was encoded and sent, and the last live picture
kept whatever quality the live bitrate had given it.

Encoding the same picture again is what sharpens it: the encoder's new frame only carries a correction to what the
viewer already has, at the bitrate's budget for one frame. In constant bitrate every encoder spends that budget on
a still picture, frame after frame, until its rate control reaches the lowest quantizer it will use; from then on a
repeat is almost empty (a few hundred bytes on the Radeon 780M, under a tenth of the budget). Changing the
encoder's quantizer instead would be quicker, but on the VA encoders any setting change starts a new sequence with a
key frame, and changing it back when the screen moves again would cost another, sized for the restart.

So each frame offered to the encoder is one of:
- live: a new picture from the desktop. Always passed (flow control and the frame gate still apply).
- a repeat while the screen has been still for less than STILL_SECONDS: dropped. The screen may be about to move
  again, and the live picture is still on its way.
- a repeat after that: a refinement frame, passed every REFINE_GAP_MS, until the encoder's repeats come out small
  (under SMALL_SHARE of a frame's budget, SMALL_IN_A_ROW times), or alternate between two sizes (each close to the
  one two before and not to the one before, CYCLE_IN_A_ROW times; close: within CYCLE_MATCH, or both small), or
  REFINE_MOST_SECONDS have passed. Alternating is what the 780M's HEVC encoder does when it has nothing more to
  give: on a grainy natural picture it sends a frame of its full budget, then an empty one, and the picture gets no
  sharper (its rate control keeps the quantizer while each frame spends its budget); after a restart it can
  alternate two sizes on text. Frames of the same size one after another are not a cycle: a slow refinement at a
  low bitrate spends the whole budget on every frame and still gains a little each time. The first
  refinement frame also carries the newest picture if the frame gate left the last live frame out.
- then quiet: every repeat is dropped, except one when a key frame has been asked for (the encoder makes one only
  when it gets a frame), and one when the last frame sent has not been acknowledged after ACK_WAIT_SECONDS (lost
  whole on the way: the page notices a loss only when a later frame arrives, and then asks for a key frame), once
  per still spell.
A key frame that comes out on a still screen (asked for after a loss, or the encoder's own every 1024 frames) is
coded afresh at one frame's budget, so it counts as a change: refinement starts again STILL_SECONDS later.

A live picture ends a refinement at once; nothing waits for it. The capture's keepalive follows the state
(keepalive_ms): STILL_SECONDS after a change, so the first repeat arrives when the screen counts as still; the
refinement's spacing while refining; QUIET_KEEPALIVE_MS once quiet, so a key frame asked for then waits at most that
long.
"""
import re

STILL_SECONDS = 0.15
REFINE_GAP_MS = 16          # repeats while refining: at most half the frames the 120 Hz display could deliver
REFINE_MOST_SECONDS = 3.0
SMALL_SHARE = 0.1           # a repeat this small (share of one frame's budget): the encoder has nothing to add
SMALL_IN_A_ROW = 2
CYCLE_MATCH = 0.1           # two frame sizes this close (share of the larger) count as the same
CYCLE_IN_A_ROW = 3          # frames in a row alternating between two sizes: the encoder is not sharpening
ACK_WAIT_SECONDS = 0.5
QUIET_KEEPALIVE_MS = 250

LIVE, REFINING, QUIET = "live", "refining", "quiet"


def fps_from_caps(text):
    """The frame rate in a caps string: framerate, or max-framerate when that is 0/1 (frames come on change)."""
    for name in ("framerate", "max-framerate"):
        found = re.search(r"(?<![\w-])" + name + r"=\(fraction\)(\d+)/(\d+)", text)
        if found and int(found.group(1)) > 0 and int(found.group(2)) > 0:
            return int(found.group(1)) / int(found.group(2))
    return None


class Refiner:
    def __init__(self):
        self.state = QUIET
        self.changed_at = None      # when the last new picture came
        self.refine_started = None
        self.last_refine_pass = None
        self.small = 0
        self.sizes = []
        self.cycling = 0
        self.last_offer_at = None
        self.last_sent_id = None    # the last frame sent, and whether the page has it
        self.last_sent_at = None
        self.acked = True
        self.resent = False         # one resend per still spell: if that is lost too, the page's own loss
                                    # detection and key frame request take over once anything else arrives
        self.refine_frames = 0      # counters for the stats
        self.refines = 0
        self.dropped = 0

    def offer(self, fresh, now, key_wanted=False):
        """A frame on its way to the encoder. fresh: a new picture, not a repeat of the last one. Returns what to do
        with it: "live", "refine", "key" or "resend" to pass it, None to leave it out."""
        self.last_offer_at = now
        if fresh:
            self.state = LIVE
            self.changed_at = now
            self.resent = False
            return "live"
        if key_wanted:
            return "key"
        if self.state == LIVE and self.changed_at is not None and now - self.changed_at >= STILL_SECONDS - 0.005:
            self.state = REFINING
            self.refine_started = now
            self.last_refine_pass = None
            self.small = 0
            self.sizes = []         # this refinement's frame sizes, for the cycle check
            self.cycling = 0
            self.refines += 1
        if self.state == REFINING:
            if now - self.refine_started >= REFINE_MOST_SECONDS:
                self.state = QUIET
            elif self.last_refine_pass is None or now - self.last_refine_pass >= REFINE_GAP_MS / 1000 - 0.002:
                self.last_refine_pass = now
                self.refine_frames += 1
                return "refine"
        if (self.state == QUIET and not self.acked and self.last_sent_at is not None
                and now - self.last_sent_at >= ACK_WAIT_SECONDS and not self.resent):
            self.resent = True
            return "resend"
        self.dropped += 1
        return None

    def on_encoded(self, kind, size, budget_bytes, key=False):
        """A frame came out of the encoder. kind: what offer() said when it went in."""
        if key and kind != "live":
            # A key frame on a still screen (asked for after a loss, or the encoder's own) is coded afresh at a
            # frame's budget, so what the refinement gained is gone: count the screen as just changed and refine
            # again from STILL_SECONDS on.
            self.state = LIVE
            self.changed_at = self.last_offer_at
            self.resent = False
            return
        if kind != "refine" or self.state != REFINING:
            return
        self.small = self.small + 1 if budget_bytes and size < SMALL_SHARE * budget_bytes else 0
        self.sizes.append(size)
        if len(self.sizes) >= 3:
            small = SMALL_SHARE * (budget_bytes or 0)

            def close(a, b):
                return abs(a - b) <= CYCLE_MATCH * max(a, b) or (a < small and b < small)
            alternating = close(size, self.sizes[-3]) and not close(size, self.sizes[-2])
            self.cycling = self.cycling + 1 if alternating else 0
        if self.small >= SMALL_IN_A_ROW or self.cycling >= CYCLE_IN_A_ROW:
            self.state = QUIET

    def on_sent(self, frame_id, now):
        self.last_sent_id = frame_id
        self.last_sent_at = now
        self.acked = False

    def on_ack(self, frame_id):
        """The page has every frame up to frame_id (acknowledged, or reported done)."""
        if self.last_sent_id is not None and frame_id >= self.last_sent_id:
            self.acked = True

    @property
    def keepalive_ms(self):
        """What the capture's keepalive should be in this state."""
        if self.state == LIVE:
            return int(STILL_SECONDS * 1000)
        if self.state == REFINING:
            return REFINE_GAP_MS
        return QUIET_KEEPALIVE_MS

    def stats(self):
        return {"state": self.state, "refines": self.refines, "refineFrames": self.refine_frames,
                "repeatsDropped": self.dropped}
