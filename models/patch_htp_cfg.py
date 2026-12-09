#!/usr/bin/env python3
"""Make a QNN model .so vote for HTP clocks (DCVS v3 burst, held for the life of the process) and create its HTP graph with an explicit graph config (VTCM size + finalize optimisation level),
which qtimlqnn (no config property) otherwise never passes -> default VTCM=0/O=1 and a graph 2-4x slower.
usage: patch_htp_cfg.py <pkg_dir> <name> [vtcm_mb=8] [opt=3]   (edits jni/<name>.cpp in place, then run xbuild_model.py)"""
import re, sys
pkg, name = sys.argv[1:3]
vtcm = int(sys.argv[3]) if len(sys.argv) > 3 else 8
opt = int(sys.argv[4]) if len(sys.argv) > 4 else 3
p = f"{pkg}/jni/{name}.cpp"
s = open(p).read()
if "HtpGraph_CustomConfig" in s:
    sys.exit("already patched")
cfglist = '&g_gVtcm, &g_gOpt, nullptr' if vtcm else '&g_gOpt, nullptr'   # vtcm=0: leave VTCM at the backend default (v68 has less than v73)
hdr = f'''#include "HTP/QnnHtpGraph.h"
static QnnHtpGraph_CustomConfig_t g_cfgVtcm, g_cfgOpt;
static QnnGraph_Config_t g_gVtcm, g_gOpt;
#include "HTP/QnnHtpDevice.h"
#include "HTP/QnnHtpPerfInfrastructure.h"
#include <stdio.h>
/* qtimlqnn never asks the DSP for performance: without a vote the HTP stays on low clocks (graph 4.9 ms instead of ~1.9 ms). */
static uint32_t g_powerCfgId = 0;
static void htpBurstVote(QNN_INTERFACE_VER_TYPE interface) {{
  static bool done = false; if (done) return; done = true;
  QnnDevice_Infrastructure_t infra = nullptr;
  if (!interface.deviceGetInfrastructure || interface.deviceGetInfrastructure(&infra) != QNN_SUCCESS || !infra) {{ fprintf(stderr, "htp-vote: no infrastructure\\n"); return; }}
  QnnHtpDevice_Infrastructure_t* h = (QnnHtpDevice_Infrastructure_t*)infra;
  if (h->infraType != QNN_HTP_DEVICE_INFRASTRUCTURE_TYPE_PERF) return;
  QnnHtpDevice_PerfInfrastructure_t& perf = h->perfInfra;
  if (perf.createPowerConfigId(0, 0, &g_powerCfgId) != QNN_SUCCESS) {{ fprintf(stderr, "htp-vote: createPowerConfigId failed\\n"); return; }}
  QnnHtpPerfInfrastructure_PowerConfig_t pc = {{}};
  pc.option = QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_DCVS_V3;
  pc.dcvsV3Config.contextId = g_powerCfgId;
  pc.dcvsV3Config.setDcvsEnable = 1; pc.dcvsV3Config.dcvsEnable = 0;
  pc.dcvsV3Config.powerMode = QNN_HTP_PERF_INFRASTRUCTURE_POWERMODE_PERFORMANCE_MODE;
  pc.dcvsV3Config.setSleepLatency = 1; pc.dcvsV3Config.sleepLatency = 40;
  pc.dcvsV3Config.setSleepDisable = 1; pc.dcvsV3Config.sleepDisable = 1;
  pc.dcvsV3Config.setBusParams = 1;
  pc.dcvsV3Config.busVoltageCornerMin = pc.dcvsV3Config.busVoltageCornerTarget = pc.dcvsV3Config.busVoltageCornerMax = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
  pc.dcvsV3Config.setCoreParams = 1;
  pc.dcvsV3Config.coreVoltageCornerMin = pc.dcvsV3Config.coreVoltageCornerTarget = pc.dcvsV3Config.coreVoltageCornerMax = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
  const QnnHtpPerfInfrastructure_PowerConfig_t* cfgs[] = {{&pc, nullptr}};
  if (perf.setPowerConfig(g_powerCfgId, cfgs) != QNN_SUCCESS) fprintf(stderr, "htp-vote: setPowerConfig failed\\n");
}}
static const QnnGraph_Config_t* g_htpCfgs[] = {{{cfglist}}};
static const QnnGraph_Config_t** htpGraphConfigs() {{
  g_cfgVtcm.option = QNN_HTP_GRAPH_CONFIG_OPTION_VTCM_SIZE; g_cfgVtcm.vtcmSizeInMB = {vtcm};
  g_gVtcm.option = QNN_GRAPH_CONFIG_OPTION_CUSTOM; g_gVtcm.customConfig = &g_cfgVtcm;
  g_cfgOpt.option = QNN_HTP_GRAPH_CONFIG_OPTION_OPTIMIZATION;
  g_cfgOpt.optimizationOption.type = QNN_HTP_GRAPH_OPTIMIZATION_TYPE_FINALIZE_OPTIMIZATION_FLAG;
  g_cfgOpt.optimizationOption.floatValue = {opt};
  g_gOpt.option = QNN_GRAPH_CONFIG_OPTION_CUSTOM; g_gOpt.customConfig = &g_cfgOpt;
  return g_htpCfgs;
}}
'''
m = re.search(r"(QNN_API\s+)?ModelError_t QnnModel_composeGraphs", s)   # keep the QNN_API attribute on the function
s = s[:m.start()] + hdr + s[m.start():]
s = s.replace('VALIDATE(getQnnGraphConfigFromInfo("m", graphsConfigInfo, numGraphsConfigInfo, graphConfigs), err);',
              'VALIDATE(getQnnGraphConfigFromInfo("m", graphsConfigInfo, numGraphsConfigInfo, graphConfigs), err);\n  if (!graphConfigs) graphConfigs = htpGraphConfigs();', 1)
s = s.replace("  ModelError_t err = MODEL_NO_ERROR;\n\n  /* model/graph for m*/",
              "  ModelError_t err = MODEL_NO_ERROR;\n  htpBurstVote(interface);\n\n  /* model/graph for m*/", 1)
open(p, "w").write(s)
print("patched", p, "vtcm", vtcm, "opt", opt)
