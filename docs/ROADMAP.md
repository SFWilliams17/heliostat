# Heliostat roadmap

What is left, in the order we mean to do it: defects first, then features by payoff against effort. Brought up to
date on 3 Dec 2026. Paths marked (new) do not exist yet and are proposed names. Numbers are in `docs/baseline.md`.

Where the delay is now: on the tailnet with the GPU encoder at 120 Hz, a pointer move takes about 20 to 27 ms from
the page sending it to the moved cursor being displayed (Run 26). The host's pipeline takes 3 to 5 ms a frame and is
not the limit. Chrome takes 8 ms or more from a frame arriving to showing it (Runs 4 and 10).

Decided by the owner on 2 Dec 2026: the main target is a headless GPU server, the host program stays in Python, and
a clipboard is mandatory.

## Done

- WebCodecs decode in Chrome instead of WebRTC's media path (29 Nov 2026, Run 4): Chrome's part fell from about
  30 ms to under 10 ms. The WebRTC sender is kept for comparison only.
- A fast host pipeline (Runs 6, 9, 13, 26). Run 6 measured about 15 ms from capture to on screen on proxmini, against
  14 to 15 ms for Selkies (Run 3) in the Hyper-V VM: different machines, so a rough match, not a like-for-like
  comparison. With the GPU encoder a 120 Hz output cost the sender 8% of a core with the pointer moving over a
  terminal clock (Run 13); later runs of the current sender measured 12 to 21% on the same clock and 15 to 22% with
  a film playing, some of them on a GPU other containers were using (`baseline.md`, "Hyprland 0.57.2 against 0.55.2"
  and "Newest components on Arch").
- Capture through the desktop portal on Hyprland, headless on a render device with our aquamarine patch (Run 7).
- Mouse and keyboard, Pointer Lock with raw movement, Keyboard Lock, and the input-to-display test (Run 8).
- HTTPS and a password sign-in, and the service on the owner's tailnet with a real certificate (Runs 11 and 12).
- Coping with unreliable connections (Runs 15 to 20): flow control from per-frame acknowledgements, automatic
  reconnect, video and input as WebTransport datagrams with our own error correction. In Runs 18 and 19 the `bad`
  profile (3% loss with jitter) had no freezes over 250 ms on datagrams, where the WebSocket had 15 and 26. Later
  runs on `bad` (container 9801 over the LAN, 2 to 3 Dec) did much worse: 3 to 11 fps and 37 to 99 freezes in 2
  minutes, the longest 10 to 28 s, because netem's jitter reorders packets and about a tenth of the datagrams never
  reach the page. Loss without reordering does better (0.2% loss: no freezes; 3% loss: 36 to 38 fps and 45 freezes
  in 2 minutes, nearly all under 350 ms). See items 4 and 5.
- Desktop sound (Run 21).
- HEVC for viewers whose Chrome decodes it, H.264 for the rest (Run 22).
- The VA encoder kept at its target bitrate, and flow control that leaves frames out instead of restarting the
  encoder (Runs 23 to 25).
- Hyprland no longer crashes when a viewer disconnects. The crash showed in Runs 16, 24 and 25; Run 27 found the
  cause. The sender keeps one screen cast for its whole life, so a disconnect never ends one, and since 3 Dec 2026
  480's main desktop runs Hyprland 0.57.2, which has the upstream fix (0 crashes in 100 cycles that ended a cast each
  time). After a crash from any other cause a connected viewer has a picture again in about 8 s (Run 30).
- Clipboard, text both ways, up to 1 MiB each way (Run 28, 2 Dec 2026). On by default.
- Local cursor (Run 29, 2 Dec 2026): the browser draws the pointer, so it moves with no network delay. Built but off
  by default, and it needs Hyprland started with the cursor plane (`AQ_HEADLESS_CURSOR_PLANE=1`). 480's main desktop
  starts with `AQ_HEADLESS_CURSOR_PLANE=0`, so there the cursor stays in the video.
- The host's screen follows the viewer's window, so the picture is shown pixel for pixel (3 Dec 2026, `baseline.md`,
  "Screen size follows the window"): about 0.47 s from the window's last change to the sharp picture, 0.4 s of it
  the page waiting for the window to settle. Built and measured on a test container, but off on 480: 480's
  pipewiresrc is not patched yet (it needs PipeWire 1.5.81 or our patched 1.4), and xdg-desktop-portal-hyprland
  1.5.0, which 480 and the Arch host both run, stops the cast for good at the first size change. Until that is fixed
  the feature needs portal 1.4.x (item 2).
