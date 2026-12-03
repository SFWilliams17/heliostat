# Components and their versions

The owner's rule (3 Dec 2026): Heliostat runs on the newest release of every component, not on whatever a
distribution packages. This page lists, for each component, the newest upstream release, what Arch Linux and Debian 13
package, and what the Arch host (container 9806 `heliostat-arch`) runs.

Checked on 2 Dec 2026 against the upstream release or tag pages (GitHub releases, freedesktop GitLab tags,
gstreamer.freedesktop.org, archive.mesa3d.org, python.org, PyPI), Arch's package search, and `dpkg` on container 480.
Odd minor versions of PipeWire and GStreamer are development series and do not count as releases.

| Component | Newest release (date) | Arch (`extra`/`core`) | Debian 13 (with backports) | On 9806 |
|---|---|---|---|---|
| Hyprland | 0.57.2 (9 Nov) | 0.57.2 | 0.55.2 (backports) | Arch's |
| aquamarine | 0.16.0 (1 Nov) | 0.16.0 | 0.11.0 (backports) | built: 0.16.0 + 6 fixes (the revision Hyprland 0.57.2 pins), with our two patches |
| hyprutils | 0.14.4 (17 Nov) | 0.14.4 | 0.14.4 (backports) | Arch's |
| hyprlang | 0.6.8 (5 Jan) | 0.6.8 | 0.6.8 (backports) | Arch's |
| hyprcursor | 0.1.14 (9 Nov) | 0.1.14 | 0.1.14 (backports) | Arch's |
| hyprgraphics | 0.7.0 (25 Nov) | 0.7.0 | 0.5.1 (backports) | Arch's |
| hyprwayland-scanner | 0.4.6 (25 Apr) | 0.4.6 | 0.4.6 (backports) | Arch's |
| hyprland-protocols | 0.8.0 (16 Oct) | 0.8.0 | not packaged | Arch's |
| hyprwire | 0.3.1 (25 Apr) | 0.3.1 | not packaged | Arch's |
| xdg-desktop-portal-hyprland | 1.5.0 (28 Oct) | 1.5.0 | 1.4.1 (backports) | Arch's |
| xdg-desktop-portal | 1.22.1 (17 Jun) | 1.22.1 | 1.20.3 | Arch's |
| PipeWire | 1.6.12 (26 Nov) | 1.6.12 | 1.4.2 | Arch's |
| WirePlumber | 0.5.19 (30 Oct) | 0.5.19 | 0.5.8 | Arch's |
| GStreamer (core, base, good, bad with the VA encoders, ugly) | 1.28.9 (6 Nov) | 1.28.9 | 1.26.2 | Arch's |
| Mesa (radeonsi, its VA-API driver) | 26.3.1 (18 Nov) | 26.3.1 | 25.0.7 | Arch's |
| libva | 2.24.1 (8 Jul) | 2.24.1 | 2.22.0 | Arch's |
| wayland | 1.26.0 (16 Jul) | 1.26.0 | 1.23.1 | Arch's |
| wayland-protocols | 1.50 (29 Oct) | 1.50 | 1.44 | Arch's |
| libinput | 1.32.0 (17 Sep) | 1.32.0 | 1.28.1 | Arch's |
| libxkbcommon | 1.13.2 (30 May) | 1.13.2 | 1.13.1 (backports) | Arch's |
| Lua (Hyprland 0.57 needs 5.5) | 5.5.1 (24 Jul) | 5.5.1 | 5.4 | Arch's (linked into Hyprland) |
| GCC (only for building) | 16.2 (7 Aug) | 16.2.1 (branch snapshot) | 14.2 | Arch's |
| Python | 3.15.2 (25 Oct) | 3.14.10 | 3.13.5 | built: 3.15.2 in `/opt/heliostat` |
| PyGObject | 3.58.1 (9 Oct) | 3.58.1 | 3.50.0 | PyPI, for Python 3.15 |
| gst-python (GStreamer's Python overrides) | 1.28.9 | 1.28.9 | 1.26.2 | built for Python 3.15 |
| aiohttp | 3.14.5 (11 Oct) | 3.14.3 (3.14.5 in testing) | 3.11.16 | PyPI, for Python 3.15 |
| aioquic | 1.9.2 (24 Nov) | 1.9.2 | 1.2.0 | PyPI, for Python 3.15 |
| cryptography | 51.0.0 (2 Dec) | 51.0.0 | 43.0.0 | PyPI, for Python 3.15 |
| pywayland | 0.4.19 (15 Aug) | 0.4.19 | 0.4.18 | PyPI, for Python 3.15 |
| xkbcommon (Python) | 1.5.1 (7 Jul 2024) | 1.5.1 | 1.5.1 | PyPI, for Python 3.15 |

Development series newer than the releases above, not used: GStreamer 1.29.2, Python 3.16.0a2, libxkbcommon
1.14.0-beta2. The kernel is proxmini's own (7.0.14-30-pve), shared by every container, and not ours to change.

## What is built on 9806 and why

Arch packages the newest release of everything except Python and aiohttp, so 9806 takes nearly all of it from Arch.
`trial/deploy/arch/setup.sh` builds the rest into `/opt/heliostat`, beside Arch's files, so a `pacman -Syu` never
overwrites them and Arch's own tools keep Arch's Python:

- aquamarine: Arch's library lacks our two patches (`patches/aquamarine-0.16-*.patch`: the render device for the
  headless backend, and the cursor plane). It is built at the revision Hyprland 0.57.2 itself pins, which is the
  0.16.0 release plus six fixes, one of them a slowdown in GBM buffer handling. It has the same soname as Arch's
  library, and only the Hyprland unit loads it (`LD_LIBRARY_PATH=/opt/heliostat/aquamarine/lib`).
- Python 3.15.2: Arch is a series behind (3.14). Built with the usual optimizations (PGO and LTO). The trial's
  packages are installed for it from PyPI at their newest releases, and gst-python 1.28.9 (the same release as Arch's
  GStreamer) is built for it, so `Gst.Fraction` and the other overrides work as on Debian.

On Debian 13 the gap is much wider: the Hyprland stack, PipeWire (1.4.2 cannot follow a screen cast that changes
size; fixed in 1.5.81), GStreamer, Mesa and Python are all one or more series behind, and building Hyprland 0.57.2
there needs a newer GCC built first (`trial/deploy/hypr-057/build.sh`).
