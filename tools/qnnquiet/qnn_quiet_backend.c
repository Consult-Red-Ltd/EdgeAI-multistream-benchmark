/* 2026-12-03: "quiet" QNN backend wrapper for the stock qtimlqnn element (no rebuild of the plugin needed).
 *
 * 1) Log level. qtimlqnn creates its QNN logger with QNN_LOG_LEVEL_VERBOSE unconditionally (ml-qnn-engine.cc:
 *    logCreate(..., QNN_LOG_LEVEL_VERBOSE)). The HTP backend then formats and delivers several messages per graph execution
 *    through the plugin's log callback, which cut the plugin's NPU throughput on the RB5 Gen2 from ~1050 to ~640 inferences/s
 *    with YOLOv6n and from ~570 to ~410 with YOLO26n (docs/BOTTLENECKS.md). Profiling (BASIC handle) made no difference.
 *    -> logCreate is replaced by one that asks for ERROR.
 *
 * 2) Optional limit of concurrent graph executions per process (env QNN_QUIET_MAX_INFLIGHT=<n>, off by default). On the RB5 Gen2
 *    a process with >= 54 qtimlqnn sessions and a saturated NPU ends up with one FastRPC graphExecute call that never returns
 *    (docs/BOTTLENECKS.md, "53 NPU sessions per process"); a counting semaphore around graphExecute keeps the number of calls waiting in the DSP
 *    of one process below that. Excess calls wait on the host instead.
 *
 * This library is loaded by the plugin instead of libQnnHtp.so (property backend=/path/libQnnHtpQuiet.so); it opens the real
 * libQnnHtp.so (env QNN_QUIET_REAL, default /usr/lib/libQnnHtp.so; on the RB5 point it at the QNN 2.51 copy, the image's own
 * is 2.31) and replaces entries of the returned interface table. Everything else is untouched.
 *
 * 2026-12-07 (review fixes, re-measured): the whole wrapper runs under one mutex (the plugin calls
 * QnnInterface_getProviders from each element's streaming thread); the original protection of the pages holding a patched slot is
 * read from /proc/self/maps and restored after the write (the table sits in relro on QNN 2.49/2.51); a provider whose original
 * function differs from the first one remembered is left unpatched with a warning (one global pointer per function); every failure
 * (dlopen, dlsym, mprotect, unknown page protection) is reported on stderr with the prefix "qnnquiet:", and success once.
 * Tested with QAIRT 2.49 (Rubik) and 2.51 (RB5), API 2.x.
 *
 * build:  gcc -O2 -shared -fPIC -I<QNN include dir> -o libQnnHtpQuiet.so qnn_quiet_backend.c -ldl -lpthread
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include "QnnInterface.h"

typedef Qnn_ErrorHandle_t (*GetProvidersFn)(const QnnInterface_t ***, uint32_t *);
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static QnnLog_CreateFn_t real_logCreate;
static QnnGraph_ExecuteFn_t real_graphExecute;
static sem_t inflight;
static int inflight_limit = -1;   /* -1: not read yet, 0: off */
static int announced;

static Qnn_ErrorHandle_t quiet_logCreate(QnnLog_Callback_t cb, QnnLog_Level_t level, Qnn_LogHandle_t *logger) {
  (void) level;
  return real_logCreate(cb, QNN_LOG_LEVEL_ERROR, logger);
}

static Qnn_ErrorHandle_t limited_graphExecute(Qnn_GraphHandle_t graph, const Qnn_Tensor_t *inputs, uint32_t numInputs,
                                              Qnn_Tensor_t *outputs, uint32_t numOutputs, Qnn_ProfileHandle_t profile,
                                              Qnn_SignalHandle_t signal) {
  while (sem_wait(&inflight) != 0)
    ;
  Qnn_ErrorHandle_t rc = real_graphExecute(graph, inputs, numInputs, outputs, numOutputs, profile, signal);
  sem_post(&inflight);
  return rc;
}

/* Protection of the mapping that contains address a, from /proc/self/maps; -1 if not found. */
static int page_prot(uintptr_t a) {
  FILE *f = fopen("/proc/self/maps", "r");
  if (!f)
    return -1;
  char line[512], perms[5];
  unsigned long lo, hi;
  int prot = -1;
  while (fgets(line, sizeof line, f)) {
    if (sscanf(line, "%lx-%lx %4s", &lo, &hi, perms) == 3 && a >= lo && a < hi) {
      prot = (perms[0] == 'r' ? PROT_READ : 0) | (perms[1] == 'w' ? PROT_WRITE : 0) | (perms[2] == 'x' ? PROT_EXEC : 0);
      break;
    }
  }
  fclose(f);
  return prot;
}

