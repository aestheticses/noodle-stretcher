"""V19（重建）：累计误差选事件 + 自然周期复制 + 立体声共用时间映射。

设计要点（2026-12-26 用户确认）：
- 不再按频带中心周期 T_s 对每个插入副本重采样，也不做 0.1s 分段；
- 以主声道（能量较大者）的过零点产生候选自然周期；
- 用累计时间误差决定在哪些锚点插入/删除整个自然周期，误差保持有界；
- 插入时先取同一事件各声道自然周期长度的平均值，再把各声道副本各自
  带限重采样到这个公共长度，左右插入同样多、同样长的样本，保持时间轴
  同步；主声道以外若没有足够周期信息则退化用主声道周期；
- 最后对整条带做一次极小的全局带限重采样补掉有界残差（不做段级缩放）。
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import math
import sys
import threading
import time

import numpy as np
import scipy.fft as _sfft

from . import v17, v18
from ..gpu import gpu2pipe

# 2026-12-26 用户要求：V19 频带数量不变，分频过渡带相对宽度 0.10→0.02。
# 2027-01-01 用户要求：过渡带宽度与拉长倍率联动，但不要宽到完全盖住带间凹陷。
# 标定点：ratio<=1 为 0.02；1.25x 为 0.03；2x 为 0.08。
# 1x 处斜率为 0，2x 处斜率不为 0；用平滑饱和曲线
#   t=ratio-1, f=0.02 + GAIN*(1-exp(-K*t^2)) 拟合这三点。
# K、GAIN 由 1.25x 和 2x 两个标定点在构建时求出；曲线在 2x 之后继续缓慢
# 趋近约 0.0843，不在 2x 截平。过渡比仍受 4df 下界约束。
V19_TRANSITION_WIDTH_RATIO = 0.02
V19_TRANSITION_WIDTH_RATIO_AT_1_25 = 0.03
V19_TRANSITION_WIDTH_RATIO_AT_2 = 0.08
V19_TRANSITION_WIDTH_RATIO_KNEE = 2.0
V19_TRANSITION_WIDTH_SMOOTH_K = 2.704465208885661
V19_TRANSITION_WIDTH_SMOOTH_GAIN = 0.06430220975908302
# 2026-12-27 WP-D1：整段 FFT 频域滤波是圆周卷积，窗口末尾的后振铃会绕回开头。
# 开头是低电平静音（如《幽蘭操 1》前 0.34s）时，被逐带独立拉伸破坏带间抵消后
# 就成为可听见的衰减杂音。rfft 前在末尾补 V19_FFT_PAD_SECONDS 秒零（只吸收
# 绕回项，irfft 后裁回原长度），中段样本不变。后 EQ 同样处理。
V19_FFT_PAD_SECONDS = 0.5
V19_POSTEQ_PAD_SECONDS = 0.5


def _rms_f32(x):
    """float32 主数据的 RMS：先以 float32 平方，再用 float64 标量求和（不抬升数组）。"""
    if x.size == 0:
        return 0.0
    s = float(np.sum(np.square(x, dtype=np.float32), dtype=np.float64))
    return math.sqrt(s / float(x.size))


def _v19_transition_ratio(ratio):
    """按拉伸倍率求过渡比；压缩和原速返回基准值（向后兼容）。"""
    ratio = float(ratio)
    base = float(V19_TRANSITION_WIDTH_RATIO)
    if not math.isfinite(ratio) or ratio <= 1.0:
        return base
    t = ratio - 1.0
    gain = float(V19_TRANSITION_WIDTH_SMOOTH_GAIN)
    k = float(V19_TRANSITION_WIDTH_SMOOTH_K)
    return base + gain * (1.0 - math.exp(-k * t * t))


def _v19_transition_widths(edges, df, ratio=1.0):
    """V19 相对过渡宽；ratio 为拉伸倍率（target_frames/n_frames）。

    ratio<=1 时沿用旧版固定 V19_TRANSITION_WIDTH_RATIO；ratio>1 时按
    _v19_transition_ratio 的联动曲线加宽。V20/V21 复用该函数，
    但各自传自己的边界和实际拉伸倍率。
    """
    factor = _v19_transition_ratio(ratio)
    widths = [0.0] * len(edges)
    for k in range(1, len(edges) - 1):
        wl = float(edges[k]) - float(edges[k - 1])
        wr = float(edges[k + 1]) - float(edges[k])
        widths[k] = max(4.0 * float(df), factor * min(wl, wr))
    return widths


def _dominant_channel(x):
    p = np.einsum("ij,ij->j", x, x)
    return int(np.argmax(p))


def _apply_posteq_table(y, fs, table):
    """与gpu2pipe._apply_power_equalizer_cpu_gpu_style同式的任意表格后EQ。"""
    y = np.asarray(y, dtype=np.float32)
    n = int(y.size)
    if n == 0:
        return y.copy()
    table = np.asarray(table, dtype=np.float64)
    nfft = n + int(min(n, round(V19_POSTEQ_PAD_SECONDS * float(fs))))
    freqs = np.fft.rfftfreq(nfft, 1.0 / float(fs)).astype(np.float32)
    gain_db = np.interp(freqs, table[:, 0], table[:, 1], left=0.0, right=0.0)
    gain = (10.0 ** (gain_db.astype(np.float64) / 20.0)).astype(np.float32)
    out = _sfft.irfft(_sfft.rfft(y, n=nfft) * gain,
                      n=nfft)[:n].astype(np.float32, copy=False)
    rms_before = _rms_f32(y)
    rms_after = _rms_f32(out)
    if rms_before > 0.0 and rms_after > 0.0:
        out = (out * np.float32(rms_before / rms_after)).astype(np.float32, copy=False)
    return out


def _local_cycle_lengths(x, anchors, ends, master):
    """每个候选锚点处，各声道的自然周期整数长度。

    主声道直接用同向过零点跨度；其他声道取离锚点最近的自身过零点所在
    自然周期。周期太短/没有过零时退回主声道周期。
    """
    m = int(anchors.size)
    nc = int(x.shape[1])
    lengths = np.empty((m, nc), dtype=np.int64)
    lengths[:, master] = ends - anchors
    master_len = lengths[:, master].copy()
    for ch in range(nc):
        if ch == master:
            continue
        cz, _ = v18.zero_crossings(x[:, ch])
        if cz.size < 4:
            lengths[:, ch] = master_len
            continue
        pos = np.searchsorted(cz, anchors)
        left = np.maximum(pos - 1, 0)
        right = np.minimum(pos, cz.size - 1)
        dl = np.abs(cz[left] - anchors)
        dr = np.abs(cz[right] - anchors)
        r = np.where(dl <= dr, left, right).astype(np.int64)
        out = master_len.copy()
        nxt = (r + 2) < cz.size
        if np.any(nxt):
            rr = r[nxt]
            out[nxt] = cz[rr + 2] - cz[rr]
        prev = ~nxt
        if np.any(prev):
            rr = np.maximum(r[prev] - 2, 0)
            out[prev] = cz[r[prev]] - cz[rr]
        # 局部噪声导致异常周期时仍以主声道周期兜底。
        ok = out > 0
        out[~ok] = master_len[~ok]
        lengths[:, ch] = out
    return lengths


def _resample_block_to(seg, q):
    q = int(q)
    if q <= 0:
        return np.empty(0, dtype=np.float64)
    if seg.size == q:
        return seg.copy()
    return v18._v18_resample_bandlimited_cached(seg, q)


def _assemble_insert_v19(x, anchors, ends, counts, periods, qlen):
    N, nc = x.shape
    parts = []
    cursor = 0
    for i in range(int(anchors.size)):
        k = int(counts[i])
        if k <= 0:
            continue
        z = int(anchors[i])
        if z > cursor:
            parts.append(x[cursor:z])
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
            blk[:, ch] = _resample_block_to(seg, q)
        for _ in range(k):
            parts.append(blk)
        cursor = z
    parts.append(x[cursor:])
    return np.concatenate(parts, axis=0) if len(parts) > 1 else x.copy()


def _assemble_delete_v19(x, anchors, ends, skip):
    N, nc = x.shape
    parts = []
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
            parts.append(x[cursor:z])
        cursor = e
    parts.append(x[cursor:])
    return np.concatenate(parts, axis=0) if len(parts) > 1 else x.copy()


def stretch_band_v19_joint(x, fs, target_frames, lo_hz, hi_hz):
    """V19 单带、多声道联合核心。

    x: (N, C) float64，同一频带的各声道（C=1 或2）。
    返回: (target_frames, C) float64。
    """
    x = np.asarray(x, dtype=np.float64)
    if x.ndim == 1:
        x = x[:, None]
    N, nc = x.shape
    target_frames = int(target_frames)
    if target_frames == N:
        return x.copy()
    if not np.any(x != 0.0):
        return np.zeros((target_frames, nc), dtype=np.float64)
    master = _dominant_channel(x)
    cz, _ = v18.zero_crossings(x[:, master])
    if cz.size < 4:
        return v18._v18_resample_bandlimited_cached(x, target_frames, axis=0)
    # 只取同方向（隔一个过零点）的自然周期，彼此不重叠，覆盖全带。
    rr = np.arange(0, int(cz.size) - 2, 2, dtype=np.int64)
    if rr.size == 0:
        return v18._v18_resample_bandlimited_cached(x, target_frames, axis=0)
    anchors = cz[rr].astype(np.int64)
    ends = cz[rr + 2].astype(np.int64)
    periods = _local_cycle_lengths(x, anchors, ends, master)
    m = int(rr.size)
    insertion = target_frames > N
    if insertion:
        avg = np.mean(periods.astype(np.float64), axis=1)
        qlen = np.maximum(1, np.floor(avg + 0.5).astype(np.int64))
        desired_total = target_frames - N
        inserted = 0
        counts = np.zeros(m, dtype=np.int64)
        for i in range(m):
            desired = float(desired_total) * float(anchors[i]) / float(N)
            lag = desired - float(inserted)
            q = int(qlen[i])
            k = 0
            # sigma-delta/累计误差：误差超过半个公共周期时才插入整周期。
            while lag >= 0.5 * q:
                k += 1
                inserted += q
                lag -= q
            counts[i] = k
        if int(inserted) == 0:
            return v18._v18_resample_bandlimited_cached(x, target_frames, axis=0)
        out = _assemble_insert_v19(x, anchors, ends, counts, periods, qlen)
    else:
        total_remove = N - target_frames
        removed = 0
        skip = np.zeros(m, dtype=bool)
        for i in range(m):
            c = int(ends[i] - anchors[i])
            desired = float(total_remove) * (float(anchors[i]) + 0.5 * c) / float(N)
            if desired - float(removed) >= 0.5 * c:
                skip[i] = True
                removed += c
        if removed == 0:
            return v18._v18_resample_bandlimited_cached(x, target_frames, axis=0)
        out = _assemble_delete_v19(x, anchors, ends, skip)
    if out.shape[0] == target_frames:
        return out
    return v18._v18_resample_bandlimited_cached(out, target_frames, axis=0)


def stretch_band_v19(x, fs, target_frames, lo_hz, hi_hz):
    """单声道入口（测试用）。"""
    y = stretch_band_v19_joint(np.asarray(x, dtype=np.float64)[:, None],
                               fs, target_frames, lo_hz, hi_hz)
    return y[:, 0]


def stretch_signal_v19_components(data, fs, target_frames, verbose=False, edges=None,
                                    workers=1, band_target_fs=None,
                                    fixed_gains=None, gain_out=None,
                                    apply_posteq=True, posteq_table=None,
                                    downsample_core=False,
                                    shared_zone_acc=False,
                                    cleanup_order=4, fp16_chain=False,
                                    cleanup_fn=None):
    """双声道联合的 H46 分带→V19→cleanup/逐带能量→整声道 EQ。"""
    # Hybrid: input and FFT stay float32; each split band is stored in
    # float16 below before entering its downsampled / event / cleanup path.
    acc_dtype = np.dtype(np.float16 if fp16_chain else np.float32)
    data = np.ascontiguousarray(data, dtype=acc_dtype)
    if data.ndim != 2:
        raise ValueError("data must be 2-D")
    N, nc = data.shape
    T = int(target_frames)
    if edges is None:
        edges = gpu2pipe._fixed_band_edges()
    if int(workers or 1) > 1:
        return _stretch_signal_v19_components_parallel(
            data, fs, target_frames, verbose=verbose, edges=edges,
            workers=int(workers), band_target_fs=band_target_fs,
            fixed_gains=fixed_gains, gain_out=gain_out,
            apply_posteq=apply_posteq, posteq_table=posteq_table,
            downsample_core=downsample_core,
            shared_zone_acc=shared_zone_acc, cleanup_order=cleanup_order,
            fp16_chain=fp16_chain, cleanup_fn=cleanup_fn)
    if band_target_fs is not None or fixed_gains is not None or gain_out is not None:
        raise ValueError("band_target_fs 多速率路径需要 workers>1")
    last = len(edges) - 1
    fft_pad = int(min(N, round(V19_FFT_PAD_SECONDS * float(fs))))
    nfft = N + fft_pad
    freqs = np.fft.rfftfreq(nfft, 1.0 / float(fs)).astype(np.float32)
    df = gpu2pipe.STANDARD_BAND_FS / float(N)
    widths = _v19_transition_widths(edges, df, ratio=float(T) / float(N))
    nyq = float(fs) / 2.0
    Xs = []
    zprevs = []
    low_out = np.empty((T, nc), dtype=acc_dtype)
    for ch in range(nc):
        xch = data[:, ch]
        X = _sfft.rfft(xch, n=nfft)
        h = v17._highpass_mask(freqs, edges[1], df, nyq, widths[1])
        zp = _sfft.irfft(X * h, n=nfft)[:N]
        Xs.append(X)
        zprevs.append(zp)
        low = xch - zp
        low_out[:, ch] = v17._resample_linear(low, T)
        del h, low
    acc = np.zeros((T, nc), dtype=acc_dtype)
    cleanup_cache = {}

    def _cleanup_local(x, lo, hi, fs_use, cache):
        fn = cleanup_fn if cleanup_fn is not None else v18._fft_cleanup_cpu_cached
        if int(cleanup_order) == 4:
            return fn(x, lo, hi, fs_use, cache)
        return fn(x, lo, hi, fs_use, cache, order=int(cleanup_order))

    t0 = time.perf_counter()
    for k in range(1, last):
        if k + 1 < last:
            h = v17._highpass_mask(freqs, edges[k + 1], df, nyq, widths[k + 1])
            bands = np.empty((N, nc), dtype=np.float16)
            for ch in range(nc):
                zn = _sfft.irfft(Xs[ch] * h, n=nfft)[:N]
                bands[:, ch] = zprevs[ch] - zn
                zprevs[ch] = zn
            del h
        else:
            bands = np.column_stack(zprevs).astype(np.float16)
            zprevs = []
        if np.any(bands != 0.0):
            y = stretch_band_v19_joint(bands, fs, T, edges[k], edges[k + 1])
            for ch in range(nc):
                in_power = float(np.sum(np.square(bands[:, ch], dtype=np.float32),
                                        dtype=np.float64) / max(1, N))
                cleaned, _ = _cleanup_local(
                    y[:, ch], edges[k], edges[k + 1], fs, cleanup_cache)
                yclean = cleaned.astype(acc_dtype, copy=False)
                out_power = float(np.sum(
                    np.square(yclean, dtype=np.float32),
                    dtype=np.float64) / max(1, yclean.size))
                gain = 1.0
                if out_power > 0.0 and in_power > 0.0:
                    ratio = in_power / out_power
                    if ratio > 0.0 and math.isfinite(ratio):
                        gain = min(max(math.sqrt(ratio), 10.0 ** (-12.0 / 20.0)),
                                   10.0 ** (12.0 / 20.0))
                if fp16_chain:
                    acc[:, ch] += (yclean.astype(np.float32)
                                   * np.float32(gain)).astype(np.float16)
                else:
                    acc[:, ch] += yclean * np.float32(gain)
                del cleaned, yclean
            del y
        del bands
        if verbose and (k == 1 or k == last - 1 or k % 8 == 0):
            print("[v19] band %d/%d done %.1fs"
                  % (k, last - 1, time.perf_counter() - t0),
                  file=sys.stderr, flush=True)
    high = np.empty((T, nc), dtype=acc_dtype)
    for ch in range(nc):
        rms_in = _rms_f32(data[:, ch])
        rms_raw = _rms_f32(acc[:, ch])
        if rms_in > 0.0 and rms_raw > 0.0:
            if fp16_chain:
                acc[:, ch] = (acc[:, ch].astype(np.float32)
                              * np.float32(rms_in / rms_raw)).astype(np.float16)
            else:
                acc[:, ch] *= np.float32(rms_in / rms_raw)
        out = np.asarray(
            gpu2pipe._apply_power_equalizer_cpu_gpu_style(acc[:, ch], fs),
            dtype=np.float32)
        high[:, ch] = (out.astype(np.float16, copy=False)
                       if fp16_chain else out)
    return high, low_out


def _stretch_signal_v19_components_parallel(data, fs, target_frames, verbose,
                                              edges, workers,
                                              band_target_fs=None,
                                              fixed_gains=None,
                                              gain_out=None,
                                              apply_posteq=True,
                                              posteq_table=None,
                                              downsample_core=False,
                                              shared_zone_acc=False,
                                              cleanup_order=4,
                                              fp16_chain=False,
                                              cleanup_fn=None):
    """V20用的线程并行外层。

    每个worker处理一组交错的活动带（k = 1+w, 1+w+workers,...），各自按
    频带升序累加到线程本地acc，最后按worker编号顺序相加，保证结果确定。
    每个频带独立做 irfft(X*(H_k-H_{k+1}))（实数FFT线性性），省掉全局z链。
    相比顺序telescoping仍是一次irfft/带/声道；scipy.fft比np.fft快数倍。
    """
    # Hybrid: input and FFT stay float32; each split band is stored in
    # float16 below before entering its downsampled / event / cleanup path.
    acc_dtype = np.dtype(np.float16 if fp16_chain else np.float32)
    data = np.ascontiguousarray(data, dtype=acc_dtype)
    N, nc = data.shape
    T = int(target_frames)
    last = len(edges) - 1
    fft_pad = int(min(N, round(V19_FFT_PAD_SECONDS * float(fs))))
    nfft = N + fft_pad
    freqs = np.fft.rfftfreq(nfft, 1.0 / float(fs)).astype(np.float32)
    df = gpu2pipe.STANDARD_BAND_FS / float(N)
    widths = _v19_transition_widths(edges, df, ratio=float(T) / float(N))
    nyq = float(fs) / 2.0
    t0 = time.perf_counter()
    Xs = []
    low_out = np.empty((T, nc), dtype=acc_dtype)
    for ch in range(nc):
        xch = data[:, ch]
        X = _sfft.rfft(xch, n=nfft)
        h = v17._highpass_mask(freqs, edges[1], df, nyq, widths[1])
        zp = _sfft.irfft(X * h, n=nfft)[:N]
        Xs.append(X)
        low = xch - zp
        low_out[:, ch] = v17._resample_linear(low, T)
        del h, low
    del zp

    shared_accs = None
    acc_locks = None
    if shared_zone_acc:
        # V21第一阶段：所有worker直接累加到全进程唯一的大区数组（按大区加锁）。
        # 不再为每个worker保留一份整块大区累加器，省掉大部分常驻内存。
        shared_accs = {}
        acc_locks = {}
        fs_i = int(round(float(fs)))
        raw_tfs = set(int(round(float(x))) for x in np.asarray(band_target_fs).tolist())
        for tf0 in raw_tfs:
            tf = min(fs_i, tf0)
            Mstep = (fs_i // tf) if (tf > 0 and fs_i % tf == 0) else 0
            if Mstep > 1:
                Tds = (T + Mstep - 1) // Mstep
            elif Mstep == 1:
                Tds = T
            else:
                Tds = max(1, int(round(T * (tf / float(fs)))))
            shared_accs[tf] = np.zeros((Tds, nc), dtype=acc_dtype)
            acc_locks[tf] = threading.Lock()

    def _cleanup_cached(x, lo, hi, fs_use, cache):
        if cleanup_fn is not None:
            if int(cleanup_order) == 4:
                return cleanup_fn(x, lo, hi, fs_use, cache)
            return cleanup_fn(x, lo, hi, fs_use, cache,
                              order=int(cleanup_order))
        if int(cleanup_order) == 4:
            return v18._fft_cleanup_cpu_cached(x, lo, hi, fs_use, cache)
        return v18._fft_cleanup_cpu_cached(
            x, lo, hi, fs_use, cache, order=int(cleanup_order))

    def worker(w):
        # 每个worker按目标采样率分组累计低rate输出；最后每个大区只升采样1次
        # （而不是每带一次），大幅减少upfirdn成本。
        acc_w = {} if not shared_zone_acc else None
        local_cleanup_cache = {}
        for k in range(1 + w, last, workers):
            hlo = v17._highpass_mask(freqs, edges[k], df, nyq, widths[k])
            hhi = v17._highpass_mask(freqs, edges[k + 1], df, nyq,
                                     widths[k + 1])
            hlo -= hhi
            del hhi
            bands = np.empty((N, nc), dtype=np.float16)
            for ch in range(nc):
                bands[:, ch] = _sfft.irfft(Xs[ch] * hlo, n=nfft)[:N]
            del hlo
            if np.any(bands):
                tf = int(fs)
                if band_target_fs is not None:
                    tf = min(int(round(float(fs))), int(band_target_fs[k - 1]))
                tf = int(round(float(tf)))
                fs_i = int(round(float(fs)))
                # 频带已经被分频掩膜限带在≤0.22×tf，远低于目标Nyquist，
                # 若fs/tf是整数，直接每M步抽1个样本(抽帧)即可，无需再做
                # 抗混叠resample_poly；后续升采样仍用带限插值。
                Mstep = (fs_i // tf) if (tf > 0 and fs_i % tf == 0) else 0
                if Mstep > 1:
                    Tds = (T + Mstep - 1) // Mstep
                elif Mstep == 1:
                    Tds = T
                else:
                    Tds = max(1, int(round(T * (tf / float(fs)))))
                if not shared_zone_acc and tf not in acc_w:
                    acc_w[tf] = np.zeros((Tds, nc), dtype=acc_dtype)

                def _accumulate_channel(ch, yclean):
                    # 与旧版（先写 yclean_all 再统一累加）同样的标量 gain 运算、
                    # 同样的 += 顺序；只是每声道 cleanup 完立即累加，不再中转一份
                    # (Tds, nc) float64 缓冲。
                    yclean = np.asarray(yclean, dtype=acc_dtype)
                    if fixed_gains is None:
                        if not fp16_chain:
                            # 动态增益路径旧实现用 yclean_all 的列视图做 np.dot；
                            # 列视图与连续数组的 BLAS 求和可能差末位，这里显式还原
                            # 同布局列视图（只有 fixed_gains=None 的旧路径会走）。
                            col = np.empty((int(yclean.size), nc), dtype=np.float32)
                            col[:, ch] = yclean
                            yclean = col[:, ch]
                        in_power = float(np.sum(
                            np.square(bands[:, ch], dtype=np.float32),
                            dtype=np.float64) / max(1, N))
                    if fixed_gains is not None:
                        gain = float(fixed_gains[k - 1])
                    else:
                        out_power = float(np.sum(
                            np.square(yclean, dtype=np.float32),
                            dtype=np.float64) / max(1, yclean.size))
                        gain = 1.0
                        if out_power > 0.0 and in_power > 0.0:
                            rr = in_power / out_power
                            if rr > 0.0 and math.isfinite(rr):
                                gain = min(max(math.sqrt(rr), 10.0 ** (-12.0 / 20.0)),
                                           10.0 ** (12.0 / 20.0))
                    if gain_out is not None:
                        gain_out[k - 1, ch] = gain
                    if fp16_chain:
                        contrib = (yclean.astype(np.float32)
                                   * np.float32(gain)).astype(np.float16)
                    else:
                        contrib = yclean * np.float32(gain)
                    if shared_zone_acc:
                        with acc_locks[tf]:
                            shared_accs[tf][:, ch] += contrib
                    else:
                        acc_w[tf][:, ch] += contrib

                if downsample_core and tf != fs_i:
                    # 实验分支：核心也降采样（0.22×目标采样率准入）。
                    if Mstep > 1:
                        bands_ds = np.ascontiguousarray(bands[::Mstep])
                    else:
                        ratio = tf / float(fs)
                        Nds = max(1, int(round(N * ratio)))
                        bands_ds = np.empty((Nds, nc), dtype=np.float16)
                        for ch in range(nc):
                            bands_ds[:, ch] = v18._v18_resample_bandlimited_cached(
                                bands[:, ch], Nds)
                    y_ds = stretch_band_v19_joint(
                        bands_ds, tf, Tds, edges[k], edges[k + 1])
                    del bands_ds
                    for ch in range(nc):
                        cleaned_ds, _ = _cleanup_cached(
                            y_ds[:, ch], edges[k], edges[k + 1],
                            tf, local_cleanup_cache)
                        _accumulate_channel(ch, cleaned_ds)
                        del cleaned_ds
                    del y_ds
                else:
                    y = stretch_band_v19_joint(bands, fs, T, edges[k], edges[k + 1])
                    if tf != fs_i:
                        # 核心在全fs跑，核心输出才降到低rate做cleanup。
                        for ch in range(nc):
                            if Mstep > 1:
                                y_ds = np.ascontiguousarray(y[::Mstep, ch])
                            else:
                                y_ds = v18._v18_resample_bandlimited_cached(
                                    y[:, ch], Tds)
                            cleaned_ds, _ = _cleanup_cached(
                                y_ds, edges[k], edges[k + 1],
                                tf, local_cleanup_cache)
                            _accumulate_channel(ch, cleaned_ds)
                            del cleaned_ds, y_ds
                    else:
                        for ch in range(nc):
                            cleaned, _ = _cleanup_cached(
                                y[:, ch], edges[k], edges[k + 1],
                                fs, local_cleanup_cache)
                            _accumulate_channel(ch, cleaned)
                            del cleaned
                    del y
            del bands
        return acc_w

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(worker, w) for w in range(workers)]
        parts = [f.result() for f in futs]
    if shared_zone_acc:
        combined = shared_accs
    else:
        combined = {}
        for part in parts:
            for tf, a in part.items():
                if tf in combined:
                    combined[tf] += a
                else:
                    combined[tf] = a.copy()
    del parts, futs
    acc = np.zeros((T, nc), dtype=acc_dtype)
    for tf, a in combined.items():
        if tf == int(round(float(fs))):
            acc += a
        else:
            # 每个大区仅一次低rate→原fs带限升采样（线性，等价逐带升后相加）。
            for ch in range(nc):
                acc[:, ch] += v18._v18_resample_bandlimited_cached(a[:, ch], T)
    del combined
    if verbose:
        print("[v19] parallel bands done workers=%d elapsed=%.1fs"
              % (workers, time.perf_counter() - t0), file=sys.stderr, flush=True)
    high = np.empty((T, nc), dtype=acc_dtype)
    for ch in range(nc):
        rms_in = _rms_f32(data[:, ch])
        rms_raw = _rms_f32(acc[:, ch])
        if rms_in > 0.0 and rms_raw > 0.0:
            if fp16_chain:
                acc[:, ch] = (acc[:, ch].astype(np.float32)
                              * np.float32(rms_in / rms_raw)).astype(np.float16)
            else:
                acc[:, ch] *= np.float32(rms_in / rms_raw)
        if apply_posteq:
            if posteq_table is not None:
                out = _apply_posteq_table(acc[:, ch], fs, posteq_table)
            else:
                out = np.asarray(
                    gpu2pipe._apply_power_equalizer_cpu_gpu_style(acc[:, ch], fs),
                    dtype=np.float32)
            high[:, ch] = (out.astype(np.float16, copy=False)
                           if fp16_chain else out)
        else:
            high[:, ch] = acc[:, ch]
    return high, low_out


def process_wav(input_path, output_path, ratio=1.038, pitch_semitones=0.0,
                verbose=True, output_format="flac"):
    """复用 V18 的外层规划/变调/峰值，核心换为 V19 联合实现。"""
    orig = v18.stretch_signal_v18_components
    v18.stretch_signal_v18_components = stretch_signal_v19_components
    try:
        return v18.process_wav(input_path, output_path, ratio=ratio,
                               pitch_semitones=pitch_semitones, verbose=verbose,
                               output_format=output_format)
    finally:
        v18.stretch_signal_v18_components = orig


def main(argv=None):
    ap = argparse.ArgumentParser(description="V19：累计误差事件 + 自然周期 + 共享立体声映射")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--ratio", type=float, default=1.2)
    ap.add_argument("--pitch", type=float, default=0.0)
    ap.add_argument("--output-format", choices=("flac", "opus", "aac"), default="flac")
    a = ap.parse_args(argv)
    process_wav(a.input, a.output, ratio=a.ratio, pitch_semitones=a.pitch,
                output_format=a.output_format)


if __name__ == "__main__":
    main()
