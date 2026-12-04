# Heliostat: project notes

## What this is

Heliostat is a remote desktop in a Chrome tab, over the internet, that should feel local. The host is a Linux
machine. The client is any desktop Chrome.

It is built on GStreamer (capture, encode and WebRTC as connected parts), not on Sunshine. The owner decided this on
29 Nov 2026: Sunshine is mostly code for the Moonlight client, which we do not use. We may learn from how Sunshine
does things, but we do not bring its code in.

The owner is not a programmer. Explain decisions in plain language and give exact commands for anything they must run.

## Target platforms

Set by the owner on 29 Nov 2026, "for now":

- Wayland only. X11 is not a target.
- The desktop will probably be Hyprland (owner, 29 Nov 2026). The trial still captures GNOME; Hyprland's portal
  (`xdg-desktop-portal-hyprland`) offers screen capture but no remote input, so input will go through Wayland's
  virtual keyboard and pointer protocols. Hyprland packages: Arch 0.57.2, Debian 13 backports 0.55.2, Ubuntu 26.04
  0.53.3.
- Current Debian, Ubuntu and Arch.
- The newest release of every component, not what a distribution happens to package (owner, 3 Dec 2026): Hyprland
  and its libraries, the portals, PipeWire and WirePlumber, GStreamer, Mesa, Python packages. Build from source or
  use a rolling distribution (Arch) where Debian is behind. The kernel is proxmini's own (containers share it) and is
  not ours to change.
- The main target is a headless GPU server, not someone's own desktop with a monitor (owner, 2 Dec 2026). So the
  aquamarine patch in `patches/` is part of the normal setup.
- The host program stays in Python (owner, 2 Dec 2026). Do not propose a move to Rust.
- A clipboard shared between the viewer and the remote desktop is mandatory (owner, 2 Dec 2026).
- Gaming should be possible, but only once Heliostat outperforms Wolf (Games on Whales, streaming to Moonlight) on
  the same host and link (owner, 30 Nov 2026). What "outperforms" means is in `README.md`; no Wolf measurement exists
  yet.
- Any GPU. A feature may not depend on one vendor. GStreamer has an encoder part for each (VA-API for AMD and Intel,
  NVENC for NVIDIA, Vulkan Video) and x264 on the CPU as the fallback.

## Where the code lives

- `origin` is the public GitHub repo `SFWilliams17/heliostat` (owner, 3 Dec 2026). The GitHub CLI (`gh`) is
  signed in; no token is kept in the repo.
- The repo is public, so no personal data goes into it: no personal email address, real tailnet name or address,
  LAN address or Windows user path, in files or in commit messages. Commits use the GitHub no-reply address (set in
  this repo's `git config user.email`). Docs and scripts use stand-ins (`example.ts.net`, `100.64.0.10`,
  `192.0.2.x`); the real values are in `CLAUDE.local.md`, which git ignores. On 3 Dec 2026 the history was
  rewritten to take them out and the GitHub repo deleted and recreated.
- Two branches: `docs/readme` has the full working history (every feature merge); `main` is a separate, shorter
  history with no common commits. Which one becomes the line of work is the owner's call.
- The owner's private Forgejo copy is no longer where we push.

@CLAUDE.local.md

## Layout

| Path | What it is |
|---|---|
| `trial/` | The first working stream: a Wayland desktop to Chrome. Python. A trial, not the final design. |
| `trial/portal_capture.py` | Screen capture through the desktop portal (Hyprland, GNOME, KDE). The sender's default. |
| `trial/capture_keeper.py` | One screen cast for the sender's whole life, shared by every viewer; each viewer adds its own encoder (`test_capture_keeper.py`) |
| `trial/cast_cycles.py`, `trial/cast_exit_test.sh` | Count desktop crashes over many viewer connects and disconnects, and over many sender stops |
| `trial/crash_recovery.py` | Crashes 480's main desktop under a connected viewer and times how long until it has video again |
| `trial/idle_cost.py` | CPU of the sender, the desktop and the capture services, and GPU load, over a stretch of time |
| `trial/web_auth.py` | HTTPS (self-signed or supplied certificate) and the password sign-in for the sender |
| `trial/auth_test.py` | Checks every sign-in and socket rule against a running sender |
| `trial/wayland_input.py` | Mouse and keyboard injection through Hyprland's virtual pointer and keyboard protocols |
| `trial/input.js` | The page's input (mouse, wheel, keys, Pointer Lock, Keyboard Lock) and the input-to-display test |
| `trial/protocols/` | Wayland protocol files for the injector, the clipboard and the cursor watcher; bindings are generated into `trial/wlproto/` on first use |
| `trial/clipboard.py` | Text clipboard, host side: watches and sets the desktop's clipboard through `ext-data-control-v1`, checks the page's messages (`test_clipboard.py`) |
| `trial/clipboard.js` | The page's side: reads the PC's clipboard on focus and on the paste keys, writes host copies to it, holds a paste key until the host has the text (`test_clipboard_page.mjs`, run with Node) |
| `trial/clipboard_probe.py` | Host side of the clipboard test: copies and pastes as an app would (`wl-copy`, `wl-paste`) |
| `tools/clipboard-test.mjs` | Clipboard end to end in a test Chrome: both directions, text that is not ASCII, a large paste, the limit, no echo, and the delay each way |
| `trial/cursor.py` | Local cursor, host side: watches Hyprland's cursor, finds its picture (two screenshots, with and without the cursor, checked against the cursor theme) and sends the page shape and position messages (`test_cursor.py`) |
| `trial/cursor.js` | The page's side: the picture becomes the video's CSS cursor; with the mouse locked it is drawn over the video at a predicted position; the cursor measurements |
| `tools/cursor-test.mjs` | Checks the local cursor in a test Chrome: shapes, scaling, distance from the host's pointer, shape change time, locked mouse, and the old mode |
| `trial/deploy/cursor-desktop/` | Scripts for a second, private Hyprland on 480 (own socket, own D-Bus session, cursor plane on), to test without touching 480's main desktop |
| `patches/` | Patches we carry for other projects (aquamarine: Hyprland headless on a render device, and a cursor plane for the headless output; PipeWire 1.4: pipewiresrc follows a format change); `aquamarine-0.16-*` for 480's 0.57.2, the unnumbered ones for 0.11.0 (0.55.2) |
| `trial/deploy/hypr-057/` | Hyprland 0.57.2 for container 480: `build.sh` (every component from source into `/opt/hypr-057`), the main unit, Lua config and portal drop-in, `hyprland-switch`, and the scripts for a private test desktop and its benchmarks |
| `trial/resize.py` | Screen size follows the viewer's window, host side: which viewer's size is in force, the limits, Hyprland's IPC for 0.55 and 0.57 (`test_resize.py`) |
| `trial/resize.js` | The page's side: reports its video area in device pixels, shows the picture pixel for pixel when it is this window's size, times each change |
| `trial/render.js`, `trial/render-worker.js` | How the page shows frames: `?render=canvas` draws each decoded frame on a desynchronized 2D canvas, `?render=worker` decodes and draws in a worker; the default stays the `<video>` (`docs/baseline.md`, "Showing frames") |
| `trial/probe-worker.js` | The input-delay test's spot check on copies of decoded frames, off the page's thread |
| `tools/render-test.mjs`, `tools/render-calibrate.mjs` | Compares the render modes in a test Chrome, alternating, with a second window that captures the first to time when Chrome hands each picture to Windows; the calibration times that step alone |
| `tools/resize-test.mjs` | Screen size end to end in a test Chrome: time to a picture at the new size, frame gaps, keys and pointer during a change, CPU, two viewers, sharpness against `grim` |
| `trial/deploy/pipewire-gst/build.sh` | Builds PipeWire 1.4's pipewiresrc with `patches/pipewire-1.4-gst-renegotiation.patch` into the user's GStreamer plugin folder |
| `trial/motion_bench.py` | Host cost and frame rate while the pointer moves all the time (`host_bench.py` measures a still screen) |
| `trial/signed_in.py` | Signs the host test tools in (`--password-file`) |
| `trial/sender_ws.py` | Host program, WebCodecs version: capture, encode, frames over a WebSocket, host-side timing |
| `trial/webcodecs.html` | Its Chrome page: WebCodecs decode, display through a track generator, timing meter |
| `trial/flow_control.py` | Bitrate and frame skipping from the page's per-frame acknowledgements (`test_flow_control.py`) |
| `trial/key_frames.py` | Which requests for a key frame the encoder gets: no storms of them on a small link (`test_key_frames.py`) |
| `trial/test_flow_sim.py` | The whole loop (frame gate, encoder, flow control, key frames, a link with a queue, the page) against simulated links too small for the stream; `-v` prints each second |
| `trial/rate_trim.py` | Keeps a VA encoder's real output at its target: corrects for the real frame rate and for pictures that overshoot (`test_rate_trim.py`) |
| `trial/frame_gate.py` | Flow control for a VA encoder: leaves frames out before it instead of changing its bitrate, which restarts its rate control (`test_frame_gate.py`) |
| `trial/refine.py` | Still screen: drops the capture's repeats, passes a few as refinement frames to sharpen the last picture, then sends nothing (`test_refine.py`) |
| `trial/idle_boost.py` | A higher bitrate ceiling for flow control while the viewer gives no input (`test_idle_boost.py`) |
| `trial/filler.py` | Takes the encoder's filler data (constant-bitrate padding) out of each frame before it is sent (`test_filler.py`) |
| `trial/refine_bench.py` | What repeating a still picture into an encoder does to its quality, frame by frame, and whether a setting change restarts it |
| `tools/still-test.mjs`, `trial/still_compare.py` | Still-screen test: page screenshots in a test Chrome at the host's pixels, the host's `grim` shot, PSNR and SSIM between them |
| `tools/chroma-page.html` | A page of fine coloured detail that 4:2:0 cannot carry |
| `tools/pan-page.html` | A photo-like picture panning at the display's rate, paused and played through a `cmd.txt` beside it (a stand-in for film); `?grain=1` adds grain that changes every frame, `?band=1` a black band for the input test |
| `trial/link_watch.py` | What really leaves the network interface each second, and the shaper's queue, for tests on a capped link |
| `tools/congestion-run.sh`, `congestion-test.mjs`, `congestion-report.mjs` | One run with the link capped mid-stream: sender, link and viewer logged each second, then lined up |
| `trial/datagram_transport.py` | Video over WebTransport datagrams: QUIC server, packets with XOR parity, the `heliostat-steady` window (`test_datagram_fec.py`) |
| `trial/datagram.js` | The page's side: rebuilds frames from datagrams, hands them on in order, acknowledges or gives up each; sends input as datagrams |
| `trial/audio_stream.py` | Desktop sound: capture through PipeWire's PulseAudio interface, Opus in 10 ms packets, the click player for the audio delay test (`test_audio_stream.py`) |
| `trial/audio.js`, `trial/audio-worklet.js` | The page's sound: packets in order, WebCodecs decode, playback from an adaptive buffer on the audio thread, the audio delay test |
| `trial/audio_host_probe.py` | The host's own sound delay: a click played into the output until the capture sees it |
| `trial/input_datagrams.py` | Applies input that arrives as datagrams in order and once each (`test_input_datagrams.py`) |
| `trial/sender.py` | Host program, WebRTC version, kept for comparison |
| `trial/index.html` | Its Chrome page |
| `trial/mutter_capture.py` | Screen capture on GNOME through Mutter's own interface, no permission dialog (`--capture mutter`; the WebRTC sender always uses it) |
| `trial/codec_bench.py` | GPU encoders compared on the same drawn clips: encode time, frame sizes, PSNR and SSIM; writes the streams for `tools/codec-decode.mjs` (Run 22) |
| `tools/codec-decode.mjs` | Times WebCodecs decoding of those streams in a test Chrome on this PC |
| `tools/chroma-page.html`, `tools/chroma-picture.mjs` | The 4:4:4 test picture (small coloured text, code, one-pixel colour strips, a photo) and the script that renders it in a test Chrome |
| `tools/chroma-decode.mjs` | What Chrome decodes in 4:4:4 through WebCodecs, how fast, and whether full colour reaches the screen |
| `trial/chroma_bench.py` | 4:2:0 against 4:4:4 on that picture: quality in RGB, encode time and CPU per encoder; `--compare` scores a viewer's frame against a host screenshot |
| `tools/chroma-test.mjs` | `--chroma 444` end to end in a test Chrome: codec, colour detail, the frame on show, decode and host timings |
| `tools/test-chrome.mjs` | Starts every test Chrome: its own profile, clipboard allowed for every site, muted, keeps drawing when covered |
| `README.md` | What Heliostat is, what is in and out of scope, the gaming bar (beat Wolf), open questions |
| `docs/ROADMAP.md` | Features ranked by payoff against effort |
| `docs/baseline.md` | Measurements. Every optimization adds a before and after number here. |
| `docs/components.md` | The newest release of each component, against what Arch and Debian 13 package and what the Arch host runs |
| `trial/deploy/arch/` | The Arch host, container 9806: `rebuild.sh` makes it from the template in one command, `setup.sh` installs and builds everything on it, `compare.sh` measures two hosts back to back |
| `trial/deploy/hypr-057/` | Hyprland 0.57.2 built from source on Debian 13 (480), its Lua config and main unit |
| `tools/reference/` | Script for the Sunshine-to-Moonlight reference measurement |
| `tools/screen-delay.mjs`, `tools/win-input.ps1` | Input to screen for any client window: moves the PC's real mouse with SendInput and times the change in a capture of the window. Measures Heliostat in Chrome and Wolf in Moonlight the same way |

