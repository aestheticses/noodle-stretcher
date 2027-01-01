"""V21 第二阶段：外层低响度剪口分段 + 段内 V19 tile spool 流水线。

这一阶段只改“怎么执行”，不换 V20 的算法：
- 外层继承 ``long_cuts.plan_long_cuts``：首个目标 120 s，之后从上一个实际剪口递推
  +120 s；目标为中心的 60 s 窗找最低 RMS 1 s 粗窗（优先 < -18 dBFS），不达标换
  紧接的下一个 60 s；粗窗内找最低 RMS 0.2 s 细窗（优先 < -30 dBFS）；细窗内取
  mid=(L+R)/2 的最近跨零边界；剪口两侧保留总长 20 ms 的短重叠。
- 相邻段以剪口为中心、等功率 sin/cos 交叉淡化；首/末段只保留一侧重叠。
- 段内 V19 的事件计划（主声道过零、自然周期、累计误差选插删）仍按整个计划段
  计算一次，绝不按 tile 重选；tile 只消费已经固定的计划。
- tile 渲染流：整段 event plan -> 自然输出（按计划编辑）-> 残差带限重采样
  -> 零相位 cleanup/固定增益 -> 唯一的大区累加器。全段事件输出不一次性驻留。
- cleanup：低频大区（<= full_cleanup_max_rate）保留原 FFT cleanup 口径；
  较高大区把 WAV 的 float32 输出按 tile 落盘，用同一 Butterworth SOS 做
  带状态的双向滤波（前向 spool 后反向），不按 tile 重置状态、不在接缝硬切。
- 所有临时 spool 都落在本次运行专用目录，结束（含异常）清理。

当前范围：veryslow（旧名 standard / meticulous）/fast 两档、固定逐带增益、V19 联合核心；
veryslow 的静态后EQ按实际核心倍率使用最终多倍率表，fast 保留原有单倍率后EQ表；
输入 fs<44100 且 pitch>0 的条件升采样路径仍回退到 v21.process_wav（第一阶段）。V20 原默认
入口和第一阶段的 v21.process_wav 都不被替换。
"""
from __future__ import annotations

import argparse
import gc
import json
import math
import os
import shutil
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import numpy as np
import scipy.fft as _sfft
import scipy.signal as _sps
import soundfile as sf
from scipy.signal._signaltools import _output_len

from . import v17, v18, v19, v20, v21
from .long_cuts import plan_long_cuts
from .profiles import normalize_profile
from ..gpu import gpu2pipe


V21_TILED_WORKERS = int(os.environ.get("V21_TILED_WORKERS", "2"))
V21_TILE_SECONDS = float(os.environ.get("V21_TILE_SECONDS", "5.0"))
V21_FULL_CLEANUP_MAX_RATE = int(os.environ.get("V21_FULL_CLEANUP_MAX_RATE", "16000"))


def _profile_tables(profile, ratio=1.0):
    profile = normalize_profile(profile)
    if profile == "veryslow":
        return (v20.V20_BAND_EDGES, v20.V20_CORE_BAND_TARGET_FS,
                v20.V20_FIXED_GAINS, v20.v20_posteq_table_for_ratio(ratio))
    if profile == "fast":
        return (v20.V20_FAST_BAND_EDGES, v20.V20_FAST_BAND_TARGET_FS,
                v20.V20_FAST_FIXED_GAINS, v20.V20_FAST_POSTEQ_TABLE)
    raise ValueError("unknown V21 tiled profile: %r" % (profile,))


# ---------------------------------------------------------------------------
# 流式带限重采样（复现 v18._v18_resample_bandlimited_cached 的 resample_poly 口径）
# ---------------------------------------------------------------------------

def _polyphase_params(n_in, target):
    """与 v18._v18_resample_bandlimited_cached 相同的 Fraction/FIR/裁剪规则。

    返回 None 表示 Fraction 约成 1/1：原函数只做 copy + 截尾/尾部补零。
    """
    n_in = int(n_in)
    target = int(target)
    fr = Fraction(target, n_in).limit_denominator(2048)
    up, down = int(fr.numerator), int(fr.denominator)
    if up == 1 and down == 1:
        return None
    max_rate = max(up, down)
    key = (up, down)
    with v18._RESAMPLE_FIR_LOCK:
        h = v18._RESAMPLE_FIR_CACHE.get(key)
        if h is None:
            h = _sps.firwin(2 * 10 * max_rate + 1, 1.0 / max_rate,
                            window=("kaiser", 5.0))
            while len(v18._RESAMPLE_FIR_CACHE) >= v18._RESAMPLE_FIR_CACHE_MAX:
                v18._RESAMPLE_FIR_CACHE.popitem(last=False)
            v18._RESAMPLE_FIR_CACHE[key] = h
        else:
            v18._RESAMPLE_FIR_CACHE.move_to_end(key)
    half_len = 10 * max_rate
    h = h * up
    n_out = (n_in * up) // down + (1 if (n_in * up) % down else 0)
    n_pre_pad = down - half_len % down
    n_pre_remove = (half_len + n_pre_pad) // down
    n_post_pad = 0
    while _output_len(len(h) + n_pre_pad + n_post_pad, n_in, up, down) < n_out + n_pre_remove:
        n_post_pad += 1
    hp = np.concatenate([np.zeros(n_pre_pad, dtype=h.dtype), h,
                         np.zeros(n_post_pad, dtype=h.dtype)])
    return {"up": up, "down": down, "n_out": int(n_out),
            "n_pre_remove": int(n_pre_remove), "hp": hp,
            "post_pad": int(n_post_pad)}


