#!/bin/bash
# Build Hyprland 0.57.2 and xdg-desktop-portal-hyprland 1.5.0 on Debian 13 into their own prefix, /opt/hypr-057.
#
# Run as root on the host (container 480), from a copy of the repo (it reads ../../../patches):
#   sudo trial/deploy/hypr-057/build.sh            # every step, in order
#   sudo trial/deploy/hypr-057/build.sh hyprland   # one step (the names are in STEPS below)
#
# Nothing outside $PREFIX and $SRC is changed except the Debian -dev packages the "apt" step installs. The Debian
# Hyprland packages and /opt/aq-rn (Hyprland 0.55.2 with aquamarine 0.11.0) stay as they are, as the way back.
#
# Debian 13 has everything else, but some pieces are too old for 0.57.2, so they are built here too:
# - GCC 16 (Debian has 14): the hypr* libraries and Hyprland use C++26 library features that libstdc++ 14 lacks
#   (vector::append_range) and 15 too (ranges::starts_with); Hyprland's own Nix build uses GCC 16.
#   It goes into its own prefix, $GCC_PREFIX, used only to build; its libstdc++ and libgcc_s are copied into
#   $PREFIX/lib, where the run path finds them. Debian 13 and its backports have no GCC newer than 14.
# - Lua 5.5 (Debian has 5.4), wayland-protocols >= 1.49 (1.44), libinput >= 1.29 (1.28.1), xkbcommon >= 1.11 (1.7.0).
# Every component is at its newest release (owner, 3 Dec 2026), or at the revision Hyprland 0.57.2's flake.lock pins
# where that is newer than the last release (checked 3 Dec 2026). Every binary and library in the prefix
# carries a run path to $PREFIX/lib, so nothing needs LD_LIBRARY_PATH and the system libraries are not replaced.
set -euo pipefail

PREFIX=${PREFIX:-/opt/hypr-057}
SRC=${SRC:-/opt/src/hypr-057}
JOBS=${JOBS:-4}
NICE=${NICE:-nice -n 19}
GCC_PREFIX=${GCC_PREFIX:-/opt/gcc-16}
PATCHES=${PATCHES:-$(cd "$(dirname "$0")/../../.." && pwd)/patches}

STEPS="apt gcc lua wayland-protocols xkbcommon libinput hyprwayland-scanner hyprutils hyprlang hyprcursor hyprgraphics
hyprwire hyprland-protocols aquamarine hyprland xdph"

# name, repository, revision (the newest tag, or the commit 0.57.2's flake.lock pins where that is newer)
declare -A REPO REV
REPO[Hyprland]=https://github.com/hyprwm/Hyprland.git;                          REV[Hyprland]=v0.57.2
REPO[aquamarine]=https://github.com/hyprwm/aquamarine.git;                      REV[aquamarine]=9887f39574  # 0.16.0 + 6 fixes
REPO[hyprutils]=https://github.com/hyprwm/hyprutils.git;                        REV[hyprutils]=v0.14.4
REPO[hyprlang]=https://github.com/hyprwm/hyprlang.git;                          REV[hyprlang]=9508458be3    # 0.6.8 + 8
REPO[hyprcursor]=https://github.com/hyprwm/hyprcursor.git;                      REV[hyprcursor]=v0.1.14
REPO[hyprgraphics]=https://github.com/hyprwm/hyprgraphics.git;                  REV[hyprgraphics]=v0.7.0
REPO[hyprwire]=https://github.com/hyprwm/hyprwire.git;                          REV[hyprwire]=a546e42d45    # 0.3.1 + 8
REPO[hyprland-protocols]=https://github.com/hyprwm/hyprland-protocols.git;      REV[hyprland-protocols]=cd1aba6bd7  # 0.8.0 + 1
REPO[hyprwayland-scanner]=https://github.com/hyprwm/hyprwayland-scanner.git;    REV[hyprwayland-scanner]=62e62c1ca2  # 0.4.6 + 1
REPO[xdg-desktop-portal-hyprland]=https://github.com/hyprwm/xdg-desktop-portal-hyprland.git
REV[xdg-desktop-portal-hyprland]=85450448ea  # 1.5.0 + 1 (input capture fix)
REPO[wayland-protocols]=https://gitlab.freedesktop.org/wayland/wayland-protocols.git; REV[wayland-protocols]=1.50
REPO[libinput]=https://gitlab.freedesktop.org/libinput/libinput.git;            REV[libinput]=1.32.0
REPO[libxkbcommon]=https://github.com/xkbcommon/libxkbcommon.git;               REV[libxkbcommon]=xkbcommon-1.13.2
GCC_VERSION=16.2.0   # https://ftp.gnu.org/gnu/gcc/, signature checked with gnu-keyring.gpg on 3 Dec 2026
GCC_SHA256=e6738e29597f733270731aa90600f37ffdc045079dfc27ec7e8192cc81085c3e
LUA_VERSION=5.5.1
LUA_SHA256=1c4b4068d67061f2a2231ad2b5422e77acea1487ea9890f6320af614f4373dce

