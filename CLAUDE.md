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
| `trial/sender.py` | Host program: capture, encode, WebRTC, signalling, host-side timing |
| `trial/mutter_capture.py` | Screen capture on GNOME through Mutter's ScreenCast interface |
| `trial/index.html` | The Chrome page: video, signalling and the timing meter |
| `docs/ROADMAP.md` | Features ranked by payoff against effort |
| `docs/baseline.md` | Measurements. Every optimization adds a before and after number here. |
| `tools/reference/` | Script for the Sunshine-to-Moonlight reference measurement |

## Run the trial

In the dev VM, with the GNOME session running:

```sh
cd ~/trial && python3 sender.py --port 8080
```

Then open `http://heliostat-dev.mshome.net:8080/` in Chrome on the Windows PC. The meter is in the top left, and the
same numbers are in `window.heliostat` for scripts. Add `?lowlatency=0` to turn the low-latency settings off.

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
- `pkill -f "python3 sender.py"` over ssh kills the ssh command itself. Use `pkill -f sender\\.py`.

## Rules

- Small commits with clear messages: what changed and why.
- Any decision that is hard to undo: stop, give options and a recommendation.
- Every optimization shows a before and after number from the latency test, recorded in `docs/baseline.md`.
- Never print a token or password.
- If code is ever copied from Sunshine or another GPL project, say so first: it would put Heliostat under the GPL.
