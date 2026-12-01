"""Keep a VA encoder's real output at the bitrate it is asked for.

A VA encoder in constant bitrate (measured on an AMD Radeon 780M) gives each frame the bitrate divided by the frame
rate in its caps (the display's refresh rate), however fast frames really come. The capture only
delivers a frame when the screen changes, so a full-screen video captured at 80 fps goes out at two-thirds of the
target. On top of that, pictures with large flat areas get 20 to 30 percent more than the budget.

RateTrim corrects both. The figure the encoder is given is target x picture x pace:
- pace = nominal fps / the highest frame rate of the last three windows, 1 to 2. The frame rate is of frames
  captured, before frame_gate.py leaves any out. Using the highest keeps a rising
  frame rate from carrying the output over the target before the pace catches up. Below 20 fps the screen is
  mostly still and the pace goes back to 1, so a burst of motion after a quiet spell never goes out at double.
- picture = what each frame should cost / what the encoder really spent, learned per window. A frame's budget is
  the figure the encoder had when it took the frame, so the measure holds whatever the frame rate and whatever flow
  control did inside the window. It only ever lowers the figure (0.5 to 1).

Every change of the encoder's bitrate costs about a second of picture: the encoder sends almost nothing (0.5 Mbit/s)
for a second after one. So the figure only moves when it is more than 15 percent off, and the window after a change
teaches the picture factor nothing: it holds that second, reads as a picture that spends far less than its budget,
and would take back a correction just made (lowered for a flat picture, raised again, lowered again).

While frame_gate.py is leaving frames out the trim learns nothing and changes nothing: the capture then delivers
more frames than it would with all of them encoded, and each encoded frame costs more.
"""
from collections import deque

WINDOW_SECONDS = 2.0
MIN_FPS = 20          # fewer frames than this a second: the screen is mostly still
PACE_LIMIT = 2.0      # the most the pace may raise the figure
STEP = (0.8, 1.25)    # the most one window may move the picture factor down or up
PICTURE_LIMITS = (0.5, 1.0)
DEADBAND = 0.15       # changes smaller than this share are not worth a second of starved picture
PACE_WINDOWS = 3      # windows the pace looks back over


class RateTrim:
    def __init__(self, nominal_fps):
        self.nominal_fps = nominal_fps
        self.picture = 1.0
        self.pace = 1.0
        self.applied = 1.0      # the scale the encoder has now
        self.fps_history = deque(maxlen=PACE_WINDOWS)
        self.bytes = 0
        self.budget = 0.0
        self.frames = 0
        self.offered = 0
        self.windows = 0
        self.settling = False   # the last window ended with a change: this one holds the encoder starting over

    @property
    def scale(self):
        return self.applied

    def on_frame(self, size, given_kbps):
        """Every encoded frame, sent or skipped, with the bitrate the encoder had been given when it took it."""
        self.bytes += size
        self.budget += given_kbps * 125 / self.nominal_fps
        self.frames += 1

    def on_offered(self):
        """Every captured frame, before any is left out. Without these calls the encoded frames give the frame rate."""
        self.offered += 1

    def tick(self, seconds=WINDOW_SECONDS, hold=False):
        """Called every window. Returns the new scale (picture x pace), or None to keep the current one. With hold
        (frames were left out in this window), the window is thrown away."""
        fps = (self.offered or self.frames) / seconds
        spent = self.bytes / self.budget if self.budget else 0
        self.bytes, self.budget, self.frames, self.offered = 0, 0.0, 0, 0
        self.windows += 1
        if hold:
            return None
        settling, self.settling = self.settling, False
        if fps < MIN_FPS:
            self.fps_history.clear()
            self.pace = 1.0
        else:
            self.fps_history.append(fps)
            self.pace = min(PACE_LIMIT, max(1.0, self.nominal_fps / max(self.fps_history)))
            # The first window holds the encoder's start, when it spends about half its budget.
            if self.windows > 1 and spent > 0 and not settling:
                wanted = min(self.picture * STEP[1], max(self.picture * STEP[0], 1 / spent))
                self.picture = min(PICTURE_LIMITS[1], max(PICTURE_LIMITS[0], wanted))
        wanted = self.picture * self.pace
        if abs(wanted - self.applied) <= DEADBAND * self.applied:
            return None
        self.applied = wanted
        self.settling = True
        return wanted
