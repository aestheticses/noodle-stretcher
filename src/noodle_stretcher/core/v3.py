"""V3（实验轮）：每频带按瞬时相位差分左/中/右三个双声道组；组内左右各用自然周期，
右声道用自己的过零点/周期，但事件触发相对左声道的累计时间误差 Δ=S_L−S_R。

设计见 docs/V3.md。要点：
1. 每频带对 L/R 做解析信号（Hilbert），δ=wrap(angle(zR)−angle(zL))：
   δ<−θ → 左相位组（R 落后 L），|δ|≤θ → 中相位组（同相），δ>θ → 右相位组（R 超前）。
   软权重 wL/wC/wR 逐样点相加恒为 1，三个组各自仍是双声道（同一权重同时乘 L、R）。
2. 每个组内：
   - 左声道：v1.plan_events_v1（含该组左右共同 quiet 掩膜）；
   - 右声道：候选锚点/自然周期全部来自右声道自己（v1.plan_events_v1 的 anchors/periods，
     不求平均、不用左周期）；否在锚点 b_j 插/删由 Δ(b_j)=S_L(b_j)−S_R 决定：
     T>N 插入分支 while 2Δ > q_j；T<N 删除分支 if 2Δ < −q_j（删后跳过一个候选，同 V1）；
     右声道不抽独立抖动；末端裁/补沿用 v1._assemble_plan_v1。
   - 组内任一声道无可用自然周期（fallback/silence_all 等）时，该组标“未锁定”，
     整组回退 V1 的逐声道独立路径。
3. 三个组各自 assemble 后再相加，随后仍走 v20 的分带/cleanup/RMS/后EQ 管线。
4. 默认 V1 路径完全不变：本模块只在显式调用 / 临时 patch 的上下文里替换
   v19.stretch_band_v19_joint，退出即恢复。

默认参数（未调参，可经参数或环境变量覆盖）：θ=π/6，软过渡宽=π/18（跨 ±θ），
低能量门限=1e-3×该带几何平均幅度峰值（以下归中相位组）。
"""
from __future__ import annotations

from contextlib import contextmanager
import math
import os

import numpy as np

from . import v1, v19, v20
from .profiles import normalize_profile


# 可配置默认（不调参；环境变量便于 lead 做对照实验）
V3_THETA = float(os.environ.get("V3_THETA", repr(math.pi / 6.0)))
V3_SMOOTHING = float(os.environ.get("V3_SMOOTHING", repr(math.pi / 18.0)))
V3_LOW_ENERGY_REL = float(os.environ.get("V3_LOW_ENERGY_REL", "1e-3"))
V3_WORKERS = int(os.environ.get("V3_WORKERS", str(v1.V1_WORKERS)))


def _wrap_phase(delta):
    """把相位差折到 (−π, π]。"""
    return (np.asarray(delta, dtype=np.float64) + np.pi) % (2.0 * np.pi) - np.pi


