# Heliostat roadmap

What is left, in the order we mean to do it: the thing that makes daily use unsafe first, then features by payoff
against effort. Brought up to date on 2 Dec 2026. Paths marked (new) do not exist yet and are proposed names.
Numbers are in `docs/baseline.md`.

Where the delay is now: on the tailnet with the GPU encoder at 120 Hz, a pointer move takes about 20 to 27 ms from
the page sending it to the moved cursor being displayed (Run 26). The host's pipeline takes 3 to 5 ms a frame and is
not the limit. Chrome takes 8 ms or more from a frame arriving to showing it (Runs 4 and 10).

Decided by the owner on 2 Dec 2026: the main target is a headless GPU server, the host program stays in Python, and
a clipboard is mandatory.

## Done

- WebCodecs decode in Chrome instead of WebRTC's media path (29 Nov 2026, Run 4): Chrome's part fell from about
  30 ms to under 10 ms. The WebRTC sender is kept for comparison only.
- A fast host pipeline (Runs 6, 9, 13, 26): on real hardware it is level with Selkies, and with the GPU encoder a
  120 Hz output costs 8% of a core.
- Capture through the desktop portal on Hyprland, headless on a render device with our aquamarine patch (Run 7).
- Mouse and keyboard, Pointer Lock with raw movement, Keyboard Lock, and the input-to-display test (Run 8).
- HTTPS and a password sign-in, and the service on the owner's tailnet with a real certificate (Runs 11 and 12).
- Coping with unreliable connections (Runs 15 to 20): flow control from per-frame acknowledgements, automatic
  reconnect, video and input as WebTransport datagrams with our own error correction. On 3% loss with jitter: no
  freezes over 250 ms, where the WebSocket had 15.
- Desktop sound (Run 21).
- HEVC for viewers whose Chrome decodes it, H.264 for the rest (Run 22).
- The VA encoder kept at its target bitrate, and flow control that leaves frames out instead of restarting the
  encoder (Runs 23 to 25).
- The host's screen follows the viewer's window, so the picture is shown pixel for pixel (3 Dec 2026, `baseline.md`,
  "Screen size follows the window"): about 0.47 s from the window's last change to the sharp picture, 0.4 s of it
  the page waiting for the window to settle. Needs PipeWire 1.5.81 or our patched 1.4 pipewiresrc.

## 1. Hyprland must not crash when a viewer disconnects

Hyprland 0.55.2 can die when a screen cast ends (Runs 16, 24 and 25). The service brings it back, but everything
open on the desktop is lost.

- Payoff: high. It is the one defect that makes daily use unsafe, and it has spoiled test runs.
- Effort: small to medium. Keep one screen cast open for the sender's whole life, so a disconnect never ends one.
  Also find out whether a newer Hyprland fixed it.
- Files: `trial/sender_ws.py`, `trial/portal_capture.py`.

## 2. Local cursor

The host stops drawing the cursor into the video and sends its shape and position. The browser draws it, so pointer
movement shows with no network delay.

- Payoff: high. Cursor lag is the most noticeable delay in a remote desktop.
- Effort: medium. First find out whether Hyprland's portal can deliver the cursor beside the frames. If not, capture
  with the cursor hidden and get the shape another way; in absolute mode the page already knows the position.
- Files: `trial/portal_capture.py` (cursor mode), `trial/cursor.py` (new), `trial/cursor.js` (new).

## 3. Clipboard

Text copied on one side can be pasted on the other. Mandatory (owner, 2 Dec 2026).

- Payoff: high. A remote desktop without copy and paste is not usable for work.
- Effort: medium. On the host, Wayland's data-control protocol through pywayland, as input does. In the page,
  Chrome's Clipboard API, which asks the user for permission to read.
- Text first. Images and files later, if wanted.
- Files: `trial/clipboard.py` (new), `trial/clipboard.js` (new).

## 4. Host resolution follows the browser window

Resizing the Chrome window changes the host screen to match, so the picture is never scaled.

- Payoff: high, since scaled text is blurry.
- Done on a test container (3 Dec 2026); see Done. Left: build the patched pipewiresrc on 480. On the newest
  components (Arch: Hyprland 0.57.2, portal 1.5.0) the cast stops at the first size change, so it is off there
  until the portal is worked around (`baseline.md`).
- Files: `trial/sender_ws.py` (renegotiate size), `trial/webcodecs.html` (report window size).

## 5. Encode only on change, and build to lossless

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

## 6. Flow control under real congestion

Run 25 set flow control's target by hand on a clear link. Its whole loop, with the frame gate, has not been run
against a link that is really too small.

- Payoff: medium. It confirms or corrects what Runs 23 to 25 built.
- Effort: small. The network profiles and scoring exist (`trial/netem.sh`, `tools/net-profiles.sh`). Shaping slows
  everything to and from container 480, so this runs when nothing else is using it.

## 7. Fewer given-up frames on lossy links

Each frame the page gives up on waits for a key frame. Options: more parity on key frames, or frames that refer back
only to frames the page has confirmed (needs the encoder's reference control).

- Payoff: medium on bad links. Effort: medium.
- Files: `trial/datagram_transport.py`, `trial/datagram.js`, `trial/sender_ws.py`.

## 8. A second GPU vendor

"Any GPU" has only ever run on one AMD chip (Radeon 780M). The Intel and NVIDIA paths are untested.

- Payoff: medium; it is a stated rule of the project. Effort: small once there is a machine. Needs hardware from
  the owner.

## 9. Measure Wolf

Gaming waits until Heliostat measures better than Wolf on the same host and link (`README.md`). No Wolf measurement
exists.

- Payoff: none for desktop work; it unlocks gaming features (gamepads, for one).
- Effort: medium. Wolf runs in Docker and needs more than container 480 has, so the owner decides where it runs.

## 10. 4:4:4 chroma for text

Full colour resolution, which removes the coloured fringes on small text.

- Status (3 Dec 2026): built as an option, `--chroma 444` and `?chroma=444` (`docs/baseline.md`, "4:4:4 chroma").
  H.264 High 4:4:4 from x264, which every Chrome decodes in software. No AMD GPU encodes 4:4:4, so it costs about a
  CPU core at 1080p while the screen moves.
- Left: an NVENC path (`nvh264enc` takes Y444; the page needs no change) once there is an NVIDIA host; the cast's
  GPU buffer straight into GL instead of through memory (about 4 ms a frame); x264's rate control on a still screen
  (it sends a third of its target and refines slowly), best done with item 5.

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
