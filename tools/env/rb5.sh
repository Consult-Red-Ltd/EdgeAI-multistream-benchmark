# source me (as root): RB5 Gen2 (QCS8550, Ubuntu 22.04 image, QNN 2.51 runtime + qtimlqnn built from the IM SDK sources)
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"
: "${EB_QNN_ROOT:?export EB_QNN_ROOT=<dir with the QNN 2.51 lib/ skel/ include/> (docs/REPRODUCE.md#rb5-gen2)}"
export EB_QNN_ROOT EB_QTI_PLUGINS=${EB_QTI_PLUGINS:-$EB_BUILD/qtimlqnn}
export EB_OUT=${EB_OUT:-$EB_ROOT/results/rb5-gen2}
export EB_WARMUP=30 EB_DURATION=30 EB_COOLDOWN=3 EB_RUN_TIMEOUT=400 EB_STOP_SIGNAL=KILL
# keep the pipeline off the little cores 0-2 (the scheduler packs it there otherwise); interrupts: tools/rb5_irq_pin.sh
export EB_PREFIX="taskset -c 3-7"
export GB_STAGGER_MS=500 EB_COUNT_NPU_FAILURES=1
# QNN 2.51 everywhere (the image's own /usr/lib QNN is 2.31)
export QNN_QUIET_REAL=$EB_QNN_ROOT/lib/libQnnHtp.so LD_LIBRARY_PATH=$EB_QNN_ROOT/lib
export ADSP_LIBRARY_PATH="$EB_QNN_ROOT/skel;/usr/lib/rfsa/adsp;/dsp/cdsp"
export GST_PLUGIN_PATH=$EB_QTI_PLUGINS
# qtimlvconverter engine=gles needs the image's Weston
export XDG_RUNTIME_DIR=$([ -S /run/user/root/wayland-1 ] && echo /run/user/root || echo /run/user/0) WAYLAND_DISPLAY=wayland-1
[ -S "$XDG_RUNTIME_DIR/wayland-1" ] || echo "warning: no Weston socket in $XDG_RUNTIME_DIR: the gles converter will crash" >&2
