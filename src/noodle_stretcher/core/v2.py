"""V2（实验）：每频带左右共享左声道计划 + 0.25 周期边界交叉淡化。

与 V1 的唯一区别（其余分带/cleanup/RMS/后 EQ/保存流程完全复用 V20）：
1. 每个频带只对**左声道**调用 ``plan_events_v1`` 生成事件计划；右声道不再
   有自己的计划，也不抽自己的抖动，而是按同一份源片段调度（同一 anchor、
   period、counts/skip、源区间）同时组装 L/R。
2. 每个接缝先做端点闭合检查（值 + 斜率，各自按当地 RMS 归一化，阈值可参数化）。
   闭合失败时在该接缝后 ``F = round(p/4)`` 帧内用互补升余弦窗（同一组权重作用于
   左右声道）从"前段若继续的 x[e:...]"淡到"后段真正起点 x[s:...]"；占用的是原本
   就要写出的 F 帧，不增加/减少总帧数。每个接缝都检查（多份连续复制的每一份
   结束处也检查）。
3. 共同静音：``quiet = quietL & quietR``，作为 ``quiet_mask`` 传给左声道
   ``plan_events_v1``。左声道整段数字静音而右声道不静音（plan kind =
   ``silence_all``）时，回退到 V1 逐声道独立计划并记录"未锁定"。
4. 不可修复的接缝（F<2 或 F 被源数组边界/片段长度压到 <2）不会崩溃：直接原样
   拼接（硬切换）并累计 ``seams_unrepairable``，不禁用整带。
5. 末端仍按 V1 规则：natural_len 与 T 的差只做同长度裁/补，左右一致。

默认 V1 路径完全不动；只有显式调用本模块才进入 V2。info / stats 标注 V2。
阈值未调参：``V2_SEAM_VALUE_THRESHOLD`` / ``V2_SEAM_SLOPE_THRESHOLD`` 可用环境变量
或函数参数覆盖。
"""
from __future__ import annotations

from contextlib import contextmanager
import math
import os
import threading

import numpy as np

from . import v1, v19, v20
from .profiles import normalize_profile


# 端点闭合阈值（归一化误差；未调参，仅作为实验参数）
V2_SEAM_VALUE_THRESHOLD = float(os.environ.get("V2_SEAM_VALUE_THRESHOLD", "0.25"))
V2_SEAM_SLOPE_THRESHOLD = float(os.environ.get("V2_SEAM_SLOPE_THRESHOLD", "0.25"))
# 归一化用的 eps（float 信号，远低于典型带内幅度）
V2_SEAM_EPS = 1e-12

_STAT_KEYS = (
    "bands_total",
    "bands_mono",
    "bands_stereo",
    "bands_identity",
    "bands_all_zero",
    "bands_fallback_endpoint",
    "bands_silence_all_fallback",
    "bands_planned",
    "plan_insert_bands",
    "plan_delete_bands",
    "inserted_cycles",
    "deleted_cycles",
    "zero_insert_frames",
    "zero_deleted_frames",
    "seams_checked",
    "seams_direct",
    "seams_faded",
    "left_seam_failures",
    "right_seam_failures",
    "seams_unrepairable",
    "fade_frames_total",
)

_STATS_LOCK = threading.RLock()
_STATS = {k: 0 for k in _STAT_KEYS}
_LAST_STATS = {k: 0 for k in _STAT_KEYS}
_COLLECT_DEPTH = 0


def _new_stats():
    return {k: 0 for k in _STAT_KEYS}


def reset_stats():
    """清零全局统计（测试/调试用）。"""
    global _LAST_STATS
    with _STATS_LOCK:
        _STATS.clear()
        _STATS.update(_new_stats())
        _LAST_STATS = _new_stats()


def get_stats():
    """返回自最近一次清零/收集开始的累计统计副本。"""
    with _STATS_LOCK:
        return dict(_STATS)