## Run the trial

Sign-in: `sender_ws.py` serves HTTPS and needs a password. Set it once on the host with `python3 sender_ws.py
--set-password` (it asks twice; only a scrypt hash is kept, in `~/.config/heliostat/auth.json`). Without
`--cert`/`--key` it makes a self-signed certificate in `~/.config/heliostat/tls/` on first start, which browsers warn
about. `--insecure-http` turns TLS off, only for testing through an SSH forward to `localhost`; the sender refuses it
unless `--bind` is a loopback address. `--set-password` also signs every browser out, and a running sender closes
their streams within 3 s (it notices both files change); sign-in attempts are checked one at a time, scrypt off the
event loop. The page's inline script is allowed by its hash in the security policy, computed when the sender starts:
after changing `webcodecs.html`, restart the sender or the page will not run. The GPU container has a
generated test password in `~dev/.config/heliostat/test-password`; never print it. `tools/browser-check.mjs` signs in
and streams in a separate test Chrome. Every tool that opens a test Chrome starts it with `startChrome` from
`tools/test-chrome.mjs`, never with its own `spawn`: that allows the clipboard in the profile and through DevTools for
every site, so no permission prompt ever appears on the owner's screen (owner, 3 Dec 2026). The host test tools (`host_bench.py`, `host_probe.py`, `motion_bench.py`) sign in
with `--password-file`; run a second sender for them with `--insecure-http --bind 127.0.0.1 --port 8083` after
`systemctl --user stop heliostat`, and start the service again afterwards. The clipboard test has its own sender setup in 480: code in
`~dev/trial-clipboard`, port 8086, `--config-dir ~dev/.config/heliostat-clipboard` (a generated test password in
`test-password` there; never print it).

There are two senders with the same capture and encoder. The WebCodecs one is the current direction; the WebRTC one is
kept for comparison.

WebCodecs over a WebSocket (`sender_ws.py`, `webcodecs.html`). WebCodecs only runs on a secure page, so Chrome
reaches it through an SSH port forward to `localhost`. In the dev VM:

```sh
cd ~/trial && python3 sender_ws.py --port 8082 --capture mutter
```

(The VM's desktop is GNOME, where the portal would wait for a permission dialog nobody can click, so the VM uses
`--capture mutter`. The GPU container runs Hyprland and uses the default, `--capture portal`.)

On the Windows PC, keep this running, then open `https://localhost:8082/` in Chrome and sign in (or start the sender with `--insecure-http` and use `http://`):

```powershell
ssh -F C:/Hyper-V/heliostat-dev/ssh_config -N -L 127.0.0.1:8082:127.0.0.1:8082 heliostat-dev
```

WebRTC (`sender.py`, `index.html`): run `python3 sender.py --port 8080` in the VM and open
`http://heliostat-dev.mshome.net:8080/`. Add `?lowlatency=0` to turn the low-latency settings off.

Both pages show a meter in the top left, and the same numbers are in `window.heliostat` for scripts.

Input: the WebCodecs page sends mouse and keyboard to the host while the video has focus (click it first). "Lock
mouse (raw)" sends raw relative motion; "Fullscreen + keyboard lock" passes shortcuts like Alt+Tab to the host.
"Measure input delay" runs the input-to-display test (`docs/baseline.md`, Run 8). On the host, input needs
`python3-pywayland` and `python3-xkbcommon`, and `--wayland-display` naming Hyprland's socket when the sender is not
started from inside the session (`serve.sh --wayland-display wayland-1` on the GPU container). Held keys and
buttons are let go when the page has been silent for 2.5 s (it sends `alive` every half second), when its datagram
session closes, and when the socket closes. A datagram may carry input only; an input event that fails is counted
as applied, so it cannot hold up the ones after it.

Local cursor: off by default. With `--cursor local` on the sender and `?cursor=local` on the page, the capture leaves
the cursor out and the browser draws it: `cursor.py` sends the cursor's picture and hotspot when it changes, and the
page sets it as the video's CSS cursor, so the PC's own pointer is the remote pointer and moves with no network
delay. With "Lock mouse (raw)" the page draws the picture itself at the host's reported position plus the motion sent
since. It needs Hyprland started with `AQ_HEADLESS_CURSOR_PLANE=1` and the aquamarine build with
`patches/aquamarine-headless-cursor-plane.patch`; without those the cursor stays in the video and the page gets
"hidden". A screen cast has one cursor mode for its whole life, so local-cursor viewers share a second kept
cast beside the usual one (`capture_keeper.py`); it opens when the first of them comes. 480's main desktop (0.57.2) has the
patch but starts with `AQ_HEADLESS_CURSOR_PLANE=0`, so the cursor stays in the video there. `window.heliostat.measureCursorDistance()` and
`measureShapeChange()` are the measurements (Run 29); "Measure input delay" only works with the cursor in the video.

Screen size: the host's screen follows the viewer's window, so the picture is shown pixel for pixel. The page sends
its video area in device pixels when it connects and 400 ms after the window last changed size (fullscreen and zoom
included); the sender sets Hyprland's output to that size, rounded down to even numbers, between `--resize-min`
(320x240) and `--resize-max` (3840x2160), keeping refresh rate, position and scale. The most recent viewer to connect
or resize wins; the others get the picture scaled to their window. `--resize auto` (the default) turns it on only when
pipewiresrc can follow a size change of the cast: PipeWire 1.5.81 or later, or 1.4 with our patch, built and installed
for the user that runs the sender with `sh trial/deploy/pipewire-gst/build.sh patches/pipewire-1.4-gst-renegotiation.patch`
(needs `gcc pkg-config curl patch libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev libpipewire-0.3-dev`),
and only with xdg-desktop-portal-hyprland 1.4.x: 1.5.0 (Arch) freezes the picture at the first size change.
`--resize on` forces it (with stock 1.4 each change then ends the cast and opens a new one), `--resize off` and
`?resize=0` on the page turn it off. `window.heliostat.resize` has the state and the time of each change.

Datagrams: video goes over WebTransport datagrams by default (`--no-datagrams` turns it off), on UDP at the web
server's port number, so the page's `connect-src 'self'` allows it. The page gets a one-time token over its signed-in
WebSocket. `?transport=websocket` on the page keeps video on the WebSocket. `--quic-congestion reno` swaps the steady
window for QUIC's usual algorithm, which throttles on random loss (Run 17). Input goes as datagrams too while the
session is open: each carries the pointer's latest state and every unacknowledged key, button and wheel event, resent
every 20 ms until the host acknowledges. `?input=websocket` keeps input on the WebSocket.

