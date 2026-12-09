#!/usr/bin/env bash
# Build our components on a Qualcomm board into $EB_BUILD (default <checkout>/build):
#   zonealarm/zonealarm                 the alarm step (--raw-yolo reads the person-only model outputs)
#   qnnquiet/libQnnHtpQuiet.so          QNN backend shim: qtimlqnn's logger at ERROR instead of VERBOSE
#   rb5 only: qtimlqnn/libgstqtimlqnn.so, the inference element from the open IM SDK sources (the RB5 Gen2 image has none)
# usage: tools/build/qcom.sh rubik|rb5
# Needs: build-essential pkg-config nlohmann-json3-dev git, GStreamer development headers, and the QNN headers
# (include/QNN of the QAIRT SDK) in EB_QNN_INCLUDE, or in $EB_QNN_ROOT/include/QNN, or in /usr/include/QNN.
set -eu
BOARD=${1:?usage: qcom.sh rubik|rb5}
ROOT=$(cd "$(dirname "$0")/../.." && pwd); B=${EB_BUILD:-$ROOT/build}
QI=${EB_QNN_INCLUDE:-}
for c in "${EB_QNN_ROOT:-/nonexistent}/include/QNN" /usr/include/QNN; do [ -n "$QI" ] || { [ -f "$c/QnnInterface.h" ] && QI=$c; }; done
[ -f "$QI/QnnInterface.h" ] || { echo "QNN headers not found: export EB_QNN_INCLUDE=<QAIRT SDK>/include/QNN"; exit 2; }
mkdir -p "$B/zonealarm" "$B/qnnquiet"
g++ -O2 -std=c++17 "$ROOT/tools/zonealarm/zonealarm.cpp" -o "$B/zonealarm/zonealarm"
gcc -O2 -shared -fPIC -I"$QI" -o "$B/qnnquiet/libQnnHtpQuiet.so" "$ROOT/tools/qnnquiet/qnn_quiet_backend.c" -ldl -lpthread
echo "built $B/zonealarm/zonealarm $B/qnnquiet/libQnnHtpQuiet.so (QNN headers: $QI)"
[ "$BOARD" = rb5 ] || exit 0

# --- RB5 Gen2: qtimlqnn from CodeLinaro gst-plugins-qti-oss, branch im-sdk.lnx.1.0.0.r8-rel (the newest branch that
# compiles against the image's GStreamer 1.20 and Qualcomm base libraries), built by hand without its CMake project.
S=$B/src/gst-plugins-qti-oss; P=$B/qtimlqnn; mkdir -p "$P"
if [ ! -d "$S" ]; then
  git clone -q --depth 1 --filter=blob:none --sparse -b im-sdk.lnx.1.0.0.r8-rel \
    https://git.codelinaro.org/clo/le/platform/vendor/qcom-opensource/gst-plugins-qti-oss "$S"
  git -C "$S" sparse-checkout set gst-plugin-mlqnn
fi
cd "$S/gst-plugin-mlqnn"
cp config.h.in config.h; sed -i "s/@PROJECT_VERSION@/1.0.0/" config.h
INC="-I. -I/usr/include/kalama/gstreamer-1.0 -I$QI $(pkg-config --cflags gstreamer-1.0 gstreamer-base-1.0 gstreamer-allocators-1.0)"
gcc -O2 -fPIC -DHAVE_CONFIG_H $INC -c mlqnn.c -o mlqnn.o
g++ -std=c++17 -O2 -fPIC -DHAVE_CONFIG_H $INC -c ml-qnn-engine.cc -o ml-qnn-engine.o
g++ -shared -o "$P/libgstqtimlqnn.so" mlqnn.o ml-qnn-engine.o -L/usr/lib -lgstqtimlbase -lgstqtiutilsbase -lqtimlmeta \
  $(pkg-config --libs gstreamer-1.0 gstreamer-base-1.0 gstreamer-allocators-1.0) -ldl
GST_PLUGIN_PATH=$P gst-inspect-1.0 qtimlqnn | grep -m1 Filename
echo "built $P/libgstqtimlqnn.so"
