#!/bin/bash
# Alternative to xbuild_model.py: build the QNN model library NATIVELY on the board (aarch64, g++) from a package made by
# convert_pkg.sh (copy pkg_<name>/ to the board).
# Reproduces qnn-model-lib-generator: the converter's .bin is a TAR of constants (*.raw) -> embedded with objcopy under the symbols
# _binary_obj_binary_<name>_raw_start/end (used by the BINVARSTART macro in the generated .cpp).
# The library finalizes the graph through the board's runtime - no context-version problem (context .bin from a different SDK).
# Usage (on the board): bash build_qnn_model_lib.sh pkg_<name> <name>   -> pkg_<name>/lib<name>.so
set -e
D=$1; N=$2; cd "$D"; rm -rf obj; mkdir -p obj/binary
tar xf jni/$N.bin -C obj/binary
INC="-Ijni -Iinc/QNN"
FL="-std=gnu++11 -fPIC -O1 -fno-exceptions -fno-rtti -Wno-write-strings -D_UBUNTU_SOURCE -fvisibility=hidden -DQNN_API=__attribute__((visibility(\"default\")))"
for f in jni/*.cpp; do b=$(basename $f .cpp); nice -n 19 g++ $FL $INC -c $f -o obj/$b.o; done
for r in obj/binary/*.raw; do objcopy -I binary -O elf64-littleaarch64 -B aarch64 $r ${r%.raw}.o; done
g++ -shared -s -fvisibility=hidden obj/*.o obj/binary/*.o -o lib$N.so -lstdc++
ls -la lib$N.so
