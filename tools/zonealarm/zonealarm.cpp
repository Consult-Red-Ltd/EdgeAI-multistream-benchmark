// zonealarm: restricted-zone check on detection JSON exported by ready GStreamer elements, same code on both platforms.
//
//   RPi + Hailo : ... hailonet ! hailofilter (TAPPAS post-process) ! hailoexportfile location=<fifo> ! ...
//   Rubik (QCS) : ... qtimlqnn ! qtimlvdetection ! qtimlmetaparser module=json ! filesink location=<fifo>
//
// Third input format (older Qualcomm images without qtimlmetaparser, e.g. RB5 Gen2): the GstStructure text that
// qtimlvdetection itself writes (`{ (structure)"ObjectDetection, bounding-boxes=..." }`, heavily backslash-escaped).
// One input per camera: a FIFO, or a regular file that the pipeline keeps appending to (followed like `tail -f`,
// woken by inotify; TAPPAS hailoexportfile needs a seekable file, so on the RPi this is a file in /dev/shm). Every top-level JSON object read from an input is one frame. A person
// (label "person", confidence > --conf) whose feet (bottom-centre of the box) lie inside the zone polygon raises an
// alarm. No person in the zone -> nothing is written. Alarm events go to stdout as JSON Lines, so any other process
// can consume them (shell pipe, FIFO, socat to a Unix socket, mosquitto_pub -l for MQTT):
//   {"event":"enter","camera":2,"t_ms":...,"persons":1,"confidence":0.86}   first frame with a person in the zone
//   {"event":"still",...}                                                   at most every --repeat seconds while it lasts
//   {"event":"leave","camera":2,"t_ms":...}                                 nobody in the zone for --hold seconds
// The zone is given in camera-frame coordinates (0..1 of the original picture), as a person would draw it. Qualcomm
// qtimlvdetection already reports frame coordinates (it removes the letterbox itself); TAPPAS reports coordinates of
// the 640x640 letterboxed network input, so for Hailo input the letterbox is removed here (--src-aspect, default 16:9).
//
// Benchmark counters (per camera: frames, alarm frames, time spent here): SIGUSR1 resets them, SIGUSR2 and exit write
// them as JSON to --stats.
//
// build: g++ -O2 -std=c++17 zonealarm.cpp -o zonealarm        (needs nlohmann-json3-dev)
// usage: zonealarm --zone "0.2,0.5;0.8,0.5;0.8,1;0.2,1" [--conf 0.4] [--repeat 1.0] [--src-aspect 1.7778] [--stats f.json] in0 [in1 ...]
#include <nlohmann/json.hpp>
#include <regex>

#include <cerrno>
#include <chrono>
#include <algorithm>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <fcntl.h>
#include <poll.h>
#include <sys/inotify.h>
#include <sys/stat.h>
#include <string>
#include <unistd.h>
#include <vector>

using json = nlohmann::json;

struct Pt { double x, y; };
struct Det { double fx, fy, conf; };

struct Camera {
    std::string path;
    int fd = -1;
    bool regular = false;   // regular file: followed, re-read from 0 if the writer truncates it
    off_t pos = 0;
    std::string buf;        // bytes not yet consumed
    size_t scan = 0;        // scan position inside buf
    int depth = 0;          // brace depth at scan
    bool in_str = false, esc = false;
    size_t obj_start = std::string::npos;
    bool active = false;    // person in the zone in the previous frame
    double last_emit = 0, last_seen = 0;
    unsigned long long frames = 0, alarm_frames = 0, ns = 0;
};

static std::vector<Pt> zone;
static double conf_thr = 0.4, repeat_s = 1.0, hold_s = 1.0, src_aspect = 16.0 / 9.0;
static std::string stats_path;
static int raw_n = 0;                // --raw-yolo N: binary input, per frame float32 boxes[N][4] (xyxy, 640 px letterbox) + float32 person score[N]
static double raw_iou = 0.65;
static std::vector<Camera> cams;
static volatile sig_atomic_t want_reset = 0, want_dump = 0, want_quit = 0;

