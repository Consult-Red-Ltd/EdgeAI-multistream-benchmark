# Sourced by the series scripts. cell <config name> <codec> <model file> <levels high->low...>
# Runs tools/find_limit.sh for one cell unless ONLY (first argument of the series script, a grep -E pattern) excludes it.
# Stops the series when find_limit.sh reports a setup error (2) or a failed after-run check (5).
ONLY=${1:-.}
cell() {
  local cfg=$1 codec=$2 model=$3; shift 3
  echo "$cfg $codec $(basename "$model")" | grep -Eq -- "$ONLY" || return 0
  "$EB_ROOT/tools/find_limit.sh" "$EB_ROOT/configs/$cfg.yaml" "$codec" "$model" "$@"
  local rc=$?
  [ $rc = 0 ] || { echo "series stopped (find_limit.sh exit $rc)"; exit $rc; }
}
