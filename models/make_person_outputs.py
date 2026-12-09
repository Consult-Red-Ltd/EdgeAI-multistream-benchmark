#!/usr/bin/env python
"""Output layout for tools/zonealarm --raw-yolo (both Qualcomm boards; the vendor post-process is not used):
   boxes [1,N,4] (xyxy, pixels of the 640x640 letterboxed input) and person score [1,N] (class 0 of the yolo-nas scores).
Only persons matter for the alarm, so the data per frame is 168 KB instead of 2.8 MB.
  python make_person_outputs.py <in_yolonas.onnx> <out.onnx>"""
import sys, onnx, numpy as np
from onnx import helper, numpy_helper, TensorProto
src, dst = sys.argv[1:3]
m = onnx.load(src); g = m.graph
opset = max(o.version for o in m.opset_import if o.domain in ("", "ai.onnx"))
nodes = list(g.node); init = list(g.initializer)
for n in nodes:
    n.output[:] = ["scores_all" if x == "scores" else x for x in n.output]
    n.input[:] = ["scores_all" if x == "scores" else x for x in n.input]
init += [numpy_helper.from_array(np.array([0], np.int64), "pers_s0"), numpy_helper.from_array(np.array([1], np.int64), "pers_s1"),
         numpy_helper.from_array(np.array([2], np.int64), "pers_ax2")]
nodes.append(helper.make_node("Slice", ["scores_all", "pers_s0", "pers_s1", "pers_ax2"], ["person_3d"], name="person_slice"))
nodes.append(helper.make_node("Reshape", ["person_3d", "pers_shape_n"], ["scores"], name="person_flat"))
init.append(numpy_helper.from_array(np.array([1, 8400], np.int64), "pers_shape_n"))
outs = [helper.make_tensor_value_info("boxes", TensorProto.FLOAT, [1, 8400, 4]),
        helper.make_tensor_value_info("scores", TensorProto.FLOAT, [1, 8400])]
graph = helper.make_graph(nodes, g.name + "_p", list(g.input), outs, init)
mm = helper.make_model(graph, opset_imports=list(m.opset_import)); mm.ir_version = m.ir_version
onnx.checker.check_model(mm); onnx.save(mm, dst); print("saved", dst)
import onnxruntime as ort
x = np.random.default_rng(0).random((1, 640, 640, 3), dtype=np.float32)
a = ort.InferenceSession(src).run(["boxes", "scores"], {"images": x}); b = ort.InferenceSession(dst).run(["boxes", "scores"], {"images": x})
print("boxes equal", float(np.abs(a[0] - b[0]).max()), "person score equal", float(np.abs(a[1][:, :, 0] - b[1]).max()))
