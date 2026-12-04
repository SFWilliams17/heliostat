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

## Run 4: our trial with WebCodecs over a WebSocket, 29 Nov 2026

The change measured here: the same GStreamer host pipeline as Run 2 up to the encoder, but encoded frames go to the
browser over a WebSocket instead of WebRTC, and Chrome decodes them with WebCodecs and hands them to a `<video>`
element through `MediaStreamTrackGenerator` (`trial/sender_ws.py`, `trial/webcodecs.html`).

Setup as Run 2 (GNOME, x264 `superfast` `zerolatency`, 1920x1080, Chrome 157), except that Chrome reached the page
through an SSH port forward to `localhost`, as in Run 3, because WebCodecs only works on a secure page.

Four 5 second windows:

| Measure | Range across windows |
|---|---|
| Frame rate shown in Chrome | 44.3 to 48.3 fps |
| Frame rate captured on the host | 45 to 48 fps |
| Host: capture to sent, average | 11.2 to 15.0 ms |
| Host: capture to sent, 95th percentile | 14.7 to 21.1 ms |
| Host: of which colour conversion, average | 5.9 to 6.8 ms |
| Chrome: decode, average | 0.70 to 1.01 ms |
| Chrome: receive to present, average | 0.77 to 1.11 ms |
| Chrome: receive to present, 95th percentile | 1.6 to 2.5 ms |
| Chrome: receive to display, average | 9.25 to 9.77 ms |
| Chrome: receive to display, 95th percentile | 12.5 to 13.9 ms |
| Frames dropped (decoder queue, display sink, send queue) | 0, 0, 0 |
| Decoder errors | 0 |

### Before and after

| Stage | Before: WebRTC (Run 2) | After: WebCodecs (Run 4) | Selkies (Run 3) |
|---|---|---|---|
| Host: capture to sent | 10.7 to 12.2 ms | 11.2 to 15.0 ms | 2.8 to 3.2 ms |
| Chrome: receive to present | 17.3 to 18.2 ms | 0.77 to 1.11 ms | 1.0 to 2.5 ms |
| Chrome: receive to display | 30.3 to 33.3 ms | 9.25 to 9.77 ms | about 11 to 12 ms |
| Host plus Chrome, excluding network | about 42 to 45 ms | about 21 to 25 ms | about 14 to 15 ms |

The Chrome side went from about 30 ms to under 10 ms and now matches Selkies. The host side did not change, as
expected, and is now the larger part: about 9 ms behind Selkies, 6 to 7 ms of it in colour conversion.

## Hyprland 0.57.2 against 0.55.2 (proxmini, a private Hyprland, test Chrome on this PC), 3 Dec 2026

The change measured here: the desktop on container 480 moves from Hyprland 0.55.2 (Debian 13 backports, aquamarine
0.11.0) to 0.57.2 built from source into `/opt/hypr-057` (`trial/deploy/hypr-057/build.sh`: aquamarine 0.16 with
both patches ported, `xdg-desktop-portal-hyprland` 1.5.0, GCC 16 to build). Reason: 0.55.0 to 0.55.4 crash when a
screen cast's buffers are freed (Run 27); 0.56.0 and later have the fix.

Setup: a second Hyprland beside the live one (`trial/deploy/hypr-057/private-start.sh 057|055`: own socket and D-Bus
session, 1920x1080 at 120 Hz on the render node). Both versions carry the same two aquamarine patches; 0.55.2 runs
with portal 1.4.1, 0.57.2 with 1.5.0. The same merged sender (`--encoder va --codec hevc --bitrate 16000
--insecure-http --cursor local`) on port 8088. The screen is a terminal clock unless it says YouTube (Firefox full
screen). Runs alternate between the two versions; the live desktop kept running beside them on the same GPU.

### Does everything work on 0.57.2

| Check | Result |
|---|---|
| Headless output on the GPU | 1920x1080 at 120 Hz, drawn by radeonsi, GBM allocator on `renderD128` |
| `grim` | 1920x1080 picture |
| Portal screen cast into `vah265enc` | yes, Chrome decodes `hvc1`, 57 fps shown on the clock |
| Input (virtual pointer and keyboard) | input delay test 125 of 125 found, none missed |
| Clipboard (`tools/clipboard-test.mjs`, 20 rounds) | every check passes, 0 failures (numbers below) |
| Local cursor with the cursor plane (`tools/cursor-test.mjs`) | shapes exact, scaling right, 40 of 40 shape changes, old mode 20 of 20 |
| A local-cursor page and a cursor-in-video viewer at once (two kept casts) | both work; the second viewer kept 58 captured fps for 100 s, no crash |
| Locked mouse in the cursor test | Chrome did not grant pointer lock; the same on 0.55.2, so it is the test Chrome, not Hyprland |

0.57.2 needs a Lua config (it no longer reads the old format) and draws a warning on screen unless
`misc.disable_watchdog_warning` is set, because Heliostat starts it through systemd, not `start-hyprland`.

### Frame rate and host cost

`host_bench.py` (pointer still) and `motion_bench.py` (pointer circling), 15 s each. CPU is percent of one core.

| Case | Figure | 0.55.2 | 0.57.2 |
|---|---|---|---|
| Clock, no cursor plane, pointer still | captured fps | 84.2, 83.7 | 83.8, 84.9 |
| | encode, ms | 5.97, 6.00 | 5.97, 5.94 |
| Clock, no cursor plane, pointer moving | captured fps | 119.9, 119.6 | 120.0, 119.8 |
| | Hyprland CPU / sender CPU / GPU busy | 6 / 12 / 30, 7 / 14 / 29 | 6 / 12 / 26, 6 / 14 / 28 |
| Clock, cursor plane, local cursor, pointer moving | captured fps | 57.1 | 56.9 |
| | Hyprland CPU / sender CPU / GPU busy | 4 / 11 / 20 | 5 / 11 / 20 |
| YouTube, no cursor plane, pointer still | captured fps / encode ms | 117.5 / 4.22 | 116.0 / 4.28 |
| YouTube, no cursor plane, pointer moving | captured fps | 115.0 | 116.3 |
| | Hyprland CPU / sender CPU / GPU busy | 8 / 16 / 40 | 8 / 15 / 39 |

No difference beyond run-to-run noise.

### Input to display

`tools/browser-check.mjs` ("Measure input delay", 25 inputs a run, cursor in the video, clock, no cursor plane),
five runs per version, alternating. Input to presented, median of each run:

| Version | Runs (ms) | Median of the runs |
|---|---|---|
| 0.55.2 | 13.7, 10.5, 10.6, 13.1, 15.5 | 13.1 ms |
| 0.57.2 | 17.0, 12.8, 11.8, 14.0, 15.0 | 14.0 ms |

The runs of one version spread over 5 to 6 ms, so the 1 ms between the medians is not a difference. Input to display
on this PC moved between 20 and 140 ms from run to run on both versions (it depends on this PC's own screen timing
for a test window that is not in front) and is left out.

### Clipboard on 0.57.2

Medians over 20 copies (10 for 1 MB), on the LAN through an SSH forward:

| Direction | Short text | 100 kB | 1 MB |
|---|---|---|---|
| PC to host: page gets focus to the desktop holding it | 30.5 ms | 40.6 ms | 91.0 ms |
| Host to PC: app copies to the text on the PC's clipboard | 56.2 ms | 58.8 ms | 90.5 ms |

About 53 ms of the host-to-PC time is the test's own `wl-copy` starting up and Hyprland announcing the new selection
(`appToAnnounced`); from the announcement to the PC's clipboard takes 1.8 ms for short text.

### Crashes on 0.57.2

YouTube playing full screen throughout; a crash is a change of the private Hyprland's main process.

| Test | 0.55.2 (Run 27) | 0.57.2 |
|---|---|---|
| Viewer connects and disconnects, old sender (a new cast for every viewer, so every disconnect frees the buffers) | 1 crash in 50 | 0 in 100 |
| Viewer cycles, merged sender (one cast kept) | 0 in 160 | not repeated: no cast ends |
| Sender stopped (TERM) while a viewer watches | 0 in 50 (stops and kills) | 0 in 25 |
| Sender killed (KILL) while a viewer watches | | 0 in 25 |

The same Hyprland process ran from the first of the 100 cycles to the last exit round (about 40 minutes).
### Rebuilt with the newest release of every component

After the runs above the prefix was rebuilt with the newest release of each Hyprland library and tool (owner's rule,
3 Dec 2026): hyprutils 0.14.4, hyprcursor 0.1.14, hyprgraphics 0.7.0, aquamarine 9887f39574 (0.16.0 plus fixes),
`xdg-desktop-portal-hyprland` 85450448ea (1.5.0 plus one fix), libinput 1.32.0, xkbcommon 1.13.2, wayland-protocols
1.50 (revisions in `build.sh`). Hyprland itself stays 0.57.2, the newest release. Checks on the rebuilt prefix:

| Check | Result |
|---|---|
| `tools/browser-check.mjs` | 56 fps shown, input to presented p50 21.2 ms, 0 missed |
| Clipboard, 10 rounds | 0 failures |
| Local cursor | shapes exact; shape changes 1 missed in 40, then 0 in 3 runs of 40 (1 in 160); old mode 20 of 20 |

Frame rate, back to back on a loaded GPU: containers 9801 to 9803 were encoding for other tests, the GPU was 43
percent busy before the first run and CPU figures roughly doubled, so only the frame rate is comparable. Captured
fps, pointer still / pointer moving, 15 s each:

| Case | 0.57.2 | 0.55.2 |
|---|---|---|
| Clock, no cursor plane, first pair | 69.1 / 102.3 | 76.3 / 82.5 |
| Clock, no cursor plane, second pair | 70.6 / 108.6 | 77.3 / 117.3 |
| Cursor plane, local cursor | 68.1 / 56.4 | 80.9 / 56.3 |
| YouTube | 63.9 / 61.7 | 60.3 / 60.8 |

The order flips between cases and pairs: no consistent difference, as on the quiet machine.

### On the live desktop

The live `hyprland-headless` was switched to 0.57.2 at 04:37 UTC on 3 Dec (`~dev/.local/bin/hyprland-switch 057`),
with the live sender (`~dev/trial`) unchanged and only restarted by the switch. `tools/browser-check.mjs` over the
tailnet (`https://heliostat-gpu.example.ts.net:8082/`): HEVC, 56.8 fps shown, round trip p50 2.9 ms, input to
presented p50 19.1 ms (25 inputs, 0 missed), receive to display 42.8 ms. The output runs at 1920x1080 at 120 Hz.

## Newest components on Arch (9806) against Debian 13 (480), 3 Dec 2026

The question: does the Arch host, with the newest release of every component (`docs/components.md`), stream as
well as 480 on Debian 13? It does. Capture to sent, frame rate and input delay are the same within the noise; the
one difference is that the VA encode on Arch took 0.3 to 0.7 ms longer per frame in three of four pairs, which is small and not
established.

Setup, the same for both hosts: Hyprland 0.57.2 (480 had just switched to its own build of it, `/opt/hypr-057`,
from 0.55.2; 9806 runs Arch's package), patched aquamarine, a 1920x1080 headless output at 120 Hz on the shared
Radeon 780M, a test sender from the same copy of `trial/` (`--encoder va --codec hevc --bitrate 16000`, plain HTTP
on 127.0.0.1:8083, cursor in the video), `trial/deploy/arch/compare.sh`: per host and round, `host_bench.py` 20 s,
`motion_bench.py` 15 s, then the input-to-display test (25 moves) in a test Chrome on this PC through an SSH
forward, so on the WebSocket and the LAN. Two rounds, alternating 480 and 9806 back to back.

| | 480 | 9806 |
|---|---|---|
| Distribution | Debian 13 | Arch |
| PipeWire | 1.4.2 | 1.6.12 |
| GStreamer | 1.26.2 | 1.28.9 |
| Mesa | 25.0.7 | 26.3.1 |
| Python, aioquic | 3.13.5, 1.2.0 | 3.15.2, 1.9.2 |
| Cursor plane (`AQ_HEADLESS_CURSOR_PLANE`) | 0 | 1 (0 in the last two rounds) |

Running at the same time: container 9801 encoding a film for another session's test throughout (its sender 20 to
40% of a core), so the GPU read 33 to 58% busy during every run; nothing else busy (load average 2 to 4 of 16
threads).

A film playing full screen in Firefox (the YouTube page 480 shows, put on 9806 too: `setup.sh film`), two rounds
each:

| | 480 | 9806 |
|---|---|---|
| Still pointer: capture to sent, average (ms) | 4.69, 4.48 | 5.44, 4.85 |
| of which encoding (ms) | 4.61, 4.41 | 5.32, 4.74 |
| Pointer moving: capture to sent (ms) | 4.99, 4.50 | 5.28, 5.11 |
| Pointer moving: frames captured a second | 114.5, 117.9 | 116.7, 117.1 |
| Pointer moving: Hyprland, sender CPU (% of a core) | 11, 22 / 10, 19 | 10, 21 / 10, 20 |
| Input to frame handed to Chrome's compositor, median (ms) | 6.1, 15.9 | 12.5, 7.8 |
| Input to display, median (ms) | 12.4, 21.4 | 18.6, 14.1 |

The foot clock alone (Firefox stopped on both):

| | 480 | 9806, plane on | 9806, plane off |
|---|---|---|---|
| Still pointer: frames captured a second | 56.9, 56.9 | 54.8, 55.0 | 54.5, 54.6 |
| Still pointer: capture to sent (ms) | 4.52, 4.68 | 4.90, 4.67 | 4.76, 4.78 |
| Pointer moving: frames captured a second | 119.7, 120.0 | 54.7, 54.9 | 119.4, 110.1 |
| Pointer moving: capture to sent (ms) | 4.35, 4.51 | 4.87, 4.71 | 4.30, 4.83 |
| Pointer moving: Hyprland, sender CPU (%) | 9, 21 / 8, 18 | 5, 14 / 5, 13 | 9, 20 / 10, 22 |
| Input to frame handed to Chrome's compositor, median (ms) | 18.6, 17.1 | 18.4, 17.6 | 15.0, 12.5 |
| Input to display, median (ms) | 65.0, 45.8 | 43.8, 30.1 | 22.4, 66.8 |

What this shows:

- The two stacks cost the same on the host. Every capture-to-sent average is 4.3 to 5.4 ms on both. Encoding on 9806
  was the slower of the pair in three of four film and still-clock pairs, by 0.3 to 0.7 ms; with two rounds and a
  GPU that 9801 was also using, that is not shown to be real. If it is, Mesa 26.3's VA encoder is where to look.
- The pointer-moving frame rate depends on the cursor plane, not the stack: with the plane on, a moving pointer no
  longer repaints the screen, so only the clock's own updates are captured (55 a second) and Hyprland and the sender
  use about half the CPU. With it off, 9806 captures 110 to 119 a second like 480. This repeats the local cursor
  section's finding on 0.57.2.
- Input to display swings from 12 to 67 ms between runs of the same host, and the swing is all in Chrome's present
  to display time on this PC (6 to 73 ms in the same runs, whichever host). Input to the frame being handed to the
  compositor, which leaves that out, is 6 to 19 ms on both. The display figure is not usable for comparing hosts
  until that is understood.
- Everything in the trial works on the newer stack (picture, HEVC, input, sound, clipboard, local cursor, unit
  tests) after one fix: aioquic 1.9 needs `on_persistent_congestion` in the steady congestion window. This whole
  comparison is on the WebSocket: `compare.sh` starts both senders with `--insecure-http`, and the sender offers
  datagrams only with TLS. (Without Tailscale 9806 has only a self-signed certificate; a test Chrome accepts one
  for WebTransport only with `--webtransport-developer-mode`, as the LAN runs on 9801 and 9804 did.)

## Screen size follows the window (proxmini 9802, Hyprland 0.55.2, test Chrome on this PC), 3 Dec 2026

The host's screen takes the size of the viewer's video area in device pixels, so the picture is shown pixel for pixel
(`trial/resize.py`, `trial/resize.js`). No before and after for delay: this is a new feature. The figure that
matters is sharpness, below.

Setup:

- Host: test container 9802 (`heliostat-test-2`), Hyprland 0.55.2 with our aquamarine patches, headless output at
  120 Hz, Radeon 780M. Other sessions used the same GPU at the same time (9801, 9803, 480), so CPU and timing figures
  are noisy.
- Sender: `sender_ws.py --encoder va --codec hevc --bitrate 16000 --insecure-http`, port 8090, PipeWire 1.4.2 with
  pipewiresrc rebuilt from `patches/pipewire-1.4-gst-renegotiation.patch` (`trial/deploy/pipewire-gst/build.sh`).
- Viewer: a test Chrome on this PC through an SSH forward, devicePixelRatio 1. Video on the WebSocket: with
  `--insecure-http` the sender offers no datagrams (it does only with TLS). An earlier version of this note said
  datagrams, which cannot have been so.
- `tools/resize-test.mjs` changes the Chrome window's size through the DevTools protocol and reads
  `window.heliostat.resize`. The desktop shows a terminal of still text and one that records typed keys.

Without the patch it does not work: pipewiresrc 1.4.2 fails with "unhandled format" on the first size change (20 ms
after the command, once), the cast ends, and a new one opened 1.2 s later. Ending a cast is the path that crashes
Hyprland 0.55 about once in 50 (Run 27), so this was not run further. Restarting pipewiresrc on each change instead of
patching it crashed 0.55.2 once in about 300 changes. So `--resize auto` turns the feature on only with PipeWire
1.5.81 or later, or the patched 1.4.

### Host alone: output size command to a key frame at the new size

A script on the host (no browser) changes the output's size every 0.4 s and watches the encoder's output.

| Run | Changes | Key frames at the new size | Stream errors | Median | 90th percentile | Worst |
|---|---|---|---|---|---|---|
| 1 | 300 | 300 | 0 | 37 ms | 45 ms | 71 ms |
| 2 | 300 | 300 | 0 | 39 ms | 49 ms | 68 ms |

Hyprland did not crash in either (same process before and after run 2).

### End to end: window changed to a sharp picture on screen

24 window sizes between 800x600 and 1600x1000, each held about 2 s, with a pointer move and three key presses
sent during each change. Every change was followed, and every new picture was shown pixel for pixel.

| Measure | Median | 90th percentile | Worst |
|---|---|---|---|
| Window's last change to the first frame of the new size on screen | 465 ms | 476 ms | 477 ms |
| of which the page waiting for the window to settle | 400 ms | | |
| Page sending the size to that frame on screen | 62 ms | 73 ms | 73 ms |
| Longest gap between frames during a change | 27 ms | | 120 ms |

