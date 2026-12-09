// hailofilter post-process for the YOLO26n HEF (raw heads, no on-chip NMS): person candidates -> HailoDetection.
// Needed because hailonet does not leave output tensors in the HailoROI for Python (hailofilter attaches them only
// for the duration of the .so call). Used by gbench --mode full-alarm on the RPi; Python then does the zone test.
//
// Heads (per stride 8/16/32, grid hw = 80/40/20, NHWC): class logits [hw,hw,80] and box ltrb distances [hw,hw,4]
// in grid units (YOLO26 has no DFL). Person = class 0, score = sigmoid(logit) > CONF. No NMS (yes/no alarm).
//
// build on the board:
//   g++ -std=c++17 -O2 -shared -fPIC -I/usr/include/hailo/tappas -I/usr/include/hailo $(pkg-config --cflags gstreamer-1.0 glib-2.0) \
//       hailo_yolo26_person.cpp -o libyolo26_person_post.so
#include "hailo_objects.hpp"
#include <cmath>
#include <cstdio>
#include <map>

static const float CONF = 0.4f;

static inline float deq(HailoTensorPtr &t, size_t idx)
{
    const auto qi = t->quant_info();
    float q;
    switch (t->format().type) {
    case HailoTensorFormatType::HAILO_FORMAT_TYPE_UINT16: q = reinterpret_cast<uint16_t *>(t->data())[idx]; break;
    case HailoTensorFormatType::HAILO_FORMAT_TYPE_FLOAT32: return reinterpret_cast<float *>(t->data())[idx];
    default: q = t->data()[idx];
    }
    return (q - qi.qp_zp) * qi.qp_scale;
}

extern "C" void filter(HailoROIPtr roi)
{
    static bool printed = false;
    std::map<std::pair<uint32_t, uint32_t>, HailoTensorPtr> heads;
    for (auto &t : roi->get_tensors()) {
        heads[{t->width(), t->features()}] = t;
        if (!printed)
            fprintf(stderr, "yolo26_person: %s %ux%ux%u fmt=%d zp=%.3f scale=%.5f\n", t->name().c_str(), t->height(),
                    t->width(), t->features(), (int)t->format().type,
                    t->quant_info().qp_zp, t->quant_info().qp_scale);
    }
    printed = true;
    const float thr = std::log(CONF / (1.0f - CONF));
    for (uint32_t hw : {80u, 40u, 20u}) {
        auto c = heads.find({hw, 80u}), b = heads.find({hw, 4u});
        if (c == heads.end() || b == heads.end())
            continue;
        HailoTensorPtr ct = c->second, bt = b->second;
        const float st = 1.0f / hw;
        for (uint32_t y = 0; y < hw; y++)
            for (uint32_t x = 0; x < hw; x++) {
                size_t cell = (size_t)y * hw + x;
                float v = deq(ct, cell * 80);
                if (v <= thr)
                    continue;
                float l = deq(bt, cell * 4), tp = deq(bt, cell * 4 + 1), r = deq(bt, cell * 4 + 2), bo = deq(bt, cell * 4 + 3);
                float xmin = (x + 0.5f - l) * st, ymin = (y + 0.5f - tp) * st;
                roi->add_object(std::make_shared<HailoDetection>(HailoBBox(xmin, ymin, (l + r) * st, (tp + bo) * st), 0,
                                                                 "person", 1.0f / (1.0f + std::exp(-v))));
            }
    }
}
