# Heliostat roadmap

Ranked by payoff against effort, best first. The base is GStreamer. Paths marked (new) do not exist yet and are
proposed names. `trial/` holds the first working stream; see `docs/baseline.md` for its numbers.

Where the delay is now (`docs/baseline.md`, Run 4): switching from WebRTC to WebCodecs over a WebSocket cut Chrome's
part from about 30 ms to under 10 ms. The host now takes the larger share, about 11 to 15 ms from capture to sent,
against about 3 ms in Selkies. That puts host speed near the top.

## Done

- WebCodecs decode in Chrome, frames over a WebSocket (29 Nov 2026). Before and after in `docs/baseline.md`. The
  WebSocket is TCP, so a lost packet holds up the frames behind it; item 5 replaces it for internet use.

- Coping with unreliable connections, first part (30 Nov 2026): flow control from per-frame acknowledgements
  (bitrate and frame skipping), automatic reconnect, sign-ins that survive a restart, a heartbeat for vanished
  viewers. Before and after on six network profiles in `docs/baseline.md`, Run 15.
- Video over unreliable datagrams with our own error correction (30 Nov 2026): WebTransport through aioquic, XOR
  parity over interleaved groups, a QUIC window that does not shrink on loss. On 3% loss with jitter: no freezes over
  250 ms (15 on the WebSocket), slowest moves 284 ms (640). Runs 17 and 18 in `docs/baseline.md`. Input as
  datagrams too (Runs 19 and 20): with loss on the input path, the slowest moves on burst loss drop from about 260 ms
  to 40 to 90 ms. Holds up with loss in both directions after a fix for lost acknowledgements.
- HTTPS and a password sign-in (30 Nov 2026). Self-signed certificate by default; a real one can be supplied.
  No measurable delay added (`docs/baseline.md`, Run 11). Reached from anywhere over the owner's tailnet with a
  Let's Encrypt certificate from Tailscale (Run 12).

## 0a. Faster host pipeline

Mostly answered by Run 6: on real hardware the pipeline is level with Selkies, about 15 ms from capture to on screen
with either the CPU or the GPU encoder. The gap measured in the VM came from the VM. Left to do: stop the GPU
encoder filling its bitrate on a still screen (it sent 7.5 Mbit/s where x264 sent 2.7), and choose between the CPU
encoder (about 3 ms quicker on the host) and the GPU encoder (a tenth of the CPU, steadier frame rate) per host.
Run 13 adds: with the GPU encoder a 120 Hz output costs little (8% of a core for the sender) and cuts the host's part
of a pointer move from about 17 ms to about 8 ms; x264 cannot keep up at 120 Hz.

Notes from the VM runs, kept for the CPU fallback: Tuning GStreamer's stock elements on the CPU did not help (Run 5): the
time is 3.5 to 3.8 ms converting colour and 6 to 7 ms encoding, and no converter or x264 setting moved it beyond the
noise. What is left needs more than settings:

- On a host with a GPU: convert and encode on the GPU (`vapostproc` and `vah264enc` for AMD and Intel,
  `nvh264enc` for NVIDIA). This is the main target, since hosts are expected to have a GPU. It can only be measured
  on a Linux machine with a GPU; the dev VM has none.
- On the CPU fallback: pass the compositor's damage to x264 so unchanged blocks are skipped, and use a faster
  colour converter, as Selkies does. Stock `x264enc` cannot do this, so it means a small encoder element or calling
  x264 directly.
- Payoff: up to about 9 ms. Effort: medium for the GPU path, larger for the CPU path.
- Files: `trial/sender_ws.py`, an encoder element (new).
- Tooling: `trial/host_bench.py` measures host settings without a browser; `sender_ws.py` takes `--convert`,
  `--format`, `--preset` and `--x264` to switch them.

## 0. Turn the trial into the real sender (prerequisite)

The trial proves the path works. Before features pile on, it needs a decided language and structure, and a capture
path that works on a real user's desktop. (Desktop sound is in the trial since 30 Nov 2026, Run 21; sending the
viewer's microphone to the host is not.)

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

## 3. WebRTC low-latency mode (dropped for video)

Video no longer goes through WebRTC's media path, so the playout-delay and jitter-buffer settings no longer apply to
it. With them on, WebRTC still added about 17 ms that WebCodecs does not (Runs 2 and 4). They may still matter for
audio if audio goes over WebRTC; that is decided with audio in item 0.

## 4. Host resolution follows the browser window

Resizing the Chrome window changes the host screen to match, so the picture is never scaled.

- Payoff: high, since scaled text is blurry.
- Effort: medium on GNOME, where a virtual screen takes its size from the stream. Unknown on KDE and wlroots, which
  each do it differently.
- Files: `trial/mutter_capture.py` (record a virtual screen instead of a monitor), `trial/sender.py` (renegotiate
  size), `trial/index.html` (report window size).

## 5. Datagrams, the rest

Video and input go as datagrams now (see Done). Left:

- Fewer given-up frames on lossy links: each one waits for a key frame. Options: more parity on key frames, or
  frames that refer back only to frames the page has confirmed (needs the encoder's reference control).
- Payoff: medium on bad links. Effort: medium. Files: `trial/datagram_transport.py`, `trial/datagram.js`,
  `trial/sender_ws.py`.
- UDP reaches the container through Tailscale's userspace mode, so no tun device was needed.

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
