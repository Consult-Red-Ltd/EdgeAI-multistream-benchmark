# source me: Raspberry Pi 5 + Hailo-8L (Raspberry Pi OS Trixie, HailoRT 4.23, TAPPAS)
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"
export EB_OUT=${EB_OUT:-$EB_ROOT/results/rpi5-hailo8l}
export EB_WARMUP=15 EB_DURATION=30 EB_COOLDOWN=5 EB_RUN_TIMEOUT=360 EB_STOP_SIGNAL=KILL
