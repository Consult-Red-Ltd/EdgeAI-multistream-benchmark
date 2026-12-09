#!/usr/bin/env bash
# The 200 COCO val2017 images used to calibrate the Qualcomm W8A8 models (random ids, seed 0; list in
# models/calib_coco_val2017.txt). Downloads val2017.zip (~0.8 GB) once and extracts only those images.
#   models/get_calib.sh <out dir>
# If you already have val2017.zip (the official COCO file), point COCO_ZIP at it and nothing is downloaded:
#   COCO_ZIP=/path/to/val2017.zip models/get_calib.sh <out dir>
set -euo pipefail
OUT=$(realpath -m "$1"); HERE=$(cd "$(dirname "$0")" && pwd); T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$OUT"
ZIP=${COCO_ZIP:-}
if [ -z "$ZIP" ]; then
  curl -fL --retry 3 -o "$T/val2017.zip" http://images.cocodataset.org/zips/val2017.zip
  ZIP=$T/val2017.zip
fi
[ -f "$ZIP" ] || { echo "no such file: $ZIP"; exit 2; }
FILES=$(sed 's#^#val2017/#' "$HERE/calib_coco_val2017.txt")
[ -n "$FILES" ] || { echo "empty image list: $HERE/calib_coco_val2017.txt"; exit 2; }
unzip -q -j "$ZIP" $FILES -d "$OUT"      # -j: the images go straight into <out dir>, without the val2017/ folder
ls "$OUT" | wc -l
