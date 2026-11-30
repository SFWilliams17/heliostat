"""Keep a VA encoder's real output at the bitrate it is asked for.

On the Radeon 780M the VA encoders hold their constant-bitrate target on most pictures but send 20 to 30 percent
more on pictures with large flat areas, and about half for their first 2 seconds (docs/baseline.md, Run 23).
RateTrim counts what the encoder hands out and lowers the figure the encoder is given until the two match. It never
raises it above the target: an encoder sending less than its target is a picture that needs fewer bits (a still
desktop still arrives at the display's frame rate, in tiny frames), and scaling up for it would make the next burst
of motion overshoot. It only learns while frames come at 20 fps or more and steadily. The first window after a start
or a change is only used to read the frame rate, which keeps the encoder's start out of it.
"""

WINDOW_SECONDS = 2.0
MIN_FPS = 20          # fewer frames than this a second: the desktop is mostly still, learn nothing
STEADY = 0.15         # the frame rate must be within this share of the previous window's
STEP = (0.8, 1.25)    # the most one window may move the scale down or up
LIMITS = (0.5, 1.0)   # the scale never leaves this range: lower only
DEADBAND = 0.03       # changes smaller than this share are not worth resetting the encoder for


class RateTrim:
    def __init__(self):
        self.scale = 1.0
        self.bytes = 0
        self.frames = 0
        self.last_fps = None

    def on_frame(self, size):
        """Every encoded frame, sent or skipped."""
        self.bytes += size
        self.frames += 1

    def restart(self):
        """The encoder was given a new figure: what has been counted so far mixes two settings, so drop it."""
        self.bytes = self.frames = 0
        self.last_fps = None

    def tick(self, target_kbps, seconds=WINDOW_SECONDS):
        """Called every window with what should be sent. Returns the new scale, or None to keep the current one."""
        fps = self.frames / seconds
        kbps = self.bytes * 8 / seconds / 1000
        last, self.last_fps = self.last_fps, fps
        self.bytes = self.frames = 0
        if last is None or fps < MIN_FPS or abs(fps - last) > STEADY * last or kbps <= 0:
            return None
        ratio = min(STEP[1], max(STEP[0], target_kbps / kbps))
        new = min(LIMITS[1], max(LIMITS[0], self.scale * ratio))
        if abs(new - self.scale) < DEADBAND * self.scale:
            return None
        self.scale = new
        return new
