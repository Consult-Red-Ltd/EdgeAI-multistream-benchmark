# source me (tools/env/rpi10h.sh does): patched hailonet (no-transform keeps op outputs such as NMS) + nhcwpack element.
# tools/build/rpi.sh 10h builds $EB_BUILD/gstnhcw: libgstnhcwpack.so, and sys/ = symlinks to every system GStreamer
# plugin except libgsthailo.so, plus the patched libgsthailo.so. The system plugin directory itself stays untouched.
B=${EB_BUILD:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/build}/gstnhcw
export GST_PLUGIN_SYSTEM_PATH_1_0=$B/sys
export GST_PLUGIN_PATH=$B
export GST_REGISTRY_1_0=$B/registry.bin