def _add_stats(**kwargs):
    with _STATS_LOCK:
        for k, v in kwargs.items():
            if k not in _STATS:
                raise KeyError("unknown V2 stat: %r" % (k,))
            _STATS[k] += int(v)


@contextmanager
def _collect_stats():
    """收集作用域：最外层开始时清零，嵌套调用不重复清零（process_wav 多分块）。"""
    global _COLLECT_DEPTH, _LAST_STATS
    with _STATS_LOCK:
        if _COLLECT_DEPTH == 0:
            _STATS.clear()
            _STATS.update(_new_stats())
        _COLLECT_DEPTH += 1
    try:
        yield
    finally:
        with _STATS_LOCK:
            _COLLECT_DEPTH -= 1
            if _COLLECT_DEPTH == 0:
                _LAST_STATS = dict(_STATS)


# ---------------------------------------------------------------------------
# 端点闭合检查与交叉淡化
# ---------------------------------------------------------------------------
def _seam_ok(x, e, s, period_hint, value_threshold, slope_threshold):
    """检查从源位置 e 跳到 s 是否自然闭合；返回 (ok, value_err, slope_err)。

    归一化用 e、s 附近各一个周期窗口的 RMS（两窗口 RMS 合并）。
    e/s 越界或无法取差分时判为不闭合。
    """
    n = int(x.size)
    if e < 0 or s < 0 or e >= n or s >= n or e + 1 >= n or s + 1 >= n:
        return False, math.inf, math.inf
    w = max(4, int(period_hint))
    h = w // 2
    e0 = max(0, e - h)
    e1 = min(n, e0 + w)
    s0 = max(0, s - h)
    s1 = min(n, s0 + w)
    pe = x[e0:e1]
    ps = x[s0:s1]
    p_e = float(np.dot(pe, pe)) / max(1, pe.size)
    p_s = float(np.dot(ps, ps)) / max(1, ps.size)
    local_rms = math.sqrt(max(0.0, 0.5 * (p_e + p_s))) + V2_SEAM_EPS
    value_err = abs(float(x[e] - x[s])) / local_rms
    slope_err = abs(float((x[e + 1] - x[e]) - (x[s + 1] - x[s]))) / local_rms
    ok = (value_err <= float(value_threshold)
          and slope_err <= float(slope_threshold))
    return ok, value_err, slope_err


def _fade_weights(f):
    """互补升余弦：w_in 0→1，w_out=1-w_in。F>1。"""
    n = np.arange(int(f), dtype=np.float64)
    w_in = 0.5 * (1.0 - np.cos(math.pi * n / float(f - 1)))
    return w_in, 1.0 - w_in


