#!/usr/bin/env bash
# All eight Raspberry Pi 5 + Hailo-8L cells. Levels start two above the original limits (analysis/expected_results.json).
#   . tools/env/rpi8l.sh && tools/series/rpi8l.sh [grep -E pattern on "<config> <codec> <model>", e.g. 'h265|batch']
# H.264 is decoded in software, H.265 on the hardware HEVC decoder with the fast conversion (*_hwfast).
# YOLO26n uses one shared hailonet with cross-camera batching (*_batch*, hailoroundrobin funnel mode rr_mode=0).
set -u; : "${EB_ROOT:?source tools/env/rpi8l.sh first}"
. "$EB_ROOT/tools/series/lib.sh"
V6=$EB_MODELS/yolov6n_h8l.hef; Y26=$EB_MODELS/yolo26n_h8l.hef
cell rpi5_hailo_trixie              h264    "$V6"  11 10 9 8 7
cell rpi5_hailo_trixie              h264sub "$V6"  20 19 18 17 16
cell rpi5_hailo_trixie_batch        h264    "$Y26" 6 5 4 3
cell rpi5_hailo_trixie_batch        h264sub "$Y26" 6 5 4 3
cell rpi5_hailo_trixie_hwfast       h265    "$V6"  15 14 13 12 11
cell rpi5_hailo_trixie_hwfast       h265sub "$V6"  20 19 18 17 16
cell rpi5_hailo_trixie_batch_hwfast h265    "$Y26" 6 5 4 3
cell rpi5_hailo_trixie_batch_hwfast h265sub "$Y26" 6 5 4 3