def _analytic(x):
    """实信号→复解析信号（FFT 版 Hilbert），长度不限（奇偶都支持）。"""
    x = np.asarray(x, dtype=np.float64)
    if x.ndim != 1:
        raise ValueError("_analytic expects a 1-D signal")
    n = int(x.size)
    if n == 0:
        return x.astype(np.complex128, copy=True)
    spec = np.fft.fft(x)
    h = np.zeros(n, dtype=np.float64)
    if n % 2 == 0:
        h[0] = 1.0
        h[n // 2] = 1.0
        h[1:n // 2] = 2.0
    else:
        h[0] = 1.0
        h[1:(n + 1) // 2] = 2.0
    return np.fft.ifft(spec * h)


def _resolve_params(theta, smoothing, low_energy_rel):
    th = V3_THETA if theta is None else float(theta)
    sm = V3_SMOOTHING if smoothing is None else float(smoothing)
    le = V3_LOW_ENERGY_REL if low_energy_rel is None else float(low_energy_rel)
    if not (0.0 <= th <= math.pi):
        raise ValueError("theta must be in [0, pi]")
    sm = max(float(sm), 1e-9)
    if le < 0.0:
        raise ValueError("low_energy_rel must be >= 0")
    return th, sm, le


def phase_weights_v3(L, R, theta=None, smoothing=None, low_energy_rel=None):
    """返回 (wL, wC, wR)，逐样点非负且和为 1（同一权重同时乘 L、R）。

    wL: δ<0（R 相位落后 L，左相位组）；wR: δ>0（R 超前 L，右相位组）；wC=1−wL−wR。
    软过渡：|δ| 从 θ−sm/2 到 θ+sm/2 由 0 平滑升到 1；低能量处（几何平均幅度
    < 阈值）按平滑门限退回中相位组。反相 |δ|≈π 处按 δ 的符号归左右侧组（未另设残差）。
    """
    L = np.asarray(L, dtype=np.float64)
    R = np.asarray(R, dtype=np.float64)
    if L.ndim != 1 or R.ndim != 1 or L.size != R.size:
        raise ValueError("L and R must be 1-D with equal length")
    th, sm, le = _resolve_params(theta, smoothing, low_energy_rel)
    n = int(L.size)
    if n == 0:
        return (np.zeros(0), np.zeros(0), np.zeros(0))
    zL = _analytic(L)
    zR = _analytic(R)
    delta = _wrap_phase(np.angle(zR) - np.angle(zL))

    # 软过渡：θ 两侧各 sm/2；边界按硬分类在 |δ|≤θ 归中。
    lo = max(0.0, th - 0.5 * sm)
    u = np.clip((np.abs(delta) - lo) / sm, 0.0, 1.0)
    side = u * u * (3.0 - 2.0 * u)

    if le > 0.0:
        amp = np.sqrt(np.abs(zL) * np.abs(zR))
        peak = float(amp.max()) if amp.size else 0.0
        if peak > 0.0:
            thr = le * peak
            g = np.clip((amp - thr) / thr, 0.0, 1.0)
            side *= g * g * (3.0 - 2.0 * g)
        else:
            side = np.zeros(n, dtype=np.float64)

    wL = np.where(delta < 0.0, side, 0.0)
    wR = np.where(delta > 0.0, side, 0.0)
    wC = 1.0 - wL - wR
    return (wL, wC, wR)


def phase_split_band(L, R, theta=None, smoothing=None, low_energy_rel=None):
    """把一个频带的 (L,R) 拆成三个双声道组 {"L","C","R"}，每组 shape (N,2)。

    三组逐样点相加等于 np.stack([L,R], axis=1)（浮点误差内），因为共用一组和为 1 的权重。
    """
    L = np.asarray(L, dtype=np.float64)
    R = np.asarray(R, dtype=np.float64)
    wL, wC, wR = phase_weights_v3(L, R, theta=theta, smoothing=smoothing,
                                  low_energy_rel=low_energy_rel)
    return {
        "L": np.column_stack([wL * L, wL * R]),
        "C": np.column_stack([wC * L, wC * R]),
        "R": np.column_stack([wR * L, wR * R]),
    }


def _shift_events(plan):
    """从一份 V1 计划抽出累计时间位移事件 (positions, amounts)。

    位置 = 该事件在源时间里生效的时机；amount = 帧位移，插入正、删除负。
    - 周期事件：锚点 anchors；
    - 长静音平台补零：gap_starts（组装时零样本写在平台起点，v1._assemble_plan_v1）；
    - 长静音平台删除：gap_delete_start（v1._assemble_plan_v1 的删除从该处开始，
      不是静音段起点 gap_starts；删的是平台末尾的静音样本）。
    """
    kind = plan["kind"]
    pos_parts = []
    amt_parts = []
    if kind == "insert":
        counts = np.asarray(plan["counts"], dtype=np.int64)
        idx = np.flatnonzero(counts > 0)
        if idx.size:
            pos_parts.append(np.asarray(plan["anchors"], dtype=np.int64)[idx])
            amt_parts.append(counts[idx] * np.asarray(plan["periods"], dtype=np.int64)[idx])
        gz = np.asarray(plan.get("gap_zero_insert", np.zeros(0)), dtype=np.int64)
        gi = np.flatnonzero(gz > 0)
        if gi.size:
            pos_parts.append(np.asarray(plan["gap_starts"], dtype=np.int64)[gi])
            amt_parts.append(gz[gi])
    elif kind == "delete":
        skip = np.asarray(plan["skip"], dtype=bool)
        idx = np.flatnonzero(skip)
        if idx.size:
            pos_parts.append(np.asarray(plan["anchors"], dtype=np.int64)[idx])
            amt_parts.append(-np.asarray(plan["periods"], dtype=np.int64)[idx])
        gd = np.asarray(plan.get("gap_delete_len", np.zeros(0)), dtype=np.int64)
        gi = np.flatnonzero(gd > 0)
        if gi.size:
            # 与 v1._assemble_plan_v1 一致：删除从 gap_delete_start 生效，而不是 gap_starts。
            pos_parts.append(np.asarray(plan["gap_delete_start"], dtype=np.int64)[gi])
            amt_parts.append(-gd[gi])
    if not pos_parts:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
    pos = np.concatenate(pos_parts).astype(np.int64, copy=False)
    amt = np.concatenate(amt_parts).astype(np.int64, copy=False)
    order = np.argsort(pos, kind="stable")
    return pos[order], amt[order]


class _ShiftTimeline:
    """S_L(x)：源位置 x 之前已生效事件（严格 position < x）的累计时间位移。"""

    def __init__(self, plan):
        self.pos, self.amt = _shift_events(plan)
        self.prefix = np.concatenate(
            [np.zeros(1, dtype=np.int64), np.cumsum(self.amt, dtype=np.int64)])

    def before(self, x):
        k = int(np.searchsorted(self.pos, int(x), side="left"))
        return int(self.prefix[k])


def plan_right_from_left(x_r, plan_l, quiet_mask=None, profile=None):
    """右声道计划：自己的过零点/自然周期，按 Δ=S_L−S_R 触发。

    返回 (plan_R, locked, reason)。
    - x_r：该相位组的右声道（与 plan_l 同长度 N）。
    - plan_l：该组左声道的 v1.plan_events_v1 结果（insert/delete）。
    - quiet_mask：该组左右共同 quiet 掩膜（仅用于取右自己的 anchors/periods；
      右自己的 gap 事件沿用其 V1 基础计划里的 gap_zero_insert/gap_delete_len）。
    - 右声道不另加独立抖动；触发阈值固定为半周期（2Δ > q 插，2Δ < −q 删），
      删除一个周期后像 V1 一样跳过下一个候选锚点。
    - S_L(b_j) 取严格早于 b_j 已生效的事件（含左的周期/静音平台事件）。
    未锁定条件：左计划不是 insert/delete，或右声道自身没有足够自然周期。
    """
    if plan_l is None or plan_l.get("kind") not in ("insert", "delete"):
        return None, False, "left_plan_kind=%s" % (
            None if plan_l is None else plan_l.get("kind"))
    x_r = np.asarray(x_r, dtype=np.float64)
    N = int(plan_l["N"])
    T = int(plan_l["T"])
    if x_r.ndim != 1 or x_r.size != N:
        raise ValueError("x_r must be 1-D with length plan_l['N']")
    if T == N:
        return None, False, "identity"
    expected = "insert" if T > N else "delete"
    base = v1.plan_events_v1(x_r, T, profile=profile, quiet_mask=quiet_mask)
    if base.get("kind") != expected or base.get("anchors") is None or base["anchors"].size == 0:
        return None, False, "right_no_natural_cycles(kind=%s)" % base.get("kind")

    anchors = np.asarray(base["anchors"], dtype=np.int64)
    periods = np.asarray(base["periods"], dtype=np.int64)
    m = int(anchors.size)
    tl = _ShiftTimeline(plan_l)
    S_R = 0

    if T > N:
        counts_R = np.zeros(m, dtype=np.int64)
        gz = np.asarray(base.get("gap_zero_insert", np.zeros(0)), dtype=np.int64)
        gst = np.asarray(base.get("gap_starts", np.zeros(0)), dtype=np.int64)
        ng = int(gz.size)
        gi = 0
        for j in range(m):
            bj = int(anchors[j])
            while gi < ng and int(gst[gi]) < bj:
                S_R += int(gz[gi])
                gi += 1
            qj = int(periods[j])
            delta = tl.before(bj) - S_R
            while 2 * delta > qj:
                counts_R[j] += 1
                S_R += qj
                delta -= qj
        plan_r = dict(base)
        plan_r["counts"] = counts_R
        plan_r["inserted"] = int(np.sum(counts_R * periods))
        plan_r["natural_len"] = int(N + plan_r["inserted"] + int(plan_r["raw_zero_inserted"]))
    else:
        skip_R = np.zeros(m, dtype=bool)
        gd = np.asarray(base.get("gap_delete_len", np.zeros(0)), dtype=np.int64)
        # 与左的 S_L 口径一致：右自己的 gap 删除也在 gap_delete_start 才计入 S_R。
        gst = np.asarray(base.get("gap_delete_start", np.zeros(0)), dtype=np.int64)
        ng = int(gd.size)
        gi = 0
        j = 0
        while j < m:
            bj = int(anchors[j])
            while gi < ng and int(gst[gi]) < bj:
                S_R -= int(gd[gi])
                gi += 1
            qj = int(periods[j])
            delta = tl.before(bj) - S_R
            if 2 * delta < -qj:
                skip_R[j] = True
                S_R -= qj
                j += 2
            else:
                j += 1
        plan_r = dict(base)
        plan_r["skip"] = skip_R
        plan_r["removed"] = int(np.sum(periods[skip_R]))
        plan_r["raw_deleted"] = int(np.sum(np.asarray(plan_r["gap_delete_len"], dtype=np.int64)))
        plan_r["natural_len"] = int(N - plan_r["removed"] - plan_r["raw_deleted"])
    plan_r["trigger_reference"] = "v3_relative_left_time_error"
    return plan_r, True, None


def _quiet_mask_own(x):
    """与 v1.plan_events_v1 相同的单声道静音判定（相对自身带峰值 −160 dB）。"""
    x = np.asarray(x, dtype=np.float64)
    scale = float(np.max(np.abs(x))) if x.size else 0.0
    if scale == 0.0:
        return np.ones(x.size, dtype=bool)
    return np.abs(x) <= scale * v1.V1_SILENCE_REL


def _assemble_or_fallback(Lg, Rg, T, g, plan_L, plan_R, profile, locked, reason):
    """组装配：锁定→左 plan_L / 右 plan_R；未锁定→该组 V1 逐声道路径。"""
    if locked and plan_L is not None and plan_R is not None:
        yL = v1._assemble_plan_v1(Lg, plan_L)
        yR = v1._assemble_plan_v1(Rg, plan_R)
        return yL, yR
    # 回退：该组按 V1 的逐声道路径（各自过零/自然周期/静音掩膜/抖动流）
    yL = v1.stretch_band_v1(Lg, T, dither_seed=v1.V1_DITHER_SEED + 0, profile=profile)
    yR = v1.stretch_band_v1(Rg, T, dither_seed=v1.V1_DITHER_SEED + 1, profile=profile)
    return yL, yR


def _group_event_count(plan):
    if plan is None:
        return 0
    kind = plan.get("kind")
    if kind == "insert":
        return int(np.count_nonzero(plan.get("counts", np.zeros(0)))) + int(
            np.count_nonzero(plan.get("gap_zero_insert", np.zeros(0))))
    if kind == "delete":
        return int(np.count_nonzero(plan.get("skip", np.zeros(0, dtype=bool)))) + int(
            np.count_nonzero(plan.get("gap_delete_len", np.zeros(0))))
    return 0


def _stretch_group_v3(Lg, Rg, T, g, profile=None, return_stats=False):
    """单个相位组：左 V1 计划 + 右相对左误差计划，然后各自 V1 装配。"""
    Lg = np.asarray(Lg, dtype=np.float64)
    Rg = np.asarray(Rg, dtype=np.float64)
    T = int(T)
    N = int(Lg.size)
    st = {"group": int(g), "locked": False, "fallback_reason": None,
          "left_plan_kind": None, "right_plan_kind": None,
          "left_event_count": 0, "right_event_count": 0}
    if T == N:
        st.update(locked=True, left_plan_kind="identity", right_plan_kind="identity")
        if return_stats:
            return Lg.copy(), Rg.copy(), st
        return Lg.copy(), Rg.copy()
    if not np.any(Lg != 0.0) and not np.any(Rg != 0.0):
        st.update(locked=True, left_plan_kind="silence_all", right_plan_kind="silence_all")
        z = np.zeros(T, dtype=np.float64)
        if return_stats:
            return z.copy(), z.copy(), st
        return z.copy(), z.copy()

    quiet_g = _quiet_mask_own(Lg) & _quiet_mask_own(Rg)
    plan_L = v1.plan_events_v1(Lg, T, dither_seed=v1.V1_DITHER_SEED + int(g),
                               profile=profile, quiet_mask=quiet_g)
    st["left_plan_kind"] = plan_L.get("kind")
    plan_R = None
    locked = False
    reason = None
    if plan_L.get("kind") in ("insert", "delete"):
        plan_R, locked, reason = plan_right_from_left(
            Rg, plan_L, quiet_mask=quiet_g, profile=profile)
        if plan_R is not None:
            st["right_plan_kind"] = plan_R.get("kind")
    else:
        reason = "left_plan_kind=%s" % plan_L.get("kind")
    st["locked"] = bool(locked and plan_R is not None)
    st["fallback_reason"] = None if st["locked"] else reason
    st["left_event_count"] = _group_event_count(plan_L) if st["locked"] else 0
    st["right_event_count"] = _group_event_count(plan_R) if st["locked"] else 0
    yL, yR = _assemble_or_fallback(Lg, Rg, T, g, plan_L, plan_R, profile,
                                   st["locked"], reason)
    if return_stats:
        return yL, yR, st
    return yL, yR


def stretch_band_v3_joint(x, fs, target_frames, lo_hz, hi_hz, theta=None,
                          smoothing=None, low_energy_rel=None, profile=None,
                          return_stats=False):
    """V3 单带入口：每频带相位拆分三组 → 各组左右各自计划/装配 → 三组相加。

    x: (N,2)（或 (N,1)/(N,) 回退 V1；多于 2 声道时前两声道走 V3，其余逐声道 V1）。
    返回 (T,2) float64；return_stats=True 时返回 (y, stats)。
    fs/lo_hz/hi_hz 只为与 v19.stretch_band_v19_joint 签名兼容（本算法只用整数样点）。
    """
    del fs, lo_hz, hi_hz
    x = np.asarray(x, dtype=np.float64)
    if x.ndim == 1:
        x = x[:, None]
    if x.ndim != 2:
        raise ValueError("x must be 1-D or 2-D")
    N, nc = x.shape
    T = int(target_frames)
    th, sm, le = _resolve_params(theta, smoothing, low_energy_rel)
    stats = {"theta": th, "smoothing": sm, "low_energy_rel": le,
             "stereo": nc >= 2, "groups": []}
    if nc == 1:
        y = v1.stretch_band_v1_joint(x, None, T, None, None)
        if return_stats:
            return y, stats
        return y
    if T == N:
        y = x.copy()
        if return_stats:
            return y, stats
        return y
    if not np.any(x != 0.0):
        y = np.zeros((T, nc), dtype=np.float64)
        if return_stats:
            return y, stats
        return y

    L = x[:, 0]
    R = x[:, 1]
    weights = phase_weights_v3(L, R, theta=th, smoothing=sm, low_energy_rel=le)
    y = np.zeros((T, nc), dtype=np.float64)
    for g, w in enumerate(weights):
        Lg = w * L
        Rg = w * R
        if return_stats:
            yL, yR, gst = _stretch_group_v3(Lg, Rg, T, g, profile=profile,
                                           return_stats=True)
            gst["weight_sum"] = float(np.sum(w))
            gst["weight_max"] = float(np.max(w)) if w.size else 0.0
            stats["groups"].append(gst)
        else:
            yL, yR = _stretch_group_v3(Lg, Rg, T, g, profile=profile)
        y[:, 0] += yL
        y[:, 1] += yR
    for ch in range(2, nc):
        y[:, ch] = v1.stretch_band_v1(
            x[:, ch], T, dither_seed=v1.V1_DITHER_SEED + ch, profile=profile)
    if return_stats:
        return y, stats
    return y


def _make_joint(profile, theta, smoothing, low_energy_rel):
    def _joint(x, fs, target_frames, lo_hz, hi_hz):
        return stretch_band_v3_joint(
            x, fs, target_frames, lo_hz, hi_hz, theta=theta,
            smoothing=smoothing, low_energy_rel=low_energy_rel, profile=profile)
    return _joint


@contextmanager
def _v3_core(profile="meticulous", theta=None, smoothing=None, low_energy_rel=None):
    """借用 v1._v1_core 的目标表/profile 切换，再把单带核心临时换成 V3；退出完整恢复。"""
    profile = normalize_profile(profile)
    with v1._v1_core(profile):
        orig_joint = v19.stretch_band_v19_joint
        v19.stretch_band_v19_joint = _make_joint(
            profile, theta, smoothing, low_energy_rel)
        try:
            yield
        finally:
            v19.stretch_band_v19_joint = orig_joint


def stretch_signal_v3_components(data, fs, target_frames, verbose=False,
                                  workers=None, profile="meticulous", theta=None,
                                  smoothing=None, low_energy_rel=None):
    """V3 核心：临时替换 V19 的单带核心为 V3，其余完全复用 V20 管线。"""
    profile = normalize_profile(profile)
    if workers is None:
        workers = V3_WORKERS
    v1._profile_settings(profile)  # 校验 profile
    with _v3_core(profile, theta=theta, smoothing=smoothing,
                  low_energy_rel=low_energy_rel):
        return v20.stretch_signal_v20_components(
            data, fs, target_frames, verbose=verbose, workers=int(workers),
            profile=profile, shared_zone_acc=True)


def process_wav(input_path, output_path, ratio=1.2, pitch_semitones=0.0,
                verbose=True, output_format="flac", profile="meticulous",
                theta=None, smoothing=None, low_energy_rel=None):
    """整文件入口：核心换 V3，V20 外层/保存/低通支路不变。"""
    profile = normalize_profile(profile)
    effective = v1._profile_settings(profile)
    th, sm, le = _resolve_params(theta, smoothing, low_energy_rel)
    with _v3_core(profile, theta=th, smoothing=sm, low_energy_rel=le):
        info = v20.process_wav(
            input_path, output_path, ratio=ratio, pitch_semitones=pitch_semitones,
            verbose=verbose, output_format=output_format, profile=profile,
            shared_zone_acc=True, stream_output=True)
    info = dict(info)
    info["version"] = "V3"
    info["algorithm_label"] = "V3"
    info["device"] = "cpu_v3"
    info["event_core"] = "v3"
    info["stereo_linked"] = True
    info["stereo_link_mode"] = "right_follows_left_cumulative_error"
    info["inserted_cycle_scaled"] = False
    info["post_delete_neighbor_resampled"] = False
    info["event_threshold"] = "half_current_natural_period_relative_left_error"
    info["trigger_rule"] = "v3_relative_half_period"
    info["profile"] = profile
    info["core_admission_ratio"] = effective["core_admission_ratio"]
    info["anchor_mode"] = "all_rising_and_falling_zero_crossings"
    info["dither_mode"] = effective["dither_mode"]
    info["dither_seed"] = v1.V1_DITHER_SEED
    info["dither_amplitude_frames"] = effective["dither_amplitude_frames"]
    info["dither_per_channel_seed"] = (
        "base_seed + phase_group_index (left groups only)"
        if effective["dither_mode"] != "off" else None)
    info["v3_theta"] = th
    info["v3_smoothing"] = sm
    info["v3_low_energy_rel"] = le
    return info
