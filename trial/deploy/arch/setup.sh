#!/bin/bash
# Set up a Heliostat host on Arch Linux with the newest release of every component. Run as root inside the
# container, from a copy of the repo (it reads ../../../patches and ../../../trial):
#   trial/deploy/arch/setup.sh            # every step, in order
#   trial/deploy/arch/setup.sh desktop    # one step (the names are in STEPS below)
# rebuild.sh (on the Windows PC) makes the container and runs this. docs/components.md has the version list.
#
# Arch packages the newest release of nearly everything Heliostat uses. What it does not, is built here into
# /opt/heliostat, beside Arch's files, never over them (pacman would overwrite them on the next update):
# - aquamarine: Arch's 0.16.0 without our two patches (render node for the headless backend, cursor plane). Built
#   at the revision Hyprland 0.57.2 pins (0.16.0 plus six fixes, one of them a GBM slowdown), same soname as Arch's,
#   into /opt/heliostat/aquamarine/lib; the Hyprland unit points LD_LIBRARY_PATH there.
# - Python 3.15 (Arch has 3.14): /opt/heliostat/bin/python3, with the trial's packages from PyPI at their newest
#   releases (aiohttp too: Arch has 3.14.3, upstream 3.14.5) and GStreamer's Python overrides (gst-python) built
#   for it. Arch's own Python stays for Arch's tools.
set -euo pipefail

PREFIX=${PREFIX:-/opt/heliostat}
SRC=${SRC:-/opt/src}
REPO=${REPO:-$(cd "$(dirname "$0")/../../.." && pwd)}
JOBS=${JOBS:-$(nproc)}
NICE="nice -n 19"
DEV=${DEV:-dev}

STEPS="pacman user aquamarine python pymodules gst-python desktop trial"

AQ_REPO=https://github.com/hyprwm/aquamarine.git
AQ_REV=9887f39574          # the revision Hyprland 0.57.2's flake.lock pins: v0.16.0 + 6 fixes
PY_VERSION=3.15.2          # python.org, 25 Oct 2026
PY_SHA256=8b5536d280142ecf6cdfe15d12a21ba1c65e300bbf7b28a8d0cdb849575797de   # python.org release API
GST_VERSION=1.28.9         # gst-python, the same release as Arch's GStreamer
# Newest releases on PyPI, 2 Dec 2026
# websockets for the host test tools (signed_in.py), numpy and Pillow for codec_bench.py
PYPI="PyGObject==3.58.1 pycairo==1.29.2 aiohttp==3.14.5 aioquic==1.9.2 cryptography==51.0.0 pywayland==0.4.19 xkbcommon==1.5.1
      websockets==17.4 numpy==2.5.5 pillow==13.0.0"

PACKAGES=(
    # desktop
    hyprland aquamarine hyprutils hyprlang hyprcursor hyprgraphics hyprwayland-scanner hyprland-protocols hyprwire
    xdg-desktop-portal xdg-desktop-portal-hyprland xdg-desktop-portal-gtk
    foot grim wl-clipboard wtype ttf-dejavu adwaita-cursors
    # sound, video, GPU
    pipewire pipewire-pulse wireplumber
    gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad gst-plugins-ugly gst-plugin-va gst-plugin-pipewire
    mesa vulkan-radeon libva libva-utils
    # Arch's Python and its packages: for Arch's tools and to compare; the trial runs on $PREFIX/bin/python3
    python python-gobject python-aiohttp python-aioquic python-pywayland python-xkbcommon python-cryptography gst-python
    # building
    base-devel git cmake ninja meson jq
    openssl libffi zlib bzip2 xz zstd sqlite mpdecimal expat readline ncurses gdbm gobject-introspection cairo
    # other
    openssh sudo
)

step_pacman() {
    # pacman 7 downloads as an unprivileged user inside a Landlock sandbox; an unprivileged container can do neither.
    sed -i 's/^#DisableSandbox/DisableSandbox/' /etc/pacman.conf
    pacman-key --init >/dev/null 2>&1
    pacman-key --populate archlinux >/dev/null 2>&1
    pacman -Syu --noconfirm
    pacman -S --noconfirm --needed "${PACKAGES[@]}"
    sed -i 's/^#en_US.UTF-8/en_US.UTF-8/' /etc/locale.gen && locale-gen >/dev/null
    echo LANG=en_US.UTF-8 > /etc/locale.conf
    # Hyprland and cursor.py use the "default" cursor theme, which Arch leaves to the user
    mkdir -p /usr/share/icons/default
    printf '[Icon Theme]\nInherits=Adwaita\n' > /usr/share/icons/default/index.theme
}

