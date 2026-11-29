# Heliostat roadmap

Ranked by payoff against effort, best first. The base is GStreamer. Paths marked (new) do not exist yet and are
proposed names. `trial/` holds the first working stream; see `docs/baseline.md` for its numbers.

The baseline showed where the delay is: the host takes about 12 ms, Chrome takes about 30 ms from receiving a frame
to showing it. That is why the items that change how Chrome receives and shows frames rank high.

## 0. Turn the trial into the real sender (prerequisite)

The trial proves the path works. Before features pile on, it needs a decided language and structure, audio, and a
capture path that works on a real user's desktop.

- Open decision, hard to undo: the language of the host program. Python (what the trial uses: quick to change, the
  heavy work stays inside GStreamer), or Rust (what GStreamer's newer WebRTC parts are written in: more work, more
  control, one binary to install). Recommendation to come with the first feature proposal.
- Capture on a real desktop goes through the desktop portal, which asks the user once. The trial uses GNOME's own
  interface, which suits a test desktop.
- Files: `trial/sender.py`, `trial/mutter_capture.py`, `trial/index.html`, `host/` (new), `web/` (new).

## 1. Keyboard Lock and Pointer Lock with raw mouse input

Send mouse and keyboard from Chrome to the host. Keyboard Lock sends keys like Alt+Tab and Esc to the host; Pointer
Lock with `unadjustedMovement` gives raw mouse movement.

- Payoff: high. Without input it is a viewer, not a remote desktop. It also unlocks the input-to-display test.
- Effort: small to medium. The data channel already exists. The host injects input through GNOME's RemoteDesktop
  interface or the portal's.
- Files: `trial/index.html` (capture input, lock APIs), `trial/sender.py` (receive it), `host/input.py` (new).
- Note: Keyboard Lock only works in fullscreen, and both need a secure (https) page.

## 2. Local cursor

The host stops drawing the cursor into the video and sends its shape and position. The browser draws it, so pointer
movement shows with no network delay.

- Payoff: high. Cursor lag is the most noticeable delay in a remote desktop.
- Effort: medium. GNOME's screen cast can deliver the cursor as metadata beside the frames. The wlroots portal
  cannot (it offers hidden or drawn-in only), so wlroots desktops need another way or keep a drawn-in cursor.
- Files: `trial/mutter_capture.py` (cursor mode), `host/cursor.py` (new: read cursor metadata from PipeWire),
  `trial/sender.py` (send it), `trial/index.html` (draw it).

## 3. WebRTC low-latency mode

Playout-delay extension with minimum 0 on the host's video packets, `jitterBufferTarget = 0` in the browser, audio
and video in separate streams.

- Payoff: unknown until measured on a real link. On the test link it changed nothing, because Chrome's buffer was
  already minimal. It should matter once there is jitter.
- Effort: small for the browser half (done in the trial). Medium for the host half: stock GStreamer has no
  playout-delay part, so we write a small one.
- Files: `trial/index.html`, `host/playout_delay.py` (new).
- Needs first: a way to add delay, jitter and loss to the test link, so the effect can be measured.

## 4. Host resolution follows the browser window

Resizing the Chrome window changes the host screen to match, so the picture is never scaled.

- Payoff: high, since scaled text is blurry.
- Effort: medium on GNOME, where a virtual screen takes its size from the stream. Unknown on KDE and wlroots, which
  each do it differently.
- Files: `trial/mutter_capture.py` (record a virtual screen instead of a monitor), `trial/sender.py` (renegotiate
  size), `trial/index.html` (report window size).

## 5. WebCodecs decode over unreliable datagrams with our own error correction

Replace Chrome's WebRTC video path with our own: frames sent as datagrams, decoded with WebCodecs, lost packets
repaired by our own error correction.

- Payoff: the highest ceiling. This is the item aimed at the 30 ms Chrome spends between receiving and showing a
  frame, and it unlocks 4:4:4.
- Effort: the largest. A transport on the host, and receive, repair, decode and presentation code in the browser.
- Files: `host/transport/` (new), `web/worker.js` (new), `trial/sender.py` (take encoded frames out of the pipeline).
- Before building: a short test of how fast Chrome can show a WebCodecs-decoded frame, to confirm the gain is real.

## 6. Encode only on change, and build to lossless

Send no frames while the screen is still. When it stops changing, sharpen the last frame until it is pixel-exact.

- Payoff: medium to high for desktop work. Idle bandwidth drops to near zero and still text becomes perfectly sharp.
- Effort: medium. Capture already delivers frames only on change. The rest is per-frame quality control, which each
  encoder part exposes differently.
- Files: `trial/sender.py` (encoder control), `host/encoder.py` (new).

## 7. 4:4:4 chroma for text

Full colour resolution, which removes the coloured fringes on small text.

- Payoff: high for text.
- Effort: large and uncertain. It depends on what each GPU can encode and what Chrome can decode, and probably
  needs item 5.
- First step: a short test of what Chrome decodes in 4:4:4 through WebCodecs.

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
