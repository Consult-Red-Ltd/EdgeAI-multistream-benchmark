#!/usr/bin/env python3
"""Cross-build a QNN model library for aarch64 with zig (no objcopy): same result as models/build_qnn_model_lib.sh.
usage: ZIG_PYTHON=<python with ziglang> xbuild_model.py <pkg_dir> <name>   -> <pkg_dir>/lib<name>.so
Target glibc 2.36 runs on both Ubuntu 22.04 (RB5 Gen2 image) and 24.04 (Rubik Pi 3)."""
import os, re, subprocess, sys, tarfile, glob
pkg, name = sys.argv[1:3]
os.chdir(pkg)
ZIG = [os.environ.get("ZIG_PYTHON", sys.executable), "-m", "ziglang"]   # a Python with `pip install ziglang`
T = ["-target", "aarch64-linux-gnu.2.36"]
subprocess.run(["rm", "-rf", "obj"], check=True)
os.makedirs("obj/binary")
tarfile.open(f"jni/{name}.bin").extractall("obj/binary")
FL = ["-std=gnu++11", "-fPIC", "-O1", "-fno-exceptions", "-fno-rtti", "-Wno-write-strings", "-D_UBUNTU_SOURCE",
      "-fvisibility=hidden", '-DQNN_API=__attribute__((visibility("default")))', "-Ijni", "-Iinc/QNN"]
objs = []
for f in sorted(glob.glob("jni/*.cpp")):
    o = "obj/" + os.path.basename(f)[:-4] + ".o"
    subprocess.run(ZIG + ["c++", *T, *FL, "-c", f, "-o", o], check=True)
    objs.append(o)
for r in sorted(glob.glob("obj/binary/*.raw")):
    sym = "_binary_" + re.sub(r"[^A-Za-z0-9]", "_", r[:-4]) + "_raw"      # objcopy naming: path with / and . -> _
    asm = r[:-4] + ".S"
    open(asm, "w").write(f'.section .rodata\n.global {sym}_start\n.global {sym}_end\n.balign 16\n{sym}_start:\n'
                         f'.incbin "{r}"\n{sym}_end:\n.section .note.GNU-stack,"",@progbits\n')
    o = asm[:-2] + ".o"
    subprocess.run(ZIG + ["cc", *T, "-c", asm, "-o", o], check=True)
    objs.append(o)
subprocess.run(ZIG + ["c++", *T, "-shared", "-s", "-fvisibility=hidden", *objs, "-o", f"lib{name}.so"], check=True)
print("built", os.path.getsize(f"lib{name}.so"))