step_user() { # dev runs the desktop and the sender; it needs the GPU (render) and lingering for its user services
    id "$DEV" >/dev/null 2>&1 || useradd -m -G render,video,audio -s /bin/bash "$DEV"
    usermod -aG render,video,audio "$DEV"
    if [ -s /root/.ssh/authorized_keys ]; then
        install -d -m 700 -o "$DEV" -g "$DEV" "/home/$DEV/.ssh"
        install -m 600 -o "$DEV" -g "$DEV" /root/.ssh/authorized_keys "/home/$DEV/.ssh/authorized_keys"
    fi
    systemctl enable --now sshd
    loginctl enable-linger "$DEV"
}

step_aquamarine() {
    [ -d "$SRC/aquamarine/.git" ] || git clone -q "$AQ_REPO" "$SRC/aquamarine"
    git -C "$SRC/aquamarine" fetch -q origin
    git -C "$SRC/aquamarine" checkout -q --force --detach "$AQ_REV"
    git -C "$SRC/aquamarine" clean -qfdx
    git -C "$SRC/aquamarine" apply "$REPO/patches/aquamarine-0.16-headless-render-node.patch"
    git -C "$SRC/aquamarine" apply "$REPO/patches/aquamarine-0.16-headless-cursor-plane.patch"
    cmake -S "$SRC/aquamarine" -B "$SRC/build/aquamarine" -G Ninja -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INSTALL_PREFIX="$PREFIX/aquamarine" -DCMAKE_INSTALL_LIBDIR=lib -DBUILD_TESTING=OFF
    $NICE ninja -C "$SRC/build/aquamarine" -j "$JOBS"
    ninja -C "$SRC/build/aquamarine" install
    # Arch's Hyprland must find a library of the same soname, or LD_LIBRARY_PATH would do nothing
    local want; want=$(objdump -p /usr/lib/libaquamarine.so | awk '/SONAME/{print $2}')
    [ -e "$PREFIX/aquamarine/lib/$want" ] || { echo "aquamarine: built soname differs from Arch's $want" >&2; exit 1; }
}

step_python() { # static libpython, optimized (PGO + LTO); about 15 minutes on 8 cores
    local t=$SRC/Python-$PY_VERSION.tar.xz d=$SRC/Python-$PY_VERSION
    [ -f "$t" ] || curl -fsSL -o "$t" "https://www.python.org/ftp/python/$PY_VERSION/Python-$PY_VERSION.tar.xz"
    echo "$PY_SHA256  $t" | sha256sum -c -
    rm -rf "$d" && tar -C "$SRC" -xJf "$t"
    (cd "$d" && ./configure --prefix="$PREFIX" --enable-optimizations --with-lto --with-system-expat \
        --with-ensurepip=install >/dev/null)
    $NICE make -C "$d" -j "$JOBS" >/dev/null
    make -C "$d" install >/dev/null
    "$PREFIX/bin/python3" --version
}

step_pymodules() { # PyGObject and pycairo build from source against Arch's GLib and cairo
    "$PREFIX/bin/python3" -m pip install --root-user-action=ignore --upgrade --no-cache-dir pip
    $NICE "$PREFIX/bin/python3" -m pip install --root-user-action=ignore --no-cache-dir --upgrade $PYPI
    "$PREFIX/bin/python3" -m pip list --format=freeze | grep -iE '^(pygobject|pycairo|aiohttp|aioquic|cryptography|pywayland|xkbcommon|websockets|numpy|pillow)=='
}

step_gst-python() { # GStreamer's Python overrides (Gst.Fraction and friends) for our Python, matching Arch's GStreamer
    local t=$SRC/gst-python-$GST_VERSION.tar.xz d=$SRC/gst-python-$GST_VERSION
    [ -f "$t" ] || curl -fsSL -o "$t" "https://gstreamer.freedesktop.org/src/gst-python/gst-python-$GST_VERSION.tar.xz"
    curl -fsSL "https://gstreamer.freedesktop.org/src/gst-python/gst-python-$GST_VERSION.tar.xz.sha256sum" |
        sed "s#  .*#  $t#" | sha256sum -c -
    rm -rf "$d" "$SRC/build/gst-python" && tar -C "$SRC" -xJf "$t"
    local site; site=$("$PREFIX/bin/python3" -c 'import sysconfig; print(sysconfig.get_paths()["platlib"])')
    PKG_CONFIG_PATH=$PREFIX/lib/pkgconfig meson setup "$SRC/build/gst-python" "$d" --prefix="$PREFIX" \
        -Dpython-exe="$PREFIX/bin/python3" -Dpygi-overrides-dir="$site/gi/overrides" -Dtests=disabled -Dplugin=disabled
    $NICE ninja -C "$SRC/build/gst-python"
    ninja -C "$SRC/build/gst-python" install
    "$PREFIX/bin/python3" -c 'import gi; gi.require_version("Gst", "1.0"); from gi.repository import Gst; Gst.init(None); print("Gst", Gst.version_string(), Gst.Fraction(1, 2))'
}

