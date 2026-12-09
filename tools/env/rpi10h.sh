# source me: Raspberry Pi 5 + Hailo-10H (Raspberry Pi OS Trixie, HailoRT 5.5.0)
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"
export EB_OUT=${EB_OUT:-$EB_ROOT/results/rpi5-hailo10h}
export EB_WARMUP=15 EB_DURATION=30 EB_COOLDOWN=5 EB_RUN_TIMEOUT=360 EB_STOP_SIGNAL=KILL
# patched hailonet (no-transform with NMS outputs) + nhcwpack, from tools/build/rpi.sh 10h; system plugins untouched
if [ -f "$EB_BUILD/gstnhcw/libgstnhcwpack.so" ]; then
  . "$EB_ROOT/tools/gstnhcw/env.sh"
else
  echo "warning: $EB_BUILD/gstnhcw not built (tools/build/rpi.sh 10h); the nhcw_rr configs need it" >&2
fi
