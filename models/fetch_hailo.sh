#!/usr/bin/env bash
# Download the precompiled Hailo Model Zoo HEFs used in the study into models/out/ under the names the configs use.
#   models/fetch_hailo.sh [8l|10h|all]     only the files of one board (default: all)
# A file counts as downloaded only when it is complete: it is fetched to a temporary name first, so an interrupted
# download leaves no empty or truncated HEF behind.
set -euo pipefail
OUT=$(cd "$(dirname "$0")" && pwd)/out; mkdir -p "$OUT"
U=https://hailo-model-zoo.s3.eu-west-2.amazonaws.com/ModelZoo/Compiled
WHICH=${1:-all}
case $WHICH in 8l|10h|all) ;; *) echo "usage: models/fetch_hailo.sh [8l|10h|all]"; exit 2 ;; esac
get() {   # <board> <path in the model zoo> <file name>
  [ "$WHICH" = all ] || [ "$WHICH" = "$1" ] || return 0
  [ -s "$OUT/$3" ] && return 0
  rm -f "$OUT/$3.part"
  curl -fL --retry 3 -o "$OUT/$3.part" "$U/$2" && mv "$OUT/$3.part" "$OUT/$3"
}
get 8l  v2.18.0/hailo8l/yolo26n.hef  yolo26n_h8l.hef            # Hailo-8L, Model Zoo v2.18 (HailoRT 4.23)
get 8l  v2.18.0/hailo8l/yolov6n.hef  yolov6n_h8l.hef
get 10h v5.5.0/hailo10h/yolo26n.hef  yolo26n_h10_v5.5.0.hef     # Hailo-10H, Model Zoo v5.5.0 (HailoRT 5.5.0)
get 10h v5.5.0/hailo10h/yolov6n.hef  yolov6n_h10_v5.5.0.hef
# SHA-256 of the files we downloaded in December 2026. yolo26n_h8l.hef was not recorded in the study; downloaded again
# on 2026-12-09 for a reproduction run it was 052b5d327f463c005c192b21b3a53d7fc13ad93b7a61859fff55e86a92001661.
(cd "$OUT/.." && sha256sum -c --ignore-missing <<'SUMS' || echo "a file differs from the one used in the study (newer upload?)"
fa260c2981c96e5f806e0d344aaab14aa284a2b3fd2e4642752e35b1fd0bdeb7  out/yolov6n_h8l.hef
c216811f6f164a1367f859abf52da9c4cd3d4ff4f6b6785961049da7237d2001  out/yolo26n_h10_v5.5.0.hef
a69ec087d9917d2df0b59d42d4267134257548d57c82b45e5c1ae976dbf374d7  out/yolov6n_h10_v5.5.0.hef
SUMS
)
