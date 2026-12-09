#!/usr/bin/env bash
# QAIRT W8A8 conversion of an ONNX model into a QNN model package (generated C++ + weights + the SDK's model wrapper).
#   convert_pkg.sh <name> <model.onnx> <calib_list.txt> <work dir>    -> <work dir>/pkg_<name>/{jni,inc}
# Weights 8 bit per channel, activations 8 bit with entropy calibration, bias 32 bit. Input NHWC [1,640,640,3].
# Needs QNN_SDK_ROOT (QAIRT 2.49.40) and the Python environment QAIRT asks for (its converter imports onnx, numpy, ...).
set -euo pipefail
NAME=$1 ONNX=$(realpath "$2") CALIB=$(realpath "$3") W=$(realpath -m "$4")
: "${QNN_SDK_ROOT:?export QNN_SDK_ROOT=<QAIRT SDK root>}"
export PYTHONPATH=$QNN_SDK_ROOT/lib/python${PYTHONPATH:+:$PYTHONPATH}
export PATH=$QNN_SDK_ROOT/bin/x86_64-linux-clang:$PATH LD_LIBRARY_PATH=$QNN_SDK_ROOT/lib/x86_64-linux-clang
C=$W/conv_$NAME; mkdir -p "$C"; cd "$C"
qnn-onnx-converter -i "$ONNX" -o m.cpp --input_dim images 1,640,640,3 --input_layout images NHWC \
  --input_list "$CALIB" --weights_bitwidth 8 --bias_bitwidth 32 --use_per_channel_quantization \
  --act_bitwidth 8 --act_quantizer_calibration entropy > conv.log 2>&1 || { tail -20 conv.log; exit 1; }
P=$W/pkg_$NAME; rm -rf "$P"; mkdir -p "$P/jni" "$P/inc"
J=$QNN_SDK_ROOT/share/QNN/converter/jni
cp "$J"/*.cpp "$J"/*.hpp "$J/linux/QnnModelPal.cpp" "$P/jni/"
cp -r "$QNN_SDK_ROOT/include/QNN" "$P/inc/QNN"
cp m.cpp "$P/jni/$NAME.cpp"; cp m.bin "$P/jni/$NAME.bin"
echo "package $P"
