# Heliostat

A remote desktop for Linux in a Chrome tab, built to feel local over the internet.

The host captures a Hyprland desktop through the desktop portal, encodes it on the GPU with GStreamer (VA-API, HEVC
or H.264), and sends video, sound and input to the browser. The viewer installs nothing: it is a web page behind
HTTPS and a password, decoding with WebCodecs.

Hyprland with a GPU encoder is the one setup the project is built and tested for. `--encoder x264` encodes on the
CPU and is there for testing on a machine with no GPU, not for use. `mutter_capture.py` captures through GNOME's
own interface; it is in the tree but is not being tested or kept up for now.

## How it works

- **Capture:** `xdg-desktop-portal` screen cast into PipeWire (`portal_capture.py`). A frame is sent only when the
  screen changes, up to the display's refresh rate. One capture serves the viewers one after another and is kept
  for a while after the last leaves (`--capture-linger`), so a reconnect does not start a new one; a viewer that
  connects takes over from the one before.
- **Screen:** nobody looks at the host's own screen, so a headless Hyprland output is given the mode of the
  viewer's browser window: its size in device pixels, its display's refresh rate and its scale
  (`screen_mode.py`). The page then shows the picture pixel for pixel instead of scaling it to fit, and follows the
  window when it is resized (the picture stops for about a tenth of a second while a new capture starts). A real
  monitor is never changed. `--no-match-viewer` leaves the screen as it is, `--match-limit` caps the size and
  refresh rate (default 3840x2160@120), and opening the page with `?fit=0` asks for nothing.
- **Encode:** low-delay settings throughout: no B-frames, no look-ahead, constant bitrate, a key frame only when the
  page asks for one. `rate_trim.py` corrects VA encoders' real output to the bitrate asked for.
- **Transport:** WebTransport datagrams with Reed-Solomon forward error correction in interleaved blocks
  (`datagram_transport.py`, `datagram.js`): a block survives as many lost packets as it has parity (25 to 30% extra),
  and a frame that cannot be rebuilt costs a key frame instead of stalling the stream. A WebSocket is the fallback.
- **Flow control:** the page acknowledges every frame; the host watches for a queue building and lowers the
  bitrate before delay grows (`flow_control.py`). With a VA encoder it does this by leaving frames out before the
  encoder rather than restarting it (`frame_gate.py`).
- **Input:** keyboard and mouse injected through Wayland's virtual keyboard and pointer protocols
  (`wayland_input.py`), with Keyboard Lock and raw mouse movement through Pointer Lock in the page.
- **Sound:** desktop audio as Opus, each packet also carrying an earlier one so a single loss is covered
  (`audio_stream.py`, `audio.js`).

## Requirements

- Host: Linux with Hyprland and its screen cast portal, a GPU with a VA-API encoder, PipeWire, GStreamer 1.26 with
  the `va` and `pipewire` plugins, Python 3 with PyGObject, `aiohttp`, `aioquic`, `pywayland` and `xkbcommon`.
- Viewer: desktop Chrome.

`patches/aquamarine-headless-render-node.patch` lets Hyprland run headless on a GPU render node, for a host with no
monitor attached.

## Running it

```sh
cd src
python3 sender_ws.py --set-password
python3 sender_ws.py --encoder va --codec hevc --bitrate 16000
```

The example and service select the GPU encoder explicitly. With no flags the CLI uses x264/H.264 (for testing on a
machine with no GPU) with the same 16000 kbit/s ceiling, and listens on 127.0.0.1 only; `--bind 0.0.0.0` listens on
every address. `--encoder-prop` sets encoder properties: a name already set is replaced, and one named twice is an
error.

Then open `https://<host>:8082` in Chrome. Without `--cert` and `--key` the sender makes a self-signed certificate on
first start, and Chrome warns about it once for the page. Datagrams still work: Chrome does not carry that exception
over to WebTransport, so the sender gives the signed-in page the hash of a separate QUIC certificate (ECDSA P-256,
valid 10 days, replaced about every 3 days and kept in memory only), which Chrome accepts by hash. With `--cert` and
`--key` the same certificate serves both. `deploy/` has systemd user units that run it as a service with a Tailscale
certificate. `python3 sender_ws.py --help` lists every option.

Tests: `python3 -m unittest discover -s src -p 'test_*.py'`. End to end, with headless Chromium against a sender it
starts itself (needs `chromium`): `python3 e2e/smoke.py` runs two cases with the GPU encoder, `--all` runs every
case, and `python3 e2e/smoke.py va-match-viewer` checks that the screen follows the page's window. Read the warning
at the top of that file before running the GPU cases on a desktop you use.

## Status

A working prototype in Python. It streams a desktop the size of the viewer's window (1920x1080 unless the screen
follows the viewer, up to 3840x2160) at up to 120 Hz, with GPU encoding at about 4 ms a frame at 1920x1080 on an AMD
Radeon 780M.
