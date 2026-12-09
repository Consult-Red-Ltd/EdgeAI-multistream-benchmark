# Sourced by the board scripts in this directory. Paths of this checkout and of what tools/build/*.sh and
# models/README.md produce; configs refer to them as ${EB_ROOT}, ${EB_BUILD}, ${EB_MODELS}.
: "${EB_SENDER_HOST:?export EB_SENDER_HOST=<address of the RTSP sender> first}"
EB_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
export EB_ROOT EB_SENDER_HOST
export EB_BUILD=${EB_BUILD:-$EB_ROOT/build}
export EB_MODELS=${EB_MODELS:-$EB_ROOT/models/out}
export PYTHONPATH=$EB_ROOT${PYTHONPATH:+:$PYTHONPATH}
# extra Python packages installed with `pip install --target build/pylib` on images without pip packages
[ -d "$EB_BUILD/pylib" ] && export PYTHONPATH=$PYTHONPATH:$EB_BUILD/pylib
unset EB_PREFIX EB_COUNT_NPU_FAILURES EB_AFTER_RUN EB_PROCS GB_STAGGER_MS GB_VARS