Decoder errors: 0. Keys: 72 sent, 72 arrived, in order. The pointer was within 1 pixel of where the page put it once
the change was over; a move sent in the middle of a change was off by up to 12 pixels in one run (it refers to the old
size while the screen already has the new one; later moves carry the picture's size with them).

Without input during the changes (for a cleaner CPU figure): 465 ms median, 486 ms worst; page to screen 63 ms
median, 84 ms worst.

Host CPU per size change, over a quiet stretch subtracted: Hyprland 14 to 17 ms, sender 2 to 12 ms, WirePlumber
about 3 ms, PipeWire about 1.4 ms, the portal 0 to 3.5 ms. About 35 ms of CPU in all for something that happens when
the viewer resizes their window.

### Sharpness against the host's own screenshot

The picture as Chrome shows it (a DevTools screenshot of the video's area) against `grim` on the host, over the
still text. PSNR is how close the two pictures are (higher is closer; 50 dB is almost identical). Edge ratio is how
sharp the text's edges are compared with `grim` (1.0 is the same).

| Window | Screen | Shown at | PSNR | Edge ratio |
|---|---|---|---|---|
| 1284x804, following | 1284x804 | 1:1 | 50.07 dB | 1.004 |
| 1100x800, `?resize=0` | 1920x1080 | scaled 0.844 | 20.94 dB | 0.68 |

Scaled, the text loses a third of its edge contrast. At 1:1 the only difference left is the video encoding.

### Two viewers

The most recent viewer to connect or resize wins. Second window opened: the screen took its size (984x604) and the
first window was told and scaled its picture to fit. The first window resized: the screen took its size back
(1284x754). The second window closed: the size stayed.

### Input delay and the local cursor at other sizes

"Measure input delay" (Run 8), 20 samples each: at 984x604, 0 missed, presented 20.7 ms and displayed 30.1 ms
(medians); at 1484x854, 0 missed, 20.0 and 30.1 ms. The test's target points scale with the screen.

Local cursor (`--cursor local`, a cursor plane on 9802's desktop): shapes exact at 1184x804, and the cursor stayed at
scale 1 in windows of 1200x900, 700x520 and 1900x1000. Distance from the host's pointer at 500 px/s: 2.9 px
median. At 2000 and 5000 px/s there were outliers up to about 550 px, probably because the screen was still changing
size when that step started; not repeated. Locked mouse not tested: pointer lock from the DevTools protocol fails in
the test Chrome, with the old page as well.

### The newest components: it does not work (container 9806, Arch), 3 Dec 2026

Hyprland 0.57.2, xdg-desktop-portal-hyprland 1.5.0, PipeWire 1.6.12, GStreamer 1.28.9, the same host-only script.
0.57.2 takes the `eval hl.monitor(...)` command (applied in 4 to 13 ms), and pipewiresrc 1.6.12 follows the new size
without our patch: the caps at the new size arrive 11 to 30 ms after the command. Then the cast stops. One frame at
the new size, sometimes two, then nothing for as long as it was watched (2 s per change in the script; about 7
minutes for the sender already running on 9806, whose casts the first test change stalled). The portal logs "Out of
buffers" about 20,000 times a minute meanwhile. The same with our patched 1.4.2 pipewiresrc built for 9806, and with
plain SHM frames into a `fakesink` (no VA parts), so the stall is in the portal or below it. Portal 1.5.0 dropped the
renegotiation it did whenever it ran out of buffers, which is what kept 1.4.1 going. So `--resize auto` is off with
portal 1.5.0, and the feature needs that fixed (in the portal, or by the sender reopening the cast after a change)
before it works on current Arch.

Not tried: a display scale other than 1, and the live desktop on 480. When this was written `--resize auto` was off on
480 because its pipewiresrc (Debian's 1.4.2) is not patched, not because of the portal: the portal check read
Debian's installed 1.4.1 in `/usr/libexec`, not the 1.5.0 that 480 runs from `/opt/hypr-057`, so with the patched
plugin it would have turned the feature on and stalled the cast. Fixed on 3 Dec 2026: `resize.py` now asks the
running portal for its version, then the one its user unit starts. With portal 1.5.0, `--resize auto` stays off on 480
even once its pipewiresrc is patched.

## 4:4:4 chroma: full colour resolution for coloured text (proxmini container 9803, test Chrome on this PC), 3 Dec 2026

The question: can Heliostat send 4:4:4 video (colour at the same resolution as brightness) so small coloured text
stays sharp, on which GPUs, at what cost. Today's stream is 4:2:0: one colour sample per 2x2 pixels.

Answer: yes, as an option (`--chroma 444` on the sender, `?chroma=444` on the page), as H.264 High 4:4:4 from x264
on the CPU. No GPU we have encodes 4:4:4: the Radeon 780M cannot, and no AMD GPU can. NVIDIA (H.264 and HEVC) and
Intel (HEVC from Ice Lake, VP9) can, from their documentation; untested, no such hardware here. Every desktop Chrome
decodes H.264 4:4:4 in software, about 2 ms a 1080p frame here. The CPU path (x264 `ultrafast`) costs about one
core of the host's Ryzen 7 255 while the screen moves at 1080p 60 fps and one and a half at 120 fps, keeps up at
1080p 60 and 120 fps and at 1440p 60 fps on 4 cores (not at 1440p 120), and adds about 7 ms on the host and 1.5 ms
in Chrome per frame. Coloured text goes from unreadable to sharp (pictures below).

Setup: container 9803 (4 cores, 3 GB, Radeon 780M shared with containers 480, 9801 and 9802, which other sessions
were using: proxmini's load average was 4 to 8 throughout, so timings are noisy). Viewer PC: Windows 11, Ryzen 7
2700X, Radeon RX 5700 XT, Chrome 158.0.8127. Test picture: `tools/chroma-page.html` rendered 1920x1080 by Chrome on
this PC (`tools/chroma-picture.mjs`), which draws text with ClearType (coloured subpixel edges, the hardest case),
with a photo on the right and two strips of one-pixel red and blue (and red and green) columns.

### What Chrome decodes in 4:4:4 (`tools/chroma-decode.mjs`)

Short streams of the picture scrolling, made with ffmpeg on this PC (1080p, 60 fps, about 5 to 15 Mbit/s). "Strip"
is the mean difference of R and of B between neighbouring columns of the red/blue strip as shown (255 in the
picture; 4:2:0 blends the columns to purple), read from the decoded frame and from the `<video>` fed through a
`MediaStreamTrackGenerator` as `webcodecs.html` shows it (the same in every case).

| Stream | Codec string | Hardware / software supported | Decoded as | Decode ms, avg / p95 | Strip R / B |
|---|---|---|---|---|---|
| H.264 High 4:2:0 | `avc1.64002a` | yes / yes | NV12, hardware | 0.64 / 0.9 | 40 / 40 |
| H.264 High 4:4:4 Predictive | `avc1.f4002a` | no / yes | I444, software | 2.83 / 4.3 | 239 / 202 |
| HEVC Main | `hvc1.1.6.L123.90` | yes / no | NV12, hardware | 0.54 / 0.8 | 37 / 37 |
| HEVC Range Extensions 4:4:4 | `hvc1.4.10.L123.9E.8` | no / no | not decodable | | |
| VP9 profile 0 | `vp09.00.40.08` | yes / yes | NV12, hardware | 0.50 / 0.8 | 36 / 37 |
| VP9 profile 1 (4:4:4) | `vp09.01.40.08.03` | no / yes | I444, software | 5.35 / 13.6 (max 45) | 254 / 254 |
| AV1 Main | `av01.0.08M.08` | no / yes | I420, software | 12.3 / 18.8 | 36 / 37 |
| AV1 High (4:4:4) | `av01.1.08M.08.0.000` | no / yes | I444, software | 10.9 / 15.2 | 254 / 254 |

Full colour reaches the screen for every 4:4:4 stream Chrome accepts. HEVC 4:4:4 needs a hardware decoder that has
it (Intel from Ice Lake and NVIDIA from Turing on Windows, Apple Silicon); the RX 5700 XT has none, Chrome has no
software HEVC decoder, and on Linux Chrome never offers it. So H.264 4:4:4 is the one 4:4:4 format every viewer can
use and the cheapest to decode. On the bench's own streams (below, 1080p, 120 fps, 16 Mbit/s): x264 4:4:4 decodes
in 1.7 to 2.5 ms on average (p95 2.8 to 4.2 ms), against 0.55 ms for 4:2:0 in hardware.

### What the hosts can encode

- Radeon 780M (Mesa 25.0.7 radeonsi): `vainfo --display drm` lists encode entry points only for H.264 Constrained
  Baseline, Main and High, HEVC Main and Main10, and AV1 Profile 0: all 4:2:0. `vah264enc` takes NV12,
  `vah265enc` and `vaav1enc` NV12 and P010. No AMD GPU encodes 4:4:4 in any codec (AMF: "All codecs are 4:2:0";
  Mesa's table for every VCN up to 5.3 lists NV12 and P010 only).
- NVIDIA (documentation, untested): H.264 High 4:4:4 since Maxwell (CAVLC only), HEVC 4:4:4 since Pascal, AV1 4:2:0
  only. GStreamer 1.26's `nvh264enc` takes Y444, `nvh265enc` Y444 and GBR, when the GPU reports 4:4:4 encode.
- Intel (documentation, untested): HEVC 4:4:4 from Ice Lake (`vah265lpenc`, VUYA or Y410 input), VP9 profile 1 on
  Ice Lake to Meteor Lake (`vavp9enc`); no H.264 or AV1 4:4:4; the QSV elements are 4:2:0 only.
- Vulkan Video: GStreamer 1.26 has no Vulkan encoder; Mesa's ANV and RADV refuse 4:4:4 encode profiles.
- CPU: x264 (`x264enc` takes Y444, profile `high-4:4:4`), x265 (Y444, `main-444`), libvpx VP9 (profile 1), libaom AV1
  (High). SVT-AV1 is 4:2:0 only.

The conversion to 4:4:4 on the GPU: `vapostproc` on the 780M accepts Y444 output but blurs the colour (on the
one-pixel red/blue pattern each column keeps three quarters of its own colour and a quarter of its neighbour's;
the 4:4:4 round trip scored 26 dB, see "none-444" below). GL does it right: `glupload ! glcolorconvert ! gldownload`
with `GST_GL_PLATFORM=egl GST_GL_WINDOW=surfaceless`, 40.4 dB round trip (8-bit rounding). `videoconvert` on the CPU
also works (37.8 dB, about 4 ms a frame more CPU).

### Quality: 4:2:0 against 4:4:4 at the same bitrate (`trial/chroma_bench.py`)

The picture goes in as BGRx, through `vapostproc` to NV12 for the VA encoders (as the sender does) and through GL
for the software encoders, is encoded, decoded on the CPU, turned back to RGB and compared with the source. PSNR in
RGB over the text column (left half), over the photo, and the mean SSIM of R, G and B. "Still" is the picture with a
blinking text cursor for 3 s; key is its first frame, last its last. "Scroll" moves it 6 px a frame. 1080p, 60 fps,
3 s. "Sent" is what the encoder really produced (x264 stays under its target, the VA encoders keep it).

| Variant | Target, sent Mbit/s | Still: text key / last | Still: photo last | Still: SSIM RGB last | Scroll: text avg / min |
|---|---|---|---|---|---|
| 4:2:0, converter only (perfect 4:2:0) | | 23.0 | 38.0 | 0.914 | 23.0 |
| 4:4:4, converter only (perfect 8-bit 4:4:4) | | 41.0 | 38.2 | 0.998 | 41.0 |
| HEVC 4:2:0, 780M (`vah265enc`, the live stream) | 8, 5.3 | 18.8 / 21.9 | 35.1 | 0.904 | 21.6 / 18.8 |
| HEVC 4:2:0, 780M | 16, 10.7 | 20.4 / 21.9 | 35.1 | 0.904 | 21.8 / 20.4 |
| H.264 4:2:0, 780M | 16, 10.7 | 20.3 / 21.9 | 35.3 | 0.904 | 21.8 / 20.3 |
| H.264 4:2:0, x264 `superfast` | 16, 6.8 | 22.0 / 23.0 | 37.9 | 0.913 | 22.9 / 22.0 |
| H.264 4:4:4, x264 `superfast` | 8, 4.7 to 5.5 | 23.7 / 38.9 | 37.9 | 0.993 | 32.6 / 23.7 |
| H.264 4:4:4, x264 `superfast` | 16, 7.8 to 8.3 | 26.9 / 40.2 | 38.1 | 0.996 | 37.2 / 26.9 |
| H.264 4:4:4, x264 `ultrafast` | 8, 5.9 to 6.2 | 24.9 / 40.6 | 38.1 | 0.997 | 31.7 / 24.5 |
| H.264 4:4:4, x264 `ultrafast` | 16, 8.4 to 11.6 | 28.6 / 40.8 | 38.1 | 0.997 | 37.5 / 28.6 |
| HEVC 4:4:4, x265 `ultrafast` | 16, 7.2 to 10.1 | 24.7 / 40.5 | 38.0 | 0.996 | 35.7 / 24.7 |
| VP9 profile 1, libvpx realtime | 16, 14.4 to 15.6 | 39.6 / 40.4 | 38.2 | 0.997 | 39.2 / 33.9 |

At 120 fps and 16 Mbit/s the scroll scores are: HEVC 4:2:0 21.6, x264 4:2:0 22.7, x264 4:4:4 34.8 (`superfast`) and
34.6 (`ultrafast`).

What it says: on this picture no 4:2:0 stream can pass 23 dB on the text, however many bits it gets, because the
colour is gone before the encoder. x264 4:4:4 at an 8 Mbit/s target (about 5.5 Mbit/s sent) beats the live HEVC
4:2:0 stream at 16 Mbit/s (10.7 sent) by 11 dB while scrolling and by 17 dB once still, and the photo is as good or
better. Key frames are the weak point: the first picture after a change is 24 to 29 dB, refined over the next frames.
x265 and VP9 are no better than x264 here and much slower (below); libaom's `av1enc` ignored its bitrate target
(100 Mbit/s while scrolling) and took 46 to 79 ms a frame. `docs/chroma-444-red-text.png` shows the red text 4x
enlarged: source, perfect 4:2:0, the live HEVC, x264 4:2:0 and x264 4:4:4, all at 16 Mbit/s.

### Cost on the host (`trial/chroma_bench.py --no-score`, 9803, 4 cores)

CPU is the bench process's (encoder, converter download and the bench's own frame copies); the "converter only" row
is the overhead to subtract. "Late" is how far behind real time the last frame left, over 5 s: more than a few
tenths of a second means it does not keep up. The bench uploads BGRx from memory to the GPU, which the sender does
not (the cast's buffers are already there), so its converter figures are pessimistic.

| Size, fps | Variant | CPU cores | CPU ms a frame | Encode delay avg / p95 ms | Late, s (still / scroll) |
|---|---|---|---|---|---|
| 1080p 60 | converter only, GL | 0.4 to 0.5 | 6.3 to 8.6 | | 0 / 0 |
| 1080p 60 | HEVC 4:2:0, 780M | 0.2 | 3.0 | 19.5 / 20.3 (see note) | 0 / 0 |
| 1080p 60 | x264 4:2:0 `superfast` | 1.0 to 1.05 | 16.0 to 17.5 | 5.5 to 5.8 / 7.1 to 7.6 | 0 / 0 |
| 1080p 60 | x264 4:4:4 `superfast` | 1.24 to 1.3 | 20.7 to 21.7 | 8.5 to 9.9 / 10.7 to 11.8 | 0 / 0 |
| 1080p 60 | x264 4:4:4 `superfast`, CPU converter | 1.44 to 1.5 | 24.0 to 25.0 | 6.4 to 6.6 / 8.4 to 8.5 | 0 / 0 |
| 1080p 60 | x264 4:4:4 `ultrafast` | 0.77 to 0.9 | 12.8 to 15.0 | 5.5 to 6.2 / 6.8 to 7.2 | 0 / 0 |
| 1080p 60 | x265 4:4:4 `ultrafast` | 2.4 to 2.5 | 54 to 61 | 19 to 23 / 31 to 35 | 1.0 to 1.2 / 1.4 to 1.6 |
| 1080p 60 | VP9 profile 1 | 1.0 | 20 to 45 | 17 to 40 / 21 to 46 | 0.6 / 3.4 to 4.7 |
| 1080p 120 | x264 4:2:0 `superfast` | 1.7 | 15.1 to 15.2 | 5.7 to 6.3 / 7.5 to 8.2 | 0.2 / 0.5 |
| 1080p 120 | x264 4:4:4 `superfast` | 1.7 to 1.8 | 20.1 to 21.0 | 8.0 to 8.9 / 11.6 to 13.6 | 1.6 / 2.3 |
| 1080p 120 | x264 4:4:4 `ultrafast` | 1.4 to 1.6 | 12.1 to 14.1 | 5.4 to 6.1 / 7.0 to 7.3 | 0.1 / 0.2 to 0.3 |
| 1440p 60 | x264 4:2:0 `superfast` | 1.6 to 1.7 | 27.6 | 9.6 to 11.3 / 13.4 to 13.5 | 0 / 0.05 |
| 1440p 60 | x264 4:4:4 `superfast` | 1.8 to 1.9 | 34.3 to 41.6 | 13.7 to 17.1 / 17.6 to 27.6 | 0.5 / 1.9 |
| 1440p 60 | x264 4:4:4 `ultrafast` | 1.4 to 1.5 | 23.2 to 25.9 | 9.5 to 11.6 / 12.2 to 13.8 | 0 / 0.06 |
| 1440p 120 | converter only, GL | 1.0 to 1.2 | 10.4 to 13.2 | | 1.1 / 1.6 |
| 1440p 120 | x264 4:4:4 `ultrafast` | 1.6 to 1.7 | 18.8 to 23.3 | 7.9 to 8.9 / 10.1 to 10.8 | 2.1 / 3.4 |

Note: the VA encoders took 19 to 21 ms per frame at 60 fps and 11 ms at 120 fps in this bench, where the live sender
measured 3 to 5 ms (Run 26); this bench's input path (frames uploaded from memory) or the shared GPU is the likely
cause, not established. Their CPU figure is right.

So on 4 cores x264 4:4:4 with `ultrafast` keeps up at 1080p 60 and 120 fps and at 1440p 60 fps, using under one
core at 1080p 60; 1440p at 120 fps does not keep up. `ultrafast` loses nothing measurable against `superfast` on
this picture (it spends more of the target) and is the preset to use. A host with 8 cores has more room; x264
spreads over cores.

### End to end: the option in a test Chrome against 9803 (`tools/chroma-test.mjs`)

Sender: `sender_ws.py --encoder va --codec hevc --bitrate 16000 --chroma 444 --preset ultrafast --insecure-http`
on port 8090 (video over the WebSocket, as there is no TLS for datagrams), reached through an SSH forward. The
remote desktop shows `tools/chroma-page.html` in Firefox on Hyprland (Linux fonts, greyscale edges, so a milder case
than ClearType). The same test Chrome connects with `?chroma=444` and then without, back to back. The frame on show
is drawn from the `<video>` and compared with a `grim` screenshot of the host, leaving out the area the pointer
crosses (x 700 to 1220, y 300 to 780). Then the pointer circles over the video for 8 s.

| | HEVC 4:2:0 (usual) | H.264 4:4:4, `ultrafast` | H.264 4:4:4, `superfast` |
|---|---|---|---|
| Codec the page decodes | `hvc1.1.6.L150.90` | `avc1.f40033` | `avc1.f40033` |
| Strip R / B (255 on the host) | 36 / 36 | 243 / 255 | 251 / 237 |
| Text PSNR after 4 s still / 20 s still | 23.4 / 24.0 | 28.0 / 31.0 | 28.6 (20 s) |
| Photo PSNR after 4 s still / 20 s still | 37.7 / 41.1 | 34.0 / 37.1 | 38.3 (20 s) |
| Pointer circling: frames captured / shown a second | 78 / 79 to 91 | 72 / 59 to 69 | 62 / 64 |
| Host: capture to converted, avg ms | 0.64 | 5.1 | 11.6 |
| Host: capture to encoded, avg ms | 4.0 | 11.3 | 21.6 |
| Chrome: decode avg / p95 ms | 0.6 / 1.0 | 1.8 to 2.3 / 3.0 to 4.5 | 2.8 / 5.1 |
| Chrome: receive to display avg ms | 7.3 to 10.8 | 10.3 to 11.7 | 8.6 |
| Sent while moving | 15.4 Mbit/s | 5.8 Mbit/s | 5.1 Mbit/s |
| Sender CPU, still / moving (one core = 100%) | 9% / 22 to 25% | 9% / 93 to 112% | |

`docs/chroma-444-live.png` shows the viewer's red and blue text 4x enlarged against the host's: pure red on dark
is barely readable in the usual stream and sharp in 4:4:4.

Live, the 4:4:4 text is 7 dB better but short of the bench's 40 dB, and the photo is a little worse than HEVC's.
The reason: on a still screen the cast repeats the picture only once a second, so x264 has few frames to refine its
first key frame, and it sends well under its target (5.8 of 16 Mbit/s). Building a still screen up to lossless
(roadmap, "Encode only on change") would fix both streams; tuning x264's rate control for 4:4:4 is the smaller
step. The host's conversion costs 4.5 ms more than the usual path: the cast's GPU buffer is copied to memory as BGRx, uploaded to GL,
converted and copied back (glupload cannot take the cast's buffer directly). The `superfast` run had less CPU to
itself (proxmini's load rose to 8) and is the noisier one.

### The other way: 4:2:0 plus the missing colour as a second picture (not built)

Microsoft's RDP does this (AVC444): each frame is sent as two 4:2:0 H.264 pictures in one stream, the usual one and
an auxiliary one whose planes carry the colour samples the first dropped; the client rebuilds 4:4:4 in a shader.
Amazon DCV and Citrix instead send 4:2:0 while the screen moves and refresh still regions losslessly; Selkies sends
4:4:4 from x264 or NVENC and re-sends still regions at higher quality.

For Heliostat this would work on any GPU (every encoder does 4:2:0) and keep the viewer's hardware decoder. Against
it: the page would have to stop showing frames through the `<video>` element and composite two decoded pictures in
WebGL or WebGPU each frame, a new display path whose delay is unmeasured, where today's path takes about 1 ms (Run
4); every frame costs two encodes (or the colour picture comes late, only when still); and the extra picture is
about as large as the first, so at the same bitrate each gets half. True 4:4:4 from x264 needed two small hooks and
no change to how the page shows frames. Recommendation: keep true 4:4:4 as the option; revisit the second picture
only if a host must do 1440p at 120 fps with no spare CPU and no NVIDIA or Intel GPU, and then as part of
building a still screen up to lossless (roadmap, "Encode only on change"), which needs a page-side compositor anyway.

## Flow control on a link that is too small (container 9801, Hyprland, full-screen YouTube), 2 to 3 Dec 2026

Run 31 found that flow control does not hold a link that is too small for the stream: at a 4 Mbit/s cap the target
fell from 16000 to the 500 floor in 5 s and then cycled, with storms of key frames. This is the rework, measured
before and after on the same container.

In short: on a 4 Mbit/s cap the stream now settles at about 2.4 Mbit/s of video with no frames lost, no skipping and
no encoder restarts, where it sent 1.8 Mbit/s with 5 to 8 frames lost, 140 to 220 frames skipped and 5 to 6 restarts
a minute; it is back at full 8 to 11 s after the cap lifts instead of 20 to 21 s. On a 1.5 Mbit/s cap no frames are
lost and the picture is smoother (57 to 68 fps against 47 to 49), but a key frame there makes a queue of up to 2 s
that takes 10 to 15 s to drain (below). The loss profiles without reordering are as good or better, except more
short freezes at 3% loss. Of the profiles that reorder, `wifi` is better (47 fps against 35) and `bad` is worse
(3 fps against 11, longest gap 28 s against 10 s); both are still poor, and both were run with the near-final code,
not the final.

Setup:

- Host: test container 9801 `heliostat-test-1` (a clone of 480: Hyprland 0.55.2 patched, Radeon 780M shared with the
  other guests), a test sender on port 8085 (`--encoder va --codec hevc --bitrate 16000`, datagrams), full-screen
  YouTube (a film, 1080p) in Firefox on the desktop.
- Viewer: a test Chrome on the Windows PC over the LAN (not the tailnet), started by `tools/congestion-test.mjs`.
- Code: before is commit `9489c012` (`docs/readme` when this started); first rework `aab203bd`; near final
  `cf7a40af`; final `0d6ee0c9`. Before and after copies sat side by side on 9801 (`~dev/trial-before`,
  `~dev/trial-flow`).
- Shaping: `netem.sh` on 9801's eth0 (the video direction). Cap runs: 30 s open, 60 s capped, 60 s open, 15 ms delay
  throughout (`netem.sh squeeze`). Profile runs: the profile for 2 minutes. `lossonly` is 4 ms of delay and 0.2%
  loss with nothing else (a temporary profile, not in `netem.sh`).
- Other load on proxmini: 130, 420 (`llm`) and 480 always, and other sessions' test containers (9802 to 9804, 9806)
  at different times. The load average was 2 to 7 during the before runs and about 2 during the final ones; the GPU
  was shared. The before cap runs ran about three hours before the final ones; the profile runs were closer.

Columns: "onset" is the first 10 s of the cap, everything else in the cap tables the remaining 50 s. Sent and wire in
kbit/s (video, and all that left the interface). fps: frames put on screen per second. Freezes: gaps of over 250 ms
between frames shown. Lost: frames the page gave up. Keys: key frames sent. Restarts: encoder level changes (each a
key frame and rate control starting over). Queue: the shaper's queue in ms, average (largest). Input:
input-to-display delay in ms, median of the input tests (worst single). Full: seconds from the cap lifting until the
target is back at 16000.

4 Mbit/s cap (settled: the last 50 s of the cap):

| Run | onset queue max | onset gap max | reconnects | sent | wire | fps | freezes | gap max | lost | skipped | keys | restarts | queue avg (max) | input median (max) | full after lift, s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| before, 1 | 265 | 139 | 0 | 1776 | 2640 | 41 | 1 | 2507 | 8 | 217 | 17 | 5 | 50 (662) | 57 (761) | 20 |
| before, 2 | 67 | 271 | 0 | 1796 | 2770 | 45 | 2 | 3229 | 5 | 141 | 14 | 6 | 39 (398) | 25 (79) | 21 |
| first rework | 595 | 486 | 0 | 2386 | 3408 | 36 | 0 | 208 | 0 | 0 | 2 | 1 | 41 (229) | 104 (221) | 8 |
| near final | 1091 | 646 | 0 | 2101 | 3248 | 73 | 2 | 542 | 0 | 8 | 6 | 0 | 52 (677) | 17 (681) | 8 |
| final | 100 | 160 | 0 | 2415 | 3528 | 51 | 2 | 271 | 0 | 0 | 4 | 0 | 74 (417) | 40 (286) | 11 |

1.5 Mbit/s cap:

| Run | onset queue max | onset gap max | reconnects | sent | wire | fps | freezes | gap max | lost | skipped | keys | restarts | queue avg (max) | input median (max) | full after lift, s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| before, 1 | 1224 | 6861 | 0 | 698 | 1346 | 47 | 4 | 2431 | 8 | 268 | 18 | 1 | 62 (610) | 77 (122) | 21 |
| before, 2 | 2288 | 4139 | 0 | 654 | 1330 | 49 | 5 | 3736 | 11 | 441 | 19 | 2 | 96 (990) | 51 (112) | 20 |
| first rework | 914 | 555 | 0 | 711 | 1391 | 55 | 3 | 1083 | 2 | 0 | 4 | 0 | 192 (1100) | 56 (122) | 6 |
| near final, 1 | 2915 | 1111 | 0 | 697 | 1408 | 56 | 1 | 299 | 0 | 0 | 3 | 0 | 94 (506) | 68 (444) | 7 |
| near final, 2 | 1701 | 792 | 0 | 705 | 1373 | 47 | 5 | 799 | 0 | 79 | 8 | 2 | 220 (1760) | 40 (364) | 11 |
| final, 1 | 1626 | 778 | 0 | 592 | 1447 | 68 | 3 | 1069 | 0 | 7 | 4 | 0 | 468 (2132) | 44 (926) | 10 |
| final, 2 | 957 | 493 | 0 | 689 | 1416 | 57 | 6 | 938 | 0 | 44 | 7 | 4 | 469 (2011) | 40 (942) | 10 |

Whole profiles (2 minutes each):

| Run | sent | wire | target avg | fps | freezes | gap max | lost | keys | restarts | input median (max) |
|---|---|---|---|---|---|---|---|---|---|---|
| lossonly, before | 14717 | 19743 | 15893 | 81 | 1 | 278 | 7 | 16 | 0 | 30 (78) |
| lossonly, final | 13496 | 18225 | 14936 | 100 | 0 | 181 | 3 | 15 | 0 | 20 (44) |
| wifi-inorder, before | 13183 | 17643 | 14279 | 71 | 1 | 333 | 19 | 28 | 2 | 35 (319) |
| wifi-inorder, final | 15133 | 20371 | 15855 | 98 | 0 | 236 | 8 | 24 | 1 | 31 (58) |
| bad-inorder, before 1 | 957 | 1808 | 656 | 39 | 18 | 764 | 74 | 74 | 2 | 90 (776) |
| bad-inorder, before 2 | 934 | 1542 | 731 | 36 | 14 | 507 | 40 | 44 | 2 | 123 (232) |
| bad-inorder, final 1 | 1327 | 2307 | 982 | 38 | 45 | 736 | 104 | 89 | 4 | 115 (527) |
| bad-inorder, final 2 | 1225 | 2173 | 930 | 36 | 45 | 1528 | 97 | 78 | 3 | 114 (513) |
| wifi, before | 3309 | 4622 | 2235 | 35 | 29 | 1854 | 176 | 163 | 13 | 51 (531) |
| wifi, near final | 1231 | 2246 | 789 | 47 | 21 | 5007 | 81 | 68 | 4 | 27 (949) |
| bad, before | 4264 | 6057 | 672 | 11 | 99 | 10403 | 1461 | 1025 | 4 | 206 (897) |
| bad, near final | 4456 | 6442 | 2375 | 3 | 37 | 28201 | 2045 | 413 | 5 | 595 (967) |

What changed, in the order it was tried, and what each did:

1. The first rework (`aab203bd`, rows "first rework"). A cut aims at 0.85 of what the acknowledgements show the
   link delivering while a queue stands, then waits for the old queue to drain instead of cutting again; the ramp
   goes 4% a step below that link rate and 25% past it; `key_frames.py` drops requests for a loss a key frame already
   covers and spaces key frames by their own send time; the frame gate drops its level at once while skipping; the
   page gives a frame up 200 ms after its last packet instead of its first. On the 4 Mbit/s cap: freezes 1 to 2 → 0,
   frames given up 5 to 8 → 0, key frames 14 to 17 → 2, encoder restarts 5 to 6 → 1, sent 1.8 → 2.4 Mbit/s, back at
   full 20 s → 8 s after the lift. On 1.5 Mbit/s: key frames 18 → 4, full 20 s → 6 s, the first 10 s queue 1.2 to 2.3 s
   → 0.9 s.
2. Ramp at 2% a step from 0.9 to 1.1 of the last link rate (`ea3a21c7`). With 4% the target overshot the link every
   few seconds and the shaper's queue swung between 100 and 400 ms.
3. A brake (`77b1ece9`): skip at once when the oldest frame has waited past the threshold and less than half of
   what went out in 0.2 s came back. At 1.5 Mbit/s, 16 Mbit/s had put 3 s in the queue before the backlog limit was
   reached; the first 10 s still queue 0.3 to 1.8 s, because the queue already built has to drain at 1.5 Mbit/s.
4. The page keeps up to 4096 unread datagrams (Chrome's default is 1) and the WebSocket heartbeat went from 5 to
   10 s (`e8f38c05`). The heartbeat closed a working viewer during a 2.9 s queue at the start of a 1.5 Mbit/s cap.
5. The page waits for a frame whose packets are still arriving (`c36a97e0`). On `bad` every key frame finished more
   than 60 ms after the small frame behind it, so the page gave up every one and showed nothing for 37 s.
6. While skipping, flow control asks for a key frame again every 0.5 s, and a key frame that was skipped no longer
   counts as on its way (`0f409f20`). Before, the loss-only profile stopped for good after 15 s.
7. Losses (`b8e0a318`, `e246cce5`, `48e9a5b2`, `c39f3d52`): two frames given up within 2 s, with no queue to explain
   them, cut 30% (at most once a second) and set a loss limit; above 0.9 of it the ramp goes 2% a step for 60 s. For
   0.5 s after a reported loss, acknowledgements give no delay sample and no link rate: the page acknowledges in
   order, so one lost frame holds every later acknowledgement for 60 to 200 ms, which looked like a queue and like
   a link of 200 to 500 kbit/s.
8. Key frames at most 1 s apart (`74b0351b`). A send time measured during a stall made the gap after a key frame
   several seconds long.
9. The brake counts as a queue for the cut again, except just after a reported loss (`e26a18e2`). Without it the
   first cut at 1.5 Mbit/s came late: 2.9 s of queue and one reconnect in that run.
10. The fast step needs proof (`36550bf0`, `5186bcba`): past 1.1 of the last link rate the ramp goes 25% a step only
    once the rate delivered over 1.5 s is also past it. With the target alone, the target at a 1.5 Mbit/s cap went from 790 to
    1270 kbit/s in a second and queued 1.6 s; over 0.5 s, one key frame going through at the link's full pace was
    enough to trigger it.
11. The loss limit is a ceiling (`0b058b17`, `cf7a40af`): the target at a loss cut is a ceiling, lowered by each later
    loss cut and forgotten after 10 s with no frame lost. Ramping slowly past it kept `bad-inorder` at 700 to 1000
    kbit/s with 26 to 48 freezes; a fixed 60 s ceiling held one capped run at 740 kbit/s after the cap lifted.
12. The delay floor rises slowly (`cf7a40af`): at most 5 ms a second. A viewer that reconnected inside the 3 s queue at
    the start of a 1.5 Mbit/s cap took its floor from inside it, the floor rose with the queue, and a 3 s queue
    stood unseen for 50 s (target never back to full).
13. Key frames are spaced by their send time at the measured link rate, or at the stream's top rate when no limit is
    measured (`0d6ee0c9`). At the target instead, a 90 KB key frame at the 500 kbit/s floor counted as 1.4 s, so on
    a lossy link with room each lost key frame was followed by a full 1 s wait: the longest freeze on `bad-inorder`
    went from 2 to 5 s to 0.7 to 1.5 s.

The three ideas in the brief against key frame storms, separately:

- Limits on requests (`key_frames.py`): the main cure. Most requests on a capped link were for losses a key frame
  already on its way would fix; dropping those took key frames in a minute's cap from 14 to 19 to 2 to 8.
- The page waiting longer: needed, but as "since the last packet", not as a longer fixed wait. A frame bigger than
  200 ms of the link could never arrive under the old rule, which made every key frame on a 1.5 Mbit/s link a loss.
- Smaller key frames at low targets: the gate lowers the encoder's level at once while skipping, so the key frame
  that ends a skip is sized for the new rate. A key frame at the 500 kbit/s floor is still about 0.8 s of a
  1.5 Mbit/s link; making it smaller than that would need a lower quality floor for key frames only, which the VA
  encoder does not offer per frame (one level for the whole stream, and a level change is a restart).

What is still not good:

- A key frame at the 1.5 Mbit/s cap queues for seconds. At the 500 kbit/s floor the stream (video, error
  correction, sound with its copy) still fills about 1.2 of the 1.5 Mbit/s, so a key frame of about 100 KB builds a
  queue of up to 2 s that drains at the 0.3 Mbit/s left over: 10 to 15 s. That is most of the final runs' average
  queue of 0.47 s (before: 0.06 to 0.1 s, because the old code skipped 270 to 440 frames a minute instead and
  showed 47 to 49 fps against 57 to 68 now). The skip limit allows twice a key frame's send time, about 2 s here,
  because skipping for less ended in skip loops. Options, all easy to undo: a lower floor (250 kbit/s), less
  sound overhead on a small link (no copy of the earlier packet, or a lower Opus rate), or a smaller skip
  allowance at the floor only. Recommendation: the lower floor first, measured the same way.
- The first seconds of a cap far below the stream. 16 Mbit/s into 1.5 Mbit/s builds 1 to 3 s of queue before the
  acknowledgements show it; the brake and the aimed cut stop it growing, but what is queued drains at the cap's
  spare rate. Before and after are alike here (before 1.2 and 2.3 s, final 1.0 and 1.6 s), and one 1.5 Mbit/s run of
  an intermediate version had a viewer reconnect.
- 3% loss in order (`bad-inorder`) has more short freezes than before: 45 against 14 to 18, nearly all 250 to 350
  ms, with the same fps and a similar longest freeze. The final code lets the target sit at about 950 kbit/s where
  the old code stayed near the 500 floor (a side effect of in-order acknowledgements stalling behind each loss, which
  it read as a queue); bigger frames lose more packets, so 1.1% of frames were lost against 0.6 to 0.9%. It is a
  trade of picture for stutter. A longer quiet time before the loss ceiling is forgotten (`LOSS_QUIET_SECONDS`, 10 s)
  moves it back toward the floor.
- Profiles that reorder packets (`wifi`, `bad`). netem's jitter without a rate reorders heavily, and about a tenth
  of the datagrams then never reach the page, with no receive errors on the PC: jitter alone gave up 284 frames in
  2 minutes, loss alone 4 (temporary `jitonly` and `lossonly` profiles). `wifi` is better than before (47 fps against
  35, 21 freezes against 29) but still poor; `bad` loses nearly every key frame either way (before 11 fps, after 3).
  Flow control is not what stalls there: the page gives up 5 to 8 frames a second. Real links rarely reorder like
  that, which is why the in-order profiles exist.
- The encoder's regular key frame (every 1024 frames) is one of those 2 s queues at 1.5 Mbit/s every 17 s or so.
- Filler (found by the still-screen work): the 780M's VA encoders pad frames that come out under their share with
  filler data, and every bitrate here includes it. Stripping it (branch `claude/sharp-text-55b52a`) leaves more of a
  small link for picture.
- The runs vary a lot (two before runs at 1.5 Mbit/s: 1.2 and 2.3 s of queue at the start; two final runs: 3 and 6
  freezes). One run of each is a rough guide, not a verdict.

Two transport changes would help the loss problems. The first is hard to undo once viewers depend on it, so both are
left for a decision:

1. Acknowledge each frame as it arrives instead of in order. A frame lost on its way then no longer holds every later
   acknowledgement for 60 to 200 ms, which reads as a queue and as a very slow link; flow control now ignores
   acknowledgements for 0.5 s after a loss to cope. Changes the page's protocol and flow control's bookkeeping.
2. Stronger error correction for key frames. One parity packet per two data packets instead of five needs only the
   sender (the page reads the group count from each packet) and makes key frames about 30% larger; at 3% loss it
   roughly halves how often a 90-packet key frame is lost (about 20% to 11%). A code with two parity packets per
   group would do far better but needs the page to change.

Recommendation: try 2 in its sender-only form next, since it is easy to take back, and measure `bad-inorder` again;
do 1 when the transport is next reworked, because it removes a source of false signals instead of working around it.

## Still screen: send nothing, then sharpen (proxmini 9804, Hyprland 0.55.2, test Chrome on this PC), 3 Dec 2026

Roadmap, "Encode only on change". A still screen should cost nearly nothing and end up as close to the host's
pixels as the encoder allows. Built: `refine.py` (repeats of a still screen are dropped, then passed for a short while as refinement
frames, then dropped again), `filler.py` (the encoder's padding taken out before sending), and a hold in the rate
trim. On by default; `--no-refine` on the sender or `?refine=0` on the page gives the old behaviour,
`--no-strip-filler` keeps the padding.

Setup: container 9804 (clone of 480, Hyprland 0.55.2 with the render node patch, 4 cores), Radeon 780M shared with
the other test containers (9802, 9803 and 480 had sessions of their own; whether they were encoding at the time is
not known, so every before and after below was taken back to back, alternating). Sender `--encoder va --codec hevc
--bitrate 16000`, datagrams, LAN. Test Chrome 158 on this PC, page held at 1920x1080 with a scale of 1
(`tools/still-test.mjs`), screenshots compared with the host's `grim` shot taken right after the last one
(`still_compare.py`: PSNR over RGB, SSIM of luma; "ceiling" is the host's own picture through a 4:2:0 round trip,
the best any 4:2:0 stream can do).

### What a still screen and a minute of use cost

A minute: 20 s typing in a terminal (a line every 1.2 s), 20 s scrolling a long web page in Firefox (arrow keys and
Page Down every 1.3 s), 20 s still. Video as the sender counts it, and the container's whole outgoing traffic.

| Build | Typing | Scrolling | Still (whole 20 s) | Still once settled (s 6 to 20) | Minute of video | Minute on the wire |
|---|---|---|---|---|---|---|
| Before (filler sent, no refinement) | 408 kbit/s | 9805 | 918 | 68 (max 287) | 234 Mbit | 317 Mbit |
| Filler stripped, no refinement, run 1 | 79 | 2368 | 179 | 78 (max 293) | 55 | 88 |
| Filler stripped, no refinement, run 2 | 343 | 3406 | 270 | 53 (max 103) | 88 | 130 |
| Both (the new default), run 1 | 335 | 3681 | 131 | 0 | 91 | 134 |
| Both (the new default), run 2 | 299 | 3804 | 111 | 0 | 89 | 131 |

- Filler is most of the saving. The VA encoders on the 780M pad every frame that comes out under its share of the
  constant bitrate with filler NAL units; with them sent, scrolling cost 9.8 Mbit/s, without them 2.4 to 3.8. In an
  earlier run of the old build 649 of 1093 frames carried filler and 71 percent of the bytes were filler.
- Once still, the new default sends no video at all (0 in every second). The page learns the stream is alive from
  the host's report every second, as before. Without refinement the encoder still got a repeat every second and
  sent 50 to 80 kbit/s.
- Refinement costs back a little while the screen moves: 100 to 350 kbit/s of refinement frames in the scrolling
  phase (each pause between scroll steps is refined). Over the minute the default sends about the same as filler
  stripping alone; the difference between the two "no refinement" runs is larger than that.

### How sharp the page gets, and how fast

Page screenshots 100 ms to 5 s after an action, against the host's screen.

| Scene | Ceiling | Without refinement | With refinement |
|---|---|---|---|
| Terminal, `head -45` (new text; 4 good runs without, 3 with) | 67.0 dB | 25 to 26.4 dB for 500 ms, 27.7 to 29.9 at 1 s, 29.4 to 32.2 at 3 s, 32.7 to 36.3 at 5 s | 25 to 27.5 at 100 ms, 42.8 to 45.2 at 200 ms, 46.2 to 47.2 from 300 ms on |
| Long web page, Page Down | 64.6 dB | 43.0 at 200 ms, 44.4 at 1 s, then 24.1 to 24.3 from 3 s (a key frame, see below) | 43.0 at 200 ms, 44.5 from 1 s, holds |
| Photo-like picture panning, then paused (`tools/pan-page.html`) | 51.7 dB | 44.1 at once, 33.5 from 500 ms (a key frame), 36.4 at 5 s | 42.8 at once, holds; no sharper |
| `chroma-page.html` reloaded | 20.75 dB | 20.6 | 20.6 |

- Text: with refinement the page reaches its best within 300 ms of the screen going still; without it the page was
  still 30 dB short of the ceiling 5 s later, because a repeat was encoded only once a second.
- Neither mode reaches the ceiling. The 780M's constant-bitrate control stops lowering its quantizer at about 22
  (`refine_bench.py`: repeats of a still picture reach 47 to 50 dB of luma and then come out as 68 to 200 byte
  frames). On text that floor is 46 to 47 dB over RGB, SSIM 0.999; the remaining difference is a step of one or
  two levels on most edges.
- On a grainy natural picture refinement does nothing: the encoder answers each repeat with a frame of its full
  budget, then an empty one, and the quantizer stays where it was. `refine.py` now stops after three such frames
  (about 50 ms). The paused picture keeps the quality the last live frame had.
- The drops without refinement (24 dB, 33 dB) are encoder restarts: the rate trim changed its pace when the
  screen went still, the encoder started a new sequence with a key frame at about half its budget, and nothing
  sharpened it afterwards. With refinement on, the trim no longer changes its pace on a still window, and any key
  frame on a still screen (the encoder's own every 1024 frames, or one asked for after a loss) is refined again.
- The colour test page is at the 4:2:0 ceiling either way; past it is the 4:4:4 option's job.

Other refine_bench findings on the 780M (HEVC and H.264, VA): setting `min-qp` or `max-qp` while the encoder runs
has no effect; changing `qpp` or `rate-control` starts a new sequence (a key frame), so the quantizer cannot be
lowered for a still screen without paying a key frame. In constant QP the encoder reaches 50 dB at QP 22, 59.8 at
QP 10 and 68.6 at QP 0 (close to lossless in YUV, not in RGB); there is no lossless profile (`vainfo`: H.264
constrained baseline, main and high, HEVC main and main 10, AV1 profile 0). x264 at 16 Mbit/s refines the same
picture to 55 dB.

### Input delay after a still spell

`measureInputDelay(20)` on the terminal scene, two runs each, alternating. Input to display, median (95th
percentile): without refinement 20.6 (24.2) and 20.9 (464) ms, with refinement 19.9 (23.9) and 23.3 (54.2) ms.
Unchanged within the noise; the 464 ms is one sample in a run without refinement.

### On worse links

The same minute with `netem.sh`:

| Profile | Build | Minute of video | Key frames | Lost frames (page) |
|---|---|---|---|---|
| `slow` (4 Mbit/s) | no refinement | 25.9 Mbit | 2 | 0 |
| `slow` | refinement | 24.1 Mbit | 2 | 0 |
| `mobile` (35 ms, 1 % loss) | no refinement | 74.8 Mbit | 34 | 41 |
| `mobile` | refinement | 44.4 Mbit | 21 | 33 |

No freezes in either mode: the longest gaps between frames during motion were 0.4 to 0.6 s in both, and the
longer gaps with refinement are the still spells where nothing is meant to be sent. `bad` (60 ms, 3 % loss)
stalls the stream after a few seconds in both modes and also on the flow-control branch without any of this work:
flow control waits for a key frame that is never granted (reported to that work).

### What does not work yet

- Pixel-exact is out of reach with one 4:2:0 constant-bitrate stream on this encoder: 46 to 47 dB on text, ceiling
  64 to 67. Getting there needs a second, low-quantizer or lossless stream for still pictures (a design change,
  not built; see the report for this item).
- On 9804 the capture sometimes leaves out the last picture of a burst: after typing a command, the frame with its
  output reached the screen cast only when something else redrew the screen (a `grim` shot 4 s later), in 2 of 3
  tries with a bare capture and no sender. Refinement cannot fix that (it repeats the picture it has). Four of
  six terminal runs above were thrown away for it.

## Run 31: flow control on a link that is too small (tailnet, proxmini, Hyprland), 3 Dec 2026

The whole loop (the page's acknowledgements, `flow_control.py` choosing a target, `frame_gate.py` holding the VA
encoder to it) against a link with less room than the 16 Mbit/s the sender wants. Run 25 set the target by hand on a
clear link; this is the first run of the loop against a real limit.

It does not work. On a link capped at 4 Mbit/s the stream falls to its 500 kbit/s floor within 5 s, never climbs
back to what the link carries, and freezes about once every 4 s. At 1.5 Mbit/s it never settles at all. One cause
was cheap to fix and is fixed here (the frame gate's level); the others are in how flow control decides, and are
listed with a recommendation at the end.

Setup: container 480, Hyprland 0.55.2 at 120 Hz, Big Buck Bunny full screen in Firefox with a black strip across it
for the cursor test, a test sender on port 8085 with the live settings (`--encoder va --codec hevc --bitrate 16000`,
datagrams, sound), a test Chrome on this PC over the tailnet. `tools/congestion-run.sh`: 30 s with no cap, 60 s
capped, 60 s with no cap again, 15 ms of delay throughout (`netem.sh squeeze`). Logged each second: the sender's
figures (`--stats-log`), what left the network interface and the shaper's queue (`link_watch.py`), and in the page the
frames really put on screen and the waits between them (`congestion-test.mjs`). The input test (20 moves) ran once
before the cap, 20 s and 46 s into it, and twice after. One run per column; each run is a different stretch of
film. A first deployed run at 4 Mbit/s is left out: the test Chrome was covered by another window and stopped
drawing, so it counted no frames shown.

A shaper was found already on 480's network when this started (`delay 15ms rate 20Mbit`, left by an earlier
session, nobody using it). It was removed before the first run. Anything measured on 480 while it was there had
15 ms more delay each way out and a 20 Mbit/s ceiling.

### What the stream costs on the wire

With no cap, 14 to 15 Mbit/s of video left the interface as 20 to 21 Mbit/s. Across the runs the wire carries about
1.4 times the video (one parity packet per five, packet headers, Tailscale) plus about 0.5 Mbit/s that does not
shrink with the video; sound is about 0.3 Mbit/s of that (96 kbit/s of Opus in 100 packets a second, each with a
copy of an earlier packet and about 150 bytes of headers). So a 4 Mbit/s link has room for about 2.5 Mbit/s of
video, and at the 500 kbit/s floor the stream still needs about 1.2 Mbit/s.

### A 4 Mbit/s cap for 60 s

| | Deployed | Frame gate fix | Frame gate fix, repeat | Other history's flow control |
|---|---|---|---|---|
| Video sent, after the first 10 s | 1.06 Mbit/s | 1.37 | 1.32 | 1.79 |
| On the wire, of 4.0 | 2.16 | 2.46 | 2.39 | 3.00 |
| Flow control's target, average (range) | 746 (500 to 1992) | 1118 (500 to 3031) | 1204 (500 to 3086) | 1701 (500 to 2671) |
| Frames shown a second, after the first 10 s | 52 | 53 | 53 | 47 |
| Freezes over 250 ms, whole 60 s | 16 | 6 | 8 | 4 |
| Longest wait between frames | 2.8 s | 3.2 s | 5.7 s | 3.9 s |
| Frames given up by the page | 18 | 12 | 20 | 13 |
| Frames skipped for the backlog | 379 | 419 | 600 | 188 |
| Key frames sent | 50 | 46 | 40 | 21 |
| Encoder level changes (each a restart) | 16 | 12 | 11 | 7 |
| Input to display, median (95th), at 20 s | 49 ms (368), 1 of 20 missed | 54 (687) | 42 (59), 1 missed | 45 (138), 3 missed |
| The same at 46 s | 47 (537), 1 missed | 59 (274) | 52 (82), 1 missed | 63 (109) |
| Last second with a freeze, a skip or a frame given up | 57 | 60 | 53 | 18 |

Before the cap, input to display was 39 to 53 ms median (95th percentile 49 to 151) in these runs, which includes
the shaper's 15 ms; with no shaper at all it was 22 to 26 ms (27 to 33).

"Other history's flow control" is `flow_control.py`, `frame_gate.py` and `rate_trim.py` from the `src/` history that
this checkout's `origin/main` points at (commits 4c30a850 and 6519e5e5 there), dropped into this branch's sender in
a test folder with the two calls they need (`give_up_stalled`, and `on_done` for a frame given up). It was measured
to see whether that work holds on a real link; it is not part of this branch.

What happens in the deployed version, second by second:

- The first 5 s go the same way in every run. The target is cut by 0.7 every half second while the
  acknowledgements are late: 16000, 11200, 5487, 2688, 1316, then 921, or 644 and 500. The lateness it reacts to is
  the queue the old bitrate built, which takes seconds to drain however low the target goes, so the cuts stop only
  near the floor. The picture stops for 0.6 to 5.7 s.
- The frame gate lowers the encoder's level to twice the target (2632 at first, later 1000 to 1854). The target then climbs 8 percent
  every half second, passes the level after about 5 s, and the level went straight back to 16000: an encoder
  restart whose key frame and first frames are sized for 16 Mbit/s. That is a queue at once, the target is cut to
  500 again, a second later the level drops again. One round every 5 to 11 s, each with a freeze of 0.2 to 2.8 s.
  The target never passed 2.0 Mbit/s, so the link's real limit was never reached.
- Whenever a frame is skipped or given up, a key frame follows, often 2 to 4 in one second. At a target of 500
  kbit/s those seconds went out at 2 to 3 Mbit/s: the key frames are the overload, and they cause the next skip.
- The shaper dropped no packet in any run (its queue holds 1000 packets). Every frame the page gave up was late,
  not lost: the page gives a frame up 200 ms after its first packet, and 200 ms of a 4 Mbit/s link is 100 KB.

The fix made here: when the target passes a lowered level, the level goes to twice the target (or the full bitrate
if that is less), not straight to the full bitrate, and the gate's measure of what a frame costs is scaled with the
level at each change. The other history made the same change after seeing the level go round every 9 s. It removes
the restart at 16 Mbit/s. In three runs freezes went from 16 to 6, 8 and 4, restarts from 16 to 12, 11 and 8, and
video sent from 1.06 to 1.37, 1.32 and 1.38 Mbit/s; frames given up did not clearly improve (18 against 12, 20 and
11). The third run (target 1264 on average, 37 frames shown a second, longest wait 2.9 s, 21 key frames, input 58
and 67 ms median with 95th percentiles of 143 and 133) is not in the table because a compile ran beside it; see
"Other work on 480" below. It does not make the loop
work: each doubling is still a restart with a key frame, and about half of them still end in the cuts to the floor.

The other history's flow control gets further. After two collapses in the first 18 s (the same cuts to the floor,
with waits of 3.1 and 3.9 s) it held from 19 s to the end of the cap: the target climbed back, the encoder's level
went up twice (at 22 and 26 s) and then did not change again, and from 26 s the target moved between 1.2 and 2.7
Mbit/s in a sawtooth, 1.6 to 4.0 Mbit/s on the wire. No frame was skipped or given up, 23 to 82 frames were shown a
second, and no wait passed 180 ms.

### A 1.5 Mbit/s cap for 60 s

| | Deployed | Frame gate fix | Other history's flow control |
|---|---|---|---|
| Video sent, after the first 10 s | 0.62 Mbit/s | 0.62 | 0.58 |
| On the wire, of 1.5 | 1.48 | 1.47 | 1.46 |
| Flow control's target, average (range) | 509 (500 to 687) | 516 (500 to 687) | 532 (500 to 687) |
| Waiting in the shaper's queue, average (most) | 465 ms (2252) | 388 (1706) | 677 (3343) |
| Frames shown a second, after the first 10 s | 33 | 28 | 42 |
| Freezes over 250 ms, whole 60 s | 13 | 8 | 3 |
| Longest wait between frames | 9.9 s | 11.1 s | 18.7 s |
| Frames given up by the page | 39 | 41 | 14 |
| Frames skipped for the backlog | 1922 | 2261 | 517 |
| Key frames sent | 61 | 56 | 17 |
| Input to display, median (95th), at 20 s | 88 ms (531) | 67 (278) | 52 (616), 7 of 20 missed |
| The same at 46 s | 251 (745), 5 missed | 216 (311), 14 missed | 104 (706) |

No version works here, and no flow control could with the stream as it is: at its floor the stream fills the link
(1.46 to 1.48 of 1.5 Mbit/s on the wire), so there is nothing left to cut and every key frame is a queue of half a
second or more. Runs 15 and 17 passed this profile at 8 Mbit/s at most, before sound existed and before the frame
gate; full-screen film with sound does not fit.

### When the cap lifts

| | Deployed | Frame gate fix | Other history's flow control |
|---|---|---|---|
| Target back at 16000, after 4 Mbit/s | 17 s | 15, 11 and 19 s | 12 s |
| The same, after 1.5 Mbit/s | 18 s | 20 s | 20 s |
| Sending as much as before the cap (10 s average within 10 percent), after 4 / 1.5 Mbit/s | 15 / 21 s | 10, 8 and 15 / 14 s | 9 / 15 s |
| Encoder level changes on the way up | 1 | 2 to 4 | 2 to 4 |
| Freezes over 250 ms | 0 | 1 (1.7 s, after 1.5 Mbit/s) | 0 |

The climb is flow control's fixed ramp, 8 percent every half second, so the time depends on how low the target was.
There is nothing to overshoot on a clear link and nothing did: no queue, no skipped frame. During the climb the gate
lets 15 to 55 frames a second through until the target passes about 7 Mbit/s. The frame gate fix trades the single restart
straight to 16 Mbit/s for one restart at each doubling, which is what it has to do while the link's limit is unknown.
Input to display was back at 39 to 43 ms (47 to 53) in the last test of every run. The one or two frames given up in
the last second of each run are the shaper being removed.

### Connecting on a link that is already capped

`tools/net-profiles.sh` with the live settings: the profile is applied before the page connects, 6 s warm-up, 20 s
of samples, then the input test. One run per row. `slow` and `tight` are the only profiles in `netem.sh` that limit
bandwidth; `spike` is a stall and the others are delay and loss, which Runs 15 to 20 cover.

| Profile | Version | Frame rate | Arriving video | Gaps over 250 ms (over 1 s) | Frames given up | Target at the end | Move to on screen, median (95th) | Moves missed |
|---|---|---|---|---|---|---|---|---|
| lan | deployed | 81 fps | 14.0 Mbit/s | 0 | 0 | 16000 | 84 ms (119) | 0 |
| slow | deployed | 33 fps | 0.82 Mbit/s | 11 (0) | 15 | 500 | 55 ms (540) | 1 |
| tight | deployed | 60 fps | 0.50 Mbit/s | 5 (1) | 6 | 500 | 272 ms (280) | 16 |
| slow | frame gate fix | 47 fps | 1.44 Mbit/s | 3 (0) | 8 | 500 | 50 ms (74) | 0 |
| tight | frame gate fix | 32 fps | 0.63 Mbit/s | 9 (0) | 3 | 500 | 168 ms (610) | 12 |
| slow | frame gate fix, again | 56 fps | 1.75 Mbit/s | 1 (0) | 1 | 500 | 43 ms (263) | 1 |
| tight | frame gate fix, again | 45 fps | 0.65 Mbit/s | 2 (0) | 6 | 500 | 120 ms (310) | 2 |

The deployed rows were taken before the test Chrome was told to keep drawing when covered by another window; their
frame rates may be low for that reason, and the lan row's input figure is out of line with every other clear-link
test here (22 to 26 ms) and should not be used. The gaps count frames arriving, which that does not affect. Runs 15
and 17 had these two profiles at 54 to 58 fps with no gaps, at 8 Mbit/s at most, with no sound and the encoder's
bitrate changed directly.

### Other work on 480 during the last runs

Another session built Hyprland 0.57.2 and then GCC 15.3.0 on 480 (at `nice -n 19`, 4 jobs) while these tests ran.
By the clock: its downloads (00:38 to 00:39 UTC) fell in the 1.5 Mbit/s run with the frame gate fix, mostly
incoming, which the shaper does not touch. Its first compile (00:43 to 00:48) covered the last 10 s of the cap and
the climb of the second 4 Mbit/s run with the fix, and the first pair of `slow` and `tight` rows with the fix. The
GCC compile (from about 00:52, load average 5) covered the third 4 Mbit/s run and the second pair of rows. During
that third run the encoder's 95th percentile was 7.5 ms against 5.6 to 6.0 in the quiet runs, with one second at
15.5 ms. The encoder runs on the GPU, and the figures of the runs with a compile beside them fall inside the range
of the quiet ones, so they are kept and marked rather than run again. The deployed runs and the other history's
runs were all quiet.

### Does the loop work

- Does it settle under the limit: under, yes, far under. At 4 Mbit/s the deployed version uses about half the
  link and sends less than half the video the link has room for. It does not settle: something
  goes wrong every few seconds to the end of the cap.
- Does it oscillate: yes. Deployed, the target goes 500 to about 1000 to 2000 and back to 500 every 5 to 11 s.
- Does it overshoot on the way back up: no, not when the cap is gone. Under the cap every climb ends in a collapse
  to the floor instead of a small step back.
- Does the encoder restart when it should not: yes, 16 times in 60 s deployed (12, 11 and 8 with the fix), and the trim
  changed the encoder's figure up to 4 more times under the cap in windows where no frame was left out.

What is still wrong after the frame gate fix, in order of how much it costs:

1. The cut does not wait for its own effect. It repeats every half second on readings from frames sent before the
   last cut, so one real queue takes the target from 16000 to 500.
2. A key frame is treated as a queue. It takes its size / the link's rate to arrive, the frames behind it wait that
   long, and flow control reads that as congestion and as a backlog to skip for, which asks for another key frame.
3. Key frames are asked for too freely: by the page over the WebSocket and by its datagram for the same lost
   frame, again for losses that the key frame already on its way will cure, and by every level change.
4. The page gives a frame up 200 ms after its first packet even while its packets are still coming.
5. The floor is too high for 1.5 Mbit/s: 0.5 Mbit/s of video is 1.2 Mbit/s on the wire.

Options:

- A. Bring over the other history's flow control (its `flow_control.py`, `frame_gate.py`, `rate_trim.py`,
  `start_rate.py`, the page's give-up rule, and its simulator `test_flow_sim.py`). It already answers 1, 2 and 4,
  it dropped into this sender with two added calls, and on the real 4 Mbit/s link it was the only version that
  settled. It still collapses to the floor twice in the first 18 s and does nothing for 1.5 Mbit/s.
- B. Fix 1 to 4 again on this branch. Each is small alone (items 3 and 4 are a few lines), but together they are the
  same redesign, done twice.
- C. For links under about 2 Mbit/s, a separate piece of work whichever way the rest goes: drop the second copy
  of each sound packet when the target is low, a lower floor with a lower frame rate, and key frames spread over
  several frames or sized to the link.

Recommended: A, then measure again with `tools/congestion-run.sh`, then decide on C. The first seconds after a cap
(the 16000 to 500 fall) are the next thing to fix in either history: cut once to what the acknowledgements show the
link delivering, then wait for frames sent after the cut before cutting again.

Not covered: a cap between 4 and 16 Mbit/s, a cap with loss or jitter on top, the WebSocket path, H.264, x264.

## Run 30: desktop recovery after a Hyprland crash (proxmini, Hyprland 0.55.2), 3 Dec 2026

What it measures: how long a connected viewer has no picture when the desktop crashes. `trial/crash_recovery.py`
keeps one signed-in viewer on a test sender (port 8087, this branch's `trial/`, H.264 on the VA encoder), waits
for 10 s of steady video, sends the live `hyprland-headless` unit's main process signal 11, and times the kill to
the unit being active again and to the first frame after the gap. The viewer stayed connected throughout (the
sender opens a new screen cast by itself). A GCC build was running on 4 of the container's 8 cores at the time.

| | Crash 1 | Crash 2 | Crash 3 | Hyprland starts per crash |
|---|---|---|---|---|
| Before: kill to video again | 121.8 s | 121.3 s | 121.4 s | 2 |
| After: kill to video again | 8.0 s | 8.0 s | 7.9 s | 1 |

Why it took 2 minutes (the journal, every crash here and the four earlier ones on 30 Nov and 2 Dec):

1. Hyprland dies, and the GTK portal (`xdg-desktop-portal-gtk`) and the Hyprland portal (`-hyprland`) lose their
   display and exit.
2. The main portal, `xdg-desktop-portal`, is still running and at once asks D-Bus to start one of them again. That
   start fails: the GTK portal finds no display, and the Hyprland portal has used its five quick retries (0.1 s
   apart) before the new Hyprland exists, so systemd refuses to start it ("Start request repeated too quickly").
   D-Bus is not told and keeps the request open for its `service_start_timeout` of 120 s; every later request for
   that portal waits behind it. Which portal it hits varies (the GTK one in crash 1, the Hyprland one in 2 and 3).
3. The unit's `ExecStartPost=systemctl --user restart xdg-desktop-portal` waited for the new main portal, which
   waited for that request. At the unit's 90 s start timeout systemd killed the new Hyprland, started it again, and
   that start came after D-Bus's 120 s were up. "Failed to activate service ...: timed out
   (service_start_timeout=120000ms)" appears exactly 120 s after each crash.

The crash sent by hand on 30 Nov 05:05 recovered at once because neither portal was running then.

The fix, all on the systemd side (copies in `trial/deploy/`):

- Drop-ins for both portals (`xdg-desktop-portal-gtk.service.d/restart.conf`,
  `xdg-desktop-portal-hyprland.service.d/restart.conf`): restart on failure once a second, up to 60 times in 2
  minutes. Each portal now comes up as soon as the new Hyprland does, which answers the open D-Bus request.
- `hyprland-headless.service`: the portal restart is `--no-block`, so it can never hold up the unit or get the new
  Hyprland killed again, and `reset-failed` covers the GTK portal too.

Where the 8 s go: 5 s waiting for a forked Hyprland child that hangs on exit (`TimeoutStopSec=5`), 2 s
`RestartSec`, then about 0.5 s until Hyprland and both portals are up and 0.5 s until the new cast delivers frames.
The first 7 s could shrink with shorter values, at the cost of less time for a normal clean stop; not changed here.

## Run 29: local cursor, the browser draws the pointer (proxmini, a private Hyprland, test Chrome on this PC), 2 Dec 2026

The change measured here: with `--cursor local` on the sender and `?cursor=local` on the page, the captured picture
has no cursor in it. The host sends the cursor's picture and hotspot when it changes (`trial/cursor.py`), and the page
sets it as the video element's CSS cursor (`trial/cursor.js`), so the PC's own pointer is the remote pointer. The
default is unchanged: the cursor in the video.

Setup: container 480, a second Hyprland 0.55.2 beside the live one (own socket and D-Bus session, 1920x1080 at
120 Hz, aquamarine with `patches/aquamarine-headless-cursor-plane.patch`), a test sender on port 8087 (`--encoder va
--codec hevc --bitrate 16000 --insecure-http`), Chrome on this PC through an SSH forward. Everything went over the
WebSocket (no datagrams over plain HTTP). Round trip on this link: 16.7 ms at the median (`measureRoundTrip`). The
tests are `tools/cursor-test.mjs` and `trial/motion_bench.py`.

### Which way works on Hyprland

| Way | Result on Hyprland 0.55.2 |
|---|---|
| Portal screen cast with cursor metadata, read from PipeWire in GStreamer | Not offered: `AvailableCursorModes` is 3 (hidden and embedded). |
| Cursor session of `ext_image_copy_capture` | Reports position, hotspot and every change, but the picture is always blank. A bug: `CursorshareSession.cpp` draws only when a theme buffer and a client surface are both set, which never happens. Same code up to 0.57.2 and main. |
| Portal's hidden mode, on the headless output as it is | No effect. A headless output has no cursor plane, so Hyprland paints the cursor into every frame before any capture sees it. |
| Hidden mode with a cursor plane on the headless output (our aquamarine patch), and the picture from two screen copies | Works. This is what `cursor.py` does. |

The picture: when the cursor session says the cursor changed, `cursor.py` takes two 160x160 screen copies around the
pointer from the same frame (`wlr-screencopy`), one with the cursor overlaid and one without. Where they differ is
the cursor. The pair is then checked against the cursor theme's XCursor pictures; one that explains every differing
pixel is sent as it is, with its transparency and hotspot. A cursor that is in no theme is cut out of the
difference. None of this depends on the GPU's vendor: the copies are read through shared memory, and the cursor
plane is a few lines in aquamarine's headless backend, not a hardware feature.

### What the page shows

A Firefox page on the remote desktop with one CSS cursor per area, the test Chrome's mouse moved to each:

| Cursor on the host | What the page got |
|---|---|
| arrow, text beam, hand, three resize arrows, grab, crosshair, not-allowed | The theme's own 24x24 picture and hotspot, each time |
| wait (animated) | The theme's frames, one after another, about 15 a second |
| hidden by the app (`cursor: none`) | Hidden |
| The page's own picture (20x20 ring, hotspot 10, 10) | A cut-out, 18x18 with hotspot 9, 9: the ring without its transparent corners, hard-edged |

The video shows no cursor in this mode. An app's own picture reaches the page at the first pointer move after the
change, not at the change (Hyprland overlays such a cursor into a copy only once the pointer has moved).

Scaled video: with the window at 0.61, 0.35 and 0.84 of the stream's size the 24 pixel beam was drawn 15, 8 and 20
pixels wide with its hotspot scaled the same way.

### Numbers

How long a change of shape takes: the pointer was moved between the arrow area and the text area 40 times; timed from
the page sending the move to the page setting the new cursor.

| | Median | 95th percentile |
|---|---|---|
| Move sent to new shape set | 29.8 ms | 31.9 ms |
| Of which the host looking (change noticed to message sent) | 1.2 ms | 12.0 ms |

Nothing missed in 40. The rest is the round trip and Firefox reacting. The first time a theme picture is needed
the look takes longer (up to about 65 ms for the animated cursor with 153 theme pictures to try).

How far the browser's cursor is from the host's pointer during fast movement: the page moved the pointer round a
circle at a fixed speed, as a mouse would, and compared each position the host reported (Hyprland polled every 8 ms)
with where the browser's cursor was when the report arrived. So these figures hold the trip there and back; the
host's pointer is about half as far behind.

| Speed | Apart, median | Apart, 95th percentile | Age of the reported position, median |
|---|---|---|---|
| 500 px/s | 10.8 px | 30.4 px | 21.6 ms |
| 2000 px/s | 46.5 px | 69.2 px | 23.2 ms |
| 5000 px/s | 127.8 px | 315 px | 25.7 ms |

An earlier run over a terminal gave 14.6, 58.8 and 144.9 px at the median with the position 29 ms old. This is the
delay the cursor used to show and no longer does: in the old mode the pointer on screen trails the hand by the input
delay below, 31 ms on this link, which at 2000 px/s is about 60 px. What still trails is the desktop's reaction
(hover, a window being dragged).

Mouse locked ("Lock mouse (raw)"): the page draws the cursor itself. From (600, 500), 40 moves of (+10, +5) put the
drawn cursor at (1000, 700) at once, before any report from the host, and it stayed there once the host had caught
up. Pushed past the right edge it stops at the edge with the host's pointer.

The old mode against the same sender (page without `?cursor=local`): "Measure input delay" found the cursor in the
video 20 times out of 20, input to presented 24.1 ms at the median, input to display 30.6 ms.

### Host cost while the pointer moves

`trial/motion_bench.py`: a client that moves the pointer round a circle 250 times a second for 15 s and takes the
video, on the private Hyprland, restarted before every run. Two to four runs each, on two occasions; the desktop
shows a terminal with a running clock unless it says "still screen".

| Desktop | Cursor | Frames captured a second | Hyprland CPU | Sender CPU |
|---|---|---|---|---|
| No cursor plane (the live desktop today) | in the video | 117 to 120 | 6% | 12 to 13% |
| No cursor plane | asked for hidden | 118 | 6% | 14% |
| Cursor plane | in the video | 87.5 to 88.7 | 4 to 5% | 9 to 11% |
| Cursor plane | drawn by the browser | 86.4 to 88.9 | 4 to 5% | 10 to 13% |
| Cursor plane, frame on every move (`AQ_HEADLESS_CURSOR_PLANE=2`) | either | 119.6 to 119.9 | as without a plane | as without a plane |
| No cursor plane, still screen | in the video | 117.7 to 119.7 | 5% | 12 to 13% |
| Cursor plane, still screen | in the video | 61.5 to 62.7 | 2 to 3% | 7 to 8% |
| Cursor plane, still screen | drawn by the browser | 62.5 to 62.6 | 2% | 7 to 8% |

CPU is percent of one core. The GPU's busy figure covers the whole GPU, which the live desktop shares: 5 to 10
points lower with the cursor plane in both sets of runs (22 to 27% against 13 to 20%, and later, with another
session playing video on the live desktop, 34 to 36% against 29 to 31%).

What it says:

- The saving comes from the cursor plane, not from who draws the cursor. Without a plane every pointer move makes
  Hyprland repaint the screen, 120 times a second; asking the portal to hide the cursor changes nothing there. With
  the plane a move repaints nothing, the capture delivers about a quarter fewer frames, and Hyprland and the sender
  use about a fifth less CPU. Whether the copy then has the cursor overlaid (in the video) or not (local) costs the
  same.
- On a still screen the capture still delivers about 62 frames a second while the pointer moves, all the same
  picture: Hyprland commits the output for the cursor plane and every commit feeds the screen cast. They cost
  little to encode but they are not needed. Not sending repeats is left for later.
- One early run with the plane and the local cursor gave 57 frames a second on the clock desktop; it did not happen
  again in six more runs.
- `fps_sent` in these results is not a video figure (it reads 100 in every mode); use `fps_captured`.

### Limits

- It needs the cursor plane: an aquamarine build with the new patch and Hyprland started with
  `AQ_HEADLESS_CURSOR_PLANE=1`. The live desktop has neither yet. Without them the cursor stays in the video and
  the page is told "hidden".
- A cursor that is in no theme (a game's, an X11 app's with its own theme) is a cut-out: right in outline, hard at
  the edge, and any of its pixels that matched the screen behind it are missing. It arrives one pointer move late.
- One output at 0, 0 with scale 1 is assumed, and XCursor themes (not hyprcursor ones).
- A cursor larger than 128 CSS pixels after scaling is replaced by the browser's arrow (Chrome's limit).
- With the mouse locked the position reports go over the WebSocket, not as datagrams.
- "Measure input delay" needs the cursor in the video, so it works only without `?cursor=local`.
- The cursor session's own picture, should a compositor ever fill it, is used as it is. That path is untested.

## Run 28: clipboard, how long a copy takes each way (tailnet, proxmini, Hyprland), 2 Dec 2026

The change measured here: a text clipboard shared between the viewer's Chrome and the remote desktop
(`trial/clipboard.py`, `trial/clipboard.js`). There is no "before": the trial had no clipboard.

Setup: a test sender from this branch in container 480 on port 8086 (`--encoder va`, H.264 at 8 Mbit/s, video and
sound running as usual), Hyprland 0.55.2, a test Chrome 158 on this PC over the tailnet. Round trip of a small
message on the stream's WebSocket: 17 to 19 ms (median). `tools/clipboard-test.mjs` drives it: on the host
`wl-copy` and `wl-paste` stand in for an app that copies and pastes, and every transfer is checked by comparing a
SHA-256 of the bytes on both sides. Three full runs, 20 copies each way per size (10 for 1 MB); the third is on the
code as committed, after the fix described at the end.

What works, in all three runs (every check passed, and none of the 300 timed copies was missed):

- The PC's clipboard as it was when the page opened (set from outside Chrome) is what the host pastes.
- Text with accents, Japanese, Hebrew, an emoji made of several code points, a tab and a line break arrives
  unchanged, both ways.
- A paste just under the limit (1,046,556 bytes; the limit is 1 MiB of UTF-8) arrives unchanged, both ways.
- A copy over the limit is not sent, either way; the meter says so and the other side keeps what it had.
- No echo: after a copy one way, nothing goes back the other way, and the host's clipboard still belongs to the
  app that copied (it keeps the app's own types, nothing of ours).
- A copy made in another Windows program while the page keeps focus is noticed (Chrome's `clipboardchange` event;
  checked in the last two runs).
- `--no-clipboard` on the sender and `?clipboard=0` on the page: the PC's clipboard does not reach the host.

Copy on the PC, paste on the host. Times start when the page gets focus, which is when Chrome lets it look.
Lowest and highest median of the three runs:

| Measure | Short text (60 bytes) | 100 kB | 1 MB |
|---|---|---|---|
| Chrome reads the PC's clipboard | 29 to 30 ms | 26 to 27 ms | 36 to 61 ms |
| Focus to the desktop holding the text | 38 to 40 ms | 38 to 40 ms | 71 to 99 ms |
| Focus to the page hearing that it does | 49 to 54 ms | 53 to 56 ms | 79 to 110 ms |

95th percentile for short text, focus to the desktop holding it: 42, 68 and 49 ms.

Copy on the host, paste on the PC. Times start when Hyprland announces the copy. Lowest and highest median of the
three runs:

| Measure | Short text (60 bytes) | 100 kB | 1 MB |
|---|---|---|---|
| The sender reads the text from the app | 0.8 to 0.9 ms | 0.9 to 1.1 ms | 1.5 to 1.6 ms |
| Announced to arriving at the page | 9 to 11 ms | 98 to 101 ms | 533 to 585 ms |
| Chrome writes the PC's clipboard | 0.2 to 0.3 ms | 0.6 ms | 3.5 to 4.2 ms |
| Announced to being on the PC's clipboard | 10 to 12 ms | 99 to 102 ms | 542 to 592 ms |

95th percentile for short text, announced to on the PC's clipboard: 19, 55 and 21 ms. `wl-copy` itself takes 55 to
60 ms from starting to Hyprland announcing its copy; that is the test program's start-up, not Heliostat, and is
left out.

How the times were taken: the host stamps its messages with its own clock, and the page works out the difference
between the two clocks from the quickest of a few question-and-answer round trips. Figures that cross from one
clock to the other ("focus to the desktop holding the text", "announced to ...") can be off by up to half that
round trip, about 8 ms. The rest are taken on one clock.

What the numbers say:

- A short copy on the host is on the PC's clipboard about 10 ms after the desktop announces it. Nearly all of
  that is the trip over the link.
- A copy on the PC is on the desktop about 40 ms after the page gets focus. About 30 ms of it is Chrome reading
  the clipboard, which the page cannot shorten. Switching windows and pressing Ctrl+V takes a person longer than
  that, and the page also holds the paste key until the host confirms (below), so the order is kept either way.
- The paste keys (Ctrl+V, Shift+Insert) make the page read the clipboard again and wait for the result before the
  key goes to the host: about 30 ms added to a paste when nothing changed (the read), about 50 ms when something
  did (read, send, the host's confirmation), never more than 500 ms. Other keys are not delayed.
- Large text from the host is slow on this link: 100 kB takes 0.1 s and 1 MB 0.54 to 0.59 s (about 15 Mbit/s),
  while 1 MB from the PC to the host takes about 45 ms after Chrome has read it. The cause was not looked into;
  the suspect is TCP out of the container through Tailscale's userspace networking. Text shrinks several times
  over when compressed, so compressing large copies before sending would cut this. Not done.

A fault the test found, and its fix. In three shorter trial runs before these, a paste on the host did not match
right after a copy from the PC (it was empty where the size was noted), each time on a sender that had just
generated its Wayland bindings. The cause: pywayland frees a protocol object as
soon as Python's memory clean-up collects it, and nothing held on to the object behind our selection, so at some
random moment it stopped answering apps that pasted. With the clean-up forced after every copy, 20 copies from
the PC pasted correctly 0 times out of 20 before the fix and 20 out of 20 after (`clipboard.py` now holds every
object it uses).

Not measured: a real app pasting through injected keys (the desktop is shared with other tests, so `wl-paste`
stood in), and the case of a host copy arriving while the page has no focus, which is covered by the page's unit
test (`trial/test_clipboard_page.mjs`) only.

## Run 27: Hyprland crash when a viewer leaves, one screen cast for the sender's life (proxmini, Hyprland), 2 Dec 2026

Hyprland 0.55.2 sometimes died when a viewer disconnected (Runs 16, 24 and 25), taking everything open on the desktop
with it. The sender no longer ends a screen cast when a viewer leaves, and the crash is gone from that path.

Setup: container 480, Hyprland 0.55.2 at 120 Hz, `xdg-desktop-portal-hyprland` 1.4.1, a test sender on port 8085
(`--encoder va --codec hevc --bitrate 16000`, as the live service). `trial/cast_cycles.py` on the host plays the
viewer: sign in, take video for 3 to 6 s, disconnect, wait 1 to 3 s, and after each cycle ask systemd whether
Hyprland's main process changed. Two kinds of screen content: a terminal clock (57 new frames a second) and
full-screen YouTube in Firefox (about 100).

### Crashes over viewer cycles

| Sender | Screen | Cycles | Hyprland crashes | Casts opened |
|---|---|---|---|---|
| Before: a new cast for every viewer | video, then clock after the crash | 50 | 1 (cycle 15, video playing) | 50 |
| After: one cast kept | clock | 100 | 0 | 1 |
| After: one cast kept | video | 60 | 0 | 1 |

The crash is a race, so one in 50 is a rough rate, and 160 clean cycles do not prove it gone by counting alone. What
does: with the fix no cast ends and no buffer is freed when a viewer leaves (checked with `GST_DEBUG=pipewiresrc:6`
over 5 viewers: one negotiation, 16 buffers added, none removed), and freeing a buffer is what the crash needs (below).

The one crash cost the desktop 2 minutes, not seconds: Hyprland died at 22:41:28 and was usable again at 22:43:29. The
unit's first restart hung in its `xdg-desktop-portal` restart until the 90 s start timeout, systemd killed the new
Hyprland too, and the second start worked. The journal shows the same pattern for the crash of 30 Nov 17:32. This is
not fixed here.

### What the crash is

Read from the source of Hyprland v0.55.2 and the portal v1.4.1, and matching our backtrace
(`copyDmabuf`, `getOrCreateRenderbuffer`, `~CGLRenderbuffer`):

1. The portal asks Hyprland for each frame with a buffer to copy it into, and Hyprland fills it at the screen's next
   change.
2. When the cast's buffers are freed (the cast ends, or the viewer side reconnects), the portal destroys them. If a
   frame request is still waiting on one, Hyprland keeps the request but the buffer behind it is now empty.
3. At the screen's next change Hyprland tries the copy, fails to map the buffer, and its clean-up code uses a null
   pointer. Signal 11.

The request is usually cancelled first, because pausing the stream cancels it. But the portal's timer for the next
frame can fire after the pause and ask once more. The old sender paused the stream, then shut its encoder down, and
only then freed the buffers, which leaves room for that (the gap was not measured). Only Hyprland 0.55.0 to 0.55.4
have the null pointer; see "Upstream" below.

### The fix

`trial/capture_keeper.py`. The sender opens one cast when the first viewer comes and keeps it until it exits. The
capture half of the pipeline is shared, and each viewer adds and removes only its own encoder:

    pipewiresrc ! valve ! vapostproc ! tee -+-> encoder ! appsink   (one per viewer)

With no viewer the valve drops the frames, so nothing is converted or encoded. Two things that looked better and are
not:

- Pausing the cast between viewers would cost nothing, but PipeWire's session manager suspends a paused cast after
  5 s. Measured: the portal's node went `idle`, then `suspended` at 5 s with all 16 buffers freed (the crash path
  again), and on resume `pipewiresrc` failed with "unhandled format" and delivered 1 frame in 3 s.
- A first version let the valve's "reconfigure" events reach `pipewiresrc`, which answers by disconnecting from the
  cast and freeing every buffer. That version ran 100 cycles (200 such reconnects) with no crash, and once the
  reconnect failed and the cast had to be reopened. The events are now dropped; that is the version in the table.

If the desktop or its portal restarts, the cast is dead. The sender notices (the portal's name changes owner on the
session bus, or a viewer gets no frame for 3 s), opens a new cast for the next viewer, and puts a connected viewer
on it without a reconnect. Tested by sending Hyprland signal 11 with a viewer connected: the sender logged the loss
in the same second, the desktop was away for 2 min (the slow restart again), and the viewer's picture came back
when the desktop did, with no reconnect.

A side effect: two viewers at once now share one cast instead of opening two. The portal's PipeWire descriptor,
which leaked once per viewer, is closed.

### When the cast really ends

The sender still ends the cast when it exits (service restart, certificate renewal). It pauses first, waits 0.3 s
so a frame request made after the pause is finished, and only then frees the buffers. `trial/cast_exit_test.sh`
starts a test sender, lets a viewer open the cast, and ends the sender, with video playing on the desktop:

| How the sender ends | Rounds | Hyprland crashes |
|---|---|---|
| Normal stop (SIGTERM), viewer already gone | 20 | 0 |
| Normal stop, a viewer still watching | 10 | 0 |
| Killed (SIGKILL), viewer already gone | 10 | 0 |
| Killed, a viewer still watching | 10 | 0 |

Not covered: a screen that changes in the last 8 ms before the stop and then stays still. The request made after the
pause then waits for the next change, which comes after the buffers are gone. On Hyprland 0.55 that case can still
crash; it needs a newer Hyprland to be ruled out.

### What an idle sender costs

`trial/idle_cost.py`, 30 s each, CPU as a share of one core (the host has 8), GPU as the driver's busy figure.
Another session's cast was running on the same desktop throughout, so read the differences, not the absolutes.

| Screen | Sender state | Sender CPU | Hyprland CPU | Portal CPU | GPU busy |
|---|---|---|---|---|---|
| Clock, 57 fps | no cast open (an idle sender before the fix) | 0.0 % | 1.4 % | 0.0 % | 0.4 % |
| Clock, 57 fps | cast kept, no viewer | 0.2 % | 2.4 % | 1.2 % | 3.1 % |
| Clock, 57 fps | one viewer | 8.2 % | 3.0 % | 1.4 % | 7.7 % |
| Video, about 100 fps | no cast open | 0.0 % | 3.0 % | 0.0 % | 13.8 % |
| Video, about 100 fps | cast kept, no viewer (three runs) | 0.4 % | 4.6 to 4.8 % | 2.2 to 2.4 % | 18.9 to 19.8 % |
| Video, about 100 fps | one viewer | 10.9 % | 4.9 % | 1.9 % | 24.2 % |

So an idle sender is no longer free while the screen is changing: Hyprland still copies every changed frame for the
portal. That is about 2.4 % of one core and 3 points of GPU load with the clock, and about 4.4 % of one core and 5 to
6 points of GPU load with full-screen video. The sender itself stays under half a percent. A still screen was not
measured (the test desktop always shows the clock); there Hyprland copies nothing, and all that is left is the
sender dropping a repeated frame 20 times a second.

### No change for a viewer

Host timing on the same video, `trial/host_bench.py`, 20 s, two viewers in a row each: capture to sent 6.4 to
7.1 ms with the shared cast and 6.7 to 6.9 ms with a cast per viewer, 100 frames a second sent in both. Two test
Chromes in a row on the shared cast streamed HEVC at 77 to 90 fps with host capture to sent at 4.2 to 5.5 ms.
`trial/test_capture_keeper.py` covers the keeper on a test picture (one cast across 12 viewers, a key frame first
for each, two viewers at once, a dead cast replaced); it and the six existing unit tests pass. The GNOME route
(`--capture mutter`) was checked in the dev VM: 6 viewers on one cast, a picture each time on a still screen.

### Upstream

Read on 2 Dec 2026; nothing was filed or commented.

- The null pointer came in with Hyprland 0.55.0 (PR 13437, March 2026) and was fixed by PR 15167 "renderer/rbo:
  avoid nullptr deref" (merged 18 June 2026), first released in 0.56.0 (20 July 2026). 0.55.3 and 0.55.4 do not have
  the fix. 0.53.x and 0.54.x never had the bug. From 0.56.0 on the same situation only fails that one frame copy.
- The portal: 1.5.0 (28 Oct 2026) cancels the waiting request before freeing buffers when a cast ends, which closes
  that way in. It does not cover buffers freed by a reconnect or a suspend. Whether 1.5.0 works with Hyprland 0.55.2
  was not checked.
- Packages: Debian 13 backports has Hyprland 0.55.2 and the portal 1.4.1 (what container 480 runs). Debian testing
  and Arch have 0.57.2 and 1.5.0.

Not deployed: the live `heliostat` service still runs the old sender.

## Run 26: what holds full-screen video at about 80 fps (tailnet, proxmini, Hyprland), 30 Nov 2026

Nothing does. Big Buck Bunny on YouTube is a 60 fps film, and Firefox attaches exactly 60 new buffers a second to its
one Wayland surface (counted with `WAYLAND_DEBUG=client`, with and without a viewer; it uses no subsurfaces). The
capture delivers 70 to 90 frames a second of it, and the ones beyond 60 repeat the screen: Hyprland also renders for
Firefox's other commits (about 180 a second in all). Every new frame of the film reaches the viewer.

Same setup as Run 25, the live settings, no flow control cuts. The sender's pipeline is not the limit:
- At about 80 fps, capture to encoded averaged 3.7 to 5.0 ms a frame (95th percentile 4.3 to 6.7 ms), the GPU was
  25 percent busy and the CPU about 90 percent idle.
- Queues between capture, convert and encode, so each runs in its own thread, made no difference: three alternating
  pairs, 68 to 92 fps both ways. One early run with queues reached 119 fps; later ones with the same queues did not,
  so that was the stretch of film.
- A page panning a full-screen picture taken from the film 9 pixels every frame, 120 new frames a second: captured
  at 118 to 120 fps, encode 3.0 ms, with the live pipeline unchanged.

Input to display with the film full screen (a black strip across it for the cursor test, 40 moves a run): median
27.2 and 25.9 ms without queues, 23.7 and 25.1 with. With the film in the top half of the screen both ran at 120 fps
and measured 20.1 and 20.8 ms. The queues are not worth a change.

Firefox (ESR 153.8) on its own runs its animation loop at 60 a second, although Hyprland's output reports 120 Hz.
With `layout.frame_rate` set to 120 it runs at 120. A 60 fps video gives 60 new frames either way, but scrolling and
animation in Firefox on the remote desktop run at 60 unless that is set.

Run 24's and Run 25's readings of an 80 fps limit are corrected below.

## Run 25: flow control without restarting the encoder (tailnet, proxmini, Hyprland), 30 Nov 2026

Same setup as Run 24 (Big Buck Bunny full screen in Firefox on 480, test sender on 8084, test Chrome on this PC).
The test sender wrote every encoded frame's size to a file and, for the flow control runs, set flow control's target
on a timetable; flow control's own ramp back up then ran as usual.

Why a bitrate change starves the picture. In GStreamer 1.26.2 a VA encoder sends its rate control settings only at
the start of a sequence, so a new bitrate starts a new sequence: a key frame, and the encoder's rate control starting
over. On a test pattern every change brought a key frame. On real video:

| At 16 Mbit/s | Key frame | Sent in the next 1.5 s, share of the budget |
|---|---|---|
| A key frame asked for (no bitrate change) | 375 KB | one quarter-second dip, then normal |
| A bitrate change | 104 KB | 0.50, 0.80, 0.54 (three changes) |

The encoder's buffer size and a QP cap do not help. Eight changes between 16 and 12.8 Mbit/s, 4 s apart, share of
the budget in the 1.5 s after each: default 0.60, `cpb-size=1000` 0.61, `cpb-size=48000` 0.52, `max-qp=38` 0.60.

Leaving frames out before the encoder lowers what it sends at once, with no restart: passing half the frames sent
0.95 to 1.1 of the budget from the first half-second. Two things showed up that a fixed share of frames gets wrong:
- The capture delivered more while frames were left out: about 80 fps with every frame encoded, 110 to 118 with
  half left out. Run 26 found the capture's rate moves between 68 and 120 with the stretch of film even when every
  frame is encoded, and that everything above 60 repeats the screen, so leaving frames out is not shown to cause it.
- Each frame costs more when there are fewer: 1.2 to 1.9 times its budget at 25 to 40 fps.

`frame_gate.py` therefore measures what an encoded frame has really cost lately and lets through target / that cost
frames a second. The encoder's bitrate (its level) changes only for a big, lasting cut that is not recovering: the
target under 0.4 of the level for 4 s or under 0.2 for 1 s, and not rising. It then goes to twice the target, and
back to the full bitrate when the target passes it. The rate trim learns nothing in a window where frames were left
out. A frame 100 ms or more after the last one always goes, and while frames are being left out the capture repeats
the screen every 200 ms instead of every second, so the last frame of a burst is never stale for long.

Two slow spells like a loss makes (16 to 11.2 to 7.8 Mbit/s, and later down to 3.8), each followed by flow
control's ramp back up, about 31 s from the first cut. Each run is a different stretch of the film:

| | Sent / target, median | Seconds below 0.6 of target | Encoder restarts: flow control, trim |
|---|---|---|---|
| Changing the encoder's bitrate (before), run 1 | 0.77 | 8.5 | 28, 1 |
| Changing the encoder's bitrate (before), run 2 | 0.79 | 10.0 | 33, 1 |
| Gate passing a fixed share of frames | 0.90 | 4.5 | 2, 3 |
| Gate passing a fixed number of frames a second | 0.89 | 3.5 | 2, 8 |
| Gate on measured frame cost (deployed) | 1.00 | 0.5 | 0, 2 |

In the deployed version every half-second of both cuts and ramps was within 10 percent of the target but two, at
22 to 88 fps: one at 1.13, and one at 0.14 that was a cheap scene at 102 fps, not starvation.

A held deep cut to 2.5 Mbit/s: after 1 s the level went from 16 to 5 Mbit/s, and 2.5 was then held to within
4 percent every second at about 40 fps. Back to 16 Mbit/s was one change, with no starved second.

A still screen while frames are being left out: the longest gap between frames went from 1.0 s to 0.21 s, and the
repeats cost 63 bytes each, about 2.5 kbit/s.

Not tested here: real congestion, with flow control's whole loop. The target was set by hand and the link was
clear. Hyprland crashed twice when a test viewer disconnected (Run 16's crash); one run measured the terminal clock
and was rerun.

## Run 24: YouTube on the remote desktop (tailnet, proxmini, Hyprland), 30 Nov 2026

Real video through the whole path: Firefox ESR on 480's Hyprland desktop playing YouTube (Big Buck Bunny 60 fps
and Tears of Steel, both Blender films), a test sender on port 8084 with the live settings (`--encoder va --codec
hevc --bitrate 16000`), and a test Chrome on this PC connected through the tailnet reading the host's stats every
second. The host stats now carry `encodedKbps`, what the encoder handed out in the last second.

What the encoder really does: in constant bitrate it gives every frame the bitrate divided by the frame rate in its
caps. The capture's caps say `framerate=0/1, max-framerate=120/1` (a frame comes only when the screen changes), and
the encoder budgets for 120. So the output is 16 Mbit/s x (frames per second / 120), to within 1 percent in every
second measured:

| Picture | Frames/s | Sent at `--bitrate 16000` |
|---|---|---|
| Big Buck Bunny in the YouTube page (window) | 120 | 16.0 Mbit/s |
| Big Buck Bunny full screen (a 60 fps film; the frames above 60 repeat the screen, Run 26) | 75 to 117 | 9.6 to 15.5, average 11.9 |
| Tears of Steel full screen | 98 to 118 | 12.5 to 15.7 |
| The foot terminal's millisecond clock | 57 | 7.7 |

This, not the picture, is what Run 23's first correction misread on the live desktop: what it took for a still
desktop sending tiny frames was the terminal clock at 57 fps, given half the target by the per-frame budget.

Changing the encoder's bitrate mid-stream costs about a second: on the live path the output falls to about 0.5 Mbit/s
for the next second after every change, up or down (on GStreamer test patterns it did not). Flow control's own steps
do the same: in Tears of Steel a loss made it cut the target to 11.2, then raise it back in three steps over 4 s, and
the encoder sent 0.5 to 3.8 Mbit/s for those 4 s.

The correction in `rate_trim.py` now works per frame. Each window it compares what the encoder spent with each frame's
budget (the figure the encoder had at that frame / 120), and gives the encoder target x picture x pace:
- pace = 120 / the highest frame rate of the last three 2-second windows, 1 to 2; below 20 fps it goes back to 1.
- picture lowers the figure when a picture overshoots its budget, as before (0.5 to 1).
- The encoder is only touched when the figure is more than 15 percent off, because each change starves a second.

Big Buck Bunny full screen, 57 seconds each:

| | Average | Median | 10th to 90th percentile | Highest | Changes |
|---|---|---|---|---|---|
| Before | 11.9 Mbit/s | 11.8 | 10.3 to 13.8 | 15.5 | |
| Pace from the 3-window average | 15.5 | 16.1 | 11.9 to 18.7 | 21.3 | 5 |
| Pace from the 3-window highest (deployed) | 15.4 | 15.4 | 14.3 to 16.6 | 18.4 | 1 |

No frames were skipped or lost in any run. Deployed to the live service with no viewer connected.

Also: Hyprland crashed once when a test viewer disconnected (the known `CScreenshareFrame::copyDmabuf` crash, Run 16),
which also closed Firefox; three runs after it measured only the terminal clock until that was noticed. They are
left out above except the clock row.

## Run 23: what the VA encoders really send (proxmini), 30 Nov 2026

Run 22 found every VA encoder sending two-thirds of the bitrate asked. That was wrong: it is how the encoders start,
measured over clips too short to see past it. HEVC (`vah265enc`, the live settings) fed GStreamer test patterns in
BGRx, the format the capture delivers, at 16 Mbit/s:

| Picture | First 2 s | After that |
|---|---|---|
| Zone plate, 60 fps | 7.9 Mbit/s | 16.0 |
| Colour bars, 60 fps | 21.4 | 19 to 21 |
| Noise, 60 fps | | 16.2 |

- Each encoder sends about half its bitrate for the first 2 seconds (its buffer is 2 s, "cpb_size 32000" in the
  debug log), then holds the target. Run 22's clips were 3 s: 1 s at the target and 2 s at half averages to exactly
  two-thirds, for every codec and bitrate. Averaged over 4 s the same picture gives three-quarters, at any frame rate
  from 30 to 165 fps.
- Pictures with large flat areas (colour bars, still or moving) overshoot by 20 to 30 percent and stay over. H.264
  does the same (colour bars: 21 Mbit/s for 16).
- `cpb-size`, `min-qp` and `target-usage` change neither; VBR is not usable (66 kbit/s on the zone plate).

So the live stream at `--bitrate 16000` was already sending about 16 on most pictures, and more on flat ones (true
at 120 frames a second only; Run 24 found the frame rate matters more). The sender now corrects the overshoot itself (`trial/rate_trim.py`): it counts what the encoder hands out over 2-second
windows and lowers the figure it gives the encoder until the two match, at most a fifth per window and never below
half. It learns only while frames come at 20 fps or more and steadily (the frame rate within 15 percent of the window
before), and starts over whenever flow control changes the target. It never raises the figure above the target: a
first version that did, connected to the live desktop with nothing moving, went to 1.25 and then 1.56 times within
8 s, because the still desktop arrives at 57 fps in frames that need few bits (wrong: Run 24 shows it was a terminal
clock at 57 fps, which the encoder budgets for 120). Scaled up like that, the next motion would have gone out at up to
twice the target. Run 24 replaces this correction. On the encoder with colour bars at 16 Mbit/s:
21.4, 19.3, 17.5, then 16.0 from 8 s on (scale 0.83); the zone plate, already right, was left at 1.0.
`--no-bitrate-correction` turns it off; the page's host stats show `encoderScale`.

## Run 22: H.264, HEVC and AV1 on the GPU encoder (proxmini) and in Chrome (this PC), 30 Nov 2026

The trial has used H.264 constrained baseline since the first run without the choice being measured. This run
compares the Radeon 780M's three encoders on the same input, then times Chrome decoding the results.

- Host: `trial/codec_bench.py` in container 480. It draws three 3-second clips at 1920x1080, 120 fps, identically
  for every encoder, and pushes them at 120 fps: `scroll` (a web page scrolled 720 px/s, every pixel moves),
  `typing` (a screen of code, one line typed at 30 characters/s) and `drag` (an editor window dragged across a page).
  The live desktop and stream were not touched (no viewer was connected).
- Encoder settings as the live `vah264enc`: constant bitrate, no B-frames, one reference frame, `target-usage=7`,
  key frame interval 1024. AV1 also `gf-group-size=1 hierarchical-level=1`. Four variants: H.264 constrained
  baseline (what the live stream uses), H.264 High, HEVC Main, AV1 Main.
- Encode time: from a frame entering the encoder to its encoded frame leaving it. Quality: decoded on the GPU and
  compared with the input, PSNR over Y, U and V weighted 6:1:1, every second frame. Two full passes gave the same
  sizes and quality to the byte and encode times within 0.1 ms.
- Chrome: `tools/codec-decode.mjs` feeds the same streams to WebCodecs at 120 fps in a test Chrome on this PC
  (Radeon RDNA 1) and times decode() to the decoded frame.

Bitrates: asked for 4, 8 and 16 Mbit/s, every encoder delivered two-thirds of that over the 3 s clips: 2.67, 5.33
and 10.67 Mbit/s. This was first read as the driver sending two-thirds of what it is asked; Run 23 shows it is the
encoders' first 2 seconds at half rate, and they hold the target after that. All codecs got the same real bitrate
over the same start, so the comparison below is fair, but each figure covers an encoder's first 3 seconds.

Encode time per frame on the host (all clips and bitrates; it hardly varies):

| | Average | 95th percentile |
|---|---|---|
| H.264 (either profile) | 3.55 ms | 3.8 ms |
| HEVC | 2.75 ms | 3.0 ms |
| AV1 | 10.0 ms | 10.8 ms |

AV1's 10 ms is the same at 60 and 120 fps, so it is encoding time rather than a held frame; at 120 fps it is longer
than the 8.3 ms between frames.

Quality, PSNR average in dB (higher is better; about 1 dB is visible on text, 3 dB is a clear step):

| Clip, real bitrate | H.264 baseline | H.264 High | HEVC | AV1 |
|---|---|---|---|---|
| scroll, 2.67 Mbit/s | 33.6 (3.49 Mbit/s) | 38.2 | 42.0 | 41.4 |
| scroll, 5.33 Mbit/s | 40.5 | 41.9 | 43.9 | 43.5 |
| scroll, 10.67 Mbit/s | 42.9 | 43.8 | 45.1 | 45.7 |
| typing, 2.67 Mbit/s | 38.6 | 39.6 | 42.4 | 43.5 |
| typing, 5.33 Mbit/s | 41.3 | 42.2 | 43.6 | 44.8 |
| typing, 10.67 Mbit/s | 43.5 | 44.1 | 44.2 | 46.4 |
| drag, 2.67 Mbit/s | 35.9 | 37.8 | 40.5 | 40.3 |
| drag, 5.33 Mbit/s | 40.3 | 41.3 | 43.3 | 43.5 |
| drag, 10.67 Mbit/s | 42.7 | 43.3 | 44.3 | 46.2 |

(H.264 baseline overshot on the low scroll run.) HEVC at 2.67 Mbit/s matches H.264 baseline at 5.33 on `drag` and
at 10.67 on `scroll`. The first frame (a key frame, the largest) was 49 to 66 kB for H.264 baseline, 26 to 60 kB
for HEVC and 22 to 53 kB for AV1.

Decode in Chrome on this PC, average (95th percentile), all clips and bitrates:

| | Hardware | Decode |
|---|---|---|
| H.264 (either profile) | yes | 0.3 to 0.45 ms (up to 0.9) |
| HEVC (`hvc1.1.6.L150.B0`, Annex B) | yes | 0.27 to 0.45 ms (up to 0.8) |
| AV1 | no (RDNA 1 has no AV1 decoder) | 2.1 to 3.1 ms in software (up to 4.8) |

Every stream decoded all 360 frames without error. The AV1 streams are 1920x1082: the encoder pads the height and
does not mark the extra two lines as hidden, so Chrome shows them (`displayHeight` 1082). H.264 and HEVC pad to
1088 but show 1080.

What it means:

- HEVC is better than H.264 on every count measured here: 0.8 ms faster to encode, the same decode time, and as good
  as H.264 baseline at half the bitrate or less. The risk is the client: Chrome decodes HEVC only where the computer
  has a hardware HEVC decoder (most GPUs since about 2016) and has no software fallback, so the page would need to
  fall back to H.264 when `isConfigSupported` says no.
- AV1 has the best quality at the top bitrate, but 10 ms to encode at 120 fps, software decode on this PC and the
  two extra lines rule it out on this hardware for now.
- If the stream stays on H.264, High profile is free: same encode and decode time, 0.6 to 4.6 dB better.
- Separately, the bitrate setting is off by a third on this driver. Asking for 1.5 times the wanted rate gets it.
  (Superseded: Run 23 found this is the encoders' first 2 seconds at half rate over 3 s clips, and Run 24 that the
  real frame rate against the 120 the encoder budgets for sets what it sends. `rate_trim.py` corrects for both.)

Not covered: natural video (film, games), other GPUs and drivers, and how the codecs behave under the flow
control's bitrate changes.

Afterwards (owner's choice): the live sender sends HEVC to viewers whose Chrome decodes it (`--codec hevc`; the page
asks `isConfigSupported` and lists what it can decode when connecting) and H.264 to the rest. Checked through the
tailnet with a test Chrome on this PC: the page picks `hvc1.1.6.L150.90`, the decoder returns every frame (685 of
685 over 12 s, datagrams, no errors) at 0.4 ms each, and capture to sent on the host falls from about 7.4 ms with
H.264 to 5.3 ms with HEVC (same 16 Mbit/s setting, still static desktop). With `?codec=h264` the same sender sends
H.264.

## Run 21: desktop sound (tailnet, proxmini, Hyprland), 30 Nov 2026

The sender now sends the desktop's sound (`trial/audio_stream.py`): the monitor of the default output through
PipeWire's PulseAudio interface (the container has no sound card; PipeWire's Dummy Output works), Opus at 96 kbit/s
in 10 ms packets, CELT only. As datagrams, each one carries a copy of the packet two before it; over the WebSocket,
plain. The page (`trial/audio.js`, `trial/audio-worklet.js`) puts packets in order, waits up to 25 ms for a missing
one's copy, decodes with WebCodecs and plays from a buffer on the audio thread that starts at 20 ms, grows 10 ms on
each underrun and shrinks 5 ms after 10 s without one.

The audio delay test: the page asks the host (over the WebSocket) to play a quiet click into the desktop's output, an
ordinary sound stream like any app's, and times when the click is played out from the audio clock. "To the device"
is when Chrome hands it to Windows; "heard" adds the device latency Chrome reports (40 ms on this PC). 10 clicks a
run. On the host alone (`trial/audio_host_probe.py`), click played to capture seeing it takes 19 ms with a 20 ms
capture buffer and 13 ms with 10 ms.

Buffers, before and after (lan, no shaping; capture buffer 20 to 10 ms, page buffer start 30 to 20 ms, trimming
when 40 to 20 ms over target):

| | Click to the device, median per run |
|---|---|
| before | 71, 61, 70 ms |
| after | 62, 50, 50, 60, 54 ms |

The runs fall on 10 ms steps (one packet), so single runs move by a step either way.

Lossy profiles (outgoing shaping as in Run 15, one run per row; sound and video share the transport):

| Profile | Transport | Click heard, median (p95) | Underruns in 20 s | Packets skipped | Rebuilt from copies | Buffer, average |
|---|---|---|---|---|---|---|
| wifi | WebSocket | 172 ms (174) | 3 | 0 | | 62 ms |
| wifi | datagrams | 100 ms (103) | 2 | 0 | 27 | 27 ms |
| mobile | WebSocket | 238 ms (323) | 8 | 0 | | 102 ms |
| mobile | datagrams | 172 ms (175) | 5 | 30 | 244 | 55 ms |
| bad | WebSocket | 317 ms (615) | 41 | 0 | | 18 ms |
| bad | datagrams | 214 ms (270) | 14 | 173 | 497 | 54 ms |
| burst | WebSocket | 227 ms (228) | 7 | 0 | | 86 ms |
| burst | datagrams | 139 ms (141) | 3 | 5 | 41 | 41 ms |

What it shows:

- On a clean link a sound is heard about 95 to 100 ms after it is asked for: 13 to 19 ms on the host, 12.5 ms of
  Opus, a few ms of network, 20 to 30 ms of page buffer, and Windows' 40 ms. The device's share is outside our reach
  from the page.
- Over the WebSocket, each TCP resend stalls sound, the buffer grows to cover it (target up to 150 ms) and sound
  runs late: 238 to 317 ms on mobile and bad. As datagrams it stays 70 to 100 ms sooner, with fewer underruns. The
  copies rebuilt 27 to 497 packets a run.
- On mobile and bad, netem's jitter (12 and 25 ms, reordering packets) still pushes the buffer target up to 140 to
  150 ms, and bad skips 173 packets (1.7 s of 20 s in 10 ms pieces). Better concealment of skipped packets and a
  smarter target are the next steps for sound on bad links.
- The test click was loud on the PC running the tests. It is now a quiet 600 Hz tone, and every test Chrome starts
  with `--mute-audio` (the measurement reads the audio clock, so it still works muted).

## Run 20: input as datagrams, with loss on the input path only (tailnet, proxmini, Hyprland), 30 Nov 2026

To see the input transport on its own, only traffic arriving in the container was shaped (`IN=only trial/netem.sh`),
so video ran on a clean path and only input (and the page's acknowledgements) met the delay and loss. Video went as
datagrams in every run; input over the WebSocket against input as datagrams (`?input=websocket`). Three rounds, each
row one run of 20 moves:

| Profile | Input over | Move to presented, median, rounds 1 to 3 | p95, rounds 1 to 3 | Moves lost |
|---|---|---|---|---|
| mobile | WebSocket | 46, 55, 47 ms | 295, 69, 75 ms | 0 |
| mobile | datagrams | 51, 51, 49 ms | 76, 65, 78 ms | 0 |
| bad | WebSocket | 76, 78, 76 ms | 357, 405, 121 ms | 0 |
| bad | datagrams | 64, 79, 84 ms | 100, 135, 150 ms | 0 |
| burst | WebSocket | 31, 28, 33 ms | 264, 257, 259 ms | 3 |
| burst | datagrams | 31, 31, 30 ms | 43, 40, 88 ms | 0 |

What it shows:

- The typical move is the same either way: the delay is the link's.
- The slow moves are TCP's: a lost packet holds input until it is resent, about 230 ms here. With input as datagrams
  the slowest moves on burst drop from about 260 ms to 40 to 90 ms, and on bad from up to 405 ms to at most 150 ms. On
  mobile the WebSocket's p95 was fine in two rounds out of three and 295 ms in the other; datagrams stayed under 80.
- The page resent its input datagram 30 to 78 times per run on mobile and bad (every 20 ms until acknowledged).

## Run 19: the wifi case, a stall with loss both ways, and input as datagrams (tailnet, proxmini, Hyprland), 30 Nov 2026

The wifi row of Run 18 (move to on screen 133 ms on datagrams, against 31) was not the transport. That run's move to
presented, which ends when the frame is handed to Chrome's compositor, was 23 ms against 22 on the WebSocket. The 110
ms difference was Chrome's step from presented to on screen (Run 10), its own estimate. Rerun, wifi on datagrams gave
24 ms to presented (p95 43). Six alternating lan runs then showed the same step jumping on both transports (median of
the step: WebSocket 36, 8 and 24 ms; datagrams 7, 8 and 15 ms). From here, transports are compared on move to
presented. The sender's report now also carries QUIC's view of the path: on wifi, QUIC counted 60% of its packets as
lost while the page rebuilt or received nearly all of them. Netem's jitter reorders packets and QUIC's loss detection
reads that as loss. With the steady window this costs nothing; with New Reno it is why the rate collapsed in Run 17.

Input now goes as datagrams too (`trial/input_datagrams.py`, `trial/datagram.js`). To test it, `trial/netem.sh` can
shape incoming traffic as well (`IN=1`, through an ifb device; the host's `ifb`, `act_mirred`, `cls_matchall` and
`sch_ingress` modules were loaded for these runs and unloaded after).

With loss both ways, the first runs found a stall: on the bad profile the picture stopped for good in 4 of 7 runs.
The page's acknowledgement datagrams can now be lost, and flow control skips frames until its backlog clears, so a
lost acknowledgement left nothing sent that could clear it. The page now repeats "done through frame N" every 100 ms
and asks for a key frame over the WebSocket when it gives one up. After the fix, three runs of the same case had no
stall and no gaps over 250 ms.

Both directions shaped, after the fix, one run per row. "Video and input" is where each travels:

| Profile | Video, input | Frame rate | Gaps over 250 ms | Longest gap | Move to presented, median (p95) | Frames given up |
|---|---|---|---|---|---|---|
| wifi | WebSocket, WebSocket | 56 fps | 0 | 241 ms | 25 ms (73) | |
| wifi | datagrams, WebSocket | 56 fps | 0 | 104 ms | 22 ms (123) | 12 |
| wifi | datagrams, datagrams | 55 fps | 0 | 107 ms | 25 ms (126) | 11 |
| mobile | WebSocket, WebSocket | 52 fps | 3 | 286 ms | 109 ms (366) | |
| mobile | datagrams, WebSocket | 54 fps | 0 | 120 ms | 96 ms (152) | 11 |
| mobile | datagrams, datagrams | 53 fps | 0 | 121 ms | 89 ms (265) | 18 |
| bad | WebSocket, WebSocket | 33 fps | 26 | 675 ms | 211 ms (950) | |
| bad | datagrams, datagrams | 36 fps | 0 | 161 ms | 170 ms (307) | 59 |
| burst | WebSocket, WebSocket | 56 fps | 0 | 249 ms | 46 ms (351) | |
| burst | datagrams, WebSocket | 55 fps | 0 | 136 ms | 46 ms (144) | 19 |
| burst | datagrams, datagrams | 52 fps | 0 | 103 ms | 45 ms (153) | 24 |
| lan (no shaping) | WebSocket, WebSocket | 58 fps | 0 | 28 ms | 14 ms (29) | |
| lan (no shaping) | datagrams, datagrams | 58 fps | 0 | 39 ms | 12 ms (26) | 0 |

The bad row with input on the WebSocket failed to run (the test Chrome did not report) and is left out.

What it shows:

- Datagrams for video hold up with loss both ways: no gaps over 250 ms on any profile, against 3 on mobile and 26 on
  bad over the WebSocket, and the slowest moves on bad drop from 950 to 307 ms.
- With loss both ways, video losses dominate the slowest moves (each given-up frame waits for a key frame), and one
  run per row cannot separate the input transport from that: mobile p95 was better with input on the WebSocket here
  and better on datagrams in an earlier run (119 against 201 ms). Run 20 tests input alone.
- On a clean link, datagrams cost nothing: 12 ms to presented against 14.

## Run 18: datagrams after two fixes (tailnet, proxmini, Hyprland), 30 Nov 2026

Run 17 showed datagrams losing on the lossy profiles for two reasons, each fixed here:

- QUIC's own congestion control (New Reno in aioquic) halved its window on every lost packet, treating random loss as
  congestion, and throttled the bad profile to 28 kbit/s. The sender now uses `heliostat-steady`
  (`trial/datagram_transport.py`): a fixed 512 KB cap on data in flight that does not shrink on loss. The bitrate is
  already set by flow control, which backs off when acknowledgements show a queue (the sign of real congestion).
  `--quic-congestion reno` brings the old behaviour back for comparison.
- The page gave up on out-of-order frames too early under jitter. It now waits 60 ms after a later frame completes
  (was 30) and at most 200 ms after a frame's first packet (was 150) before giving a frame up (`trial/datagram.js`).

Setup as Run 15 and Run 17. One run per row:

| Profile | Transport | Frame rate | Gaps over 250 ms | Longest gap | Move to on screen, median (p95) | Packets rebuilt | Frames given up |
|---|---|---|---|---|---|---|---|
| wifi | WebSocket | 57 fps | 0 | 210 ms | 31 ms (52) | | |
| wifi | datagrams, steady | 56 fps | 0 | 96 ms | 133 ms (229) | 1747 | 2 |
| wifi | datagrams, Reno | 55 fps | 2 | 282 ms | 29 ms (82) | 706 | 0 |
| mobile | WebSocket | 55 fps | 0 | 148 ms | 62 ms (147) | | |
| mobile | datagrams, steady | 55 fps | 0 | 116 ms | 49 ms (68) | 806 | 10 |
| mobile | datagrams, Reno | 48 fps | 0 | 204 ms | 76 ms (267) | 211 | 11 |
| bad | WebSocket | 41 fps | 15 | 683 ms | 172 ms (640) | | |
| bad | datagrams, steady | 36 fps | 0 | 140 ms | 101 ms (284) | 227 | 101 |
| bad | datagrams, Reno | 17 fps | 17 | 389 ms | 209 ms (800) | 192 | 20 |
| burst | WebSocket | 55 fps | 1 | 633 ms | 38 ms (734) | | |
| burst | datagrams, steady | 53 fps | 0 | 139 ms | 39 ms (85) | 44 | 25 |
| burst | datagrams, Reno | 53 fps | 0 | 130 ms | 43 ms (170) | 28 | 24 |

What it shows:

- With the steady window, datagrams fix the freezes TCP cannot: on the bad profile no gaps over 250 ms (15 on the
  WebSocket), longest gap 140 ms (683), slowest moves 284 ms (640). On burst the slowest moves drop from 734 to 85 ms,
  on mobile from 147 to 68 ms. The page loses some frames instead (101 on bad), each costing a short wait for the
  next key frame rather than a freeze.
- Reno is the worst of the three on mobile and bad, which confirms the first fix.
- On wifi the steady window seemed to make moves slower (median 133 ms against 31). Run 19 found that was Chrome's
  presented-to-on-screen step jumping in that run, not the transport.
- Input still travels over the WebSocket, so a lost input packet still waits for TCP to resend it.

## Run 17: first datagram comparison (tailnet, proxmini, Hyprland), 30 Nov 2026

The change measured: video can go over WebTransport datagrams instead of the WebSocket (`--datagrams`, on by
default). Each frame is split into datagrams of 1000 bytes plus one XOR parity packet per five, spread over
interleaved groups so a burst of losses lands in different groups. The page rebuilds one missing packet per group,
hands frames on in order, acknowledges each one (for flow control) and gives up a frame it cannot rebuild, then waits
for a key frame. The QUIC server (aioquic) listens on UDP at the web server's port number, so the page's
`connect-src 'self'` policy allows it. The page gets a one-time token over its signed-in WebSocket, since
WebTransport sends no cookies. UDP reaches the container through Tailscale's userspace mode without a tun device.

Setup as Run 15. `?transport=websocket` on the page keeps video on the WebSocket for the comparison rows. QUIC used
aioquic's default congestion control (New Reno). One run per row:

| Profile | Transport | Frame rate | Gaps over 250 ms | Longest gap | Move to on screen, median (p95) | Packets rebuilt | Frames given up |
|---|---|---|---|---|---|---|---|
| lan | WebSocket | 57 fps | 0 | 30 ms | 19 ms (40) | | |
| lan | datagrams | 57 fps | 0 | 34 ms | 23 ms (39) | 0 | 0 |
| wifi | WebSocket | 57 fps | 0 | 221 ms | 28 ms (66) | | |
| wifi | datagrams | 56 fps | 0 | 76 ms | 29 ms (129) | 680 | 0 |
| mobile | WebSocket | 55 fps | 0 | 136 ms | 61 ms (125) | | |
| mobile | datagrams | 52 fps | 0 | 186 ms | 62 ms (82) | 196 | 11 |
| bad | WebSocket | 34 fps | 23 | 622 ms | 287 ms (691) | | |
| bad | datagrams | 20 fps | 19 | 639 ms | 407 ms (804) | 153 | 43 |
| burst | WebSocket | 57 fps | 0 | 234 ms | 36 ms (260) | | |
| burst | datagrams | 56 fps | 0 | 112 ms | 43 ms (259) | 22 | 19 |
| slow | WebSocket | 58 fps | 0 | 51 ms | 38 ms (91) | | |
| slow | datagrams | 57 fps | 0 | 83 ms | 38 ms (292) | 0 | 0 |
| tight | WebSocket | 54 fps | 0 | 128 ms | 38 ms (465) | | |
| tight | datagrams | 57 fps | 0 | 90 ms | 75 ms (129) | 0 | 0 |

The bad profile came out worse on datagrams: the link carried only 28 kbit/s because QUIC halved its window on every
loss, and frames were given up too soon under jitter. Run 18 fixes both. On a clean link (lan) the two transports are
the same within noise.

## Run 16: 16 Mbit/s at 120 Hz, and a Hyprland crash (tailnet, proxmini), 30 Nov 2026

The tailnet service's top bitrate went from 8 to 16 Mbit/s (owner's choice), so a frame at 120 fps gets the data it
had at 8 Mbit/s and 60 fps. Checked with `tools/browser-check.mjs` plus a motion phase (the mouse moved in a circle
over the video for 8 seconds through the DevTools protocol), viewer's screen at 144 Hz:

| Run | Move to presented, median | Frames shown in motion | Link in motion | Flow control target | Frames skipped |
|---|---|---|---|---|---|
| 1 | 13.9 ms | 116.8 fps | 15.6 Mbit/s | 16000 | 0 |
| 2 | 12.9 ms | 117.6 fps | 15.7 Mbit/s | 16000 | 0 |
| 3 (after the forced crash) | 15.7 ms | 117.8 fps | 15.7 Mbit/s | 16000 | 0 |
| 4 (after the forced crash) | 13.2 ms | 116.8 fps | 15.6 Mbit/s | 16000 | 0 |

Chrome shows nearly every one of the 120 frames on a 144 Hz screen, and the link carries the full 16 Mbit/s with no
backlog on this LAN.

When the first viewer disconnected, Hyprland crashed (signal 11 in `Screenshare::CScreenshareFrame::copyDmabuf`,
reached from `getOrCreateRenderbuffer` freeing a `CGLRenderbuffer`). The desktop stayed down, because its unit had
`Restart=no`, and the next sign-ins got no picture. It was the first crash since the container started about an
hour earlier, through many viewer connections at 60 and 120 Hz, so it cannot be blamed on 120 Hz from one event.
See `CLAUDE.md` for the recovery now in place.

## Run 15: unreliable connections, flow control off and on (tailnet, proxmini, Hyprland), 30 Nov 2026

The sender now has flow control (`trial/flow_control.py`): the page acknowledges every frame, and the sender lowers
the encoder bitrate when acknowledgements slow down, raises it again when they recover, and skips frames until a
fresh key frame when the backlog passes a limit. `--no-adapt` turns it off, which is the behaviour before this change.
The page also reconnects by itself and keeps its sign-in across a sender restart.

Setup: a test sender on 127.0.0.1:8084 in container 480, GPU encoder, at most 8 Mbit/s, Hyprland at 120 Hz. A test
Chrome on the Windows PC (60 Hz screen), over the tailnet. The container's outgoing traffic (video, inside Tailscale's
tunnel) was shaped with `trial/netem.sh` (the host's `sch_netem` module, loaded for these runs and unloaded after).
One run per row (`tools/net-profiles.sh`, `tools/net-test.mjs`): 6 s warm-up, 20 s of samples, then 20 input moves.

Profiles (one-way, added to the real network): wifi 4 ms ± 3, 0.2% loss · mobile 35 ms ± 12, 1% loss · bad 60 ms ± 25,
3% loss · burst 15 ms, about 1% loss in bursts · slow 15 ms, capped at 4 Mbit/s · tight 15 ms, capped at 1.5 Mbit/s.

| Profile | Flow control | Frame rate | Gaps over 250 ms | Longest gap | Move to on screen, median (p95) | Moves lost | Disconnects |
|---|---|---|---|---|---|---|---|
| lan | off | 58 fps | 0 | 30 ms | 19 ms (26) | 0 | 0 |
| lan | on | 58 fps | 0 | 26 ms | 21 ms (28) | 0 | 0 |
| wifi | off | 57 fps | 0 | 229 ms | 38 ms (232) | 0 | 0 |
| wifi | on | 57 fps | 0 | 211 ms | 24 ms (134) | 0 | 0 |
| mobile | off | 12 fps | 6 | 376 ms | 72 ms (270) | 0 | 0 |
| mobile | on | 54 fps | 0 | 230 ms | 63 ms (79) | 0 | 0 |
| bad | off | 7 fps | 21 | 497 ms | 132 ms (247) | 0 | 0 |
| bad | on | 45 fps | 10 | 637 ms | 133 ms (654) | 0 | 0 |
| burst | off | 58 fps | 2 | 267 ms | 41 ms (260) | 0 | 0 |
| burst | on | 56 fps | 1 | 250 ms | 36 ms (60) | 0 | 0 |
| slow | off | 54 fps | 0 | 53 ms | 66 ms (687) | 5 | 0 |
| slow | on | 56 fps | 0 | 52 ms | 37 ms (76) | 0 | 0 |
| tight | off | 42 fps | 5 | 344 ms | 446 ms (795) | 12 | 2 |
| tight | on | 54 fps | 0 | 134 ms | 44 ms (338) | 0 | 0 |

"Move to on screen" here is measured in a fresh test Chrome, which runs about 15 ms slower than the everyday one (Runs
10 to 12), so compare rows with each other rather than with earlier runs. "Moves lost" are input-test moves whose
cursor never appeared within 1 s. Each row is one run, so single numbers can be noisy.

What it shows:

- On a link that cannot carry the stream (slow, tight), flow control stops the delay from piling up: with it off,
  moves took 0.7 to 0.8 s to show and some were lost, and at 1.5 Mbit/s the connection dropped twice. With it on,
  the median stayed near 40 ms.
- On a lossy, jittery link (mobile), flow control keeps the frame rate (54 against 12 fps) and the slowest moves
  (79 against 270 ms).
- On the bad profile (3% loss and 60 ± 25 ms), it helps but does not fix it: 45 fps with 10 freezes, and the slowest
  moves still near 0.65 s. Allowing the bitrate down to 200 kbit/s instead of 500 made it worse (36 fps, 17 freezes,
  p95 937 ms), so 500 stays the floor. This is the limit of sending video over TCP: a lost packet holds up everything
  behind it until it is sent again. Datagrams with error correction (done since, Runs 17 and 18) are the fix.
- Caveat: netem's jitter reorders packets, and TCP treats reordering like loss. Real networks reorder less, so the
  mobile and bad rows are probably harsher than a real phone link with the same delay and loss.

Reconnects (same setup, no shaping, `tools/net-watch.mjs`): cutting the live connection on the host froze the picture
for 580 ms before the page was streaming again; restarting the sender froze it for about 8 s (the service takes that
long to start) and needed no new sign-in.

## Run 14: the viewer's screen at 144 Hz (tailnet, proxmini, Hyprland), 30 Nov 2026

Host as left by Run 13: Hyprland's output at 120 Hz, the GPU encoder, the tailnet service, with flow control on
(added the same day). Only the viewer's monitor changed, from 60 Hz to 144 Hz (2560x1440, Windows display
settings). Three runs of `tools/browser-check.mjs` in fresh test Chrome profiles over the tailnet, with nothing else
connected to the container and no network shaping.

| Run | Round trip, median | Move to presented, median (average) | Move to on screen, median (average) |
|---|---|---|---|
| 1 | 0.9 ms | 12.8 ms (14.3) | left out* |
| 2 | 0.9 ms | 11.3 ms (13.5) | 36.7 ms (38.0) |
| 3 | 1.0 ms | 12.6 ms (15.3) | 35.0 ms (36.8) |

\* 151 ms, the meaningless figure Chrome predicts for a window that is not in front (Run 11).

Against the same tailnet check with a 60 Hz screen: 19 ms to presented in one run earlier the same day, after the
switch to 120 Hz; 33.2 ms to presented and 56.6 ms to on screen in Run 12 (60 Hz output, x264). The move-to-presented
gain from the faster screen is consistent with Chrome handing a frame over at its next display refresh, which
comes every 6.9 ms at 144 Hz instead of every 16.7 ms. "On screen" is still Chrome's own estimate.

## Run 13: 120 Hz output with the GPU encoder (proxmini, Hyprland), 30 Nov 2026

Run 9 left 240 Hz off because x264 doubled the CPU. This run tries 120 Hz, and the GPU encoder (`vah264enc`), where
extra frames should be cheap. Hyprland's headless output and the portal's frame cap (`max_fps` in `xdph.conf`) were
set to 60 or 120 together, alternated twice. Host-only tools, signed in to a sender on 127.0.0.1 with
`--insecure-http`: `motion_bench.py` (new: moves the pointer in a circle 250 times a second over the stream's own
connection and reads CPU from `/proc`, GPU from `gpu_busy_percent`) and `host_probe.py` (inject a move to the first
captured frame that shows it; x264 only, since GPU frames cannot be read in system memory).

Wait for the compositor's next frame, inject to captured (2 x 50 moves each):

| Output | Median | Average | 95th percentile | Within 5 ms |
|---|---|---|---|---|
| 60 Hz | 7.2 to 10.4 ms | 8.3 to 9.3 ms | 16.2 to 16.5 ms | 11 to 16 of 50 |
| 120 Hz | 2.7 to 2.9 ms | 3.7 to 4.4 ms | 7.9 to 8.0 ms | 31 to 41 of 50 |

Pointer moving all the time, 15 seconds per run:

| Output, encoder | Frames sent | Capture to sent, average | Hyprland CPU | Sender CPU | GPU busy |
|---|---|---|---|---|---|
| 60 Hz, GPU | 60 fps | 7.5 ms | 3 to 4% | 5% | 6% |
| 120 Hz, GPU | 120 fps | 3.8 to 3.9 ms | 5% | 8% | 10% |
| 60 Hz, x264 | 60 fps | 3.7 to 3.9 ms | 9% | 75 to 81% | 4% |
| 120 Hz, x264 | 84 to 85 fps | 3.8 to 4.0 ms | 14 to 15% | 107 to 114% | 7% |

CPU is a share of one core. Findings:

- At 120 Hz the wait for the next frame halves, and the slowest 5% drop from 16.5 ms to 8 ms. The 17 ms tail Run 9
  saw at 240 Hz does not appear at 120 Hz.
- The GPU encoder sends all 120 frames for 3 more points of one core. x264 cannot keep up at 120 Hz (about 85 fps,
  more than a whole core).
- The GPU encoder's capture to sent is 7.5 ms at 60 Hz and 3.9 ms at 120 Hz, the same both rounds. Not
  investigated; my guess is that the GPU clocks down when lightly loaded.
- Together, the host's part of a pointer move with the GPU encoder goes from about 17 ms on average (9 waiting plus
  7.5 encoding) to about 8 ms (4 plus 3.9).
- Not measured here: in Chrome. This PC's monitor runs at 60 Hz, so it still shows at most 60 frames a second;
  the gain there is that each frame it shows is newer. Viewers on a 120 Hz or faster screen also see every frame.

## Run 12: over the tailnet (proxmini, Hyprland), 30 Nov 2026

The sender served on `https://heliostat-gpu.example.ts.net:8082/` with a Let's Encrypt certificate from
`tailscale cert`, listening only on 127.0.0.1 inside the container, Tailscale in userspace mode. This PC reaches the
container directly over the LAN through Tailscale (ping 2 ms).

- Certificate: accepted by Windows' own checks (curl, no overrides) and by a test Chrome with no certificate flags.
- Sign-in rules: 13 of 13 passed against the real certificate chain (`auth_test.py`, run inside the container
  through the tailnet name).
- The LAN address no longer answers.

One run in a fresh test Chrome, signed in with a session from the test password:

| Measure | Value |
|---|---|
| Round trip over the stream socket, median (p95) | 1.3 ms (2.1) |
| Host capture to sent | 3.91 to 3.97 ms |
| Receive to present | 0.48 to 0.50 ms |
| Move to presented, median (p95) | 33.2 ms (41.0) |
| Move to on screen, median (p95) | 56.6 ms (68.2) |
| Frame rate | 56.4 to 56.6 fps |

Same as through the SSH forward (Runs 9 to 11): Tailscale adds nothing measurable on this LAN. The move-to-presented
figure matches the fresh-profile first run seen in Runs 10 and 11, not the 17 to 22 ms of the everyday Chrome.

## Run 11: HTTPS and sign-in (proxmini, Hyprland), 30 Nov 2026

The sender now serves HTTPS (a self-signed certificate made on first start, or one given with `--cert`/`--key`)
and needs a password sign-in; see `CLAUDE.md`. `trial/auth_test.py` checks the rules: 13 of 13 passed (no page,
script or socket without signing in, wrong passwords refused and limited, cookie HttpOnly/Secure/SameSite=Strict,
security headers present, socket refused from another site's page, video streams after signing in, signing out
ends the session).

Delay, HTTPS against plain HTTP (`--insecure-http`), alternated twice in a separate test Chrome that signed in with
the generated test password (`tools/browser-check.mjs`), both through the SSH forward to `localhost`:

| Run | Round trip, median (p95) | Receive to present | Host capture to sent | Move to presented, median (p95) |
|---|---|---|---|---|
| HTTPS 1 | 1.3 ms (1.9) | 0.48 to 0.77 ms | 3.84 to 3.89 ms | 34.1 ms (44.4) |
| HTTP 1 | 1.4 ms (1.8) | 0.36 to 0.41 ms | 3.62 to 3.79 ms | 17.3 ms (30.6) |
| HTTPS 2 | 1.8 ms (4.4) | 0.54 to 0.55 ms | 3.54 to 3.65 ms | 17.4 ms (30.1) |
| HTTP 2 | 1.4 ms (2.3) | 0.52 to 0.55 ms | 3.57 to 3.61 ms | 19.2 ms (29.4) |

HTTPS adds no delay beyond the noise. The one high reading (34 ms, the first run) matches the first-run effect in
a fresh Chrome profile seen in Run 10.

The "on screen" figures from these runs are left out: they ranged from 36 to 335 ms because this script did not
bring the test window to the front, and Chrome's predicted display time is meaningless for a window behind others.

## Run 10: Chrome's step from presented to on screen (this PC), 30 Nov 2026

The page measures this step as `expectedDisplayTime - presentationTime` from `requestVideoFrameCallback`. It is
Chrome's own estimate, not a physical measurement. In Runs 4 to 7 it was 8 to 9 ms; in Runs 8 and 9, 16 to 25 ms.

Six page loads, 7 seconds each, alternating three variants of the page:

| Load | Page | Presented to on screen, average |
|---|---|---|
| 1 | input on, `pointermove` | 16.38 ms |
| 2 | input on, `pointerrawupdate` | 16.48 ms |
| 3 | input off | 16.62 ms |
| 4 | input on, `pointermove` | 24.84 ms |
| 5 | input on, `pointerrawupdate` | 24.64 ms |
| 6 | input off | 24.72 ms |

The page makes no difference. The value sits near half a frame, one frame or one and a half frames at 60 Hz
(about 8, 16.5 or 25 ms) and moves between them over time by itself, here between loads 3 and 4. An earlier single
comparison that seemed to show `pointerrawupdate` adding 8 ms was this drift, not the listener. Hiding the page's
overlays did not change it either (Run 8).

My first guess was that Windows' desktop compositor adds the step in a window and fullscreen removes it. Tested with
`tools/fullscreen-test.mjs`: a separate Chrome with a throwaway profile on this PC, driven through the DevTools
protocol, whose clicks Chrome accepts as a real gesture, so fullscreen works. Same page, stream, GPU and monitor.

| Sample | Mode | Presented to on screen, average (p95) | Frame rate |
|---|---|---|---|
| 1 | windowed 1141x953 | 25.01 ms (32.6) | 56.6 fps |
| 2 | windowed | 16.29 ms (23.5) | 56.4 fps |
| 3 | fullscreen 2560x1440 | 16.61 ms (23.9) | 56.4 fps |
| 4 | fullscreen | 16.24 ms (23.8) | 56.4 fps |
| 5 | windowed again | 16.49 ms (23.7) | 56.4 fps |

| Input test, 25 moves | Move to presented, median (p95) | Move to on screen, median (p95) | Host part, median |
|---|---|---|---|
| windowed | 33.9 ms (40.5) | 49.7 ms (60.9) | 11.7 ms |
| fullscreen | 33.8 ms (39.0) | 49.4 ms (60.0) | 10.7 ms |

Fullscreen makes no difference. The step stays at about one 60 Hz frame (16.5 ms), sometimes one and a half. Since
`expectedDisplayTime` is Chrome's own prediction and lands on whole and half frames, it most likely reflects Chrome's
frame scheduling rather than a measured time on the glass. A true figure for this step needs a physical measurement
(a camera or light sensor on the screen), which we do not have. Practical reading: on the client, expect about one
display frame after the frame is presented; a higher refresh rate monitor shortens it.

Open question: in this fresh Chrome, move to presented was about 34 ms, against 18 to 22 ms in the everyday Chrome
(Run 9) with the same stream and host time. Not investigated; possibly settings or field trials that differ in a new
profile.

## Run 9: where the host time goes, and a faster Hyprland output (proxmini), 30 Nov 2026

New measurement on the host: `sender_ws.py` now times each probe move itself, from injecting it to the first
captured frame that shows the cursor at the target (x264 path only, where frames are readable in system memory).
`trial/host_probe.py` runs that test without a browser. The page also gained a round-trip test over the stream's
own socket (`window.heliostat.measureRoundTrip()`).

Findings, all with x264 on the CPU:

- Handling an input message on the host takes 0.04 ms. A small message's round trip over the stream socket is
  1.3 ms through the SSH forward and 1.5 ms through a plain TCP relay, so the forward is not adding delay.
- From injecting a move to a captured frame showing it, at 60 Hz: median 9.9 to 10.0 ms, average 8.8 to 9.9 ms,
  95th percentile 16.2 to 16.5 ms (host-only, two rounds of 50). That is the wait for Hyprland's next frame. Capture
  to sent adds about 3.5 ms, so the host's share of a move is about 13 to 14 ms on average.
- That corrects Run 8: its "about 35 ms on the host" was worked out by subtraction and was wrong. After a container
  restart the browser test gave a median of 18 to 22 ms from move to frame presented, and 41 to 47 ms to on screen,
  over six runs, both through the SSH forward and through the relay. The earlier 36 to 41 ms runs did not repeat;
  the cause was not found.

Hyprland's output at 240 Hz with the portal capped at 240 fps, against the 60 Hz default (host-only, alternated):

| Setting | Runs | Median | Average | 95th percentile | Within 5 ms |
|---|---|---|---|---|---|
| 60 Hz, cap 60 (default) | 2 x 50 | 9.9 to 10.0 ms | 8.8 to 9.9 ms | 16.2 to 16.5 ms | 9 to 14 of 50 |
| 240 Hz, cap 240 | 2 x 50 | 2.7 to 2.8 ms | 6.4 to 7.1 ms | 17.1 to 17.2 ms | 33 to 35 of 50 |
| 240 Hz, no cap | 2 x 50 | 8.5 to 9.5 ms | 8.1 to 8.4 ms | 13.0 ms | 14 to 16 of 50 |

Later 240 Hz sessions were less good (medians 3.3 to 7.2 ms, and 12.3 to 12.6 ms in two browser runs), and the
slowest 5% stay at about 17 ms at any setting, which points to a 60 Hz rhythm left somewhere in the capture. In
Chrome at 240 Hz, one clean run gave a median of 18.1 ms to presented and 42.0 ms to on screen, within the range of
the 60 Hz runs above.

Cost, pointer moving continuously: 240 Hz captures about 111 frames a second instead of 60, and CPU doubles
(Hyprland 10% to 20% of a core, sender with x264 72% to 144%). An idle screen costs the same either way.

Decision: keep 60 Hz as the default for now. 240 Hz saves about 2 ms on average and sometimes 7 ms at the median,
not reliably, for twice the CPU while the pointer moves. Worth revisiting with the GPU encoder, where extra frames
cost little CPU, and once the remaining 60 Hz rhythm is found.

## Run 8: input-to-display delay (proxmini, Hyprland), 30 Nov 2026

First measurement of the whole loop: from the page sending a mouse move to the moved cursor reaching the screen.

How it is measured (`trial/input.js`, button "Measure input delay", or `window.heliostat.measureInputDelay(40)`):
the page moves the host pointer to an empty spot A, waits 300 to 400 ms (random, so the start falls at a random
point in the 60 Hz frame cycle), sends a move to empty spot B, and on every frame the video element is about to
show reads a 24x24 patch at B. The first frame where the patch turns bright holds the cursor. All times are taken
in the page, so no clock sync is needed.
- input to presented: send to the browser handing that frame to the compositor (`presentationTime`)
- input to display: send to the time the browser expects that frame on screen (`expectedDisplayTime`)

The path: browser event, WebSocket through the SSH forward, `sender_ws.py` injecting with Hyprland's virtual pointer
(`trial/wayland_input.py`), Hyprland drawing the cursor into its next frame, the portal capture, x264 on the CPU,
WebSocket back, WebCodecs decode, display. Same setup as Run 7 otherwise.

Two runs of 40 moves each, none missed:

| | Run 8a | Run 8b |
|---|---|---|
| Input to presented: min / median / p95 / max | 12.2 / 41.4 / 60.9 / 68.2 ms | 12.4 / 41.9 / 57.2 / 61.5 ms |
| Input to display: min / median / p95 / max | 27.6 / 64.9 / 81.8 / 90.7 ms | 31.5 / 64.3 / 81.4 / 81.8 ms |
| Ordinary frames during the run: receive to display, average | 23.5 ms | 22.9 ms |
| Host capture to sent, average | 3.5 ms | not read |

Where the time goes, median input to display of about 64 ms:
- About 35 ms on the host before a frame leaves capture: input injection, Hyprland drawing the cursor into its next
  frame (up to one 16.7 ms frame), and the portal handing that frame on (probably another frame). Worked out by
  subtraction (41 ms to presented, less about 4 ms host encode and send, 1 ms decode, 1 to 2 ms network); not
  measured stage by stage yet.
- About 22 to 23 ms in this PC's Chrome between a frame being presented and reaching the screen. In Runs 4 to 7 the
  same step took 8 to 9 ms. The display runs at 60 Hz, and hiding the page's overlays changed nothing. The cause is
  on the client PC and not found yet; it adds about 14 ms that earlier runs did not have.

A first version of the test read pixels from each decoded frame. That held frames back and pushed ordinary frames to
146 ms at the 95th percentile, so it measured itself. The current version reads from the video element instead.

## Run 7: Hyprland through the desktop portal (proxmini), 29 Nov 2026

The trial now captures through the desktop portal instead of GNOME's own interface (`trial/portal_capture.py`,
`sender_ws.py --capture portal`, now the default). The desktop is Hyprland 0.55.2 running headless on the render device
with the patched aquamarine (`patches/aquamarine-headless-render-node.patch`), 1920x1080 at 60 Hz, same container,
GPU, clock terminal and Chrome as Run 6. Frames come through `xdg-desktop-portal-hyprland` 1.4.1.

Host only (`trial/bench_cpu.sh`, 16 second runs):

| Encoder | Runs | Capture to sent, average | 95th percentile | Convert | Encode | Frame rate | Bitrate | CPU: sender |
|---|---|---|---|---|---|---|---|---|
| x264 (CPU) | 2 | 3.60 to 4.28 ms | 4.0 to 4.8 ms | 1.5 to 1.7 ms | 1.8 to 2.3 ms | 56 to 57 fps | 0.7 Mbit/s | 72 to 80% |
| VA-API (GPU) | 2 | 7.39 to 7.40 ms | 7.5 ms | 0.07 ms | 7.15 ms | 58 fps | 7.7 Mbit/s | 4% |

In Chrome, three 5 second windows each (the first CPU window had one start-up reading of -330 ms for receive to
display, a mismatched frame, and is left out):

| Encoder | Host: capture to sent | Chrome: receive to present | Chrome: receive to display | Frame rate shown |
|---|---|---|---|---|
| x264 (CPU) | 4.1 to 4.4 ms | 0.63 to 0.70 ms | 9.3 to 11.0 ms (p95 11.4 to 14.2) | 56 fps |
| VA-API (GPU) | 7.4 ms | 0.52 to 0.53 ms | 9.1 to 10.7 ms (p95 11.4 to 14.1) | 58 fps |

No dropped frames and no decoder errors.

Compared with GNOME (Run 6): the host and Chrome numbers are the same within the noise, so moving to Hyprland costs
nothing. Two differences: the CPU path now holds 56 fps where GNOME gave 37 to 42, and x264's bitrate is lower (0.7
against 2.7 Mbit/s), most likely because Hyprland's screen here is only the terminal with no wallpaper or panel. The
GPU encoder still fills its constant 7.7 Mbit/s.

Totals from capture to on screen, excluding network: about 14 to 15 ms with x264, about 17 to 18 ms with the GPU.

## Run 6: real hardware with a GPU (proxmini), 29 Nov 2026

The same sender and page, on a machine with a GPU instead of the GPU-less VM.

Setup:

- Host: container `heliostat-gpu` (ID 480) on proxmini. AMD Ryzen 7 255 (8 of 16 threads given to the container),
  8 GB RAM, Radeon 780M integrated GPU shared into the container through its render device.
- Desktop: GNOME Shell 48 with no monitor, 1920x1080 at 60 Hz, drawing on the GPU. Same clock terminal.
- Encoders: x264 on the CPU (`superfast`, `zerolatency`, as before) and the GPU's H.264 encoder through VA-API
  (`vapostproc` then `vah264enc`, constant bitrate 8 Mbit/s, no B-frames, one reference frame, fastest setting).
  Mesa 25.0.7, GStreamer 1.26.2.
- Client: Chrome 157 on the Windows PC over the LAN, through an SSH port forward to `localhost` (WebCodecs needs a
  secure page).

Host only (`trial/bench_cpu.sh`, 16 second runs, CPU sampled over 5 seconds in each run; 100% is one core):

| Encoder | Runs | Capture to sent, average | 95th percentile | Convert | Encode | Frame rate | Bitrate | CPU: sender, GNOME |
|---|---|---|---|---|---|---|---|---|
| x264 (CPU) | 2 | 4.02 to 4.04 ms | 4.6 ms | 1.5 ms | 2.3 ms | 42 fps | 2.6 to 2.7 Mbit/s | 61 to 64%, 10% |
| VA-API (GPU) | 2 | 6.2 to 7.4 ms | 6.4 to 7.5 ms | 0.1 ms | 5.9 to 7.2 ms | 56 to 58 fps | 7.5 to 7.7 Mbit/s | 4 to 8%, 2 to 3% |
| VA-API, 4 slices | 1 | 8.46 ms | 9.9 ms | 0.1 ms | 8.2 ms | 56 fps | 7.5 Mbit/s | 4%, 3% |

In Chrome, three 5 second windows each:

| Encoder | Host: capture to sent | Chrome: receive to present | Chrome: receive to display | Frame rate shown |
|---|---|---|---|---|
| x264 (CPU) | 3.8 to 4.1 ms | 0.65 to 0.74 ms | 10.7 to 11.0 ms (p95 14.2) | 37 to 42 fps |
| VA-API (GPU) | 7.4 to 7.5 ms | 0.59 to 0.61 ms | 7.5 to 7.7 ms (p95 10.4) | 58 fps |

No dropped frames and no decoder errors in either.

What it shows:

- On real hardware our pipeline is as fast as Selkies: about 15 ms from capture to on screen either way, against 14
  to 15 ms for Selkies in the VM. The VM's 11 to 15 ms host time (Runs 4 and 5) came from the VM, not the pipeline.
- The CPU encoder is about 3 ms quicker on the host; the GPU encoder uses about a tenth of the CPU and kept the full
  frame rate. Chrome's receive-to-display is shorter for the GPU run, most likely because frames arrive at 58 instead
  of about 40 per second, so each waits less for the next screen refresh. Total delay ends up about equal.
- Settings that made no difference on the GPU encoder: `target-usage` 4 against 7, and asking for VBR or CQP (the
  driver offers only CBR, so those requests are ignored). Capturing straight into GPU memory (`memory:DMABuf`) ran no
  faster. Four slices was slower.
- The GPU encoder fills its constant bitrate (7.5 Mbit/s for a mostly still screen, against 2.7 for x264). That is
  wasted bandwidth on an internet link; it needs a variable rate mode or frames skipped when nothing changed.
- On shutdown the GPU encoder logs "Failed to push one frame". It appears when the pipeline is stopped and has not
  affected a stream.

## Run 5: host pipeline settings, 29 Nov 2026

Host side only, measured with `trial/host_bench.py` (connects to `sender_ws.py` without a browser and averages the
host's own timings). Same VM, GNOME desktop and clock terminal as Run 4. Runs of 15 or 20 seconds.

Where the time goes in the current pipeline (two runs): about 0.6 to 1.0 ms from capture to the converter, 3.5 to
3.8 ms converting BGRA to I420, 6 to 7 ms encoding, under 0.2 ms handing the frame to the socket. While streaming,
GNOME's software drawing used about 2.2 of the 6 cores and the sender about 1.3; 35% of the CPU was idle.

| Variant | Runs | Capture to sent, average | Result |
|---|---|---|---|
| Current: `videoconvert n-threads=4`, I420, x264 `superfast` | 5 | 10.7 to 14.2 ms | before |
| `videoconvert n-threads=6` | 2 | 14.0 to 14.6 ms | no gain |
| `chroma-resampler=nearest` | 2 | 13.2 to 13.7 ms | no gain |
| `chroma-resampler=nearest dither=none` | 2 | 11.9 to 13.8 ms | no gain |
| NV12 instead of I420 | 2 | 13.7 to 14.2 ms | no gain |
| `videoconvert n-threads=1` | 2 | 18.6 to 22.0 ms | worse |
| x264 `ultrafast` | 2 | 10.6 to 12.0 ms | within noise |
| x264 `superfast threads=4` | 2 | 10.7 to 11.0 ms | within noise |
| x264 `ultrafast threads=4` | 2 | 10.1 to 10.3 ms | tested further below |

Interleaved before and after, four runs each, alternating to cancel drift:

| | Capture to sent, average | 95th percentile | Encode | Bitrate |
|---|---|---|---|---|
| Before: `superfast` | 11.96 ms (10.19 to 12.97) | 16.55 ms | 6.40 ms | 460 kbit/s |
| After: `ultrafast threads=4` | 11.41 ms (10.70 to 12.02) | 15.55 ms | 5.88 ms | 583 kbit/s |

0.5 ms with overlapping ranges, for 27% more bitrate. Not adopted. The defaults stay as they were.

Why Selkies is faster here (from its source, `crates/pixelflux/src/encoders/software.rs`): it already uses
`ultrafast` and `zerolatency`, so presets are not the difference. It passes the compositor's damage to x264 as
per-block "unchanged" hints, so x264 skips those blocks without analysing them, and it converts colour with a SIMD
library it measured as faster than libyuv. GStreamer's `x264enc` exposes neither.

## Run 3: Selkies in Chrome, 29 Nov 2026

Selkies at commit `bb123cfc` (pre-release build of that day, checksum verified), run unmodified in the same VM.

Setup:

- Desktop: Selkies' own headless Wayland compositor (software rendering), 1920x1080, with the same clock terminal
  maximized. Selkies' mode for capturing an existing GNOME session (`--wayland-host-display`) was tried first and
  delivered no frames: it never contacted GNOME's portal. That mode is three weeks old.
- Encoder: x264, H.264 4:2:0 on the CPU, 60 fps target.
- Transport: Selkies' default, a WebSocket carrying encoded frames, decoded in Chrome with WebCodecs and shown through
  a `<video>` element fed by `MediaStreamTrackGenerator`.
- Chrome 157 reached it through an SSH port forward (`localhost:8081`), because Selkies needs a secure page and
  `localhost` counts as one. The forward adds a TCP hop on the same PC.
- Measured by Selkies' own stats panel (host stages, decode, arrival to presentation) plus our own frame callback on
  its `<video>` element (presentation to expected display), sampled over about 30 seconds.

| Measure | Range across samples |
|---|---|
| Frame rate shown in Chrome | 50.8 to 51.8 fps |
| Bitrate | 0.23 to 0.28 Mbit/s |
| Host: encode | 2.5 to 2.9 ms |
| Host: capture to sent | 2.8 to 3.2 ms |
| Chrome: decode | 0.65 to 1.0 ms |
| Chrome: arrival to presentation | 1.0 to 2.5 ms |
| Chrome: presentation to expected display, average | 9.3 to 9.4 ms |
| Chrome: presentation to expected display, 95th percentile | 12.2 to 12.5 ms |
| Network round trip (through the forward) | 1.3 to 2.1 ms |
| Lost frames | 0 |

## Comparison: our trial against Selkies

Same VM, same Chrome, same codec and encoder, CPU only. The desktops differ (GNOME against Selkies' own compositor),
so the host column compares setups, not just code.

| Stage | Our trial (WebRTC) | Selkies (WebSocket + WebCodecs) |
|---|---|---|
| Host: capture to packet sent | 10.7 to 12.2 ms | 2.8 to 3.2 ms |
| Chrome: arrival to presentation | 17.3 to 18.2 ms | 1.0 to 2.5 ms |
| Chrome: presentation to display | about 13 ms | about 9.4 ms |
| Chrome: arrival to display | 30.3 to 33.3 ms | about 11 to 12 ms |
| Host plus Chrome, excluding network | about 42 to 45 ms | about 14 to 15 ms |

What it shows:

- The biggest difference is in Chrome between a frame arriving and being handed to the screen: about 17 ms with
  WebRTC, 1 to 2.5 ms with WebCodecs. WebRTC's jitter buffer (6 to 9 ms) and its own rendering queue account for it.
  Turning the jitter buffer target to 0 did not remove it (Run 2).
- On the host, Selkies sends a frame about 9 ms sooner. Our pipeline spent 4 to 6 ms in colour conversion alone, and
  Selkies' encoder only works on what changed.
- Caveat: a WebSocket runs over TCP. On a link with packet loss, a lost packet holds up every frame behind it, which
  WebRTC avoids. These runs had no loss.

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

## What runs 1 and 2 say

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

## Gaming baseline, 3 Dec 2026 (container 9804)

The "before" for the gaming work: today's `trial/` (commit `3eab8511`), measured end to end so later changes and a
future Wolf measurement have something to compare with. Its input-to-display figures come from the input test as it
was then, which read the probe spot on the page's main thread and added about 5 ms to its own results (next
section, "Showing frames"). In that section's runs the fixed test read about 5 ms lower for the same stream; a
quick check on 9801 after the merge (two runs each of the old and the merged code, alternated, WebSocket) found
no difference: input to presented, median 12.9 and 13.6 ms old, 14.0 and 13.5 ms merged. Chrome's display
estimate swung from 21 to 152 ms between runs of either, so only the presented figures compare.

Setup. Container 9804 `heliostat-test-4`, Hyprland 0.55.2 with the patched aquamarine, Radeon 780M, 4 cores. Sender:
`sender_ws.py --encoder va --codec hevc --bitrate 16000`, HTTPS with a self-signed certificate, datagrams on (every
run's `transport` was `datagram`), local cursor off (the cursor is in the video), resize off (stock pipewiresrc 1.4.2,
so a fixed 1920x1080), sound on. Viewer: a test Chrome on the Windows PC (RX 5700 XT, 2560x1440 at 144 Hz; Chrome's
own frame clock measured 143 to 144 Hz) over the LAN, started with `startChrome`, `--webtransport-developer-mode` and
the certificate's SPKI hash. The viewer reached the container directly, not through the SSH forward: that carries no
UDP, so it would have forced the WebSocket. Every number is three runs of 20 s (frames) or 40 moves (input); the
first column group is 120 Hz, the second 60 Hz. Hyprland's output and the portal's `max_fps` were both set to the
rate (the container was already at 120 Hz; the 60 Hz case is `hyprctl keyword monitor ...@60` and `max_fps = 60`,
portal restarted, sender restarted). Containers 9801 to 9803 and 9806 and 480 were running other work at the same
time and share this GPU, so the host-side times may be a little high; nothing was run on 9804 besides this.

Two scenes on the desktop: the terminal clock (the container's usual test screen: a full-screen foot window with a
clock that redraws every 16 ms plus the time `date` takes, so the screen changes about 57 times a second) and
`tools/pan-page.html` in full-screen Firefox (a photo-like picture panning at 60 fps, Firefox on 120 Hz).
Input-to-display was measured on the clock scene only: the test looks for a bright patch under the pointer, and the
film would make it find the picture instead.

Numbers are per run (r1 / r2 / r3). "Shown" is frames the video element presented per second; "late" counts gaps
over 34 ms (four 120 Hz frames) between two presented frames in the 20 s; "browser dropped" is
`getVideoPlaybackQuality().droppedVideoFrames`; "given up" is frames the page gave up on; "r2d" is the page's
receive-to-display for ordinary frames (median and p95 of its 5 s windows, median of the 20 s; the maximum is the
worst single frame); "capture to sent" is the host's `sent` stage: from the capture's timestamp to the frame leaving
for the socket; "video sent" is after the filler is stripped; "wire" is eth0's transmit rate (everything on the
interface: video, sound with its copies, headers, SSH).

| | 120 Hz clock | 120 Hz film | 60 Hz clock | 60 Hz film |
|---|---|---|---|---|
| Input to display, median (ms) | 19.1 / 22.0 / 24.4 | | 38.2 / 35.3 / 35.3 | |
| Input to display, p95 (ms) | 27.4 / 32.7 / 33.8 | | 47.0 / 46.2 / 44.4 | |
| Missed (of 40) | 0 / 0 / 0 | | 0 / 0 / 0 | |
| Frames shown per second | 56.1 / 56.6 / 56.8 | 94.3 / 66.4 / 86.0 | 55.8 / 55.8 / 56.3 | 56.0 / 60.3 / 60.4 |
| Host captured per second | 56.1 / 56.3 / 56.4 | 99.3 / 66.3 / 85.8 | 55.9 / 55.5 / 55.7 | 60 / 60 / 60 |
| Late gaps (>34 ms), per 20 s | 6 / 0 / 1 | 8 / 4 / 1 | 2 / 2 / 2 | 31 / 3 / 4 |
| Longest gap between shown frames (ms) | 160 / 28 / 35 | 56 / 49 / 35 | 201 / 35 / 35 | 611 / 70 / 42 |
| Browser dropped / frames given up | 0 / 0 | 55, 1, 1 / 0 | 0 / 0 | 0, 1, 0 / 0 |
| Receive to display r2d, median (ms) | 7.2 / 6.9 / 7.0 | 9.8 / 9.7 / 9.2 | 7.1 / 7.1 / 7.0 | 7.3 / 7.2 / 7.2 |
| r2d p95 (ms) | 10.2 / 10.1 / 10.1 | 23.0 / 12.7 / 11.9 | 10.3 / 10.2 / 10.2 | 10.2 / 10.1 / 10.2 |
| r2d worst frame (ms) | 18.0 / 14.6 / 10.8 | 50.4 / 42.8 / 24.3 | 11.1 / 13.9 / 11.0 | 15.6 / 11.8 / 12.9 |
| Decode, average (ms) | 0.52 / 0.45 / 0.44 | 2.09 / 0.60 / 0.49 | 0.53 / 0.49 / 0.49 | 0.58 / 0.51 / 0.54 |
| Video sent (kbit/s) | 295 / 268 / 325 | 9713 / 9615 / 9834 | 468 / 466 / 497 | 11120 / 11421 / 11159 |
| Wire, eth0 (kbit/s) | 930 / 919 / 977 | 13206 / 13399 / 13318 | 1130 / 1136 / 1159 | 14922 / 14960 / 14927 |
| Capture to sent, average (ms) | 4.06 / 4.03 / 3.83 | 3.75 / 4.32 / 4.12 | 3.90 / 3.87 / 3.77 | 4.28 / 4.53 / 4.17 |
| Capture to sent, p95 / worst (ms) | 5.4 / 8.5, 5.4 / 8.6, 4.6 / 7.0 | 4.2 / 8.2, 5.7 / 8.9, 5.1 / 8.6 | 5.3 / 8.3, 5.0 / 8.6, 4.9 / 7.6 | 5.8 / 8.5, 6.4 / 9.7, 5.5 / 8.5 |
| Host only, move to captured frame (x264 sender), median / p95 (ms) | 9.1 / 15.5, 8.9 / 16.9, 7.9 / 15.6 | | 11.1 / 16.9, 9.8 / 16.1, 10.5 / 17.9 | |

Input to presented (the browser handing the frame to the compositor), median / p95 in ms: 120 Hz 12.6 / 21.2,
12.8 / 25.4, 11.4 / 20.8; 60 Hz 23.7 / 34.9, 21.5 / 31.2, 20.9 / 29.5.

Where the time goes (120 Hz, clock scene, about 22 ms input to display):
- Host: about 8 to 9 ms from the move to a captured frame (median; up to 16 ms in the worst runs: the move waits for
  the next 8.3 ms desktop frame and sometimes the one after), then about 4 ms from the capture to the socket (0.6
  conversion, 3.3 to 3.9 encoding on the 780M). That is the whole host: about 13 ms.
- Network on the LAN: about 1 to 2 ms (the QUIC round trip read 1 to 2 ms).
- Viewer: decode 0.5 ms, then about 7 ms from receiving to expected display. That is nearly one frame of the PC's
  144 Hz screen (6.9 ms): the frame waits for the next vsync. Presented-to-display is 6 to 7 ms of the 7.
- At 60 Hz the same chain takes 35 ms, 13 ms more. The x264 probe moves only 1 to 2 ms (8.9 to 11 ms median), so the
  rest sits where that probe cannot see it (the VA path, or the page's input and 60 Hz frame timing); not explained
  here. The 120 Hz output is worth about 13 ms of input delay.

Notes and oddities:
- The film scene is not a steady 60: with the output at 120 Hz the capture delivered 66 to 99 frames a second in
  three runs one after another (Firefox at 120 Hz repeats frames Hyprland redraws), so its frame rate, bitrate and
  late-gap counts differ from run to run. At 60 Hz the capture was exactly 60 each run. Treat the film rows as ranges.
- Film at 120 Hz run 1: 55 frames dropped by the browser's video element and decode at 2.1 ms on average (0.5 to 0.6
  in the other runs): the first run after switching scenes, and the only one with such a stall; not repeated. At 60 Hz
  film run 1 had one 611 ms gap in the picture (31 late gaps), also the first run of that scene.
- The clock scene shows 17 to 22 gaps a second over 25 ms. That is the clock's own timing (its loop's `date` call
  makes the frames uneven) on a 144 Hz display, not the stream; the 34 ms count above is the one to use.
- HEVC video on the film is held near the 16 Mbit/s target before stripping (15 to 16 Mbit/s encoded) and 9.6 to
  11.4 Mbit/s after the filler is taken out; the wire figure of 13 to 15 Mbit/s adds sound and headers. On the clock
  nearly everything the encoder makes is filler, so the wire sits at about 1 Mbit/s, most of it sound and packet
  overhead around 0.3 Mbit/s of picture.
- `host_probe.py` needs frames in system memory, so it ran against a second sender on x264 (plain HTTP on
  127.0.0.1); the VA sender cannot give the host-only move-to-captured number. The page's own `hostInjectToCapture`
  is empty on the VA sender for the same reason.
- Wolf has not been measured; these are the Heliostat figures it has to beat.

## Showing frames: video, canvas or worker (proxmini 9803, Hyprland 0.55.2, test Chrome on this PC), 3 Dec 2026

The question: Moonlight takes about 2 ms from receiving a frame to showing it, and Chrome's own figure for our page
was 8 ms or more. Is the `<video>` fed by a track generator the slow part, and would drawing on a canvas be faster?

Setup: container 9803 (4 cores, 120 Hz headless output, the foot clock at about 57 frames a second), its own sender
from this branch (`--encoder va --codec hevc --bitrate 16000 --resize off`, HTTPS self-signed, datagrams). Test
Chrome 158 on this PC over the LAN, 1920x1080 picture shown pixel for pixel, display 2560x1440 at 144 Hz (6.9 ms a
refresh), HEVC decoded in hardware (RX 5700 XT). Other agents' containers were using the same GPU. Page options
(`trial/render.js`): `?render=video` (the default), `?render=canvas` (each decoded frame drawn on a 2D canvas with
`desynchronized: true` in the decoder's callback), `?render=worker` (decoder and canvas in a worker), and
`&desync=0`. `tools/render-test.mjs` alternates them in one Chrome, 3 rounds, 25 moves of "Measure input delay" per
run plus two 5 s windows of ordinary frames.

How the screen side is timed: a second window of the same Chrome captures the viewer window through Windows' window
capture (144 captures a second) and finds the first captured picture with the cursor at the probe spot.
`tools/render-calibrate.mjs` shows what that time is: on an idle page a change made through any of the paths, the
plain canvas included, is captured 0.2 to 0.6 ms after the script made it, with no spread over the refresh. So the
capture time is when Chrome hands the window's new picture to Windows ("hand-over" below), not when it reaches the
glass. Windows' composition and the monitor's scan-out come after it, the same for every mode, and are not measured.

### The input-delay test was measuring itself

The test read the probe spot back from the `<video>` on the page's main thread for every frame during a move. That
read-back costs 7 to 9 ms here (`drawImage` plus `getImageData`; `createImageBitmap` 3 ms, `VideoFrame.copyTo` 7 ms,
all of it blocking although the last two return promises). A frame arriving meanwhile waits: the first set of runs
showed input to the frame's arrival 4 ms longer in video mode than in the canvas modes, which the host cannot cause.
Now each decoded frame is cloned to a worker (`trial/probe-worker.js`) that reads the spot, and the result is matched
to the presented frame by timestamp (`trial/input.js`). Before and after, same path (`?render=video`), medians of each
run:

| Input test | Before (main-thread read-back), 6 runs | After (read in a worker), 3 runs |
|---|---|---|
| Input to frame arrived | 17.0, 19.1, 16.2, 13.6, 15.9, 18.1 ms | 12.1, 14.1, 11.7 ms |
| Input to presented, median | 18.5, 20.6, 19.8, 15.0, 19.4, 20.2 ms | 13.3, 16.5, 13.7 ms |
| Input to presented, p95 | 28.6, 26.9, 35.9, 29.4, 36.7, 26.6 ms | 19.6, 36.2, 27.5 ms |
| Input to display (Chrome's estimate), median | 26.0, 32.3, 26.2, 23.5, 31.3, 28.7 ms | 23.9, 29.0, 24.6 ms |
| Input to display, p95 | 36.3, 42.1, 45.3, 36.8, 51.3, 39.1 ms | 28.1, 50.9, 36.3 ms |

About 5 ms of every earlier "input to presented" figure in this file was the test, not the stream. The same
read-back with a canvas also held the canvas's own hand-over back by about 5 ms (first set: canvas 6.1 ms against
video 1.0 ms), which made the canvas look worse than it is.

### The modes compared (test read-back in a worker)

Three rounds, alternating, 25 moves each. "Arrived to hand-over" is the client's whole share before Windows: last
packet in, decode, wait for Chrome's frame, drawing.

| | `video` (default) | `canvas` | `worker` | `canvas&desync=0` |
|---|---|---|---|---|
| Arrived to hand-over, median of 75 moves | 1.6 ms | 1.9 ms | 2.9 ms | 5.7 ms |
| Arrived to hand-over, run medians | 1.3, 3.5, 1.1 | 2.1, 1.7, 1.8 | 2.9, 2.1, 3.7 | 5.7, 5.4, 6.6 |
| Arrived to hand-over, run p95 | 13.4, 22.8, 14.5 | 14.1, 13.5, 19.0 | 17.0, 12.5, 13.5 | 12.5, 15.1, 9.2 |
| Input to hand-over, run medians | 15.2, 18.3, 16.3 | 16.2, 15.7, 14.3 | 16.4, 17.0, 20.5 | 20.5, 19.5, 19.6 |
| Input to presented, run medians (p95) | 13.3, 16.5, 13.7 (19.6, 36.2, 27.5) | 15.1, 15.2, 13.2 (25.5, 24.0, 28.0) | 15.7, 15.9, 14.6 (24.2, 31.8, 21.2) | 14.6, 13.8, 15.3 (25.7, 28.1, 22.9) |
| Input to display, run medians (p95) | 23.9, 29.0, 24.6 (28.1, 50.9, 36.3) | 26.5, 25.6, 23.7 (36.1, 37.4, 37.2) | 26.4, 26.4, 25.7 (33.7, 40.0, 32.4) | 26.5, 25.2, 25.0 (34.7, 37.7, 34.3) |
| Ordinary frames: receive to present, average | 0.52 to 0.59 ms | 0.72 to 0.81 ms | 0.80 to 1.04 ms | 0.67 to 0.75 ms |
| Ordinary frames: receive to display, average | 10.7 to 10.9 ms | 10.9 to 11.3 ms | 10.8 to 11.4 ms | 10.9 to 11.1 ms |
| Frames shown a second | 56.2 to 56.4 | 55.0 to 56.6 | 55.9 to 56.3 | 55.9 to 56.4 |
| Frames dropped | 0 to 1 per 5 s (video element) | 0 | 0 | 0 |
| Page's main thread per frame | 0.085 to 0.123 ms | 0.29 to 0.33 ms | 0.069 to 0.090 ms | 0.28 to 0.32 ms |

For a canvas, "presented" is when the frame was drawn and "display" is `render.js`'s estimate (the refresh after
the next), so those two rows do not compare a canvas with the video; the hand-over rows do. Input-to-arrival differs
between runs by the host's frame timing, which is why the arrival-to-hand-over row is the one to read. A few moves in
every mode wait one or two refreshes longer (the p95 row). In two of the 300 moves the observer matched a capture
430 ms late (a missed detection); medians and p95 are not affected, which is why no averages are shown.

What this says:

- The `<video>` with a track generator is not the slow part. It hands a frame to Windows about 1.5 ms after its last
  packet, decode (0.5 ms) included. The desynchronized canvas is the same within the noise, decoding in a worker
  costs about a millisecond more (one more thread hop each way), and a canvas without `desynchronized` waits for the
  page's own rendering step, about 4 ms more.
- The 8 to 11 ms "receive to display" the meter shows is Chrome's estimate (`expectedDisplayTime`, which lands on
  whole and half refreshes, Run 10), not a measured delay. Everything after the hand-over (Windows composing at the
  next refresh, then scan-out) is still unmeasured and would need a camera or light sensor. Moonlight's 2 ms
  (decode plus "render including V-sync") also stops before Windows composes, so for the comparable stage the page
  is level with it.
- The main thread does almost nothing per frame in any mode (0.1 to 0.3 ms); the canvas modes cost a little more
  there because the draw is on it.

Chosen: the `<video>` stays the default. `?render=canvas` and `?render=worker` stay as options for comparing on
other systems (another GPU, Linux or macOS Chrome), where the compositor may treat them differently. The input-delay
test now reads its probe in a worker in every mode, so its figures from now on are about 5 ms lower than the earlier
ones for the same stream.

## Idle boost: a higher bitrate while the viewer only watches (proxmini 9801, Hyprland 0.55.2, test Chrome on this PC over the LAN), 4 Dec 2026

What: `trial/idle_boost.py`. After 5 s with no input from the viewer, with the picture moving and flow control
clear (at its ceiling, no queue, no cut, no skip, no loss for 5 s), the ceiling flow control may use goes from
`--bitrate` to `--boost-bitrate` (default twice `--bitrate`), in one step: one encoder restart. A flow control cut
ends the boost and the next try waits 60 s, doubling. The question was what ends it on input, since lowering a VA
encoder's bitrate is a restart with a key frame.

Setup: sender on 9801, HEVC, `--encoder va --bitrate 16000`, `--resize off`, datagrams over the LAN; Firefox full
screen on `tools/pan-page.html?band=1&grain=1` (the pan with grain that changes every frame, a black band where the
input test looks for the cursor). Four sender settings, each run twice, alternated (other agents' containers shared
the GPU). Each run: 8 probes of the page's input test, each the first input after 15 s with none
(`measureInputDelay(8, 15000)`), then 25 probes 0.35 s apart (input that goes on). Frames are those the page
received in the 500 ms after each probe.

| Setting | First input: input to display p50 / p95 | Largest frame within 500 ms, p50 / p95 | Probes followed by a frame over 200 KB | Sustained input: p50 / p95 | Sent while connected, p50 |
|---|---|---|---|---|---|
| no boost (`--no-idle-boost`) | 29.5 / 40.3 ms | 29 / 1013 KB | 3 of 16 | 22.7 / 36.8 ms | 10.6 Mbit/s |
| boost, ends on the first input (`--boost-drop input`) | 29.8 / 80.8 ms | 366 / 415 KB | 16 of 16 | 28.6 / 40.7 ms | 20.1 Mbit/s |
| boost, ends on sustained input (default) | 29.0 / 36.8 ms | 62 / 70 KB | 0 of 16 | 24.1 / 34.3 ms | 22.9 Mbit/s |
| fixed 32 Mbit/s, no boost (for comparison) | 25.2 / 29.5 ms | 61 / 745 KB | 1 of 16 | 25.4 / 37.5 ms | 23.6 Mbit/s |

(The 1013 KB and 745 KB frames are key frames that had nothing to do with input: the rate trim's own restarts.)

- Ending the boost on the first input put the restart's key frame (366 to 415 KB) right behind every first input,
  and the longest gap between frames after it reached 89 ms (p95) even on the LAN. On a 50 Mbit/s link that key
  frame alone is 60 to 70 ms on the wire.
- Ending it on input that goes on for 2 s (gaps under 1 s) leaves the first input with ordinary frames: 62 to
  70 KB, the boosted level's delta frames, against 29 KB without the boost. The restart comes 2 s into the input
  (381 to 529 KB, seen behind 3 of 50 sustained probes), when the user is already busy and gets the 16 Mbit/s
  stream from then on.
- On the LAN a higher bitrate costs no measurable delay: fixed 32 Mbit/s matched 16 Mbit/s (22.7 to 25.4 ms p50
  under sustained input). On a smaller link it does, through frame size: a boosted delta frame (about 65 KB)
  against 28 KB is 5 to 6 ms more on the wire at 50 Mbit/s for every frame, which is why the boost ends once
  input goes on rather than staying for good.

Picture quality, the same encoder settings on drawn clips (`trial/codec_bench.py`, new clip `film`: a photo-like
pan with grain that changes every frame, 60 fps, 8 s; `scroll`: a web page at 120 fps, 6 s), HEVC:

| Bitrate | film: PSNR / SSIM | scroll: PSNR avg / min |
|---|---|---|
| 16 Mbit/s | 31.01 dB / 0.770 | 46.82 / 25.61 dB |
| 24 Mbit/s | 31.24 dB / 0.787 | |
| 32 Mbit/s | 31.51 dB / 0.806 | 49.69 / 29.20 dB |
| 48 Mbit/s | 32.23 dB / 0.851 | 50.88 / 32.27 dB |

- The gain is real but modest on the 780M: grain is mostly smoothed away at any of these rates, and a scroll gains
  about 3 dB from twice the bitrate. Live, a picture that only pans gains nothing: the frame the page showed when
  the pan was paused scored 41.8 to 42.9 dB against `grim` with the boost on (32 or 48 Mbit/s) and 42.3 to 43.0
  off, because each frame is predicted almost perfectly from the one before; the encoder pads the rest of the
  budget with filler.
  The same paused-frame check with grain did not work: the frame with the paused grain often never reached the
  cast (as on 9804), so the page and `grim` differed by the grain alone.
- Chosen: on by default, ceiling twice `--bitrate`, ended by sustained input. 48 Mbit/s gave a little more
  picture, but every boost and its end are restarts whose key frames grow with the bitrate, and the tailnet's
  room is unknown.

Not settled: the sender crashed (segmentation fault in a GStreamer thread, no Python frame) twice in about 30
sender starts, both times with the boost off, during the rate trim's bitrate changes. Each boost adds two bitrate
changes per idle stretch, so if the cause is the encoder's restart it will now happen a little more often.

## Key frame parity and one datagram per QUIC packet (proxmini 9802, Hyprland 0.55.2, test Chrome on this PC), 3 Dec 2026

Roadmap item 5, fewer frames given up on lossy links. The recommendation in "Flow control on a link that is too
small" was one parity packet per two data packets on key frames. Built and measured, it helped less than expected,
because on `bad-inorder` most frames given up were not key frames: three quarters to nine tenths were ordinary
frames of 1 to 3 packets. New counters on the page showed why: half or more of the frames given up had not one
packet arrive (`lostWhole`), 6 to 7 times what independent 3% losses give. The cause was aioquic: it puts every
pending datagram that fits into the QUIC packet it is building, so a data packet under about 140 bytes (a small
frame, or the last piece of a larger one) went out in the same packet as the frame's parity, and one lost packet
took both. `send_frame` now transmits each datagram on its own. With both changes, on `bad-inorder` with flow
control on, frames given up fell to a third (135 and 143 to 51 and 46 in 2 minutes) and frozen time from 37 and 41 s
to 16 and 11 s; a clean link costs about 1.5% more on the wire and no more sender CPU.

Setup: test container 9802 (a clone of 480, Hyprland 0.55.2 patched, Radeon 780M shared with other guests), a test
sender on port 8085 (`--encoder va --codec hevc --bitrate 16000`, datagrams, self-signed certificate), the test
Chrome on this PC over the LAN (`tools/congestion-run.sh` with `SSH_HOST`, `RATE=profile:<name>`, 2 minutes each,
before and after alternating, each from its own copy of `trial/`). Content: `tools/pan-page.html` in Firefox, full
screen. Not YouTube: the film's own traffic went through the same shaping and stalled on `bad-inorder`, and a
stalled film reads as a freeze (the first runs, with YouTube, are left out). Other load: 480 and 9806 (other
sessions) and other agents' test containers at times; the GPU was shared.

Columns: wire and sent in kbit/s (all that left the interface, and video); fps shown on the page; freezes: gaps of
over 250 ms between frames shown, and their total time (`frozenMs`, new in `congestion-test.mjs`); lost: frames the
page gave up, key / other (the sender's new `lostKey` and `lostDelta`); whole: of those, frames none of whose
packets arrived (the page's new `lostWhole`); keys: key frames sent; parity: parity packets per 100 data packets.

At a fixed rate (`--no-adapt --bitrate 2000`) on `bad-inorder` (3% loss, 60 ± 25 ms, in order), so the error
correction is compared at the same bitrate:

| Run | wire | fps | freezes | frozen s | gap max ms | lost (key/other) | whole | keys | parity |
|---|---|---|---|---|---|---|---|---|---|
| before, 1 | 3184 | 40 | 65 | 23.8 | 757 | 121 (35/86) | 61 | 144 | 40 |
| one datagram per packet, 1 | 3355 | 50 | 30 | 12.1 | 757 | 73 (31/42) | 20 | 101 | 44 |
| both, 1 | 3888 | 52 | 26 | 9.6 | 611 | 61 (22/39) | 17 | 98 | 55 |
| before, 2 | 3456 | 41 | 79 | 28.9 | 708 | 171 (44/127) | 89 | 185 | 45 |
| one datagram per packet, 2 | 3507 | 51 | 32 | 13.2 | 736 | 82 (41/41) | 27 | 110 | 44 |
| both, 2 | 3815 | 52 | 23 | 8.3 | 681 | 68 (21/47) | 21 | 96 | 58 |

With flow control on (the real setup):

| Run | wire | sent | target | fps | freezes | frozen s | gap max ms | lost (key/other) | whole | keys | input median ms |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `bad-inorder`, before 1 | 2629 | 1448 | 759 | 35 | 61 | 37.3 | 2299 | 135 (25/110) | 83 | 98 | 124, 116 |
| `bad-inorder`, after 1 | 3386 | 1911 | 1286 | 43 | 25 | 15.8 | 1590 | 51 (13/38) | 11 | 63 | 109, 113 |
| `bad-inorder`, before 2 | 2527 | 1352 | 726 | 33 | 65 | 40.5 | 2285 | 143 (20/123) | 89 | 98 | 131, 120 |
| `bad-inorder`, after 2 | 3026 | 1881 | 1379 | 38 | 19 | 11.0 | 1840 | 46 (11/35) | 6 | 53 | 129, 115 |
| `wifi-inorder`, before | 14137 | 10396 | 15536 | 102 | 0 | 0 | 243 | 6 (0/6) | 2 | 18 | |
| `wifi-inorder`, after | 13957 | 10135 | 16000 | 102 | 0 | 0 | 195 | 2 (0/2) | 1 | 15 | |
| clean, before | 13716 | 10048 | 16000 | 107 | 0 | 0 | 35 | 0 | 0 | 13 | 16, 13 |
| clean, after | 15978 | 11532 | 16000 | 109 | 0 | 0 | 97 | 1 (0/1) | 0 | 16 | 22, 20 |

On `bad-inorder` the stream also runs at almost twice the bitrate (target 1290 to 1380 kbit/s against 730 to 760):
fewer frames lost means fewer loss cuts in flow control. On the clean link the wire carried 1.386 times the video
against 1.365 (parity 24.6 per 100 data packets against 22.7, with 16 key frames against 13); in two more pairs of
clean runs, 1.381 and 1.380 against 1.368 and 1.363, and the sender used 30.1 and 30.5% of a core against 28.1 and
30.7% (60 s each, `CPUUsageNSec` of its unit).

What was tried and dropped, or kept for a smaller reason than planned:

- Key frame parity alone (4 pairs with flow control on, two with YouTube, two with the pan page): key frames given
  up went from 18, 5, 17 and 18 a run to 2, 9, 9 and 15, but frozen time did not move (23 s on average both ways),
  since most frames given up were ordinary ones. On top of one datagram per packet, at a fixed rate, it takes the
  share of key frames given up from about a third to a fifth (31 of 101 and 41 of 110, against 22 of 98 and 21 of
  96) and frozen time from 12.1 and 13.2 s to 9.6 and 8.3 s. It costs a tenth to a sixth more on the wire on a lossy
  link, where every lost frame asks for a key frame, and little on a clean one. Kept.
- More parity on ordinary frames for 10 s after the page gave one up (one per two packets, as for key frames), 2
  runs with flow control and 2 at a fixed rate: no fewer frames given up (71 and 83 against 54 and 85 with key frame
  parity alone; 136 and 128 against 140 and 108 at a fixed rate). Ordinary frames here are 1 to 3 packets, which
  form one group either way, and with flow control on the bitrate rose until losses were back where they had been.
  Not kept.

What is still not good:

- Frozen time on `bad-inorder` is still 11 to 16 s in 2 minutes. Its jitter and its loss each do little alone
  (60 s at a fixed 2 Mbit/s with the change: jitter alone, 0 freezes; loss alone with a flat 60 ms, 4 freezes and
  2.1 s; both, 23 to 26 freezes in 2 minutes) but together they do: every frame given up needs a key frame, which
  takes the page's give-up wait, the request, the key frame's own send time and the jittered delay, often more
  than 250 ms in all. Needing fewer key frames (frames that refer only to frames the page has confirmed) is the
  next step for this; acknowledging each frame on arrival would make the give-up wait shorter.
- Frames given up with packets missing still lack 4 to 8 packets each on average (the page's `lostMissing`), more
  than independent 3% losses explain. One cause is known and left: while aioquic paces a burst (a key frame larger
  than its burst allowance), datagrams wait in its queue and can still share a packet. Padding small data packets
  so nothing fits beside them (the page would trim them) or a code with two or more parity packets per group (the
  `main` branch has Reed-Solomon) would help; both change the page.
- Jitter alone (in order, no loss) lost 12 frames in 60 s, all with no packet arriving, at 0.2% QUIC loss. Not
  explained.

## Wolf against Heliostat, input to screen (proxmini 9807 and 9804, this PC), 4 Dec 2026

The first measurement for the gaming bar (`README.md`). Both on proxmini's Radeon 780M, both 1920x1080 at 120 fps,
HEVC at 16 Mbit/s, over the LAN to this PC (RX 5700 XT, 2560x1440 at 144 Hz, Chrome 158, Moonlight 6.1.0).

- Wolf: container 9807 `heliostat-wolf` (CLAUDE.md, "Wolf container"), `ghcr.io/games-on-whales/wolf:stable` with its
  default encoder settings, streaming its Firefox app (a still page) to Moonlight in a 1920x1080 window with
  `--absolute-mouse --no-vsync --no-frame-pacing`. Moonlight's overlay showed 119.88 fps from the network, 1 ms
  network latency, no dropped frames.
- Heliostat: container 9804, Hyprland 0.55.2 at 120 Hz, the merged `docs/readme` code, `--encoder va --codec hevc
  --bitrate 16000 --resize off`, HTTPS with datagrams, a still terminal on screen; a test Chrome with the page area
  sized to 1920x1080.
- Method: `tools/screen-delay.mjs`. The PC's real mouse moves (SendInput) from spot A to spot B in the client window,
  and an observer Chrome captures that window and times the first picture where the square at B changed (the host's
  cursor). Clocks are lined up to within 0.3 to 0.8 ms. Both clients go through the same input path on the PC and
  the same capture, so "input to screen" covers the client's input handling, the network both ways, the host and
  the client's decode and draw, up to handing the picture to Windows.
- Limit: the window capture delivers about 47 pictures a second for either client (checked with a track reader as
  well as the video element), so each figure carries 0 to 21 ms of the capture's own timing, about 10 ms on average,
  for both alike. Medians and means over many moves compare fairly; single moves and the 95th percentile are
  blurred, and every figure reads high by about that average.

Four rounds of 40 moves, alternated (Wolf first in each round); a move counts if its change came 0 to 500 ms after it:

| | Wolf to Moonlight | Heliostat in Chrome |
|---|---|---|
| Moves counted (missed, invalid) | 155 (3, 2) | 156 (4, 0) |
| Median | 30.9 ms | 23.2 ms |
| Mean | 30.7 ms | 25.6 ms |
| 95th percentile | 49.3 ms | 52.3 ms |
| Lowest, highest | 7.8, 57.8 ms | 6.5, 133.7 ms |
| Median per round | 22.9, 25.1, 36.4, 33.4 ms | 22.2, 24.9, 24.2, 21.0 ms |

Wolf's two "invalid" moves were a change 21 ms before the move (something else changed in the square) and one seen
927 ms after it. What it says: Heliostat's median and mean are lower, by 5 to 8 ms over all moves, and its 95th
percentile is about level with Wolf's. In the first two rounds the two were level (medians 23 and 25 ms each); in
the last two Wolf's median rose to 33 to 36 ms, and the cause was not found (Moonlight's window losing focus to the
test's Chrome windows is one guess). A second set with Heliostat first in each round was stopped after three rounds,
because the test takes over the PC's mouse and the owner needed the PC. The owner may have used the mouse during
those rounds, so they are not pooled: medians per round Heliostat 23.8, 25.4, 22.3 ms, Wolf 34.3, 25.0, 33.1 ms, the
same pattern as the first set. The bar
asks for lower median and 95th percentile: not shown yet.

Next: a finer observer (a high-speed camera, or a capture that keeps up with 120 Hz), more rounds at a time when
the PC is free, and the frame rate, dropped frames and picture quality at the same bitrate.