- Flow control on a link that is too small (Run 31 and the rework after it, 2 to 3 Dec 2026, `baseline.md`, "Flow
  control on a link that is too small"): on a 4 Mbit/s cap the stream settles at about 2.4 Mbit/s of video with no
  frames lost and is back at full 8 to 11 s after the cap lifts. What is left is item 4.

## 1. The capture sometimes leaves out the last picture of a burst

On container 9804 (Hyprland 0.55.2), after a command was typed, the frame with its output reached the screen cast
only when something else redrew the screen, in 2 of 3 tries with a bare capture and no sender (`baseline.md`, "Still
screen", "What does not work yet"). The viewer then shows a screen that is not the host's until the next redraw.
Refinement does not help: it repeats the picture the capture has. Not checked on 0.57.2 or on 480.

- Payoff: high when it happens, since the viewer sees stale content and has no way to tell.
- Effort: unknown until the cause is found (Hyprland, the portal or pipewiresrc).

## 2. Screen size with the newest portal

xdg-desktop-portal-hyprland 1.5.0 stops sending frames at the first size change of its output; 1.4.1 renegotiates
and keeps going (`baseline.md`, "The newest components: it does not work"). The sender keeps `--resize auto` off
with 1.5.0, which is what 480 and the Arch host run.

- Payoff: high, since scaled text is blurry.
- Effort: unknown. Options: a fix in the portal, or the sender opening a new cast after each change. 480 also needs
  the patched pipewiresrc (`trial/deploy/pipewire-gst/build.sh`) or PipeWire 1.5.81 or later.
- Files: `trial/resize.py`, `trial/capture_keeper.py`.

## 3. Encode only on change, and build to lossless

Send no frames while the screen is still. When it stops changing, sharpen the last frame until it is pixel-exact.

- Payoff: medium to high for desktop work. Idle bandwidth drops to near zero and still text becomes perfectly sharp.
- Effort: medium. Capture already delivers frames only on change. The rest is per-frame quality control, and the VA
  encoder restarts its rate control on every bitrate change (Run 25), so this is the fiddliest desktop item.
- Files: `trial/sender_ws.py`, `trial/frame_gate.py`, `trial/rate_trim.py`.
- Status (3 Dec 2026): the first half is done (`refine.py`, `filler.py`; `docs/baseline.md`, "Still screen"). A
  still screen sends no video, and text reaches the encoder's best (46 to 47 dB) within 300 ms instead of about
  33 dB after 5 s. Pixel-exact is not reached: the 780M's constant-bitrate control stops at a quantizer of about
  22, and a grainy natural picture does not sharpen at all. The rest needs a second, low-quantizer or lossless
  stream for still pictures, drawn over the live one on the page; not built.

## 4. Flow control: what is left

The rework holds a 4 Mbit/s cap (see Done). Still not good, from `baseline.md`, "Flow control on a link that is too
small":

- At a 1.5 Mbit/s cap a key frame builds a queue of up to 2 s that takes 10 to 15 s to drain. Recommendation there:
  a lower floor (250 kbit/s), measured the same way.
- At 3% loss in order (`bad-inorder`), more short freezes than before (45 against 14 to 18 in 2 minutes, nearly all
  250 to 350 ms).
- The final code was not run on `wifi` or `bad`; those rows are the near-final code.

- Payoff: medium. Effort: small per change; `tools/congestion-run.sh` does the runs.

## 5. Fewer given-up frames on lossy links

Each frame the page gives up on waits for a key frame. On `bad` (3% loss with jitter that reorders packets) nearly
every key frame is lost and the stream falls to 3 to 11 fps. netem reorders more than real links do, but it is the
case where the stream still freezes. Options: more parity on key frames, or frames that refer back only to frames
the page has confirmed (needs the encoder's reference control). `baseline.md` recommends one parity packet per two
data packets on key frames first (sender only, easy to undo), then acknowledging each frame as it arrives (changes
the page's protocol).

- Payoff: medium on bad links. Effort: medium.
- Files: `trial/datagram_transport.py`, `trial/datagram.js`, `trial/sender_ws.py`.
- Status (3 Dec 2026): first step done, sender only (`docs/baseline.md`, "Key frame parity and one datagram per QUIC
  packet"). Key frames get one parity packet per two data packets, and each datagram now goes in a QUIC packet of
  its own: aioquic had been packing a small data packet with its frame's parity, so one loss took both. On
  `bad-inorder` frames given up fell to a third and frozen time from about 39 s to 11 to 16 s in 2 minutes; a clean
  link costs about 1.5% more on the wire. Most frames given up there were ordinary frames, not key frames. Next:
  fewer key frames needed after a loss (frames that refer only to frames the page confirmed), acknowledging each
  frame on arrival, or a code with two parity packets per group (page changes; the `main` branch has Reed-Solomon).

## 6. A second GPU vendor

"Any GPU" has only ever run on one AMD chip (Radeon 780M). Intel would use the same VA-API path, untested. NVIDIA
needs an NVENC path, and Vulkan Video one of its own: the sender has neither (`ENCODERS` in `trial/sender_ws.py` is
`x264` and `va`). The frame gate, rate trim and filler stripping were tuned on the 780M and may need changes for
other encoders.

- Payoff: medium; it is a stated rule of the project. Effort: small to medium once there is a machine. Needs
  hardware from the owner.

## 7. Measure Wolf

Gaming waits until Heliostat measures better than Wolf on the same host and link (`README.md`).

- Status (4 Dec 2026): Wolf runs in container 9807 `heliostat-wolf` (privileged, Docker, render node only, no
  gamepads) and streams to Moonlight on the PC; `tools/screen-delay.mjs` measures both clients the same way. First
  result (`baseline.md`, "Wolf against Heliostat"): Heliostat's median is lower (23 against 31 ms), the 95th
  percentile about level (52 against 49 ms). Not conclusive: the observer sees the window only about 47 times a
  second, and Wolf's median moved from 23 to 36 ms between rounds. Left: a finer observer (a camera, or a capture
  that keeps up with 120 Hz), more rounds, and the frame rate, dropped frames and picture parts of the bar.
- The test drives the PC's real mouse, so it runs only when the owner is away from the PC.
- Payoff: none for desktop work; it unlocks gaming features (gamepads, for one).

## 8. 4:4:4 chroma for text

Full colour resolution, which removes the coloured fringes on small text.

- Status (3 Dec 2026): built as an option, `--chroma 444` and `?chroma=444` (`docs/baseline.md`, "4:4:4 chroma").
  H.264 High 4:4:4 from x264, which every Chrome decodes in software. No AMD GPU encodes 4:4:4, so it costs about a
  CPU core at 1080p while the screen moves.
- Left: an NVENC path (`nvh264enc` takes Y444; the page needs no change) once there is an NVIDIA host; the cast's
  GPU buffer straight into GL instead of through memory (about 4 ms a frame); x264's rate control on a still screen
  (it sends a third of its target and refines slowly), best done with item 3.

## 9. Tests and CI

Nothing runs the unit tests automatically, and `trial/sender_ws.py` (about 1,100 lines, where every part is joined
up) has no tests of its own; a change to it is checked by hand in a test Chrome.

- Payoff: medium, more so while several sessions change the code at once.
- Effort: small for a CI job that runs the existing unit tests (several need `aioquic` and `python3-gi`, so it needs
  a Debian or Arch image); medium for tests of the sender itself.

## Later, for the CPU fallback

x264 is about 3 ms quicker on the host than the GPU encoder at 60 Hz but cannot keep up at 120 Hz (Run 13). Tuning
GStreamer's stock parts did not help (Run 5). What is left needs a small encoder element or calling x264 directly:
pass the compositor's damage to x264 so unchanged blocks are skipped, and use a faster colour converter, as Selkies
does. Not planned while every host we test has a GPU.

## Reference

- Sunshine (`SunshineStream/Sunshine` on GitHub) is worth reading for its encoder settings per GPU vendor, its
  capture methods on Linux and its input handling. Read, do not copy.
- Selkies (`selkies-project/selkies`, MPL-2.0), reviewed 29 Nov 2026 at `bb123cfc`. It dropped GStreamer in
  2.0 (8 Nov 2026) for its own Rust capture and encode library (`pixelflux`) and now streams over a WebSocket into
  WebCodecs by default, with WebRTC optional. It already has most of this roadmap: a cursor drawn in the browser,
  Pointer and Keyboard Lock with raw mouse, resolution following the window, error correction on WebRTC, and
  capture of an existing GNOME or KDE session through the portal with input through libei (added 6 Nov 2026, so
  new). It is large (about 460,000 lines of Rust and TypeScript) and aimed at containers, clusters and gaming as
  well as desktops. In Chrome it shows frames through a `<video>` element fed by `MediaStreamTrackGenerator`.
  MPL-2.0 is per file: a file copied from it stays MPL, the rest of Heliostat does not have to.