# ---------------------------------------------------------------------------
# 计划 → 顺序源片段调度
# ---------------------------------------------------------------------------
def _segments_from_plan(plan):
    """把 plan_events_v1 的计划展开成按输出顺序排列的片段列表。

    每个片段: {"kind": "copy"|"zero", "start": int, "length": int,
              "period_hint": int|None}
    period_hint 是进入该片段时的接缝所对应的周期 p（用于 F=round(p/4)）；
    None 表示该片段之前没有跳变/没有前段可淡（新起点、补零之后）。
    返回的片段长度之和必须 == plan["natural_len"]。
    """
    kind = plan["kind"]
    N = int(plan["N"])
    segs = []

    def emit_copy(start, length, hint):
        start = int(start)
        length = int(length)
        if length <= 0:
            return
        segs.append({"kind": "copy", "start": start, "length": length,
                     "period_hint": None if hint is None else int(hint)})

    def emit_zero(length):
        length = int(length)
        if length > 0:
            segs.append({"kind": "zero", "start": 0, "length": length,
                         "period_hint": None})

    if kind == "insert":
        anchors = plan["anchors"]
        periods = plan["periods"]
        counts = plan["counts"]
        gap_zero = plan["gap_zero_insert"]
        gap_starts = plan["gap_starts"]
        nat_idx = np.flatnonzero(counts)
        gap_idx = np.flatnonzero(gap_zero)
        ni = gi = 0
        src = 0
        pending_hint = None
        # 与 v1._assemble_plan_v1 的合并顺序一致：同位置时补零先于周期副本。
        while ni < nat_idx.size or gi < gap_idx.size:
            nat_pos = (int(anchors[nat_idx[ni]]) if ni < nat_idx.size
                       else N + 1)
            gap_pos = (int(gap_starts[gap_idx[gi]]) if gi < gap_idx.size
                       else N + 1)
            if gap_pos <= nat_pos:
                pos = gap_pos
                z = int(gap_zero[gap_idx[gi]])
                if pos > src:
                    emit_copy(src, pos - src, pending_hint)
                    pending_hint = None
                emit_zero(z)
                src = pos
                pending_hint = None
                gi += 1
            else:
                i = int(nat_idx[ni])
                pos = int(anchors[i])
                c = int(periods[i])
                k = int(counts[i])
                if pos > src:
                    emit_copy(src, pos - src, pending_hint)
                    pending_hint = None
                for _ in range(k):
                    emit_copy(pos, c, c)
                pending_hint = c
                src = pos
                ni += 1
        if src < N:
            emit_copy(src, N - src, pending_hint)
    elif kind == "delete":
        skip = plan["skip"]
        del_starts = [plan["anchors"][skip]]
        del_ends = [plan["ends"][skip]]
        gd = plan["gap_delete_len"] > 0
        if np.any(gd):
            del_starts.append(plan["gap_delete_start"][gd])
            del_ends.append(plan["gap_delete_start"][gd]
                            + plan["gap_delete_len"][gd])
        ds = np.concatenate(del_starts).astype(np.int64)
        de = np.concatenate(del_ends).astype(np.int64)
        order = np.argsort(ds, kind="stable")
        ds = ds[order]
        de = de[order]
        src = 0
        pending_hint = None
        for z, e in zip(ds.tolist(), de.tolist()):
            if e <= src:
                continue
            if z > src:
                emit_copy(src, z - src, pending_hint)
                pending_hint = None
            src = int(e)
            # 接缝：若没删，下一帧是 z；实际恢复处是 e。用被删跨度作为周期提示。
            pending_hint = int(e - z)
        if src < N:
            emit_copy(src, N - src, pending_hint)
    else:
        raise ValueError("V2 cannot expand plan kind: %r" % (kind,))
    return segs


