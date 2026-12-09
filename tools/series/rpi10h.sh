#!/usr/bin/env bash
# The eight Raspberry Pi 5 + Hailo-10H cells, in two parts. Power-cycle the board (not a reboot) before each part:
# HailoRT 5.5.0 keeps module memory after every pipeline start/stop and YOLO26n slows down as it fills
# (docs/BOTTLENECKS.md). Each part starts and ends with a hailortcli benchmark of its model, logged next to the results.
#   . tools/env/rpi10h.sh && tools/series/rpi10h.sh y26|v6 [grep -E pattern]
# H.264 is decoded in software, H.265 on the hardware HEVC decoder with the fast conversion (*_hwfast).
# YOLOv6n 640x360: NHCW repack + one shared hailonet (*_nhcw_rr*); everything else one hailonet per camera.
set -u; : "${EB_ROOT:?source tools/env/rpi10h.sh first}"
PART=${1:-}; shift || true
. "$EB_ROOT/tools/series/lib.sh"
V6=$EB_MODELS/yolov6n_h10_v5.5.0.hef; Y26=$EB_MODELS/yolo26n_h10_v5.5.0.hef
npu_check() {   # <hef> <minimum FPS> <when>
  mkdir -p "$EB_OUT"
  local out fps
  out=$(hailortcli benchmark --time-to-run 15 "$1" 2>&1); echo "$out" >> "$EB_OUT/npu_check.log"
  # Older HailoRT prints a "hw_only" line; HailoRT 5.5.0 prints "<network>: FPS: <value>" in its summary.
  fps=$(echo "$out" | grep -m1 'hw_only' | grep -Eo '[0-9]+\.[0-9]+' | head -1)
  [ -n "$fps" ] || fps=$(echo "$out" | grep -m1 -E 'FPS: *[0-9]' | grep -Eo '[0-9]+\.[0-9]+' | head -1)
  echo "$(date '+%F %T') $3: hailortcli benchmark $(basename "$1"): ${fps:-?} FPS (expected >= $2)" | tee -a "$EB_OUT/npu_check.log"
  if [ -z "$fps" ]; then   # an unreadable result must never pass as healthy
    echo "cannot read the FPS from hailortcli benchmark (see $EB_OUT/npu_check.log)"
    [ "$3" = before ] && exit 6
    return 0
  fi
  awk -v f="$fps" -v m="$2" 'BEGIN { exit !(f >= m) }' \
    || { echo "NPU below its normal throughput: power-cycle the board"; [ "$3" = before ] && exit 6; }
  return 0
}
case $PART in
  y26)
    npu_check "$Y26" 180 before
    cell rpi5_hailo10h_trixie        h264sub "$Y26" 14 13 12 11 10
    cell rpi5_hailo10h_trixie_hwfast h265sub "$Y26" 14 13 12 11 10
    cell rpi5_hailo10h_trixie        h264    "$Y26" 11 10 9 8 7
    cell rpi5_hailo10h_trixie_hwfast h265    "$Y26" 14 13 12 11 10
    npu_check "$Y26" 180 after ;;
  v6)
    npu_check "$V6" 235 before
    cell rpi5_hailo10h_trixie               h264    "$V6" 11 10 9 8 7
    cell rpi5_hailo10h_trixie_hwfast        h265    "$V6" 16 15 14 13 12
    cell rpi5_hailo10h_trixie_nhcw_rr        h264sub "$V6" 24 23 22 21 20
    cell rpi5_hailo10h_trixie_nhcw_rr_hwfast h265sub "$V6" 28 27 26 25 24
    npu_check "$V6" 235 after ;;
  *) echo "usage: tools/series/rpi10h.sh y26|v6 [pattern]"; exit 2 ;;
esac