def _polyphase_block(xw, x_lo, n0, nb, par):
    """从自然信号窗口 xw（从 x_lo 开始）算重采样输出的 [n0,n0+nb) 块。

    与 scipy.signal.resample_poly 的 upfirdn 差分方程一致；
    对 v18 里出现的 1/1 情形不走这里。
    """
    up, down = par["up"], par["down"]
    n_out, n_pre_remove, hp = par["n_out"], par["n_pre_remove"], par["hp"]
    nc = xw.shape[1]
    y = np.zeros((nb, nc), dtype=np.float64)
    n = np.arange(n0, n0 + nb, dtype=np.int64)
    ok = n < n_out
    if not np.any(ok):
        return y
    m = n[ok] + n_pre_remove
    md = m * down
    r = md % up
    i0 = (md // up) - x_lo
    lh = len(hp)
    qmax = (lh - 1) // up + 1
    yy = np.zeros((int(ok.sum()), nc), dtype=np.float64)
    nw = len(xw)
    for q in range(qmax):
        kk = r + q * up
        ii = i0 - q
        valid = (kk < lh) & (ii >= 0) & (ii < nw)
        if np.any(valid):
            yy[valid] += xw[ii[valid]] * hp[kk[valid]][:, None]
    y[ok] = yy
    return y


# ---------------------------------------------------------------------------
# V19 事件计划：整段一次；tile 只消费计划
# ---------------------------------------------------------------------------

def _plan_band_v19_joint(x, target_frames):
    """与 v19.stretch_band_v19_joint 相同的计划，但把“计划”和“装配”分开。

    计划使用完整频带 x 和完整目标 T；tile 绝不再选峰/重算累计误差。
    """
    N, nc = int(x.shape[0]), int(x.shape[1])
    T = int(target_frames)
    if T == N:
        return {"kind": "identity", "natural_len": N}
    if not np.any(x != 0.0):
        return {"kind": "zero", "natural_len": T}
    master = v19._dominant_channel(x)
    cz, _ = v18.zero_crossings(x[:, master])
    if cz.size < 4:
        return {"kind": "resample", "natural_len": N}
    rr = np.arange(0, int(cz.size) - 2, 2, dtype=np.int64)
    if rr.size == 0:
        return {"kind": "resample", "natural_len": N}
    anchors = cz[rr].astype(np.int64)
    ends = cz[rr + 2].astype(np.int64)
    periods = v19._local_cycle_lengths(x, anchors, ends, master)
    m = int(rr.size)
    if T > N:
        avg = np.mean(periods.astype(np.float64), axis=1)
        qlen = np.maximum(1, np.floor(avg + 0.5).astype(np.int64))
        desired_total = T - N
        inserted = 0
        counts = np.zeros(m, dtype=np.int64)
        for i in range(m):
            desired = float(desired_total) * float(anchors[i]) / float(N)
            lag = desired - float(inserted)
            q = int(qlen[i])
            k = 0
            while lag >= 0.5 * q:
                k += 1
                inserted += q
                lag -= q
            counts[i] = k
        if inserted == 0:
            return {"kind": "resample", "natural_len": N}
        return {"kind": "insert", "natural_len": N + int(inserted),
                "anchors": anchors, "ends": ends, "periods": periods,
                "qlen": qlen, "counts": counts}
    total_remove = N - T
    removed = 0
    skip = np.zeros(m, dtype=bool)
    for i in range(m):
        c = int(ends[i] - anchors[i])
        desired = float(total_remove) * (float(anchors[i]) + 0.5 * c) / float(N)
        if desired - float(removed) >= 0.5 * c:
            skip[i] = True
            removed += c
    if removed == 0:
        return {"kind": "resample", "natural_len": N}
    return {"kind": "delete", "natural_len": N - int(removed),
            "anchors": anchors, "ends": ends, "skip": skip}


def _plan_pieces(x, plan):
    """按 v19 的两个装配函数逐段产出自然输出（视图/小副本）。"""
    kind = plan["kind"]
    if kind in ("identity", "resample"):
        yield x
        return
    if kind == "zero":
        return
    N, nc = int(x.shape[0]), int(x.shape[1])
    anchors, ends = plan["anchors"], plan["ends"]
    if kind == "insert":
        counts, periods, qlen = plan["counts"], plan["periods"], plan["qlen"]
        cursor = 0
        for i in range(int(anchors.size)):
            k = int(counts[i])
            if k <= 0:
                continue
            z = int(anchors[i])
            if z > cursor:
                yield x[cursor:z]
            q = int(qlen[i])
            blk = np.empty((q, nc), dtype=np.float64)
            for ch in range(nc):
                cch = int(periods[i, ch])
                e = min(z + cch, N)
                if e <= z:
                    e = min(int(ends[i]), N)
                seg = x[z:e, ch]
                if seg.size == 0:
                    seg = x[z:min(z + max(1, int(ends[i] - z)), N), ch]
                blk[:, ch] = v19._resample_block_to(seg, q)
            for _ in range(k):
                yield blk
            cursor = z
        yield x[cursor:]
    else:  # delete
        skip = plan["skip"]
        cursor = 0
        for i in range(int(anchors.size)):
            if not bool(skip[i]):
                continue
            z = int(anchors[i])
            e = int(ends[i])
            if e <= cursor:
                continue
            if z < cursor:
                z = cursor
            if z > cursor:
                yield x[cursor:z]
            cursor = e
        yield x[cursor:]


def _iter_plan_chunks(x, plan, chunk_frames):
    """把自然输出合并成约 chunk_frames 的块。同一块缓冲会被复用。"""
    chunk_frames = max(1, int(chunk_frames))
    nc = int(x.shape[1])
    buf = np.empty((chunk_frames, nc), dtype=np.float64)
    fill = 0
    for p in _plan_pieces(x, plan):
        n = int(len(p))
        pos = 0
        while pos < n:
            take = min(chunk_frames - fill, n - pos)
            buf[fill:fill + take] = p[pos:pos + take]
            fill += take
            pos += take
            if fill == chunk_frames:
                yield buf
                fill = 0
    if fill:
        yield buf[:fill]


# ---------------------------------------------------------------------------
# 逐带 spool：自然 event 输出 -> 残差带限重采样 -> raw float32 频带 spool
# ---------------------------------------------------------------------------

def _write_direct_f32(chunks, raw_f, nc, target, pad_tail=True):
    written = 0
    for c in chunks:
        if written >= target:
            break
        take = min(int(len(c)), target - written)
        if take > 0:
            raw_f.write(np.ascontiguousarray(c[:take], dtype="<f4").tobytes())
            written += take
    if written < target and pad_tail:
        zchunk = np.zeros((min(262144, target - written), nc), dtype="<f4")
        while written < target:
            n = min(len(zchunk), target - written)
            raw_f.write(zchunk[:n].tobytes())
            written += n
    return written


def _write_raw_band_spool(x, plan, target, raw_path, natural_path,
                          chunk_frames, nc):
    """生成单带最终 raw（重采样后）float32 spool；返回轻量统计。

    若 Fraction 约成 1/1（v18 原函数仅复制+裁/补零）或 natural==target，
    直接从装配块写 raw，不落自然盘；只有确需 polyphase 时才写自然 f64 spool。
    """
    target = int(target)
    nlen = int(plan["natural_len"])
    st = {"render_chunks": 0, "natural_bytes": 0,
          "resample_mode": "identity", "raw_bytes": int(target * nc * 4)}
    raw_path = str(raw_path)
    natural_path = str(natural_path)
    with open(raw_path, "wb", buffering=1024 * 1024) as raw_f:
        if plan["kind"] == "zero":
            z = np.zeros((min(262144, max(1, target)), nc), dtype="<f4")
            left = target
            while left > 0:
                n = min(left, len(z))
                raw_f.write(z[:n].tobytes())
                left -= n
            return st
        chunks = _iter_plan_chunks(x, plan, chunk_frames)
        if nlen == target:
            st["resample_mode"] = "identity"
            for c in chunks:
                st["render_chunks"] += 1
                raw_f.write(np.ascontiguousarray(c, dtype="<f4").tobytes())
        else:
            par = _polyphase_params(nlen, target)
            if par is None:
                # v18 中原函数会 copy，再截到 target 或尾部补 0。
                st["resample_mode"] = "crop_pad"
                for c in chunks:
                    st["render_chunks"] += 1
                    if st.get("_written", 0) < target:
                        left = target - st.get("_written", 0)
                        take = min(left, len(c))
                        if take > 0:
                            raw_f.write(np.ascontiguousarray(c[:take], dtype="<f4").tobytes())
                            st["_written"] = st.get("_written", 0) + take
                written = st.pop("_written", 0)
                if written < target:
                    z = np.zeros((min(262144, target - written), nc), dtype="<f4")
                    while written < target:
                        n = min(len(z), target - written)
                        raw_f.write(z[:n].tobytes())
                        written += n
            else:
                st["resample_mode"] = "polyphase"
                with open(natural_path, "wb", buffering=1024 * 1024) as nf:
                    nw = 0
                    for c in chunks:
                        st["render_chunks"] += 1
                        nf.write(np.ascontiguousarray(c, dtype="<f8").tobytes())
                        nw += int(len(c))
                    st["natural_bytes"] = int(nw * nc * 8)
                if nw != nlen:
                    raise RuntimeError("natural band length mismatch %d != %d" % (nw, nlen))
                up, down = par["up"], par["down"]
                n_out, npre, hp = par["n_out"], par["n_pre_remove"], par["hp"]
                qmax = (len(hp) - 1) // up + 1
                with open(natural_path, "rb", buffering=1024 * 1024) as nf:
                    for n0 in range(0, target, chunk_frames):
                        nb = min(chunk_frames, target - n0)
                        m0 = n0 + npre
                        m1 = n0 + nb - 1 + npre
                        i0_first = (m0 * down) // up
                        i0_last = (m1 * down) // up
                        lo = max(0, int(i0_first) - (qmax - 1))
                        hi = min(nlen - 1, int(i0_last))
                        if hi < lo:
                            blk = np.zeros((nb, nc), dtype=np.float64)
                        else:
                            nf.seek(lo * nc * 8)
                            got = nf.read((hi - lo + 1) * nc * 8)
                            if len(got) != (hi - lo + 1) * nc * 8:
                                raise RuntimeError("natural spool short read")
                            xw = np.frombuffer(got, dtype="<f8").reshape(hi - lo + 1, nc)
                            blk = _polyphase_block(xw, lo, n0, nb, par)
                        raw_f.write(np.ascontiguousarray(blk, dtype="<f4").tobytes())
                try:
                    os.unlink(natural_path)
                except OSError:
                    pass
        raw_f.flush()
    if os.path.getsize(raw_path) != target * nc * 4:
        raise RuntimeError("raw band spool size mismatch: %d != %d" %
                           (os.path.getsize(raw_path), target * nc * 4))
    return st


# ---------------------------------------------------------------------------
# 跨 tile 连续的零相位 cleanup（高采样率大区）
# ---------------------------------------------------------------------------

def _read_raw_col(raw_f, start, count, nc, ch):
    raw_f.seek(int(start) * nc * 4)
    got = raw_f.read(int(count) * nc * 4)
    if len(got) != int(count) * nc * 4:
        raise RuntimeError("raw spool short read at %d" % int(start))
    return np.frombuffer(got, dtype="<f4").reshape(int(count), nc)[:, ch]


def _stateful_cleanup_band(raw_path, fwd_path, Tds, nc, lo, hi, fsb,
                           sos, edge, gain, acc, lock,
                           chunk_frames):
    """同一 v18 FFT cleanup 的零相位 SOS 滤波，按通道跨 tile 续接。

    边界采用与 _fft_cleanup_cpu_cached 相同的奇数镜像 pad（pad=4096 或 edge）。
    forward 结果落 f64 spool，再反向带状态滤波并裁掉 pad，写回 zone 累加器。
    """
    Tds = int(Tds)
    del lo, hi, fsb
    pad = min(max(int(edge), 4096), max(0, Tds // 4))
    M = Tds + 2 * pad
    st = {"fwd_bytes": int(M * nc * 8), "tiles": 0}
    with open(raw_path, "rb", buffering=1024 * 1024) as rf:
        first_all = _read_raw_col_raw(rf, 0, pad + 1, nc)
        last_all = _read_raw_col_raw(rf, Tds - pad - 1, pad + 1, nc)
        for ch in range(nc):
            x0 = first_all[:, ch]
            xlast = last_all[:, ch]
            prefix = np.float32(2.0) * x0[0] - x0[1:pad + 1][::-1]
            suffix = np.float32(2.0) * xlast[-1] - xlast[:-1][::-1]
            zi = np.zeros((sos.shape[0], 2), dtype=np.float64)
            with open(fwd_path, "wb", buffering=1024 * 1024) as fwd:
                y, zi = _sps.sosfilt(sos, prefix.astype(np.float64), zi=zi)
                fwd.write(np.ascontiguousarray(y, dtype="<f8").tobytes())
                pos = 0
                while pos < Tds:
                    n = min(chunk_frames, Tds - pos)
                    xb = _read_raw_col(rf, pos, n, nc, ch).astype(np.float64)
                    y, zi = _sps.sosfilt(sos, xb, zi=zi)
                    fwd.write(np.ascontiguousarray(y, dtype="<f8").tobytes())
                    pos += n
                    st["tiles"] += 1
                y, zi = _sps.sosfilt(sos, suffix.astype(np.float64), zi=zi)
                fwd.write(np.ascontiguousarray(y, dtype="<f8").tobytes())
                st["tiles"] += 1
                if fwd.tell() != M * 8:
                    raise RuntimeError("forward spool size mismatch %d != %d" % (fwd.tell(), M * 8))
            with open(fwd_path, "rb", buffering=1024 * 1024) as fw:
                end = M
                zi = np.zeros((sos.shape[0], 2), dtype=np.float64)
                while end > 0:
                    start = max(0, end - chunk_frames)
                    cnt = end - start
                    fw.seek(start * 8)
                    got = fw.read(cnt * 8)
                    if len(got) != cnt * 8:
                        raise RuntimeError("forward spool short read at %d" % start)
                    rev = np.frombuffer(got, dtype="<f8").copy()[::-1]
                    y, zi = _sps.sosfilt(sos, rev, zi=zi)
                    orig = y[::-1]
                    plo = max(start, pad)
                    phi = min(end, pad + Tds)
                    if phi > plo:
                        vals = orig[(plo - start):(phi - start)]
                        # 与 v19 的 yclean_all[:,ch]=cleaned.astype(float64) 相同：
                        # cleanup 返回值先落 float32，再由调用方转 float64 并乘固定增益。
                        add = vals.astype(np.float32).astype(np.float64) * gain
                        with lock:
                            acc[(plo - pad):(phi - pad), ch] += add
                    end = start
                st["tiles"] += 1
    return st


def _read_raw_col_raw(raw_f, start, count, nc):
    raw_f.seek(int(start) * nc * 4)
    got = raw_f.read(int(count) * nc * 4)
    if len(got) != int(count) * nc * 4:
        raise RuntimeError("raw spool short read at %d" % int(start))
    return np.frombuffer(got, dtype="<f4").reshape(int(count), nc)


# ---------------------------------------------------------------------------
# V21 tiled 核心（返回 high, low，与 v19/v20/v21 第一阶段的接口一致）
# ---------------------------------------------------------------------------

def _stretch_signal_v21_tiled_impl(data, fs, target_frames, verbose=False,
                                   workers=None, profile="veryslow",
                                   tile_seconds=None, full_cleanup_max_rate=None,
                                   spool_parent=None, stats_out=None):
    profile = normalize_profile(profile)
    t_all = time.perf_counter()
    data = np.asarray(data, dtype=np.float64)
    if data.ndim != 2:
        raise ValueError("data must be 2-D")
    N, nc = int(data.shape[0]), int(data.shape[1])
    if nc not in (1, 2):
        raise ValueError("V21 tiled currently supports 1-2 channels")
    T = int(target_frames)
    if T < 1:
        raise ValueError("target_frames must be >=1")
    core_ratio = float(T) / float(N)
    edges, band_target_fs, fixed_gains, posteq_table = _profile_tables(
        profile, core_ratio)
    if fixed_gains is None:
        raise ValueError("V21 tiled requires the fixed calibration gains of veryslow/fast")
    last = len(edges) - 1
    if workers is None:
        workers = V21_TILED_WORKERS
    workers = max(1, min(int(workers), last - 1))
    if tile_seconds is None:
        tile_seconds = V21_TILE_SECONDS
    tile_seconds = float(tile_seconds)
    if not math.isfinite(tile_seconds) or tile_seconds <= 0.0:
        raise ValueError("tile_seconds must be positive")
    if full_cleanup_max_rate is None:
        full_cleanup_max_rate = V21_FULL_CLEANUP_MAX_RATE
    full_cleanup_max_rate = int(full_cleanup_max_rate)
    t0 = time.perf_counter()
    freqs = np.fft.rfftfreq(N, 1.0 / float(fs))
    df = gpu2pipe.STANDARD_BAND_FS / float(N)
    widths = v19._v19_transition_widths(edges, df, ratio=core_ratio)
    nyq = float(fs) / 2.0
    Xs = []
    low_out = np.empty((T, nc), dtype=np.float64)
    for ch in range(nc):
        xch = data[:, ch]
        X = _sfft.rfft(xch)
        h = v17._highpass_mask(freqs, edges[1], df, nyq, widths[1])
        zp = _sfft.irfft(X * h, n=N)
        Xs.append(X)
        low = xch - zp
        low_out[:, ch] = v17._resample_linear(low, T)
        del h, low, zp
    fs_i = int(round(float(fs)))
    accs = {}
    acc_locks = {}
    raw_tfs = set(int(round(float(x))) for x in np.asarray(band_target_fs).tolist())
    for tf0 in sorted(raw_tfs):
        tf = min(fs_i, tf0)
        mstep = (fs_i // tf) if (tf > 0 and fs_i % tf == 0) else 0
        if mstep > 1:
            Tds = (T + mstep - 1) // mstep
        elif mstep == 1:
            Tds = T
        else:
            Tds = max(1, int(round(T * (tf / float(fs)))))
        accs[tf] = np.zeros((Tds, nc), dtype=np.float64)
        acc_locks[tf] = threading.Lock()
    spool_root = Path(tempfile.mkdtemp(prefix=".v21t_tile_", dir=spool_parent))
    stat_rows = []
    try:
        def worker(w):
            loc = {"bands_processed": 0, "render_chunks": 0,
                   "raw_bytes": 0, "natural_bytes": 0,
                   "resample_polyphase_bands": 0, "resample_crop_pad_bands": 0,
                   "cleanup_full_bands": 0, "cleanup_stateful_bands": 0,
                   "cleanup_passthrough_bands": 0, "cleanup_fwd_bytes": 0,
                   "cleanup_fwd_tiles": 0}
            raw_path = spool_root / ("w%d.raw.f32" % w)
            natural_path = spool_root / ("w%d.natural.f64" % w)
            fwd_path = spool_root / ("w%d.fwd.f64" % w)
            cleanup_cache = {}
            for k in range(1 + w, last, workers):
                hlo = v17._highpass_mask(freqs, edges[k], df, nyq, widths[k])
                hhi = v17._highpass_mask(freqs, edges[k + 1], df, nyq, widths[k + 1])
                hlo -= hhi
                del hhi
                bands = np.empty((N, nc), dtype=np.float64)
                for ch in range(nc):
                    bands[:, ch] = _sfft.irfft(Xs[ch] * hlo, n=N)
                del hlo
                if np.any(bands != 0.0):
                    tf = fs_i
                    tf = min(fs_i, int(round(float(band_target_fs[k - 1]))))
                    tf = int(round(float(tf)))
                    mstep = (fs_i // tf) if (tf > 0 and fs_i % tf == 0) else 0
                    if mstep > 1:
                        Tds = (T + mstep - 1) // mstep
                    elif mstep == 1:
                        Tds = T
                    else:
                        Tds = max(1, int(round(T * (tf / float(fs)))))
                    if tf != fs_i:
                        if mstep > 1:
                            bands_ds = np.ascontiguousarray(bands[::mstep])
                        else:
                            ratio = tf / float(fs)
                            Nds = max(1, int(round(N * ratio)))
                            bands_ds = np.empty((Nds, nc), dtype=np.float64)
                            for ch in range(nc):
                                bands_ds[:, ch] = v18._v18_resample_bandlimited_cached(
                                    bands[:, ch], Nds)
                    else:
                        bands_ds = bands
                    if np.any(bands_ds != 0.0):
                        lo, hi = edges[k], edges[k + 1]
                        plan = _plan_band_v19_joint(bands_ds, Tds)
                        chunk_frames = max(1, int(round(tile_seconds * tf)))
                        if verbose:
                            print("[v21t] band %d/%d tf=%d in=%d target=%d plan=%s "
                                  "tile=%d" % (k, last - 1, tf, len(bands_ds), Tds,
                                               plan["kind"], chunk_frames),
                                  file=sys.stderr, flush=True)
                        ps = _write_raw_band_spool(
                            bands_ds, plan, Tds, raw_path, natural_path,
                            chunk_frames, nc)
                        loc["render_chunks"] += int(ps.get("render_chunks", 0))
                        loc["raw_bytes"] += int(ps.get("raw_bytes", 0))
                        loc["natural_bytes"] += int(ps.get("natural_bytes", 0))
                        mode = ps.get("resample_mode")
                        if mode == "polyphase":
                            loc["resample_polyphase_bands"] += 1
                        elif mode == "crop_pad":
                            loc["resample_crop_pad_bands"] += 1
                        gain = float(fixed_gains[k - 1])
                        sos, edge = gpu2pipe._cleanup_sos_and_edge(lo, hi, tf)
                        if sos is None or edge == 0 or Tds < 64:
                            raw_arr = np.fromfile(str(raw_path), dtype="<f4",
                                                  count=Tds * nc).reshape(Tds, nc)
                            with acc_locks[tf]:
                                for ch in range(nc):
                                    accs[tf][:, ch] += raw_arr[:, ch].astype(np.float64) * gain
                            del raw_arr
                            loc["cleanup_passthrough_bands"] += 1
                        elif tf <= full_cleanup_max_rate:
                            raw_arr = np.fromfile(str(raw_path), dtype="<f4",
                                                  count=Tds * nc).reshape(Tds, nc)
                            with acc_locks[tf]:
                                for ch in range(nc):
                                    cleaned, _ = v18._fft_cleanup_cpu_cached(
                                        raw_arr[:, ch], lo, hi, tf, cleanup_cache)
                                    accs[tf][:, ch] += cleaned.astype(np.float64) * gain
                            del raw_arr
                            loc["cleanup_full_bands"] += 1
                        else:
                            cs = _stateful_cleanup_band(
                                str(raw_path), str(fwd_path), Tds, nc, lo, hi, tf,
                                sos, edge, gain, accs[tf], acc_locks[tf],
                                chunk_frames)
                            loc["cleanup_fwd_bytes"] += int(cs.get("fwd_bytes", 0))
                            loc["cleanup_fwd_tiles"] += int(cs.get("tiles", 0))
                            loc["cleanup_stateful_bands"] += 1
                    if bands_ds is not bands:
                        del bands_ds
                del bands
                loc["bands_processed"] += 1
                if verbose and (k == 1 or k == last - 1 or k % 8 == 0):
                    print("[v21t] w%d band %d/%d done %.1fs" %
                          (w, k, last - 1, time.perf_counter() - t0),
                          file=sys.stderr, flush=True)
            return loc

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(worker, w) for w in range(workers)]
            stat_rows = [f.result() for f in futs]
    finally:
        shutil.rmtree(str(spool_root), ignore_errors=True)
    totals = {}
    for row in stat_rows:
        for key, val in row.items():
            totals[key] = totals.get(key, 0) + val
    if verbose:
        print("[v21t] parallel bands done workers=%d elapsed=%.1fs" %
              (workers, time.perf_counter() - t0), file=sys.stderr, flush=True)
    acc = np.zeros((T, nc), dtype=np.float64)
    for tf in sorted(accs.keys()):
        a = accs[tf]
        if tf == fs_i:
            acc += a
        else:
            for ch in range(nc):
                acc[:, ch] += v18._v18_resample_bandlimited_cached(a[:, ch], T)
    accs.clear()
    high = np.empty_like(acc)
    for ch in range(nc):
        rms_in = float(np.sqrt(np.mean(data[:, ch] * data[:, ch])))
        rms_raw = float(np.sqrt(np.mean(acc[:, ch] * acc[:, ch])))
        if rms_in > 0.0 and rms_raw > 0.0:
            acc[:, ch] *= rms_in / rms_raw
        if posteq_table is not None:
            high[:, ch] = v19._apply_posteq_table(acc[:, ch], fs, posteq_table)
        else:
            high[:, ch] = gpu2pipe._apply_power_equalizer_cpu_gpu_style(acc[:, ch], fs)
    del acc
    elapsed = time.perf_counter() - t_all
    if stats_out is not None:
        stats_out.update(totals)
        stats_out.update({
            "workers": workers, "tile_seconds": tile_seconds,
            "full_cleanup_max_rate": full_cleanup_max_rate,
            "tile_elapsed_s": round(elapsed, 3),
        })
    return high, low_out


def stretch_signal_v21_tiled_components(data, fs, target_frames, verbose=False,
                                        workers=None, profile="veryslow",
                                        tile_seconds=None,
                                        full_cleanup_max_rate=None,
                                        spool_parent=None, stats_out=None):
    return _stretch_signal_v21_tiled_impl(
        data, fs, target_frames, verbose=verbose, workers=workers, profile=profile,
        tile_seconds=tile_seconds, full_cleanup_max_rate=full_cleanup_max_rate,
        spool_parent=spool_parent, stats_out=stats_out)


# ---------------------------------------------------------------------------
# 段渲染 + 外层剪口 + 全局流式合并
# ---------------------------------------------------------------------------

def _render_segment_tiled(data, fs_int, ratio, pitch_semitones, profile,
                          tile_seconds, workers, full_cleanup_max_rate,
                          spool_parent, verbose=False, stats_out=None):
    """镜像 v18._render_full_array，只把核心换成 V21 tiled。"""
    n = int(data.shape[0])
    nc = int(data.shape[1])
    plan = v17.plan_controls(n, fs_int, ratio, pitch_semitones)
    if verbose:
        print("[v21t] seg plan fs=%d frames=%d channels=%d ratio=%.12g "
              "pitch=%+.12g target=%d core=%d" %
              (fs_int, n, nc, plan.duration_factor, plan.pitch_semitones,
               plan.frames_out, plan.frames_core), file=sys.stderr, flush=True)
    if plan.needs_core:
        high_core, low_core = stretch_signal_v21_tiled_components(
            data, fs_int, plan.frames_core, verbose=verbose, workers=workers,
            profile=profile, tile_seconds=tile_seconds,
            full_cleanup_max_rate=full_cleanup_max_rate,
            spool_parent=spool_parent, stats_out=stats_out)
    else:
        if plan.needs_pitch_resample:
            high_core, low_core = gpu2pipe._split_identity_components(data, fs_int)
        else:
            high_core = low_core = None
    if plan.needs_pitch_resample:
        high_out = v17._resample_bandlimited_to_frames(high_core, plan.frames_out, axis=0)
        low_out = v17._resample_bandlimited_to_frames(low_core, plan.frames_out, axis=0)
        rms_in = np.sqrt(np.mean(data * data, axis=0))
        rms_out = np.sqrt(np.mean(high_out * high_out, axis=0))
        g = np.divide(rms_in, rms_out, out=np.ones(nc), where=rms_out > 0)
        high_out *= g
        y_out = high_out + low_out
        del high_out, low_out
    else:
        if plan.needs_core:
            y_out = high_core + low_core
            del high_core, low_core
        else:
            y_out = data.copy()
    if y_out.shape[0] != plan.frames_out:
        raise RuntimeError("output frames mismatch")
    return y_out, plan


def _outer_segments(N, frames_out, cut_plan):
    """按 long_cuts 的零交叉剪口和 xfade_samples 构造互相重叠的输入/输出区间。"""
    recs = [c for c in cut_plan.get("cuts", [])
            if c.get("zero_cross_ok", False) and 0 < int(c["zero_cross_sample"]) < int(N)]
    records = []
    cuts = []
    lefts = []
    rights = []
    for c in recs:
        xf = int(c.get("xfade_samples", 0))
        if xf < 2:
            xf = 2
        left = xf // 2
        right = xf - left
        cut = int(c["zero_cross_sample"])
        cuts.append(cut)
        lefts.append(left)
        rights.append(right)
        records.append(c)
    bounds = [0] + cuts + [int(N)]
    S = len(bounds) - 1
    segs = []
    ratio = frames_out / float(N)
    for i in range(S):
        a = int(bounds[i]) - (lefts[i - 1] if i > 0 else 0)
        b = int(bounds[i + 1]) + (rights[i] if i < S - 1 else 0)
        a = max(0, a)
        b = min(int(N), b)
        if b <= a:
            raise RuntimeError("invalid outer segment [%d,%d)" % (a, b))
        oi0 = int(round(a * ratio))
        oi1 = int(round(b * ratio))
        segs.append({"index": i + 1, "input_start": a, "input_end": b,
                     "out_start": oi0, "out_end": oi1,
                     "frames": oi1 - oi0})
    if S == 1:
        segs[0]["out_start"], segs[0]["out_end"] = 0, int(frames_out)
        segs[0]["frames"] = int(frames_out)
    return segs, cuts, records


def process_wav(input_path, output_path, ratio=1.2, pitch_semitones=0.0,
                verbose=True, output_format="flac", profile="veryslow",
                workers=None, tile_seconds=None, full_cleanup_max_rate=None,
                outer_cut_params=None, keep_temp=False):
    """V21 第二阶段整文件入口：低响度剪口外层分段 + 段内 tile spool。"""
    profile = normalize_profile(profile)
    t_all = time.perf_counter()
    if output_format not in ("flac", "opus", "aac"):
        raise ValueError("output_format must be flac/opus/aac")
    info = sf.info(str(input_path))
    fs = int(info.samplerate)
    N = int(info.frames)
    nch = int(info.channels)
    if nch not in (1, 2):
        raise ValueError("V21 tiled currently supports 1-2 channels")
    # 低频条件升采样路径仍交给第一阶段（该路径很少见，先保证不回退音质/行为）。
    if v17.should_upsample_input(fs, pitch_semitones):
        out = v21.process_wav(input_path, output_path, ratio=ratio,
                              pitch_semitones=pitch_semitones, verbose=verbose,
                              output_format=output_format, profile=profile)
        out["outer_segmentation"] = False
        out["stage2_fallback"] = "fs<44100_and_pitch>0 -> v21 stage1 input upsample"
        return out
    if workers is None:
        workers = V21_TILED_WORKERS
    if tile_seconds is None:
        tile_seconds = V21_TILE_SECONDS
    if full_cleanup_max_rate is None:
        full_cleanup_max_rate = V21_FULL_CLEANUP_MAX_RATE
    out_path = Path(output_path).resolve()
    out_dir = out_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    gplan = v17.plan_controls(N, fs, ratio, pitch_semitones)
    M = int(gplan.frames_out)
    cut_plan = plan_long_cuts(str(input_path), **(outer_cut_params or {}))
    segs, cuts, cut_recs = _outer_segments(N, M, cut_plan)
    S = len(segs)
    overlaps = [segs[i]["out_end"] - segs[i + 1]["out_start"] for i in range(S - 1)]
    for i, ov in enumerate(overlaps):
        if ov <= 0 or ov >= min(segs[i]["frames"], segs[i + 1]["frames"]):
            raise RuntimeError("invalid output overlap at cut %d: %d" % (i + 1, ov))
    run_dir = Path(tempfile.mkdtemp(prefix=".noodle_v21t_", dir=str(out_dir)))
    spool_path = run_dir / "assembled.f32"
    # 用带缓冲的普通文件顺序写整首 float32；不 mmap，不把整首放内存。
    out_f = open(spool_path, "w+b", buffering=1024 * 1024)
    if verbose:
        print("[v21t] outer cuts=%d segments=%d fs=%d frames=%d target=%d "
              "tile_workers=%d tile_seconds=%.3f full_cleanup<=%d" %
              (len(cuts), S, fs, N, M, workers, tile_seconds,
               full_cleanup_max_rate), file=sys.stderr, flush=True)
        for s in segs:
            print("[v21t] seg %d/%d in[%d,%d) out[%d,%d) frames=%d" %
                  (s["index"], S, s["input_start"], s["input_end"],
                   s["out_start"], s["out_end"], s["frames"]),
                  file=sys.stderr, flush=True)
    state = {"emitted": 0, "peak": 0.0}
    tile_totals = {}

    def emit(arr):
        """顺序写入 float32 spool；按256k帧分块，不一次性转整首。"""
        arr = np.asarray(arr)
        pos = 0
        n = int(len(arr))
        while pos < n:
            take = min(262144, n - pos)
            c32 = np.ascontiguousarray(arr[pos:pos + take], dtype="<f4")
            if c32.size:
                pk = float(np.max(np.abs(c32)))
                if pk > state["peak"]:
                    state["peak"] = pk
            out_f.write(c32.tobytes())
            state["emitted"] += int(take)
            pos += take

    def merge_stats(st):
        if st:
            for key, val in st.items():
                if key in ("workers", "tile_seconds", "full_cleanup_max_rate"):
                    tile_totals[key] = val
                else:
                    tile_totals[key] = tile_totals.get(key, 0) + val

    seg_infos = []
    src = sf.SoundFile(str(input_path), "r")
    try:
        carry = None
        for i, s in enumerate(segs):
            t_seg = time.perf_counter()
            n_in = int(s["input_end"] - s["input_start"])
            src.seek(int(s["input_start"]))
            data = src.read(n_in, dtype="float64", always_2d=True)
            if data.shape[0] != n_in or data.shape[1] != nch:
                raise RuntimeError("input segment read mismatch seg=%d" % (i + 1))
            m = int(s["frames"])
            st = {}
            y, plan = _render_segment_tiled(
                data, fs, float(m) / float(n_in), pitch_semitones, profile,
                float(tile_seconds), workers, int(full_cleanup_max_rate),
                str(run_dir), verbose=verbose, stats_out=st)
            merge_stats(st)
            del data
            if S == 1:
                emit(y)
            elif i == 0:
                mr = overlaps[0]
                if len(y) > mr:
                    emit(y[:-mr])
                carry = y[-mr:].copy()
            elif i < S - 1:
                ml = int(len(carry))
                mr = int(overlaps[i])
                if len(y) <= ml + mr:
                    raise RuntimeError("segment output shorter than overlaps seg=%d" % (i + 1))
                # 只对重叠区做等功率 crossfade，中间未重叠的输出原样写出。
                t1 = (np.arange(ml, dtype=np.float64) + 0.5) / float(ml)
                w = 0.5 * math.pi * t1
                emit(carry * np.cos(w)[:, None] + y[:ml] * np.sin(w)[:, None])
                emit(y[ml:len(y) - mr])
                carry = y[-mr:].copy() if mr > 0 else None
            else:
                ml = int(len(carry))
                if len(y) < ml:
                    raise RuntimeError("last segment shorter than overlap")
                w = 0.5 * math.pi * ((np.arange(ml, dtype=np.float64) + 0.5) / float(ml))
                emit(carry * np.cos(w)[:, None] + y[:ml] * np.sin(w)[:, None])
                emit(y[ml:])
            seg_infos.append(dict(s, elapsed_s=round(time.perf_counter() - t_seg, 3),
                                  actual_ratio=float(plan.actual_duration_factor),
                                  core_frames=int(plan.frames_core)))
            if verbose:
                print("[v21t] seg %d/%d done %.1fs" %
                      (i + 1, S, time.perf_counter() - t_seg), file=sys.stderr, flush=True)
            del y, plan
            gc.collect()
    except BaseException:
        try:
            out_f.close()
        except Exception:
            pass
        if not keep_temp:
            shutil.rmtree(str(run_dir), ignore_errors=True)
        raise
    finally:
        src.close()
    try:
        out_f.flush()
        if state["emitted"] < M:
            z = np.zeros((min(262144, M - state["emitted"]), nch), dtype="<f4")
            while state["emitted"] < M:
                n = min(len(z), M - state["emitted"])
                out_f.write(z[:n].tobytes())
                state["emitted"] += n
        elif state["emitted"] > M:
            raise RuntimeError("merged output longer than target: %d > %d" %
                               (state["emitted"], M))
        out_f.flush()
        out_f.truncate(M * nch * 4)
        out_f.seek(0)
        pre = float(state["peak"])
        norm_gain = 1.0 / pre if pre > 1.0 else 1.0
        post = pre * norm_gain if pre > 1.0 else pre
        block = 262144
        if output_format == "flac":
            with sf.SoundFile(str(out_path), "w", samplerate=fs, channels=nch,
                              format="FLAC", subtype="PCM_24") as sink:
                left = M
                while left > 0:
                    n = min(block, left)
                    c32 = np.frombuffer(out_f.read(n * nch * 4), dtype="<f4").reshape(n, nch)
                    sink.write(c32.astype(np.float64) * norm_gain)
                    left -= n
        else:
            from ..export.audio import PCMStreamEncoder
            with PCMStreamEncoder(str(out_path), output_format, fs, nch) as enc:
                left = M
                while left > 0:
                    n = min(block, left)
                    c32 = np.frombuffer(out_f.read(n * nch * 4), dtype="<f4").reshape(n, nch)
                    enc.write(c32.astype(np.float64) * norm_gain)
                    left -= n
                enc.finish()
    finally:
        try:
            out_f.close()
        except Exception:
            pass
        if not keep_temp:
            shutil.rmtree(str(run_dir), ignore_errors=True)
    wall = time.perf_counter() - t_all
    out_info = {
        "frames": int(M), "fs": int(fs), "channels": int(nch),
        "device": "cpu_v21_tiled_spool", "stage": "v21_stage2_tile_spool",
        "profile": profile, "input_fs": int(fs), "input_frames": int(N),
        "ratio": float(gplan.duration_factor),
        "pitch_semitones": float(gplan.pitch_semitones),
        "actual_duration_factor": gplan.actual_duration_factor,
        "actual_pitch_semitones": gplan.actual_pitch_semitones,
        "core_ratio": gplan.core_ratio, "core_frames": int(gplan.frames_core),
        "pre_normalize_peak": pre, "peak": post,
        "normalized_to_0dbfs": bool(pre > 1.0), "normalize_gain": norm_gain,
        "path": str(output_path), "output_format": output_format,
        "long_file_chunked": bool(S > 1), "streaming_output": True,
        "outer_segmented": bool(len(cuts) > 0), "outer_segment_count": int(S),
        "outer_cuts": [int(x) for x in cuts],
        "outer_cut_plan": cut_plan,
        "segments": seg_infos,
        "overlap_output_frames": [int(x) for x in overlaps],
        "merge_method": "equal_power_sin_cos_half_sample_centered",
        "tile_seconds": float(tile_seconds), "tile_workers": int(workers),
        "full_cleanup_max_rate": int(full_cleanup_max_rate),
        "tile_stats": tile_totals,
        "wall_seconds": round(wall, 3),
        "temp_dir": str(run_dir) if keep_temp else None,
        "temp_removed": not keep_temp,
    }
    if verbose:
        print("[v21t] written %s frames=%d fs=%d peak=%.9f segments=%d wall=%.3fs" %
              (output_path, M, fs, post, S, wall), file=sys.stderr, flush=True)
    return out_info


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="V21 第二阶段：低响度剪口外层分段 + 段内 V19 tile spool")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--ratio", type=float, default=1.2)
    ap.add_argument("--pitch", type=float, default=0.0)
    ap.add_argument("--output-format", choices=("flac", "opus", "aac"), default="flac")
    ap.add_argument("--profile", type=normalize_profile,
                    choices=("veryslow", "fast"), default="veryslow")
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--tile-seconds", type=float, default=None)
    ap.add_argument("--full-cleanup-max-rate", type=int, default=None)
    ap.add_argument("--json-out", default=None)
    a = ap.parse_args(argv)
    info = process_wav(a.input, a.output, ratio=a.ratio,
                       pitch_semitones=a.pitch, verbose=True,
                       output_format=a.output_format, profile=a.profile,
                       workers=a.workers, tile_seconds=a.tile_seconds,
                       full_cleanup_max_rate=a.full_cleanup_max_rate)
    if a.json_out:
        Path(a.json_out).write_text(json.dumps(info, ensure_ascii=False, indent=2),
                                    encoding="utf-8")


if __name__ == "__main__":
    main()