static double now_ms()
{
    using namespace std::chrono;
    return duration<double, std::milli>(system_clock::now().time_since_epoch()).count();
}
static unsigned long long mono_ns()
{
    using namespace std::chrono;
    return duration_cast<nanoseconds>(steady_clock::now().time_since_epoch()).count();
}

static bool in_zone(double px, double py)
{
    bool in = false;
    for (size_t k = 0, j = zone.size() - 1; k < zone.size(); j = k++) {
        const Pt &a = zone[j], &b = zone[k];
        if (((a.y > py) != (b.y > py)) && (px < (b.x - a.x) * (py - a.y) / ((b.y - a.y) + 1e-12) + a.x))
            in = !in;
    }
    return in;
}

// ---- format adapters: frame object -> person candidates (feet point, confidence) --------------------------------
static void hailo_dets(const json &roi, std::vector<Det> &out)
{   // {"HailoROI":{"SubObjects":[{"HailoDetection":{"label","confidence","HailoBBox":{xmin,ymin,width,height}}}]}}
    for (const auto &so : roi.value("SubObjects", json::array())) {
        auto it = so.find("HailoDetection");
        if (it == so.end() || it->value("label", "") != "person")
            continue;
        const auto &b = (*it)["HailoBBox"];
        double fx = b.value("xmin", 0.0) + b.value("width", 0.0) / 2, fy = b.value("ymin", 0.0) + b.value("height", 0.0);
        // letterbox (network input) -> camera frame: the picture fills 1/aspect of the square, centred
        if (src_aspect >= 1) { double c = 1 / src_aspect; fy = (fy - (1 - c) / 2) / c; }
        else { double c = src_aspect; fx = (fx - (1 - c) / 2) / c; }
        out.push_back({fx, fy, it->value("confidence", 0.0)});
    }
}

static bool qti_box(const json &o, std::vector<Det> &out)
{   // Qualcomm ML meta parser (json module): object detections with a label and a rectangle; field names differ
    // between releases, so accept the common spellings. Rectangle: x, y, width, height (normalised 0..1).
    std::string label = o.value("label", o.value("name", ""));
    if (label.empty() || label != "person")
        return !label.empty();
    double c = o.value("confidence", o.value("score", 0.0));
    if (c > 1.0)
        c /= 100.0;   // some releases report percent
    const json *r = nullptr;
    for (const char *k : {"rectangle", "bbox", "box", "roi"})
        if (o.contains(k)) { r = &o[k]; break; }
    if (!r)
        return true;
    double x, y, w, h;
    if (r->is_array() && r->size() == 4) { x = (*r)[0]; y = (*r)[1]; w = (*r)[2]; h = (*r)[3]; }
    else { x = r->value("x", r->value("left", 0.0)); y = r->value("y", r->value("top", 0.0));
           w = r->value("width", r->value("w", 0.0)); h = r->value("height", r->value("h", 0.0)); }
    out.push_back({x + w / 2, y + h, c});
    return true;
}

static void walk_qti(const json &j, std::vector<Det> &out)
{   // depth-first: every object that looks like a labelled detection is taken, containers are descended into
    if (j.is_object()) {
        if ((j.contains("label") || j.contains("name")) && qti_box(j, out))
            return;
        for (const auto &kv : j.items())
            walk_qti(kv.value(), out);
    } else if (j.is_array()) {
        for (const auto &e : j)
            walk_qti(e, out);
    }
}

