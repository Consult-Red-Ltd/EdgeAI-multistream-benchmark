#!/usr/bin/env bash
# Build the four Qualcomm model libraries used in the study, on an x86-64 Linux machine (WSL works):
#   out/libyolo26np_perf.so  out/libyolov6np_perf.so          RB5 Gen2 (HTP v73): VTCM 8 MB, finalize O3, burst vote
#   out/libyolo26np_v68_perf.so  out/libyolov6np_v68_perf.so  Rubik Pi 3 (HTP v68): VTCM left at the default, O3, vote
# Both read the same W8A8 graph; only the graph config compiled into the library differs (patch_htp_cfg.py).
#
#   models/build_qnn_models.sh <work dir> <yolov6n.onnx from the Hailo Model Zoo zip> <dir with the 200 calibration jpgs>
#
# Needs: QNN_SDK_ROOT (QAIRT 2.49.40) and its Python environment active (onnx, onnxruntime, numpy), a second Python in
# Y26_PYTHON with ultralytics 8.4.x, torch, onnx, onnxruntime, opencv-python, and ZIG_PYTHON with `pip install ziglang`.
# Run it from the repository root; see models/README.md.
set -euo pipefail
W=$(realpath -m "$1"); V6SRC=$(realpath "$2"); CAL=$(realpath "$3")
HERE=$(cd "$(dirname "$0")" && pwd); OUT=$HERE/out; mkdir -p "$W" "$OUT"
PY=${PYTHON:-python3}; Y26PY=${Y26_PYTHON:-python3}
cd "$W"
# 1. YOLO26n -> ONNX (+ calibration raw files and list), YOLOv6n -> ONNX cut before decoding
[ -f y26/yolo26n_640_plain.onnx ] || "$Y26PY" "$HERE/export_yolo26n.py" --plain "$CAL" "$W/y26"   # absolute: calib_list.txt keeps the paths
"$PY" "$HERE/prep_yolov6n.py" "$V6SRC" v6_heads.onnx
# 2. two-tensor layout (boxes xyxy px, class scores), then person-only outputs for zonealarm --raw-yolo
"$PY" "$HERE/make_yolonas_layout.py" y26 y26/yolo26n_640_plain.onnx y26_layout.onnx
"$PY" "$HERE/make_yolonas_layout.py" v6 v6_heads.onnx v6_layout.onnx "$V6SRC"
"$PY" "$HERE/make_person_outputs.py" y26_layout.onnx yolo26np.onnx
"$PY" "$HERE/make_person_outputs.py" v6_layout.onnx yolov6np.onnx
# 3. W8A8 conversion, then one library per board
for M in yolo26np yolov6np; do
  "$HERE/convert_pkg.sh" $M $M.onnx y26/calib_list.txt .
  rm -rf pkg_${M}_v68; cp -r pkg_$M pkg_${M}_v68
  "$PY" "$HERE/patch_htp_cfg.py" pkg_$M $M 8 3
  "$PY" "$HERE/patch_htp_cfg.py" pkg_${M}_v68 $M 0 3
  "$PY" "$HERE/xbuild_model.py" pkg_$M $M && cp pkg_$M/lib$M.so "$OUT/lib${M}_perf.so"
  "$PY" "$HERE/xbuild_model.py" pkg_${M}_v68 $M && cp pkg_${M}_v68/lib$M.so "$OUT/lib${M}_v68_perf.so"
done
ls -la "$OUT"/*.so