def _assemble_v2(L, R, plan, value_threshold, slope_threshold):
    """按同一份源片段调度同时组装左右声道，返回 (outL, outR)，长度=T。"""
    N = int(plan["N"])
    T = int(plan["T"])
    natural_len = int(plan["natural_len"])
    segs = _segments_from_plan(plan)
    total = sum(int(s["length"]) for s in segs)
    if total != natural_len:
        raise RuntimeError("v2 segment length mismatch: %d != %d"
                           % (total, natural_len))

    outL = np.empty(natural_len, dtype=np.float64)
    outR = np.empty(natural_len, dtype=np.float64)
    op = 0
    prev_end = None
    stats = dict(seams_checked=0, seams_direct=0, seams_faded=0,
                 left_seam_failures=0, right_seam_failures=0,
                 seams_unrepairable=0, fade_frames_total=0)
    for seg in segs:
        ln = int(seg["length"])
        if seg["kind"] == "zero":
            outL[op:op + ln] = 0.0
            outR[op:op + ln] = 0.0
            op += ln
            prev_end = None
            continue
        s = int(seg["start"])
        if op + ln > natural_len or s + ln > N:
            raise RuntimeError("v2 segment out of range")
        if prev_end is None:
            # 新起点（开头或补零之后）：没有"前段延续"可淡，直接原样写入。
            outL[op:op + ln] = L[s:s + ln]
            outR[op:op + ln] = R[s:s + ln]
            op += ln
            prev_end = s + ln
            continue

        e = int(prev_end)
        hint = seg["period_hint"]
        if hint is None or hint <= 0:
            hint = ln
        stats["seams_checked"] += 1
        okL, _, _ = _seam_ok(L, e, s, hint, value_threshold, slope_threshold)
        okR, _, _ = _seam_ok(R, e, s, hint, value_threshold, slope_threshold)
        if not okL:
            stats["left_seam_failures"] += 1
        if not okR:
            stats["right_seam_failures"] += 1
        if okL and okR:
            outL[op:op + ln] = L[s:s + ln]
            outR[op:op + ln] = R[s:s + ln]
            op += ln
            prev_end = s + ln
            stats["seams_direct"] += 1
            continue

        # ---- F=round(p/4) 互补升余弦同窗交叉淡化（总帧数不变） ----
        F = max(1, int(round(hint / 4.0)))
        F = min(F, N - e, N - s, ln)
        if F < 2:
            # 不能靠淡化修复：明确回退为直接拼接（硬切换），累计不可修复计数。
            outL[op:op + ln] = L[s:s + ln]
            outR[op:op + ln] = R[s:s + ln]
            op += ln
            prev_end = s + ln
            stats["seams_unrepairable"] += 1
            continue
        w_in, w_out = _fade_weights(F)
        # 前段若自然延续是 L[e:e+F]；后段真正起点是 L[s:s+F]；同窗同权作用于 L/R。
        outL[op:op + F] = w_out * L[e:e + F] + w_in * L[s:s + F]
        outR[op:op + F] = w_out * R[e:e + F] + w_in * R[s:s + F]
        op += F
        rem = ln - F
        if rem > 0:
            outL[op:op + rem] = L[s + F:s + ln]
            outR[op:op + rem] = R[s + F:s + ln]
            op += rem
        prev_end = s + ln
        stats["seams_faded"] += 1
        stats["fade_frames_total"] += F

    if op != natural_len:
        raise RuntimeError("v2 assembly length mismatch: %d != %d"
                           % (op, natural_len))
    _add_stats(**stats)
    return v1._endpoint_fit(outL, T), v1._endpoint_fit(outR, T)


# ---------------------------------------------------------------------------
# 单带入口
# ---------------------------------------------------------------------------
def _quiet_mask(x):
    """与 V1 同阈值的静音掩膜（按该声道自身峰值相对 -160 dB）。"""
    scale = float(np.max(np.abs(x))) if x.size else 0.0
    if scale <= 0.0:
        return np.ones(x.size, dtype=bool)
    return np.abs(x) <= scale * v1.V1_SILENCE_REL


