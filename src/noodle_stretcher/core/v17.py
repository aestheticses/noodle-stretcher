#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""V17 系时间尺度工作后端：任意时长倍率、独立音高偏移、按输入采样率直算。

时间拉伸核心仍是 SLCI-TSM（子带局部周期插值）：
- 音高不变、时长 1.2× 时走原来的 V17 金标准路径（每5个原始峰谷周期保留，
  只重采样插入的第3周期副本）；
- 其他倍率走同族通用插入/删除路径：λ>1 按局部周期均匀插入重采样副本，
  λ<1 按局部周期均匀删除整周期；所有频带/声道共享同一目标帧数。
- 独立音高 = 先做核心时间缩放（λ = 时长倍率 R × 目标音高倍数 S），
  最后用带限多相重采样把帧数落回 R×N，同时得到约 S 的音高。

输入采样率默认直接使用（频带边界、cleanup、EQ 都随 fs 取值），时间拉伸不做
输入/输出重采样；只有音高变化才做末端带限重采样。特例（输入阶段规则）：
输入采样率低于 44100 Hz 且目标音高 >0（向上升调）时，先将输入带限上采样到
48000 Hz（并恢复各声道输入 RMS），之后核心与变调全程在 48000 Hz 运算并输出 48000 Hz。
单声道不限，多声道逐声道独立处理；输出逐声道 RMS 恢复到输入。
输出一律 FLAC PCM24；若峰值 >1，则整段乘同一增益归一到峰值 0 dBFS。

用法：
    python -m noodle_stretcher.core.v17 输入 输出.flac [--ratio 1.2] [--pitch 0]
    --ratio 是时长倍率（>1 变长，<1 变短）；--pitch 是半音数（可带小数的音分）。
    省略选项时为旧版默认：1.2×、原音高。

依赖 numpy / scipy / soundfile；后均衡表 eq_v17_insduration_notch_gain.csv。

V17的固定配置：
- 频带：V6原56带（band0 0–20 Hz默认跳过，活动55带）；
- 每批目标原跨度 target_sec=0.20 s；
- 每5个局部峰谷复制1个（其副本时长按组调整，非V13的整批重采样）；
- 逐带cleanup：4阶Butterworth零相位，通带每侧外扩0.25×带宽；
- 中间频段掩码sigmoid过渡宽度=max(4df,0.10×相邻较窄带宽)；
- 静态后均衡：只抬白噪声响应中的频带边界谷（非负dB增益），均衡后恢复RMS。

2026-12-24实现级提速（不改变上述V17数学定义，只重排等价的整数/浮点运算）：
- stretch_band_v17：把逐块逐周期的 parts 拼接改为累计位移索引 + 整组批量线性插值；
- stretch_signal：用 m_k=h_k-h_{k+1} 的望远镜求和，让相邻频带复用边界高通滤波响应
  z_k=irfft(X*h_k)，band_k=z_k-z_{k+1}。结果与原实现仅差浮点舍入。
