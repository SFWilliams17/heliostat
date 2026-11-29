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
- Any GPU. A feature may not depend on one vendor. GStreamer has an encoder part for each (VA-API for AMD and Intel,
  NVENC for NVIDIA, Vulkan Video) and x264 on the CPU as the fallback.

## Where the code lives

- `origin` is the private repo `sfwilliams/Heliostat` on the owner's Forgejo, reached over the tailnet at
  `https://forgejo.example.ts.net/owner/Heliostat.git`. It is the only place we push. Never change its
  visibility. Git signs in through Windows' credential manager; no token is kept in the repo.
- Our branch is `main`. It has no Sunshine history.
- Forgejo Actions is turned off for this repo.
- Never push, fork or open anything on GitHub.

## Layout

| Path | What it is |
|---|---|
| `trial/` | The first working stream: GNOME screen to Chrome. Python, about 300 lines. A trial, not the final design. |
| `trial/sender_ws.py` | Host program, WebCodecs version: capture, encode, frames over a WebSocket, host-side timing |
| `trial/webcodecs.html` | Its Chrome page: WebCodecs decode, display through a track generator, timing meter |
| `trial/sender.py` | Host program, WebRTC version, kept for comparison |
| `trial/index.html` | Its Chrome page |
| `trial/mutter_capture.py` | Screen capture on GNOME through Mutter's ScreenCast interface, used by both |
| `docs/ROADMAP.md` | Features ranked by payoff against effort |
| `docs/baseline.md` | Measurements. Every optimization adds a before and after number here. |
| `tools/reference/` | Script for the Sunshine-to-Moonlight reference measurement |

## Run the trial

There are two senders with the same capture and encoder. The WebCodecs one is the current direction; the WebRTC one is
kept for comparison.

WebCodecs over a WebSocket (`sender_ws.py`, `webcodecs.html`). WebCodecs only runs on a secure page, so Chrome
reaches it through an SSH port forward to `localhost`. In the dev VM:

```sh
cd ~/trial && python3 sender_ws.py --port 8082
```

On the Windows PC, keep this running, then open `http://localhost:8082/` in Chrome:

```powershell
ssh -F C:/Hyper-V/heliostat-dev/ssh_config -N -L 127.0.0.1:8082:127.0.0.1:8082 heliostat-dev
```

WebRTC (`sender.py`, `index.html`): run `python3 sender.py --port 8080` in the VM and open
`http://heliostat-dev.mshome.net:8080/`. Add `?lowlatency=0` to turn the low-latency settings off.

Both pages show a meter in the top left, and the same numbers are in `window.heliostat` for scripts.

Packages it needs on Debian 13: `gstreamer1.0-tools gstreamer1.0-plugins-base gstreamer1.0-plugins-good
gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly gstreamer1.0-nice gstreamer1.0-pipewire python3-gi
python3-gst-1.0 gir1.2-gst-plugins-bad-1.0 python3-aiohttp`.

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

## GPU test container (proxmini)

For anything that needs a GPU, use container 480 `heliostat-gpu` on the owner's Proxmox host `proxmini`. Proxmini also
runs the owner's other services: create, change or delete only container 480, and nothing on the host itself.

- Debian 13, 8 cores, 8 GB RAM, 24 GB disk, LAN address 192.0.2.13 (DHCP). Radeon 780M shared in through
  `dev0: /dev/dri/renderD128,gid=992` (992 is the container's `render` group). Starts only when asked (`onboot 0`).
- Start and stop it from this PC: `ssh proxmini pct start 480`, `ssh proxmini pct shutdown 480`. Stop it when idle.
- Connect: `ssh -F C:/Hyper-V/heliostat-dev/ssh_config heliostat-gpu` (root, same key as the dev VM). Run the trial
  as user `dev`: `sudo -u dev ~/trial/serve.sh --encoder va` (or `--encoder x264`), then forward port 8082 to
  `localhost` on this PC as for the VM and open it in Chrome.
- `gnome-headless` runs as a `systemctl --user` service of `dev` and draws on the GPU. `vainfo --display drm` shows
  the encoders: H.264, HEVC and AV1.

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
- `vah264enc` accepts `key-int-max` up to 1024; a larger value is ignored with only a warning. On this AMD driver
  it offers only constant bitrate.
- In a bash script, `wait` with no arguments also waits for a background server it started. Wait on a PID.
- Hyprland cannot run with only a GPU render device. Its backend library (aquamarine, checked at 0.11.0 and 0.16.0)
  gets its buffer allocator either from a display device it can drive (`/dev/dri/card*`, as on a real screen) or
  from a parent compositor when nested; its headless mode has none of its own. On proxmini the display device is
  held by the host's own X server, so container 480 cannot have it. Nested in headless GNOME (which does not
  announce its GPU device) and in headless sway (which does) both failed with "no allocator available" on Debian's
  Hyprland 0.55.2; not yet tried with a newer Hyprland. GNOME, sway and other wlroots compositors run headless on the
  render device alone.

## Rules

- Small commits with clear messages: what changed and why.
- Any decision that is hard to undo: stop, give options and a recommendation.
- Every optimization shows a before and after number from the latency test, recorded in `docs/baseline.md`.
- Never print a token or password.
- If code is ever copied from Sunshine or another GPL project, say so first: it would put Heliostat under the GPL.
