#!/usr/bin/env bash
# Find the camera limit of one cell (config + codec + model) in zone-alarm mode.
#
#   tools/find_limit.sh <config.yaml> <codec> <model file> <level> [<level> ...]      levels from HIGH to LOW
#
# Each level runs up to EB_REPS (3) repetitions. The first failing repetition moves one level down. The first level
# whose repetitions all pass is the limit. Start one or two levels above the expected limit: the failing level above
# the limit is part of the result (it shows what fails there). If the first level given already holds, the limit may
# be higher and the script says so. Every repetition is a new gbench process; pass/fail as in tools/verdict.py.
#
# Source the board environment first (tools/env/<board>.sh). It sets:
#   EB_SENDER_HOST              RTSP sender address (required)
#   EB_WARMUP EB_DURATION EB_COOLDOWN      seconds (default 15 / 30 / 5)
#   EB_RUN_TIMEOUT EB_STOP_SIGNAL          hard limit per run and the signal sent then (default 360 s, KILL)
#   EB_PREFIX                   command prefix for gbench, e.g. "taskset -c 3-7"
#   EB_COUNT_NPU_FAILURES=1     Qualcomm: log qtimlqnn errors and count "Graph execution failed" per run
#   EB_PROCS=2                  two gbench processes with ceil(N/2) and floor(N/2) cameras, judged together
#   EB_AFTER_RUN                shell command run after every run; a non-zero exit stops the series (exit 5)
#   EB_OUT                      result root (default results/<board>, see the env scripts)
#
# Output: one gbench run directory per repetition under $EB_OUT (two-process runs: the combined directory there, the
# single processes under $EB_OUT/_parts), gbench logs in $EB_OUT/logs, one line per run in $EB_OUT/progress.log.
# Exit: 0 = done (see the LIMIT line), 2 = usage or setup error, 5 = stopped by EB_AFTER_RUN.
set -u
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT" || exit 2
[ $# -ge 4 ] || { sed -n '2,25p' "$0"; exit 2; }
CFG=$1 CODEC=$2 MODEL=$3; shift 3; LEVELS=("$@")
[ -f "$CFG" ] || { echo "no config $CFG"; exit 2; }
[ -f "$MODEL" ] || { echo "no model $MODEL"; exit 2; }
[ -n "${EB_SENDER_HOST:-}" ] || { echo "EB_SENDER_HOST is not set: source tools/env/<board>.sh"; exit 2; }
NAME=$(basename "$CFG" .yaml)
OUT=${EB_OUT:-results/$NAME}; LOGS=$OUT/logs; PROG=$OUT/progress.log; mkdir -p "$LOGS"
CELL="$NAME $CODEC $(basename "$MODEL")"
REPS=${EB_REPS:-3}
ulimit -n 65536 2>/dev/null

say() { echo "$(date '+%F %T') $*" | tee -a "$PROG"; }
dirs() { ls -d "$1"/*/ 2>/dev/null | grep -v '/_parts/$\|/logs/$' | sort; }
newdir() { comm -13 <(echo "$1") <(dirs "$2") | tail -1; }

gb() {   # <out dir> <cameras> <log>
  if [ "${EB_COUNT_NPU_FAILURES:-0}" = 1 ]; then export GST_DEBUG="ml-qnn-engine:1" GST_DEBUG_NO_COLOR=1; fi
  timeout -s "${EB_STOP_SIGNAL:-KILL}" "${EB_RUN_TIMEOUT:-360}" ${EB_PREFIX:-} python3 -m gbench run --config "$CFG" \
    --mode zone-alarm --codec "$CODEC" --streams "$2" --model "$MODEL" --warmup "${EB_WARMUP:-15}" \
    --duration "${EB_DURATION:-30}" --cooldown "${EB_COOLDOWN:-5}" --out-dir "$1" > "$3" 2>&1
}

one() {   # <cameras> -> prints the verdict line
  local n=$1 tag d npu=""
  tag=$LOGS/${NAME}_${CODEC}_$(basename "$MODEL" | sed 's/\.[a-z]*$//')_N${n}_$(date +%H%M%S)
  if [ "${EB_PROCS:-1}" = 2 ]; then
    local p1=$OUT/_parts/p1 p2=$OUT/_parts/p2 b1 b2 d1 d2
    mkdir -p "$p1" "$p2"; b1=$(dirs "$p1"); b2=$(dirs "$p2")
    gb "$p1" $(((n + 1) / 2)) "${tag}_p1.log" & gb "$p2" $((n / 2)) "${tag}_p2.log" & wait
    sleep 8
    d1=$(newdir "$b1" "$p1"); d2=$(newdir "$b2" "$p2")
    [ -n "$d1" ] && [ -n "$d2" ] || { echo "FAIL no result (see ${tag}_p*.log)"; return; }
    for x in "$d1:${tag}_p1.log" "$d2:${tag}_p2.log"; do
      python3 tools/verdict.py check "${x%%:*}" --npu-log "${x#*:}" > /dev/null
    done
    d=$(python3 tools/verdict.py combine "$d1" "$d2" "$OUT") || { echo "FAIL could not combine $d1 $d2"; return; }
    python3 tools/verdict.py check "$d"
  else
    local before; before=$(dirs "$OUT")
    gb "$OUT" "$n" "$tag.log"
    sleep 8
    d=$(newdir "$before" "$OUT")
    [ -n "$d" ] || { echo "FAIL no result (see $tag.log)"; return; }
    [ "${EB_COUNT_NPU_FAILURES:-0}" = 1 ] && npu="--npu-log $tag.log"
    python3 tools/verdict.py check "$d" $npu
  fi
}

say "=== CELL $CELL levels ${LEVELS[*]} (procs ${EB_PROCS:-1}, reps $REPS)"
held="" first=1
for n in "${LEVELS[@]}"; do
  ok=1
  for rep in $(seq 1 "$REPS"); do
    res=$(one "$n")
    say "$CELL N=$n rep=$rep $res"
    if [ -n "${EB_AFTER_RUN:-}" ] && ! bash -c "$EB_AFTER_RUN" >> "$PROG" 2>&1; then
      say "ABORT: after-run check failed ($EB_AFTER_RUN). Fix the board state before going on."
      exit 5
    fi
    [[ $res == PASS* ]] || { ok=0; break; }
  done
  [ $ok = 1 ] && { held=$n; break; }
  first=0
done
if [ -z "$held" ]; then
  say "LIMIT $CELL = none: no level held, rerun with lower levels"
elif [ $first = 1 ]; then
  say "LIMIT $CELL >= $held: the highest level given held, rerun starting higher"
else
  say "LIMIT $CELL = $held"
fi
exit 0
