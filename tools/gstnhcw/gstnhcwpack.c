/* nhcwpack: re-orders an RGB frame in place from interleaved NHWC (R G B R G B ... per row) to the Hailo hardware
 * order NHCW (per row: all R, then all G, then all B). Put it right in front of `hailonet no-transform=true`, so the
 * conversion runs on the host CPU (a few hundred microseconds per 640x640 frame) instead of inside the Hailo-10H
 * module, where HailoRT 5.5 does it on the module's own CPU and caps YOLOv6n at ~245 FPS (2026-12-03 measurement).
 *
 * build (on the board):
 *   gcc -O3 -mcpu=cortex-a76 -shared -fPIC gstnhcwpack.c -o libgstnhcwpack.so \
 *       $(pkg-config --cflags --libs gstreamer-1.0 gstreamer-base-1.0 gstreamer-video-1.0)
 *   GST_PLUGIN_PATH=<dir> gst-inspect-1.0 nhcwpack
 */
#define PACKAGE "gbench"
#include <gst/base/gstbasetransform.h>
#include <gst/gst.h>
#include <gst/video/video.h>
#include <string.h>

#define GST_TYPE_NHCWPACK (gst_nhcwpack_get_type())
G_DECLARE_FINAL_TYPE(GstNhcwPack, gst_nhcwpack, GST, NHCWPACK, GstBaseTransform)

struct _GstNhcwPack {
    GstBaseTransform parent;
    gint width, height, stride;
    guint8 *row;
};

G_DEFINE_TYPE(GstNhcwPack, gst_nhcwpack, GST_TYPE_BASE_TRANSFORM)

static GstStaticPadTemplate sink_tpl = GST_STATIC_PAD_TEMPLATE(
    "sink", GST_PAD_SINK, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-raw, format=(string)RGB"));
static GstStaticPadTemplate src_tpl = GST_STATIC_PAD_TEMPLATE(
    "src", GST_PAD_SRC, GST_PAD_ALWAYS, GST_STATIC_CAPS("video/x-raw, format=(string)RGB"));

static gboolean nhcw_set_caps(GstBaseTransform *bt, GstCaps *in, GstCaps *out) {
    GstNhcwPack *s = GST_NHCWPACK(bt);
    GstVideoInfo vi;
    (void)out;
    if (!gst_video_info_from_caps(&vi, in))
        return FALSE;
    s->width = GST_VIDEO_INFO_WIDTH(&vi);
    s->height = GST_VIDEO_INFO_HEIGHT(&vi);
    s->stride = GST_VIDEO_INFO_PLANE_STRIDE(&vi, 0);
    if (s->stride != 3 * s->width) {   /* hailonet reads the frame as one packed block */
        GST_ELEMENT_ERROR(s, STREAM, FORMAT, ("nhcwpack needs stride == 3*width (got %d for %d)", s->stride, s->width),
                          (NULL));
        return FALSE;
    }
    g_free(s->row);
    s->row = g_malloc(s->stride);
    return TRUE;
}

static GstFlowReturn nhcw_transform_ip(GstBaseTransform *bt, GstBuffer *buf) {
    GstNhcwPack *s = GST_NHCWPACK(bt);
    GstMapInfo m;
    if (!gst_buffer_map(buf, &m, GST_MAP_READWRITE))
        return GST_FLOW_ERROR;
    const int W = s->width;
    for (int h = 0; h < s->height; h++) {
        guint8 *p = m.data + (gsize)h * s->stride;
        memcpy(s->row, p, (size_t)3 * W);
        const guint8 *restrict r = s->row;
        guint8 *restrict R = p, *restrict G = p + W, *restrict B = p + 2 * W;
        for (int w = 0; w < W; w++) {      /* gcc -O3 turns this into NEON ld3 + 3 stores */
            R[w] = r[3 * w];
            G[w] = r[3 * w + 1];
            B[w] = r[3 * w + 2];
        }
    }
    gst_buffer_unmap(buf, &m);
    return GST_FLOW_OK;
}

static void nhcw_finalize(GObject *o) {
    g_free(GST_NHCWPACK(o)->row);
    G_OBJECT_CLASS(gst_nhcwpack_parent_class)->finalize(o);
}

static void gst_nhcwpack_class_init(GstNhcwPackClass *klass) {
    GstElementClass *ec = GST_ELEMENT_CLASS(klass);
    GstBaseTransformClass *bc = GST_BASE_TRANSFORM_CLASS(klass);
    G_OBJECT_CLASS(klass)->finalize = nhcw_finalize;
    gst_element_class_set_static_metadata(ec, "RGB NHWC to NHCW", "Filter/Converter/Video",
                                          "Re-orders RGB rows to the Hailo hardware layout NHCW (in place)", "gbench");
    gst_element_class_add_static_pad_template(ec, &sink_tpl);
    gst_element_class_add_static_pad_template(ec, &src_tpl);
    bc->set_caps = nhcw_set_caps;
    bc->transform_ip = nhcw_transform_ip;
}

static void gst_nhcwpack_init(GstNhcwPack *s) {
    gst_base_transform_set_in_place(GST_BASE_TRANSFORM(s), TRUE);
    s->row = NULL;
}

static gboolean plugin_init(GstPlugin *plugin) {
    return gst_element_register(plugin, "nhcwpack", GST_RANK_NONE, GST_TYPE_NHCWPACK);
}

GST_PLUGIN_DEFINE(GST_VERSION_MAJOR, GST_VERSION_MINOR, nhcwpack, "RGB NHWC -> NHCW for Hailo", plugin_init, "1.0",
                  "LGPL", "gbench", "https://example.invalid/gbench")