"""
from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import signal


# ---------------------------------------------------------------------------
# V6/V13沿用下来的固定参数（现在全部属于独立V17）
# ---------------------------------------------------------------------------
DENSITY_SCALE = 0.7
TARGET_BATCH_SECONDS = 0.20
BAND_TRANSITION_WIDTH_RATIO = 0.10
CLEANUP_MARGIN_RATIO = 0.25
# 2026-12-25 盲听定稿：默认 H46 = 低频/中频用 S41(density 0.50)的边界，
# ≥5120Hz 高频用 C55(density 0.70)的边界；48k 下有效41段中的前28段 + 高频18段=46。
H46_SPLIT_HZ = 5120.0
H46_LOW_DENSITY = 0.50
H46_HIGH_DENSITY = 0.70
BAND_LAYOUT_NAME = "H46"
FS_INTERNAL = 48000.0
ratio_fixed = 1.2
MAX_WORK_FRAMES = 2_000_000_000
INPUT_UPSAMPLE_BELOW_FS = 44100.0
INPUT_UPSAMPLE_TARGET_FS = 48000

EQ_TABLE_PATH = Path(__file__).resolve().with_name("eq_v17_insduration_notch_gain.csv")
_EQ_TABLE = None


@dataclass(frozen=True)
class ControlPlan:
    """界面/CLI 的用户参数 → 整数帧主时钟。秒数只用于显示，取整只用帧数。"""
    n: int
    fs: float
    duration_factor: float
    pitch_semitones: float
    frames_core: int
    frames_out: int
    requested_pitch_ratio: float
    core_ratio: float
    actual_pitch_ratio: float
    actual_pitch_cents: float
    actual_pitch_semitones: float
    actual_duration_factor: float
    needs_core: bool
    needs_pitch_resample: bool
    legacy_v17: bool


def should_upsample_input(fs, pitch_semitones):
    """输入阶段规则：输入 fs<44100 Hz 且目标音高>0（按请求的半音数）才先上采样。"""
    return float(fs) < INPUT_UPSAMPLE_BELOW_FS and float(pitch_semitones) > 0.0


def plan_controls(n, fs, duration_factor=ratio_fixed, pitch_semitones=0.0):
    """把（时长倍率 R、音高半音）规整成帧计划并做有限性校验。

    先决定最终帧数 M=round(R·N)，再令核心目标 L=round(M·S)，
    其中 S=2^(pitch_semitones/12)。核心把 N→L 帧（保原音高），
    末端带限重采样把 L→M 帧，实际音高倍率为 L/M。
    """
    n = int(n)
    if n < 1:
        raise ValueError("输入不足 1 帧，无法处理")
    fs = float(fs)
    try:
        duration_factor = float(duration_factor)
        pitch_semitones = float(pitch_semitones)
    except (TypeError, ValueError) as exc:
        raise ValueError("时长倍率和音高必须是数字") from exc
    if not math.isfinite(fs) or fs <= 40.0:
        raise ValueError("采样率必须有限且大于 40 Hz（V17 最低频带起点为 20 Hz）")
    if not math.isfinite(duration_factor) or duration_factor <= 0.0:
        raise ValueError("时长倍率必须有限且大于 0")
    if not math.isfinite(pitch_semitones):
        raise ValueError("音高必须是有限数字")
    m = int(round(duration_factor * n))
    if m < 1:
        raise ValueError("时长倍率过小：输出不足 1 帧，请增大倍率")
    try:
        s = 2.0 ** (pitch_semitones / 12.0)
    except OverflowError as exc:
        raise ValueError("音高过高，超出可处理范围") from exc
    if not math.isfinite(s) or s <= 0.0:
        raise ValueError("音高过低，超出可处理范围")
    l_float = m * s
    if (not math.isfinite(l_float) or l_float > MAX_WORK_FRAMES
            or m > MAX_WORK_FRAMES):
        need = ("无限大" if not math.isfinite(l_float)
                else f"{int(round(min(l_float, float(MAX_WORK_FRAMES))))} 帧以上")
        raise ValueError(
            f"音高×时长组合需要 {need} 的核心/输出帧数，超过单次处理上限 "
            f"{MAX_WORK_FRAMES:,} 帧；请减小音高、时长或改用更短素材。")
    l = int(round(l_float))
    if l < 1:
        raise ValueError("音高过低：核心目标不足 1 帧，请提高音高")
    actual_ratio = l / float(m)
    cents = 1200.0 * math.log2(actual_ratio)
    legacy = abs(pitch_semitones) <= 1e-12 and abs(duration_factor - 1.2) <= 1e-12
    core_ratio = 1.2 if legacy else (l / float(n))
    return ControlPlan(
        n=n, fs=fs, duration_factor=duration_factor,
        pitch_semitones=pitch_semitones, frames_core=l, frames_out=m,
        requested_pitch_ratio=s, core_ratio=core_ratio,
        actual_pitch_ratio=actual_ratio, actual_pitch_cents=cents,
        actual_pitch_semitones=cents / 100.0,
        actual_duration_factor=m / float(n),
        needs_core=(l != n), needs_pitch_resample=(l != m), legacy_v17=legacy)


# ---------------------------------------------------------------------------
# 频带划分（V6渐变密度）
# ---------------------------------------------------------------------------
def band_edges(fs: float, f0: float = 20.0, first_octave_bands: int = 3,
               density_scale: float | None = None):
    """H46 默认频段边界；显式 density_scale 时保留旧的均匀密度布局。

    2026-12-25 用户定稿“统一用 H46”：<5120Hz 用 S41(0.50)边界，
    ≥5120Hz 用当前 C55(0.70)边界。48kHz 下总带47/有效46（<5120 28段，高频18段）。
    旧 C55/S41/D71 仅作为显式实验参数 density_scale=.70/.50/.90 保留供复现，不再是默认。
    fs<10240Hz 时 Nyquist≤5120，没有高频分区，H46 退为全段 S41 布局。
    """
    if density_scale is None:
        if f0 == 20.0 and first_octave_bands == 3:
            low = band_edges(fs, f0, first_octave_bands, H46_LOW_DENSITY)
            if fs / 2.0 <= H46_SPLIT_HZ:
                return low
            high = band_edges(fs, f0, first_octave_bands, H46_HIGH_DENSITY)
            i = next((k for k, x in enumerate(low) if abs(x - H46_SPLIT_HZ) < 1e-7), None)
            j = next((k for k, x in enumerate(high) if abs(x - H46_SPLIT_HZ) < 1e-7), None)
            if i is not None and j is not None and abs(low[i] - high[j]) < 1e-12:
                return low[:i + 1] + high[j + 1:]
        density_scale = DENSITY_SCALE
    nyq = fs / 2.0
    if first_octave_bands < 1:
        raise ValueError("first_octave_bands must be >= 1")
    if density_scale <= 0.0:
        raise ValueError("density_scale must be > 0")
    if not (0.0 < f0 < nyq):
        raise ValueError("f0 must be between 0 and Nyquist")
    edges = [0.0, f0]
    lo = f0
    k = 0
    while lo < nyq:
        nominal = (first_octave_bands + k) * density_scale
        hi = lo * 2.0
        if hi <= nyq:
            m = max(1, int(math.floor(nominal + 0.5)))
        else:
            hi = nyq
            frac_octave = math.log2(hi / lo)
            m = max(1, int(math.floor(nominal * frac_octave + 0.5)))
        step_ratio = (hi / lo) ** (1.0 / m)
        for j in range(1, m + 1):
            edges.append(hi if j == m else lo * step_ratio ** j)
        lo = hi
        k += 1
    return edges


def _sigmoid(x):
    return 1.0 / (1.0 + np.exp(-np.clip(x, -60.0, 60.0)))


def _step(freqs, edge, df, width=None):
    """0->1平滑阶跃；同一边界两侧共用width，使相邻带掩码互补。"""
    if edge <= 0.0:
        return np.zeros_like(freqs)
    w = max(4.0 * df, 0.05 * edge if width is None else width)
    base = _sigmoid(-edge / w)
    # 掩码计算原地化：只分配一份结果数组，clip/neg/exp/add/div 都写回它。
    # 运算顺序与原表达式相同，避免多份全长临时数组同时驻留。
    out = np.subtract(freqs, edge)
    np.divide(out, w, out=out)
    np.clip(out, -60.0, 60.0, out=out)
    np.negative(out, out=out)
    np.exp(out, out=out)
    np.add(1.0, out, out=out)
    np.divide(1.0, out, out=out)
    np.subtract(out, base, out=out)
    np.divide(out, 1.0 - base, out=out)
    return out


def _highpass_mask(freqs, edge, df, nyq, width=None):
    if edge <= 0.0:
        return np.ones_like(freqs)
    if edge >= nyq:
        return np.zeros_like(freqs)
    return _step(freqs, edge, df, width)


def band_transition_widths(edges, df):
    widths = [0.0] * len(edges)
    for k in range(1, len(edges) - 1):
        w_left = edges[k] - edges[k - 1]
        w_right = edges[k + 1] - edges[k]
        widths[k] = max(4.0 * df, BAND_TRANSITION_WIDTH_RATIO * min(w_left, w_right))
    return widths


def _resample_linear(seg, out_len):
    """线性插值把seg变成长度out_len；等长时直接复制。"""
    out_len = int(out_len)
    seg = np.asarray(seg)
    if seg.dtype == np.float16:
        dt = np.float16
    elif seg.dtype == np.float32:
        dt = np.float32
    else:
        dt = np.float64
    if out_len <= 0:
        return np.empty(0, dtype=dt)
    if out_len == seg.size:
        return seg.copy()
    if seg.size == 0:
        return np.zeros(out_len, dtype=dt)
    if seg.size == 1:
        return np.full(out_len, seg[0], dtype=dt)
    old_x = np.arange(seg.size, dtype=np.float64)
    new_x = np.linspace(0.0, seg.size - 1.0, out_len)
    y = np.interp(new_x, old_x, seg)
    return y.astype(dt, copy=False)


def _dup_counts(count, ratio):
    extra = max(0, int(np.floor((ratio - 1.0) * count + 0.5)))
    dups = np.zeros(count, dtype=int)
    for j in range(extra):
        k = int(np.floor((j + 0.5) * count / extra))
        dups[min(max(k, 0), count - 1)] += 1
    return dups


# ---------------------------------------------------------------------------
# 清理滤波
# ---------------------------------------------------------------------------
def cleanup_bounds(lo, hi, fs):
    nyq = fs / 2.0
    width = hi - lo
    margin = CLEANUP_MARGIN_RATIO * width
    return max(0.0, lo - margin), min(hi + margin, nyq)


def cleanup_band(b, lo, hi, fs, order=4):
    """4阶Butterworth零相位带通清理；保留lo-0.25W..hi+0.25W。"""
    nyq = fs / 2.0
    hp, lp = cleanup_bounds(lo, hi, fs)
    if b.size < 64:
        return b
    if hp > 0.0 and lp < nyq:
        sos = signal.butter(order, [hp, lp], btype="bandpass", fs=fs, output="sos")
    elif hp > 0.0:
        sos = signal.butter(order, hp, btype="highpass", fs=fs, output="sos")
    elif lp < nyq:
        sos = signal.butter(order, lp, btype="lowpass", fs=fs, output="sos")
    else:
        return b
    return signal.sosfiltfilt(sos, b)


# ---------------------------------------------------------------------------
# V17核心：每5个峰谷一组，只把插入的那个周期重采样到所缺时长
# ---------------------------------------------------------------------------
def _insert_lengths(block_lengths, target_total):
    """最大余数法：各块插入整数样点数，总和精确=target_total-block总和。"""
    block_lengths = np.asarray(block_lengths, dtype=np.int64)
    total = int(block_lengths.sum())
    extra = int(target_total - total)
    if extra < 0:
        raise ValueError("negative insertion total")
    if len(block_lengths) == 0:
        return np.zeros(0, dtype=np.int64)
    ideal = extra * block_lengths.astype(np.float64) / float(total)
    base = np.floor(ideal).astype(np.int64)
    rem = extra - int(base.sum())
    if rem > 0:
        # 按小数余数降序分配；相同余数按原索引升序
        order = np.lexsort((np.arange(len(ideal)), -(ideal - base)))
        for idx in order[:rem]:
            base[idx] += 1
    if int(base.sum()) != extra or (base < 0).any():
        raise RuntimeError("largest remainder allocation failed")
    return base


def _allocate_positive_lengths(weights, total):
    """把 total 个样点按权重分成每份至少 1 的整数份，总和严格等于 total。"""
    w = np.asarray(weights, dtype=np.float64)
    c = w.size
    total = int(total)
    if c == 0:
        return np.zeros(0, dtype=np.int64)
    if total < c:
        raise ValueError("可分配样点数少于份数")
    rem = total - c
    s = float(w.sum())
    ideal = rem * (w / s) if s > 0 else np.full(c, rem / c)
    base = np.floor(ideal).astype(np.int64)
    left = rem - int(base.sum())
    if left:
        order = np.lexsort((np.arange(c), -(ideal - base)))
        base[order[:left]] += 1
    out = base + 1
    if int(out.sum()) != total:
        raise RuntimeError("样点分配总数不符")
    return out


def _resample_bandlimited_to_frames(x, target, axis=0):
    """带限多相重采样到指定帧数（任意维度，axis 指定时间轴）。

    比率用分母不超过 2048 的有理数逼近（音高误差远小于 0.01 音分），
    多相 FIR 负责小变调时的防混叠/防镜像；末尾只裁/补不超过极少数样点。
    """
    x = np.asarray(x)
    out16 = x.dtype == np.float16
    if out16:
        x = x.astype(np.float32)   # f16 存储 → f32 重采样计算，末尾回 f16
    if x.dtype != np.float32:
        x = np.asarray(x, dtype=np.float64)
    n = x.shape[axis]
    target = int(target)
    if target < 1:
        raise ValueError("重采样目标帧数必须 >=1")
    if n == target:
        return x.copy().astype(np.float16) if out16 else x.copy()
    fr = Fraction(target, n).limit_denominator(2048)
    y = signal.resample_poly(x, fr.numerator, fr.denominator, axis=axis)
    m = y.shape[axis]
    if m > target:
        sl = [slice(None)] * y.ndim
        sl[axis] = slice(0, target)
        y = y[tuple(sl)]
    elif m < target:
        widths = [(0, 0)] * y.ndim
        widths[axis] = (0, target - m)
        y = np.pad(y, widths)
    y = np.ascontiguousarray(y)
    return y.astype(np.float16) if out16 else y


def _upsample_input_to_48000(data, fs):
    """输入阶段专用：把二维时分帧带限上采样到 48000 Hz，并恢复各声道输入 RMS。

    仅由 process_wav 在 should_upsample_input(fs,pitch) 为真时调用。
    返回 (48000Hz samples, 各声道 RMS 复原增益)。之后的核心、末端变调都用 48000。
    """
    data = np.asarray(data)
    out16 = data.dtype == np.float16
    if out16:
        data = data.astype(np.float32)   # f16 输入 → f32 计算，返回 f16
    if data.dtype != np.float32:
        data = np.asarray(data, dtype=np.float64)
    if data.ndim != 2:
        raise ValueError("输入上采样需要二维(帧,声道)数组")
    n, nch = data.shape
    fs_int = int(round(float(fs)))
    if fs_int <= 0:
        raise ValueError("输入采样率必须为正整数")
    fr = Fraction(INPUT_UPSAMPLE_TARGET_FS, fs_int)
    up, down = fr.numerator, fr.denominator
    target = int(round(n * up / float(down)))
    if target < 1:
        raise ValueError("输入上采样目标不足 1 帧")
    if max(up, down) <= 4096:
        y = signal.resample_poly(data, up, down, axis=0)
        if y.shape[0] >= target:
            y = y[:target]
        else:
            y = np.pad(y, ((0, target - y.shape[0]), (0, 0)))
    else:
        # 极端冷门采样率的有理比分子分母过大时，用受控分母的带限多相近似。
        y = _resample_bandlimited_to_frames(data, target, axis=0)
    rms_in = np.sqrt(np.mean(data * data, axis=0))
    rms_up = np.sqrt(np.mean(y * y, axis=0))
    gains = np.divide(rms_in, rms_up, out=np.ones(nch, dtype=data.dtype),
                      where=rms_up > 0)
    y *= gains
    if out16:
        y = y.astype(np.float16)
    return y, gains


def _stretch_band_insert_general(x, fs, ratio):
    """通用 λ>1：保留全部原样周期，按局部周期密度均匀插入重采样副本。"""
    n = x.size
    target = int(round(ratio * n))
    extra = target - n
    peaks = signal.find_peaks(x)[0].astype(np.int64)
    if peaks.size < 2:
        return _resample_bandlimited_to_frames(x, target)
    prefix = int(peaks[0])
    span_end = int(peaks[-1])
    cyc = (peaks[1:] - peaks[:-1]).astype(np.int64)
    m_cycles = cyc.size
    span = int(cyc.sum())
    # 副本数 ≈ 额外样点数 / 平均周期长；λ=1.2 时正好回到每 5 周期 1 个副本。
    ncopy = max(1, int(round(extra * m_cycles / span)))
    ncopy = min(ncopy, extra)
    # 在周期索引上均匀取样，可重复选同一周期（λ 大时每周期插多个副本）。
    j = np.minimum(m_cycles - 1,
                   np.floor((np.arange(ncopy) + 0.5) * m_cycles / ncopy).astype(np.int64))
    dlen = _allocate_positive_lengths(cyc[j], extra)
    add = np.zeros(m_cycles, dtype=np.int64)
    np.add.at(add, j, dlen)
    shift_before = np.concatenate((np.zeros(1, np.int64), np.cumsum(add)[:-1]))
    out = np.empty(target, dtype=np.float64)
    if prefix:
        out[:prefix] = x[:prefix]
    # 1) 原样样点：第 j 周期起点后的累计位移 = 之前周期插入的总长度。
    cb = np.cumsum(cyc) - cyc
    k = np.arange(span, dtype=np.int64)
    off = k - np.repeat(cb, cyc)
    out[np.repeat(peaks[:-1] + shift_before, cyc) + off] = \
        x[np.repeat(peaks[:-1], cyc) + off]
    tail = n - span_end
    if tail > 0:
        out[span_end + extra:] = x[span_end:]
    # 2) 插入副本：一次批量线性重采样；每份长度由 _allocate_positive_lengths 给出。
    cum = np.cumsum(dlen)
    cumb = cum - dlen
    cum_add = np.concatenate((np.zeros(1, np.int64), np.cumsum(add)))
    before_group = cum_add[j]       # 周期索引 <j 的全部插入长度
    starts = peaks[j + 1] + shift_before[j] + cumb - before_group
    local = np.arange(extra, dtype=np.int64) - np.repeat(cumb, dlen)
    src_len = np.repeat(cyc[j], dlen)
    dst_len = np.repeat(dlen, dlen).astype(np.float64)
    src_start = np.repeat(peaks[j], dlen)
    pos = np.zeros(extra, dtype=np.float64)
    moving = dst_len > 1
    pos[moving] = local[moving] * (src_len[moving] - 1.0) / (dst_len[moving] - 1.0)
    left = np.floor(pos).astype(np.int64)
    frac = pos - left
    equal = np.repeat(dlen == cyc[j], dlen)
    left[equal] = local[equal]
    frac[equal] = 0.0
    left = np.clip(left, 0, src_len - 1)
    right = np.minimum(left + 1, src_len - 1)
    vals = x[src_start + left] * (1.0 - frac) + x[src_start + right] * frac
    out[np.repeat(starts, dlen) + local] = vals
    return out


def _choose_deletion_indices(cyc, need):
    """选出尽量均匀的整周期删除集合，且删除总样点数尽量精确等于 need。"""
    m_cycles = cyc.size
    span = int(cyc.sum())
    k0 = int(round(need * m_cycles / span))
    best = None
    for kdel in range(max(1, k0 - 6), min(m_cycles, k0 + 6) + 1):
        if kdel <= 0 or kdel >= m_cycles:
            continue
        rng = np.random.default_rng(0x5EEDC0DE + 7919 * kdel + 104729 * m_cycles)
        bounds = np.floor(np.arange(kdel + 1) * m_cycles / kdel).astype(np.int64)
        sizes = np.diff(bounds)
        idx = bounds[:-1] + rng.integers(0, sizes)
        ds = int(cyc[idx].sum())
        if best is None or abs(ds - need) < best[0]:
            best = (abs(ds - need), idx.copy())
    if best is None:
        return np.arange(0, dtype=np.int64)
    sel = np.zeros(m_cycles, dtype=bool)
    sel[best[1]] = True
    ds = int(cyc[sel].sum())
    # 用同长度的加减交换微调，避免留下非整数帧误差导致全局调速/跑调。
    for _ in range(2000):
        diff = need - ds
        if diff == 0:
            break
        si = np.flatnonzero(sel)
        ui = np.flatnonzero(~sel)
        if si.size == 0 or ui.size == 0:
            break
        us, ui_first = np.unique(cyc[ui], return_index=True)
        ss, si_first = np.unique(cyc[si], return_index=True)
        bestpair = None
        for uv, upos in zip(us, ui_first):
            for sv, spos in zip(ss, si_first):
                d = int(uv) - int(sv)
                if d == 0 or (diff > 0) != (d > 0):
                    continue
                newabs = abs(diff - d)
                if newabs < abs(diff) and (bestpair is None or newabs < bestpair[0]):
                    bestpair = (newabs, int(ui[upos]), int(si[spos]), d)
        if bestpair is None:
            break
        _, a, b, d = bestpair
        sel[a] = True
        sel[b] = False
        ds += d
    return np.flatnonzero(sel).astype(np.int64)


def _stretch_band_delete_general(x, fs, ratio):
    """通用 λ<1：按局部周期密度均匀删掉整周期，少量取整余量用带限重采样补齐。"""
    n = x.size
    target = int(round(ratio * n))
    need = n - target
    peaks = signal.find_peaks(x)[0].astype(np.int64)
    if peaks.size < 3:
        return _resample_bandlimited_to_frames(x, target)
    prefix = int(peaks[0])
    span_end = int(peaks[-1])
    cyc = (peaks[1:] - peaks[:-1]).astype(np.int64)
    m_cycles = cyc.size
    idx = _choose_deletion_indices(cyc, need)
    ds = int(cyc[idx].sum())
    keep = np.ones(m_cycles, dtype=bool)
    keep[idx] = False
    lens = cyc[keep]
    nat = n - ds
    if nat <= 0:
        return _resample_bandlimited_to_frames(x, target)
    out = np.empty(nat, dtype=np.float64)
    if prefix:
        out[:prefix] = x[:prefix]
    kept_starts = peaks[:-1][keep]
    dst = prefix + np.cumsum(lens) - lens
    cb = np.cumsum(lens) - lens
    k = np.arange(int(lens.sum()), dtype=np.int64)
    off = k - np.repeat(cb, lens)
    out[np.repeat(dst, lens) + off] = x[np.repeat(kept_starts, lens) + off]
    tail = n - span_end
    if tail:
        out[prefix + int(lens.sum()):] = x[span_end:]
    if nat != target:
        out = _resample_bandlimited_to_frames(out, target)
    return out


def stretch_band_general(x, fs, ratio=ratio_fixed, target_sec=TARGET_BATCH_SECONDS):
    """SLCI-TSM 通用倍率单带核心：λ>1 插入副本，λ<1 删除周期。"""
    del target_sec  # 通用插值按周期均匀布点，保留旧参数只为调用兼容
    x = np.asarray(x, dtype=np.float64)
    n = x.size
    target = int(round(ratio * n))
    if target == n:
        return x.copy()
    if target <= 0:
        raise ValueError("目标帧数必须 >=1")
    if target > n:
        return _stretch_band_insert_general(x, fs, ratio)
    return _stretch_band_delete_general(x, fs, ratio)


def stretch_band_v17(x, fs, ratio=1.2, target_sec=TARGET_BATCH_SECONDS):
    """逐带 SLCI-TSM。ratio=1.2 走已盲听验收的 V17 金标准，其余走通用倍率核心。

    实现级优化（数学结果与逐块版本相同，仅浮点舍入可能差若干个 ulp）：
    组内所有原样样点的目标位置是一个前缀位移映射——插在第三周期末的 D_b
    会让它后面的原样样点全部后移 D_b——所以用一次 cumsum + scatter 写入；
    所有插入副本的线性重采样参数也一次生成，不再逐块调用 np.interp。
    """
    if abs(float(ratio) - 1.2) > 1e-12:
        return stretch_band_general(x, fs, ratio, target_sec)
    n = x.size
    target = int(round(ratio * n))
    if n == 0:
        return np.zeros(target, dtype=np.float64)
    if target_sec <= 0.0:
        raise ValueError("target_sec must be > 0")
    peaks = signal.find_peaks(x)[0]
    if peaks.size < 2:
        return _resample_linear(x, target)
    target_samples = target_sec * float(fs)
    # 第一遍只做计划：得到每组长度与输出总长，供一次性预分配使用。
    # 不再把各组 gout 和尾部装进 out 列表做 np.concatenate(大拷贝)。
    groups = []
    i = 0
    while int(peaks.size - 1 - i) >= 5:
        remaining = int(peaks.size - 1 - i)
        k_max = remaining // 5
        # 整数峰数组配 float 查找值会让 NumPy 每次把整个 peaks 提升为 float64
        # 再二分（热点）。整数峰位置下，>= p+target 等价于 >= p+ceil(target)，
        # 用 int64 查找值避免整数组拷贝，结果逐项相同。
        threshold = int(peaks[i]) + int(math.ceil(target_samples))
        end_i = int(np.searchsorted(peaks, np.int64(threshold), side="left"))
        k_guess = int(round(float(end_i - i) / 5.0))
        candidates = {1, k_max}
        for d in (-2, -1, 0, 1, 2):
            candidates.add(min(k_max, max(1, k_guess + d)))

        def span_error(kk):
            return abs(int(peaks[i + 5 * kk]) - int(peaks[i]) - target_samples)

        best_k = min(candidates, key=lambda kk: (span_error(kk), kk))
        group_size = 5 * best_k
        p0, p1 = int(peaks[i]), int(peaks[i + group_size])
        out_len = int(round(ratio * (p1 - p0)))
        groups.append((i, best_k, p0, p1, out_len))
        i += group_size

    prefix_len = int(peaks[0])
    tail_start = int(peaks[i]) if i < peaks.size else n
    tail_out_len = int(round(ratio * (n - tail_start)))
    natural_total = prefix_len + sum(g[4] for g in groups) + tail_out_len
    y = np.empty(natural_total, dtype=np.float64)
    if prefix_len:
        y[:prefix_len] = x[:prefix_len]
    cursor = prefix_len

    # 第二遍：逐组直接写入 y 的对应切片（gout 就是目标视图，不再收集后拼接）。
    for gi, best_k, p0, p1, out_len in groups:
        group_len = p1 - p0

        idx = gi + 5 * np.arange(best_k, dtype=np.int64)
        # 每块5个原周期的总长度；插入时长按最大余数法分到块
        block_lens = (peaks[idx + 5] - peaks[idx]).astype(np.int64)
        ins_lens = np.asarray(_insert_lengths(block_lens, out_len), dtype=np.int64)

        # 1) 原样样本的累计位移：插入点(第三周期末)之后的所有原样样点后移 D_b
        S = group_len
        third_end = (peaks[idx + 3] - p0).astype(np.int64)
        shift = np.zeros(S, dtype=np.int64)
        np.add.at(shift, third_end, ins_lens)
        shift = np.cumsum(shift)
        gout = y[cursor:cursor + out_len]
        gout[np.arange(S, dtype=np.int64) + shift] = x[p0:p1]

        # 2) 插入副本：同组所有块一次做线性插值，等价于逐块 _resample_linear(seg, D)
        cum = np.cumsum(ins_lens)
        cum_before = cum - ins_lens
        totalD = int(cum[-1])
        j = np.arange(totalD, dtype=np.int64) - np.repeat(cum_before, ins_lens)
        dst_i = np.repeat(third_end + cum_before, ins_lens) + j
        # 选中周期(第3个)的起点、长度，都相对组起点 p0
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
        # D==L 时原 _resample_linear 直接 copy；强制 frac=0/left=j 防浮点尾数
        eq = drep == Lrep
        left[eq] = j[eq]
        frac[eq] = 0.0
        left = np.clip(left, 0, Lrep - 1)
        right = np.minimum(left + 1, Lrep - 1)
        vals = x[p0 + csrep + left] * (1.0 - frac) + x[p0 + csrep + right] * frac
        gout[dst_i] = vals
        cursor += out_len

    # 尾部不足5周期沿用V6原尾法（没有完整5元组可构成“6个为5个的1.2倍”）
    m = int(peaks.size - 1 - i)
    if m > 0:
        dups_tail = _dup_counts(m, ratio)
        tail_parts = []
        for k in range(i, i + m):
            seg = x[int(peaks[k]):int(peaks[k + 1])]
            for _ in range(1 + int(dups_tail[k - i])):
                tail_parts.append(seg)
        tail_parts.append(x[int(peaks[-1]):])
        natural_tail = np.concatenate(tail_parts)
    else:
        natural_tail = x[tail_start:]
    tail_resampled = _resample_linear(natural_tail, tail_out_len)
    y[cursor:cursor + tail_out_len] = tail_resampled
    cursor += tail_out_len
    if cursor != natural_total:
        raise RuntimeError("stretch_band_v17 natural output length mismatch")
    if y.size >= target:
        return y[:target]
    return np.pad(y, (0, target - y.size))


# ---------------------------------------------------------------------------
# 后合成静态功率均衡（V17独立重新标定表）
# ---------------------------------------------------------------------------
def load_eq_table():
    global _EQ_TABLE
    if _EQ_TABLE is None:
        arr = np.loadtxt(EQ_TABLE_PATH, delimiter=",", skiprows=1)
        if arr.ndim != 2 or arr.shape[1] != 2 or arr.shape[0] < 100:
            raise ValueError("bad V17 EQ table")
        _EQ_TABLE = arr
    return _EQ_TABLE


def apply_power_equalizer(y, fs, table=None):
    """静态零相位幅度均衡；仅抬谷；均衡后恢复到均衡前RMS。"""
    y = np.asarray(y, dtype=np.float64)
    if y.size == 0:
        return y.copy()
    if table is None:
        table = load_eq_table()
    n = y.size
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    gain_db = np.interp(freqs, table[:, 0], table[:, 1], left=0.0, right=0.0)
    out = np.fft.irfft(np.fft.rfft(y) * 10.0 ** (gain_db / 20.0), n=n)
    rms_before = float(np.sqrt(np.mean(y * y)))
    rms_after = float(np.sqrt(np.mean(out * out)))
    if rms_before > 0.0 and rms_after > 0.0:
        out *= rms_before / rms_after
    return out


# ---------------------------------------------------------------------------
# 整段核心（按调用者给定的 fs 直接运算，不再强制 48 kHz）
# ---------------------------------------------------------------------------
def _stretch_signal_gpu(x, fs, ratio, target_sec, keep_sub, cleanup, verbose, restore_energy):
    """GPU 加速分支：torch CUDA 做 FFT/掩码/分带，余下找峰、拉伸、cleanup、EQ 仍走已验证CPU核心。"""
    try:
        import torch
    except Exception as exc:
        raise RuntimeError("GPU 后端不可用：未能导入 torch（" + str(exc) + "）") from exc
    if not torch.cuda.is_available():
        raise RuntimeError("GPU 后端不可用：torch 已导入但 CUDA 不可用，请切换 CPU 或检查显卡驱动")
    dev = torch.device("cuda")
    n = x.size
    target = int(round(ratio * n))
    edges = band_edges(fs)
    df = fs / n
    nyq = fs / 2.0
    widths = band_transition_widths(edges, df)
    try:
        xt = torch.from_numpy(np.ascontiguousarray(x, dtype=np.float64)).to(dev)
        Xf = torch.fft.rfft(xt)
        del xt
        freqs = torch.fft.rfftfreq(n, d=1.0 / fs, device=dev, dtype=torch.float64)
        torch.cuda.synchronize()

        def highpass(edge, width):
            if edge <= 0.0:
                return torch.ones_like(freqs)
            if edge >= nyq:
                return torch.zeros_like(freqs)
            w = max(4.0 * df, width)
            base = torch.sigmoid(torch.tensor(-edge / w, dtype=torch.float64, device=dev))
            return (torch.sigmoid((freqs - edge) / w) - base) / (1.0 - base)

        y = np.zeros(target, dtype=np.float64)
        first_band = 0 if keep_sub else 1
        if first_band == 0:
            z_prev = torch.fft.irfft(Xf, n=n)
        else:
            h1 = highpass(edges[1], widths[1])
            z_prev = torch.fft.irfft(Xf * h1, n=n)
            del h1
        for k in range(first_band, len(edges) - 1):
            lo, hi = edges[k], edges[k + 1]
            if k + 1 < len(edges) - 1:
                hnext = highpass(edges[k + 1], widths[k + 1])
                z_next = torch.fft.irfft(Xf * hnext, n=n)
                del hnext
                band_t = z_prev - z_next
                z_prev = z_next
            else:
                band_t = z_prev
            band = band_t.detach().to("cpu", dtype=torch.float64).numpy()
            del band_t
            b = stretch_band_v17(band, fs, ratio, target_sec)
            del band
            if cleanup:
                b = cleanup_band(b, lo, hi, fs)
            if b.size < target:
                b = np.pad(b, (0, target - b.size))
            else:
                b = b[:target]
            y += b
        del z_prev, Xf, freqs
    finally:
        try:
            torch.cuda.empty_cache()
        except Exception:
            pass
    rms_in = float(np.sqrt(np.mean(x * x))) if n else 0.0
    rms_raw = float(np.sqrt(np.mean(y * y))) if y.size else 0.0
    gain = 1.0
    if restore_energy and rms_in > 0.0 and rms_raw > 0.0:
        gain = rms_in / rms_raw
        y *= gain
    if verbose:
        print("  energy: in_rms=%.6f raw_out_rms=%.6f gain=%.6f final_rms=%.6f"
              % (rms_in, rms_raw, gain, float(np.sqrt(np.mean(y * y))) if y.size else 0.0),
              file=sys.stderr)
    return apply_power_equalizer(y, fs)


def stretch_signal(x, fs=FS_INTERNAL, ratio=1.2, target_sec=TARGET_BATCH_SECONDS,
                   keep_sub=False, cleanup=True, verbose=True, restore_energy=True, device="cpu"):
    """单声道保持音高的核心时间缩放：N→round(ratio·N) 帧（含新 EQ）。

    fs 可为任意 >40 Hz 的采样率；频带边界/cleanup/EQ 都随 fs 取值。
    ratio 是核心倍率 λ（不是最终时长倍率；独立变调时 λ=R·S）。
    """
    x = np.asarray(x, dtype=np.float64)
    n = x.size
    target = int(round(ratio * n))
    if target <= 0:
        raise ValueError("核心目标帧数必须 >=1")
    if target == n:
        return x.copy()
    if n == 0:
        return np.zeros(target, dtype=np.float64)
    if device not in ("cpu", "gpu"):
        raise ValueError("device 必须是 cpu 或 gpu")
    if device == "gpu":
        return _stretch_signal_gpu(x, fs, ratio, target_sec, keep_sub, cleanup, verbose, restore_energy)
    edges = band_edges(fs)
    X = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    df = fs / n
    nyq = fs / 2.0
    widths = band_transition_widths(edges, df)
    y = np.zeros(target, dtype=np.float64)

    # 频带掩码可望远镜求和：m_k = h_k - h_{k+1}，h_k 是边界 k 的累计高通掩码。
    # 由 FFT 线性性，band_k = irfft(X*m_k) = z_k - z_{k+1}，其中 z_k=irfft(X*h_k)。
    # 顺序计算时只保留相邻两个 z，同一边界的高通掩码只算一次（相邻两带原先各算一次）。
    first_band = 0 if keep_sub else 1
    if first_band == 0:
        z_prev = np.fft.irfft(X, n=n)          # h_0=1
    else:
        h1 = _highpass_mask(freqs, edges[1], df, nyq, widths[1])
        z_prev = np.fft.irfft(X * h1, n=n)
        del h1
    for k in range(first_band, len(edges) - 1):
        lo, hi = edges[k], edges[k + 1]
        if k + 1 < len(edges) - 1:
            hnext = _highpass_mask(freqs, edges[k + 1], df, nyq, widths[k + 1])
            z_next = np.fft.irfft(X * hnext, n=n)
            del hnext
            # 原地复用上一个边界数组：band_k = z_prev - z_next，
            # 旧的 z_prev 此后不再需要，省一份全长 band 分配和一次复制。
            band = z_prev
            band -= z_next
            z_prev = z_next
        else:
            # h_56=0（edge==nyq），z_56=0；最后一个带就是 z_55
            band = z_prev
        b = stretch_band_v17(band, fs, ratio, target_sec)
        del band
        if cleanup:
            b = cleanup_band(b, lo, hi, fs)
        if b.size < target:
            b = np.pad(b, (0, target - b.size))
        else:
            b = b[:target]
        y += b
    rms_in = float(np.sqrt(np.mean(x * x))) if n else 0.0
    rms_raw = float(np.sqrt(np.mean(y * y))) if y.size else 0.0
    gain = 1.0
    if restore_energy and rms_in > 0.0 and rms_raw > 0.0:
        gain = rms_in / rms_raw
        y *= gain
    if verbose:
        final_rms = float(np.sqrt(np.mean(y * y))) if y.size else 0.0
        print("  energy: in_rms=%.6f raw_out_rms=%.6f gain=%.6f final_rms=%.6f"
              % (rms_in, rms_raw, gain, final_rms), file=sys.stderr)
    y = apply_power_equalizer(y, fs)
    return y


def process_wav(input_path, output_path, verbose=True,
                ratio=ratio_fixed, pitch_semitones=0.0, device="cpu"):
    """读取任意音频 → 可变时长倍率/音高 → FLAC PCM24。

    ratio 是最终时长倍率 R（输出时长/输入时长），pitch_semitones 是半音数。
    默认按输入 fs 直算；输入阶段特例：fs<44100 且 pitch_semitones>0 时，
    先带限上采样到48000Hz，再全程48000Hz处理并输出48000Hz。
    pitch≠0 时流程末端按 L→M 做一次带限变调重采样。
    输出峰值 >1 时对所有样点乘同一增益，归一到 0 dBFS。返回输出信息字典。

    当前 CPU 主线（1–2 声道）委托 gpu2pipe.process_wav_cpu_gpu_style()：
    与默认 GPU gpu2pipe 共用 H46 合并带表、极低频线性支路及 GPU 同式 cleanup/EQ。
    >2 声道没有 GPU 对应布局，保留旧的46带串行 CPU 路径。
    """
    if device not in ("cpu", "gpu"):
        raise ValueError("device 必须是 cpu 或 gpu")
    # 统一 CPU 主线：1–2 声道走 gpu2pipe 的纯 CPU 数值实现（固定 H46 合并频带、
    # 极低频线性支路、GPU 同式 cleanup/EQ）。>2 声道没有 GPU 对应路径，保留旧串行路径。
    if device == "cpu" and int(sf.info(str(input_path)).channels) <= 2:
        from ..gpu.gpu2pipe import process_wav_cpu_gpu_style
        return process_wav_cpu_gpu_style(
            input_path, output_path, ratio=ratio,
            pitch_semitones=pitch_semitones, verbose=verbose)
    input_data, fs_read = sf.read(input_path, always_2d=True, dtype="float64")
    n_input, nch = input_data.shape
    if n_input < 1:
        raise ValueError("输入音频为空")
    input_fs = int(fs_read)
    upsample_input = should_upsample_input(input_fs, pitch_semitones)
    input_upsample_rms_gains = np.ones(nch, dtype=np.float64)
    if upsample_input:
        if verbose:
            print("[v17] input upsample %d -> %d Hz: %d frames; reason=fs<44100 and pitch>0"
                  % (input_fs, INPUT_UPSAMPLE_TARGET_FS, n_input), file=sys.stderr)
        data, input_upsample_rms_gains = _upsample_input_to_48000(input_data, input_fs)
        fs_int = int(INPUT_UPSAMPLE_TARGET_FS)
        n = int(data.shape[0])
        if verbose:
            print("[v17] input upsample done %d -> %d Hz: %d -> %d frames; RMS gains=%s"
                  % (input_fs, fs_int, n_input, n, input_upsample_rms_gains.tolist()), file=sys.stderr)
    else:
        data = input_data
        fs_int = input_fs
        n = n_input
    plan = plan_controls(n, fs_int, ratio, pitch_semitones)
    out_frames = plan.frames_out
    core_frames = plan.frames_core
    if device == "gpu" and plan.needs_core:
        try:
            import torch as _torch_probe
            if not _torch_probe.cuda.is_available():
                raise RuntimeError("GPU 后端不可用：CUDA 不可用，请切换 CPU 或检查显卡驱动")
        except ImportError as exc:
            raise RuntimeError("GPU 后端不可用：未能导入 torch，请切换 CPU 或使用包含 GPU 依赖的构建") from exc
    if verbose:
        print("[v17] plan fs=%d frames=%d channels=%d ratio=%.12g pitch=%+.12gst "
              "target=%d core=%d actual=%+.6fcents input_fs=%d input_upsampled=%d device=%s layout=%s"
              % (fs_int, n, nch, plan.duration_factor, plan.pitch_semitones,
                 out_frames, core_frames, plan.actual_pitch_cents,
                 input_fs, int(upsample_input), device, BAND_LAYOUT_NAME), file=sys.stderr)

    y_core = np.empty((core_frames, nch), dtype=np.float64)
    for ch in range(nch):
        if verbose:
            print("[v17 ch %d] %d frames @ %d Hz; core %d -> %d; ratio %.12g; device=%s"
                  % (ch, n, fs_int, n, core_frames, plan.core_ratio, device), file=sys.stderr)
        if plan.needs_core:
            part = stretch_signal(data[:, ch], fs_int, ratio=plan.core_ratio,
                                  cleanup=True, verbose=verbose, restore_energy=True, device=device)
            if part.size >= core_frames:
                y_core[:, ch] = part[:core_frames]
            else:
                y_core[:, ch] = np.pad(part, (0, core_frames - part.size))
            del part
        else:
            y_core[:, ch] = data[:, ch]
        if verbose:
            print("[v17] core done ch=%d frames=%d" % (ch, core_frames), file=sys.stderr)

    if plan.needs_pitch_resample:
        if verbose:
            print("[v17] pitch resample %d -> %d frames; ratio=%.12f (%+.6f cents)"
                  % (core_frames, out_frames, plan.actual_pitch_ratio,
                     plan.actual_pitch_cents), file=sys.stderr)
        y_out = _resample_bandlimited_to_frames(y_core, out_frames, axis=0)
        del y_core
        # 变调重采样后再逐声道恢复到输入 RMS；时间缩放（不变调）由核心内部恢复。
        if verbose:
            print("[v17] level restore after pitch resample", file=sys.stderr)
        rms_in = np.sqrt(np.mean(data * data, axis=0))
        rms_out = np.sqrt(np.mean(y_out * y_out, axis=0))
        gains = np.divide(rms_in, rms_out, out=np.ones(nch), where=rms_out > 0)
        y_out *= gains
    else:
        y_out = y_core
    if y_out.shape[0] != out_frames:
        raise RuntimeError("输出帧数与计划不符: %d != %d" % (y_out.shape[0], out_frames))

    pre_peak = float(np.max(np.abs(y_out))) if y_out.size else 0.0
    normalized = bool(pre_peak > 1.0)
    norm_gain = 1.0
    if normalized:
        norm_gain = 1.0 / pre_peak
        y_out *= norm_gain
        if verbose:
            print("[v17] normalize -> 0 dBFS: peak_before=%.9f gain=%.9g peak_after=%.9f"
                  % (pre_peak, norm_gain, float(np.max(np.abs(y_out)))), file=sys.stderr)
    elif verbose:
        print("[v17] no clipping: peak=%.9f <= 1.0" % pre_peak, file=sys.stderr)
    post_peak = float(np.max(np.abs(y_out))) if y_out.size else 0.0

    # 输出一律 FLAC；PCM24 是整数采样，写前不再做任何 RMS/增益调整。
    sf.write(str(output_path), y_out, fs_int, format="FLAC", subtype="PCM_24")
    info = {
        "frames": int(out_frames), "fs": fs_int, "channels": int(nch),
        "band_layout": BAND_LAYOUT_NAME,
        "device": device,
        "input_fs": int(input_fs), "input_frames": int(n_input),
        "working_fs": int(fs_int), "working_frames": int(n),
        "input_upsampled_to_48000": bool(upsample_input),
        "input_upsample_rms_gains": [float(g) for g in input_upsample_rms_gains],
        "peak": post_peak, "pre_normalize_peak": pre_peak,
        "normalized_to_0dbfs": normalized, "normalize_gain": norm_gain,
        "subtype": "PCM_24", "format": "FLAC",
        "ratio": float(plan.duration_factor), "pitch_semitones": float(plan.pitch_semitones),
        "actual_duration_factor": plan.actual_duration_factor,
        "actual_pitch_ratio": plan.actual_pitch_ratio,
        "actual_pitch_cents": plan.actual_pitch_cents,
        "actual_pitch_semitones": plan.actual_pitch_semitones,
        "core_ratio": plan.core_ratio, "core_frames": int(core_frames),
        "path": str(output_path),
    }
    if verbose:
        print("written %s; format=FLAC subtype=PCM_24 peak=%.9f normalized=%s"
              % (output_path, post_peak, normalized), file=sys.stderr)
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="SLCI-TSM / V17 系：可变时长倍率与独立音高；默认按输入采样率；"
                    "fs<44100且pitch>0时先上采到48000并全程48000；输出 FLAC PCM24")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--ratio", "--duration-factor", dest="ratio", type=float,
                    default=ratio_fixed,
                    help="最终时长倍率=输出时长/输入时长（>1 变长，<1 变短；默认 1.2）")
    ap.add_argument("--pitch", "--pitch-semitones", "--semitones", dest="pitch_semitones",
                    type=float, default=0.0,
                    help="音高偏移半音数，正升负降，可带小数（0.01 半音=1 音分；默认 0）；"
                         "输入fs<44100且该值>0会先上采到48000再全程48000处理/输出")
    ap.add_argument("--device", choices=("cpu", "gpu"), default="cpu",
                    help="运算设备：cpu（默认）或 gpu（CUDA FFT 分带加速；其余仍走 CPU）")
    args = ap.parse_args(argv)
    process_wav(args.input, args.output, verbose=True,
                ratio=args.ratio, pitch_semitones=args.pitch_semitones, device=args.device)


if __name__ == "__main__":
    main()