def stretch_band_v2_joint(x, fs, target_frames, lo_hz, hi_hz,
                          value_threshold=None, slope_threshold=None):
    """V2 单频带入口（v19.stretch_band_v19_joint 的替代）。

    x: (N, C) float64，C=1 或 2（同一时间网格的该频带各声道）。
    C=1：与 V1 单声道完全一致（左声道计划）。
    C=2：只用左声道生成 plan_events_v1（quiet_mask = quietL & quietR），
         右声道套用同一份源片段调度；闭合失败接缝做 F=round(p/4) 同窗淡化。
    返回: (target_frames, C) float64。
    """
    del fs, lo_hz, hi_hz  # 事件计划只用整数样点与累计时长（与 V1 相同）
    if value_threshold is None:
        value_threshold = V2_SEAM_VALUE_THRESHOLD
    if slope_threshold is None:
        slope_threshold = V2_SEAM_SLOPE_THRESHOLD
    x = np.asarray(x, dtype=np.float64)
    if x.ndim == 1:
        x = x[:, None]
    if x.ndim != 2:
        raise ValueError("stretch_band_v2_joint expects 2-D (N, C)")
    N, nc = x.shape
    T = int(target_frames)
    if nc == 1:
        _add_stats(bands_total=1, bands_mono=1)
        return v1.stretch_band_v1(x[:, 0], T, dither_seed=v1.V1_DITHER_SEED)[:, None]
    if nc != 2:
        raise ValueError("V2 joint expects 1 or 2 channels, got %d" % (nc,))

    _add_stats(bands_total=1, bands_stereo=1)
    L = np.ascontiguousarray(x[:, 0], dtype=np.float64)
    R = np.ascontiguousarray(x[:, 1], dtype=np.float64)
    if T == N:
        _add_stats(bands_identity=1)
        return x.copy()
    if not np.any(L != 0.0) and not np.any(R != 0.0):
        _add_stats(bands_all_zero=1)
        return np.zeros((T, 2), dtype=np.float64)

    quiet_L = _quiet_mask(L)
    quiet_R = _quiet_mask(R)
    quiet = quiet_L & quiet_R
    plan = v1.plan_events_v1(
        L, T, dither_seed=v1.V1_DITHER_SEED, profile=None, quiet_mask=quiet)
    kind = plan["kind"]
    if kind == "identity":
        _add_stats(bands_identity=1)
        return np.stack([L.copy(), R.copy()], axis=1)
    if kind == "fallback_endpoint":
        _add_stats(bands_fallback_endpoint=1)
        return np.stack([v1._endpoint_fit(L, T),
                         v1._endpoint_fit(R, T)], axis=1)
    if kind == "silence_all":
        # 左声道整段为 0 而右声道并非静音：没有可锁的左侧提案。
        # 明确回退 V1 逐声道独立计划（各自抖动流），并记录该带未锁定。
        _add_stats(bands_silence_all_fallback=1)
        yL = v1.stretch_band_v1(L, T, dither_seed=v1.V1_DITHER_SEED)
        yR = v1.stretch_band_v1(R, T, dither_seed=v1.V1_DITHER_SEED + 1)
        return np.stack([yL, yR], axis=1)

    _add_stats(bands_planned=1)
    if kind == "insert":
        _add_stats(plan_insert_bands=1,
                   inserted_cycles=int(plan["inserted"]),
                   zero_insert_frames=int(plan["raw_zero_inserted"]))
    elif kind == "delete":
        _add_stats(plan_delete_bands=1,
                   deleted_cycles=int(plan["removed"]),
                   zero_deleted_frames=int(plan["raw_deleted"]))
    else:
        raise ValueError("unknown V2 plan kind: %r" % (kind,))
    outL, outR = _assemble_v2(L, R, plan, value_threshold, slope_threshold)
    return np.stack([outL, outR], axis=1)


# ---------------------------------------------------------------------------
# 复用 V20 管线
# ---------------------------------------------------------------------------
@contextmanager
def _v2_core(profile="meticulous", fs=v1.V1_REFERENCE_FS):
    """只在本次调用内把 V19 单带入口换成 V2 并套用 V1 的分档/核心目标表。

    六档目标采样率随实际输入 fs 联动（v1.core_rates_for_fs）。
    """
    profile = normalize_profile(profile)
    v1._profile_settings(profile)  # 校验 profile
    orig_joint = v19.stretch_band_v19_joint
    orig_std = v20.V20_CORE_BAND_TARGET_FS
    orig_fast = v20.V20_FAST_BAND_TARGET_FS
    orig_ratio = v1.V1_CORE_ADMISSION_RATIO
    orig_dither_mode = v1.V1_DITHER_MODE
    orig_dither_amplitude = v1.V1_DITHER_AMPLITUDE
    std_targets = v1.make_core_target_fs(
        v20.V20_BAND_EDGES, admission_ratio=v1.V1_CORE_ADMISSION_RATIO, fs=fs)
    fast_targets = v1.make_core_target_fs(
        v20.V20_FAST_BAND_EDGES,
        admission_ratio=v1.V1_FAST_CORE_ADMISSION_RATIO, fs=fs)
    v19.stretch_band_v19_joint = stretch_band_v2_joint
    v20.V20_CORE_BAND_TARGET_FS = std_targets
    v20.V20_FAST_BAND_TARGET_FS = fast_targets
    if profile == "fast":
        v1.V1_CORE_ADMISSION_RATIO = v1.V1_FAST_CORE_ADMISSION_RATIO
        v1.V1_DITHER_MODE = v1.V1_FAST_DITHER_MODE
        v1.V1_DITHER_AMPLITUDE = v1.V1_FAST_DITHER_AMPLITUDE
    try:
        yield
    finally:
        v19.stretch_band_v19_joint = orig_joint
        v20.V20_CORE_BAND_TARGET_FS = orig_std
        v20.V20_FAST_BAND_TARGET_FS = orig_fast
        v1.V1_CORE_ADMISSION_RATIO = orig_ratio
        v1.V1_DITHER_MODE = orig_dither_mode
        v1.V1_DITHER_AMPLITUDE = orig_dither_amplitude


