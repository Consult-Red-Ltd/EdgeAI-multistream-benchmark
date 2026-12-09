#!/usr/bin/env bash
# The eight RB5 Gen2 cells (as root). Interrupts are pinned off the little cores first (tools/rb5_irq_pin.sh, until
# reboot). YOLOv6n 640x360 runs as two gbench processes (one process cannot hold more than 53 QNN graphs, see
# docs/BOTTLENECKS.md); everything else in one process.
#   . tools/env/rb5.sh && tools/series/rb5.sh [grep -E pattern]
set -u; : "${EB_QNN_ROOT:?source tools/env/rb5.sh first}"
. "$EB_ROOT/tools/series/lib.sh"
V6=$EB_MODELS/libyolov6np_perf.so; Y26=$EB_MODELS/libyolo26np_perf.so
mkdir -p "$EB_OUT"; "$EB_ROOT/tools/rb5_irq_pin.sh" pin | tee -a "$EB_OUT/irq_pin.log"
cell rb5gen2_qnn_alarm_hybrid_quiet h264sub "$Y26" 38 37 36 35 34
cell rb5gen2_qnn_alarm_hybrid_quiet h265sub "$Y26" 38 37 36 35 34
cell rb5gen2_qnn_alarm_hybrid_quiet h264    "$Y26" 35 34 33 32 31
cell rb5gen2_qnn_alarm_hybrid_quiet h265    "$Y26" 35 34 33 32 31
cell rb5gen2_qnn_alarm_hybrid_quiet h264    "$V6"  35 34 33 32 31
cell rb5gen2_qnn_alarm_hybrid_quiet h265    "$V6"  35 34 33 32 31
export EB_PROCS=2
cell rb5gen2_qnn_alarm_hybrid_quiet_2p h264sub "$V6" 60 59 58 57 56 55 54
cell rb5gen2_qnn_alarm_hybrid_quiet_2p h265sub "$V6" 60 59 58 57 56 55 54
