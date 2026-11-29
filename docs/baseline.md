# Baseline

Every optimization records a before and after number here.

## How to measure

Run the trial (see `CLAUDE.md`) and open the page in Chrome. The meter in the top left shows the numbers, and
`window.heliostat` holds the same values for a script to read. Each value covers the last 1 to 5 seconds.

What the page measures:

- From Chrome's statistics: frame rate, bitrate, time in the jitter buffer, decode time, dropped frames, lost packets.
- Per frame, from Chrome's video frame callback: the time from a frame's last packet arriving to the frame being
  handed to the compositor ("receive to present") and to when it is due on screen ("receive to display").
- From the host, sent over a data channel: the time from a frame leaving capture to its first packet being ready,
  split into colour conversion and encoding.

Not measured yet: input-to-display delay. That needs input to work first.

## Run 2: GStreamer trial in Chrome, 29 Nov 2026

Setup:

- Host: `heliostat-dev`, a Hyper-V VM on the Windows PC. Debian 13, 6 virtual CPUs, 8 GB RAM, no GPU.
- Desktop: GNOME Shell 48 with no monitor, one 1920x1080 virtual screen, drawn on the CPU.
- Pipeline: Mutter screen cast, PipeWire, GStreamer 1.26.2, colour conversion on the CPU, x264 (`superfast`,
  `zerolatency`, 8 Mbit/s limit), H.264 constrained baseline, `webrtcbin`.
- Client: Chrome 157 on the same PC. Network delay is close to zero.
- Screen content: a terminal showing a clock.

Four 5 second windows, low-latency settings on:

| Measure | Range across windows |
|---|---|
| Frame rate shown in Chrome | 44 to 51 fps |
| Frame rate captured on the host | 45 to 51 fps |
| Bitrate | 2.8 to 3.3 Mbit/s |
| Host: capture to packet, average | 10.7 to 12.2 ms |
| Host: capture to packet, 95th percentile | 13.3 to 17.1 ms |
| Host: of which colour conversion, average | 4.1 to 5.6 ms |
| Chrome: jitter buffer | 6.4 to 8.8 ms |
| Chrome: decode | 0.63 to 0.78 ms |
| Chrome: receive to present, average | 17.3 to 18.2 ms |
| Chrome: receive to display, average | 30.3 to 33.3 ms |
| Chrome: receive to display, 95th percentile | 36.6 to 40.1 ms |
| Frames dropped | 3, all at the start |
| Packets lost | 0 |

The frame rate is below 60 because GNOME draws the screen on the CPU in this VM and only produced 45 to 51 frames a
second. It is the desktop's limit, not the pipeline's.

With the low-latency settings off (`?lowlatency=0`), two windows: jitter buffer 7.3 to 9.0 ms, receive to display
28.2 to 28.5 ms. No measurable difference. On a link with no delay or loss, Chrome's buffer is already as small as
it gets. This setting needs a real or simulated internet link to show its effect.

## Run 1: Sunshine to Moonlight reference, 29 Nov 2026

Unmodified Sunshine (`738edb64`) in the same VM, on a headless sway desktop, x264 on the CPU, streamed to
Moonlight 6.1.0 on the same PC. Three runs of 20 to 30 seconds at 1920x1080.

| Measure | Range across runs |
|---|---|
| Frame rate | 59.8 to 60.2 fps |
| Host processing latency, average | 21.8 to 22.6 ms |
| Host processing latency, min / max | 15.3 / 60.0 ms |
| Decode | 0.59 to 0.98 ms |
| Frame queue delay | 0.02 to 0.04 ms |
| Render, including V-sync | 0.57 to 0.61 ms |
| Frames dropped | 0% |

`tools/reference/baseline-moonlight.ps1` repeats it (needs the `sway-headless` and `sunshine-dev` services running
in the VM instead of GNOME).

## What the two runs say

- Host side: GStreamer took about 12 ms from capture to packet, Sunshine about 22 ms. The desktops differ (GNOME
  against sway), so treat this as "GStreamer is not slower", not as a precise comparison.
- Client side is where the gap is. Moonlight spends about 2 ms between receiving a frame and showing it. Chrome
  spends about 30 ms: roughly 8 ms in the jitter buffer, 1 ms decoding, and the rest waiting in Chrome's own
  presentation path. Closing that gap is the main job.

## Limits of these numbers

- No GPU. Real hosts encode on a GPU, and their host-side numbers will differ.
- No real network. Internet delay, loss and jitter are absent.
- Easy screen content. Scrolling or video will cost more.
- Short runs. Enough to see the averages agree, not enough to know the spread.
