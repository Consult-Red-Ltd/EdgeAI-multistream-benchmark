#!/usr/bin/env bash
# Build our components on a Raspberry Pi 5 into $EB_BUILD (default <checkout>/build):
#   zonealarm/zonealarm                      the alarm step (both boards)
#   hailo_post/libyolo26_person_post.so      hailofilter post-process for the NMS-free YOLO26n HEFs
#   10h only: gstnhcw/libgstnhcwpack.so + gstnhcw/sys/ (patched hailonet, see tools/gstnhcw/env.sh)
# usage: tools/build/rpi.sh 8l|10h
# Needs: build-essential pkg-config nlohmann-json3-dev libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev, the hailo-all
# (8L) or HailoRT 5.5.0 (10H) packages with their headers in /usr/include/hailo, and for 10h: git cmake.
set -eu
BOARD=${1:?usage: rpi.sh 8l|10h}
ROOT=$(cd "$(dirname "$0")/../.." && pwd); B=${EB_BUILD:-$ROOT/build}
mkdir -p "$B/zonealarm" "$B/hailo_post"
g++ -O2 -std=c++17 "$ROOT/tools/zonealarm/zonealarm.cpp" -o "$B/zonealarm/zonealarm"
g++ -std=c++17 -O2 -shared -fPIC -I/usr/include/hailo/tappas -I/usr/include/hailo \
  $(pkg-config --cflags gstreamer-1.0 glib-2.0) "$ROOT/tools/hailo_post/hailo_yolo26_person.cpp" \
  -o "$B/hailo_post/libyolo26_person_post.so"
echo "built $B/zonealarm/zonealarm $B/hailo_post/libyolo26_person_post.so"
[ "$BOARD" = 10h ] || exit 0

# --- Hailo-10H: nhcwpack element + hailonet from the HailoRT v5.5.0 sources with tools/gstnhcw/hailonet_no_transform_ops.patch
G=$B/gstnhcw; mkdir -p "$G/sys"
gcc -O3 -mcpu=cortex-a76 -shared -fPIC "$ROOT/tools/gstnhcw/gstnhcwpack.c" -o "$G/libgstnhcwpack.so" \
  $(pkg-config --cflags --libs gstreamer-1.0 gstreamer-base-1.0 gstreamer-video-1.0)
S=$B/src; mkdir -p "$S"
if [ ! -d "$S/hailort" ]; then
  git clone -q --depth 1 --branch v5.5.0 --filter=blob:none --sparse https://github.com/hailo-ai/hailort "$S/hailort"
  git -C "$S/hailort" sparse-checkout set hailort/libhailort/bindings/gstreamer
  git -C "$S/hailort" apply "$ROOT/tools/gstnhcw/hailonet_no_transform_ops.patch"
fi
cd "$S/hailort/hailort/libhailort/bindings/gstreamer"
mkdir -p build && cd build && cmake .. -DCMAKE_BUILD_TYPE=Release > /dev/null && make -j4
SYS=$(pkg-config --variable=pluginsdir gstreamer-1.0)
find "$G/sys" -maxdepth 1 -type l -delete
for f in "$SYS"/*; do b=$(basename "$f"); [ "$b" = libgsthailo.so ] || ln -s "$f" "$G/sys/$b"; done
cp libgsthailo.so "$G/sys/"
rm -f "$G/registry.bin"
. "$ROOT/tools/gstnhcw/env.sh"
gst-inspect-1.0 nhcwpack > /dev/null && gst-inspect-1.0 hailonet | grep -m1 Filename
echo "built $G"