// GstStructure text of qtimlvdetection: after dropping every backslash an entry reads
//   "person, id=(uint)256, confidence=(double)77.4, color=(uint)..., rectangle=(float)< x, y, w, h >;"
static void gst_text_dets(std::string txt, std::vector<Det> &out)
{
    txt.erase(std::remove(txt.begin(), txt.end(), '\\'), txt.end());
    static const std::regex re(R"re("([^",]+), id=[^"]*?confidence=\(double\)([-0-9.eE+]+)[^"]*?rectangle=\(float\)<\s*([-0-9.eE+]+),\s*([-0-9.eE+]+),\s*([-0-9.eE+]+),\s*([-0-9.eE+]+)\s*>)re");
    for (auto it = std::sregex_iterator(txt.begin(), txt.end(), re); it != std::sregex_iterator(); ++it) {
        const std::smatch &m = *it;
        if (m[1].str() != "person")
            continue;
        double c = std::stod(m[2].str());
        if (c > 1.0)
            c /= 100.0;
        double x = std::stod(m[3].str()), y = std::stod(m[4].str()), w = std::stod(m[5].str()), h = std::stod(m[6].str());
        out.push_back({x + w / 2, y + h, c});
    }
}

static void evaluate(int ci, std::vector<Det> &dets, unsigned long long t0);

// raw network output (RB5: the image's detection module gives nothing usable): boxes xyxy in the 640x640 letterboxed
// input, one person score per candidate; threshold + greedy NMS here, then the same zone test as every other adapter.
static void raw_frame(int ci, const float *box, const float *score)
{
    unsigned long long t0 = mono_ns();
    struct C { float x1, y1, x2, y2, s; };
    std::vector<C> cand;
    for (int i = 0; i < raw_n; i++)
        if (score[i] > conf_thr)
            cand.push_back({box[i * 4], box[i * 4 + 1], box[i * 4 + 2], box[i * 4 + 3], score[i]});
    std::sort(cand.begin(), cand.end(), [](const C &a, const C &b) { return a.s > b.s; });
    std::vector<C> keep;
    for (const C &a : cand) {
        bool drop = false;
        for (const C &k : keep) {
            float iw = std::min(a.x2, k.x2) - std::max(a.x1, k.x1), ih = std::min(a.y2, k.y2) - std::max(a.y1, k.y1);
            if (iw <= 0 || ih <= 0) continue;
            float inter = iw * ih, u = (a.x2 - a.x1) * (a.y2 - a.y1) + (k.x2 - k.x1) * (k.y2 - k.y1) - inter;
            if (inter / (u + 1e-9f) > raw_iou) { drop = true; break; }
        }
        if (!drop) keep.push_back(a);
        if (keep.size() >= 100) break;
    }
    std::vector<Det> dets;
    for (const C &k : keep) {
        double fx = (k.x1 + k.x2) / 2 / 640.0, fy = k.y2 / 640.0;
        if (src_aspect >= 1) { double c = 1 / src_aspect; fy = (fy - (1 - c) / 2) / c; }
        else { double c = src_aspect; fx = (fx - (1 - c) / 2) / c; }
        dets.push_back({fx, fy, (double)k.s});
    }
    evaluate(ci, dets, t0);
}

static void frame(int ci, const std::string &txt)
{
    unsigned long long t0 = mono_ns();
    std::vector<Det> dets;
    if (txt.compare(0, 13, "{ (structure)") == 0) {
        gst_text_dets(txt, dets);
    } else {
        json j = json::parse(txt, nullptr, false);
        if (j.is_discarded())
            return;
        if (j.contains("HailoROI"))
            hailo_dets(j["HailoROI"], dets);
        else
            walk_qti(j, dets);
    }
    evaluate(ci, dets, t0);
}

static void evaluate(int ci, std::vector<Det> &dets, unsigned long long t0)
{
    Camera &c = cams[ci];
    int n = 0;
    double best = 0;
    for (const auto &d : dets)
        if (d.conf > conf_thr && in_zone(d.fx, d.fy)) {
            n++;
            if (d.conf > best) best = d.conf;
        }
    c.frames++;
    double t = now_ms();
    if (n > 0) {
        c.alarm_frames++;
        if (!c.active || t - c.last_emit >= repeat_s * 1000) {
            printf("{\"event\":\"%s\",\"camera\":%d,\"t_ms\":%.0f,\"persons\":%d,\"confidence\":%.3f}\n",
                   c.active ? "still" : "enter", ci, t, n, best);
            fflush(stdout);
            c.last_emit = t;
        }
        c.active = true;
        c.last_seen = t;
    } else if (c.active && t - c.last_seen >= hold_s * 1000) {   // hold: one missed detection is not a "leave"
        printf("{\"event\":\"leave\",\"camera\":%d,\"t_ms\":%.0f}\n", ci, t);
        fflush(stdout);
        c.active = false;
    }
    c.ns += mono_ns() - t0;
}

// split a byte stream into top-level JSON objects (Hailo writes "[{...},{...}]", Qualcomm one object per buffer)
static void consume(int ci)
{
    Camera &c = cams[ci];
    if (raw_n > 0) {   // binary records of (5 * raw_n) floats
        size_t rec = (size_t)raw_n * 5 * sizeof(float);
        size_t off = 0;
        while (c.buf.size() - off >= rec) {
            const float *f = reinterpret_cast<const float *>(c.buf.data() + off);   // may be unaligned in the string: copy
            std::vector<float> tmp(f, f + (size_t)raw_n * 5);
            raw_frame(ci, tmp.data(), tmp.data() + (size_t)raw_n * 4);
            off += rec;
        }
        c.buf.erase(0, off);
        return;
    }
    for (; c.scan < c.buf.size(); c.scan++) {
        char ch = c.buf[c.scan];
        if (c.in_str) {
            if (c.esc) c.esc = false;
            else if (ch == '\\') c.esc = true;
            else if (ch == '"') c.in_str = false;
            continue;
        }
        if (ch == '"') { c.in_str = true; continue; }
        if (ch == '{') {
            if (c.depth++ == 0) c.obj_start = c.scan;
        } else if (ch == '}' && c.depth > 0 && --c.depth == 0) {
            frame(ci, c.buf.substr(c.obj_start, c.scan - c.obj_start + 1));
            c.obj_start = std::string::npos;
        }
    }
    // drop consumed bytes
    size_t keep = c.obj_start == std::string::npos ? c.buf.size() : c.obj_start;
    c.buf.erase(0, keep);
    c.scan -= keep;
    if (c.obj_start != std::string::npos) c.obj_start = 0;
}

static void dump_stats()
{
    if (stats_path.empty())
        return;
    json s = json::array();
    for (const auto &c : cams)
        s.push_back({{"input", c.path}, {"frames", c.frames}, {"alarm_frames", c.alarm_frames},
                     {"step_ms_avg", c.frames ? c.ns / 1e6 / c.frames : 0.0}});
    std::string tmp = stats_path + ".tmp";
    if (FILE *f = fopen(tmp.c_str(), "w")) {
        fputs(s.dump().c_str(), f);
        fclose(f);
        rename(tmp.c_str(), stats_path.c_str());
    }
}

int main(int argc, char **argv)
{
    std::vector<std::string> inputs;
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto next = [&]() { return i + 1 < argc ? std::string(argv[++i]) : std::string(); };
        if (a == "--zone") {
            std::string z = next();
            for (size_t p = 0; p < z.size();) {
                size_t e = z.find(';', p);
                std::string pt = z.substr(p, e == std::string::npos ? std::string::npos : e - p);
                double x, y;
                if (sscanf(pt.c_str(), " %lf , %lf", &x, &y) == 2) zone.push_back({x, y});
                if (e == std::string::npos) break;
                p = e + 1;
            }
        } else if (a == "--conf") conf_thr = std::stod(next());
        else if (a == "--repeat") repeat_s = std::stod(next());
        else if (a == "--stats") stats_path = next();
        else if (a == "--src-aspect") src_aspect = std::stod(next());
        else if (a == "--hold") hold_s = std::stod(next());
        else if (a == "--raw-yolo") raw_n = std::stoi(next());
        else if (a == "--raw-iou") raw_iou = std::stod(next());
        else inputs.push_back(a);
    }
    if (zone.size() < 3 || inputs.empty()) {
        fprintf(stderr, "usage: zonealarm --zone \"x,y;x,y;x,y[;...]\" [--conf 0.4] [--repeat 1.0] [--hold 1.0] [--src-aspect 1.7778] [--stats f] in0 [in1 ...]\n");
        return 2;
    }
    signal(SIGUSR1, [](int) { want_reset = 1; });
    signal(SIGUSR2, [](int) { want_dump = 1; });
    signal(SIGTERM, [](int) { want_quit = 1; });
    signal(SIGINT, [](int) { want_quit = 1; });
    signal(SIGPIPE, SIG_IGN);
    cams.resize(inputs.size());
    int ino = inotify_init1(IN_NONBLOCK);
    std::vector<pollfd> pfd(inputs.size() + 1);
    for (size_t i = 0; i < inputs.size(); i++) {
        cams[i].path = inputs[i];
        // O_NONBLOCK: opening a FIFO for reading must not wait for the writer (the pipeline starts after us)
        cams[i].fd = open(inputs[i].c_str(), O_RDONLY | O_NONBLOCK);
        if (cams[i].fd < 0) { perror(inputs[i].c_str()); return 1; }
        // keep an idle writer of our own on a FIFO: no EOF/POLLHUP busy loop before the pipeline opens it or after
        // it closes it (the fd is never written to)
        struct stat st;
        if (fstat(cams[i].fd, &st) == 0 && S_ISFIFO(st.st_mode)) {
            (void)open(inputs[i].c_str(), O_WRONLY | O_NONBLOCK);
            pfd[i] = {cams[i].fd, POLLIN, 0};
        } else {
            cams[i].regular = true;
            inotify_add_watch(ino, inputs[i].c_str(), IN_MODIFY | IN_CLOSE_WRITE);
            pfd[i] = {-1, 0, 0};   // regular files are not pollable for new data; inotify wakes us instead
        }
    }
    pfd.back() = {ino, POLLIN, 0};
    char chunk[65536];
    while (!want_quit) {
        int r = poll(pfd.data(), pfd.size(), 200);
        if (want_reset) { for (auto &c : cams) c.frames = c.alarm_frames = c.ns = 0; want_reset = 0; }
        if (want_dump) { dump_stats(); want_dump = 0; }
        if (r <= 0) continue;
        if (pfd.back().revents & POLLIN) {   // drain inotify events, then read every followed file to its end
            char ev[4096];
            while (read(ino, ev, sizeof ev) > 0) {}
            for (size_t i = 0; i < cams.size(); i++) {
                Camera &c = cams[i];
                if (!c.regular) continue;
                struct stat st;
                if (fstat(c.fd, &st) == 0 && st.st_size < c.pos) {   // writer truncated (new run): start over
                    lseek(c.fd, 0, SEEK_SET); c.pos = 0; c.buf.clear(); c.scan = 0; c.depth = 0;
                    c.in_str = c.esc = false; c.obj_start = std::string::npos;
                }
                ssize_t n;
                while ((n = read(c.fd, chunk, sizeof chunk)) > 0) { c.pos += n; c.buf.append(chunk, n); consume(i); }
            }
        }
        for (size_t i = 0; i + 1 < pfd.size(); i++) {
            if (pfd[i].fd < 0 || !(pfd[i].revents & POLLIN)) continue;
            ssize_t n = read(pfd[i].fd, chunk, sizeof chunk);
            if (n > 0) { cams[i].buf.append(chunk, n); consume(i); }
        }
    }
    dump_stats();
    return 0;
}