/* Write a function pointer into a (possibly read-only) slot and restore the pages' original protection. 0 on success. */
static int patch_slot(void **slot, void *fn, const char *what) {
  long pg = sysconf(_SC_PAGESIZE);
  uintptr_t first = (uintptr_t) slot & ~(uintptr_t) (pg - 1);
  uintptr_t last = ((uintptr_t) slot + sizeof(void *) - 1) & ~(uintptr_t) (pg - 1);
  int prot[2] = {page_prot(first), page_prot(last)};
  if (prot[0] < 0 || prot[1] < 0) {
    fprintf(stderr, "qnnquiet: %s: page protection of the interface table not found in /proc/self/maps, not patched\n", what);
    return -1;
  }
  size_t len = last - first + (size_t) pg;
  if (!(prot[0] & PROT_WRITE) || !(prot[1] & PROT_WRITE)) {
    if (mprotect((void *) first, len, PROT_READ | PROT_WRITE) != 0) {
      fprintf(stderr, "qnnquiet: %s: mprotect(RW) failed: %s, not patched\n", what, strerror(errno));
      return -1;
    }
  }
  *slot = fn;
  if (mprotect((void *) first, (size_t) pg, prot[0]) != 0 || (last != first && mprotect((void *) last, (size_t) pg, prot[1]) != 0))
    fprintf(stderr, "qnnquiet: %s: patched, but restoring the page protection failed: %s\n", what, strerror(errno));
  return 0;
}

Qnn_ErrorHandle_t QnnInterface_getProviders(const QnnInterface_t ***providerList, uint32_t *numProviders) {
  static void *lib;
  static GetProvidersFn real;
  Qnn_ErrorHandle_t rc;
  pthread_mutex_lock(&lock);
  if (!lib) {
    const char *path = getenv("QNN_QUIET_REAL");
    lib = dlopen(path ? path : "/usr/lib/libQnnHtp.so", RTLD_NOW | RTLD_LOCAL);
    if (!lib) {
      fprintf(stderr, "qnnquiet: dlopen(%s) failed: %s\n", path ? path : "/usr/lib/libQnnHtp.so", dlerror());
      pthread_mutex_unlock(&lock);
      return QNN_COMMON_ERROR_SYSTEM;
    }
    real = (GetProvidersFn) dlsym(lib, "QnnInterface_getProviders");
    if (!real) {
      fprintf(stderr, "qnnquiet: dlsym(QnnInterface_getProviders) failed: %s\n", dlerror());
      dlclose(lib);
      lib = NULL;
      pthread_mutex_unlock(&lock);
      return QNN_COMMON_ERROR_SYSTEM;
    }
  }
  if (inflight_limit < 0) {
    const char *mx = getenv("QNN_QUIET_MAX_INFLIGHT");
    inflight_limit = mx ? atoi(mx) : 0;
    if (inflight_limit > 0)
      sem_init(&inflight, 0, (unsigned) inflight_limit);
    else
      inflight_limit = 0;
  }
  rc = real(providerList, numProviders);
  if (rc == QNN_SUCCESS) {
    int patched = 0;
    for (uint32_t i = 0; i < *numProviders; i++) {
      QnnInterface_t *p = (QnnInterface_t *) (*providerList)[i];
      QnnLog_CreateFn_t *log_slot = &p->QNN_INTERFACE_VER_NAME.logCreate;
      if (*log_slot != quiet_logCreate) {
        if (real_logCreate && *log_slot != real_logCreate)
          fprintf(stderr, "qnnquiet: provider %u has a different logCreate, left at the caller's log level\n", i);
        else {
          QnnLog_CreateFn_t orig = *log_slot;
          if (patch_slot((void **) log_slot, (void *) quiet_logCreate, "logCreate") == 0) {
            real_logCreate = orig;
            patched++;
          }
        }
      } else {
        patched++;
      }
      QnnGraph_ExecuteFn_t *exec_slot = &p->QNN_INTERFACE_VER_NAME.graphExecute;
      if (inflight_limit > 0 && *exec_slot != limited_graphExecute) {
        if (real_graphExecute && *exec_slot != real_graphExecute)
          fprintf(stderr, "qnnquiet: provider %u has a different graphExecute, not limited\n", i);
        else {
          QnnGraph_ExecuteFn_t orig = *exec_slot;
          if (patch_slot((void **) exec_slot, (void *) limited_graphExecute, "graphExecute") == 0)
            real_graphExecute = orig;
        }
      }
    }
    if (!announced) {
      fprintf(stderr, "qnnquiet: QNN logger forced to ERROR for %d of %u provider(s)%s\n", patched, *numProviders,
              inflight_limit > 0 ? ", graphExecute limited" : "");
      announced = 1;
    }
  }
  pthread_mutex_unlock(&lock);
  return rc;
}
