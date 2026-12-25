#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""V17 的进程并行驱动：按（声道, 连续频带块）分工，临时分片落盘后父进程合成。

数学流水线完全复用核心模块 core.v17；这里只改执行调度：
- 固定 K 个 worker 进程，动态领取连续频带块 [lo, hi]；
- 每个块从入口边界重建 z_lo，之后继续滚动 z，保留“边界掩码复用”；
- 默认 chunk_partial：块内 cleanup 后的频带先在 worker 累加成一个 float64
  partial，块末原子落盘一次；最快。
- --low-memory：每完成一个频带，立即写入一个预分配的 band_shards.f64 对应行，
  然后释放该频带数组，不再保留块内累加器（全曲约省 117 MB/worker，实测不多）。
- 全部完成后父进程按声道、固定顺序读分片相加，再统一做 RMS 恢复、后 EQ
  与写文件。分片只在临时运行目录，成功或异常都会清理。
"""
from __future__ import annotations

import argparse
import math
import os
import shutil
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from math import gcd
from pathlib import Path

# 进程里不做 BLAS/OpenMP 再并行，避免 K 个进程互相超配线程。
for _thread_env in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
                    "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_thread_env, "1")

import numpy as np
import soundfile as sf
from scipy import signal

from noodle_stretcher.core import v17


def default_workers():
    """保守的默认并行度。

    本机 16 逻辑核上实测同一段 30 s（双声道）：
    workers=4 → 9.71 s，workers=6 → 9.98 s，workers=8 → 10.77 s（各自独立运行，
    都包含进程启动和重新读输入）。内存带宽使 8 路不再更快，所以本机默认用 4；
    仍可用 --workers 覆盖。低核数机器上自然退到更少进程。
    """
    c = os.cpu_count() or 1
    return max(1, min(c // 2, 4))


def _partition_weight(k, edges):
    """频带成本的粗估权重：固定开销 + 与中心频率近似成正比的峰数/拉伸成本。"""
    fc = 0.5 * (edges[k] + edges[k + 1])
    return 0.09 + 9.0e-6 * fc


def _partition_bands(chunks_count, edges, keep_sub=False):
    """把活动频带切成连续块；DP 最小化最大块权重（负载均衡），不依赖音频内容。"""
    bands = list(range(0 if keep_sub else 1, len(edges) - 1))
    m = len(bands)
    c = max(1, min(int(chunks_count), m))
    if c == 1:
        return [(bands[0], bands[-1])]
    w = [_partition_weight(k, edges) for k in bands]
    pre = [0.0]
    for x in w:
        pre.append(pre[-1] + x)

    inf = float("inf")
    dp = [[inf] * (m + 1) for _ in range(c + 1)]
    cut = [[0] * (m + 1) for _ in range(c + 1)]
    for i in range(1, m + 1):
        dp[1][i] = pre[i]
    for cc in range(2, c + 1):
        for i in range(cc, m + 1):
            best = inf
            bj = cc - 1
            for j in range(cc - 1, i):
                val = max(dp[cc - 1][j], pre[i] - pre[j])
                if val < best:
                    best = val
                    bj = j
            dp[cc][i] = best
            cut[cc][i] = bj
    spans = []
    i = m
    for cc in range(c, 0, -1):
        j = cut[cc][i] if cc > 1 else 0
        spans.append((bands[j], bands[i - 1]))
        i = j
    spans.reverse()
    return spans


def _render_band_chunk_lowmem(task):
    """worker：渲染一个声道的一个连续频带块；每完成一个频带立即上盘并释放。"""
    t0 = time.perf_counter()
    n = int(task["n"])
    fs = float(task["fs"])
    lo, hi = int(task["lo"]), int(task["hi"])
    ch = int(task["ch"])
    k0 = int(task["k0"])
    nb = int(task["nb"])
    target = int(round(1.2 * n))
    # 预分配的一块大文件：形状 (nch, nb, target)。各 worker 写入不相交的行。
    # 用普通文件句柄写/读，不用长驻 memmap（避免进程工作集被文件页记大）。
    shard_fh = open(str(task["shard_path"]), "r+b", buffering=0)

    x = np.memmap(str(task["input_path"]), dtype="<f8", mode="r", shape=(n,))
    edges = v17.band_edges(fs)
    X = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    df = fs / n
    nyq = fs / 2.0
    widths = v17.band_transition_widths(edges, df)

    # 与 stretch_signal 的滚动边界相同；从区段入口 lo 开始。
    if lo == 0:
        z_prev = np.fft.irfft(X, n=n)                    # h_0 = 1
    else:
        h0 = v17._highpass_mask(freqs, edges[lo], df, nyq, widths[lo])
        z_prev = np.fft.irfft(X * h0, n=n)
        del h0

    for k in range(lo, hi + 1):
        if k + 1 < len(edges) - 1:
            hnext = v17._highpass_mask(freqs, edges[k + 1], df, nyq, widths[k + 1])
            z_next = np.fft.irfft(X * hnext, n=n)
            del hnext
            band = z_prev - z_next
            z_prev = z_next
        else:
            band = z_prev                                    # h_56 = 0
        b = v17.stretch_band_v17(band, fs)
        del band
        if bool(task.get("cleanup", True)):
            b = v17.cleanup_band(b, edges[k], edges[k + 1], fs)
        if b.size < target:
            b = np.pad(b, (0, target - b.size))
        else:
            b = b[:target]
        shard_fh.seek(((ch * nb) + (k - k0)) * target * 8)
        b.tofile(shard_fh)
        del b

    shard_fh.close()
    del shard_fh, z_prev, X, freqs, x
    return {"ch": ch, "lo": lo, "hi": hi, "frames": target,
            "seconds": time.perf_counter() - t0}


def _render_band_chunk_partial(task):
    """默认速度模式：块内频带先在 worker 累加成 partial，块末落盘一次。"""
    t0 = time.perf_counter()
    n = int(task["n"])
    fs = float(task["fs"])
    lo, hi = int(task["lo"]), int(task["hi"])
    ch = int(task["ch"])
    out_path = Path(task["out_path"])
    target = int(round(1.2 * n))

    x = np.memmap(str(task["input_path"]), dtype="<f8", mode="r", shape=(n,))
    edges = v17.band_edges(fs)
    X = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    df = fs / n
    nyq = fs / 2.0
    widths = v17.band_transition_widths(edges, df)
    if lo == 0:
        z_prev = np.fft.irfft(X, n=n)
    else:
        h0 = v17._highpass_mask(freqs, edges[lo], df, nyq, widths[lo])
        z_prev = np.fft.irfft(X * h0, n=n)
        del h0

    acc = np.zeros(target, dtype=np.float64)
    for k in range(lo, hi + 1):
        if k + 1 < len(edges) - 1:
            hnext = v17._highpass_mask(freqs, edges[k + 1], df, nyq, widths[k + 1])
            z_next = np.fft.irfft(X * hnext, n=n)
            del hnext
            band = z_prev - z_next
            z_prev = z_next
        else:
            band = z_prev
        b = v17.stretch_band_v17(band, fs)
        del band
        if bool(task.get("cleanup", True)):
            b = v17.cleanup_band(b, edges[k], edges[k + 1], fs)
        if b.size < target:
            b = np.pad(b, (0, target - b.size))
        else:
            b = b[:target]
        acc += b
        del b

    tmp = out_path.with_name(out_path.name + ".tmp")
    acc.tofile(str(tmp))
    os.replace(tmp, out_path)
    del acc, z_prev, X, freqs, x
    return {"ch": ch, "lo": lo, "hi": hi, "path": str(out_path), "frames": target,
            "seconds": time.perf_counter() - t0}


def _make_run_dir(work_root):
    root = Path(work_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="v17_parallel_", dir=str(root)))


def stretch_signal_parallel(x, fs=48000.0, workers=None, workdir=None,
                            cleanup=True, keep_sub=False, verbose=True,
                            low_memory=False):
    """单声道/多声道 48k 数组的并行 V17；返回同形状的结果（1.2×帧数）。

    x 形状 (n,) 或 (n, nch)。workers 缺省为逻辑核数一半；workdir 是分片临时父目录，
    缺省为当前工作目录（运行结束删除自己的 v17_parallel_* 子目录）。
    """
    if abs(float(fs) - v17.FS_INTERNAL) > 1e-9:
        raise ValueError("stretch_signal_parallel 内部域仅支持 48000 Hz")
    src = np.asarray(x, dtype="<f8")
    mono = (src.ndim == 1)
    if mono:
        src2 = src[:, None]
    elif src.ndim == 2:
        src2 = src
    else:
        raise ValueError("x must be 1-D or 2-D")
    m, nch = src2.shape
    target = int(round(1.2 * m))
    if workers is None:
        workers = default_workers()
    workers = max(1, int(workers))
    run_dir = _make_run_dir(workdir if workdir is not None else os.getcwd())
    try:
        input_paths = []
        for ch in range(nch):
            p = run_dir / ("input_ch%d.f64" % ch)
            np.ascontiguousarray(src2[:, ch], dtype="<f8").tofile(str(p))
            input_paths.append(str(p))

        edges = v17.band_edges(float(fs))
        chunks = _partition_bands(workers, edges, keep_sub=keep_sub)
        k0 = 0 if keep_sub else 1
        nb = len(edges) - 1 - k0
        tasks = []
        shard_path = run_dir / "band_shards.f64"
        if low_memory:
            with open(shard_path, "wb") as fh:
                fh.truncate(nch * nb * target * 8)
            for ch in range(nch):
                for ci, (lo, hi) in enumerate(chunks):
                    tasks.append({"ch": ch, "lo": lo, "hi": hi, "n": m, "fs": float(fs),
                                  "input_path": input_paths[ch],
                                  "shard_path": str(shard_path), "nch": nch, "nb": nb, "k0": k0,
                                  "cleanup": bool(cleanup)})
            worker_fn = _render_band_chunk_lowmem
        else:
            for ch in range(nch):
                for ci, (lo, hi) in enumerate(chunks):
                    out_path = run_dir / ("partial_ch%d_%02d_%02d.f64" % (ch, lo, hi))
                    tasks.append({"ch": ch, "lo": lo, "hi": hi, "n": m, "fs": float(fs),
                                  "input_path": input_paths[ch],
                                  "out_path": str(out_path), "cleanup": bool(cleanup)})
            worker_fn = _render_band_chunk_partial

        if verbose:
            print("[parallel] workers=%d channels=%d chunks/channel=%d tasks=%d mode=%s" %
                  (workers, nch, len(chunks), len(tasks),
                   "low_memory" if low_memory else "chunk_partial"), file=sys.stderr)
            print("[parallel] chunks: " + ", ".join("%d-%d" % c for c in chunks),
                  file=sys.stderr)
        t0 = time.perf_counter()
        with ProcessPoolExecutor(max_workers=min(workers, len(tasks))) as ex:
            futs = {ex.submit(worker_fn, t): t for t in tasks}
            done = 0
            for fut in as_completed(futs):
                meta = fut.result()
                done += 1
                if verbose:
                    print("[parallel] %d/%d done ch=%d bands=%d..%d %.2fs" %
                          (done, len(tasks), meta["ch"], meta["lo"], meta["hi"],
                           meta["seconds"]), file=sys.stderr)
                del meta
        if verbose:
            print("[parallel] pool wall %.3f s" % (time.perf_counter() - t0), file=sys.stderr)

        y_all = np.empty((target, nch), dtype=np.float64)

        def finish_channel(y, ch):
            xin = np.asarray(src2[:, ch], dtype=np.float64)
            rms_in = float(np.sqrt(np.mean(xin * xin))) if m else 0.0
            rms_raw = float(np.sqrt(np.mean(y * y))) if y.size else 0.0
            gain = 1.0
            if rms_in > 0.0 and rms_raw > 0.0:
                gain = rms_in / rms_raw
                y *= gain
            if verbose:
                print("  energy: in_rms=%.6f raw_out_rms=%.6f gain=%.6f final_rms=%.6f"
                      % (rms_in, rms_raw, gain, float(np.sqrt(np.mean(y * y)))),
                      file=sys.stderr)
            return v17.apply_power_equalizer(y, float(fs))

        if low_memory:
            with open(shard_path, "rb", buffering=0) as fh:
                for ch in range(nch):
                    y = np.zeros(target, dtype=np.float64)
                    for i in range(nb):
                        b = np.fromfile(fh, dtype="<f8", count=target)
                        if b.size != target:
                            raise RuntimeError("short band shard ch=%d idx=%d" % (ch, i))
                        y += b
                        del b
                    y_all[:, ch] = finish_channel(y, ch)
                    del y
        else:
            for ch in range(nch):
                y = np.zeros(target, dtype=np.float64)
                for lo, hi in chunks:
                    p = run_dir / ("partial_ch%d_%02d_%02d.f64" % (ch, lo, hi))
                    b = np.fromfile(str(p), dtype="<f8")
                    if b.size != target:
                        raise RuntimeError("bad partial %s: %d != %d" % (p, b.size, target))
                    y += b
                    del b
                y_all[:, ch] = finish_channel(y, ch)
                del y
        return y_all[:, 0].copy() if mono else y_all
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)


def process_wav_parallel(input_path, output_path, workers=None, workdir=None, verbose=True,
                         low_memory=False):
    """读取任意采样率 WAV/OGG→V17×1.2（并行）→同采样率 FLOAT32/PCM24 写回。"""
    if workers is None:
        workers = default_workers()
    workers = max(1, int(workers))
    data, fs_in = sf.read(input_path, always_2d=True)
    data = data.astype(np.float64)
    n, nch = data.shape
    target = int(round(v17.ratio_fixed * n))
    fs_in_int = int(fs_in)
    if fs_in_int == int(v17.FS_INTERNAL):
        x48 = data
        up = False
    else:
        gg = gcd(fs_in_int, int(v17.FS_INTERNAL))
        x48 = signal.resample_poly(data, int(v17.FS_INTERNAL) // gg, fs_in_int // gg, axis=0)
        up = True
        if verbose:
            print("resample input %d -> 48000: %d -> %d frames" % (fs_in_int, n, len(x48)),
                  file=sys.stderr)
    if verbose:
        print("[v17 parallel] %d frame @ %d Hz, channels=%d, workers=%d" %
              (n, fs_in_int, nch, workers),
              file=sys.stderr)
    y48 = stretch_signal_parallel(x48, v17.FS_INTERNAL, workers=workers, workdir=workdir,
                                  cleanup=True, keep_sub=False, verbose=verbose,
                                  low_memory=low_memory)
    if up:
        gg = gcd(int(v17.FS_INTERNAL), fs_in_int)
        yout = signal.resample_poly(y48, fs_in_int // gg, int(v17.FS_INTERNAL) // gg, axis=0)
        if len(yout) >= target:
            yout = yout[:target]
        else:
            yout = np.pad(yout, ((0, target - len(yout)), (0, 0)))
        rms_in = np.sqrt(np.mean(data * data, axis=0))
        rms_out = np.sqrt(np.mean(yout * yout, axis=0))
        gains = np.divide(rms_in, rms_out, out=np.ones(nch), where=rms_out > 0)
        yout *= gains
        if verbose:
            print("downsample -> %d Hz: %d -> %d frames; RMS gains=%s" %
                  (fs_in_int, len(y48), len(yout), gains.tolist()), file=sys.stderr)
    else:
        yout = y48
    peak = float(np.max(np.abs(yout))) if yout.size else 0.0
    subtype = "FLOAT" if peak > 1 else "PCM_24"
    sf.write(output_path, yout, fs_in_int, subtype=subtype)
    info = {"frames": len(yout), "fs": fs_in_int, "channels": nch, "peak": peak,
            "subtype": subtype, "path": str(output_path), "workers": workers,
            "low_memory": bool(low_memory)}
    if verbose:
        print("written %s; subtype=%s; peak=%.6f" % (output_path, subtype, peak), file=sys.stderr)
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description="V17×1.2 并行驱动：按声道×连续频带块分进程")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--workers", type=int, default=None,
                    help="进程数；缺省=逻辑核数的一半")
    ap.add_argument("--workdir", default=None,
                    help="临时分片目录的父目录；缺省=当前工作目录")
    ap.add_argument("--low-memory", action="store_true",
                    help="每完成一个频带立即写入大分片并释放；降低峰值内存但更慢")
    args = ap.parse_args(argv)
    process_wav_parallel(args.input, args.output, workers=args.workers, workdir=args.workdir,
                         verbose=True, low_memory=args.low_memory)


if __name__ == "__main__":
    main()
