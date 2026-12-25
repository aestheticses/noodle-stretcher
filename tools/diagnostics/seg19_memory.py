#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""只读诊断：单段复现，细采样PyTorch allocator与NVML显存，并记录EQ调用边界。"""
import csv, json, statistics, sys, threading, time
from pathlib import Path
import torch
import pynvml
from noodle_stretcher.gpu import gpu2pipe as lab

SRC = Path(sys.argv[1])
OUTDIR = Path(sys.argv[2]); OUTDIR.mkdir(parents=True, exist_ok=True)
WORK = OUTDIR / "work"
OUT = OUTDIR / "replay.flac"
NV = 1048576.0

pynvml.nvmlInit(); nv = pynvml.nvmlDeviceGetHandleByIndex(0)
samples = []; calls = []; snapshots = []; stop = threading.Event(); t0 = time.monotonic()

def snap():
    try:
        drv = pynvml.nvmlDeviceGetMemoryInfo(nv).used / NV
        util = pynvml.nvmlDeviceGetUtilizationRates(nv).gpu
    except Exception:
        drv = util = None
    if torch.cuda.is_initialized():
        return {"t": round(time.monotonic()-t0,4), "driver_used_mib": round(drv,2) if drv else None,
                "torch_allocated_mib": round(torch.cuda.memory_allocated()/NV,2),
                "torch_reserved_mib": round(torch.cuda.memory_reserved()/NV,2),
                "torch_max_allocated_mib": round(torch.cuda.max_memory_allocated()/NV,2),
                "torch_max_reserved_mib": round(torch.cuda.max_memory_reserved()/NV,2),
                "gpu_util": int(util) if util is not None else None}
    return {"t": round(time.monotonic()-t0,4), "driver_used_mib": round(drv,2) if drv else None,
            "torch_allocated_mib": 0, "torch_reserved_mib": 0, "torch_max_allocated_mib": 0,
            "torch_max_reserved_mib": 0, "gpu_util": int(util) if util is not None else None}

def sampler():
    while not stop.is_set():
        row = snap(); samples.append(row)
        # 当allocated进入高区时抓分配器块清单（只留元数据），用于确认峰值时哪些尺寸的张量还在。
        high_alloc = row["torch_allocated_mib"] >= 2200.0
        high_driver = (row["driver_used_mib"] or 0) >= 11000.0
        if torch.cuda.is_initialized() and (high_alloc or high_driver) and len(snapshots) < 80:
            try:
                shot = torch.cuda.memory_snapshot()
                blocks = []
                for seg in shot:
                    for b in seg.get("blocks", []):
                        st = str(b.get("state", ""))
                        if "active" in st:
                            blocks.append({"size": int(b.get("size", 0)),
                                           "requested": int(b.get("requested_size", 0) or 0),
                                           "state": st})
                blocks.sort(key=lambda b: b["size"], reverse=True)
                snapshots.append({"t": row["t"], "allocated_mib": row["torch_allocated_mib"],
                                  "reserved_mib": row["torch_reserved_mib"],
                                  "driver_mib": row["driver_used_mib"],
                                  "block_count": len(blocks),
                                  "active_blocks_bytes": sum(b["size"] for b in blocks),
                                  "blocks": blocks})
            except Exception as exc:
                snapshots.append({"t": row["t"], "error": repr(exc)})
        time.sleep(0.003)

counter = {"i": 0}
lock = threading.Lock()
orig_eq = lab._apply_power_equalizer_gpu
def eq_wrap(torch_arg, y, fs):
    with lock:
        counter["i"] += 1; ci = counter["i"]
    b = snap(); before_alloc = torch.cuda.memory_allocated()/NV; before_drv = b["driver_used_mib"]
    out = orig_eq(torch_arg, y, fs)
    a = snap(); after_alloc = torch.cuda.memory_allocated()/NV; after_drv = a["driver_used_mib"]
    with lock:
        calls.append({"call": ci, "t_before": b["t"], "t_after": a["t"],
                      "frame_numel": int(y.numel()),
                      "allocated_before_mib": round(before_alloc,2), "allocated_after_mib": round(after_alloc,2),
                      "delta_allocated_mib": round(after_alloc-before_alloc,2),
                      "driver_before_mib": before_drv, "driver_after_mib": after_drv,
                      "delta_driver_mib": round(after_drv-before_drv,2) if before_drv and after_drv else None,
                      "torch_max_allocated_mib": a["torch_max_allocated_mib"],
                      "torch_max_reserved_mib": a["torch_max_reserved_mib"]})
    return out
lab._apply_power_equalizer_gpu = eq_wrap

th = threading.Thread(target=sampler, daemon=True); th.start()
try:
    info = lab.process_wav_lab(str(SRC), str(OUT), ratio=1.1034, pitch_semitones=1.0,
                               workdir=str(WORK), keep_work=False, verbose=False,
                               io_mode="direct", decomp_mode="gpu2pipe", tile_workers=6,
                               vram_stack_bands=0, long_mode="full", gpu_reset="process")
finally:
    stop.set(); th.join(timeout=2)
    try: pynvml.nvmlShutdown()
    except Exception: pass

with open(OUTDIR/"samples.csv","w",newline="",encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=list(samples[0].keys())); w.writeheader(); w.writerows(samples)
(OUTDIR/"calls.json").write_text(json.dumps(calls,ensure_ascii=False,indent=2),encoding="utf-8")
if snapshots:
    # blocks列表可能很长；单列文件保留所有抓到的样本。
    (OUTDIR/"allocator_snapshots.json").write_text(json.dumps(snapshots,ensure_ascii=False),encoding="utf-8")
mx = max(samples,key=lambda x:x["driver_used_mib"] or 0)
ma = max(samples,key=lambda x:x["torch_allocated_mib"])
mr = max(samples,key=lambda x:x["torch_reserved_mib"])
print("samples",len(samples),"driver max",mx,"alloc max",ma,"reserved max",mr)
print("calls",json.dumps(calls,ensure_ascii=False,indent=2))
print("info",{k:info.get(k) for k in ("seconds","peak_rss_mib","gpu_max_allocated_mib","gpu_max_reserved_mib")})
