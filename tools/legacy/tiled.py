#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""V17 的时间分块流水线（默认 2 个全长频带分解 worker + 2 个瓦片 worker）。

数学目标与核心模块 core.v17 相同（x1.2，含 cleanup 和后 EQ），只改内存调度：

  分解 worker ×2（每声道一个；同一时刻只保留正在处理的 band 全长数组）
    - 算 X=rfft(x)、滚动 z_k，band_k=z_k-z_{k+1}
    - 在全长 band_k 上 find_peaks、按与 V17 完全相同的规则选组
    - 把“组计划 + 该组所需源波形的切片”按约 30 s 输入为一块写成 tile payload
    - 写完一个 band 的 payload 就释放它，继续下一个 band

  瓦片 worker ×2
    - 领取一个 payload，按计划执行原 V17 的 KEEP/copy+MAKE 线性插值（或删除计划，
      当前仅插入=1.2），输出该 band 的 30 s 级拉长结果（float64）到 raw.tile
    - 每个 tile 只约 11–14 MB/数组

  cleanup 阶段（分解结束后，空闲的 2 个分解 worker 也加入 2 个 tile worker，
    共 4 路执行；否则 cleanup 会在只有 2 路的 tile pool 上变慢）
    - 每个 band 的 raw tiles 按顺序做真正的流式 sosfiltfilt：
      正向 sosfilt 带状态→ ext 中间结果写盘；反向 sosfilt 带状态→ 裁掉 odd padding
      → 写完整 cleaned band。逐块只保留 tile 大小，结果与全长 sosfiltfilt 同定义
      (首尾 padding、初始条件逐步复刻 scipy.signal.sosfiltfilt)。

  父进程
    - 按声道、带号升序把 cleaned band 相加，逐声道 RMS 复位、后 EQ、写文件。

入口：
    python tools/legacy/tiled.py 输入.wav 输出.wav --workdir F:\\tmp \\
         --dispatchers 2 --tile-workers 2 --tile-seconds 30
