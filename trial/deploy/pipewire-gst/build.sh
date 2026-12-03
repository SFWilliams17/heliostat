#!/bin/sh
# Build PipeWire's GStreamer plugin (pipewiresrc) with patches/pipewire-1.4-gst-renegotiation.patch and install it for
# the current user, in GStreamer's per-user plugin folder. Only for PipeWire 1.4.x: from 1.5.81 on the fix is upstream.
#
# Without it, pipewiresrc 1.4.x cannot follow the screen cast when the desktop changes size, and the sender has to
# open a new cast for every size change (resize.py). Undo: rm ~/.local/share/gstreamer-1.0/plugins/libgstpipewire.so
#
# Needs: gcc pkg-config curl patch libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev libpipewire-0.3-dev
# Run as the user that runs the sender: sh build.sh /path/to/heliostat/patches/pipewire-1.4-gst-renegotiation.patch
set -eu
PATCH=$(realpath "${1:?usage: build.sh <path to pipewire-1.4-gst-renegotiation.patch>}")
VERSION=$(pkg-config --modversion libpipewire-0.3)
case "$VERSION" in
  1.4.*) ;;
  *) echo "PipeWire $VERSION: the plugin needs no patch (only 1.4.x does)"; exit 0 ;;
esac
DEST=${XDG_DATA_HOME:-$HOME/.local/share}/gstreamer-1.0/plugins
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"
curl -sfL "https://gitlab.freedesktop.org/pipewire/pipewire/-/archive/$VERSION/pipewire-$VERSION.tar.gz" \
  | tar xz --strip-components=1 "pipewire-$VERSION/src/gst"
patch -p1 < "$PATCH"
DMA_DRM=0
if pkg-config --atleast-version=1.23.1 gstreamer-allocators-1.0; then DMA_DRM=1; fi
cat > src/gst/config.h <<EOF
#define PACKAGE "pipewire"
#define PACKAGE_VERSION "$VERSION-heliostat"
#define HAVE_GSTREAMER_DEVICE_PROVIDER 1
$( [ "$DMA_DRM" = 1 ] && echo "#define HAVE_GSTREAMER_DMA_DRM 1" )
EOF
cd src/gst
# shellcheck disable=SC2046
gcc -shared -fPIC -O2 -g -I. -I.. -o libgstpipewire.so \
  gstpipewire.c gstpipewirecore.c gstpipewireclock.c gstpipewireformat.c gstpipewirepool.c gstpipewiresink.c \
  gstpipewiresrc.c gstpipewirestream.c gstpipewiredeviceprovider.c \
  $(pkg-config --cflags --libs gstreamer-1.0 gstreamer-base-1.0 gstreamer-video-1.0 gstreamer-audio-1.0 \
    gstreamer-allocators-1.0 libpipewire-0.3) -lm
mkdir -p "$DEST"
install -m 0644 libgstpipewire.so "$DEST/libgstpipewire.so"
echo "installed $DEST/libgstpipewire.so (PipeWire $VERSION with the renegotiation patch)"
gst-inspect-1.0 pipewiresrc | grep -E "^ +(Filename|Version)"
