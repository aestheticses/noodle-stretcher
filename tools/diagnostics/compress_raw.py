#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""真实assembled_f64.raw压缩基准：zstd/lz4/gzip，直接或按字节位置shuffle；只写测试目录。"""
from __future__ import annotations
import gzip, hashlib, json, os, shutil, sys, time
from pathlib import Path
import numpy as np
import zstandard as zstd
import lz4.frame

raw=Path(sys.argv[1]); outdir=Path(sys.argv[2]); outdir.mkdir(parents=True,exist_ok=True)
N=raw.stat().st_size; nframes=N//16
TOTAL_MB=N/1e6
def sha(p):
    h=hashlib.sha256()
    with open(p,'rb') as f:
        for b in iter(lambda:f.read(16<<20),b''):h.update(b)
    return h.hexdigest()
def thr(sec):return round(N/1e6/sec,1)
res={"raw_bytes":N,"frames":nframes,"channels":2,"dtype":"<f8 interleaved, no header","compression":{},"shuffle":{}}
sh=outdir/"assembled_f64.shuffled.u8"
t0=time.perf_counter(); chunk=int(1<<20)  # frames/chunk => 16MiB
a=np.memmap(raw,dtype=np.uint8,mode='r').reshape(nframes,16)
with open(sh,'wb') as f:
    for s in range(0,nframes,chunk):
        b=np.ascontiguousarray(a[s:s+chunk].T)   # 16 byte-planes for this chunk
        f.write(memoryview(b).cast('B'))
shuffle_sec=time.perf_counter()-t0
res["shuffle"]={"sec":round(shuffle_sec,3),"MiB_per_s":round(N/1048576/shuffle_sec,1),"note":"per-chunk 16 byte planes; reversible byte shuffle"}
print("shuffle",res["shuffle"],flush=True)
def run(name, writer, verify=True):
    p=outdir/(name+".bin"); t0=time.perf_counter()
    with open(p,'wb') as fo: writer(fo)
    csec=time.perf_counter()-t0; size=p.stat().st_size
    t0=time.perf_counter()
    if verify:
        with open(p,'rb') as fi: data=fi.read()
        if name.startswith("zstd"):
            data=zstd.ZstdDecompressor().decompress(data,max_output_size=N)
        elif name.startswith("lz4"):
            data=lz4.frame.decompress(data)
        elif name.startswith("gzip"):
            data=gzip.decompress(data)
        ok=hashlib.sha256(data).hexdigest()==sha(sh if name.endswith("_shuf") else raw)
        dsec=time.perf_counter()-t0
    else: ok=None; dsec=None
    r={"compressed_bytes":size,"ratio_pct":round(size/N*100,2),"compress_s":round(csec,3),"compress_MB_s":thr(csec),"decompress_s":round(dsec,3) if dsec else None,"decompress_MB_s":round(N/1e6/dsec,1) if dsec else None,"roundtrip_ok":ok,"file":str(p)}
    res["compression"][name]=r; print(name,r,flush=True); p.unlink(missing_ok=True)
def chunk_iter(path):
    with open(path,'rb') as fi:
        while True:
            b=fi.read(4<<20)
            if not b:break
            yield b
def zplain(level):
    def w(fo):
        c=zstd.ZstdCompressor(level=level,threads=0)
        with open(raw,'rb') as fi:c.copy_stream(fi,fo,write_size=4<<20)
    return w
def zshuf(level):
    def w(fo):
        c=zstd.ZstdCompressor(level=level,threads=0); zo=c.compressobj()
        for b in chunk_iter(sh): fo.write(zo.compress(b))
        fo.write(zo.flush())
    return w
def lplain(fo):
    with lz4.frame.open(fo,'wb',compression_level=0) as f:
        for b in chunk_iter(raw):f.write(b)
def lshuf(fo):
    with lz4.frame.open(fo,'wb',compression_level=0) as f:
        for b in chunk_iter(sh):f.write(b)
def gz(level):
    def w(fo):
        with gzip.open(fo,'wb',compresslevel=level) as f:
            for b in chunk_iter(raw):f.write(b)
    return w
run("zstd1_raw",zplain(1)); run("zstd3_raw",zplain(3)); run("zstd1_shuf",zshuf(1)); run("zstd3_shuf",zshuf(3)); run("lz4_raw",lplain); run("lz4_shuf",lshuf); run("gzip1_raw",gz(1))
res["shuffle"]["seconds_total_if_shuffle_plus_zstd1"]=round(shuffle_sec+res["compression"]["zstd1_shuf"]["compress_s"],3)
res["shuffle"]["seconds_total_if_shuffle_plus_lz4"]=round(shuffle_sec+res["compression"]["lz4_shuf"]["compress_s"],3)
(outdir/"raw_compression_results.json").write_text(json.dumps(res,ensure_ascii=False,indent=2),encoding="utf-8")
print("results",json.dumps(res,ensure_ascii=False,indent=2),flush=True)
sh.unlink(missing_ok=True)
