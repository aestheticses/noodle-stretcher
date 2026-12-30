"""V18 单线程参考实现：零点周期、固定时间表、事件驱动。

本模块先只保证算法跑通，不接入 UI / GPU 流水线，也不追求性能。
核心规则见 stretch_design_notes/_V18_算法规则_20261226.md。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from fractions import Fraction
from pathlib import Path

import numpy as np
import scipy.fft as _sfft
from scipy import signal as _sp_signal
import soundfile as sf

from . import chunk_trace, v17, zstd_spool
from ..gpu import gpu2pipe


TOP_BAND_UPPER_HZ = 24000.0
INSERT_RATIO_MIN = 0.7
INSERT_RATIO_MAX = 1.4

K_RAW_INSERT = 0
K_RAW_DELETE = 1
K_INS_COPY = 2
K_INS_GROUP = 3
K_DEL_GROUP = 4
K_INS_MULTI = 5

# 简化版 V18 的每段带限重采样几乎都在同一批小偏差比值上反复调用。
# scipy.resample_poly 每次都会重新 firwin 设计几十 k 抽头的 Kaiser FIR；
# 缓存未加 up 增益的 h（resample_poly 内部自己乘 up）即可逐样本等价提速。
_RESAMPLE_FIR_CACHE = OrderedDict()
_RESAMPLE_FIR_CACHE_MAX = 1024
_RESAMPLE_FIR_LOCK = threading.Lock()
_RESAMPLE_MATRIX_CACHE = OrderedDict()
_RESAMPLE_MATRIX_CACHE_MAX = 512
_RESAMPLE_MATRIX_MAX = 256
_RESAMPLE_MATRIX_LOCK = threading.Lock()
_CLEANUP_COS_CACHE = OrderedDict()
_CLEANUP_COS_CACHE_MAX = 8
_CLEANUP_COS_LOCK = threading.Lock()
# 简化版 V18 的分段间隔：段目标长度 = SIMPLE_SEGMENT_SECONDS*fs + T_s。
# 2026-12-26 用户为对比气声顺滑度，可临时调成 0.01（默认仍 0.1）。
SIMPLE_SEGMENT_SECONDS = 0.1


def _round_half_up(x):
    """非负数四舍五入到整数（half-up），与 Python 的银行家舍入区分开。"""
    return int(math.floor(float(x) + 0.5))


def band_center_z(lo_hz, hi_hz):
    """几何平均频率。最高带上界 inf 按用户指定的 24000 Hz。"""
    if not math.isfinite(float(hi_hz)):
        hi_hz = TOP_BAND_UPPER_HZ
    return math.sqrt(float(lo_hz) * float(hi_hz))


def zero_crossings(x):
    """返回 (idx, up)。

    idx 是每个过零点右侧第一个非零样本的下标；up[i] 表示该次过零方向
    是否为上升。零样本段跳过，不产生额外的伪过零。
    """
    x = np.asarray(x)
    if x.size == 0:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=bool)
    scale = float(np.max(np.abs(x)))
    if scale == 0.0:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=bool)
    # 把最大值以下 1e-12 的抖动视为零，避免 sin(pi)≈1e-16 这类浮点残留
    # 把真正的半周期过零吃掉。
    nz = np.flatnonzero(np.abs(x) > scale * 1e-12)
    if nz.size < 2:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=bool)
    pos = x[nz] > 0.0
    ch = np.flatnonzero(pos[1:] != pos[:-1])
    if ch.size == 0:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=bool)
    return nz[ch + 1].astype(np.int64), pos[ch + 1].copy()


def event_lengths(total_change, ts):
    """固定带宽 T_s 的累计目标取整；返回 n 个整数长度，总和严格等于 total_change。"""
    total_change = int(total_change)
    if total_change <= 0:
        return np.empty(0, dtype=np.int64)
    n = _round_half_up(float(total_change) / float(ts))
    if n < 1:
        n = 1
    ds = np.empty(n, dtype=np.int64)
    prev_cum = 0
    for j in range(1, n):
        cur_cum = _round_half_up(j * float(ts))
        ds[j - 1] = cur_cum - prev_cum
        prev_cum = cur_cum
    ds[n - 1] = total_change - prev_cum
    if np.any(ds <= 0):
        # 只有极端小 ts 才可能发生；把非正项并入相邻事件，保持总和不变。
        out = []
        carry = 0
        for v in ds.tolist():
            v += carry
            if v > 0:
                out.append(v)
            else:
                carry = v
        if carry:
            if out:
                out[-1] += carry
            else:
                out = [total_change]
        ds = np.asarray(out, dtype=np.int64)
    return ds


def _find_extremum_anchor(x, idx, up, lo_f, hi_f, target_f, r_start=None):
    """在窗口内找离 target_f 最近的“相邻两零点之间的极值”。

    返回 (crossing_index r, extremum_sample, is_up)，找不到返回 None。
    极值固定取每个零点区间的最大值（上升区间）或最小值（下降区间），
    不按幅度挑选。
    """
    m = int(idx.size)
    if m < 2:
        return None
    if r_start is None:
        r0 = int(np.searchsorted(idx, lo_f, side="right")) - 1
        if r0 < 0:
            r0 = 0
    else:
        r0 = int(r_start)
    best = None
    r = r0
    while r < m - 1 and int(idx[r]) <= hi_f:
        a = int(idx[r])
        b = int(idx[r + 1])
        if b > a:
            seg = x[a:b]
            if bool(up[r]):
                p = a + int(np.argmax(seg))
            else:
                p = a + int(np.argmin(seg))
            if lo_f <= float(p) <= hi_f:
                key = (abs(float(p) - target_f), int(p))
                if best is None or key < best[0]:
                    best = (key, r, p, bool(up[r]))
        r += 1
    if best is None:
        return None
    return best[1], best[2], best[3]


def _lobe_extrema_positions(x, cz, up):
    """向量化求每个相邻零点区间的极值位置。

    返回长度 len(cz)-1、严格递增的极值样本下标数组（第 r 个对应 lobe r）。
    正值上升 lobe 取最大值、负值下降 lobe 取最小值；等值取最早（与 argmax
    在区间内取首次最大一致）。全过程只用 NumPy 的 reduceat 类 C 运算。
    """
    m = int(cz.size)
    if m < 2:
        return np.empty(0, dtype=np.int64)
    seg_start = cz[:-1]
    seg_end = cz[1:]
    lengths = seg_end - seg_start
    cz0 = int(cz[0])
    czend = int(cz[-1])
    if czend <= cz0:
        return np.empty(0, dtype=np.int64)
    z = np.array(x[cz0:czend], dtype=np.float64, copy=True)
    # 把每个 lobe 统一翻成正向：up lobe 取最大，down lobe 实际取最小。
    z *= np.repeat(np.where(up[:-1], 1.0, -1.0), lengths)
    starts = (seg_start - cz0).astype(np.int64, copy=False)
    maxv = np.maximum.reduceat(z, starts)
    eq = z == np.repeat(maxv, lengths)
    rel = np.arange(z.size, dtype=np.int32)
    big = np.iinfo(np.int32).max
    cand = np.where(eq, rel, np.int32(big))
    first = np.minimum.reduceat(cand, starts)
    return cz0 + first.astype(np.int64)


def _vectorized_window_silent(x, lo_f, hi_f, band_scale):
    """与逐事件 `_window_all_zero` 同定义；用整数计数前缀和批量判断。"""
    N = int(x.size)
    a = np.floor(lo_f).astype(np.int64)
    b = np.ceil(hi_f).astype(np.int64) + 1
    np.clip(a, 0, N, out=a)
    np.clip(b, 0, N, out=b)
    if band_scale <= 0.0:
        return np.ones(lo_f.size, dtype=bool)
    active = np.abs(x) > band_scale * 1e-8
    csum = np.empty(N + 1, dtype=np.int64)
    csum[0] = 0
    np.cumsum(active, dtype=np.int64, out=csum[1:])
    counts = csum[b] - csum[a]
    return (b <= a) | (counts == 0)


def _time_at_j(j, n, N):
    return (float(j) - 0.5) * float(N) / float(n)


def _window_all_zero(x, lo_f, hi_f, scale=None):
    N = int(x.size)
    a = max(0, int(math.floor(lo_f)))
    b = min(N, int(math.ceil(hi_f)) + 1)
    if b <= a:
        return True
    if scale is None:
        scale = float(np.max(np.abs(x))) if x.size else 0.0
    if scale == 0.0:
        return True
    # 带滤波在数字静音/淡出尾部会留下 1e-15~1e-7 的浮点或重建残留；
    # 以 band 最大值为基准低于 -160 dB 的窗口按静音兜底。否则在这种区域
    # 偶尔抓到一两个极值，会让 5/4 周期窗口横跨整个静音谷并与其它事件重叠。
    return not bool(np.any(np.abs(x[a:b]) > scale * 1e-8))


def _previous_zero(idx, t_f, N):
    if idx.size:
        k = int(np.searchsorted(idx, t_f, side="right")) - 1
        if k >= 0:
            return int(idx[k])
    return max(0, min(N - 1, int(math.floor(t_f))))


def plan_band_v18(x, fs, target_frames, lo_hz, hi_hz):
    """给一个带（单声道）生成 V18 编辑事件表。

    返回 dict：kind/start/end/...；不修改 x。
    """
    x = np.asarray(x, dtype=np.float64)
    N = int(x.size)
    target_frames = int(target_frames)
    if target_frames == N:
        return {"mode": "identity", "edits": [], "n": 0, "ts": 0.0,
                "z": band_center_z(lo_hz, hi_hz), "cz": np.empty(0, np.int64)}
    insertion = target_frames > N
    zf = band_center_z(lo_hz, hi_hz)
    ts = float(fs) / zf
    total_change = abs(target_frames - N)
    ds = event_lengths(total_change, ts)
    n = int(ds.size)
    cz, up = zero_crossings(x)
    edits = []
    if cz.size < 4:
        # 几乎全程非零直流/单极信号：不能按过零周期走，退整带线性重采样。
        return {"mode": "deg_zero", "edits": [], "n": n, "ts": ts, "z": zf,
                "cz": cz}

    # 时间表等间隔 → 窗口左端单调；一次性批量 searchsorted 得到每个事件的
    # 起始 lobe 下标，避免在热循环里对超长 cz 数组做几十万次二分查找。
    jj = np.arange(1, n + 1, dtype=np.float64)
    tj_all = (jj - 0.5) * float(N) / float(n)
    r0_all = np.searchsorted(cz, tj_all - 0.5 * ts, side="right") - 1
    r0_all = np.maximum(r0_all, 0)

    band_scale = float(np.max(np.abs(x))) if x.size else 0.0
    for j in range(1, n + 1):
        D = int(ds[j - 1])
        t = float(tj_all[j - 1])
        lo_f = t - 0.5 * ts
        hi_f = t + ts
        target_f = t + 0.25 * ts
        silent = _window_all_zero(x, lo_f, hi_f, scale=band_scale)
        if silent:
            # 静音/近静音：直接按 D 个样本处理；锚点取 t 的前一个采样。
            anchor = max(0, min(N - 1, int(math.floor(t))))
            if insertion:
                edits.append(("raw_insert", int(anchor), D))
            else:
                edits.append(("raw_delete", int(anchor), D))
            continue

        hit = _find_extremum_anchor(x, cz, up, lo_f, hi_f, target_f,
                                    r_start=int(r0_all[j - 1]))
        if hit is None:
            # 窗口非静音却无可用的完整零点区间极值：退到前一个实际零点。
            anchor = _previous_zero(cz, t, N)
            if insertion:
                edits.append(("raw_insert", int(anchor), D))
            else:
                edits.append(("raw_delete", int(anchor), D))
            continue

        r, p, is_up = hit
        za = int(cz[r])
        if insertion:
            # 末事件强制带上前面两个周期吸收；普通事件按 0.7~1.4 判定。
            use_group = (j == n)
            if not use_group and r >= 2:
                c_len = int(cz[r]) - int(cz[r - 2])
                if c_len > 0:
                    ratio = float(D) / float(c_len)
                    if ratio < INSERT_RATIO_MIN or ratio > INSERT_RATIO_MAX:
                        use_group = True
                else:
                    use_group = True
            if use_group:
                if r < 2:
                    edits.append(("raw_insert", int(za), D))
                    continue
                start = int(cz[r - 4]) if r >= 4 else 0
                end = int(cz[r + 4]) if r + 4 < int(cz.size) else N
                copy_start = int(cz[r - 2])
                edits.append(("ins_group", int(start), int(za), int(end),
                              int(copy_start), D))
            else:
                if r < 2:
                    edits.append(("raw_insert", int(za), D))
                else:
                    edits.append(("ins_copy", int(za), int(r), D))
        else:
            # 删除：默认删锚点后的下一个完整周期；末尾不足同向零点则退原始删除。
            if r + 2 >= int(cz.size):
                edits.append(("raw_delete", int(za), D))
                continue
            start = int(cz[r - 4]) if r >= 4 else 0
            end = int(cz[r + 6]) if r + 6 < int(cz.size) else N
            edits.append(("del_group", int(start), int(za), int(cz[r + 2]),
                          int(end), D))

    return {"mode": "insert" if insertion else "delete", "edits": edits,
            "n": n, "ts": ts, "z": zf, "cz": cz}


def plan_band_v18_fast(x, fs, target_frames, lo_hz, hi_hz):
    """与 `plan_band_v18` 同规则，但整批向量化生成事件数组。

    返回的 edits 不是 Python tuple 列表，而是等长的 NumPy 字段数组：
      kind: K_RAW_INSERT/K_RAW_DELETE/K_INS_COPY/K_INS_GROUP/K_DEL_GROUP
      a,b : 原输入时间轴上被替换的区间 [a,b)；零长度插入 a==b
      q   : 该事件输出块长度
      x1,x2: 块虚拟源序列拼接口径（见 `_assemble_events_fast`）
    所有事件仍按 j=1..n 顺序排列。
    """
    x = np.asarray(x, dtype=np.float64)
    N = int(x.size)
    target_frames = int(target_frames)
    if target_frames == N:
        return {"mode": "identity", "n": 0, "ts": 0.0,
                "z": band_center_z(lo_hz, hi_hz), "cz": np.empty(0, np.int64),
                "kind": np.empty(0, np.uint8), "a": np.empty(0, np.int64),
                "b": np.empty(0, np.int64), "q": np.empty(0, np.int64),
                "x1": np.empty(0, np.int64), "x2": np.empty(0, np.int64)}
    insertion = target_frames > N
    zf = band_center_z(lo_hz, hi_hz)
    ts = float(fs) / zf
    total_change = abs(target_frames - N)
    ds = event_lengths(total_change, ts)
    n = int(ds.size)
    cz, up = zero_crossings(x)
    if cz.size < 4:
        return {"mode": "deg_zero", "n": n, "ts": ts, "z": zf, "cz": cz}

    jj = np.arange(1, n + 1, dtype=np.float64)
    tj = (jj - 0.5) * float(N) / float(n)
    lo_f = tj - 0.5 * ts
    hi_f = tj + ts
    target_f = tj + 0.25 * ts
    band_scale = float(np.max(np.abs(x))) if x.size else 0.0

    silent = _vectorized_window_silent(x, lo_f, hi_f, band_scale)
    has = np.zeros(n, dtype=bool)
    rr = np.zeros(n, dtype=np.int64)
    ext_pos = _lobe_extrema_positions(x, cz, up)
    m_ext = int(ext_pos.size)
    if m_ext:
        k = np.searchsorted(ext_pos, target_f, side="left")
        li = np.maximum(k - 1, 0)
        ri = np.minimum(k, m_ext - 1)
        lpos = ext_pos[li]
        rpos = ext_pos[ri]
        lvalid = (k > 0) & (lpos >= lo_f) & (lpos <= hi_f)
        rvalid = (k < m_ext) & (rpos >= lo_f) & (rpos <= hi_f)
        dl = np.abs(lpos - target_f)
        dr = np.abs(rpos - target_f)
        take_left = lvalid & (~rvalid | (dl <= dr))
        take_right = rvalid & ~take_left
        has = take_left | take_right
        rr = np.where(take_left, li, ri)

    D = ds.astype(np.int64, copy=False)
    kind = np.empty(n, dtype=np.uint8)
    a = np.zeros(n, dtype=np.int64)
    b = np.zeros(n, dtype=np.int64)
    q = np.zeros(n, dtype=np.int64)
    x1 = np.zeros(n, dtype=np.int64)
    x2 = np.zeros(n, dtype=np.int64)
    floor_t = np.floor(tj).astype(np.int64)
    np.clip(floor_t, 0, N - 1, out=floor_t)

    # 先为所有事件填静音/无候选的原始兜底；候选事件后面再覆盖。
    if insertion:
        kind[:] = K_RAW_INSERT
        a[:] = floor_t
        b[:] = floor_t
        q[:] = D
    else:
        kind[:] = K_RAW_DELETE
        a[:] = floor_t
        b[:] = floor_t + D
        q[:] = 0

    fb = (~silent) & (~has)
    if np.any(fb):
        t_fb = tj[fb]
        kprev = np.searchsorted(cz, t_fb, side="right") - 1
        cz_safe = np.maximum(kprev, 0)
        prev = cz[cz_safe].astype(np.int64)
        prev = np.where(kprev >= 0, prev, floor_t[fb])
        a[fb] = prev
        if insertion:
            b[fb] = prev
        else:
            b[fb] = prev + D[fb]

    sel = ~silent & has
    lam = float(target_frames) / float(N)
    if np.any(sel):
        si = np.flatnonzero(sel)
        r_sel = rr[si]
        za = cz[r_sel].astype(np.int64, copy=False)
        D_sel = D[si]
        if insertion:
            # 候选插入的默认兜底（r<2 等）：在原锚点插零样本。
            kind[si] = K_RAW_INSERT
            a[si] = za
            b[si] = za
            q[si] = D_sel
            if si.size:
                # 2026-12-26 用户按实测余量把分界收紧：λ>1.42 强制单周期。
                forced_single = lam > 1.42 + 1e-12
                # 同锚点事件聚合；stably 保持原事件顺序。
                order = np.argsort(za, kind="stable")
                ssi = si[order]
                sza = za[order]
                sr = r_sel[order]
                sD = D_sel[order]
                gstart = np.r_[0, np.flatnonzero(sza[1:] != sza[:-1]) + 1]
                gend = np.r_[gstart[1:], sza.size]
                gcount = (gend - gstart).astype(np.int64)
                rep = ssi[gstart]
                gr = sr[gstart]
                ga = sza[gstart]
                gDsum = np.add.reduceat(sD, gstart).astype(np.int64)
                multi_g = (gcount >= 2) | forced_single
                vm = multi_g & (gr >= 2)
                if np.any(vm):
                    idx = rep[vm]
                    rg = gr[vm]
                    dsum = gDsum[vm]
                    kk = gcount[vm]
                    kind[idx] = K_INS_MULTI
                    a[idx] = ga[vm]
                    b[idx] = ga[vm]
                    q[idx] = dsum
                    x1[idx] = cz[rg - 2]
                    x2[idx] = kk
                    # 非代表事件置为 q=0 的 no-op（保留零长度 raw 插入形态）。
                    member_multi = np.repeat(vm, gcount)
                    rep_pos = np.zeros(sza.size, dtype=bool)
                    rep_pos[gstart[vm]] = True
                    zero_mem = member_multi & (~rep_pos)
                    q[ssi[zero_mem]] = 0
                # 非强制、同锚点唯一事件：仍按 0.7–1.4 决定单周期或3周期窗口。
                sg = (gcount == 1) & (not forced_single) & (gr >= 2)
                if np.any(sg):
                    idx = rep[sg]
                    rg = gr[sg]
                    dg = gDsum[sg]
                    gg = ga[sg]
                    c_len = cz[rg] - cz[rg - 2]
                    ratio = dg.astype(np.float64) / c_len.astype(np.float64)
                    use_group = ((idx == (n - 1)) | (c_len <= 0)
                                 | (ratio < INSERT_RATIO_MIN)
                                 | (ratio > INSERT_RATIO_MAX))
                    cm = ~use_group
                    if np.any(cm):
                        ii = idx[cm]
                        kind[ii] = K_INS_COPY
                        a[ii] = gg[cm]
                        b[ii] = gg[cm]
                        q[ii] = dg[cm]
                        x1[ii] = cz[rg[cm] - 2]
                    gm = use_group
                    if np.any(gm):
                        ii = idx[gm]
                        rgm = rg[gm]
                        start = cz[rgm - 2]
                        end = np.where(rgm + 2 < int(cz.size),
                                       cz[np.minimum(rgm + 2, int(cz.size) - 1)],
                                       N).astype(np.int64)
                        dgg = dg[gm]
                        kind[ii] = K_INS_GROUP
                        a[ii] = start
                        b[ii] = end
                        q[ii] = end - start + dgg
                        x1[ii] = cz[rgm]
                        x2[ii] = cz[rgm - 2]
        else:
            # 候选删除先全部视为 no-op；raw fallback 再设为实际删除。
            kind[si] = K_RAW_DELETE
            a[si] = za
            b[si] = za
            q[si] = 0
            if lam <= 0.7 + 1e-12:
                if si.size:
                    # λ<0.7：相邻/相交的删除临时块归并成一簇，
                    # 每簇从首锚点起连续删 k 个同向完整周期。
                    order = np.argsort(za, kind="stable")
                    sr = r_sel[order]
                    ssi = si[order]
                    sza = za[order]
                    sD = D_sel[order]
                    m = int(sr.size)
                    pos = 0
                    while pos < m:
                        r0 = int(sr[pos])
                        k = 1
                        while pos + k < m:
                            end_idx = r0 + 2 * k
                            cur_end = int(cz[end_idx]) if end_idx < int(cz.size) else N
                            rn = int(sr[pos + k])
                            pstart = int(cz[rn - 2]) if rn >= 2 else 0
                            if pstart < cur_end:
                                k += 1
                            else:
                                break
                        r0 = int(sr[pos])
                        end_idx = r0 + 2 * k
                        end = int(cz[end_idx]) if end_idx < int(cz.size) else N
                        start = int(cz[r0 - 2]) if r0 >= 2 else 0
                        sumD = int(sD[pos:pos + k].sum())
                        rep_i = int(ssi[pos])
                        kind[rep_i] = K_DEL_GROUP
                        a[rep_i] = start
                        b[rep_i] = end
                        q[rep_i] = end - start - sumD
                        x1[rep_i] = int(cz[r0])
                        x2[rep_i] = end
                        # 簇内其余事件已经 q=0、a=b；不会产生独立块。
                        pos += k
            else:
                raw_m = (r_sel + 2) >= int(cz.size)
                if np.any(raw_m):
                    idx = si[raw_m]
                    a[idx] = za[raw_m]
                    b[idx] = za[raw_m] + D_sel[raw_m]
                valid = ~raw_m
                if np.any(valid):
                    vi = si[valid]
                    vr = r_sel[valid]
                    vza = za[valid]
                    vD = D_sel[valid]
                    # 0.7 <= λ < 1：删 B0 后只取 B−1、B1 两个周期。
                    start = np.where(vr >= 2, cz[np.maximum(vr - 2, 0)], 0).astype(np.int64)
                    end_ok = (vr + 4) < int(cz.size)
                    end = np.where(end_ok,
                                   cz[np.minimum(vr + 4, int(cz.size) - 1)],
                                   N).astype(np.int64)
                    kind[vi] = K_DEL_GROUP
                    a[vi] = start
                    b[vi] = end
                    q[vi] = end - start - vD
                    x1[vi] = vza
                    x2[vi] = cz[vr + 2]

    return {"mode": "insert" if insertion else "delete", "n": n, "ts": ts,
            "z": zf, "cz": cz, "kind": kind, "a": a, "b": b, "q": q,
            "x1": x1, "x2": x2}


def _resample_linear(seg, out_len):
    return v17._resample_linear(np.asarray(seg, dtype=np.float64), int(out_len))


def _v18_cleanup_gain_cos(sos, nfft):
    """CPU cleanup 增益的实值等价式（只改实现，不改公式）。

    对每个二阶节 b=[b0,b1,b2]、z=e^{-iw}：
      |b0+b1 z+b2 z²|²
        = (b0²+b1²+b2²−2b0b2) + 2(b0b1+b1b2)x + 4b0b2 x²,  x=cos w。
    这样每个频带只需一条缓存的 cos(w) 向量做实数 Horner，不再建复数 z、
    不再对4个二阶节各算多次复数乘加；数值与复数路径仅差 float64 舍入。

    C3：逐元素仍按原来的 IEEE 运算顺序（每步 ufunc 各自舍入，无 FMA/重排），
    只是改用 out= 复用的 float64 工作缓冲，并按频点分块让工作集留在缓存里；
    不再对全长 x 做广播临时数组，返回的 float32 与旧写法逐位完全相同。
    """
    M = int(nfft) // 2 + 1
    with _CLEANUP_COS_LOCK:
        x = _CLEANUP_COS_CACHE.get(int(nfft))
        if x is None:
            w = np.arange(M, dtype=np.float64) * (2.0 * math.pi / float(nfft))
            x = np.cos(w)
            if len(_CLEANUP_COS_CACHE) >= _CLEANUP_COS_CACHE_MAX:
                _CLEANUP_COS_CACHE.popitem(last=False)
            _CLEANUP_COS_CACHE[int(nfft)] = x
        else:
            _CLEANUP_COS_CACHE.move_to_end(int(nfft))
    coefs = []
    for row in np.asarray(sos, dtype=np.float64):
        b0, b1, b2, a0, a1, a2 = map(float, row)
        mb0 = b0 * b0 + b1 * b1 + b2 * b2 - 2.0 * b0 * b2
        mb1 = 2.0 * (b0 * b1 + b1 * b2)
        mb2 = 4.0 * b0 * b2
        ma0 = a0 * a0 + a1 * a1 + a2 * a2 - 2.0 * a0 * a2
        ma1 = 2.0 * (a0 * a1 + a1 * a2)
        ma2 = 4.0 * a0 * a2
        coefs.append((mb0, mb1, mb2, ma0, ma1, ma2))
    out = np.empty(M, dtype=np.float32)
    chunk = min(32768, M)
    num = np.empty(chunk, dtype=np.float64)
    den = np.empty(chunk, dtype=np.float64)
    gain = np.empty(chunk, dtype=np.float64)
    for start in range(0, M, chunk):
        stop = min(start + chunk, M)
        n = stop - start
        xs = x[start:stop]
        nb = num[:n]
        db = den[:n]
        gb = gain[:n]
        gb.fill(1.0)
        for mb0, mb1, mb2, ma0, ma1, ma2 in coefs:
            np.multiply(mb2, xs, out=nb)
            np.add(nb, mb1, out=nb)
            np.multiply(nb, xs, out=nb)
            np.add(nb, mb0, out=nb)
            np.multiply(ma2, xs, out=db)
            np.add(db, ma1, out=db)
            np.multiply(db, xs, out=db)
            np.add(db, ma0, out=db)
            np.maximum(db, 1e-300, out=db)
            np.divide(nb, db, out=nb)
            np.multiply(gb, nb, out=gb)
        out[start:stop] = gb
    return out


def _v18_cleanup_sos_and_edge(lo, hi, fs, order=4):
    """cleanup 的 Butterworth 高低通设计；order=4 与原式完全一致。

    fast 档可用较低的 order（如 2）减少二阶节数与补零/FFT 长度；标准档
    继续走原 gpu2pipe._cleanup_sos_and_edge。"""
    order = int(order)
    if order == 4:
        return gpu2pipe._cleanup_sos_and_edge(lo, hi, fs)
    if order < 1:
        raise ValueError("cleanup order must be >= 1")
    nyq = float(fs) / 2.0
    if not math.isfinite(hi):
        nominal_hi = v17.band_edges(gpu2pipe.STANDARD_BAND_FS)[-1]
        hp = max(0.0, float(lo) - v17.CLEANUP_MARGIN_RATIO
                 * (nominal_hi - float(lo)))
        if hp <= 0.0 or hp >= nyq:
            return None, 0
        sos = _sp_signal.butter(order, hp, btype="highpass", fs=fs,
                                output="sos")
    else:
        hp, lp = v17.cleanup_bounds(lo, hi, fs)
        if hp > 0.0 and lp < nyq:
            sos = _sp_signal.butter(order, [hp, lp], btype="bandpass",
                                    fs=fs, output="sos")
        elif hp > 0.0:
            sos = _sp_signal.butter(order, hp, btype="highpass", fs=fs,
                                    output="sos")
        elif lp < nyq:
            sos = _sp_signal.butter(order, lp, btype="lowpass", fs=fs,
                                    output="sos")
        else:
            sos = None
    if sos is None:
        return None, 0
    nsec = int(sos.shape[0])
    ntaps = (2 * nsec + 1
             - min(int(np.sum(sos[:, 2] == 0)),
                   int(np.sum(sos[:, 5] == 0))))
    return sos, int(3 * ntaps)


def _fft_cleanup_cpu_cached(x, lo, hi, fs, cache, order=4):
    """与 gpu2pipe._fft_cleanup_cpu 同式，但按 (lo,hi,nfft) 复用 float32 增益。

    V18 两个声道会处理同一个频带，cleanup 的增益只依赖频带边界、fs 和补零长度；
    缓存后第二声道不必重新构造复数多项式并做几十 MB 的 exp 数组。
    """
    x_in = np.asarray(x)
    is16 = x_in.dtype == np.float16
    x = np.asarray(x_in, dtype=np.float32)   # f16 存储 → f32/complex64 计算
    total = int(x.size)
    order = int(order)
    sos, edge = _v18_cleanup_sos_and_edge(lo, hi, fs, order=order)
    if sos is None or edge == 0 or total < 64:
        return (x_in if is16 else x), {"filtered": False, "edge": int(edge),
                                       "fft_len": total}
    pad = min(max(int(edge), 4096), max(0, total // 4))
    prefix = np.float32(2.0) * x[0] - x[1:pad + 1][::-1]
    suffix = np.float32(2.0) * x[-1] - x[-(pad + 1):-1][::-1]
    padded = np.concatenate((prefix, x, suffix)).astype(np.float32, copy=False)
    # 不再强制下一个2次幂：scipy.fft.next_fast_len(real=True) 对
    # 1,401,242点给出1,406,250（而非2,097,152），明显省FFT和增益构造。
    nfft = int(_sfft.next_fast_len(int(padded.size), real=True))
    key = (float(lo), float(hi), float(fs), int(nfft), int(order))
    gain = cache.get(key) if cache is not None else None
    if gain is None:
        gain = _v18_cleanup_gain_cos(sos, nfft)
        if cache is not None:
            cache[key] = gain
    spec = _sfft.rfft(padded, n=nfft) * gain
    y = _sfft.irfft(spec, n=nfft)[pad:pad + total].astype(np.float32, copy=False)
    if is16:
        y = y.astype(np.float16)   # 回 f16 存储
    return y, {"filtered": True, "edge": int(edge), "fft_len": int(nfft),
               "pad": int(pad), "pad_kind": "odd_reflection"}


def _expand_event_samples(qg, out_start_g):
    """把事件级 q 展开成逐输出样本的 (event_id, 块内下标 k, 输出位置)。"""
    E = int(qg.size)
    if E == 0:
        return (np.empty(0, np.int64), np.empty(0, np.int64),
                np.empty(0, np.int64))
    qg = np.asarray(qg, dtype=np.int64)
    Q = int(qg.sum())
    if Q == 0:
        return (np.empty(0, np.int64), np.empty(0, np.int64),
                np.empty(0, np.int64))
    ev = np.repeat(np.arange(E, dtype=np.int64), qg)
    cs = np.cumsum(qg, dtype=np.int64)
    k = np.arange(Q, dtype=np.int64) - np.repeat(cs - qg, qg)
    pos = np.repeat(np.asarray(out_start_g, dtype=np.int64), qg) + k
    return ev, k, pos


def _block_resample_coords(Lg, qg, ev, k):
    """复现 np.linspace(0,L-1,Q) 的坐标；返回 (v, L_rep, floor(v), w, hi_virtual)。"""
    qg = np.asarray(qg, dtype=np.int64)
    Lg = np.asarray(Lg, dtype=np.int64)
    E = int(qg.size)
    step = np.zeros(E, dtype=np.float64)
    gt1 = qg > 1
    step[gt1] = (Lg[gt1].astype(np.float64) - 1.0) / (qg[gt1].astype(np.float64) - 1.0)
    v = k.astype(np.float64) * step[ev]
    if v.size:
        last = np.cumsum(qg, dtype=np.int64)[gt1] - 1
        v[last] = Lg[gt1].astype(np.float64) - 1.0
    Lrep = Lg[ev]
    j = np.floor(v).astype(np.int64)
    if j.size:
        np.clip(j, 0, Lrep - 1, out=j)
    w = v - j.astype(np.float64)
    hi = j + 1
    if hi.size:
        np.minimum(hi, Lrep - 1, out=hi)
    return v, Lrep, j, w, hi


def _map_ins_group_virtual(idx, p1r, p12r, a_r, x1_r, x2_r):
    """ins_group 的虚拟拼接源：[a,x1) + [x2,x1) + [x1,b)。"""
    out = np.empty(idx.size, dtype=np.int64)
    m1 = idx < p1r
    out[m1] = a_r[m1] + idx[m1]
    m2 = (~m1) & (idx < p12r)
    out[m2] = x2_r[m2] + (idx[m2] - p1r[m2])
    m3 = ~(m1 | m2)
    out[m3] = x1_r[m3] + (idx[m3] - p12r[m3])
    return out


def _map_del_group_virtual(idx, p1r, a_r, x2_r):
    """del_group 的虚拟拼接源：[a,x1) + [x2,b)。"""
    out = np.empty(idx.size, dtype=np.int64)
    m1 = idx < p1r
    out[m1] = a_r[m1] + idx[m1]
    out[~m1] = x2_r[~m1] + (idx[~m1] - p1r[~m1])
    return out


def _assemble_events_fast(x, target_frames, plan):
    """V18-A：用“全局分段线性源位置 → 一次 gather/interp”完成所有事件。

    与旧逐事件 concat + `_resample_linear` 同一数学映射；对每个输出样本取
    原输入 x 的两个相邻（或虚拟拼接边界两侧的）样本来做线性插值。
    """
    x = np.asarray(x, dtype=np.float64)
    N = int(x.size)
    target_frames = int(target_frames)
    kind0 = np.asarray(plan["kind"], dtype=np.uint8)
    a0 = np.asarray(plan["a"], dtype=np.int64)
    b0 = np.asarray(plan["b"], dtype=np.int64)
    q0 = np.asarray(plan["q"], dtype=np.int64)
    x10 = np.asarray(plan["x1"], dtype=np.int64)
    x20 = np.asarray(plan["x2"], dtype=np.int64)
    # 聚类/聚合后被并入其它事件的占位项：raw_insert 且 q=0，或 raw_delete 且
    # a==b（零长度）。它们不是编辑，不参与排序/重叠检查/偏移累计。
    active = ~(((kind0 == K_RAW_INSERT) & (q0 == 0))
               | ((kind0 == K_RAW_DELETE) & (a0 == b0)))
    kind0 = kind0[active]
    a0 = a0[active]
    b0 = b0[active]
    q0 = q0[active]
    x10 = x10[active]
    x20 = x20[active]
    E = int(kind0.size)
    if E == 0:
        if N != target_frames:
            raise RuntimeError("V18 fast assembly: no edits but target differs")
        return x.copy()

    order = np.argsort(a0, kind="stable")
    kind = kind0[order]
    a = a0[order]
    b = b0[order]
    q = q0[order]
    x1 = x10[order]
    x2 = x20[order]
    if E > 1 and np.any(a[1:] < b[:-1]):
        kbad = int(np.flatnonzero(a[1:] < b[:-1])[0])
        raise RuntimeError("V18 edits overlap in original timeline: %d < %d"
                           % (int(a[kbad + 1]), int(b[kbad])))
    delta = q - (b - a)
    cum_before = np.zeros(E, dtype=np.int64)
    if E > 1:
        np.cumsum(delta[:-1], out=cum_before[1:])
    out_start = a + cum_before
    if int(delta.sum()) != target_frames - N:
        raise RuntimeError("V18 event length balance mismatch: %d vs %d"
                           % (int(delta.sum()), target_frames - N))

    out = np.zeros(target_frames, dtype=np.float64)

    # 1) 原样保留的样本：原位置 p → p + 累计位移 offset[p]。
    d_at = np.zeros(N + 1, dtype=np.int64)
    np.add.at(d_at, b, delta)
    off = np.cumsum(d_at[:N], dtype=np.int64)
    spanmask = b > a
    covdiff = np.zeros(N + 1, dtype=np.int32)
    if np.any(spanmask):
        np.add.at(covdiff, a[spanmask], 1)
        np.add.at(covdiff, b[spanmask], -1)
    covered = np.cumsum(covdiff[:N], dtype=np.int32) > 0
    keep = ~covered
    p_keep = np.flatnonzero(keep)
    dest = p_keep + off[p_keep]
    if dest.size and (dest.min() < 0 or dest.max() >= target_frames):
        raise RuntimeError("V18 keep index out of range")
    out[dest] = x[p_keep]
    del d_at, off, covdiff, covered, keep, p_keep, dest

    # 2) 原始插入的零样本已经由 out=0 得到，无操作。
    # 3) 普通单周期复制插入：虚拟源 = 原 [x1,a)。
    m = kind == K_INS_COPY
    if np.any(m):
        qg = q[m]
        ag = a[m]
        x1g = x1[m]
        Lg = ag - x1g
        ev, kk, pos = _expand_event_samples(qg, out_start[m])
        _v, _Lr, j, w, hi = _block_resample_coords(Lg, qg, ev, kk)
        base = x1g[ev]
        ia = base + j
        ib = base + hi
        xa = x[ia]
        out[pos] = xa + w * (x[ib] - xa)

    # 4) 3 周期窗口整组插入（λ<1.42 时 D/C 超限）：虚拟源
    #    = A−1 + copy(A−1) + A0 = [a,x1) + [x2,x1) + [x1,b)，此处 a==x2。
    m = kind == K_INS_GROUP
    if np.any(m):
        qg = q[m]
        ag = a[m]
        bg = b[m]
        x1g = x1[m]
        x2g = x2[m]
        p1 = x1g - ag
        p2 = x1g - x2g
        p3 = bg - x1g
        Lg = p1 + p2 + p3
        ev, kk, pos = _expand_event_samples(qg, out_start[m])
        _v, _Lr, j, w, hi = _block_resample_coords(Lg, qg, ev, kk)
        p1r = p1[ev]
        p12r = (p1 + p2)[ev]
        a_r = ag[ev]
        x1_r = x1g[ev]
        x2_r = x2g[ev]
        ia = _map_ins_group_virtual(j, p1r, p12r, a_r, x1_r, x2_r)
        ib = _map_ins_group_virtual(hi, p1r, p12r, a_r, x1_r, x2_r)
        xa = x[ia]
        out[pos] = xa + w * (x[ib] - xa)

    # 4b) 同锚点多次单周期复制：把 A−1 复制 k 份（x2 存 k）拼成虚拟源。
    # 虚拟源长度 L=k*C，虚拟位置 v 映射回原输入 x1+(v mod C)。
    m = kind == K_INS_MULTI
    if np.any(m):
        qg = q[m]
        ag = a[m]
        x1g = x1[m]
        kg = x2[m]
        Cg = ag - x1g
        Lg = Cg * kg
        ev, kk, pos = _expand_event_samples(qg, out_start[m])
        _v, _Lr, j, w, hi = _block_resample_coords(Lg, qg, ev, kk)
        Cr = Cg[ev]
        base = x1g[ev]
        ia = base + (j % Cr)
        ib = base + (hi % Cr)
        xa = x[ia]
        out[pos] = xa + w * (x[ib] - xa)

    # 5) 删除块：2周期窗口为 B−1+B1；λ<=0.7 的簇合并为只保留首锚点前的 P；
    #    两者都可写成虚拟源 [a,x1) + [x2,b)。
    m = kind == K_DEL_GROUP
    if np.any(m):
        qg = q[m]
        ag = a[m]
        bg = b[m]
        x1g = x1[m]
        x2g = x2[m]
        p1 = x1g - ag
        p2 = bg - x2g
        Lg = p1 + p2
        ev, kk, pos = _expand_event_samples(qg, out_start[m])
        _v, _Lr, j, w, hi = _block_resample_coords(Lg, qg, ev, kk)
        p1r = p1[ev]
        a_r = ag[ev]
        x2_r = x2g[ev]
        ia = _map_del_group_virtual(j, p1r, a_r, x2_r)
        ib = _map_del_group_virtual(hi, p1r, a_r, x2_r)
        xa = x[ia]
        out[pos] = xa + w * (x[ib] - xa)

    return out


def _assemble_events(x, target_frames, edits, cz):
    """按原始输入坐标把事件应用到 x，输出长度应严格等于 target_frames。"""
    x = np.asarray(x, dtype=np.float64)
    N = int(x.size)
    target_frames = int(target_frames)
    out = np.empty(target_frames, dtype=np.float64)
    pos = 0
    cursor = 0

    def span(e):
        k = e[0]
        if k in ("raw_insert", "raw_delete", "ins_copy"):
            return int(e[1]), int(e[1])
        if k == "ins_group":
            return int(e[1]), int(e[3])
        if k == "del_group":
            return int(e[1]), int(e[4])
        raise ValueError("unknown edit kind %r" % (k,))

    for e in sorted(edits, key=lambda q: span(q)[0]):
        kind = e[0]
        a, b = span(e)
        if kind == "raw_delete":
            a, b = int(e[1]), int(e[1]) + int(e[2])
        if a < cursor:
            raise RuntimeError("V18 edits overlap in original timeline: %d < %d" % (a, cursor))
        take = a - cursor
        if take:
            out[pos:pos + take] = x[cursor:a]
            pos += take
            cursor = a
        if kind == "raw_insert":
            D = int(e[2])
            out[pos:pos + D] = 0.0
            pos += D
            cursor = a
        elif kind == "raw_delete":
            cursor = b
        elif kind == "ins_copy":
            _, za, r, D = e
            src = x[int(cz[r - 2]):int(za)]
            out[pos:pos + D] = _resample_linear(src, D)
            pos += D
            cursor = a
        elif kind == "ins_group":
            _, start, za, end, copy_start, D = e
            block = np.concatenate((x[start:za], x[copy_start:za], x[za:end]))
            newlen = int(end) - int(start) + int(D)
            out[pos:pos + newlen] = _resample_linear(block, newlen)
            pos += newlen
            cursor = int(end)
        elif kind == "del_group":
            _, start, cut_start, cut_end, end, D = e
            block = np.concatenate((x[start:cut_start], x[cut_end:end]))
            newlen = int(end) - int(start) - int(D)
            out[pos:pos + newlen] = _resample_linear(block, newlen)
            pos += newlen
            cursor = int(end)
        else:
            raise ValueError("unknown edit kind %r" % (kind,))
    tail = N - cursor
    if tail:
        out[pos:pos + tail] = x[cursor:N]
        pos += tail
    if pos != target_frames:
        raise RuntimeError("V18 assembly length mismatch: got %d expected %d" % (pos, target_frames))
    return out


_EK_NAT = 0
_EK_RAW = 1


def _simple_v18_event_arrays(x, fs, target_frames, lo_hz, hi_hz):
    """简化版事件表：每个事件只决定“锚点后第1个自然周期复制/删”。

    返回按锚点排序的 arrays：
      anchors: 事件锚点（过零点右样本）
      nat:     True=自然周期插删；False=静音/无峰/尾不足时的原始 D 样本兜底
      ris:     自然周期事件的过零点索引 r；下个同向零点=cz[r+2]
      rawlen:  兜底事件按约 T_s 个样本插/删
      eff_end: 边界避让用的有效占用终点
    """
    x = np.asarray(x, dtype=np.float64)
    N = int(x.size)
    target_frames = int(target_frames)
    zf = band_center_z(lo_hz, hi_hz)
    ts = float(fs) / zf
    total_change = abs(target_frames - N)
    ds = event_lengths(total_change, ts)
    n = int(ds.size)
    if target_frames == N or n == 0:
        return {"identity": True, "n": 0, "ts": ts, "cz": np.empty(0, np.int64)}
    insertion = target_frames > N
    cz, up = zero_crossings(x)
    if cz.size < 4:
        return {"deg_zero": True, "n": n, "ts": ts, "cz": cz}
    jj = np.arange(1, n + 1, dtype=np.float64)
    tj = (jj - 0.5) * float(N) / float(n)
    lo_f = tj - 0.5 * ts
    hi_f = tj + ts
    target_f = tj + 0.25 * ts
    band_scale = float(np.max(np.abs(x))) if x.size else 0.0
    silent = _vectorized_window_silent(x, lo_f, hi_f, band_scale)
    ext_pos = _lobe_extrema_positions(x, cz, up)
    m_ext = int(ext_pos.size)
    has = np.zeros(n, dtype=bool)
    rr = np.zeros(n, dtype=np.int64)
    if m_ext:
        k = np.searchsorted(ext_pos, target_f, side="left")
        li = np.maximum(k - 1, 0)
        ri = np.minimum(k, m_ext - 1)
        lpos = ext_pos[li]
        rpos = ext_pos[ri]
        lvalid = (k > 0) & (lpos >= lo_f) & (lpos <= hi_f)
        rvalid = (k < m_ext) & (rpos >= lo_f) & (rpos <= hi_f)
        dl = np.abs(lpos - target_f)
        dr = np.abs(rpos - target_f)
        take_left = lvalid & (~rvalid | (dl <= dr))
        take_right = rvalid & ~take_left
        has = take_left | take_right
        rr = np.where(take_left, li, ri)

    rawD = max(1, _round_half_up(ts))
    floor_t = np.floor(tj).astype(np.int64)
    np.clip(floor_t, 0, N - 1, out=floor_t)
    anchors = floor_t.copy()
    nat = np.zeros(n, dtype=bool)
    ris = np.full(n, -1, dtype=np.int64)
    rawlen = np.full(n, rawD, dtype=np.int64)

    fb = (~silent) & (~has)
    if np.any(fb):
        kprev = np.searchsorted(cz, tj[fb], side="right") - 1
        safe = np.maximum(kprev, 0)
        prev = cz[safe].astype(np.int64)
        prev = np.where(kprev >= 0, prev, floor_t[fb])
        anchors[fb] = prev

    sel = (~silent) & has
    if np.any(sel):
        si = np.flatnonzero(sel)
        r_sel = rr[si]
        za = cz[r_sel].astype(np.int64, copy=False)
        anchors[si] = za
        hasnext = (r_sel + 2) < int(cz.size)
        ok = np.zeros(si.size, dtype=bool)
        if np.any(hasnext):
            idx_ok = si[hasnext]
            nat[idx_ok] = True
            ris[idx_ok] = r_sel[hasnext]

    # 按锚点排序，后续切段、分组都按时间顺序。
    order = np.argsort(anchors, kind="stable")
    anchors = anchors[order]
    nat = nat[order]
    ris = ris[order]
    rawlen = rawlen[order]

    # 插入侧：后一周期区间重叠的插入点并入最早锚点（用户 2026-12-26 确认）。
    # 组内所有自然事件复制同一个后周期，k 保留为事件行数；build_segment 会
    # 在同一锚点连续复制 k 份。raw 事件也被并入同一锚点但只加零样本。
    # 这样合并后的自然插入点之间至少隔一个完整自然周期，切点可直接选锚点。
    if insertion:
        i = 0
        m = int(anchors.size)
        while i < m:
            if not bool(nat[i]):
                i += 1
                continue
            z0 = int(anchors[i])
            r0 = int(ris[i])
            end = int(cz[r0 + 2])
            j = i + 1
            while j < m and int(anchors[j]) < end:
                j += 1
            anchors[i:j] = z0
            subnat = nat[i:j]
            subr = ris[i:j].copy()
            subr[subnat] = r0
            ris[i:j] = subr
            i = j

    # 每个事件对它所在段的“有效占用终点”：自然周期事件到下一同向零点；
    # 删除同一锚点 k 个事件时会连续删 k 个周期，因此终点用 cz[r+2k]。
    if insertion:
        eff_end = anchors.copy()
        if np.any(nat):
            eff_end[nat] = cz[ris[nat] + 2].astype(np.int64)
    else:
        eff_end = anchors.copy()
        if np.any(~nat):
            eff_end[~nat] = np.minimum(anchors[~nat] + rawlen[~nat], N)
        i = 0
        m = int(anchors.size)
        while i < m:
            j = i + 1
            while j < m and anchors[j] == anchors[i]:
                j += 1
            if nat[i]:
                kk = int(np.sum(nat[i:j]))
                ei = int(ris[i]) + 2 * kk
                ee = int(cz[ei]) if ei < int(cz.size) else N
                eff_end[i:j] = ee
            i = j
    return {"identity": False, "insertion": insertion, "n": n, "ts": ts,
            "cz": cz, "anchors": anchors, "nat": nat, "ris": ris,
            "rawlen": rawlen, "eff_end": eff_end,
            # V19 事件级重采样需要每个原事件的精确目标长度；按锚点稳定
            # 排序后的行对齐（行数仍为 n，合并插入只改锚点不改行顺序）。
            "D": np.asarray(ds, dtype=np.int64)[order]}


def _simple_v18_boundaries(N, fs, ts, cutpts, start):
    """把切点只选在合并后的自然事件锚点上（用户 2026-12-26 最终确认）。

    插入侧事件已把后周期区间重叠的点并入最早锚点，所以相邻合并插入点
    至少隔一个完整自然周期；切在某个锚点上时，前一个插入点的周期不会
    跨过该切点，本插入点及其复制归下一段。不再需要把切点前后推。
    首段起点是第一个过零点（或开头静音兜底指定的锚点）。
    """
    S = float(SIMPLE_SEGMENT_SECONDS) * float(fs) + float(ts)
    bounds = [int(start)]
    prev = int(start)
    cutpts = np.asarray(cutpts, dtype=np.int64)
    m = int(cutpts.size)
    while True:
        target = float(prev) + S
        if target >= float(N):
            break
        pos = int(np.searchsorted(cutpts, target, side="left"))
        cand = []
        if pos < m:
            cand.append(pos)
        if pos > 0 and int(cutpts[pos - 1]) > prev:
            cand.append(pos - 1)
        cand = [q for q in cand if int(cutpts[q]) > prev]
        if not cand:
            # 目标附近没有可用事件锚点：取 prev 之后第一个事件锚点。
            q = int(np.searchsorted(cutpts, prev, side="right"))
            if q >= m:
                break
            c = int(cutpts[q])
        else:
            q = min(cand, key=lambda z: (abs(float(cutpts[z]) - target), int(cutpts[z])))
            c = int(cutpts[q])
        if c <= prev:
            break
        # 末尾不足半段的小尾巴并回最后一段，避免最后一段只有几个样本
        # 无法吸收 n*T 的整段舍入残差。
        if (N - c) < int(0.5 * S):
            break
        bounds.append(c)
        prev = c
    if bounds[-1] != N:
        bounds.append(N)
    return np.asarray(bounds, dtype=np.int64)


def _simple_v18_build_segment(seg, start, anchors, nat, ris, rawlen, cz, insertion):
    """把同一段内的整数自然周期复制/删除作用到 seg（局部坐标）。"""
    end_abs = int(start) + int(seg.size)
    m = int(anchors.size)
    if insertion:
        parts = []
        cursor = 0
        i = 0
        while i < m:
            z_abs = int(anchors[i])
            j = i + 1
            while j < m and int(anchors[j]) == z_abs:
                j += 1
            z = z_abs - int(start)
            if z > cursor:
                parts.append(seg[cursor:z])
            # 同一锚点多次插入：同一个后一周期复制多份。
            for q in range(i, j):
                if bool(nat[q]):
                    r = int(ris[q])
                    ce = int(cz[r + 2])
                    ce = min(ce, end_abs)
                    parts.append(seg[z:ce - int(start)])
                else:
                    parts.append(np.zeros(int(rawlen[q]), dtype=np.float64))
            cursor = z
            i = j
        parts.append(seg[cursor:])
        return np.concatenate(parts) if parts else seg.copy()

    parts = []
    cursor = 0
    i = 0
    while i < m:
        z_abs = int(anchors[i])
        j = i + 1
        while j < m and int(anchors[j]) == z_abs:
            j += 1
        z = z_abs - int(start)
        if z < cursor:
            # 锚点落在前一个删除区间内：已被删掉，跳过该组（总长校正由段缩放吸收）。
            i = j
            continue
        if z > cursor:
            parts.append(seg[cursor:z])
        # 同一锚点有多个自然删除：连续删 k 个同向自然周期。
        if bool(nat[i]):
            kk = int(np.sum(nat[i:j]))
            r = int(ris[i])
            ei = r + 2 * kk
            ee = int(cz[ei]) if ei < int(cz.size) else end_abs
            cursor = min(ee, end_abs) - int(start)
        else:
            for q in range(i, j):
                cursor += int(rawlen[q])
            cursor = min(cursor, int(seg.size))
        i = j
    parts.append(seg[cursor:])
    return np.concatenate(parts) if parts else seg.copy()


def _v18_resample_bandlimited_cached(x, target, axis=0):
    """与 v17._resample_bandlimited_to_frames 同式，但缓存 FIR 设计。

    scipy.signal.resample_poly 的默认 Kaiser 窗每次调用都重新 firwin；
    对 V18 简化版每约0.1s 一次的数千次小偏差重采样，设计滤波器占比很高。
    传 window=缓存的未缩放 h 与默认路径逐样本等价（up 增益仍由 scipy 内部乘）。
    """
    x = np.asarray(x)
    out16 = x.dtype == np.float16
    if out16:
        x = x.astype(np.float32)   # f16 存储 → f32 重采样计算，末尾回 f16
    in32 = x.dtype == np.float32
    if not in32:
        x = np.asarray(x, dtype=np.float64)
    n = int(x.shape[axis])
    target = int(target)
    if target < 1:
        raise ValueError("重采样目标帧数必须 >=1")
    if n == target:
        return x.copy()
    fr = Fraction(target, n).limit_denominator(2048)
    up = fr.numerator
    down = fr.denominator
    if up == 1 and down == 1:
        y = x.copy()
    else:
        key = (up, down)
        with _RESAMPLE_FIR_LOCK:
            h = _RESAMPLE_FIR_CACHE.get(key)
            if h is None:
                max_rate = max(up, down)
                h = _sp_signal.firwin(
                    2 * 10 * max_rate + 1, 1.0 / max_rate,
                    window=("kaiser", 5.0))
                if len(_RESAMPLE_FIR_CACHE) >= _RESAMPLE_FIR_CACHE_MAX:
                    _RESAMPLE_FIR_CACHE.popitem(last=False)
                _RESAMPLE_FIR_CACHE[key] = h
            else:
                _RESAMPLE_FIR_CACHE.move_to_end(key)
        h_use = h.astype(np.float32) if in32 else h
        # V19/V20事件核心会做数十万次极小块的 n→n±1 重采样；scipy每次
        # upfirdn的调用开销占大头。对n<=256的一维块，缓存其线性插值矩阵
        # M（由同一resample_poly对单位阵作用一次得到，数学上等价），
        # 每次只需 M@x；一次构建多次复用。
        if (x.ndim == 1 and axis == 0 and n <= _RESAMPLE_MATRIX_MAX
                and target <= _RESAMPLE_MATRIX_MAX):
            mkey = (n, target, "f32") if in32 else (n, target)
            with _RESAMPLE_MATRIX_LOCK:
                M = _RESAMPLE_MATRIX_CACHE.get(mkey)
                if M is not None:
                    _RESAMPLE_MATRIX_CACHE.move_to_end(mkey)
            if M is None:
                M = _sp_signal.resample_poly(
                    np.eye(n, dtype=np.float32 if in32 else np.float64),
                    up, down, axis=0, window=h_use)
                if M.shape[0] > target:
                    M = M[:target]
                elif M.shape[0] < target:
                    M = np.vstack([M, np.zeros((target - M.shape[0], n),
                                               dtype=M.dtype)])
                with _RESAMPLE_MATRIX_LOCK:
                    _RESAMPLE_MATRIX_CACHE[mkey] = M
                    if len(_RESAMPLE_MATRIX_CACHE) > _RESAMPLE_MATRIX_CACHE_MAX:
                        _RESAMPLE_MATRIX_CACHE.popitem(last=False)
            y = M @ x
        else:
            y = _sp_signal.resample_poly(x, up, down, axis=axis,
                                         window=h_use)
    m = int(y.shape[axis])
    if m > target:
        sl = [slice(None)] * y.ndim
        sl[axis] = slice(0, target)
        y = y[tuple(sl)]
    elif m < target:
        widths = [(0, 0)] * y.ndim
        widths[axis] = (0, target - m)
        y = np.pad(y, widths)
    y = np.ascontiguousarray(y)
    return y.astype(np.float16, copy=False) if out16 else y


def _stretch_band_v18_simple(x, fs, target_frames, lo_hz, hi_hz):
    """简化 V18：事件点后只复制/删整数自然周期，再按 (0.1s+T_s) 分段带限缩放。"""
    x = np.asarray(x, dtype=np.float64)
    N = int(x.size)
    target_frames = int(target_frames)
    if target_frames == N:
        return x.copy()
    if not np.any(x != 0.0):
        return np.zeros(target_frames, dtype=np.float64)
    tbl = _simple_v18_event_arrays(x, fs, target_frames, lo_hz, hi_hz)
    if tbl.get("identity"):
        return x.copy()
    if tbl.get("deg_zero"):
        return _v18_resample_bandlimited_cached(x, target_frames)
    ts = float(tbl["ts"])
    cz = tbl["cz"]
    anchors = tbl["anchors"]
    nat = tbl["nat"]
    ris = tbl["ris"]
    rawlen = tbl["rawlen"]
    eff_end = tbl["eff_end"]
    insertion = bool(tbl["insertion"])
    # 首段起点：正常用第一个过零点；若开头是静音保底（raw 事件）且它的
    # 锚点在第一个实际过零之前，则用该保底锚点。前缀 [0,start) 原样保留。
    start = int(cz[0])
    if anchors.size and int(anchors[0]) < start and not bool(nat[0]):
        start = int(anchors[0])
    cutpts = np.unique(anchors[nat])
    if cutpts.size == 0:
        cutpts = cz
    bounds = _simple_v18_boundaries(N, fs, ts, cutpts, start)
    K = int(bounds.size - 1)
    seg_ids = np.searchsorted(bounds, anchors, side="right") - 1
    seg_ids = np.clip(seg_ids, 0, K - 1)
    if np.any(eff_end > bounds[seg_ids + 1]):
        bad = int(np.flatnonzero(eff_end > bounds[seg_ids + 1])[0])
        raise RuntimeError("simple V18 boundary cuts event cycle: anchor=%d end=%d bound=%d"
                           % (int(anchors[bad]), int(eff_end[bad]),
                              int(bounds[seg_ids[bad] + 1])))
    counts = np.bincount(seg_ids, minlength=K).astype(np.int64)
    seg_lens = np.diff(bounds).astype(np.int64)
    sign = 1.0 if insertion else -1.0
    nominal = seg_lens.astype(np.float64) + sign * counts.astype(np.float64) * ts
    # 用累计目标取整，避免分段很多时每段各自round的误差累积把最后一段压成负。
    cum = np.cumsum(nominal, dtype=np.float64)
    cum_round = np.floor(cum + 0.5).astype(np.int64)
    Q = np.empty(K, dtype=np.int64)
    Q[0] = cum_round[0]
    if K > 1:
        Q[1:] = np.diff(cum_round)
    # 最后一段吸收所有舍入和 n*T 与全局目标之间的残余。
    Q[-1] = (target_frames - start) - int(np.sum(Q[:-1]))
    if np.any(Q <= 0):
        ibad = int(np.flatnonzero(Q <= 0)[0])
        raise RuntimeError(
            "simple V18 non-positive target segment length: idx=%d/%d Q=%d "
            "nominal_sum=%.2f target_minus_start=%d lastQ=%d last_bounds=%s"
            % (ibad, K, int(Q[ibad]), float(np.sum(nominal)),
               target_frames - start, int(Q[-1]),
               (int(bounds[-2]), int(bounds[-1]))))

    out = np.empty(target_frames, dtype=np.float64)
    out[:start] = x[:start]
    pos = start
    # anchors sorted → seg_ids nondecreasing; pointers avoid scanning all events per segment.
    ev_start = 0
    for i in range(K):
        a = int(bounds[i]); b = int(bounds[i + 1])
        while ev_start < anchors.size and int(anchors[ev_start]) < a:
            ev_start += 1
        ev_end = ev_start
        while ev_end < anchors.size and int(anchors[ev_end]) < b:
            ev_end += 1
        # 边界恰是 anchor 时它属于下一段；上面 < b 已排除等于 b 的事件。
        seg = x[a:b]
        blk = _simple_v18_build_segment(
            seg, a, anchors[ev_start:ev_end], nat[ev_start:ev_end],
            ris[ev_start:ev_end], rawlen[ev_start:ev_end], cz, insertion)
        # 即使有跳过（密度过高）也仍按事件数算 nominal；重采样吸收。
        ev_start = ev_end
        q = int(Q[i])
        if blk.size == q:
            yb = blk
        else:
            yb = _v18_resample_bandlimited_cached(blk, q)
        if yb.size != q:
            raise RuntimeError("simple V18 block resample length mismatch")
        out[pos:pos + q] = yb
        pos += q
    if pos != target_frames:
        raise RuntimeError("simple V18 output length mismatch")
    return out


def stretch_band_v18(x, fs, target_frames, lo_hz, hi_hz, method="auto"):
    """单线程 V18 单带核心。

    method="fast" 用向量化规划 + 全局分段线性 gather；method="reference"
    只保留作旧 5/4 周期规则的逐事件历史参考（不再作为正式路径）。
    """
    x = np.asarray(x, dtype=np.float64)
    if target_frames == x.size:
        return x.copy()
    if not np.any(x != 0.0):
        return np.zeros(int(target_frames), dtype=np.float64)
    if method in ("auto", "simple"):
        return _stretch_band_v18_simple(x, fs, target_frames, lo_hz, hi_hz)
    if method == "reference":
        plan = plan_band_v18(x, fs, target_frames, lo_hz, hi_hz)
        if plan["mode"] == "deg_zero":
            return v17._resample_bandlimited_to_frames(x, int(target_frames))
        return _assemble_events(x, target_frames, plan["edits"], plan["cz"])
    plan = plan_band_v18_fast(x, fs, target_frames, lo_hz, hi_hz)
    if plan["mode"] == "deg_zero":
        return v17._resample_bandlimited_to_frames(x, int(target_frames))
    return _assemble_events_fast(x, target_frames, plan)


def _stretch_channel_v18(xch, fs, target_frames, verbose=False, cleanup_cache=None):
    """单线程一个声道的完整 H46 分带→V18 核心→逐带 cleanup/能量校正→整声道 EQ。

    返回 (high, low)：high 已做整声道 RMS 恢复和静态后 EQ；low 为 0–28.284Hz
    线性时间插值支路（未做 cleanup/EQ），与 V17 口径一致。
    """
    xch = np.asarray(xch, dtype=np.float64)
    n = int(xch.size)
    target_frames = int(target_frames)
    edges = gpu2pipe._fixed_band_edges()
    last = len(edges) - 1
    freqs = np.fft.rfftfreq(n, 1.0 / float(fs))
    df = gpu2pipe.STANDARD_BAND_FS / float(n)
    widths = v17.band_transition_widths(edges, df)
    nyq = float(fs) / 2.0
    X = np.fft.rfft(xch)
    h = v17._highpass_mask(freqs, edges[1], df, nyq, widths[1])
    z_prev = np.fft.irfft(X * h, n=n)
    del h
    low = xch - z_prev
    low_out = v17._resample_linear(low, target_frames)
    del low
    acc = np.zeros(target_frames, dtype=np.float64)
    t0 = time.perf_counter()
    for k in range(1, last):
        if k + 1 < last:
            h = v17._highpass_mask(freqs, edges[k + 1], df, nyq, widths[k + 1])
            z_next = np.fft.irfft(X * h, n=n)
            del h
            band = z_prev - z_next
            z_prev = z_next
        else:
            band = z_prev
            z_prev = None
        in_power = float(np.dot(band, band) / max(1, band.size))
        if np.any(band != 0.0):
            y = stretch_band_v18(band, fs, target_frames, edges[k], edges[k + 1])
            cleaned, _ = _fft_cleanup_cpu_cached(y.astype(np.float32), edges[k],
                                                 edges[k + 1], fs, cleanup_cache)
            yclean = cleaned.astype(np.float64, copy=False)
            out_power = float(np.dot(yclean, yclean) / max(1, yclean.size))
            gain_k = 1.0
            if out_power > 0.0 and in_power > 0.0:
                ratio = in_power / out_power
                if ratio > 0.0 and math.isfinite(ratio):
                    gain_k = min(max(math.sqrt(ratio), 10.0 ** (-12.0 / 20.0)),
                                 10.0 ** (12.0 / 20.0))
            acc += yclean * gain_k
            del y, cleaned, yclean
        del band
        if verbose and (k == 1 or k == last - 1 or k % 8 == 0):
            print("[v18] band %d/%d done %.1fs" % (k, last - 1, time.perf_counter() - t0),
                  file=sys.stderr, flush=True)
    rms_in = float(np.sqrt(np.mean(xch * xch)))
    rms_raw = float(np.sqrt(np.mean(acc * acc)))
    if rms_in > 0.0 and rms_raw > 0.0:
        acc *= rms_in / rms_raw
    high = gpu2pipe._apply_power_equalizer_cpu_gpu_style(acc, fs)
    return high, low_out


def stretch_signal_v18_components(data, fs, target_frames, verbose=False):
    """2D (frames, channels) → (high, low)，各自长度 target_frames。"""
    data = np.asarray(data, dtype=np.float64)
    if data.ndim != 2:
        raise ValueError("data must be 2-D")
    nch = int(data.shape[1])
    high = np.empty((int(target_frames), nch), dtype=np.float64)
    low = np.empty_like(high)
    cleanup_cache = {}
    for ch in range(nch):
        h, l = _stretch_channel_v18(data[:, ch], fs, target_frames, verbose=verbose,
                                    cleanup_cache=cleanup_cache)
        high[:, ch] = h
        low[:, ch] = l
    return high, low


V18_CHUNK_SECONDS = 40.0
V18_CHUNK_OVERLAP_SECONDS = 0.2
# 长文件外层分段：不再固定落在标称时间点，而是在标称点 ±5 s 内直接找
# 0.2 s 细窗的最低响度剪口（无粗窗），再取细窗内最近的过零点。
# 实际搜索半宽还会被 V18_CHUNK_WORK_FRAMES 的工作帧预算夹紧
# （例如 48k/1.2 时约 ±1.5 s）。
V18_CHUNK_SEARCH_SECONDS = 5.0
V18_CHUNK_LOUDNESS_FINE_SECONDS = 0.2
V18_CHUNK_LOUDNESS_HOP_SECONDS = 0.01
# 峰值内存实测：test.wav 26s(R1.038,pitch+1,8线程)约1.39GB；按工作帧数线性估计。
# 每块核心/输出工作帧上限2.4M，留出完整输入(1.1GB)和临时输出memmap后仍<6GB。
V18_CHUNK_WORK_FRAMES = 2_400_000
# 长文件流式 spool：固定 2 MiB 未压缩块、zstd 2 级（块 1–4 MiB、级别 1–3）。
# 仅流式路径（stream_output=True，默认 V1）使用；旧 memmap 路径不变。
ZSTD_SPOOL_BLOCK_BYTES = zstd_spool.DEFAULT_BLOCK_BYTES
ZSTD_SPOOL_LEVEL = zstd_spool.DEFAULT_LEVEL


def _v18_chunk_plan(fs, ratio, pitch_semitones):
    s = 2.0 ** (float(pitch_semitones) / 12.0)
    factor = max(1.0, float(ratio), float(ratio) * s)
    length = int(min(round(V18_CHUNK_SECONDS * float(fs)),
                     V18_CHUNK_WORK_FRAMES / factor))
    length = max(1, length)
    overlap = int(min(round(V18_CHUNK_OVERLAP_SECONDS * float(fs)),
                      max(1, length // 4)))
    return length, overlap


def _v18_low_loudness_cut(data, lo, hi, fs):
    """在 data[lo:hi] 内找一个低响度剪口。

    双声道合并平均功率的 RMS（非 LUFS）：
      1. 在整个搜索区间上按 10 ms hop 离散滑动 0.2 s 细窗，找功率最低的位置；
      2. 在细窗里取离中心最近的跨零边界（双声道中点），找不到就取 |mid| 最小处。
    返回 (cut, fine_db, fine_lo, fine_hi, is_zero_cross)。
    """
    lo = max(0, int(lo))
    hi = min(int(data.shape[0]), int(hi))
    m = hi - lo
    if m < 2:
        c = max(0, min(int(data.shape[0]) - 1, lo + m // 2))
        return c, -300.0, c, min(int(data.shape[0]), c + 1), False
    seg = np.asarray(data[lo:hi], dtype=np.float64)
    power = np.mean(seg * seg, axis=1)
    cs = np.empty(m + 1, dtype=np.float64)
    cs[0] = 0.0
    np.cumsum(power, out=cs[1:])
    wf = max(1, min(int(round(V18_CHUNK_LOUDNESS_FINE_SECONDS * float(fs))), m))
    if m > wf:
        hop = max(1, int(round(V18_CHUNK_LOUDNESS_HOP_SECONDS * float(fs))))
        starts = np.arange(0, m - wf + 1, hop, dtype=np.int64)
        fsums = cs[starts + wf] - cs[starts]
        jf = int(starts[int(np.argmin(fsums))])
    else:
        jf = 0
    fine_lo = lo + jf
    fine_hi = fine_lo + wf
    fine_db = 10.0 * math.log10(max((cs[jf + wf] - cs[jf]) / float(wf), 1e-30))
    mid = (seg[jf:jf + wf, 0]
           + (seg[jf:jf + wf, 1] if seg.shape[1] == 2 else 0.0)) * 0.5
    a0 = mid[:-1]
    a1 = mid[1:]
    cross = ((a0 == 0.0) | (a1 == 0.0)
             | ((a0 < 0.0) & (a1 > 0.0))
             | ((a0 > 0.0) & (a1 < 0.0)))
    idx = np.flatnonzero(cross) + 1
    if idx.size:
        center = (fine_lo + fine_hi) // 2
        cand = fine_lo + idx
        cut = int(cand[int(np.argmin(np.abs(cand - center)))])
        zero_ok = True
    else:
        cut = int(fine_lo + int(np.argmin(np.abs(mid))))
        zero_ok = False
    return cut, float(fine_db), int(fine_lo), int(fine_hi), bool(zero_ok)


def _v18_chunk_spans(data, fs_int, ratio, pitch_semitones):
    """长文件外层分段：返回 (spans, cut_records, length, overlap)。

    每一刀在 nominal=上一刀+length（首刀=length）的 ±search 内选最低响度窗。
    相邻块在 cut 两侧共享 overlap 帧，等功率交叉淡化。若找不到合法剪口则退回
    原来的均匀起点方案。
    """
    n = int(data.shape[0])
    length, overlap = _v18_chunk_plan(fs_int, ratio, pitch_semitones)
    if n <= length + overlap:
        return [(0, n)], [], int(length), int(overlap)
    factor = max(1.0, float(ratio),
                 float(ratio) * 2.0 ** (float(pitch_semitones) / 12.0))
    budget = float(V18_CHUNK_WORK_FRAMES) / factor
    headroom = max(0, int(budget - length - overlap))
    half = min(int(round(V18_CHUNK_SEARCH_SECONDS * float(fs_int))),
               int(length // 2), headroom)
    left = overlap // 2
    right = overlap - left
    cuts = []
    records = []
    nominal = float(length)
    while nominal < float(n):
        center = int(round(nominal))
        lo = max(0, center - half)
        hi = min(n - right, center + half)
        if hi - lo < 2:
            break
        cut, fine_db, flo, fhi, zero_ok = _v18_low_loudness_cut(
            data, lo, hi, fs_int)
        if cut <= left or cut + right >= n:
            break
        cuts.append(int(cut))
        records.append({"cut": int(cut), "cut_s": cut / float(fs_int),
                        "fine_window": [int(flo), int(fhi)],
                        "fine_window_s": [flo / float(fs_int), fhi / float(fs_int)],
                        "fine_db": round(fine_db, 3),
                        "zero_cross": bool(zero_ok)})
        nominal = float(cut + length)
    if cuts:
        spans = [(0, min(n, cuts[0] + right))]
        for c0, c1 in zip(cuts, cuts[1:]):
            spans.append((c0 - left, c1 + right))
        spans.append((cuts[-1] - left, n))
    else:
        # 退化兜底：与旧逻辑相同的均匀起点（保持长度上限）。
        step = max(1, length - overlap)
        n_chunks = int(math.ceil(max(0, n - length) / float(step))) + 1
        if n_chunks <= 1:
            spans = [(0, n)]
        else:
            d = (n - length) / float(n_chunks - 1)
            starts = [int(round(i * d)) for i in range(n_chunks)]
            starts[-1] = max(0, n - length)
            spans = [(s, min(n, s + length)) for s in starts]
    return spans, records, int(length), int(overlap)


def _render_full_array(data, fs_int, ratio, pitch_semitones, verbose=False,
                       out_dtype=np.float32):
    """把一段输入完整渲染成保持音高的时长倍率输出；不含峰值归一/写文件。"""
    out_dtype = np.dtype(out_dtype)
    work_dtype = np.float16 if out_dtype == np.float16 else np.float32
    n = int(data.shape[0])
    nc = int(data.shape[1])
    plan = v17.plan_controls(n, fs_int, ratio, pitch_semitones)
    if verbose:
        print("[v18] plan fs=%d frames=%d channels=%d ratio=%.12g pitch=%+.12g "
              "target=%d core=%d actual_pitch=%+.6fcents" %
              (fs_int, n, nc, plan.duration_factor, plan.pitch_semitones,
               plan.frames_out, plan.frames_core, plan.actual_pitch_cents),
              file=sys.stderr, flush=True)
    if plan.needs_core:
        high_core, low_core = stretch_signal_v18_components(
            data, fs_int, plan.frames_core, verbose=verbose)
    else:
        if plan.needs_pitch_resample:
            high_core, low_core = gpu2pipe._split_identity_components(data, fs_int)
        else:
            high_core = low_core = None
    if plan.needs_pitch_resample:
        high_core = np.asarray(high_core, dtype=work_dtype)
        low_core = np.asarray(low_core, dtype=work_dtype)
        high_out = v17._resample_bandlimited_to_frames(high_core, plan.frames_out, axis=0)
        low_out = v17._resample_bandlimited_to_frames(low_core, plan.frames_out, axis=0)
        rms_in = np.sqrt(np.mean(data.astype(np.float32) ** 2, axis=0))
        rms_out = np.sqrt(np.mean(high_out.astype(np.float32) ** 2, axis=0))
        g = np.divide(rms_in, rms_out, out=np.ones(nc, dtype=np.float32),
                      where=rms_out > 0)
        if work_dtype == np.float16:
            high_out = (high_out.astype(np.float32) * g).astype(np.float16)
        else:
            high_out = high_out * g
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
    return y_out.astype(out_dtype, copy=False), plan


def _process_wav_chunked(data, fs_int, input_fs, n_input, up,
                         output_path, ratio, pitch_semitones,
                         verbose, output_format):
    """长音频按≈40s低响度剪口/工作帧预算分块，0.2s等功率交叉淡化，memmap流式写。"""
    N, nch = data.shape
    plan = v17.plan_controls(N, fs_int, ratio, pitch_semitones)
    M = int(plan.frames_out)
    spans, cut_records, length, overlap = _v18_chunk_spans(
        data, fs_int, ratio, pitch_semitones)
    starts = [s for s, _e in spans]
    if verbose:
        print("[v18] chunked plan fs=%d frames=%d channels=%d ratio=%.12g "
              "pitch=%+.12g target=%d core=%d chunk_frames=%d overlap=%d chunks=%d" %
              (fs_int, N, nch, ratio, pitch_semitones, M, plan.frames_core,
               length, overlap, len(spans)), file=sys.stderr, flush=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".noodle_v20_", suffix=".f32",
                                    dir=str(Path(output_path).parent) if Path(output_path).parent.exists() else None)
    os.close(fd)
    try:
        mm = np.memmap(tmp_path, dtype=np.float32, mode="w+", shape=(M, nch))
        prev_end = 0
        t_all = time.perf_counter()
        for i, (start, end) in enumerate(spans):
            a = int(round(ratio * start))
            b = int(round(ratio * end))
            m = b - a
            t0 = time.perf_counter()
            y, _ = _render_full_array(
                data[start:end], fs_int, m / float(end - start),
                pitch_semitones, verbose=False)
            if len(y) != m:
                if len(y) > m:
                    y = y[:m]
                else:
                    y = np.pad(y, ((0, m - len(y)), (0, 0)))
            if i == 0:
                mm[a:b] = y.astype(np.float32, copy=False)
            else:
                # 与上一块在输出端重叠：等功率cos/sin交叉淡化，避免相位不同造成凹口。
                ov = max(0, min(prev_end - a, m, len(y)))
                if ov > 0:
                    u = ((np.arange(ov, dtype=np.float32) + np.float32(1.0))
                         / np.float32(ov + 1.0))
                    old = np.asarray(mm[a:a + ov], dtype=np.float32)
                    w_out = np.cos(np.float32(0.5 * math.pi) * u)[:, None]
                    w_in = np.sin(np.float32(0.5 * math.pi) * u)[:, None]
                    yov = np.asarray(y[:ov], dtype=np.float32)
                    mm[a:a + ov] = (old * w_out
                                    + yov * w_in).astype(np.float32)
                if ov < m:
                    mm[a + ov:b] = y[ov:].astype(np.float32, copy=False)
            prev_end = b
            del y
            if verbose:
                print("[v18] chunk %d/%d done %.1fs total %.1fs" %
                      (i + 1, len(spans), time.perf_counter() - t0,
                       time.perf_counter() - t_all), file=sys.stderr, flush=True)
        mm.flush()
        # 全局峰值扫描（分块，不把整首读入内存）。
        pre = 0.0
        step_scan = 262144
        for pos in range(0, M, step_scan):
            pre = max(pre, float(np.max(np.abs(mm[pos:pos + step_scan]))))
        norm_gain = 1.0 / pre if pre > 1.0 else 1.0
        post = pre * norm_gain if pre > 1.0 else pre
        if output_format == "flac":
            with sf.SoundFile(str(output_path), "w", samplerate=fs_int,
                              channels=nch, format="FLAC", subtype="PCM_24") as out:
                for pos in range(0, M, step_scan):
                    blk = np.asarray(mm[pos:pos + step_scan], dtype=np.float32)
                    out.write(blk * np.float32(norm_gain))
        else:
            from ..export.audio import PCMStreamEncoder
            with PCMStreamEncoder(output_path, output_format, fs_int, nch) as enc:
                for pos in range(0, M, step_scan):
                    blk = np.asarray(mm[pos:pos + step_scan], dtype=np.float32)
                    enc.write(blk * np.float32(norm_gain))
                enc.finish()
        del mm
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
    info = {"frames": M, "fs": fs_int, "channels": int(nch),
            "device": "cpu_v18_single_thread", "input_fs": input_fs,
            "input_frames": int(n_input), "working_frames": int(N),
            "input_upsampled_to_48000": bool(up),
            "ratio": float(plan.duration_factor),
            "pitch_semitones": float(plan.pitch_semitones),
            "actual_duration_factor": plan.actual_duration_factor,
            "actual_pitch_semitones": plan.actual_pitch_semitones,
            "core_ratio": plan.core_ratio, "core_frames": int(plan.frames_core),
            "pre_normalize_peak": pre, "peak": post,
            "normalized_to_0dbfs": bool(pre > 1.0), "normalize_gain": norm_gain,
            "path": str(output_path), "output_format": output_format,
            "audio_dtype": "float32",
            "long_file_chunked": True, "chunk_input_frames": int(length),
            "chunk_overlap_frames": int(overlap), "chunk_count": int(len(starts)),
            "chunk_cut_mode": "low_loudness" if cut_records else "uniform_fallback",
            "chunk_cut_positions": [r["cut"] for r in cut_records],
            "chunk_cut_records": cut_records,
            "chunk_search_seconds": float(V18_CHUNK_SEARCH_SECONDS),
            "chunk_min_loudness_window_seconds": float(V18_CHUNK_LOUDNESS_FINE_SECONDS),
            "chunk_search_hop_seconds": float(V18_CHUNK_LOUDNESS_HOP_SECONDS),
            "chunk_work_frame_budget": int(V18_CHUNK_WORK_FRAMES)}
    if verbose:
        print("[v18] written %s frames=%d fs=%d peak=%.9f chunks=%d" %
              (output_path, plan.frames_out, fs_int, post, len(spans)),
              file=sys.stderr, flush=True)
    return info


MAX_CHUNK_PROCESSES = 8


def _chunk_process_count(num_chunks=None):
    """chunk 进程数。

    仅当 GPU veryslow 入口设置了 NOODLE_STRETCHER_GPU_CHUNK_AUTO=1 时，
    未显式设置 NOODLE_CHUNK_PROCESSES 才按外层块数自动推导，沿用
    "先除法、再向上取整"的思路：

        B = ceil(N / 8)      批次数（8 为并发进程上限）
        P = ceil(N / B)      进程数（把 N 块尽量均衡地分到 B 批）

    例如 N=1 → 1、N=2 → 2、N=9 → 5（5+4）、N=23 → 8（8+8+7）。
    显式设置且非空白时以环境变量为准（仍封顶 MAX_CHUNK_PROCESSES），
    供调试/基准使用；空串、非法值回退到自动值。
    """
    auto = 1
    auto_enabled = (os.environ.get("NOODLE_STRETCHER_GPU_CHUNK_AUTO", "")
                    .strip().lower() in ("1", "true", "yes", "on"))
    if num_chunks is not None and auto_enabled:
        n_chunks = max(1, int(num_chunks))
        if n_chunks > 1:
            batches = (n_chunks + MAX_CHUNK_PROCESSES - 1) // MAX_CHUNK_PROCESSES
            auto = min(MAX_CHUNK_PROCESSES,
                       (n_chunks + batches - 1) // batches)
    raw = os.environ.get("NOODLE_CHUNK_PROCESSES")
    if raw is None or not str(raw).strip():
        return auto
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError):
        return auto
    if n <= 1:
        return 1
    return min(MAX_CHUNK_PROCESSES, n)


def _chunk_inner_worker_count(process_count):
    """每个 chunk worker 的 V20 带内线程默认值：min(4, ceil(9 / P))。"""
    p = max(1, int(process_count))
    return max(1, min(4, (9 + p - 1) // p))


def _chunk_start_stagger_seconds():
    """相邻 chunk worker 的启动间隔（秒）；NOODLE_CHUNK_STAGGER_S，默认 2。"""
    raw = os.environ.get("NOODLE_CHUNK_STAGGER_S", "2")
    try:
        n = float(raw)
    except (TypeError, ValueError):
        return 2.0
    return max(0.0, n)


def _chunk_dispatch_mode():
    """外层块分派方式；NOODLE_CHUNK_DISPATCH=dynamic|static，默认 dynamic。

    dynamic：所有 worker 共用一份“长块优先”的任务表，启动后原子领取下一块；
    static：保持旧的 i % P 轮询预分配。无法识别的值回退到默认 dynamic。
    """
    raw = os.environ.get("NOODLE_CHUNK_DISPATCH", "dynamic")
    raw = str(raw).strip().lower()
    if raw in ("static", "round_robin", "round-robin"):
        return "static"
    return "dynamic"


def _chunk_worker_command(job_path):
    job_path = str(job_path)
    if getattr(sys, "frozen", False):
        return [sys.executable, "--chunk-worker", job_path]
    return [sys.executable, "-m", "noodle_stretcher", "--chunk-worker", job_path]


class _WorkerJobGuard:
    """Windows：父进程被强制结束时，由系统关闭 job 一并结束其 chunk worker。"""

    def __init__(self):
        self._handle = None
        self._kernel32 = None
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes

            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            k.CreateJobObjectW.restype = wintypes.HANDLE
            k.SetInformationJobObject.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                wintypes.DWORD]
            k.SetInformationJobObject.restype = wintypes.BOOL
            k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                      wintypes.DWORD]
            k.OpenProcess.restype = wintypes.HANDLE
            k.AssignProcessToJobObject.argtypes = [
                wintypes.HANDLE, wintypes.HANDLE]
            k.AssignProcessToJobObject.restype = wintypes.BOOL
            k.CloseHandle.argtypes = [wintypes.HANDLE]
            k.CloseHandle.restype = wintypes.BOOL

            class _IoCounters(ctypes.Structure):
                _fields_ = [(name, ctypes.c_ulonglong) for name in (
                    "ReadOperationCount", "WriteOperationCount",
                    "OtherOperationCount", "ReadTransferCount",
                    "WriteTransferCount", "OtherTransferCount")]

            class _BasicLimits(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _ExtendedLimits(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BasicLimits),
                    ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            job = k.CreateJobObjectW(None, None)
            if not job:
                return
            limits = _ExtendedLimits()
            # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE；最后一个 job 句柄关闭即杀进程。
            limits.BasicLimitInformation.LimitFlags = 0x00002000
            if not k.SetInformationJobObject(
                    job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                k.CloseHandle(job)
                return
            self._handle = job
            self._kernel32 = k
        except Exception:
            self._handle = None
            self._kernel32 = None

    def assign(self, proc):
        if not self._handle:
            return False
        hproc = self._kernel32.OpenProcess(
            0x0001 | 0x0100, False, int(proc.pid))  # TERMINATE | SET_QUOTA
        if not hproc:
            return False
        try:
            return bool(self._kernel32.AssignProcessToJobObject(
                self._handle, hproc))
        finally:
            self._kernel32.CloseHandle(hproc)

    def close(self):
        handle, self._handle = self._handle, None
        if handle:
            try:
                self._kernel32.CloseHandle(handle)
            except Exception:
                pass


def _stop_worker_processes(procs):
    """终止并等待 worker，避免强杀父进程或异常后留下 GPU/临时文件占位。"""
    for item in procs:
        proc = item["proc"]
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
    deadline = time.perf_counter() + 5.0
    for item in procs:
        proc = item["proc"]
        if proc.poll() is not None:
            continue
        try:
            proc.wait(timeout=max(0.1, deadline - time.perf_counter()))
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=5.0)
            except Exception:
                pass


def _render_chunks_in_processes(data, fs_int, ratio, pitch_semitones, spans,
                                output_path, process_count, verbose,
                                trace=None):
    """把独立外层块交给最多 MAX_CHUNK_PROCESSES 个持久工作进程渲染。

    工作进程只读共享的 input.raw（float32），每块写独立 chunk_XXXX.raw；
    父进程随后按原顺序写 spool 并做重叠区 blending，协议与串行路径一致。
    """
    nch = int(data.shape[1])
    pcount = max(2, min(MAX_CHUNK_PROCESSES, int(process_count), len(spans)))
    parent = Path(output_path).resolve().parent
    base_dir = parent if parent.exists() else Path(tempfile.gettempdir())
    workdir = Path(tempfile.mkdtemp(prefix=".noodle_chunks_", dir=str(base_dir)))
    procs = []
    job_guard = _WorkerJobGuard()
    keep_workdir = False
    t0 = time.perf_counter()
    owned_trace = False
    if trace is None:
        # 正常由 _process_wav_chunked_stream 传入父进程 trace；直接调用本函数
        # 且显式开启 trace 时仍能落一份 render 级记录。
        trace = chunk_trace.open_trace("parent_render_trace.jsonl")
        owned_trace = trace is not None
    try:
        raw_path = workdir / "input.raw"
        t_input = time.perf_counter()
        np.ascontiguousarray(data, dtype="<f4").tofile(str(raw_path))
        input_raw_s = time.perf_counter() - t_input
        specs = []
        for i, (start, end) in enumerate(spans):
            a = int(round(ratio * start))
            b = int(round(ratio * end))
            specs.append({"i": int(i), "start": int(start), "end": int(end),
                          "m": int(b - a)})
        dispatch = _chunk_dispatch_mode()
        if dispatch == "static":
            buckets = [[] for _ in range(pcount)]
            for spec in specs:
                buckets[spec["i"] % pcount].append(spec)
        else:
            # 动态领取：每个 worker 拿同一份“长块优先”任务表，各自用原子锁
            # 争抢下一块；先领长块可以缩短最后只剩短块/长块尾巴的等待。
            ordered = sorted(specs, key=lambda s: (-(s["end"] - s["start"]),
                                                    s["i"]))
            buckets = [list(ordered) for _ in range(pcount)]
        env = os.environ.copy()
        default_inner = _chunk_inner_worker_count(pcount)
        env.setdefault("V20_WORKERS", str(default_inner))
        inner_workers = int(env["V20_WORKERS"])
        env["NOODLE_STRETCHER_HIDDEN_CHILD"] = "1"
        stagger_s = _chunk_start_stagger_seconds()
        if trace is not None:
            trace.emit("render_plan", chunks=len(specs),
                       processes_requested=int(process_count),
                       processes_actual=pcount, dispatch=dispatch,
                       stagger_s=stagger_s, inner_workers=inner_workers,
                       input_frames=int(data.shape[0]), channels=nch,
                       input_raw_bytes=int(data.size) * 4,
                       input_raw_s=round(input_raw_s, 6))
        for wi, bucket in enumerate(buckets):
            if not bucket:
                continue
            if stagger_s > 0.0 and procs:
                time.sleep(stagger_s)
            job = {"input_raw": str(raw_path),
                   "shape": [int(data.shape[0]), nch], "fs": int(fs_int),
                   "pitch": float(pitch_semitones), "out_dir": str(workdir),
                   "dispatch": dispatch,
                   "n_chunks": len(specs), "chunks": bucket,
                   "worker_index": int(wi)}
            job_path = workdir / f"job_{wi}.json"
            job_path.write_text(json.dumps(job), encoding="utf-8")
            log_path = workdir / f"worker_{wi}.log"
            log_fh = open(log_path, "wb")
            cmd = _chunk_worker_command(job_path)
            proc = subprocess.Popen(
                cmd, env=env, stdout=log_fh, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            job_guard.assign(proc)
            procs.append({"idx": wi, "proc": proc, "log_fh": log_fh,
                          "log_path": log_path})
            if trace is not None:
                trace.emit("worker_spawn", index=wi, pid=int(proc.pid),
                           chunks=len(bucket),
                           t_since_render_start_s=round(
                               time.perf_counter() - t0, 6))
            if verbose and stagger_s > 0.0:
                print("[v18] chunk worker %d launched %.1fs after t0" %
                      (wi, time.perf_counter() - t0),
                      file=sys.stderr, flush=True)
        results = {}
        last_done = -1
        stopping = False
        t_wait = time.perf_counter()
        if trace is not None:
            trace.emit("workers_wait_start", workers=len(procs))
        while True:
            all_done = True
            for item in procs:
                rc = item["proc"].poll()
                if rc is None:
                    all_done = False
                elif item["idx"] not in results:
                    results[item["idx"]] = rc
            done = sum(
                1 for spec in specs
                if (workdir / ("chunk_%04d.raw" % spec["i"])).exists())
            if verbose and done != last_done:
                now = time.perf_counter() - t0
                print("[v18] chunk %d/%d done %.1fs total %.1fs "
                      "(chunk-processes=%d)" %
                      (done, len(specs), now, now, pcount),
                      file=sys.stderr, flush=True)
                last_done = done
            if all_done:
                break
            if not stopping and any(rc != 0 for rc in results.values()):
                stopping = True
                _stop_worker_processes(procs)
                continue
            time.sleep(0.5)
        for item in procs:
            try:
                item["log_fh"].close()
            except Exception:
                pass
        failed = []
        for item in procs:
            rc = results.get(item["idx"], item["proc"].wait())
            if rc != 0:
                failed.append((item["idx"], rc, item["log_path"]))
        if failed:
            msgs = []
            for wi, rc, lp in failed:
                try:
                    txt = Path(lp).read_text(encoding="utf-8",
                                             errors="replace")[-2000:]
                except Exception:
                    txt = ""
                msgs.append("worker %d rc=%d\n%s" % (wi, rc, txt))
            raise RuntimeError("chunk worker failed: " + "\n".join(msgs))
        if trace is not None:
            trace.emit("workers_wait_done",
                       elapsed_s=round(time.perf_counter() - t_wait, 6),
                       returncodes={str(k): int(v)
                                    for k, v in sorted(results.items())})
            trace.emit("render_done",
                       elapsed_s=round(time.perf_counter() - t0, 6),
                       processes=pcount, inner_workers=inner_workers)
        if verbose:
            print("[v18] chunk-process workers done %.1fs "
                  "(processes=%d workers/process=%d)" %
                  (time.perf_counter() - t0, pcount, inner_workers),
                  file=sys.stderr, flush=True)
        keep_workdir = True
        return str(workdir), pcount, inner_workers
    except BaseException:
        _stop_worker_processes(procs)
        raise
    finally:
        job_guard.close()
        for item in procs:
            try:
                item["log_fh"].close()
            except Exception:
                pass
        if not keep_workdir:
            shutil.rmtree(workdir, ignore_errors=True)
        if owned_trace and trace is not None:
            trace.close()


def _process_wav_chunked_stream(data, fs_int, input_fs, n_input, up,
                                output_path, ratio, pitch_semitones,
                                verbose, output_format,
                                sample_dtype=np.float32):
    """V21第一阶段：与chunked相同的≈40s低响度剪口/0.2s交叠，输出写固定块 zstd spool。

    访问模式不变：按偏移回写重叠区、顺序读取扫描/编码；zstd spool 只做无损字节
    容器，块大小/级别见 ZSTD_SPOOL_BLOCK_BYTES / ZSTD_SPOOL_LEVEL。zstd 不可用或
    压缩失败时由 spool 在块级回退为未压缩记录，输出不变。
    """
    N, nch = data.shape
    storage_dtype = np.dtype(sample_dtype)
    if storage_dtype == np.float16:
        storage_code = "<f2"
    elif storage_dtype == np.float32:
        storage_code = "<f4"
    else:
        raise ValueError("sample_dtype must be float16 or float32")
    plan = v17.plan_controls(N, fs_int, ratio, pitch_semitones)
    M = int(plan.frames_out)
    spans, cut_records, length, overlap = _v18_chunk_spans(
        data, fs_int, ratio, pitch_semitones)
    starts = [s for s, _e in spans]
    if verbose:
        print("[v18] chunked plan fs=%d frames=%d channels=%d ratio=%.12g "
              "pitch=%+.12g target=%d core=%d chunk_frames=%d overlap=%d chunks=%d streaming=1" %
              (fs_int, N, nch, ratio, pitch_semitones, M, plan.frames_core,
               length, overlap, len(spans)), file=sys.stderr, flush=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".noodle_v21_stream_", suffix=".zst",
                                    dir=str(Path(output_path).parent) if Path(output_path).parent.exists() else None)
    os.close(fd)
    spool = None
    row_bytes = nch * storage_dtype.itemsize
    proc_workers = _chunk_process_count(len(spans))
    chunk_workdir = None
    actual_proc_count = 1
    inner_workers = None
    trace = chunk_trace.open_trace("parent_trace.jsonl")
    t_pipeline = time.perf_counter()
    if trace is not None:
        trace.emit("pipeline_start", input_frames=int(data.shape[0]),
                   channels=nch, ratio=float(ratio),
                   target_frames=int(M), chunk_count=len(spans),
                   requested_processes=proc_workers,
                   stagger_s=_chunk_start_stagger_seconds(),
                   dispatch=_chunk_dispatch_mode(),
                   storage_dtype=str(storage_dtype))
    try:
        spool = zstd_spool.ChunkedZstdSpool(
            tmp_path, block_bytes=int(ZSTD_SPOOL_BLOCK_BYTES),
            level=int(ZSTD_SPOOL_LEVEL), shuffle_lanes=int(row_bytes))
        if proc_workers > 1 and len(spans) >= 2 and storage_dtype == np.float32:
            if verbose:
                print("[v18] chunk-processes requested=%d spans=%d "
                      "stagger=%.2fs dispatch=%s; preparing workers" %
                      (proc_workers, len(spans),
                       _chunk_start_stagger_seconds(),
                       _chunk_dispatch_mode()),
                      file=sys.stderr, flush=True)
            chunk_workdir, actual_proc_count, inner_workers = \
                _render_chunks_in_processes(
                    data, fs_int, ratio, pitch_semitones, spans,
                    output_path, proc_workers, verbose, trace=trace)
            if trace is not None:
                trace.emit("render_request_done",
                           elapsed_s=round(time.perf_counter() - t_pipeline, 6),
                           chunk_processes=int(actual_proc_count),
                           inner_workers=inner_workers)
        prev_end = 0
        t_all = time.perf_counter()
        if trace is not None:
            trace.emit("merge_start")
        for i, (start, end) in enumerate(spans):
            a = int(round(ratio * start))
            b = int(round(ratio * end))
            m = b - a
            t0 = time.perf_counter()
            if chunk_workdir is not None:
                chunk_path = os.path.join(chunk_workdir,
                                          "chunk_%04d.raw" % i)
                y = np.fromfile(chunk_path, dtype=np.float32).reshape(m, nch)
                try:
                    os.unlink(chunk_path)
                except OSError:
                    pass
            else:
                y, _ = _render_full_array(
                    data[start:end], fs_int, m / float(end - start),
                    pitch_semitones, verbose=False, out_dtype=storage_dtype)
            if len(y) != m:
                if len(y) > m:
                    y = y[:m]
                else:
                    y = np.pad(y, ((0, m - len(y)), (0, 0)))
            if i == 0:
                spool.write_at(a * row_bytes,
                               np.ascontiguousarray(y, dtype=storage_code).tobytes())
            else:
                ov = max(0, min(prev_end - a, m, len(y)))
                if ov > 0:
                    old = np.frombuffer(
                        spool.read_at(a * row_bytes, ov * row_bytes),
                        dtype=storage_code).reshape(ov, nch).astype(np.float32)
                    u = ((np.arange(ov, dtype=np.float32) + np.float32(1.0))
                         / np.float32(ov + 1.0))
                    w_out = np.cos(np.float32(0.5 * math.pi) * u)[:, None]
                    w_in = np.sin(np.float32(0.5 * math.pi) * u)[:, None]
                    yov = np.asarray(y[:ov], dtype=np.float32)
                    blend = (old * w_out + yov * w_in).astype(storage_dtype)
                    blend = np.ascontiguousarray(blend, dtype=storage_code)
                    spool.write_at(a * row_bytes, blend.tobytes())
                if ov < m:
                    spool.write_at((a + ov) * row_bytes,
                                   np.ascontiguousarray(y[ov:], dtype=storage_code).tobytes())
            prev_end = b
            del y
            if verbose and chunk_workdir is None:
                print("[v18] chunk %d/%d done %.1fs total %.1fs" %
                      (i + 1, len(spans), time.perf_counter() - t0,
                       time.perf_counter() - t_all), file=sys.stderr, flush=True)
        if verbose and chunk_workdir is not None:
            print("[v18] chunk-process merge done %.1fs" %
                  (time.perf_counter() - t_all), file=sys.stderr, flush=True)
        spool.flush()
        expect = M * row_bytes
        if spool.size != expect:
            raise RuntimeError("chunk spool size mismatch %d != %d" % (spool.size, expect))
        if trace is not None:
            trace.emit("merge_done",
                       elapsed_s=round(time.perf_counter() - t_all, 6),
                       spool_bytes=int(spool.size))
        # 全局峰值扫描（分块读盘，不把整首放进进程内存）。
        pre = 0.0
        step_scan = 262144
        t_peak = time.perf_counter()
        if trace is not None:
            trace.emit("peak_scan_start")
        for pos in range(0, M, step_scan):
            n = min(step_scan, M - pos)
            buf = np.frombuffer(spool.read_at(pos * row_bytes, n * row_bytes),
                                dtype=storage_code)
            pre = max(pre, float(np.max(np.abs(buf))))
        if trace is not None:
            trace.emit("peak_scan_done",
                       elapsed_s=round(time.perf_counter() - t_peak, 6),
                       pre_normalize_peak=float(pre))
        norm_gain = 1.0 / pre if pre > 1.0 else 1.0
        post = pre * norm_gain if pre > 1.0 else pre
        t_encode = time.perf_counter()
        if trace is not None:
            trace.emit("encode_start", output_format=str(output_format))
        if output_format == "flac":
            with sf.SoundFile(str(output_path), "w", samplerate=fs_int,
                              channels=nch, format="FLAC", subtype="PCM_24") as out:
                for pos in range(0, M, step_scan):
                    n = min(step_scan, M - pos)
                    blk = np.frombuffer(
                        spool.read_at(pos * row_bytes, n * row_bytes),
                        dtype=storage_code).reshape(n, nch).astype(np.float32)
                    out.write(blk * np.float32(norm_gain))
        else:
            from ..export.audio import PCMStreamEncoder
            with PCMStreamEncoder(output_path, output_format, fs_int, nch) as enc:
                for pos in range(0, M, step_scan):
                    n = min(step_scan, M - pos)
                    blk = np.frombuffer(
                        spool.read_at(pos * row_bytes, n * row_bytes),
                        dtype=storage_code).reshape(n, nch).astype(np.float32)
                    enc.write(blk * np.float32(norm_gain))
                enc.finish()
        if trace is not None:
            trace.emit("encode_done",
                       elapsed_s=round(time.perf_counter() - t_encode, 6),
                       output_format=str(output_format), output_frames=int(M))
        spool_stats = spool.stats()
    finally:
        try:
            if spool is not None:
                spool.close()
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            if chunk_workdir is not None:
                shutil.rmtree(chunk_workdir, ignore_errors=True)
            if trace is not None:
                try:
                    trace.emit(
                        "pipeline_exit",
                        elapsed_s=round(time.perf_counter() - t_pipeline, 6))
                finally:
                    trace.close()
    info = {"frames": M, "fs": fs_int, "channels": int(nch),
            "device": "cpu_v21_shared_acc_stream", "input_fs": input_fs,
            "input_frames": int(n_input), "working_frames": int(N),
            "input_upsampled_to_48000": bool(up),
            "ratio": float(plan.duration_factor),
            "pitch_semitones": float(plan.pitch_semitones),
            "actual_duration_factor": plan.actual_duration_factor,
            "actual_pitch_semitones": plan.actual_pitch_semitones,
            "core_ratio": plan.core_ratio, "core_frames": int(plan.frames_core),
            "pre_normalize_peak": pre, "peak": post,
            "normalized_to_0dbfs": bool(pre > 1.0), "normalize_gain": norm_gain,
            "path": str(output_path), "output_format": output_format,
            "audio_dtype": "float16" if storage_dtype == np.float16 else "float32",
            "long_file_chunked": True, "streaming_output": True,
            "chunk_processes": int(actual_proc_count),
            "chunk_process_internal_workers": inner_workers,
            "chunk_input_frames": int(length), "chunk_overlap_frames": int(overlap),
            "chunk_count": int(len(starts)),
            "chunk_cut_mode": "low_loudness" if cut_records else "uniform_fallback",
            "chunk_cut_positions": [r["cut"] for r in cut_records],
            "chunk_cut_records": cut_records,
            "chunk_search_seconds": float(V18_CHUNK_SEARCH_SECONDS),
            "chunk_min_loudness_window_seconds": float(V18_CHUNK_LOUDNESS_FINE_SECONDS),
            "chunk_search_hop_seconds": float(V18_CHUNK_LOUDNESS_HOP_SECONDS),
            "chunk_work_frame_budget": int(V18_CHUNK_WORK_FRAMES),
            "spool_codec": spool_stats["codec"],
            "spool_block_bytes": spool_stats["block_bytes"],
            "spool_zstd_level": spool_stats["level"],
            "spool_shuffle_lanes": spool_stats.get("shuffle_lanes", 1),
            "spool_block_count": spool_stats["block_count"],
            "spool_zstd_blocks": spool_stats["zstd_blocks"],
            "spool_raw_blocks": spool_stats["raw_blocks"],
            "spool_compress_failures": spool_stats["compress_failures"],
            "spool_uncompressed_bytes": spool_stats["uncompressed_bytes"],
            "spool_stored_bytes": spool_stats["stored_bytes"],
            "spool_disk_bytes": spool_stats["disk_bytes"],
            "spool_peak_disk_bytes": spool_stats["peak_disk_bytes"]}
    if verbose:
        print("[v18] written %s frames=%d fs=%d peak=%.9f chunks=%d streaming=1" %
              (output_path, plan.frames_out, fs_int, post, len(spans)),
              file=sys.stderr, flush=True)
    return info


def process_wav(input_path, output_path, ratio=1.2, pitch_semitones=0.0,
                verbose=True, output_format="flac", stream_output=False,
                decode_dtype="float32", fp16_chain=False):
    """单线程 V18 入口：读文件 → 核心 V18 → 末端变调重采样 → 电平/峰值 → 写出。

    原型暂不接入旧 GPU 流水线/分段/UI；只支持 1–2 声道、output_format=flac/opus/aac。
    """
    if output_format not in ("flac", "opus", "aac"):
        raise ValueError("output_format must be flac/opus/aac")
    if decode_dtype not in ("float32", "float16"):
        raise ValueError("decode_dtype must be float32 or float16")
    if fp16_chain:
        decode_dtype = "float16"
        # 旧 memmap 路径固定 f32；FP16 链的长文件统一走 zstd f16 spool。
        stream_output = True
    probe = sf.info(str(input_path))
    # soundfile 不支持直接 decode 成 float16：从 float32 解码后立即转 f16，
    # ultrafast 的输入与后续音频缓冲保持 f16。
    input_data, fs_read = sf.read(str(input_path), always_2d=True, dtype="float32")
    if decode_dtype == "float16":
        input_data = input_data.astype(np.float16)
    n_input, nch = input_data.shape
    if n_input < 1:
        raise ValueError("输入音频为空")
    if nch not in (1, 2):
        raise ValueError("V18 单线程参考实现目前只支持 1–2 声道，当前%d" % nch)
    input_fs = int(fs_read)
    data = input_data
    fs_int = input_fs
    up = v17.should_upsample_input(input_fs, pitch_semitones)
    if up:
        data, _gains_up = v17._upsample_input_to_48000(input_data, input_fs)
        fs_int = int(v17.INPUT_UPSAMPLE_TARGET_FS)
        if fp16_chain and data.dtype != np.float16:
            data = data.astype(np.float16)
    n = int(data.shape[0])
    chunk_len, chunk_overlap = _v18_chunk_plan(fs_int, ratio, pitch_semitones)
    if n > chunk_len + chunk_overlap:
        if stream_output:
            return _process_wav_chunked_stream(
                data, fs_int, input_fs, n_input, up, output_path,
                ratio, pitch_semitones, verbose, output_format,
                sample_dtype=(np.float16 if fp16_chain else np.float32))
        return _process_wav_chunked(
            data, fs_int, input_fs, n_input, up, output_path,
            ratio, pitch_semitones, verbose, output_format)
    plan = v17.plan_controls(n, fs_int, ratio, pitch_semitones)
    if verbose:
        print("[v18] plan fs=%d frames=%d channels=%d ratio=%.12g pitch=%+.12g "
              "target=%d core=%d actual_pitch=%+.6fcents" %
              (fs_int, n, nch, plan.duration_factor, plan.pitch_semitones,
               plan.frames_out, plan.frames_core, plan.actual_pitch_cents),
              file=sys.stderr, flush=True)
    if plan.needs_core:
        high_core, low_core = stretch_signal_v18_components(
            data, fs_int, plan.frames_core, verbose=verbose)
    else:
        if plan.needs_pitch_resample:
            high_core, low_core = gpu2pipe._split_identity_components(data, fs_int)
        else:
            high_core = low_core = None
    if plan.needs_pitch_resample:
        high_core = np.asarray(high_core, dtype=np.float32)
        low_core = np.asarray(low_core, dtype=np.float32)
        high_out = v17._resample_bandlimited_to_frames(high_core, plan.frames_out, axis=0)
        low_out = v17._resample_bandlimited_to_frames(low_core, plan.frames_out, axis=0)
        rms_in = np.sqrt(np.mean(data.astype(np.float32) ** 2, axis=0))
        rms_out = np.sqrt(np.mean(high_out.astype(np.float32) ** 2, axis=0))
        g = np.divide(rms_in, rms_out, out=np.ones(nch, dtype=np.float32),
                      where=rms_out > 0)
        high_out = high_out * g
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
    if fp16_chain:
        y_out = np.asarray(y_out, dtype=np.float16)
    pre = float(np.max(np.abs(y_out))) if y_out.size else 0.0
    norm_gain = 1.0
    if pre > 1.0:
        norm_gain = 1.0 / pre
        if fp16_chain:
            y_out = (y_out.astype(np.float32) * np.float32(norm_gain)).astype(np.float16)
        else:
            y_out *= norm_gain
    post = float(np.max(np.abs(y_out))) if y_out.size else 0.0
    # soundfile 只接受 float32/64/int16/32；仅在文件边界转 float32 写出 PCM24。
    y_write = y_out.astype(np.float32, copy=False)
    if output_format == "flac":
        sf.write(str(output_path), y_write, fs_int, format="FLAC", subtype="PCM_24")
    else:
        from ..export.audio import PCMStreamEncoder
        with PCMStreamEncoder(output_path, output_format, fs_int, nch) as enc:
            enc.write(y_write)
            enc.finish()
    info = {"frames": int(plan.frames_out), "fs": fs_int, "channels": int(nch),
            "device": "cpu_v18_single_thread", "input_fs": input_fs,
            "input_frames": int(n_input), "working_frames": int(n),
            "input_upsampled_to_48000": bool(up),
            "ratio": float(plan.duration_factor),
            "pitch_semitones": float(plan.pitch_semitones),
            "actual_duration_factor": plan.actual_duration_factor,
            "actual_pitch_semitones": plan.actual_pitch_semitones,
            "core_ratio": plan.core_ratio, "core_frames": int(plan.frames_core),
            "pre_normalize_peak": pre, "peak": post,
            "normalized_to_0dbfs": bool(pre > 1.0), "normalize_gain": norm_gain,
            "path": str(output_path), "output_format": output_format,
            "input_decode_dtype": decode_dtype,
            "audio_dtype": ("float16_chain" if fp16_chain
                            else "hybrid_f32_fft_f16_band_f32_accum")}
    if verbose:
        print("[v18] written %s frames=%d fs=%d peak=%.9f"
              % (output_path, plan.frames_out, fs_int, post), file=sys.stderr, flush=True)
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description="V18 单线程参考实现（零点周期/固定时间表）")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--ratio", type=float, default=1.2)
    ap.add_argument("--pitch", type=float, default=0.0, help="音高偏移，半音")
    ap.add_argument("--output-format", choices=("flac", "opus", "aac"), default="flac")
    a = ap.parse_args(argv)
    process_wav(a.input, a.output, ratio=a.ratio, pitch_semitones=a.pitch,
                output_format=a.output_format)


if __name__ == "__main__":
    main()