Sound: on by default (`--no-audio` turns it off). The sender records the monitor of the desktop's default output
(`--audio-device`), so whatever an app plays is what the viewer hears; a host with no sound card has PipeWire's
"Dummy Output", which works. Opus at `--audio-bitrate` (96 kbit/s), 10 ms packets, sent as datagrams with a copy of
the packet two before in each, or over the WebSocket. Chrome plays sound only after a click or key press on the page
(the meter says so); test Chromes get `--autoplay-policy=no-user-gesture-required` and `--mute-audio`, so tests
make no sound on the PC (the owner asked). `?audio=0` on the page turns it
off. `window.heliostat.measureAudioDelay()` runs the audio delay test (Run 21).

Clipboard: text copied on the remote desktop can be pasted on the viewer's PC and the other way round, on by
default (`--no-clipboard` on the sender, `?clipboard=0` on the page). Text only, at most 1 MiB each way; larger
copies are refused and the meter says so. Messages go over the signed-in WebSocket. Chrome lets a page read the
clipboard only while it has focus and after the user allows it: the page asks once, and if that is not answered
the meter says what is missing and an "Allow clipboard" button asks again. Copying from the remote desktop works
without that permission. The PC's clipboard is sent to the host whenever the page gets focus and it has changed,
as a remote desktop client does, so anything copied on the PC (a password too) reaches the host's clipboard once
the tab is in front. It needs Hyprland (or another compositor with `ext-data-control-v1`) and `python3-pywayland`;
the tests need `wl-clipboard` on the host. `window.heliostat.clipboard` has its state and timings.

Full colour (4:4:4): off by default. With `--chroma 444` on the sender and `?chroma=444` on the page, the viewer
gets H.264 High 4:4:4 from x264, colour at full resolution, which keeps small coloured text sharp
(`docs/baseline.md`, "4:4:4 chroma"). Other viewers of the same sender get the usual stream. No GPU here encodes
4:4:4 (no AMD GPU does), so it costs about a CPU core while the screen moves at 1080p: use `--preset ultrafast`
with it. Chrome decodes it in software, about 2 ms a frame. The cast is converted on the GPU with GL, which needs
`gstreamer1.0-gl`; 4:4:4 viewers share a kept cast of their own, like local-cursor viewers, and a viewer asking for
both gets the local cursor and 4:2:0.

Still screen: on by default (`--no-refine` on the sender, `?refine=0` on the page). The capture repeats a still
screen's last frame every keepalive; `refine.py` drops those repeats, passes some as refinement frames 150 ms after
the last change so the encoder sharpens the picture, and stops after a few (when they come out small, alternate, or
after 3 s). Then nothing is sent until the screen changes; the host's report every second keeps the page's link
alive. The sender also strips the encoder's filler data (`--no-strip-filler` keeps it). The host report's `refine`
has the state and counts, `fillerKbps` what was stripped. Measurements: `docs/baseline.md`, "Still screen".

Idle boost: on by default (`--no-idle-boost` turns it off; needs flow control, so `--no-adapt` turns it off too).
After 5 s with no pointer, key, button or wheel input from a viewer (WebSocket or datagram), with the picture
moving and flow control clear for 5 s, `idle_boost.py` raises flow control's ceiling to `--boost-bitrate` (default
twice `--bitrate`) in one step. Input that goes on for 2 s (gaps under 1 s) ends it, and so does any flow control
cut (the next try then waits 60 s, doubling); a single click or nudge does not, because ending it is an encoder
restart whose key frame (about 400 KB) would land right behind the first input. `--boost-drop input` ends it on
the first input instead, for comparison. The host report's `boost` has the state; the page's meter shows "boosted
to". Measurements: `docs/baseline.md`, "Idle boost". `window.heliostat.measureInputDelay(count, settleMs)` waits
`settleMs` before each probe, so each is the first input after an idle stretch.

Unit tests: `python3 -m unittest discover -s trial -p "test_*.py"` from the repo's top folder runs all of them. Run
it on the VM or the GPU container; on the Windows PC the files that need `aioquic` or `python3-gi` fail to load and
one cursor theme test fails; the rest pass.

