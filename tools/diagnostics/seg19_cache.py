#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""诊断单段allocator：复用统计、可释放量、在EQ前empty_cache对峰值的影响。"""
import csv, json, os, sys, threading, time
from pathlib import Path
import torch, pynvml
from noodle_stretcher.gpu import gpu2pipe as lab

SRC=Path(sys.argv[1]); OUTDIR=Path(sys.argv[2]); MODE=sys.argv[3] if len(sys.argv)>3 else "baseline"
OUTDIR.mkdir(parents=True,exist_ok=True); OUT=OUTDIR/"replay.flac"; WORK=OUTDIR/"work"
NV=1048576.0
pynvml.nvmlInit(); nv=pynvml.nvmlDeviceGetHandleByIndex(0)
samples=[]; stop=threading.Event(); t0=time.monotonic(); actions=[]
def snap(tag=""):
    drv=pynvml.nvmlDeviceGetMemoryInfo(nv).used/NV
    util=pynvml.nvmlDeviceGetUtilizationRates(nv).gpu
    if torch.cuda.is_initialized():
        return {"t":round(time.monotonic()-t0,4),"tag":tag,"driver_mib":round(drv,2),"util":int(util),
                "allocated_mib":round(torch.cuda.memory_allocated()/NV,2),"reserved_mib":round(torch.cuda.memory_reserved()/NV,2),
                "active_mib":round(torch.cuda.memory_stats().get("active_bytes.all.current",0)/NV,2),
                "inactive_split_mib":round(torch.cuda.memory_stats().get("inactive_split_bytes.all.current",0)/NV,2)}
    return {"t":round(time.monotonic()-t0,4),"tag":tag,"driver_mib":round(drv,2),"util":int(util),"allocated_mib":0,"reserved_mib":0,"active_mib":0,"inactive_split_mib":0}
def sampler():
    while not stop.is_set(): samples.append(snap()); time.sleep(0.012)
orig_eq=lab._apply_power_equalizer_gpu
def eq_wrap(torch_arg,y,fs):
    a=snap("before_eq"); 
    if MODE=="empty_before_eq":
        torch.cuda.empty_cache(); b=snap("after_empty_before_eq")
        actions.extend([a,b])
    r=orig_eq(torch_arg,y,fs); c=snap("after_eq");actions.extend([a,c]);return r
lab._apply_power_equalizer_gpu=eq_wrap
th=threading.Thread(target=sampler,daemon=True);th.start()
try:
    lab.process_wav_lab(str(SRC),str(OUT),ratio=1.1034,pitch_semitones=1.0,workdir=str(WORK),keep_work=False,verbose=False,io_mode="direct",decomp_mode="gpu2pipe",tile_workers=6,vram_stack_bands=0,long_mode="full",gpu_reset="process")
finally:
    stop.set();th.join(timeout=2)
post_before=snap("after_return_before_empty")
torch.cuda.empty_cache()
post_after=snap("after_return_after_empty")
settings={}
try: settings=torch.cuda.memory._get_current_allocator_settings() if hasattr(torch.cuda.memory,"_get_current_allocator_settings") else {}
except Exception as e: settings={"error":repr(e)}
stats={k:v for k,v in torch.cuda.memory_stats().items() if any(x in k for x in ("num_device","num_alloc","num_seg","num_block","num_ooms","num_sync","bytes.all.","retries"))}
# 只留数值，避免巨量键
sel={k:v for k,v in stats.items() if k.startswith(("allocated_bytes.","active_bytes.","reserved_bytes.","inactive_split_bytes.","requested_bytes.","num_device","num_alloc","num_ooms","num_sync","num_seg","num_block"))}
payload={"mode":MODE,"samples":samples,"actions":actions,"post_before":post_before,"post_after":post_after,"memory_stats":sel,"allocator_settings":settings}
(OUTDIR/"diag.json").write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding="utf-8")
with open(OUTDIR/"samples.csv","w",newline="",encoding="utf-8") as f:
    w=csv.DictWriter(f,fieldnames=list(samples[0].keys()));w.writeheader();w.writerows(samples)
print("MODE",MODE,"samples",len(samples),"driver max",max(x["driver_mib"] for x in samples),"post before",post_before,"post after",post_after)
print("actions",json.dumps(actions,ensure_ascii=False,indent=2));print("memory_stats",json.dumps(sel,ensure_ascii=False,indent=2));print("settings",settings)
try:pynvml.nvmlShutdown()
except Exception:pass