export PKG_CONFIG_PATH=$PREFIX/lib/pkgconfig:$PREFIX/share/pkgconfig
export CMAKE_PREFIX_PATH=$PREFIX
export PATH=$PREFIX/bin:$PATH
export LDFLAGS="-Wl,-rpath,$PREFIX/lib"
if [ -x "$GCC_PREFIX/bin/g++" ]; then export CC=$GCC_PREFIX/bin/gcc CXX=$GCC_PREFIX/bin/g++; fi

fetch() { # name: clone if needed, then check out the pinned revision with a clean tree
    local n=$1
    if [ ! -d "$SRC/$n/.git" ]; then
        if [[ ${REV[$n]} =~ ^[0-9a-f]{10,}$ ]]; then git clone -q "${REPO[$n]}" "$SRC/$n"
        else git clone -q --depth 1 --branch "${REV[$n]}" "${REPO[$n]}" "$SRC/$n"; fi  # a tag: its tree is enough
    fi
    if [ -f "$SRC/$n/.git/shallow" ]; then git -C "$SRC/$n" fetch -q --depth 1 origin tag "${REV[$n]}"
    else git -C "$SRC/$n" fetch -q --tags origin 2>/dev/null || true; fi
    git -C "$SRC/$n" checkout -q --force --detach "${REV[$n]}"
    git -C "$SRC/$n" reset -q --hard
    git -C "$SRC/$n" clean -qfdx
    git -C "$SRC/$n" submodule update -q --init --recursive
}

cmk() { # name [cmake options]: configure, build and install a CMake project
    # Debian's libseat.pc names /usr/lib/x86_64-linux-gnu, and CMake then finds Debian's older libinput there before
    # ours, so the two libraries that exist in both places are named outright.
    local n=$1; shift
    rm -rf "$SRC/build/$n"
    cmake -S "$SRC/$n" -B "$SRC/build/$n" -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PREFIX" \
        -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_INSTALL_RPATH="$PREFIX/lib" -DBUILD_TESTING=OFF         -Dpkgcfg_lib_deps_input="$PREFIX/lib/libinput.so" -Dpkgcfg_lib_deps_xkbcommon="$PREFIX/lib/libxkbcommon.so"         --no-warn-unused-cli "$@"
    $NICE cmake --build "$SRC/build/$n" -j "$JOBS"
    cmake --install "$SRC/build/$n"
}

msn() { # name [meson options]: the same for a Meson project
    local n=$1; shift
    rm -rf "$SRC/build/$n"
    meson setup "$SRC/build/$n" "$SRC/$n" --prefix="$PREFIX" --libdir=lib --buildtype=release "$@"
    $NICE ninja -C "$SRC/build/$n" -j "$JOBS"
    ninja -C "$SRC/build/$n" install
}

