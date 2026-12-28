"""V1（正式对外版本，由原V21-free事件算法晋升）：左右独立 + 累计时间误差 + 零周期缩放。

与 V19/V20 的核心区别（只换事件计划/装配，其他 V20 表与后处理沿用）：
1. **左右声道不再对齐，正向/反向周期都可作事件**：每个声道用自己的全部
   上升/下降过零点 `cz[0,1,2,...]`。**每个过零点都是候选锚点**，周期是从它
   到下一个同方向过零点的完整自然周期 `cz[i+2]-cz[i]`：上升零点起为正周期，
   下降零点起为反周期。事件按时间检查所有锚点，因此上一个可为正向周期、
   下一个可为反向周期，不固定奇偶。不共享主声道 anchors、counts、qlen。
2. **插入周期完全不缩放**：候选事件是 [cz[i], cz[i+2]) 的整自然周期，
   触发时直接原样复制该周期 ``period`` 帧，不做带限/线性重采样，
   也不再取双声道平均后四舍五入成 qlen。
3. **删除周期后不缩放相邻周期**：直接跳过整自然周期；不保留 V19/V20 的
   “拼完后若长度不等于 T，再对整带做一次 bandlimited 微重采样”那一步。
4. **事件位置只由时间误差是否越过半个当前自然周期决定**（可按需切回零阈值）：
   对每个自然周期边界，维护
   ``err = T*anchor/N − 实际已输出长度``（目标时间 − 实际时间）。
   实现用精确整数分子 ``T*anchor − N*(anchor+delta)`` 与 ``N*period`` 比较：
   - 默认 `half_period`：R>1 当 ``2*err_num > N*period``（误差>当前自然周期一半）
     就原样插入当前整周期，每插一份误差减 ``period``；R<1 对称地
     ``2*err_num < −N*period``（输出超前超过半周期）就删掉当前整周期。
   - 兼容旧规则 `zero_sign`（设环境变量 `V1_TRIGGER_RULE=zero_sign`）：
     R>1 仅 `err_num>0` 插，R<1仅 `err_num<0` 删。
   阈值用了当前周期的半长，短周期会比长周期更容易触发（这是本规则的代价，
   实测对比见交接文档）。没有固定每5周期规则、无最大余数分配。
   时间误差抖动**默认关闭**（2026-12-27 起；小数周期/1-16采样点网格后，
   用户听感确认关掉无问题）。仍可显式设 `V1_DITHER_MODE=uniform` +
   `V1_DITHER_AMPLITUDE=0.1` 复现旧实验路径：比较用 `err_num + N*d`，
   每声道固定种子独立流（base seed+ch），种子可经 `V1_DITHER_SEED` 覆盖。
   没有 V17 的固定“每5周期/每组”、没有“按块补齐总长”的最大余数分配。
5. **整数取整余量只在末端处理**：事件全做完后的自然长度若与 T 差少量帧，
   只允许在输出末尾裁剪或补零；绝不重采样相邻周期/整带。
6. **长静音平台兜底（V18 同思路）**：以该带峰值为基准低于 -160 dB
   （`1e-8`）的连续静音平台，长度 >= 一个典型自然周期（中位数，至少4帧）
   就切断活动岛，过零点只在活动岛内找。平台绝不参与自然周期插入/删除：
   R>1 按累计时间误差在平台起点补零，R<1 只从平台末尾删零；不复制/删除
   跨静音的巨大假周期，也不缩放平台邻接的有声周期。全零带直接输出T个零。

保留 V20 不变的部分：H46 / V20 87带等频带边界、六区核心降采样、每个自然
周期只升采样一次的六区累加、固定逐带增益、cleanup、逐声道 RMS 恢复、后EQ、
低通互补支路（0–首边界仍是 V20 的线性时间插值）以及末端条件升调/输入升采样。
**V1 的分档配置**：veryslow（默认，旧名 standard / meticulous）与 fast 的默认六区核心
准入系数均为0.16；veryslow 默认**关闭时间误差抖动**，fast 活动带仍为44带。
六档目标采样率不再写死为 48k 的绝对值，而是沿用 48k 时的比例
8000/9600/12000/16000/24000/48000 = fs×[1/6,1/5,1/4,1/3,1/2,1]，随实际
进入 stretch 的输入采样率联动（44.1k→7350/8820/11025/14700/22050/44100，
96k→16000/19200/24000/32000/48000/96000）。带的上界须 <= 准入系数×目标
核心采样率才准入该低rate区，否则升到更高rate。
只覆盖 V1 运行期间的 v20 目标表，退出即恢复，不改V20默认。
V1是旧的逐声道整数周期线路，保留作兼容/对照；当前 CLI/UI 的 `main()` 默认把
`--stereo-mode v2frac` 分派给 V2-frac 标准线路（V1/V2/V3 仍可显式选择）。
内部复用 v17–v20 的频带/渲染数学库；V21阶段的tile spool仍只是内部历史实验。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import math
import os

import numpy as np

from .. import __version__
from . import v17, v18, v19, v20
from .profiles import PROFILE_CHOICES, normalize_profile


V1_WORKERS = int(os.environ.get("V1_WORKERS", "8"))
V1_SILENCE_REL = 1e-8  # 同 V18：相对带峰值低于 -160 dB 视为静音
V1_TRIGGER_RULE = os.environ.get("V1_TRIGGER_RULE", "half_period")
if V1_TRIGGER_RULE not in ("half_period", "zero_sign"):
    raise ValueError("V1_TRIGGER_RULE must be half_period or zero_sign")
# 时间误差抖动默认关闭；如显式设 V1_DITHER_MODE=uniform 且
# V1_DITHER_AMPLITUDE=0.1，可恢复旧的 err_num + N*d 实验路径。
V1_DITHER_MODE = os.environ.get("V1_DITHER_MODE", "off")
if V1_DITHER_MODE not in ("uniform", "off"):
    raise ValueError("V1_DITHER_MODE must be uniform or off")
V1_DITHER_SEED = int(os.environ.get("V1_DITHER_SEED", "20261227"))
V1_DITHER_AMPLITUDE = float(os.environ.get("V1_DITHER_AMPLITUDE", "0.0"))
# 六区核心的大区准入：带的上界 <= ratio × 目标核心采样率才准入该低rate区。
# 目标采样率不再写死为 48k 的绝对值：六档比例 [1/6,1/5,1/4,1/3,1/2,1]
# 随实际输入采样率联动（48k 时仍是 8000..48000，44.1k 时为
# 7350/8820/11025/14700/22050/44100，96k 时翻倍）。准入系数默认 0.16。
# 可用环境变量覆盖以做对照；不影响 v20 自己的默认表。
V1_REFERENCE_FS = 48000
V1_CORE_RATE_NUMERATORS = (8000, 9600, 12000, 16000, 24000, 48000)
V1_CORE_RATES = V1_CORE_RATE_NUMERATORS[:-1]  # 48k 参考的候选档（兼容旧引用）
V1_CORE_ADMISSION_RATIO = float(
    os.environ.get("V1_CORE_ADMISSION_RATIO", "0.16"))
V1_FAST_CORE_ADMISSION_RATIO = 0.16
V1_FAST_DITHER_MODE = "off"
V1_FAST_DITHER_AMPLITUDE = 0.0


def core_rates_for_fs(fs):
    """返回六档核心目标采样率；沿用 48k 时的比例，随输入 fs 线性缩放。"""
    scale = float(fs) / float(V1_REFERENCE_FS)
    return tuple(int(round(r * scale)) for r in V1_CORE_RATE_NUMERATORS)


def make_core_target_fs(edges, admission_ratio=None, fs=V1_REFERENCE_FS):
    """按准入系数和输入 fs 生成与V20同格式的逐带核心目标采样率。

    低五档及最高档都按 ``core_rates_for_fs(fs)`` 联动；最低合格档准入，
    都不合格时用最高档（=输入 fs）。不传 fs 时是 48k 参考表。
    """
    if admission_ratio is None:
        admission_ratio = V1_CORE_ADMISSION_RATIO
    rates = core_rates_for_fs(fs)
    out = []
    for k in range(1, len(edges) - 1):
        hi = float(edges[k + 1])
        rate = rates[-1]
        for cand in rates[:-1]:
            if hi <= float(admission_ratio) * cand:
                rate = cand
                break
        out.append(rate)
    return np.asarray(out, dtype=np.int32)


V1_STD_TARGET_FS = make_core_target_fs(v20.V20_BAND_EDGES)
V1_FAST_TARGET_FS = make_core_target_fs(
    v20.V20_FAST_BAND_EDGES, admission_ratio=V1_FAST_CORE_ADMISSION_RATIO)


def _input_working_fs(input_path, pitch_semitones):
    """与 v18.process_wav 相同口径：返回真正进入 stretch 的输入采样率。"""
    import soundfile as sf
    input_fs = int(sf.info(str(input_path)).samplerate)
    if v17.should_upsample_input(input_fs, pitch_semitones):
        return int(v17.INPUT_UPSAMPLE_TARGET_FS)
    return input_fs


def _profile_settings(profile):
    """返回当前调用生效的 V1 参数；veryslow 保留可复现实验的环境覆盖。

    旧名 ``standard`` 会被规范成 ``veryslow``，返回的 profile 也是新名。
    """
    profile = normalize_profile(profile)
    if profile == "fast":
        return {
            "profile": "fast",
            "core_admission_ratio": V1_FAST_CORE_ADMISSION_RATIO,
            "dither_mode": V1_FAST_DITHER_MODE,
            "dither_amplitude_frames": V1_FAST_DITHER_AMPLITUDE,
        }
    if profile == "veryslow":
        return {
            "profile": "veryslow",
            "core_admission_ratio": V1_CORE_ADMISSION_RATIO,
            "dither_mode": V1_DITHER_MODE,
            "dither_amplitude_frames": V1_DITHER_AMPLITUDE,
        }
    raise ValueError("unknown V1 profile: %r" % (profile,))


def _quiet_runs_at_least(quiet, min_len):
    """返回 boolean quiet 数组中长度 >= min_len 的连续 True 区间 [start,end)。"""
    if quiet.size == 0:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
    d = np.diff(np.r_[np.int8(0), quiet.astype(np.int8), np.int8(0)])
    st = np.flatnonzero(d == 1).astype(np.int64)
    en = np.flatnonzero(d == -1).astype(np.int64)
    keep = (en - st) >= int(min_len)
    return st[keep], en[keep]


def plan_events_v1(x, target_frames, dither_seed=None, profile=None,
                   quiet_mask=None):
    """单声道单带的纯时间误差事件计划（不缩放、不重采样）。

    返回 dict；insert 时 counts 为每个锚点原样复制的份数，delete 时 skip 为跳过标记。
    dither_seed 只影响确定性抖动数列的起点；默认用模块固定种子。
    anchors/ends/periods 都是该声道自己过零点的自然周期，不读另一声道。
    quiet_mask 可选：传入 1-D bool 数组时覆盖默认的单声道静音掩膜（V2/V3 用
    该频带左右声道的共同静音区）；默认 None 时与旧调用完全一致。
    长静音平台不进入 anchors：insert 放 gap_zero_insert（只补零），
    delete 放 gap_delete_start/len（只删静音样本）。
    """
    x = np.asarray(x, dtype=np.float64)
    if x.ndim != 1:
        raise ValueError("plan_events_v1 expects 1-D signal")
    N = int(x.size)
    T = int(target_frames)
    if N < 1 or T < 1:
        raise ValueError("x and target_frames must be non-empty")
    rule = V1_TRIGGER_RULE
    seed = V1_DITHER_SEED if dither_seed is None else int(dither_seed)
    if profile is None:
        dither_mode = V1_DITHER_MODE
        dither_amplitude = V1_DITHER_AMPLITUDE
    else:
        _cfg = _profile_settings(profile)
        dither_mode = _cfg["dither_mode"]
        dither_amplitude = _cfg["dither_amplitude_frames"]
    plan = {"N": N, "T": T, "ratio": T / float(N), "silence_gap_count": 0,
            "trigger_rule": rule,
            "dither_mode": dither_mode,
            "dither_seed": seed,
            "dither_amplitude_frames": dither_amplitude,
            "dither_units": "frames (added to err_num/N as err_num + N*dither)",
            "tolerance": 0.0 if rule == "zero_sign" else "period/2",
            "tolerance_rule": ("sign_of_exact_integer_time_error" if rule == "zero_sign"
                               else "half_current_natural_period")}
    if T == N:
        plan.update(kind="identity", natural_len=N)
        return plan
    scale = float(np.max(np.abs(x)))
    if scale == 0.0:
        # 全零数字静音：任何长度都由零组成，直接给目标长度的零，无需事件。
        plan.update(kind="silence_all", natural_len=N)
        return plan
    quiet = np.abs(x) <= scale * V1_SILENCE_REL
    if quiet_mask is not None:
        quiet = np.asarray(quiet_mask, dtype=bool)
        if quiet.ndim != 1 or quiet.size != x.size:
            raise ValueError("quiet_mask must be a 1-D bool array matching x")
    x_clean = np.where(quiet, 0.0, x)
    cz, upfull = v18.zero_crossings(x_clean)
    if cz.size < 4:
        # 全带无可用自然周期（近似直流/极稀疏）：不做整带重采样，只末端裁/补。
        plan.update(kind="fallback_endpoint", natural_len=N)
        return plan
    # 所有过零点（上升+下降）都是候选锚点；周期到下一个同方向零点。
    rr = np.arange(0, int(cz.size) - 2, dtype=np.int64)
    if rr.size == 0:
        plan.update(kind="fallback_endpoint", natural_len=N)
        return plan
    # 典型自然周期用全带中位数（长静音跨接的少数巨大“周期”不扰动中位数）。
    typical_period = float(np.median((cz[rr + 2] - cz[rr]).astype(np.float64)))
    # 长静音平台：连续低于 -160 dB 的样本数 >= 一个典型自然周期（至少4帧）。
    gap_min = max(4, int(math.ceil(typical_period)))
    gap_starts, gap_ends = _quiet_runs_at_least(quiet, gap_min)
    ng = int(gap_starts.size)
    plan["silence_gap_count"] = ng
    plan["typical_period"] = typical_period
    plan["silence_gap_min_samples"] = int(gap_min)
    plan["silence_rel_threshold"] = V1_SILENCE_REL
    if ng:
        # 从长静音平台处切断：自然周期只在非静音活动岛的内部寻找，绝不跨静音取周期。
        a_list = []
        e_list = []
        up_list = []
        pos = 0
        regions = []
        for gs, ge in zip(gap_starts.tolist(), gap_ends.tolist()):
            if gs > pos:
                regions.append((pos, gs))
            pos = ge
        if pos < N:
            regions.append((pos, N))
        for rs, re_ in regions:
            if re_ - rs < 2:
                continue
            czl, upl = v18.zero_crossings(x_clean[rs:re_])
            if czl.size < 4:
                continue
            rrl = np.arange(0, int(czl.size) - 2, dtype=np.int64)
            if rrl.size == 0:
                continue
            al = rs + czl[rrl].astype(np.int64)
            el = rs + czl[rrl + 2].astype(np.int64)
            a_list.append(al)
            e_list.append(el)
            up_list.append(upl[rrl])
        if not a_list:
            # 只有稀疏活动孤岛/静音：没有完整自然周期可走，整带仅末端裁/补。
            plan.update(kind="fallback_endpoint", natural_len=N)
            return plan
        anchors = np.concatenate(a_list)
        ends = np.concatenate(e_list)
        rising = np.concatenate(up_list)
    else:
        anchors = cz[rr].astype(np.int64)
        ends = cz[rr + 2].astype(np.int64)
        rising = upfull[rr].copy()
    periods = (ends - anchors).astype(np.int64)
    m = int(anchors.size)
    plan["rising_anchor"] = rising
    # anchors/ends/rising 已独立成数组；过零数组、原信号副本和静音事件
    # 都只用于生成计划，及早释放可明显压低 8 worker 同时规划的峰值。
    del x_clean, quiet, cz, rr, upfull
    if ng:
        del a_list, e_list, up_list, regions
    if dither_mode == "uniform" and dither_amplitude != 0.0:
        rng = np.random.Generator(np.random.PCG64(int(seed)))
        dither = rng.uniform(-abs(dither_amplitude),
                             abs(dither_amplitude), size=m)
    else:
        dither = np.zeros(m, dtype=np.float64)
    plan["dither_frames"] = dither
    R = T / float(N)
    gap_starts = gap_starts.astype(np.int64, copy=False)
    gap_ends = gap_ends.astype(np.int64, copy=False)
    # 事件规划是 V1 的主导热点（8 秒参考音频有 1254 万个锚点）。这里只把
    # 同一套标量运算换成本地 Python list，逐项保持整数/浮点表达式顺序：
    # 不合并判据、不改抖动、不跳锚点。numpy 数组访问会把每个标量装箱成
    # numpy scalar，并在 GIL 内多花数倍时间。
    # 事件规划是 V1 的主导热点（8 秒参考音频有 1254 万个锚点）。逐锚点
    # 运算改成本地 Python list 后明显更快，但把整条锚点表一次性转成 list
    # 会制造大量 Python int/float，长期占用内存。因此按 4096 个锚点一块
    # 转换，既保留 list 循环的速度，也不让多线程同时持有整带 Python 对象。
    # 整数恒等式 (T-N)*a - N*delta == T*a - N*(a+delta) 与原来的逐项
    # 判据、抖动表达式顺序完全相同。
    PLAN_CHUNK = 4096
    td = T - N
    base_safe = (not m) or (abs(td) * int(anchors[-1]) < (1 << 62))
    nc_safe = (not m) or (N * int(periods.max()) < (1 << 62))
    gs_py = gap_starts.tolist()
    ge_py = gap_ends.tolist()
    if R > 1.0:
        ndelta = 0  # N*(已插入 - 已删除)；插入分支只用正数
        inserted = 0
        gap_zero = np.zeros(ng, dtype=np.int64)
        counts_py = []
        if ng == 0:
            if rule == "zero_sign":
                for start in range(0, m, PLAN_CHUNK):
                    stop = min(start + PLAN_CHUNK, m)
                    base_chunk = ((td * anchors[start:stop]).tolist()
                                  if base_safe else
                                  [td * int(x) for x in anchors[start:stop].tolist()])
                    c_chunk = periods[start:stop].tolist()
                    nc_chunk = ((N * periods[start:stop]).tolist()
                                if nc_safe else [N * c for c in c_chunk])
                    nd_chunk = (N * dither[start:stop]).tolist()
                    for base, c, nc, nd in zip(base_chunk, c_chunk, nc_chunk, nd_chunk):
                        err_eff = base - ndelta + nd
                        k = 0
                        while err_eff > 0:
                            k += 1
                            ndelta += nc
                            inserted += c
                            err_eff -= nc
                        counts_py.append(k)
            else:
                for start in range(0, m, PLAN_CHUNK):
                    stop = min(start + PLAN_CHUNK, m)
                    base_chunk = ((td * anchors[start:stop]).tolist()
                                  if base_safe else
                                  [td * int(x) for x in anchors[start:stop].tolist()])
                    c_chunk = periods[start:stop].tolist()
                    nc_chunk = ((N * periods[start:stop]).tolist()
                                if nc_safe else [N * c for c in c_chunk])
                    nd_chunk = (N * dither[start:stop]).tolist()
                    for base, c, nc, nd in zip(base_chunk, c_chunk, nc_chunk, nd_chunk):
                        err_eff = base - ndelta + nd
                        k = 0
                        while 2 * err_eff > nc:
                            k += 1
                            ndelta += nc
                            inserted += c
                            err_eff -= nc
                        counts_py.append(k)
        else:
            gi = 0
            for start in range(0, m, PLAN_CHUNK):
                stop = min(start + PLAN_CHUNK, m)
                a_chunk = anchors[start:stop].tolist()
                base_chunk = ((td * anchors[start:stop]).tolist()
                              if base_safe else [td * int(x) for x in a_chunk])
                c_chunk = periods[start:stop].tolist()
                nc_chunk = ((N * periods[start:stop]).tolist()
                            if nc_safe else [N * c for c in c_chunk])
                nd_chunk = (N * dither[start:stop]).tolist()
                for a, base, c, nc, nd in zip(a_chunk, base_chunk, c_chunk, nc_chunk, nd_chunk):
                    # 位于本自然周期之前的长静音平台：原平台保留，只按当前累计时间误差补零。
                    while gi < ng and gs_py[gi] < a:
                        e_gap = ge_py[gi]
                        err_end_num = td * e_gap - ndelta
                        if err_end_num > 0:
                            z = (err_end_num + N - 1) // N  # ceil，使静音后不再落后
                            gap_zero[gi] = z
                            ndelta += N * z
                        gi += 1
                    err_eff = base - ndelta + nd
                    k = 0
                    if rule == "zero_sign":
                        while err_eff > 0:
                            k += 1
                            ndelta += nc
                            inserted += c
                            err_eff -= nc
                    else:
                        while 2 * err_eff > nc:
                            k += 1
                            ndelta += nc
                            inserted += c
                            err_eff -= nc
                    counts_py.append(k)
            while gi < ng:
                e_gap = ge_py[gi]
                err_end_num = td * e_gap - ndelta
                if err_end_num > 0:
                    z = (err_end_num + N - 1) // N
                    gap_zero[gi] = z
                    ndelta += N * z
                gi += 1
        counts = np.asarray(counts_py, dtype=np.int32)
        plan.update(kind="insert", anchors=anchors, ends=ends, periods=periods,
                    counts=counts, inserted=int(inserted), gap_zero_insert=gap_zero,
                    gap_starts=gap_starts, gap_ends=gap_ends,
                    raw_zero_inserted=int(gap_zero.sum()),
                    natural_len=N + int(inserted) + int(gap_zero.sum()))
    else:
        ndelta = 0  # 负数，等于 -N*removed
        removed = 0
        skip_idx = []
        gap_delete_start = np.full(ng, -1, dtype=np.int64)
        gap_delete_len = np.zeros(ng, dtype=np.int64)
        i = 0
        gi = 0
        for start in range(0, m, PLAN_CHUNK):
            stop = min(start + PLAN_CHUNK, m)
            a_chunk = anchors[start:stop].tolist()
            base_chunk = ((td * anchors[start:stop]).tolist()
                          if base_safe else [td * int(x) for x in a_chunk])
            c_chunk = periods[start:stop].tolist()
            nc_chunk = ((N * periods[start:stop]).tolist()
                        if nc_safe else [N * c for c in c_chunk])
            nd_chunk = (N * dither[start:stop]).tolist()
            while i < stop:
                j = i - start
                c = c_chunk[j]
                nc = nc_chunk[j]
                if ng:
                    a = a_chunk[j]
                    # 长静音平台：只允许删掉平台内部最末尾的静音样本；不碰相邻有声周期。
                    while gi < ng and gs_py[gi] < a:
                        e_gap = ge_py[gi]
                        err_end_num = td * e_gap - ndelta
                        if err_end_num < 0:
                            d = min(ge_py[gi] - gs_py[gi],
                                    int((-err_end_num + N // 2) // N))
                            if d > 0:
                                gap_delete_start[gi] = e_gap - d
                                gap_delete_len[gi] = d
                                ndelta -= N * d
                        gi += 1
                err_eff = base_chunk[j] - ndelta + nd_chunk[j]
                if (err_eff < 0 if rule == "zero_sign" else 2 * err_eff < -nc):
                    skip_idx.append(i)
                    ndelta -= nc
                    removed += c
                    i += 2
                else:
                    i += 1
        if ng:
            while gi < ng:
                e_gap = ge_py[gi]
                err_end_num = td * e_gap - ndelta
                if err_end_num < 0:
                    d = min(ge_py[gi] - gs_py[gi],
                            int((-err_end_num + N // 2) // N))
                    if d > 0:
                        gap_delete_start[gi] = e_gap - d
                        gap_delete_len[gi] = d
                        ndelta -= N * d
                gi += 1
        skip = np.zeros(m, dtype=bool)
        if skip_idx:
            skip[skip_idx] = True
        plan.update(kind="delete", anchors=anchors, ends=ends, periods=periods,
                    skip=skip, removed=int(removed),
                    gap_starts=gap_starts, gap_ends=gap_ends,
                    gap_delete_start=gap_delete_start, gap_delete_len=gap_delete_len,
                    raw_deleted=int(gap_delete_len.sum()),
                    natural_len=N - int(removed) - int(gap_delete_len.sum()))
    return plan


def _endpoint_fit(out, T):
    """只在末端裁/补到 T；不做任何重采样。"""
    T = int(T)
    n = int(out.size)
    if n == T:
        return out
    if n > T:
        return out[:T].copy()
    return np.pad(out, (0, T - n), mode="constant")


def _assemble_plan_v1(x, plan):
    """按计划把原样整自然周期插入/跳过；只做原样复制，绝不重采样。"""
    x = np.asarray(x, dtype=np.float64)
    N = int(x.size)
    T = int(plan["T"])
    kind = plan["kind"]
    if kind == "identity":
        if N == T:
            return x.copy()
        return _endpoint_fit(x, T)
    if kind == "silence_all":
        return np.zeros(T, dtype=np.float64)
    if kind == "fallback_endpoint":
        return _endpoint_fit(x, T)
    anchors, ends = plan["anchors"], plan["ends"]
    periods = plan["periods"]
    natural_len = int(plan["natural_len"])
    # 直接按目标长度 T 分配（zeros：静音缺口与 natural_len<T 的尾部补零天然就位），
    # 写入时按 T 截断。旧实现先分配 natural_len 再 _endpoint_fit(out, T) ->
    # out[:T].copy()；常见 natural_len 只比 T 多 0–2 帧，却多一次整带拷贝。
    # op 仍按完整 natural_len 计数（用于末尾一致性检查），T 以外的位置不再写入。
    out = np.zeros(T, dtype=np.float64)
    op = 0
    if kind == "insert":
        counts = plan["counts"]
        gap_zero = plan["gap_zero_insert"]
        gap_starts = plan["gap_starts"]
        nat_idx = np.nonzero(counts)[0]
        gap_idx = np.nonzero(gap_zero)[0]
        ni = gi = 0
        src = 0
        # 合并两类插入：长静音平台补零 / 自然周期原样副本；同位置时补零先。
        while ni < nat_idx.size or gi < gap_idx.size:
            nat_pos = int(anchors[nat_idx[ni]]) if ni < nat_idx.size else N + 1
            gap_pos = int(gap_starts[gap_idx[gi]]) if gi < gap_idx.size else N + 1
            if gap_pos <= nat_pos:
                pos = gap_pos
                if pos > src:
                    n = pos - src
                    if op < T:
                        take = n if op + n <= T else T - op
                        out[op:op + take] = x[src:src + take]
                    op += n
                z = int(gap_zero[gap_idx[gi]])
                # out 已全零：平台补零只需推进逻辑位置，不再写入。
                op += z
                src = pos
                gi += 1
            else:
                pos = nat_pos
                i = int(nat_idx[ni])
                k = int(counts[i])
                c = int(periods[i])
                if pos > src:
                    n = pos - src
                    if op < T:
                        take = n if op + n <= T else T - op
                        out[op:op + take] = x[src:src + take]
                    op += n
                cyc = x[pos:pos + c]
                for _ in range(k):
                    if op < T:
                        take = c if op + c <= T else T - op
                        out[op:op + take] = cyc[:take]
                    op += c
                src = pos
                ni += 1
        n = N - src
        if op < T and n > 0:
            take = n if op + n <= T else T - op
            out[op:op + take] = x[src:src + take]
        op += n
    elif kind == "delete":
        skip = plan["skip"]
        del_starts = [anchors[skip]]
        del_ends = [ends[skip]]
        gd = plan["gap_delete_len"] > 0
        if np.any(gd):
            del_starts.append(plan["gap_delete_start"][gd])
            del_ends.append(plan["gap_delete_start"][gd] + plan["gap_delete_len"][gd])
        ds = np.concatenate(del_starts)
        de = np.concatenate(del_ends)
        order = np.argsort(ds, kind="stable")
        ds = ds[order]
        de = de[order]
        src = 0
        for z, e in zip(ds.tolist(), de.tolist()):
            if e <= src:
                continue
            if z > src:
                n = z - src
                if op < T:
                    take = n if op + n <= T else T - op
                    out[op:op + take] = x[src:src + take]
                op += n
            src = e
        n = N - src
        if op < T and n > 0:
            take = n if op + n <= T else T - op
            out[op:op + take] = x[src:src + take]
        op += n
    else:
        raise ValueError("unknown event plan kind: %r" % kind)
    if op != natural_len:
        raise RuntimeError("v1 natural length mismatch: %d != %d" %
                           (op, natural_len))
    return out


def stretch_band_v1(x, target_frames, return_stats=False, dither_seed=None,
                    profile=None):
    """单声道单带：纯自然周期整块插/删 + 末端裁/补，无任何周期缩放。"""
    plan = plan_events_v1(x, target_frames, dither_seed=dither_seed,
                          profile=profile)
    y = _assemble_plan_v1(x, plan)
    if not return_stats:
        return y
    kind = plan["kind"]
    if kind == "insert":
        arr = plan["counts"]
        event_count = int(np.count_nonzero(arr))
        copies = int(arr.sum())
        extra = int(plan["inserted"]) + int(plan["raw_zero_inserted"])
    elif kind == "delete":
        arr = plan["skip"]
        event_count = int(np.count_nonzero(arr)) + int(np.count_nonzero(plan["gap_delete_len"]))
        copies = event_count
        extra = int(plan["removed"]) + int(plan["raw_deleted"])
    else:
        event_count = copies = extra = 0
    return y, {
        "kind": kind, "natural_len": int(plan["natural_len"]),
        "target": int(target_frames), "event_count": event_count,
        "copies_or_deleted": copies, "extra_or_removed": extra,
        "endpoint_trim": max(0, int(plan["natural_len"]) - int(target_frames)),
        "endpoint_pad": max(0, int(target_frames) - int(plan["natural_len"])),
        "silence_gap_count": int(plan.get("silence_gap_count", 0)),
        "raw_zero_inserted": int(plan.get("raw_zero_inserted", 0)),
        "raw_deleted": int(plan.get("raw_deleted", 0)),
    }


def stretch_band_v1_joint(x, fs, target_frames, lo_hz, hi_hz):
    """替换 v19.stretch_band_v19_joint 的 V20 兼容单带入口。

    x 是 (Nds, nc)。对每个声道独立跑 plan/assemble；两声道不做任何同步。
    fs/lo_hz/hi_hz 只为签名兼容（事件计划本身只用整数样点与累计时长）。
    """
    del fs, lo_hz, hi_hz
    x = np.asarray(x, dtype=np.float64)
    if x.ndim == 1:
        x = x[:, None]
    N, nc = x.shape
    out = np.empty((int(target_frames), nc), dtype=np.float64)
    for ch in range(nc):
        # 每个声道用独立但可复现的抖动流（固定基准种子 + 声道号）。
        out[:, ch] = stretch_band_v1(
            x[:, ch], target_frames, dither_seed=V1_DITHER_SEED + ch)
    return out


@contextmanager
def _v1_core(profile="veryslow", fs=V1_REFERENCE_FS):
    """只在本次调用内换事件核心和分档配置，退出后完整恢复。

    fs 是真正进入 stretch 的采样率；六档目标率随它联动。
    """
    global V1_CORE_ADMISSION_RATIO, V1_DITHER_MODE, V1_DITHER_AMPLITUDE
    profile = normalize_profile(profile)
    _profile_settings(profile)  # 校验 profile
    orig_joint = v19.stretch_band_v19_joint
    orig_std = v20.V20_CORE_BAND_TARGET_FS
    orig_fast = v20.V20_FAST_BAND_TARGET_FS
    orig_ratio = V1_CORE_ADMISSION_RATIO
    orig_dither_mode = V1_DITHER_MODE
    orig_dither_amplitude = V1_DITHER_AMPLITUDE
    std_targets = make_core_target_fs(
        v20.V20_BAND_EDGES, admission_ratio=V1_CORE_ADMISSION_RATIO, fs=fs)
    fast_targets = make_core_target_fs(
        v20.V20_FAST_BAND_EDGES,
        admission_ratio=V1_FAST_CORE_ADMISSION_RATIO, fs=fs)
    v19.stretch_band_v19_joint = stretch_band_v1_joint
    v20.V20_CORE_BAND_TARGET_FS = std_targets
    v20.V20_FAST_BAND_TARGET_FS = fast_targets
    if profile == "fast":
        # fast 是产品定义：关闭时间误差抖动，准入0.16；不是环境覆盖的副作用。
        V1_CORE_ADMISSION_RATIO = V1_FAST_CORE_ADMISSION_RATIO
        V1_DITHER_MODE = V1_FAST_DITHER_MODE
        V1_DITHER_AMPLITUDE = V1_FAST_DITHER_AMPLITUDE
    try:
        yield
    finally:
        v19.stretch_band_v19_joint = orig_joint
        v20.V20_CORE_BAND_TARGET_FS = orig_std
        v20.V20_FAST_BAND_TARGET_FS = orig_fast
        V1_CORE_ADMISSION_RATIO = orig_ratio
        V1_DITHER_MODE = orig_dither_mode
        V1_DITHER_AMPLITUDE = orig_dither_amplitude


def stretch_signal_v1_components(data, fs, target_frames, verbose=False,
                                        workers=None, profile="veryslow"):
    """V1 核心：临时替换 V19 的单带核心，其余完全复用 V20 流程。"""
    profile = normalize_profile(profile)
    if workers is None:
        workers = V1_WORKERS
    _profile_settings(profile)
    with _v1_core(profile, fs=fs):
        return v20.stretch_signal_v20_components(
            data, fs, target_frames, verbose=verbose, workers=int(workers),
            profile=profile, shared_zone_acc=True)


def process_wav(input_path, output_path, ratio=1.2, pitch_semitones=0.0,
                verbose=True, output_format="flac", profile="veryslow"):
    """整文件入口：仅换事件核心为 V1，V20 外层/保存/低通支路不变。"""
    profile = normalize_profile(profile)
    effective = _profile_settings(profile)
    fs = _input_working_fs(input_path, pitch_semitones)
    with _v1_core(profile, fs=fs):
        info = v20.process_wav(
            input_path, output_path, ratio=ratio, pitch_semitones=pitch_semitones,
            verbose=verbose, output_format=output_format, profile=profile,
            shared_zone_acc=True, stream_output=True)
    info = dict(info)
    info["version"] = "V1"
    info["algorithm_label"] = "V1"
    info["device"] = "cpu_v1"
    info["event_core"] = "v1"
    info["stereo_linked"] = False
    info["inserted_cycle_scaled"] = False
    info["post_delete_neighbor_resampled"] = False
    info["event_threshold"] = ("zero_sign_of_exact_integer_time_error"
                                if V1_TRIGGER_RULE == "zero_sign"
                                else "half_current_natural_period")
    info["trigger_rule"] = V1_TRIGGER_RULE
    info["profile"] = profile
    info["core_admission_ratio"] = effective["core_admission_ratio"]
    info["anchor_mode"] = "all_rising_and_falling_zero_crossings"
    info["dither_mode"] = effective["dither_mode"]
    info["dither_seed"] = V1_DITHER_SEED
    info["dither_amplitude_frames"] = effective["dither_amplitude_frames"]
    info["dither_per_channel_seed"] = (
        "base_seed + channel_index" if effective["dither_mode"] != "off" else None)
    return info


def _cli_profile(value):
    """CLI 档位类型：接受旧名 standard / meticulous 并规范成 veryslow。"""
    value = normalize_profile(value)
    if value not in PROFILE_CHOICES:
        raise argparse.ArgumentTypeError(
            "invalid profile %r (choose from %s)"
            % (value, ", ".join(PROFILE_CHOICES)))
    return value


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="音乐拉面师傅 — 时间伸缩命令行（标准线路：V2-frac）",
        epilog="示例: noodle-stretcher-cli.exe input.wav output.flac --ratio 1.2 --profile veryslow")
    ap.add_argument("input", help="输入音频文件：WAV / MP3 / OGG / OPUS / FLAC")
    ap.add_argument("output", help="输出音频文件（由 --output-format 决定编码；FLAC 为无损）")
    ap.add_argument("--ratio", type=float, default=1.2,
                    help="时长倍率：输出时长 / 输入时长（默认 1.2）")
    ap.add_argument("--pitch", type=float, default=0.0,
                    help="音高偏移，单位半音（默认 0）")
    ap.add_argument("--output-format", choices=("flac", "opus", "aac"), default="flac",
                    help="输出编码（默认 flac）")
    ap.add_argument("--profile", type=_cli_profile, choices=PROFILE_CHOICES,
                    default="veryslow",
                    help="质量档：veryslow=质量优先（默认、最慢，与 x264 慢档同名），"
                         "fast=速度优先，ultrafast=最快（仅 v2frac）；"
                         "旧名 standard / meticulous 仍兼容并归一为 veryslow")
    ap.add_argument("--stereo-mode", choices=("v2frac", "v1", "v2", "v3"),
                    default="v2frac",
                    help="立体声处理：v2frac=V2-frac 标准线路（默认，浮点周期+分数延迟）；"
                         "v1=旧逐声道整数周期；v2=原共享左计划；v3=相位分三组（旧实验）")
    ap.add_argument("--device", choices=("cpu", "gpu"), default="cpu",
                    help="计算设备：cpu=默认/参考实现；gpu=可选速度原型"
                         "（仅 v2frac+veryslow 的 insert q 映射、接缝淡化、"
                         "分数延迟渲染与 cleanup FFT，"
                         "需独立安装且可用的 PyTorch+CUDA）")
    ap.add_argument("--version", action="version",
                    version=f"NOODLE STRETCHER CLI {__version__}")
    a = ap.parse_args(argv)
    if a.profile == "ultrafast" and a.stereo_mode != "v2frac":
        ap.error("--profile ultrafast 仅支持默认的 --stereo-mode v2frac")
    if a.device == "gpu" and a.stereo_mode != "v2frac":
        ap.error("--device gpu 仅支持默认的 --stereo-mode v2frac")
    if a.device == "gpu" and a.profile != "veryslow":
        ap.error("--device gpu 首轮原型仅支持 --profile veryslow；其他档位请用 --device cpu")
    if a.stereo_mode == "v2frac":
        from . import v2_frac as _mode
    elif a.stereo_mode == "v2":
        from . import v2 as _mode
    elif a.stereo_mode == "v3":
        from . import v3 as _mode
    else:
        _mode = None
    if _mode is not None:
        if a.stereo_mode == "v2frac":
            if a.device == "gpu":
                _mode.process_wav(
                    a.input, a.output, ratio=a.ratio,
                    pitch_semitones=a.pitch, verbose=True,
                    output_format=a.output_format, profile=a.profile,
                    device="gpu")
            else:
                _mode.process_wav(
                    a.input, a.output, ratio=a.ratio,
                    pitch_semitones=a.pitch, verbose=True,
                    output_format=a.output_format, profile=a.profile)
        else:
            _mode.process_wav(a.input, a.output, ratio=a.ratio,
                              pitch_semitones=a.pitch, verbose=True,
                              output_format=a.output_format, profile=a.profile)
        return 0
    process_wav(a.input, a.output, ratio=a.ratio, pitch_semitones=a.pitch,
                verbose=True, output_format=a.output_format, profile=a.profile)
    return 0


if __name__ == "__main__":
    main()
