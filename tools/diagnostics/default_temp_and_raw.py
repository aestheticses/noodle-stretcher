#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""验证默认临时目录在输出文件夹并清理；同时救援一份真实assembled_f64.raw供压缩基准。"""
import hashlib, json, shutil, sys, threading, time
from pathlib import Path
from noodle_stretcher.gpu import long_mode as lm

src=Path(sys.argv[1]); outdir=Path(sys.argv[2]); rescue=Path(sys.argv[3])
outdir.mkdir(parents=True,exist_ok=True); rescue.mkdir(parents=True,exist_ok=True)
out=outdir/"out.flac"; out.parent.mkdir(parents=True,exist_ok=True)
seen=[]; stop=threading.Event()
def poll():
    while not stop.is_set():
        ds=[p for p in outdir.glob("longrun_*") if p.is_dir()]
        if ds and (not seen or ds[0]!=seen[-1]):seen.append(ds[0])
        time.sleep(.05)
th=threading.Thread(target=poll,daemon=True); th.start()
orig_unlink=Path.unlink
def rescue_unlink(self,*a,**k):
    if self.name=="assembled_f64.raw":
        target=rescue/self.name
        try:
            shutil.copyfile(self,target)
            print("[diag] rescued raw",target,self.stat().st_size,flush=True)
        except Exception as exc:
            print("[diag] RESCUE FAILED",repr(exc),flush=True)
            raise
    return orig_unlink(self,*a,**k)
Path.unlink=rescue_unlink
try:
    info=lm.process_wav_segmented(str(src),str(out),ratio=1.1034,pitch_semitones=1.0,
                                 workdir=None,keep_work=False,verbose=False,
                                 decomp_mode="gpu2pipe",gpu_reset="process")
finally:
    stop.set(); th.join(timeout=2); Path.unlink=orig_unlink
left=[str(p) for p in outdir.glob("longrun_*")]
print("observed_temp_dirs",[str(p) for p in seen]);print("leftover_after_return",left)
print("output",out,out.stat().st_size,"sha",hashlib.sha256(out.read_bytes()).hexdigest());print("wall",info.get("wall_seconds"),"temp_dir_reported",info.get("temp_dir"))
(outdir.parent/"_default_temp_probe.json").write_text(json.dumps({"observed_temp_dirs":[str(p) for p in seen],"leftover_after_return":left,"output":str(out),"sha":hashlib.sha256(out.read_bytes()).hexdigest(),"wall":info.get("wall_seconds"),"temp_dir_reported":info.get("temp_dir"),"rescued_raw":str(rescue/"assembled_f64.raw")},ensure_ascii=False,indent=2),encoding="utf-8")