Packages it needs on Debian 13: `gstreamer1.0-tools gstreamer1.0-plugins-base gstreamer1.0-plugins-good
gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly gstreamer1.0-nice gstreamer1.0-pipewire python3-gi
python3-gst-1.0 gir1.2-gst-plugins-bad-1.0 python3-aiohttp python3-aioquic pipewire-pulse` (sound is captured through
PipeWire's PulseAudio interface). `--chroma 444` also needs `gstreamer1.0-gl`, and `trial/chroma_bench.py` needs
`gstreamer1.0-libav` (CPU decoders); container 9803 has both, the other clones do not.

## Dev VM

`heliostat-dev` is a Hyper-V VM on the owner's Windows PC, kept in `C:\Hyper-V\heliostat-dev`. Debian 13, 6 virtual
CPUs, 8 GB RAM, 40 GB disk, no GPU. It is separate from the `fleet-*` VMs, which belong to another project.

- Start and stop it from PowerShell: `Start-VM heliostat-dev`, `Stop-VM heliostat-dev`. Shut it down when idle.
- Connect: `ssh -F C:/Hyper-V/heliostat-dev/ssh_config heliostat-dev` (user `dev`, key `~/.ssh/heliostat_dev`).
- From Windows it is reachable as `heliostat-dev.mshome.net`. Its IP address changes when it restarts.
- The VM has no Forgejo login. Copy files in with `scp -F C:/Hyper-V/heliostat-dev/ssh_config`.
- `gnome-headless` (a `systemctl --user` service, starts on boot) is GNOME Shell 48 with no monitor and a 1920x1080
  virtual screen, on Wayland display `heliostat-0`.
- Also installed but switched off: `sway-headless` and `sunshine-dev` (an unmodified Sunshine build in `~/heliostat`),
  used for the reference measurement. Sunshine's test login is in `~/.config/heliostat-dev-creds` in the VM. Do not
  print it.

## Containers are on demand (owner, 3 Dec 2026)

No VM or container for Heliostat is permanent, and none is live: nothing and nobody depends on one being up. Start
the ones a task needs, stop them when the task is done (`ssh proxmini pct shutdown <id>`, `Stop-VM`), and leave
`onboot 0`. A service inside one (the sender, the desktop, the certificate timer) runs only while its container is
up. "Main desktop" and "the sender service" below mean the ones that start with container 480, not a service in
use. Before stopping a container someone else may be using (another session's test unit, a shaper), check its
running units first.

## GPU test container (proxmini)

For anything that needs a GPU, use container 480 `heliostat-gpu` on the owner's Proxmox host `proxmini`, or a test
container. Heliostat has no users yet, so nothing on 480 is live: test there freely (owner, 3 Dec 2026). Proxmini
also runs the owner's other services (container 420 `llm` uses the same GPU): touch only Heliostat's own guests,
480 and the test containers below, and nothing on the host itself beyond what this file allows.

Test containers (owner, 3 Dec 2026: use as many VMs and containers on proxmini as it can carry). 9801 to 9805
`heliostat-test-1` to `-5` are clones of 480 made on 1 Dec 2026 (Hyprland 0.55.2 in `/opt/aq-rn`, 4 cores, 3 GB,
tag `heliostat-test`, no Tailscale), reached as root on the LAN with the same key, addresses in the SSH config
(`heliostat-test-1` and so on; DHCP, so check `ssh proxmini pct exec <id> -- hostname -I` if one fails). New ones
may be cloned from 480 with IDs from 9806 up and the same tag. Proxmini has 16 threads and about 15 GB free with
420 running, so run three or four test containers at once, and stop them when idle. They share one GPU, so a
timing measurement taken while another container encodes is noisy: take before and after back to back, and note
what else was running.

- Debian 13, 8 cores, 8 GB RAM, 24 GB disk, LAN address 192.0.2.13 (DHCP). Radeon 780M shared in through
  `dev0: /dev/dri/renderD128,gid=992` (992 is the container's `render` group). Starts only when asked (`onboot 0`).
- Start and stop it from this PC: `ssh proxmini pct start 480`, `ssh proxmini pct shutdown 480`. Stop it when idle.
- Connect: `ssh -F C:/Hyper-V/heliostat-dev/ssh_config heliostat-gpu` (root, same key as the dev VM). Run the trial
  as user `dev`: `sudo -u dev ~/trial/serve.sh --encoder va` (or `--encoder x264`), then forward port 8082 to
  `localhost` on this PC as for the VM and open it in Chrome.
- The desktop is Hyprland 0.57.2 (since 3 Dec 2026): `hyprland-headless`, a `systemctl --user` service of `dev`,
  enabled, starting the patched build in `/opt/hypr-057` with the Lua config `~/.config/hypr/hyprland-057.lua` and the
  0.57 portal (drop-in `xdg-desktop-portal-hyprland.service.d/hypr-057.conf`). Built by
  `trial/deploy/hypr-057/build.sh` with GCC 16 from `/opt/gcc-16` (build only); copies of the unit, config and drop-in
  are beside it. The way back to 0.55.2 (`/opt/aq-rn`, `hyprland-rn.conf`) is one command, as `dev`:
  `~/.local/bin/hyprland-switch 055` (`057` switches forward again); both units are kept as
  `hyprland-headless.service.055` and `.057` in `~dev/.config/systemd/user/`. A snapshot `pre-hypr057` of 480 exists. `gnome-headless` is still installed but disabled; the two
  services conflict, so start one or the other. Both draw on the GPU. `vainfo --display drm` shows the encoders:
  H.264, HEVC and AV1.

### On the tailnet

Container 480 is on the owner's tailnet as `heliostat-gpu` (100.64.0.10). Heliostat is at
`https://heliostat-gpu.example.ts.net:8082/` from any of the owner's tailnet devices, and nowhere else.

- `heliostat` (a `systemctl --user` service of `dev`, enabled) runs `sender_ws.py --bind 127.0.0.1` with the tailnet
  certificate. Since 30 Nov 2026 (owner's choice after Run 13) it uses the GPU encoder (`--encoder va`) at up to 16
  Mbit/s (`--bitrate 16000`, so a frame at 120 fps gets the data it had at 8 Mbit/s and 60 fps), and Hyprland's output
  and the portal's cap run at 120 Hz (`hyprland-057.lua` monitor lines, `max_fps` in `xdph.conf`). The 60 Hz and x264
  versions are kept beside them as `.60hz` and `.x264`. Listening on 127.0.0.1 keeps it off the LAN; Tailscale still
  reaches it.
- Since 30 Nov 2026 (owner's choice after Run 22) it sends HEVC (`--codec hevc`) to any Chrome that can decode it and
  H.264 to the rest; `?codec=h264` on the page asks for H.264. The H.264-only versions of the unit, `sender_ws.py` and
  `webcodecs.html` are kept beside them as `.h264`.
- The sender rereads its sessions file and password within a second of a change, so a session made from outside
  (for a test Chrome) works without a restart. Test senders still use a separate `--config-dir`
  (`~dev/.config/heliostat-test`), so a test never signs anyone else out.
- The certificate is Let's Encrypt via `tailscale cert`, in `~dev/.config/heliostat/tls/tailnet.{crt,key}`.
  `heliostat-cert.timer` renews it daily if needed and restarts the sender when it changes. `dev` is Tailscale's
  operator, which allows that without root.
- The container has no `/dev/net/tun`, so `tailscaled` runs with `--tun=userspace-networking` (in
  `/etc/default/tailscaled`). Consequences: every tailnet visitor reaches the sender as 127.0.0.1, so the per-address
  sign-in limit acts as one shared limit. UDP (the WebTransport datagrams) does get through in this mode, so no tun
  device is needed.
- The owner sets his own password with one command from his PC:
  `ssh -t proxmini pct exec 480 -- su - dev -c /home/dev/.local/bin/heliostat-set-password`
- `/etc/hosts` in the container maps the tailnet name to 127.0.0.1, so `auth_test.py` can check the real
  certificate from inside it.
- Copies of the service, timer and scripts are in `trial/deploy/`.

### Testing bad connections

- `trial/netem.sh <profile>` (as root in container 480) shapes outgoing traffic on eth0: `wifi`, `cable`, `mobile`,
  `bad`, `burst`, `slow`, `tight`, `spike`, `open`, `squeeze`, `off`. It needs `sch_netem` loaded on proxmini (`ssh proxmini modprobe
  sch_netem`; the owner allowed this for tests on 30 Nov 2026; unload with `modprobe -r sch_netem` after). `IN=1`
  shapes incoming traffic (input) the same way through an ifb device (`IN=only`: incoming alone), which also needs `ifb numifbs=0`, `act_mirred`,
  `cls_matchall` and `sch_ingress` loaded on proxmini (unload them after too). Shaping
  slows everything to and from 480, SSH included, so tell any other session using 480 first.
- Run `netem.sh status` before measuring anything on 480: on 3 Dec a shaper (`delay 15ms rate 20Mbit`) was found
  left on eth0 by an earlier session, adding 15 ms to everything including the sender service.
- Only `slow` (4 Mbit/s) and `tight` (1.5 Mbit/s) limit bandwidth. `netem.sh squeeze <rate> [before] [hold] [after]`
  caps the rate in the middle of a stream and lifts it again, keeping the queue across each change (a netem change
  that names no rate keeps the old one, so "no cap" is `rate 1gbit`). netem's queue here holds 1000 packets and
  dropped none in any capped run: frames the page gives up on a capped link are late, not lost.
- `tools/congestion-run.sh` (`S=<scratch> LABEL=x RATE=4mbit`) does one such run against a test sender on 8085
  (unit `heliostat-congestion`, from `~dev/trial-congestion` with its own `--config-dir`), with `link_watch.py` and
  the shaping as transient units so nothing is typed over SSH while the link is capped;
  `tools/congestion-report.mjs <scratch>/runs/<label> --rows` prints it second by second. The sender's
  `--stats-log` writes its figures each second.
- `congestion-run.sh` runs against a test container over the LAN too (`SSH_HOST=heliostat-test-1`, `URL`, `TLS=""`,
  `BIND=0.0.0.0`, `CHROME_ARGS` with the certificate's hash and `--webtransport-developer-mode`; header of the
  script), with `RATE=profile:<name>` for a whole run under one `netem.sh` profile, and `TRIAL` naming the copy of
  `trial/` to run, so before and after can run back to back from two copies. Full-screen YouTube in Firefox on a
  test container needs the film page and Firefox set up as on 480 ("Real video on the desktop").
- `tools/net-profiles.sh` takes `TRIAL`, `UNIT`, `PORT` and `CONFIG` to use another copy of `trial/` than the one in `~/trial`.
- `tools/net-profiles.sh` runs profiles in two or more modes (`MODES="--no-datagrams|--datagrams"`, default flow
  control off and on) against a test sender on 8084 (a transient user
  unit `heliostat-test`, so SSH returns at once), each scored by `tools/net-test.mjs` in a test Chrome with a session
  cookie. `tools/net-watch.mjs` prints the page's link figures every 2 s, for watching drops and reconnects.
- Starting a background process over `ssh ... bash -s <<EOF` hangs SSH even with output redirected; use
  `systemd-run --user` instead.

### Real video on the desktop

- 480 has `firefox-esr`, `grim` (screenshots), `wtype` and `wlrctl` (Debian packages, 30 Nov 2026). Start Firefox
  through Hyprland: `hyprctl dispatch exec "firefox-esr --profile <dir> --kiosk <url>"`, with
  `HYPRLAND_INSTANCE_SIGNATURE` set to the running instance (the one `hyprctl monitors` answers on; it changes when
  Hyprland restarts). A `user.js` in the profile with `media.autoplay.default` 0 lets YouTube play by itself.
- YouTube refuses an embed URL opened on its own (error 153). For full-screen video, serve a one-line page on
  127.0.0.1 holding a 100vw x 100vh iframe of `youtube.com/embed/<id>?autoplay=1&mute=1`; in kiosk mode neither
  `f` through `wtype` nor a double-click through `wlrctl` made the watch page's player go full screen.
- Check the video is still playing before trusting a run (two `grim` shots a second apart differ, `pgrep firefox`):
  a Hyprland crash takes Firefox with it and the desktop falls back to the foot terminal's clock (57 fps).

## Wolf container (9807 `heliostat-wolf`)

For the gaming bar (`README.md`): Wolf streaming to Moonlight on the same host, GPU and link as Heliostat. Made on
4 Dec 2026 (owner's choice: Wolf without gamepads first). Wolf is MIT licensed.

- A privileged container (Wolf runs its apps as Docker containers and does not support unprivileged LXC), `nesting=1`,
  Debian 13, 6 cores, 6 GB, 32 GB on `local-zfs`, DHCP on `vmbr0`, `onboot 0`, tag `heliostat`. Only the render node
  is passed in: `dev0: /dev/dri/renderD128,gid=993` (in a privileged container the host's `render` gid). No
  `/dev/uinput` or `/dev/uhid`, so no gamepads; mouse and keyboard work without them. Nothing on proxmini itself was
  changed for it. Proxmini has `/dev/uinput` and `/dev/uhid` already; passing them in (for gamepads) is the owner's
  call, since a virtual device made there is visible to the host.
- Connect: `ssh -F C:/Hyper-V/heliostat-dev/ssh_config heliostat-wolf` (root, the same key; LAN address by DHCP).
  Start and stop with `ssh proxmini pct start 9807` and `pct shutdown 9807`.
- Docker from Debian (`docker.io`). Wolf is the container `wolf`, made with
  `docker run -d --name wolf --network=host -e WOLF_RENDER_NODE=/dev/dri/renderD128 -v /etc/wolf:/etc/wolf:rw -v /var/run/docker.sock:/var/run/docker.sock:rw --device /dev/dri/ ghcr.io/games-on-whales/wolf:stable`;
  after the container starts again, `docker start wolf`. Its config is `/etc/wolf/cfg/config.toml` (Wolf's default
  beside it as `.orig`), with Wolf's Firefox app copied into the first profile so Moonlight lists it.
- Wolf's own encoder settings on the 780M (its defaults): `vah265enc`/`vah264enc` in constant bitrate with
  `cpb-size` from its VBV buffer setting, `min-qp=20`, `target-usage=6`, slices, no B-frames, one reference frame, key frame
  every 1024; a fixed bitrate for the whole stream.
- Moonlight 6.1.0 on this PC is paired with it. To pair again: `Moonlight.exe pair <address> --pin 1234`, then Wolf
  logs a line "Insert pin at http://<address>:47989/pin/#<secret>"; POST `{"pin": "1234", "secret": "<secret>"}` to
  `/pin/` there.
- Stream as for the measurements: `"C:\Program Files\Moonlight Game Streaming\Moonlight.exe" stream <address> Firefox
  --resolution 1920x1080 --fps 120 --bitrate 16000 --video-codec HEVC --display-mode windowed --absolute-mouse
  --no-vsync --no-frame-pacing`. The window is titled "Wolf - Moonlight"; `--performance-overlay` adds Moonlight's
  figures (it showed 119.88 fps from the network). The first start of an app pulls its image (Firefox: 1.9 GB).
- `tools/screen-delay.mjs` measures it (`moonlight "Wolf - Moonlight"`) and Heliostat (`heliostat <url> <password-file>
  <spki>`) the same way. It moves the PC's real mouse: nobody may touch the mouse while it runs.

## Arch host (container 9806 `heliostat-arch`)

The newest release of every component (owner, 3 Dec 2026), on Arch Linux; `docs/components.md` has the versions.
Made on 3 Dec 2026 from proxmini's `archlinux-base_20260420-1_amd64.tar.zst`: unprivileged, nesting, 8 cores, 4 GB,
24 GB on `local-zfs`, DHCP on `vmbr0`, the GPU as `dev0: /dev/dri/renderD128,gid=987` (987 is Arch's `render`
group, not Debian's 992), `onboot 0`, tag `heliostat`, no Tailscale. Heliostat has no users, so test on it freely.

- Connect: `ssh -F C:/Hyper-V/heliostat-dev/ssh_config heliostat-arch` (root, the same key). Its LAN address comes
  from DHCP; `rebuild.sh` rewrites the `HostName` in the SSH config. Start and stop it with `ssh proxmini pct start
  9806` and `pct shutdown 9806`.
- Rebuild from scratch: `FORCE=1 trial/deploy/arch/rebuild.sh` from the repo's top folder in Git Bash (about 25
  minutes, mostly Python). It destroys only a container named `heliostat-arch`. `CT=9807 NAME=heliostat-arch-2`
  makes a second one. After a change to `trial/`, `trial/deploy/arch/push.sh` copies the repo to
  `/opt/heliostat-repo` and `setup.sh trial` installs it for `dev`.
- From Arch's packages: Hyprland 0.57.2 and its libraries, the portals, PipeWire, WirePlumber, GStreamer, Mesa,
  libva. Built into `/opt/heliostat` (never over Arch's files): aquamarine with both our patches
  (`/opt/heliostat/aquamarine/lib`, loaded by the Hyprland unit through `LD_LIBRARY_PATH`), Python 3.15
  (`/opt/heliostat/bin/python3`; Arch has 3.14) with the trial's packages from PyPI and gst-python built for it.
- User `dev` runs `hyprland-headless` (Arch's `/usr/bin/Hyprland`, `~/.config/hypr/hyprland.lua`, a 1920x1080
  120 Hz headless output on the 780M, cursor plane on: `AQ_HEADLESS_CURSOR_PLANE=1`), the portals with the screen
  picker and the crash-recovery drop-ins, and `heliostat`: the sender on Python 3.15, plain HTTP on
  127.0.0.1:8082, `--cursor local`, `--config-dir ~/.config/heliostat-arch` (generated test password in
  `test-password` there; never print it). Reach it with an SSH forward:
  `ssh -F C:/Hyper-V/heliostat-dev/ssh_config -N -L 127.0.0.1:8092:127.0.0.1:8082 heliostat-arch`, then
  `http://localhost:8092/`.
- Without Tailscale it has no real certificate, and its sender runs plain HTTP, which offers no datagrams, so video
  and input go over the WebSocket. With HTTPS and a self-signed certificate a test Chrome gets datagrams only when
  started with `--webtransport-developer-mode` (see below).
- `setup.sh film` adds Firefox and `~dev/.local/bin/film-start`, which shows the same full-screen YouTube page as
  480 (`film-start stop` ends it). `trial/deploy/arch/compare.sh` measures 480 and 9806 back to back
  (`docs/baseline.md`, "Newest components on Arch"): the two stacks cost the same on the host.
- On this stack (Hyprland 0.57.2, xdg-desktop-portal-hyprland 1.5.0, PipeWire 1.6.12) changing the headless
  output's size stalls every screen cast of it for good (the resize session found this on 3 Dec); restart the
  sender afterwards.

## Things learned the hard way

- PipeWire's session manager links a client to a node by the node's serial number, not the id that GNOME or the
  portal announces. Look the serial up (`node_serial` in `mutter_capture.py`).
- `pipewiresrc` must have video caps downstream or the link is refused with "target not found".
- `x264enc` shifts timestamps by 1000 hours. To time a frame through the pipeline, convert timestamps with the pad's
  segment (`stage_probe` in `sender.py`).
- In Python, keep the reply of `create-offer` in a variable while using the offer inside it, or the offer is freed.
- The wlroots portal (xdg-desktop-portal-wlr 0.7.1) only works with GPU buffers, so it fails on a GPU-less sway. It
  also offers no cursor-as-metadata mode. GNOME's capture works without a GPU.
- Stock GStreamer 1.26 has no part for WebRTC's playout-delay extension, and Debian 13 does not package the newer
  Rust WebRTC parts (`webrtcsink`).
- `pkill -f "python3 sender.py"` over ssh kills the ssh command itself, because the pattern is in its own command
  line. Write the pattern so it does not match itself: `pkill -f "sender_ws[.]py"`.
- Chrome's WebRTC receive path adds about 17 ms between a frame arriving and being shown, even with the jitter buffer
  target at 0. WebCodecs into a `MediaStreamTrackGenerator` takes about 1 ms (`docs/baseline.md`, Run 4).
- With a track generator, `requestVideoFrameCallback`'s `mediaTime` is the `VideoFrame`'s timestamp in seconds, which
  is how a displayed frame is matched to its arrival.
- Host timings from the GPU-less VM are not representative: the same pipeline took 11 to 15 ms there and about 4 ms
  on real hardware. Measure host changes on `heliostat-gpu`.
- `vah264enc` accepts `key-int-max` up to 1024; a larger value is ignored with only a warning. The VA encoders on
  the 780M (checked 3 Dec 2026) offer constant bitrate, VBR, constant QP and QVBR; the sender uses constant bitrate. No
  lossless profile (H.264 baseline, main, high; HEVC main, main 10; AV1 profile 0).
- On the 780M a VA encoder in constant bitrate gives each frame bitrate / the caps' frame rate. The capture's caps
  say `framerate=0/1, max-framerate=120/1`, so it budgets for 120 and sends bitrate x (real fps / 120): full-screen
  video captured at about 80 fps went out at two-thirds (Run 24). It also sends about half for its first
  2 seconds, and pictures with large flat areas overshoot by 20 to 30 percent. Measure a bitrate over 10 s or more,
  never a 3 s clip (Run 22 did; Run 23). `rate_trim.py` corrects for all three.
- Every change of the VA encoder's bitrate starts a new sequence (GStreamer sends rate control settings only at a
  sequence start): a key frame, and the rate control starting over, sending about 0.6 of the budget for 1.5 s.
  `cpb-size` and `max-qp` do not help (Run 25). A key frame asked for without a bitrate change costs only a
  quarter-second. So flow control leaves frames out before the encoder (`frame_gate.py`) and changes the bitrate
  only for a big, lasting cut.
- With fewer frames encoded each frame costs more (1.2 to 1.9 times its budget at 25 to 40 fps, Run 25).
- The capture's frame rate is not the app's. A 60 fps film in Firefox gives 60 new frames a second, and the capture
  delivers 70 to 120, the rest repeats (Hyprland renders for the app's other commits). The pipeline carries 120 new
  full-screen frames a second at about 3 ms each, so nothing on the host holds video back (Run 26). Count an app's
  real frames with `WAYLAND_DEBUG=client` (its `wl_surface.attach` calls).
- Firefox runs its animation loop at 60 on Hyprland's 120 Hz output unless `layout.frame_rate` is set to 120.
- `vaav1enc` on the 780M encodes 1920x1080 as 1920x1082 and Chrome shows the two extra lines; `vaav1dec` refuses
  caps that pin the height to 1080.
- The VA encoders shift timestamps by 1000 hours, like `x264enc`.
- A test Chrome on this PC that other windows cover goes `document.visibilityState === 'hidden'`: the decoder keeps
  outputting every frame, but the video element drops them and the page's frame counts read 0. Before blaming the
  stream, check visibility and `video.getVideoPlaybackQuality()`. `net-test.mjs` and `congestion-test.mjs` start
  Chrome with `--disable-features=CalculateNativeWinOcclusion --disable-backgrounding-occluded-windows
  --disable-renderer-backgrounding --disable-background-timer-throttling`, which keeps a covered window showing
  frames (a minimized one still stops).
- On the wire the stream costs about 1.4 times the video bitrate plus 0.5 Mbit/s (error correction, packet headers,
  Tailscale; sound with the copy in each packet is about 0.3 Mbit/s of it). A 4 Mbit/s link has room for about
  2.5 Mbit/s of video. At the 500 kbit/s floor the stream is still about 1.2 Mbit/s, so a 1.5 Mbit/s link has no
  room for a key frame.
- Flow control on a link too small for the stream (`docs/baseline.md`, "Flow control on a link that is too small"
  and Run 31). What it does now, and why each part is there:
  - A cut aims at 0.85 of what the page acknowledged per second while a queue stood (`link_kbps`), not at a fixed
    share of the target, and then waits for a frame sent after it to arrive with no queue before cutting again
    (the queue the old rate built takes its time to drain). Cutting every half second meanwhile is what took the
    target from 16000 to the 500 floor in 5 s.
  - The ramp back up goes 4% a step below 0.9 of the last link rate, 2% up to 1.1 of it, and 25% beyond once the
    acknowledgements also show the link delivering more than 1.1 of it (the cap lifted). 4% near the link overshot
    it every few seconds and the queue swung to 100 to 400 ms; 25% as soon as the target alone passed 1.1 took it
    from 790 to 1270 in a second at a 1.5 Mbit/s cap, since a queue shows only an acknowledgement later.
  - Losses: two frames given up within 2 s, with no queue or draining cut to explain them, cut the target by 30%
    (at most once a second). The target at that cut becomes a ceiling, lowered by each later loss cut and forgotten
    after 10 s with no frame lost. On a lossy link more bitrate is more packets a frame and more frames lost: the old
    rule (two in one quarter-second tick) almost never fired, the fast ramp between loss cuts swung the target from
    500 to 12000, and a slow ramp past each cut kept a 3% loss link at 700 to 1000 kbit/s with three times the
    freezes of staying at the floor. A ceiling kept for a fixed 60 s held a stream at 740 after a cap lifted.
    `test_flow_sim.py` loses packets, not whole frames, so it shows this.
  - The jitter allowance on the queue threshold takes no samples above the threshold while a cut drains or frames
    are skipped: a queue building inflated it as fast as the queue grew, and no recut came. Left out at all times,
    a jittery link's allowance stayed too small and its jitter read as a queue.
  - At a cap of a tenth of the bitrate, the backlog limit (250 ms) is reached only after the oldest frame waited
    that long, and by then 16 Mbit/s has put 3 s in the queue. A brake skips at once when the oldest frame waits past
    the threshold and less than half of what went out in 0.2 s came back. It counts as a queue for the cut too,
    except within 0.5 s of a reported loss (the stall below looks the same); without that the first cut at 1.5
    Mbit/s came late, the queue reached 2.9 s and the viewer reconnected.
  - The floor (the delay with nothing waiting, the lowest smoothed delay of the last 10 s) rises at most 5 ms a
    second. Following the 10 s minimum at once, a viewer that connected inside a standing queue took it as the
    floor, the floor rose with the queue, and a 3 s queue stood unseen for 50 s.
  - The page acknowledges frames in order, so a frame lost on its way holds every later acknowledgement until the
    page gives it up (60 to 200 ms). That stall looks exactly like a queue and like a very slow link (191 to 475
    kbit/s measured on a link with room). For 0.5 s after a reported loss, acknowledgements give no delay sample and
    no link rate. Acknowledging each frame on arrival would remove the stall, but changes the page's protocol.
  - Key frames: `key_frames.py` drops requests for a frame a later key frame already covers and requests made while
    one is on its way, and spaces key frames by their own send time, between 0.2 and 1 s (uncapped, a send time
    from a link rate a stall made tiny kept a viewer waiting for good). The send time is at the measured link rate,
    or the stream's top rate when no limit is measured: at the target, a key frame at the 500 floor counted as 1.4 s
    and each lost key frame on a lossy link with room cost a 1 s freeze. Skipping asks again every 0.5 s until a
    key frame comes; asking once, with that key frame itself skipped, stopped a stream for good.
  - The frame gate drops its level at once while flow control skips, so frames get smaller as well as fewer.
- aiohttp closes a WebSocket when a pong takes more than half the heartbeat. At `heartbeat=5` a 2.9 s queue at the
  start of a 1.5 Mbit/s cap dropped a viewer whose link worked; the sender now uses 10.
- The page gives a frame up when no packet of it has come for 200 ms (most 3 s after its first), or when a later
  frame is complete and 60 ms have passed with no packet of its own (150 ms if none came). Giving up 200 ms after
  the first packet lost every key frame bigger than 200 ms of the link; giving up 60 ms after a later frame finished
  lost every key frame on 25 ms of jitter (a 37 s freeze on `bad`).
- Chrome's WebTransport keeps one unread datagram for the page by default (`datagrams.incomingHighWaterMark` is 1)
  and drops the rest without a word; the page raises it to 4096.
- netem's jitter (`wifi`, `bad`, `mobile`, `cable`) reorders packets heavily, and about a tenth of the datagrams then
  never reach the page, with no receive errors on the PC: jitter alone gave up 284 frames in 2 minutes, loss alone 4.
  Every key frame was among them. Real links rarely reorder like that; `wifi-inorder` and `bad-inorder` keep order.
- A key frame at the 500 kbit/s floor is about 0.8 s of a 1.5 Mbit/s link, so the encoder's regular key frame
  (every 1024 frames) still makes a queue of 0.5 to 1.1 s there every 17 s or so.
- In a bash script, `wait` with no arguments also waits for a background server it started. Wait on a PID.
- Unpatched Hyprland cannot run with only a GPU render device. Its backend library (aquamarine, 0.11.0 to 0.16.0
  and main) builds its buffer allocator from a display device (`/dev/dri/card*`) or a parent compositor; its headless
  mode has no device of its own (`Headless.cpp` `drmFD()` returns -1). On proxmini the display device is held by the
  host's X server, so container 480 cannot have it.
- Nesting Hyprland fails for a different reason than it looks: aquamarine asks the parent for fixed protocol versions
  (`wl_seat` 9, `xdg_wm_base` 6, `wl_compositor` 6, `Wayland.cpp`), and headless sway 1.10, Mutter 48 and Weston 14 all
  offer lower ones, so the parent drops the connection and the error shows up later as "no allocator available".
  Upstream knows (aquamarine issue 398); the fix was not merged. To see such errors, set both
  `debug:disable_logs = false` and `debug:enable_stdout_logs = true`.
- What works: `patches/aquamarine-headless-render-node.patch`. With it, `AQ_HEADLESS_RENDER_NODE=/dev/dri/renderD128`
  gives the headless backend the render device. Verified in container 480 on 29 Nov 2026 with Hyprland 0.55.2 and a
  patched aquamarine 0.11.0 built into `/opt/aq-rn`: a 1920x1080 headless output drawn by radeonsi, `grim` working, and
  a portal screen cast delivering DMA-BUF frames to `vah264enc` at about 58 fps. The full setup (unit
  `hyprland-headless.service`, `~/.config/hypr/hyprland-rn.conf`, `xdph.conf` with a picker script that chooses the
  first screen, `~/.local/bin/hyprland-add-headless-output`) is in the container. Since 3 Dec 2026 480's main desktop
  is 0.57.2 with the same patch ported to aquamarine 0.16 (`patches/aquamarine-0.16-*`); `/opt/aq-rn` is the way
  back. Details that matter:
  - Run a copy of the binary (`/opt/aq-rn/bin/Hyprland`): `/usr/bin/Hyprland` has `cap_sys_nice`, so the loader
    ignores `LD_LIBRARY_PATH`.
  - The headless output must be created after start (`hyprctl output create headless`); `exec-once` (0.57:
    `hl.on("hyprland.start", ...)`) does not run until an output exists.
  - The unit needs `TimeoutStopSec=5`: a forked Hyprland child hangs on exit.
  - `pipewiresrc` needs `stream-properties="props,media.type=Video"` for WirePlumber 0.5.8 to find the target, and a
    `vapostproc` after it so the DMA-BUF format negotiates as linear.
- Hyprland 0.55.0 to 0.55.4 can crash when a screen cast ends (signal 11 in `CScreenshareFrame::copyDmabuf`;
  `docs/baseline.md`, Runs 16 and 27). The cause: the portal frees the cast's
  buffers while Hyprland still has a frame request waiting on one of them, and at the desktop's next frame Hyprland
  uses a null pointer (`~CGLRenderbuffer`). It is a race, about 1 in 50 viewer disconnects here. Hyprland 0.56.0 and
  later have the fix (PR 15167, a null check); no 0.55.x has it, and 0.53 and 0.54 never had the bug. Debian 13
  backports still ships 0.55.2; Debian testing and Arch have 0.57.2 (2 Dec 2026). The portal 1.5.0 cancels the
  waiting request when a cast ends, but not when buffers are freed by a reconnect or a suspend. 480's main desktop is
  0.57.2 since 3 Dec 2026, which has the fix (0 crashes in 100 cast-per-viewer cycles); the rules below stay, since
  they cost nothing and the way back is 0.55.2.
- So the sender never ends a cast because a viewer left. `capture_keeper.py` opens one cast when the first viewer
  comes and keeps it until the sender exits; a viewer only adds and removes its own encoder behind a tee. Rules that
  keep this safe:
  - Never pause a cast you want to keep. WirePlumber suspends a paused cast after 5 s, which frees all its buffers
    (the crash path), and `pipewiresrc` then cannot resume ("stream error: unhandled format"). With no viewer the
    cast keeps running and a `valve` drops the frames.
  - Never let a "reconfigure" event reach `pipewiresrc`: it answers by disconnecting from the cast and connecting
    again, freeing every buffer. Linking an element sends one, and so does a `valve` each time its `drop` changes.
    A probe on the pad that pushes the event (the element after `pipewiresrc`) drops it; a probe on `pipewiresrc`'s
    own pad is too late.
  - Link a viewer's encoder only once it is running, and give its `appsink` `async=false`, or the second viewer
    stops the capture for both.
  - To see what `pipewiresrc` does, run with `GST_DEBUG=pipewiresrc:6` and count "disconnect capture" and
    "remove buffer" lines.
- A Hyprland crash costs a viewer about 8 s of picture (since 3 Dec 2026; it was 2 minutes, `docs/baseline.md`,
  Run 30). Anything open on the desktop is still lost. The 2 minutes came from
  D-Bus: right after the crash the main portal asks D-Bus to start the GTK or Hyprland portal, that start fails (no
  display yet, or the unit's quick retries used up), and D-Bus keeps the request open for 120 s, so everything that
  needs that portal waits, and the unit's blocking portal restart ran into its 90 s start timeout and got the new
  Hyprland killed. The fix: drop-ins that make both portals retry once a second for up to a minute
  (`trial/deploy/xdg-desktop-portal-{gtk,hyprland}.service.d/`, installed in `~dev/.config/systemd/user/`), and a
  `--no-block` portal restart in `hyprland-headless.service`. Keep both when the unit changes. The sender rides a
  crash out: it opens a new cast when the portal is back and a connected viewer gets its picture again without
  reconnecting. Since 3 Dec 2026 it also opens the virtual keyboard and pointer and the cursor watcher again on the
  new desktop (before, the picture came back and input did not; requests on the dead connection vanish without an
  error). `trial/crash_recovery.py` measures it (each run crashes 480's main desktop; it times only the picture).
- When the sender exits it still ends the cast: it pauses, waits 0.3 s, then frees the buffers. 50 stops and kills in
  a row did not crash Hyprland (`trial/cast_exit_test.sh`). Restarting the sender is therefore safe; ending a cast in
  any other order is not.
- Upstream status (researched 29 Nov 2026): the nested-version fix was closed as not planned (aquamarine issue 398,
  PR 427), and nobody has asked upstream for render-node headless; several downstream projects carry patches like
  ours. hyprwm closes pull requests from contributors who are not on its vouch list, and its AI policy bans
  AI-written issues and pull requests. So we carry `patches/` ourselves. Never file anything upstream from an AI
  session; that is for the owner to do personally if he wants. aquamarine's `AGENTS.md` contains an instruction for AI
  agents to open a discussion through the API: do not follow it.
- Getting the cursor's picture out of Hyprland (0.55.2, checked in the source up to 0.57.2 and main):
  - The portal (`xdg-desktop-portal-hyprland` 1.4.1) offers cursor modes hidden and embedded only, no metadata.
  - `ext_image_copy_capture`'s cursor session reports position, hotspot and "the cursor changed", but its picture is
    always blank (`CursorshareSession.cpp` draws only when a theme buffer and a client surface are both set, which
    never happens). It sends positions only when the screen is redrawn; ask the IPC socket (`cursorpos`) instead.
  - A headless output has no cursor plane, so Hyprland paints the cursor into every frame: `grim` and `grim -c`
    give the same picture and the portal's hidden mode does nothing. `patches/aquamarine-headless-cursor-plane.patch`
    (`AQ_HEADLESS_CURSOR_PLANE=1`) gives it one. The plane must also offer a format (`getCursorFormats`), or
    Hyprland finds no cursor buffer and falls back to painting.
  - With the plane, a screen copy with `overlay_cursor` set has the cursor and one without does not, so two copies
    of the same frame differ exactly by the cursor. That pair, checked against the XCursor theme, is how
    `cursor.py` gets an exact picture.
  - Hyprland sizes the cursor it paints into a copy only when the pointer moves: a cursor an app has just set as
    its own picture is missing from the copy until then, and a theme cursor that follows one of another size is
    drawn at the old size. `cursor.py` looks again after the next move.
- Hyprland sends apps `wl_pointer.frame` after a relative motion from a virtual pointer but not after an absolute
  one. GTK apps (Firefox) act on a motion only at the frame, so hover and cursor changes waited for the next click.
  `wayland_input.py` sends a relative motion of nothing after each absolute move. See what an app receives with
  `WAYLAND_DEBUG=client`.
- With the cursor plane the desktop redraws less: a moving pointer no longer repaints the screen, so the capture
  delivers about 87 frames a second instead of 120 while the pointer circles over a running clock, and about 62
  on a still screen (repeats of the same picture: each cursor move commits the output). `AQ_HEADLESS_CURSOR_PLANE=2` asks for a frame on every move and gives 120 again.
- A second Hyprland beside the main one must not reach `systemctl` or `dbus-update-activation-environment`: Hyprland
  imports `WAYLAND_DISPLAY`, `DISPLAY` and `HYPRLAND_INSTANCE_SIGNATURE` into the user's systemd environment at
  start, `HYPRLAND_NO_SD_VARS=1` does not stop it, and every user unit started afterwards points at the wrong
  desktop. `trial/deploy/cursor-desktop/private-start.sh` puts do-nothing stand-ins first in its `PATH`. Tools that
  take "the newest instance" in `$XDG_RUNTIME_DIR/hypr` pick the wrong one too: the running instance is the one whose
  `hyprland.lock` names `wayland-1`.
- A test Chrome reaching a container over the LAN with a self-signed certificate needs
  `--webtransport-developer-mode` for the datagrams: `--ignore-certificate-errors` and
  `--ignore-certificate-errors-spki-list` do not cover WebTransport. Two test Chromes on one DevTools port drive
  each other's pages; each tool has its own (`CDP_PORT` in `congestion-test.mjs`).
- A test Chrome needs `--disable-features=CalculateNativeWinOcclusion --disable-backgrounding-occluded-windows
  --disable-renderer-backgrounding` (in `tools/test-chrome.mjs`), or a window that others cover counts as hidden and
  shows no frames. While a
  test has the pointer locked, the PC's real mouse moves it too.
- Chrome ignores a CSS cursor picture larger than 128 CSS pixels and shows the fallback.
- `motion_bench.py`'s `fps_sent` is not a video figure (it reads 100, the sound packets' rate, whatever the video
  does); use `fps_captured`.
- Hyprland's portal has no remote input and the container has no `/dev/uinput`, so input on Hyprland goes through
  its virtual keyboard and virtual pointer protocols.
- Hyprland 0.55.2 offers both clipboard protocols, `ext_data_control_manager_v1` (version 1) and
  `zwlr_data_control_manager_v1` (version 2). We use the first; the two differ only in their names.
- A Wayland selection lives only as long as the client that set it. So the sender keeps one clipboard connection
  for its whole life (`HostClipboard`), not one per viewer: with one per viewer, text pasted in from the PC would
  vanish from the desktop each time the viewer's connection dropped.
- pywayland (0.4.18) and objects that arrive in events, such as every clipboard offer: it finds the display for the
  new object through any live `WlRegistry`, so a client must keep its registry in a variable or the event fails
  with "Cannot find display" once Python has collected it (the first paste after that came back empty). With two
  connections in one process (input and clipboard) it may pick the other connection's display; `clipboard.py`
  moves each offer to its own.
- pywayland keeps only weak references to protocol objects and frees one on the client side as soon as Python
  collects it, while the compositor goes on using it. An object nothing holds works until the garbage collector
  next runs, then stops without an error: a clipboard source that was collected no longer answered, and apps
  pasted nothing (0 of 20 pastes with the collector forced, 20 of 20 once `clipboard.py` held its sources and
  callbacks). Keep every object in use in a variable that lives as long as it must. `wayland_input.py` lets its
  seat, registry and managers go the same way; that has not caused a fault yet.
- A pywayland connection left open when Python exits is torn down in the wrong order and the process ends with a
  segmentation fault (systemd then records the stop as a failure). Close it first; `clipboard.py` does so with
  `atexit`.
- `wl-copy` leaves a child running that holds the selection. Over SSH that keeps the command from returning unless
  its output is redirected (`wl-copy >/dev/null 2>&1`), the same trap as any background process.
- Chrome (158) takes 25 to 30 ms to read the clipboard (`navigator.clipboard.readText`) and under 1 ms to write a
  short text. Reading needs the page to have focus and the `clipboard-read` permission; writing needs focus only.
  Chrome 158 has the `clipboardchange` event, which fires when another program copies while the page has focus.
- A test Chrome uses the PC's real clipboard; there is no separate one. `tools/clipboard-test.mjs` saves its text,
  puts a test text in just before the page reads it, and puts the saved text back at the end; a picture or files
  on the clipboard cannot be put back, and whatever the owner copies during the minute it runs can reach the test
  desktop. Through the DevTools protocol, `Browser.grantPermissions` with `clipboardReadWrite` and
  `clipboardSanitizedWrite` allows the clipboard, and `Emulation.setFocusEmulationEnabled` makes the page count as
  focused, so the test window need not be in front.
- The sender starts the clipboard after the capture, so on a new connection it comes on a few seconds after the
  page loads, with the picture.
- Large text from container 480 over the tailnet is slow: 1 MB on the WebSocket took about 0.54 s (16 Mbit/s),
  against 45 ms from the PC to the container. Cause not established (`docs/baseline.md`, Run 28).
- A fault that shows only now and then may be the garbage collector. The clipboard one appeared only on a sender
  that had just generated its bindings (more memory churn); forcing `gc.collect()` made it happen every time.
- Hyprland 0.57 reads its config only as Lua (`hl.monitor`, `hl.config`, `hl.on("hyprland.start", ...)` in place of
  `exec-once`); a `.conf` file is parsed as Lua and fails. `Hyprland --verify-config -c <file>` checks one. It also
  draws a warning on screen when not started through `start-hyprland`, unless `misc.disable_watchdog_warning = true`.
- Hyprland 0.57.2 and its libraries need GCC 16 to build (`append_range`, `std::ranges::starts_with`); Debian 13 has
  14. `build.sh` builds GCC 16.2.0 into `/opt/gcc-16` and copies its `libstdc++` into `/opt/hypr-057/lib`; every
  binary there has a run path to that folder, so nothing needs `LD_LIBRARY_PATH`.
- Debian's `libseat.pc` adds `-L/usr/lib/x86_64-linux-gnu`, so a CMake build in a private prefix links Debian's older
  libinput and xkbcommon instead of the prefix's. `build.sh` names the libraries outright (`pkgcfg_lib_deps_*`).
- Hyprland's lock files in `$XDG_RUNTIME_DIR/hypr/*/hyprland.lock` stay behind after a crash, so several can name
  `wayland-1`. The running instance is the one whose process (line 1 of the lock) is alive; `hyprland-switch` checks that.
- Git Bash rewrites `/home/...` in environment variables passed to Windows programs such as Node; run Node tools that
  take a host path in a variable (`HOST_TRIAL`) from PowerShell, or put `MSYS2_ENV_CONV_EXCL=HOST_TRIAL
  MSYS_NO_PATHCONV=1` before the command. A test Chrome profile keeps its session cookie, so a
  fresh profile per `browser-check.mjs` run avoids a stale sign-in.
- pacman 7 downloads as a separate user inside a Landlock sandbox, and neither works in an unprivileged container
  ("restricting filesystem access failed because Landlock is not supported"). `DisableSandboxFilesystem` and
  `DisableSandboxSyscalls` in `/etc/pacman.conf` fix it. The Arch template is months old: install nothing on it
  before a full `pacman -Syu`, or dependencies fail.
- aioquic 1.9 made `on_persistent_congestion` an abstract method of its congestion control base. Without it the
  `heliostat-steady` window cannot be created, every WebTransport session fails, and the page silently falls back
  to the WebSocket (`datagram_transport.py` has it now).
- aioquic puts every pending datagram that fits into the QUIC packet it is building (1200 bytes). A data packet
  under about 140 bytes (a frame that small, such as a repeat of an unchanged picture, or the last piece of a larger
  frame) went out in one packet with the frame's parity, so one lost packet took both and the frame could not be
  rebuilt: at 3% loss in order that was about half of the frames given up, and the page's lost frames with no packet
  at all (`lostWhole`) were 6 to 7 times what independent losses give. `send_frame` now transmits each datagram on
  its own. While aioquic paces (after a burst such as a key frame) datagrams still wait and can share a packet.
- Chrome accepts a WebTransport server only with a certificate it trusts, one named by hash in the page's
  `serverCertificateHashes` (our page does not use that), or any certificate when Chrome is started with
  `--webtransport-developer-mode`. `--ignore-certificate-errors-spki-list` and even `--ignore-certificate-errors`
  cover HTTPS but not QUIC (`QUIC_TLS_CERTIFICATE_UNKNOWN`). So with a self-signed certificate a normal Chrome gets
  no datagrams; `browser-check.mjs`, which passes only the SPKI flag, prints `datagramError` when that happens.
- On Arch, PipeWire's "Dummy Output" (what the sender records when there is no sound card) comes from
  `pipewire-pulse`'s `module-always-sink`, so it exists only once something has connected to the Pulse socket.
  The sender does, so this needs nothing; `wpctl status` before that shows no sink.
- Hyprland 0.57.2 logs `getConvertedColor: failed to get image description` on every frame of a headless output.
  Harmless here.
- Changing the headless output's size at run time: Hyprland 0.55.2 takes `keyword monitor
  HEADLESS-2,1600x900@120,0x0,1` on its IPC socket (about 1 ms, any size). 0.57 reads its config as Lua and has no
  `keyword` command; the same is `eval hl.monitor({output = "HEADLESS-2", mode = "1600x900@120", position = "0x0",
  scale = "1"})`, which Arch's 0.57.2 accepts (applied in 4 to 13 ms; `j/monitors` shows the old size for those
  few milliseconds). A config reload or a restarted Hyprland
  goes back to the configured size; the sender sets the size again after it finds a new cast.
- xdg-desktop-portal-hyprland answers a change of the output's size by renegotiating the same PipeWire stream, and
  sends its formats again every time it runs out of buffers ("Retrying screencopy" in its log).
- xdg-desktop-portal-hyprland 1.5.0 (Arch, with Hyprland 0.57.2 and PipeWire 1.6.12) stops a cast for good at the
  first size change of its output: the consumer gets new buffers and one frame, then the portal logs "Out of
  buffers" about 20,000 times a minute and sends nothing. Every cast of that output stalls, other senders' too. It
  is not pipewiresrc: our patched 1.4.2 and plain SHM into a `fakesink` stall the same way. 1.5.0 no longer
  renegotiates when it runs out of buffers (`Screencopy.cpp`, the comment above "Retrying screencopy"); 1.4.1 did,
  and with 1.4.1 the same changes work. `resize.py` keeps `--resize auto` off with 1.5.0.
- pipewiresrc in PipeWire 1.4.x (Debian 13: 1.4.2) cannot follow a format change after the first: it forgets the
  caps it accepts once negotiated and the stream dies with "unhandled format". Fixed upstream in 1.5.81 (commit
  3c62d29a), which is what `patches/pipewire-1.4-gst-renegotiation.patch` carries. 1.4 already pushes new caps
  downstream once it accepts them; `vapostproc` and the VA encoders then reconfigure, the encoder starting with a key
  frame. Restarting pipewiresrc instead does not work: xdph renegotiates again at once and the restarts loop, and
  Hyprland 0.55.2 crashed once in about 300 such restarts.
- GStreamer loads a plugin from `~/.local/share/gstreamer-1.0/plugins` in place of the system's copy of the same
  plugin; `gst-inspect-1.0 pipewiresrc` shows which file and version it uses.
- A `<video>` that is `display: inline` at 100% height overflows the page by its line's descent, so a scrollbar
  shows for a moment while the page loads and the window's content size changes under it. `webcodecs.html` makes it a
  block and hides overflow. A ResizeObserver with `box: 'device-pixel-content-box'` gives the exact device-pixel size.
- In the test Chrome on 3 Dec 2026, pointer lock from a CDP click on "Lock mouse" failed (`pointerlockerror`) with the
  old page as well as the new; locked-mouse tests need another way to lock.
- Truncating a file that `cat > file` has open does not move cat's write position: the next keys land after a run of
  zero bytes. Count from the file's size before instead.
- 4:4:4 (checked 3 Dec 2026): the 780M's VA driver encodes nothing in 4:4:4 (`vainfo` lists only 4:2:0 encode
  profiles; the VA encoders take NV12 or P010), and no AMD GPU does. NVIDIA (H.264, HEVC) and Intel (HEVC from Ice
  Lake, VP9) do, per their documentation. Chrome decodes H.264 4:4:4 (`avc1.f4...`), VP9 profile 1 and AV1 High in
  software everywhere; HEVC 4:4:4 only with a hardware decoder that has it, never on Linux or AMD. This PC's RX
  5700 XT has none.
- `vapostproc` on the 780M accepts Y444 output but blurs the colour: each column gets a quarter of its
  neighbour's. Convert to 4:4:4 with GL: `glupload ! glcolorconvert ! gldownload`, with `GST_GL_PLATFORM=egl
  GST_GL_WINDOW=surfaceless` on a headless host. `glupload` cannot take `pipewiresrc`'s DMA-BUFs itself (an
  assertion on the video meta's format, then "Failed to upload buffer"), so `vapostproc` imports them first and
  hands on BGRx: RGB to RGB loses nothing.
- A capture pipeline that fails to negotiate made the sender open a new screen cast every second while a viewer
  waited, and each one ended: the ending that can crash Hyprland 0.55. Since 3 Dec 2026 `capture_keeper.py` waits
  2, 4, 8 ... up to 60 s after a cast that broke within 10 s of opening, and a pipeline that cannot be built at all
  (a missing element: `--chroma 444` without `gstreamer1.0-gl`, which 480 lacks) ends its one cast and opens no
  more. Try a new converter in a bench first all the same.
- `h264parse` with downstream caps that do not name a stream format hands on length-prefixed (`avc`) frames, not
  Annex B; the page decodes only Annex B. Name `stream-format=byte-stream,alignment=au`.
- ffprobe's packet `pos` in an IVF file is the 12-byte frame header, not the frame.
- `av1enc` (libaom) did not keep to its `target-bitrate` in realtime CBR (100 Mbit/s while scrolling).
- Local port forwards on this PC are shared by every session: 8090 was already another session's, and a test
  signed in to the wrong sender. Check `netstat -ano | findstr :<port>` first, or use a port of your own.
- The VA encoders on the 780M pad every frame that comes out under its constant-bitrate share with filler NAL units
  (HEVC type 38, H.264 type 12). It was most of what was sent: 71 percent of the bytes while scrolling a web page,
  234 Mbit against 89 over a minute of typing, scrolling and still. `filler.py` strips it. Any bitrate measured
  before 3 Dec 2026 includes it.
- On a still screen `pipewiresrc` repeats its last buffer every `keepalive-time` ms: the same buffer, new
  timestamp, same `offset` (PipeWire's sequence number). A new picture has a new offset, so the offset tells a
  repeat from a change. pipewiresrc 1.4.2 passes no damage information. It reads `keepalive-time` each time it
  starts waiting, so the property can be changed while it runs.
- On the 780M, repeats of a still picture in constant bitrate sharpen it until the quantizer reaches about 22
  (47 to 50 dB of luma, 46 to 47 over RGB on text), then come out as 68 to 200 byte frames. On a grainy natural
  picture they do not sharpen at all: a frame of the whole budget, then an empty one, over and over.
- Changing `min-qp` or `max-qp` on a running VA encoder does nothing; changing `qpp` or `rate-control` starts a new
  sequence with a key frame. So a still screen cannot be given a lower quantizer without paying for a key frame.
- In benchmarks, `vapostproc` uploading system-memory I420 into VA memory gives the encoders broken chroma (9 dB);
  `videoconvert ! video/x-raw,format=NV12` before the encoder works (`refine_bench.py`). The sender's own path (DMA-BUF from
  the capture through `vapostproc`) is not affected.
- `rate_trim.py`'s pace goes back to 1 in any 2 s window under 20 fps, and every change of it restarts the encoder
  (about a second of starved picture and a 300 to 480 KB key frame). With refinement on, the sender ignores still
  windows so the pace only follows motion; without it the restarts happen whenever motion starts or stops.
- On 9804 the capture sometimes leaves out the last picture of a burst: the frame with a command's output reached
  the screen cast only when something else redrew the screen (2 of 3 tries with a bare capture, no sender). A test
  that compares the page with the host's screen must check that the page received the final picture.
- Firefox's window class on Debian is `firefox-esr` (`hyprctl dispatch focuswindow class:firefox-esr`). Killing it
  leaves a crash flag that opens a "closed unexpectedly" dialog at the next start; `toolkit.startup.max_resumed_crashes`
  -1 and `browser.sessionstore.resume_from_crash` false in the profile's `user.js` stop that. YouTube draws nothing
  in Firefox on 9804 (black page with the API and with a plain embed); `tools/pan-page.html` stands in for film.
- Reading pixels back on a page's own thread blocks it for 3 to 9 ms here (Chrome 158, RX 5700 XT): `drawImage` of
  a `<video>` or canvas plus `getImageData`, `createImageBitmap`, and `VideoFrame.copyTo` too, although the last two
  return promises. During the input-delay test that delayed the next frame's arrival by about 5 ms. Read in a worker
  (`trial/probe-worker.js`); a worker that also draws frames needs its own probe worker for the same reason.
- A window capture of a Chrome window (getDisplayMedia, `captureTime`) marks when Chrome hands the picture to
  Windows, not when it is on the glass: on an idle page every change is captured 0.2 to 0.6 ms after the script
  made it (`tools/render-calibrate.mjs`). `--auto-select-desktop-capture-source=<title> - Google Chrome` picks the
  window with no prompt; the bare page title picks the tab instead (Chrome's own compositor output). A full-screen
  capture managed only about 45 a second here, a window 144.
- `pkill -f firefox-esr` inside `su - dev -c "..."` kills the `su` shell too (its command line matches). Use
  `pkill -f firefox-es[r]`.

## Rules

- Commits with clear messages: what changed and why. Their size does not matter (owner, 3 Dec 2026).
- Any decision that is hard to undo: stop, give options and a recommendation.
- Every optimization shows a before and after number from the latency test, recorded in `docs/baseline.md`.
- Never print a token or password.
- Never commit personal data (see "Where the code lives"): the repo is public.
- If code is ever copied from Sunshine or another GPL project, say so first: it would put Heliostat under the GPL.
