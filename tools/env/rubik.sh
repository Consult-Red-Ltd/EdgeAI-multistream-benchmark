# source me: Rubik Pi 3 (QCS6490, Ubuntu 24.04, QAIRT 2.49 and qtimlqnn from the Qualcomm apt repository)
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"
export EB_OUT=${EB_OUT:-$EB_ROOT/results/rubik-pi3}
# SIGINT, never SIGKILL: a killed process leaks its hardware decoder sessions until a reboot
export EB_WARMUP=20 EB_DURATION=30 EB_COOLDOWN=5 EB_RUN_TIMEOUT=200 EB_STOP_SIGNAL=INT
export GB_STAGGER_MS=500 EB_COUNT_NPU_FAILURES=1
export QNN_QUIET_REAL=${QNN_QUIET_REAL:-/usr/lib/libQnnHtp.so}   # the real backend behind tools/qnnquiet
# after every run: no msm_vidc decoder session may be left open
export EB_AFTER_RUN='n=$(sudo ls /sys/kernel/debug/msm_vidc/core | grep -c inst); [ "$n" = 0 ] || { echo "msm_vidc: $n decoder sessions left open (leak): reboot the board"; exit 1; }'