step_apt() {
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential cmake git curl pkg-config meson ninja-build bison \
        libwayland-dev libdrm-dev libgbm-dev libgles-dev libegl-dev libpixman-1-dev libseat-dev libdisplay-info-dev \
        hwdata libudev-dev libgudev-1.0-dev libmtdev-dev libevdev-dev libwacom-dev libeis-dev liblcms2-dev \
        libcanberra-dev uuid-dev libre2-dev libmuparser-dev libcairo2-dev libpango1.0-dev libxcursor-dev \
        libglib2.0-dev libtomlplusplus-dev libzip-dev librsvg2-dev libjxl-dev libwebp-dev libmagic-dev libjpeg-dev \
        libpng-dev libheif-dev libpugixml-dev libffi-dev libsdbus-c++-dev libpipewire-0.3-dev libspa-0.2-dev \
        libgmp-dev libmpfr-dev libmpc-dev flex         glslang-dev glslang-tools libxml2-dev xsltproc libreadline-dev xkb-data \
        libx11-xcb-dev libxcb-xkb-dev libxcb-errors-dev libxcb-icccm4-dev libxcb-composite0-dev libxcb-res0-dev \
        libxcb-xfixes0-dev libxcb-render-util0-dev xwayland
}

step_gcc() { # C and C++ only, no bootstrap (Debian's GCC 14 builds it once); skipped when already built
    local d=$SRC/gcc-$GCC_VERSION
    if [ "$("$GCC_PREFIX/bin/g++" -dumpfullversion 2>/dev/null)" = "$GCC_VERSION" ]; then
        export CC=$GCC_PREFIX/bin/gcc CXX=$GCC_PREFIX/bin/g++
        mkdir -p "$PREFIX/lib"
        cp -a "$GCC_PREFIX"/lib64/libstdc++.so.6* "$GCC_PREFIX"/lib64/libgcc_s.so.1 "$PREFIX/lib/"
        rm -f "$PREFIX"/lib/libstdc++.so.6*-gdb.py
        return
    fi
    if [ ! -d "$d" ]; then
        [ -f "$SRC/gcc-$GCC_VERSION.tar.xz" ] ||
            curl -fsSL -o "$SRC/gcc-$GCC_VERSION.tar.xz" "https://ftp.gnu.org/gnu/gcc/gcc-$GCC_VERSION/gcc-$GCC_VERSION.tar.xz"
        echo "$GCC_SHA256  $SRC/gcc-$GCC_VERSION.tar.xz" | sha256sum -c -
        tar -C "$SRC" -xJf "$SRC/gcc-$GCC_VERSION.tar.xz"
    fi
    rm -rf "$SRC/build/gcc" && mkdir -p "$SRC/build/gcc"
    (cd "$SRC/build/gcc" && env -u CC -u CXX -u LDFLAGS "$d/configure" --prefix="$GCC_PREFIX"         --enable-languages=c,c++ --disable-multilib --disable-bootstrap --disable-nls --with-system-zlib)
    (cd "$SRC/build/gcc" && env -u CC -u CXX -u LDFLAGS $NICE make -j "$JOBS" && env -u CC -u CXX -u LDFLAGS make install-strip)
    export CC=$GCC_PREFIX/bin/gcc CXX=$GCC_PREFIX/bin/g++
    mkdir -p "$PREFIX/lib"
    cp -a "$GCC_PREFIX"/lib64/libstdc++.so.6* "$GCC_PREFIX"/lib64/libgcc_s.so.1 "$PREFIX/lib/"
    rm -f "$PREFIX"/lib/libstdc++.so.6*-gdb.py
}