def stretch_signal_v2_components(data, fs, target_frames, verbose=False,
                                 workers=None, profile="meticulous",
                                 stats_out=None):
    """V2 核心：临时替换 V19 的单带核心为 V2，其余完全复用 V20 流程。

    返回与 V1/V20 相同：(high, low_out)。统计可通过 ``get_stats()`` 或
    ``stats_out``（dict，会被更新）读取。
    """
    profile = normalize_profile(profile)
    if workers is None:
        workers = v1.V1_WORKERS
    v1._profile_settings(profile)  # 校验 profile
    with _collect_stats():
        with _v2_core(profile, fs=fs):
            hi, lo = v20.stretch_signal_v20_components(
                data, fs, target_frames, verbose=verbose,
                workers=int(workers), profile=profile, shared_zone_acc=True)
        if stats_out is not None:
            stats_out.update(get_stats())
    return hi, lo


def process_wav(input_path, output_path, ratio=1.2, pitch_semitones=0.0,
                verbose=True, output_format="flac", profile="meticulous"):
    """整文件入口：仅把每带事件核心换成 V2，V20 外层/保存/低通支路不变。"""
    profile = normalize_profile(profile)
    effective = v1._profile_settings(profile)
    fs = v1._input_working_fs(input_path, pitch_semitones)
    with _collect_stats():
        with _v2_core(profile, fs=fs):
            info = v20.process_wav(
                input_path, output_path, ratio=ratio,
                pitch_semitones=pitch_semitones, verbose=verbose,
                output_format=output_format, profile=profile,
                shared_zone_acc=True, stream_output=True)
        stats = get_stats()
    info = dict(info)
    info["version"] = "V2"
    info["algorithm_label"] = "V2"
    info["device"] = "cpu_v2"
    info["event_core"] = "v2"
    info["stereo_mode"] = "per_band_left_plan_shared_by_right"
    info["stereo_linked"] = True
    info["inserted_cycle_scaled"] = False
    info["post_delete_neighbor_resampled"] = False
    info["event_threshold"] = ("zero_sign_of_exact_integer_time_error"
                                if v1.V1_TRIGGER_RULE == "zero_sign"
                                else "half_current_natural_period")
    info["trigger_rule"] = v1.V1_TRIGGER_RULE
    info["profile"] = profile
    info["core_admission_ratio"] = effective["core_admission_ratio"]
    info["anchor_mode"] = "left_channel_all_rising_and_falling_zero_crossings"
    info["dither_mode"] = effective["dither_mode"]
    info["dither_seed"] = v1.V1_DITHER_SEED
    info["dither_amplitude_frames"] = effective["dither_amplitude_frames"]
    info["dither_per_channel_seed"] = (
        "left proposal only (base_seed)" if effective["dither_mode"] != "off"
        else None)
    info["quiet_mask_mode"] = "quietL_and_quietR"
    info["seam_value_threshold"] = V2_SEAM_VALUE_THRESHOLD
    info["seam_slope_threshold"] = V2_SEAM_SLOPE_THRESHOLD
    info["seam_fade"] = "complementary_raised_cosine_F_round_p_over_4"
    info["seam_fade_scope"] = "same_window_same_weights_LR"
    info["v2_stats"] = dict(stats)
    return info