"""
from __future__ import annotations

import argparse
import gc
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import time
import uuid
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from math import gcd
from pathlib import Path

for _thread_env in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
                    "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_thread_env, "1")

import numpy as np
import soundfile as sf
from scipy import signal

from noodle_stretcher.core import v17

RATIO = 1.2
TILE_SECONDS = 30.0
N_DECOMP = 2
N_TILE = 2
BAND0 = 1                                        # 默认跳过 0–20 Hz


# ---------------------------------------------------------------------------
# 计划：与核心 stretch_band_v17 的组选择逐项同义
# ---------------------------------------------------------------------------
def _choose_group_size(peaks, i, target_samples):
    """完全照搬核心的候选与并列规则；仅返回 best_k。"""
    remaining = int(peaks.size - 1 - i)
    k_max = remaining // 5
    # 注意：peaks 是整数数组。若把 float 的 target 直接交给 searchsorted，
    # NumPy 会先把整个 peaks 提升成 float64 再查（每次复制几 MB，极慢）。
    # 对整数峰位置，第一个 >= p+target 的峰等价于第一个 >= p+ceil(target) 的峰。
    threshold = int(peaks[i]) + int(math.ceil(target_samples))
    end_i = int(np.searchsorted(peaks, np.int64(threshold), side="left"))
    k_guess = int(round(float(end_i - i) / 5.0))
    candidates = {1, k_max}
    for d in (-2, -1, 0, 1, 2):
        candidates.add(min(k_max, max(1, k_guess + d)))

    def span_error(kk):
        return abs(int(peaks[i + 5 * kk]) - int(peaks[i]) - target_samples)

    return min(candidates, key=lambda kk: (span_error(kk), kk))


def _plan_groups(band, fs, tile_out_frames, target_total):
    """返回 (peak_positions, groups, tail_len, tiles)。groups: (i, best_k, out_len)。

    只在分解 worker 的全长 band 上跑一次；瓦片 worker 不重新找峰/分组。
    """
    n = int(band.size)
    peaks = signal.find_peaks(band)[0].astype(np.int64, copy=False)
    if peaks.size < 2:
        return peaks, None, 0, None

    target_samples = float(v17.TARGET_BATCH_SECONDS) * float(fs)
    groups = []
    i = 0
    while int(peaks.size - 1 - i) >= 5:
        best_k = _choose_group_size(peaks, i, target_samples)
        p0 = int(peaks[i])
        p1 = int(peaks[i + 5 * best_k])
        out_len = int(round(RATIO * (p1 - p0)))
        groups.append((i, int(best_k), out_len))
        i += 5 * best_k

    tail_start = int(peaks[i]) if i < peaks.size else n
    tail_len = int(round(RATIO * (n - tail_start)))
    # 把组按输出时长约 tile_out_frames 一段切；实际边界一定在组边界上。
    spans = []
    start_g = 0
    acc_out = 0
    for gi, (_, _, out_len) in enumerate(groups):
        if gi > start_g and acc_out + out_len > tile_out_frames:
            spans.append((start_g, gi))
            start_g = gi
            acc_out = 0
        acc_out += out_len
    spans.append((start_g, len(groups)))
    return peaks, groups, tail_len, spans


_PAYLOAD_MAGIC = b"V17TF32\0"
_PAYLOAD_HDR = "<8sQQQQQQI"        # magic,nx,npk,nbk,prefix,out_start,target_total,flags
_PAYLOAD_FLAG_LAST = 1
_PAYLOAD_FLAG_FALLBACK = 2


def _write_payload(path, xs, peaks, bestks, prefix, is_last, fallback, out_start, target_total):
    """单文件无压缩 payload：60B header + xs(float32) + peaks(int64) + bestks(int64)。"""
    xs = np.ascontiguousarray(xs, dtype="<f4").reshape(-1)
    peaks = np.ascontiguousarray(peaks, dtype="<i8").reshape(-1)
    bestks = np.ascontiguousarray(bestks, dtype="<i8").reshape(-1)
    flags = (_PAYLOAD_FLAG_LAST if is_last else 0) | (_PAYLOAD_FLAG_FALLBACK if fallback else 0)
    with open(str(path), "wb") as fh:
        fh.write(struct.pack(_PAYLOAD_HDR, _PAYLOAD_MAGIC, xs.size, peaks.size, bestks.size,
                             int(prefix), int(out_start), int(target_total), flags))
        xs.tofile(fh)
        peaks.tofile(fh)
        bestks.tofile(fh)


def _read_payload(path):
    """返回 xs(float32), peaks(int64), bestks(int64), prefix, is_last, fallback,
    out_start, target_total。与 _write_payload 对应。"""
    with open(str(path), "rb") as fh:
        hdr = fh.read(struct.calcsize(_PAYLOAD_HDR))
        if len(hdr) != struct.calcsize(_PAYLOAD_HDR):
            raise RuntimeError("short payload header: %s" % path)
        magic, nx, npk, nbk, prefix, out_start, target_total, flags = struct.unpack(_PAYLOAD_HDR, hdr)
        if magic != _PAYLOAD_MAGIC:
            raise RuntimeError("bad payload magic: %s" % path)
        xs = np.fromfile(fh, dtype="<f4", count=nx)
        peaks = np.fromfile(fh, dtype="<i8", count=npk)
        bestks = np.fromfile(fh, dtype="<i8", count=nbk)
        if xs.size != nx or peaks.size != npk or bestks.size != nbk:
            raise RuntimeError("short payload data: %s" % path)
    return (xs, peaks, bestks, int(prefix), bool(flags & _PAYLOAD_FLAG_LAST),
            bool(flags & _PAYLOAD_FLAG_FALLBACK), int(out_start), int(target_total))


def _write_plan_payloads(band, n, fs, ch, k, run_dir, tile_out_frames):
    """把全长 band 切成 tile payload（源切片 float32 原始二进制 + 相对峰位置 + best_k）。"""
    target = int(round(RATIO * n))
    peaks, groups, tail_len, spans = _plan_groups(band, fs, tile_out_frames, target)
    til_dir = run_dir / "_stage" / "tiles" / ("ch%d" % ch) / ("k%02d" % k)
    til_dir.mkdir(parents=True, exist_ok=True)
    tile_records = []

    if groups is None:
        # 极短/静音/无峰带：与核心一致走整带线性重采样。单独作为 fallback tile。
        p = til_dir / "t000.v17t"
        _write_payload(p, band, np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64),
                       0, True, True, 0, target)
        tile_records.append({"payload": str(p), "out_len": target})
    else:
        out_cursor = 0
        for ti, (gs, ge) in enumerate(spans):
            is_last = (ti == len(spans) - 1)
            grp = groups[gs:ge]
            first_peak_idx = int(grp[0][0])
            src_start = 0 if ti == 0 else int(peaks[first_peak_idx])
            src_end = n if is_last else int(peaks[grp[-1][0] + 5 * grp[-1][1]])
            # 要送去的峰：含 tile 左边界及所有组尾边界；最后一块含剩余尾峰
            peak_lo = 0 if ti == 0 else first_peak_idx
            if is_last:
                peak_hi = peaks.size
            else:
                peak_hi = int(groups[ge][0]) + 1 if ge < len(groups) else peaks.size
            # groups[ge].i 就是下一组起点（也等于上一组末峰）；+1 含右边界
            peaks_rel = (peaks[peak_lo:peak_hi] - src_start).astype(np.int64)
            bestks = np.array([g[1] for g in grp], dtype=np.int64)
            prefix = int(peaks[0]) if ti == 0 else 0
            out_len_groups = int(sum(g[2] for g in grp))
            natural_len = prefix + out_len_groups + (tail_len if is_last else 0)
            p = til_dir / ("t%03d.v17t" % ti)
            _write_payload(p, band[src_start:src_end], peaks_rel, bestks,
                           prefix, is_last, False, out_cursor, target)
            tile_records.append({"payload": str(p), "out_len": natural_len})
            out_cursor += natural_len

    manifest = {"ch": ch, "k": k, "n": n, "target": target,
                "tiles": tile_records}
    ready = run_dir / "_stage" / "ready"
    ready.mkdir(parents=True, exist_ok=True)
    rp = ready / ("ch%d_k%02d.json" % (ch, k))
    rr = rp.with_name(rp.name + ".tmp")
    rr.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    os.replace(rr, rp)


# ---------------------------------------------------------------------------
# 分解 worker：一个声道，完整 X/freqs/z 只在它里面
# ---------------------------------------------------------------------------
def _decompose_channel(task):
    t0 = time.perf_counter()
    n = int(task["n"]); fs = float(task["fs"]); ch = int(task["ch"])
    run_dir = Path(task["run_dir"])
    tile_out_frames = int(task["tile_out_frames"])
    x = np.memmap(str(task["input_path"]), dtype="<f8", mode="r", shape=(n,))
    X = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    edges = v17.band_edges(fs)
    df = fs / n
    nyq = fs / 2.0
    widths = v17.band_transition_widths(edges, df)

    # 与核心 stretch_signal 同序滚动边界；不保存全部 band。
    h1 = v17._highpass_mask(freqs, edges[1], df, nyq, widths[1])
    z_prev = np.fft.irfft(X * h1, n=n)
    del h1
    count = 0
    for k in range(BAND0, len(edges) - 1):
        if k + 1 < len(edges) - 1:
            hnext = v17._highpass_mask(freqs, edges[k + 1], df, nyq, widths[k + 1])
            z_next = np.fft.irfft(X * hnext, n=n)
            del hnext
            # 原地复用 z_prev 作为 band，之后不会再用旧的 z_prev。
            band = z_prev
            band -= z_next
            z_prev = z_next
        else:
            band = z_prev
        _write_plan_payloads(band, n, fs, ch, k, run_dir, tile_out_frames)
        del band
        count += 1
    del z_prev, X, freqs, x
    return {"ch": ch, "bands": count, "seconds": time.perf_counter() - t0}


# ---------------------------------------------------------------------------
# 瓦片 worker：按已算好的计划渲染一个时间块
# ---------------------------------------------------------------------------
def _render_tile(task):
    t0 = time.perf_counter()
    payload = str(task["payload"])
    out_path = Path(task["out_path"])
    (xs, peaks, bestks, prefix, is_last, fallback,
     out_start, target_total) = _read_payload(payload)

    if fallback:
        y = v17._resample_linear(xs, target_total)
    else:
        n_local = xs.size
        # 第一遍只算 tile 内每组的输出长度；计划 bestks 已在分解时定死。
        # 随后一次性预分配 y，各组直接写进 y 的切片，不再收集后 concatenate。
        tile_groups = []
        i = 0
        total_out = int(prefix)
        for best_k_raw in bestks:
            best_k = int(best_k_raw)
            group_size = 5 * best_k
            p0, p1 = int(peaks[i]), int(peaks[i + group_size])
            out_len = int(round(RATIO * (p1 - p0)))
            tile_groups.append((i, best_k, p0, p1, out_len))
            total_out += out_len
            i += group_size
        tail_out_len = 0
        tail_start = 0
        if is_last:
            tail_start = int(peaks[i]) if i < peaks.size else n_local
            tail_out_len = int(round(RATIO * (n_local - tail_start)))
            total_out += tail_out_len
        y = np.empty(total_out, dtype=np.float64)
        if prefix:
            y[:prefix] = xs[:prefix]
        cursor = int(prefix)

        for gi, best_k, p0, p1, out_len in tile_groups:
            group_len = p1 - p0
            idx = gi + 5 * np.arange(best_k, dtype=np.int64)
            block_lens = (peaks[idx + 5] - peaks[idx]).astype(np.int64)
            ins_lens = np.asarray(v17._insert_lengths(block_lens, out_len), dtype=np.int64)
            S = group_len
            third_end = (peaks[idx + 3] - p0).astype(np.int64)
            shift = np.zeros(S, dtype=np.int64)
            np.add.at(shift, third_end, ins_lens)
            shift = np.cumsum(shift)
            gout = y[cursor:cursor + out_len]
            gout[np.arange(S, dtype=np.int64) + shift] = xs[p0:p1]
            cum = np.cumsum(ins_lens)
            cum_before = cum - ins_lens
            totalD = int(cum[-1])
            j = np.arange(totalD, dtype=np.int64) - np.repeat(cum_before, ins_lens)
            dst_i = np.repeat(third_end + cum_before, ins_lens) + j
            cs = (peaks[idx + 2] - p0).astype(np.int64)
            cyc_len = (peaks[idx + 3] - peaks[idx + 2]).astype(np.int64)
            drep = np.repeat(ins_lens, ins_lens)
            Lrep = np.repeat(cyc_len, ins_lens)
            csrep = np.repeat(cs, ins_lens)
            pos = np.zeros(totalD, dtype=np.float64)
            m = drep > 1
            pos[m] = j[m] * (Lrep[m] - 1.0) / (drep[m] - 1.0)
            left = np.floor(pos).astype(np.int64)
            frac = pos - left
            eq = drep == Lrep
            left[eq] = j[eq]; frac[eq] = 0.0
            left = np.clip(left, 0, Lrep - 1)
            right = np.minimum(left + 1, Lrep - 1)
            vals = xs[p0 + csrep + left] * (1.0 - frac) + xs[p0 + csrep + right] * frac
            gout[dst_i] = vals
            cursor += out_len
        if is_last:
            m = int(peaks.size - 1 - i)
            if m > 0:
                dups_tail = v17._dup_counts(m, RATIO)
                tail_parts = []
                for kk in range(i, i + m):
                    seg = xs[int(peaks[kk]):int(peaks[kk + 1])]
                    for _ in range(1 + int(dups_tail[kk - i])):
                        tail_parts.append(seg)
                tail_parts.append(xs[int(peaks[-1]):])
                natural_tail = np.concatenate(tail_parts)
            else:
                natural_tail = xs[tail_start:]
            tail_resampled = v17._resample_linear(natural_tail, tail_out_len)
            y[cursor:cursor + tail_out_len] = tail_resampled
            cursor += tail_out_len
            if cursor != total_out:
                raise RuntimeError("tile natural output length mismatch")
            allowed = target_total - out_start
            if y.size >= allowed:
                y = y[:allowed]
            else:
                y = np.pad(y, (0, allowed - y.size))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".tmp")
    y = np.ascontiguousarray(y, dtype="<f8")
    y.tofile(str(tmp)); os.replace(tmp, out_path)
    try:
        os.remove(payload)          # 计划/源切片已用完，释放磁盘
    except OSError:
        pass
    return {"payload": payload, "out_path": str(out_path), "frames": int(y.size),
            "seconds": time.perf_counter() - t0}


# ---------------------------------------------------------------------------
# 流式 cleanup：与 scipy.signal.sosfiltfilt(odd padding) 同定义
# ---------------------------------------------------------------------------
def _cleanup_sos_and_edge(lo, hi, fs):
    """同 v17.cleanup_band 的 SOS 设计，以及 sosfiltfilt 的默认 edge。"""
    nyq = fs / 2.0
    hp, lp = v17.cleanup_bounds(lo, hi, fs)
    if hp > 0.0 and lp < nyq:
        sos = signal.butter(4, [hp, lp], btype="bandpass", fs=fs, output="sos")
    elif hp > 0.0:
        sos = signal.butter(4, hp, btype="highpass", fs=fs, output="sos")
    elif lp < nyq:
        sos = signal.butter(4, lp, btype="lowpass", fs=fs, output="sos")
    else:
        sos = None
    if sos is None:
        return None, 0
    nsec = sos.shape[0]
    ntaps = 2 * nsec + 1 - min(int(np.sum(sos[:, 2] == 0)), int(np.sum(sos[:, 5] == 0)))
    return sos, 3 * ntaps                         # sosfiltfilt default edge (= ntaps*3)


def _cleanup_band_tiles(task):
    """对一个 band 的 raw tiles 执行真正的两遍流式 sosfiltfilt，写 clean band。"""
    t0 = time.perf_counter()
    raw_paths = [str(p) for p in task["raw_paths"]]
    out_path = Path(task["out_path"])
    fwd_path = Path(task["fwd_path"])
    lo, hi = float(task["lo"]), float(task["hi"]); fs = float(task["fs"])
    sizes = [Path(p).stat().st_size // 8 for p in raw_paths]
    total = int(sum(sizes))
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if total < 64:
        with open(out_path, "wb") as out:
            for p in raw_paths:
                out.write(Path(p).read_bytes())
        for p in raw_paths: os.remove(p)
        return {"frames": total, "seconds": time.perf_counter() - t0, "short": True}

    sos, edge = _cleanup_sos_and_edge(lo, hi, fs)
    zi0 = signal.sosfilt_zi(sos)
    if total <= edge:
        raise RuntimeError("band shorter than edge not expected for full track")

    # ---- forward pass over odd-extended signal, write ext output to fwd_path ----
    fwd_path.parent.mkdir(parents=True, exist_ok=True)
    state = None
    y_last = 0.0
    with open(fwd_path, "wb", buffering=0) as fw:
        for bi, p in enumerate(raw_paths):
            arr = np.fromfile(p, dtype="<f8", count=sizes[bi])
            parts = []
            if bi == 0:
                left_ext = 2.0 * arr[0] - arr[edge:0:-1]
                parts.append(left_ext)
            parts.append(arr)
            if bi == len(raw_paths) - 1:
                right_ext = 2.0 * arr[-1] - arr[-2:-(edge + 2):-1]
                parts.append(right_ext)
            block = parts[0] if len(parts) == 1 else np.concatenate(parts)
            if state is None:
                state = zi0 * block[0]
            fwd, state = signal.sosfilt(sos, block, zi=state)
            fwd.tofile(fw)
            y_last = float(fwd[-1])
            del arr, parts, block, fwd

    # ---- backward pass: read fwd ext in reverse-block order with state ----
    # 注意：必须按 forward 的同一分块边界（含 padding），反向读各自的输出块。
    # 重新计算 block 长度（左/右 padding 只影响首尾）。
    bls = []
    for bi, sz in enumerate(sizes):
        extra = 0
        if bi == 0: extra += edge
        if bi == len(sizes) - 1: extra += edge
        bls.append(sz + extra)
    starts = np.cumsum([0] + bls)

    state_b = zi0 * y_last
    with open(out_path, "wb") as fo:
        fo.truncate(total * 8)
    with open(fwd_path, "rb", buffering=0) as fr, open(out_path, "r+b", buffering=0) as fo:
        for bi in range(len(raw_paths) - 1, -1, -1):
            fr.seek(int(starts[bi]) * 8)
            yblk = np.fromfile(fr, dtype="<f8", count=int(bls[bi]))
            rev = np.ascontiguousarray(yblk[::-1])
            out_rev, state_b = signal.sosfilt(sos, rev, zi=state_b)
            w = out_rev[::-1]                       # final orientation of this block
            gs = int(starts[bi])
            a = max(gs, edge)
            b = min(gs + int(bls[bi]), edge + total)
            if b > a:
                piece = np.ascontiguousarray(w[a - gs:b - gs])
                fo.seek((a - edge) * 8)
                piece.tofile(fo)
            del yblk, rev, out_rev, w
    try:
        os.remove(fwd_path)
    except OSError:
        pass
    for p in raw_paths:
        try: os.remove(p)
        except OSError: pass
    return {"frames": total, "edge": edge, "seconds": time.perf_counter() - t0}


# ---------------------------------------------------------------------------
# 编排、合成、入口
# ---------------------------------------------------------------------------
def _run_dir(work_root):
    root = Path(work_root).resolve(); root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="v17tiled_", dir=str(root)))


def _scan_new_ready(ready_dir, seen):
    """读新出现的 band manifest；返回 [(manifest, path)]。"""
    out = []
    if not ready_dir.exists():
        return out
    for p in sorted(ready_dir.glob("ch*_k*.json")):
        s = str(p)
        if s in seen:
            continue
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        seen.add(s); out.append(m)
    return out


def stretch_signal_tiled(x, fs=48000.0, workdir=None, tile_seconds=TILE_SECONDS,
                         dispatchers=N_DECOMP, tile_workers=N_TILE, verbose=True):
    """48k 单/多声道数组的 2+4 流水线；返回与 stretch_signal 相同形状的 1.2×结果。

    这里只支持默认 V17：跳过 0–20 Hz、cleanup=True、keep_sub=False、ratio=1.2。
    """
    if abs(float(fs) - v17.FS_INTERNAL) > 1e-9:
        raise ValueError("tiled 内部域仅支持 48000 Hz")
    src = np.asarray(x, dtype="<f8")
    mono = src.ndim == 1
    src2 = src[:, None] if mono else src
    if src2.ndim != 2:
        raise ValueError("x must be 1-D or 2-D")
    m, nch = src2.shape
    target = int(round(RATIO * m))
    run_dir = _run_dir(workdir if workdir is not None else os.getcwd())
    tiles_dir = run_dir / "_stage" / "tiles"
    ready_dir = run_dir / "_stage" / "ready"
    ready_dir.mkdir(parents=True, exist_ok=True)
    tile_out_frames = int(round(RATIO * float(tile_seconds) * float(fs)))
    try:
        input_paths = []
        for ch in range(nch):
            p = run_dir / ("input_ch%d.f64" % ch)
            np.ascontiguousarray(src2[:, ch], dtype="<f8").tofile(str(p))
            input_paths.append(str(p))

        # ---------------- stage 1+2: 2 个分解 worker 与 4 个瓦片 worker 并行 --------
        seen = set(); manifests = []; active = set(); decomp_done = False
        tile_results = 0
        t0 = time.perf_counter()
        with ProcessPoolExecutor(max_workers=max(1, int(dispatchers))) as decp, \
             ProcessPoolExecutor(max_workers=max(1, int(tile_workers))) as tilep:
            for ch in range(nch):
                active.add(decp.submit(_decompose_channel, {
                    "ch": ch, "n": m, "fs": float(fs), "run_dir": str(run_dir),
                    "input_path": input_paths[ch], "tile_out_frames": tile_out_frames}))
            decomp_set = set(active)
            while active or not decomp_done:
                new = _scan_new_ready(ready_dir, seen)
                for man in new:
                    manifests.append(man)
                    for ti, rec in enumerate(man["tiles"]):
                        outpath = run_dir / "_stage" / "raw" / ("ch%d" % man["ch"]) / \
                                  ("k%02d" % man["k"]) / ("t%03d.f64" % ti)
                        active.add(tilep.submit(_render_tile, {
                            "payload": rec["payload"], "out_path": str(outpath)}))
                if not active:
                    break
                done, active = wait(active, timeout=0.05, return_when=FIRST_COMPLETED)
                for f in done:
                    if f in decomp_set:
                        info = f.result()
                        if verbose:
                            print("[tiled] decomp ch%d bands=%d %.2fs" %
                                  (info["ch"], info["bands"], info["seconds"]), file=sys.stderr)
                    else:
                        r = f.result(); tile_results += 1
                        if verbose and tile_results % 20 == 0:
                            print("[tiled] rendered tiles=%d latest=%.2fs" %
                                  (tile_results, r["seconds"]), file=sys.stderr)
                if len(done & decomp_set):
                    decomp_set -= done
                    if not decomp_set:
                        decomp_done = True
                        # 最后一次补扫 ready（进程退出前落盘的 manifest）
                        for man in _scan_new_ready(ready_dir, seen):
                            manifests.append(man)
                            for ti, rec in enumerate(man["tiles"]):
                                outpath = run_dir / "_stage" / "raw" / ("ch%d" % man["ch"]) / \
                                          ("k%02d" % man["k"]) / ("t%03d.f64" % ti)
                                active.add(tilep.submit(_render_tile, {
                                    "payload": rec["payload"], "out_path": str(outpath)}))
            if verbose:
                print("[tiled] stage1+2 wall %.3fs, bands=%d, tiles=%d" %
                      (time.perf_counter() - t0, len(manifests), tile_results), file=sys.stderr)

            # ---------------- stage 3: cleanup per band, streaming over raw tiles -------
            t1 = time.perf_counter()
            cfuts = {}
            # 分解池已空闲且全长数组已释放：按池大小加权轮转，让它们也来清 cleanup。
            pool_slots = ([decp] * max(1, int(dispatchers)) +
                          [tilep] * max(1, int(tile_workers)))
            if verbose:
                print("[tiled] cleanup workers=%d" % len(pool_slots), file=sys.stderr)
            for ci, man in enumerate(sorted(manifests, key=lambda q: (q["ch"], q["k"]))):
                ch = int(man["ch"]); k = int(man["k"])
                raw = [str(run_dir / "_stage" / "raw" / ("ch%d" % ch) / ("k%02d" % k) /
                           ("t%03d.f64" % ti)) for ti in range(len(man["tiles"]))]
                lo, hi = v17.band_edges(float(fs))[k], v17.band_edges(float(fs))[k + 1]
                cpool = pool_slots[ci % len(pool_slots)]
                cfuts[cpool.submit(_cleanup_band_tiles, {
                    "raw_paths": raw, "out_path": str(run_dir / "_stage" / "clean" /
                                                  ("ch%d_k%02d.f64" % (ch, k))),
                    "fwd_path": str(run_dir / "_stage" / "fwd" /
                                    ("ch%d_k%02d.f64" % (ch, k))),
                    "lo": float(lo), "hi": float(hi), "fs": float(fs)})] = (ch, k)
            clean_done = 0
            while cfuts:
                done, _ = wait(list(cfuts), timeout=0.5, return_when=FIRST_COMPLETED)
                for f in done:
                    ck = cfuts.pop(f)
                    r = f.result(); clean_done += 1
                    if verbose and clean_done % 10 == 0:
                        print("[tiled] cleaned bands=%d/%d" % (clean_done, len(manifests)),
                              file=sys.stderr)
            if verbose:
                print("[tiled] cleanup wall %.3fs" % (time.perf_counter() - t1), file=sys.stderr)

        # ---------------- stage 4: parent sum / RMS / EQ --------------------------------
        y_all = np.empty((target, nch), dtype=np.float64)
        for ch in range(nch):
            y = np.zeros(target, dtype=np.float64)
            for k in range(BAND0, len(v17.band_edges(float(fs))) - 1):
                p = run_dir / "_stage" / "clean" / ("ch%d_k%02d.f64" % (ch, k))
                b = np.fromfile(str(p), dtype="<f8")
                if b.size != target:
                    raise RuntimeError("clean band bad size %s: %d != %d" % (p, b.size, target))
                y += b
                del b
            xin = np.asarray(src2[:, ch], dtype=np.float64)
            rms_in = float(np.sqrt(np.mean(xin * xin))) if m else 0.0
            rms_raw = float(np.sqrt(np.mean(y * y))) if y.size else 0.0
            if rms_in > 0.0 and rms_raw > 0.0:
                y *= rms_in / rms_raw
            if verbose:
                print("  energy ch%d: in_rms=%.6f raw_out_rms=%.6f final_rms=%.6f" %
                      (ch, rms_in, rms_raw, float(np.sqrt(np.mean(y * y)))), file=sys.stderr)
            y_all[:, ch] = v17.apply_power_equalizer(y, float(fs))
            del y
        return y_all[:, 0].copy() if mono else y_all
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)


def process_wav_tiled(input_path, output_path, workers_decomp=N_DECOMP,
                      workers_tiles=N_TILE, tile_seconds=TILE_SECONDS,
                      workdir=None, verbose=True):
    """任意采样率 WAV→V17×1.2（时间分块流水线）→同采样率写出。"""
    data, fs_in = sf.read(input_path, always_2d=True)
    data = data.astype(np.float64)
    n, nch = data.shape
    target = int(round(RATIO * n)); fs_int = int(fs_in)
    if fs_int == int(v17.FS_INTERNAL):
        x48 = data; up = False
    else:
        gg = gcd(fs_int, int(v17.FS_INTERNAL))
        x48 = signal.resample_poly(data, int(v17.FS_INTERNAL)//gg, fs_int//gg, axis=0)
        up = True
    y48 = stretch_signal_tiled(x48, float(v17.FS_INTERNAL), workdir=workdir,
                               tile_seconds=tile_seconds, dispatchers=workers_decomp,
                               tile_workers=workers_tiles, verbose=verbose)
    if up:
        gg = gcd(int(v17.FS_INTERNAL), fs_int)
        yout = signal.resample_poly(y48, fs_int//gg, int(v17.FS_INTERNAL)//gg, axis=0)
        if len(yout) >= target: yout = yout[:target]
        else: yout = np.pad(yout, ((0, target-len(yout)), (0,0)))
        rms_in = np.sqrt(np.mean(data*data, axis=0)); rms_out = np.sqrt(np.mean(yout*yout, axis=0))
        yout *= np.divide(rms_in, rms_out, out=np.ones(nch), where=rms_out > 0)
    else:
        yout = y48
    peak = float(np.max(np.abs(yout))) if yout.size else 0.0
    subtype = "FLOAT" if peak > 1 else "PCM_24"
    sf.write(output_path, yout, fs_int, subtype=subtype)
    info = {"frames": len(yout), "fs": fs_int, "channels": nch, "peak": peak,
            "subtype": subtype, "path": str(output_path)}
    if verbose: print("written %s; subtype=%s; peak=%.6f" % (output_path, subtype, peak),
                      file=sys.stderr)
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description="V17 时间分块流水线（2 全长分解 + 4 tile workers）")
    ap.add_argument("input"); ap.add_argument("output")
    ap.add_argument("--workdir", default=None)
    ap.add_argument("--dispatchers", type=int, default=N_DECOMP)
    ap.add_argument("--tile-workers", type=int, default=N_TILE)
    ap.add_argument("--tile-seconds", type=float, default=TILE_SECONDS)
    args = ap.parse_args(argv)
    process_wav_tiled(args.input, args.output, args.dispatchers, args.tile_workers,
                      args.tile_seconds, args.workdir, verbose=True)


if __name__ == "__main__":
    main()