step_lua() { # Lua's own makefile builds a static library; Hyprland links it in. Debian has no 5.5, so write a .pc.
    local d=$SRC/lua-$LUA_VERSION
    if [ ! -d "$d" ]; then
        curl -fsSL -o "$SRC/lua-$LUA_VERSION.tar.gz" "https://www.lua.org/ftp/lua-$LUA_VERSION.tar.gz"
        echo "$LUA_SHA256  $SRC/lua-$LUA_VERSION.tar.gz" | sha256sum -c -
        tar -C "$SRC" -xzf "$SRC/lua-$LUA_VERSION.tar.gz"
    fi
    $NICE make -C "$d" -j "$JOBS" linux MYCFLAGS=-fPIC
    make -C "$d" install INSTALL_TOP="$PREFIX"
    mkdir -p "$PREFIX/lib/pkgconfig"
    cat > "$PREFIX/lib/pkgconfig/lua5.5.pc" <<EOF
prefix=$PREFIX
libdir=\${prefix}/lib
includedir=\${prefix}/include

Name: Lua
Description: Lua $LUA_VERSION, static, built for Hyprland
Version: $LUA_VERSION
Libs: -L\${libdir} -llua -lm
Cflags: -I\${includedir}
EOF
}

step_wayland-protocols() { fetch wayland-protocols; msn wayland-protocols -Dtests=false; }

step_xkbcommon() { # keymaps stay Debian's (xkb-data): point it at /usr/share/X11
    fetch libxkbcommon
    msn libxkbcommon -Denable-docs=false -Denable-tools=false -Denable-x11=false -Denable-wayland=false \
        -Denable-bash-completion=false -Dxkb-config-root=/usr/share/X11/xkb -Dx-locale-root=/usr/share/X11/locale
}

step_libinput() { # udev rules go into the prefix, not /usr/lib/udev
    fetch libinput
    msn libinput -Ddocumentation=false -Ddebug-gui=false -Dtests=false -Dinstall-tests=false -Dlibwacom=true \
        -Dzshcompletiondir=no -Dudev-dir="$PREFIX/lib/udev" -Dlua-plugins=disabled
}

step_hyprwayland-scanner() { fetch hyprwayland-scanner; cmk hyprwayland-scanner; }
step_hyprutils()    { fetch hyprutils;    cmk hyprutils; }
step_hyprlang()     { fetch hyprlang;     cmk hyprlang; }
step_hyprcursor()   { fetch hyprcursor;   cmk hyprcursor; }
step_hyprgraphics() { fetch hyprgraphics; cmk hyprgraphics; }
step_hyprwire()     { fetch hyprwire;     cmk hyprwire; }
step_hyprland-protocols() { fetch hyprland-protocols; cmk hyprland-protocols; }

step_aquamarine() { # with our two patches: a render device for the headless backend, and a cursor plane
    fetch aquamarine
    git -C "$SRC/aquamarine" apply "$PATCHES/aquamarine-0.16-headless-render-node.patch"
    git -C "$SRC/aquamarine" apply "$PATCHES/aquamarine-0.16-headless-cursor-plane.patch"
    cmk aquamarine
}

step_hyprland() { # no hyprpm: Heliostat uses no plugins
    fetch Hyprland
    cmk Hyprland -DNO_HYPRPM=ON
}

step_xdph() { # the portal without its own share picker (it needs hyprtoolkit); Heliostat's xdph.conf names a script
    fetch xdg-desktop-portal-hyprland
    sed -i 's/^add_subdirectory(hyprland-share-picker)/# &/' "$SRC/xdg-desktop-portal-hyprland/CMakeLists.txt"
    cmk xdg-desktop-portal-hyprland -DCMAKE_INSTALL_LIBEXECDIR=libexec
}

mkdir -p "$SRC/build" "$PREFIX"
for s in ${@:-$STEPS}; do
    echo "=== $s"
    "step_$s"
done
echo "=== done: $("$PREFIX/bin/Hyprland" --version 2>/dev/null | head -1 || echo 'Hyprland not built yet')"