step_desktop() { # dev's headless Hyprland, portals and the scripts they use (files in this folder)
    local h=/home/$DEV here; here=$(dirname "$0")
    install -d -o "$DEV" -g "$DEV" "$h/.config" "$h/.config/hypr" "$h/.config/systemd" "$h/.config/systemd/user" "$h/.local" "$h/.local/bin"
    install -m 644 -o "$DEV" -g "$DEV" "$here/hyprland.lua" "$h/.config/hypr/hyprland.lua"
    sed "s#@HOME@#$h#" "$here/xdph.conf" > "$h/.config/hypr/xdph.conf" && chown "$DEV:$DEV" "$h/.config/hypr/xdph.conf"
    install -m 755 -o "$DEV" -g "$DEV" "$here/hyprland-add-headless-output" "$here/xdph-pick-first-output" "$h/.local/bin/"
    install -m 644 -o "$DEV" -g "$DEV" "$here/hyprland-headless.service" "$h/.config/systemd/user/"
    local p; for p in xdg-desktop-portal-hyprland xdg-desktop-portal-gtk; do
        install -d -o "$DEV" -g "$DEV" "$h/.config/systemd/user/$p.service.d"
        install -m 644 -o "$DEV" -g "$DEV" "$REPO/trial/deploy/$p.service.d/restart.conf" "$h/.config/systemd/user/$p.service.d/"
    done
    sudo -u "$DEV" XDG_RUNTIME_DIR=/run/user/$(id -u "$DEV") systemctl --user daemon-reload
    sudo -u "$DEV" XDG_RUNTIME_DIR=/run/user/$(id -u "$DEV") systemctl --user enable --now pipewire.socket pipewire-pulse.socket wireplumber.service hyprland-headless.service
}

step_trial() { # a copy of the repo's trial/ and tools for dev, a test password, and the sender unit (not started)
    local h=/home/$DEV here; here=$(dirname "$0")
    rm -rf "$h/trial" && cp -r "$REPO/trial" "$h/trial" && chown -R "$DEV:$DEV" "$h/trial"
    local conf=$h/.config/heliostat-arch
    install -d -m 700 -o "$DEV" -g "$DEV" "$conf"
    if [ ! -s "$conf/test-password" ]; then
        (umask 077; head -c 18 /dev/urandom | base64 > "$conf/test-password")
        chown "$DEV:$DEV" "$conf/test-password"
        (cd "$h/trial" && sudo -u "$DEV" "$PREFIX/bin/python3" sender_ws.py --config-dir "$conf" --set-password \
            < "$conf/test-password" > /dev/null)
    fi
    install -m 644 -o "$DEV" -g "$DEV" "$here/heliostat.service" "$h/.config/systemd/user/"
    sudo -u "$DEV" XDG_RUNTIME_DIR=/run/user/$(id -u "$DEV") systemctl --user daemon-reload
}

step_film() { # optional (not in STEPS): Firefox and the YouTube test page 480 shows, for measurements with video
    local h=/home/$DEV here; here=$(dirname "$0")
    pacman -S --noconfirm --needed firefox
    install -d -o "$DEV" -g "$DEV" "$h/.cache" "$h/.cache/heliostat-yt" "$h/.cache/heliostat-ff"
    install -m 644 -o "$DEV" -g "$DEV" "$here/film.html" "$h/.cache/heliostat-yt/index.html"
    install -m 644 -o "$DEV" -g "$DEV" "$here/film-user.js" "$h/.cache/heliostat-ff/user.js"
    install -m 755 -o "$DEV" -g "$DEV" "$here/film-start" "$h/.local/bin/film-start"
}

mkdir -p "$SRC/build" "$PREFIX"
for s in ${@:-$STEPS}; do
    echo "=== $s"
    "step_$s"
done
