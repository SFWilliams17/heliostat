# Heliostat

A remote desktop for Linux in a Chrome tab, over the internet, that should feel local.

The host captures a Wayland desktop through the desktop portal, encodes it on whatever GPU it has (VA-API for AMD and
Intel, NVENC for NVIDIA, Vulkan Video, or x264 on the CPU as a fallback) and sends video, sound and input as
WebTransport datagrams with its own error correction, so a lossy link drops a frame instead of freezing. The viewer
installs nothing: it is a web page behind HTTPS and a password, decoding with WebCodecs.

It is built on GStreamer. It does not use Sunshine's code and does not talk to Moonlight.

## In scope

- Hosts: current Debian, Ubuntu and Arch, Wayland only. Hyprland first; GNOME also works.
- The main target is a headless GPU server: a machine with no monitor, whose desktop exists only for the viewer
  (owner, 2 Dec 2026). Someone's own desktop with a monitor may work but is not what we test.
- Any GPU vendor, with a CPU fallback. No feature may depend on one vendor.
- Client: desktop Chrome.
- Video, desktop sound, keyboard and mouse, including Keyboard Lock (shortcuts like Alt+Tab go to the host) and raw
  mouse movement through Pointer Lock.
- A clipboard shared between the viewer's PC and the remote desktop. Mandatory (owner, 2 Dec 2026).
- Use over the internet, including bad links: loss, jitter and changing bandwidth.
- Desktop work: a cursor drawn in the browser, the host screen sized to the browser window, sharp still text
  (encode only on change, build up to lossless, possibly 4:4:4 colour). See `docs/ROADMAP.md`.
- Gaming, with a bar: it counts as supported only once Heliostat measures better than Wolf streaming to Moonlight on
  the same host and the same link (see below).

## Out of scope

- X11, and Windows or macOS hosts.
- Firefox, Safari and mobile clients.
- Moonlight compatibility, and any code from Sunshine or another GPL project.
- Many users on shared servers, containers and clusters, which Wolf and Selkies already cover.

## The gaming bar

[Wolf](https://github.com/games-on-whales/wolf) is the comparison because it is the closest existing project: also
GStreamer on a Linux host, aimed at games. It streams to Moonlight, a native app, so it starts with an advantage on
the viewer side: Moonlight takes about 2 ms from receiving a frame to showing it, against 8 ms or more in Chrome
(`docs/baseline.md`, Runs 1 and 4). Heliostat has to win that time back on the host and the network.

"Better than Wolf" means, on the same host, desktop resolution and network profile:

- lower median and 95th-percentile input-to-display delay (the test in `trial/input.js`),
- an even or better frame rate with fewer dropped or late frames,
- and no worse picture at the same bitrate.

No Wolf measurement exists yet. Until there is one in `docs/baseline.md`, gaming features (gamepads, for one) wait.

## Status

A working trial in `trial/`, written in Python. It streams a Hyprland desktop at up to 120 Hz to Chrome over the
owner's tailnet, with GPU encoding, HEVC or H.264, sound, input, flow control and error correction. Measurements
for every change are in `docs/baseline.md`; what comes next, ranked, is in `docs/ROADMAP.md`. How to run it is in
`CLAUDE.md`.

The host program stays in Python (owner, 2 Dec 2026). The heavy work happens inside GStreamer, so Python costs
little; a move to Rust is off the table unless that changes.

## Open questions

- Is Heliostat only for the owner, or for other people to install? That decides whether packaging and an install
  story are in scope, and raises the security bar.
- What delay counts as "feels local" for desktop work, in milliseconds, on which network profile?
- File transfer, the viewer's microphone, several monitors: in or out?
- One viewer at a time, or several?
