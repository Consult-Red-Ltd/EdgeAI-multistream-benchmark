#!/usr/bin/env bash
# The eight Rubik Pi 3 cells. 1080p: first 9 streams on the hardware decoder, the rest in software (hybrid9);
# 640x360: first 16 in hardware (hybrid16). Fan forced to full speed for the whole series (the kernel once switched
# it off by itself). After every run tools/env/rubik.sh checks that no decoder session leaked.
#   . tools/env/rubik.sh && tools/series/rubik.sh [grep -E pattern]
set -u; : "${EB_ROOT:?source tools/env/rubik.sh first}"
. "$EB_ROOT/tools/series/lib.sh"
V6=$EB_MODELS/libyolov6np_v68_perf.so; Y26=$EB_MODELS/libyolo26np_v68_perf.so
H=$(grep -l pwmfan /sys/class/hwmon/hwmon*/name 2>/dev/null | head -1 | xargs -r dirname)
if [ -n "$H" ]; then
  sudo sh -c "while :; do echo 1 > $H/pwm1_enable; echo 255 > $H/pwm1; sleep 10; done" > /dev/null 2>&1 &
  FAN=$!; trap 'sudo kill $FAN 2>/dev/null; sudo pkill -P $FAN 2>/dev/null' EXIT
else
  echo "warning: no pwmfan hwmon found, fan not forced" >&2
fi
cell rubik_qcs6490_hybrid9_raw  h264    "$V6"  18 17 16 15 14
cell rubik_qcs6490_hybrid9_raw  h264    "$Y26" 17 16 15 14 13
cell rubik_qcs6490_hybrid9_raw  h265    "$V6"  15 14 13 12 11
cell rubik_qcs6490_hybrid9_raw  h265    "$Y26" 15 14 13 12 11
cell rubik_qcs6490_hybrid16_raw h264sub "$V6"  22 21 20 19 18
cell rubik_qcs6490_hybrid16_raw h264sub "$Y26" 21 20 19 18 17
cell rubik_qcs6490_hybrid16_raw h265sub "$V6"  21 20 19 18 17
cell rubik_qcs6490_hybrid16_raw h265sub "$Y26" 20 19 18 17 16
