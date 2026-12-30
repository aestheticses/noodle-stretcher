"""V2-frac 标准线路：n+k/16 自然周期 + 带限分数延迟读取。

在 V2（每频带只有左声道提案、右声道共享同一份源时间映射）的基础上：
1. 左声道零交叉位置做**亚样本插值**（符号变化邻域线性插值到零），得到浮点
   零交叉 z_i；再量化到 1/16 原采样网格，自然周期 p_i = z_{i+2} - z_i
   正好是 n + k/16（例如 13.5 个原采样，不是取整后的 13/14）。
2. 插入事件判据/计数/累计误差用浮点：err = T*a/N - (a + extra) + dither，
   `while 2*err > p: 插入 1 份`；每份长度 p（1/16 网格，不取整）。累计误差仍是
   V1 的半周期规则；静音平台仍按 V1 用整数补零（gap_zero_insert）。
3. **T < N 的浮点 delete 路径**（与 V1 delete 语义一致改成浮点）：逐锚点
   `err = T*a/N - (a - removed) + dither`；half_period 下 `2*err < -p` 就跳过
   当前整周期并 `i += 2` 避免重叠；长静音平台只从平台末尾删除整数个零样本
   （`round` = floor(x+0.5)，同 V1 的 `(-err + N/2)//N`）。removed 是浮点累计，
   周期不取整；`gap_delete_start/gap_delete_len` 为整数（同 V1）。
4. 组装不用整数切片复制：先按同一份源时间映射构造浮点源坐标 q[n]，再用
   windowed-sinc（Kaiser 窗）多相表做带限分数延迟读取，L/R 用同一份 q。
   线性插值、直接取整都没有用于组装。
5. 接缝简化：**默认在每个副本结束（insert）或每次删除接缝开始（delete）后的
   F=round(p/4) 帧做互补升余弦同窗淡化**（`V2_FRAC_FADE=1`），但**没有做 V2 的
   值/斜率闭合检查**（不判断是否闭合，所有接缝都淡）。delete 的淡化是：
   输出的实际读书 q 与新流 `q`（w_in 0→1）混合，前段“若没删”的延续为
   `q - 被删长度`；insert 则是 `q + p` 与 `q` 的混合。环境变量
   `V2_FRAC_FADE=0` 可关闭。`F<2` / 后续自然段不足 / 越过源末尾时不淡化。
   它保留 V2-frac 默认始终淡化的行为（未实现 V2 的闭合检查）。
6. 复用 V20 分带/cleanup/固定增益/RMS/后 EQ/保存流程（通过替换 v19 单带入口）。
   V1/V2/V2-frac 的六档目标率均已改为随输入 fs 联动、veryslow（旧名 standard / meticulous）
   准入0.16。
   info 标注算法参数与未实现项。

未做/限制：
- 未做 V2 的接缝闭合检查；未调参；默认无时间误差抖动（跟随 v1 默认 off）。
- 左声道整段静音而右声道有声时仍回退原 V2 的 V1 逐声道 fallback；T==N 原样复制。
- 相位表阶段数/抽头数/β 可用环境变量或参数覆盖：V2_FRAC_TAPS（默认32）、
  V2_FRAC_PHASES（默认16，与 1/16 样本周期网格对应）、
  V2_FRAC_KAISER_BETA（默认8.6）。
- fast 档为独立产品参数：44 带、准入 0.20、1/4 样本网格（2 位小数/4 相位）、
  16 tap（重新标定 β）、整数 q4 坐标（q4>>2 与 q4&3）、fast 专属 fade 与
  cleanup。veryslow 档的以上默认全部不变。
- ultrafast 档为独立试验档（仅 v2frac）：32 条活动带（U32 表）、准入 0.24、七区
  （新增 2/3×fs 大区）、输入解码即转 FP16 且后续音频缓冲保持 FP16（FFT/乘加内部用
  f32/complex64 计算，结果回 f16）；cleanup 仍为 4 阶，其余继承 fast。逐带增益用
  动态校准，后 EQ 沿用 fast 表。veryslow/fast 的参数与 dtype 行为全部保持不变
  （standard / meticulous 是 veryslow 的旧名别名，仍可使用）。
- 需要整数输出长度 T：natural_len 是浮点，超出部分按 T 截断、不足部分补零。
"""
from __future__ import annotations

from contextlib import contextmanager
import functools
import math
import os
import threading
import time

import numpy as np

from . import chunk_trace, v1, v2, v19, v20
from .profiles import normalize_profile


V2_FRAC_TAPS = int(os.environ.get("V2_FRAC_TAPS", "32"))
V2_FRAC_PHASES = int(os.environ.get("V2_FRAC_PHASES", "16"))
V2_FRAC_KAISER_BETA = float(os.environ.get("V2_FRAC_KAISER_BETA", "8.6"))
V2_FRAC_FADE = os.environ.get("V2_FRAC_FADE", "1") == "1"
# 自然周期与零交叉位置量化到 1/16 个原采样点：p = n + k/16。
# 相位表默认只需 16 个相位；这不是四舍五入到整数周期。
V2_FRAC_PERIOD_DENOM = 16
# V1 的 planner 优化移植：按小块把 numpy 数组转成 Python list，避免每条
# 线程同时持有整带数百万个 Python 标量；base 项在块内预先算好，循环里
# 不再重复做 T_over_N*a - a。
V2_FRAC_PLAN_CHUNK = 4096

# ---- V2-frac fast：独立产品参数（不改 V1/V2/V3 旧 fast 的 0.16 准入） ----
# 44 活动带沿用 v20.V20_FAST_BAND_EDGES；准入只在本模块 fast 档生效。
V2_FRAC_FAST_ADMISSION_RATIO = 0.20
V2_FRAC_FAST_TAPS = int(os.environ.get("V2_FRAC_FAST_TAPS", "16"))
V2_FRAC_FAST_PHASES = 4
# 16-tap 最优区间比 32-tap 的 8.6 低很多；按 0.02–0.40fs 加权通带 RMS 取 5.50
# （见 _work/v2frac_fast_20261228/params/README.md）。
V2_FRAC_FAST_BETA = float(os.environ.get("V2_FRAC_FAST_BETA", "5.5"))
# 自然周期/零交叉量化到 1/4 个原采样：2 位小数、4 相位。
V2_FRAC_FAST_PERIOD_DENOM = 4
# ultrafast：32 带 U32 表、准入 0.24、新增 2/3×fs 大区、输入及后续音频存储 FP16。
V2_FRAC_ULTRA_ADMISSION_RATIO = 0.24
# fast 默认关闭副本/删除接缝 fade；可用环境变量做 A/B（1=开）。
V2_FRAC_FAST_FADE = os.environ.get("V2_FRAC_FAST_FADE", "0") == "1"
V2_FRAC_FAST_FADE_DIVISOR = int(
    os.environ.get("V2_FRAC_FAST_FADE_DIVISOR", "4"))
# fast cleanup 阶数由 v20.V20_FAST_CLEANUP_ORDER 管理（默认4=原式；
# 2=简化，环境变量 V2_FRAC_FAST_CLEANUP_ORDER 可覆盖）。


def _frac_params(profile=None):
    """返回当前档位的 V2-frac 参数；None 等同于 veryslow 当前默认。"""
    profile = normalize_profile(profile)
    if profile in (None, "veryslow"):
        return {
            "profile": "veryslow",
            "taps": int(V2_FRAC_TAPS),
            "phases": int(V2_FRAC_PHASES),
            "beta": float(V2_FRAC_KAISER_BETA),
            "period_denom": int(V2_FRAC_PERIOD_DENOM),
            "fade": bool(V2_FRAC_FADE),
            "fade_divisor": 4,
            "q4": False,
        }
    if profile in ("fast", "ultrafast"):
        return {
            "profile": profile,
            "taps": int(V2_FRAC_FAST_TAPS),
            "phases": int(V2_FRAC_FAST_PHASES),
            "beta": float(V2_FRAC_FAST_BETA),
            "period_denom": int(V2_FRAC_FAST_PERIOD_DENOM),
            "fade": bool(V2_FRAC_FAST_FADE),
            "fade_divisor": int(V2_FRAC_FAST_FADE_DIVISOR),
            "q4": True,
        }
    raise ValueError("unknown V2-frac profile: %r" % (profile,))


# ---------------------------------------------------------------------------
# 统计（模块级，加锁；不影响音频）
# ---------------------------------------------------------------------------
_STAT_KEYS = (
    "bands_total",
    "bands_frac_insert",
    "bands_frac_delete",
    "bands_fallback_v2",
    "bands_fallback_endpoint",
    "bands_identity",
    "bands_all_zero",
    "anchors_total",
    "insert_events",
    "inserted_cycles",
    "inserted_frames",
    "gap_zero_frames",
    "delete_events",
    "deleted_cycles",
    "deleted_frames",
    "gap_deleted_frames",
    "fades_applied",
    "fade_frames",
    "fades_skipped",
    "max_period",
)
_STATS_LOCK = threading.RLock()
_STATS = {k: 0 for k in _STAT_KEYS}
_COLLECT_DEPTH = 0


def _new_stats():
    return {k: 0 for k in _STAT_KEYS}


def reset_stats():
    with _STATS_LOCK:
        _STATS.clear()
        _STATS.update(_new_stats())


def get_stats():
    with _STATS_LOCK:
        return dict(_STATS)


def _add_stats(**kw):
    with _STATS_LOCK:
        for k, v in kw.items():
            _STATS[k] += v


@contextmanager
def _collect_stats():
    global _COLLECT_DEPTH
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


# ---------------------------------------------------------------------------
# 分数延迟：Kaiser-windowed sinc 多相表
# ---------------------------------------------------------------------------
@functools.lru_cache(maxsize=16)
def _phase_table(taps, phases, beta):
    """返回 (phases+1, taps) 的归一化相位权重表。

    第 p 行对应 frac=p/phases；抽头偏移 k=-half+1..half。
    权重 = sinc(k-frac) * Kaiser(k-frac; beta, half)，每行归一化到和为 1。
    frac=0 行是精确的 delta（sinc 整数点）。
    """
    taps = int(taps)
    phases = int(phases)
    if taps < 4 or taps % 2 != 0:
        raise ValueError("taps must be an even integer >= 4")
    if phases < 4:
        raise ValueError("phases must be >= 4")
    half = taps // 2
    p = np.arange(phases + 1, dtype=np.float64) / float(phases)
    k = np.arange(-half + 1, half + 1, dtype=np.float64)
    t = k[None, :] - p[:, None]
    win = np.i0(beta * np.sqrt(np.maximum(0.0, 1.0 - (t / float(half)) ** 2))) / np.i0(beta)
    tab = np.sinc(t) * win
    tab /= tab.sum(axis=1, keepdims=True)
    # FP16 试听实验：相位权重表以 float16 存储/供查表（计算时被提升为 f32）。
    return np.ascontiguousarray(tab.astype(np.float16))


def _interpolate_fractional_channels(channels, q, taps=None, phases=None,
                                     beta=None, chunk=1 << 18):
    """对 1–2 个声道共用同一套相位索引/权重做带限分数延迟读取。

    L/R 使用同一个 q（同一份源时间映射），因此可以只算一次 ib/p0/tp 和
    32 个权重，再分别乘到每个声道的 xpad 上。q 实际几乎总落在 16 相位
    网格上（tp==0）；这种 chunk 走单表权重快路径；只要有一个 tp!=0 就
    回退原来的双表线性混合，保持一般 q 的语义不变。
    """
    if taps is None:
        taps = V2_FRAC_TAPS
    if phases is None:
        phases = V2_FRAC_PHASES
    if beta is None:
        beta = V2_FRAC_KAISER_BETA
    xs = [np.asarray(ch, dtype=np.float16) for ch in channels]
    if not xs:
        raise ValueError("at least one channel is required")
    if any(x.ndim != 1 for x in xs):
        raise ValueError("_interpolate_fractional_channels expects 1-D channels")
    n = int(xs[0].size)
    if any(int(x.size) != n for x in xs):
        raise ValueError("channels must have the same length")
    nc = len(xs)
    q = np.asarray(q, dtype=np.float32)
    qs = q.reshape(-1)
    m = int(qs.size)
    tab = _phase_table(int(taps), int(phases), float(beta))
    taps = int(taps)
    half = taps // 2
    pad_left = half - 1
    pad_right = half
    xpads = []
    for x in xs:
        xpad = np.empty(n + pad_left + pad_right, dtype=np.float16)
        xpad[:pad_left] = np.float16(0.0)
        xpad[pad_left:pad_left + n] = x
        xpad[pad_left + n:] = np.float16(0.0)
        xpads.append(xpad)
    outs = [np.zeros(m, dtype=np.float16) for _ in range(nc)]
    valid = np.isfinite(qs) & (qs >= 0.0) & (qs <= float(n - 1))
    if not np.any(valid):
        return [o.reshape(q.shape) for o in outs]
    qv = np.where(valid, qs, np.float32(0.0)).astype(np.float32, copy=False)
    # 相位表原本是 f16；这里转换一次成 f32，与原来 f16→f32 的运算等价
    # （f16 到 f32 无损），同时省掉 32 个 tap 上反复的 dtype 提升。
    tab32 = np.ascontiguousarray(tab.astype(np.float32))
    offs = [int(v) for v in range(-half + 1, half + 1)]
    CH = int(chunk)
    for c0 in range(0, m, CH):
        c1 = min(m, c0 + CH)
        qch = qv[c0:c1]
        vch = valid[c0:c1]
        ib = np.floor(qch).astype(np.int64)
        ib = np.clip(ib, 0, n - 1)
        pf = (qch - ib.astype(np.float32)) * np.float32(phases)
        p0 = np.floor(pf).astype(np.int64)
        np.clip(p0, 0, phases - 1, out=p0)
        tp = (pf - p0.astype(np.float32)).astype(np.float32, copy=False)
        base = ib + pad_left
        zero_tp = not np.any(tp)
        if nc == 1:
            acc = np.zeros(c1 - c0, dtype=np.float32)
            xp0 = xpads[0]
            if zero_tp:
                for j, off in enumerate(offs):
                    acc += tab32[p0, j] * xp0[base + off]
            else:
                omt = np.float32(1.0) - tp
                for j, off in enumerate(offs):
                    w = tab32[p0, j] * omt + tab32[p0 + 1, j] * tp
                    acc += w * xp0[base + off]
            acc[~vch] = np.float32(0.0)
            outs[0][c0:c1] = acc
        elif nc == 2:
            acc0 = np.zeros(c1 - c0, dtype=np.float32)
            acc1 = np.zeros(c1 - c0, dtype=np.float32)
            xp0 = xpads[0]
            xp1 = xpads[1]
            if zero_tp:
                for j, off in enumerate(offs):
                    w = tab32[p0, j]
                    idx = base + off
                    acc0 += w * xp0[idx]
                    acc1 += w * xp1[idx]
            else:
                omt = np.float32(1.0) - tp
                for j, off in enumerate(offs):
                    w = tab32[p0, j] * omt + tab32[p0 + 1, j] * tp
                    idx = base + off
                    acc0 += w * xp0[idx]
                    acc1 += w * xp1[idx]
            acc0[~vch] = np.float32(0.0)
            acc1[~vch] = np.float32(0.0)
            outs[0][c0:c1] = acc0
            outs[1][c0:c1] = acc1
        else:
            accs = [np.zeros(c1 - c0, dtype=np.float32) for _ in range(nc)]
            if zero_tp:
                for j, off in enumerate(offs):
                    w = tab32[p0, j]
                    idx = base + off
                    for ci in range(nc):
                        accs[ci] += w * xpads[ci][idx]
            else:
                omt = np.float32(1.0) - tp
                for j, off in enumerate(offs):
                    w = tab32[p0, j] * omt + tab32[p0 + 1, j] * tp
                    idx = base + off
                    for ci in range(nc):
                        accs[ci] += w * xpads[ci][idx]
            for ci in range(nc):
                accs[ci][~vch] = np.float32(0.0)
                outs[ci][c0:c1] = accs[ci]
    return [o.reshape(q.shape) for o in outs]


def interpolate_fractional(x, q, taps=None, phases=None, beta=None,
                           chunk=1 << 18):
    """带限分数延迟读取：在浮点源坐标 q[n] 处求 x 的值。

    x: 1-D。q: 任意形状 float（非法/NaN/越界位置返回 0）。
    taps 默认 V2_FRAC_TAPS（32），phases 默认 V2_FRAC_PHASES（16，对齐
    1/16 样本周期网格；也可显式传更大值），
    beta 默认 V2_FRAC_KAISER_BETA（8.6）。边界外按 0 处理（零填充）。
    """
    return _interpolate_fractional_channels(
        [x], q, taps=taps, phases=phases, beta=beta, chunk=chunk)[0]


def _interpolate_fractional_channels_q4(channels, q4, taps=None,
                                        phases=4, beta=None, chunk=1 << 18):
    """fast 专用：q4 为 1/4 样本整数源坐标，右移取整数样本、按位与取相位。

    q4 < 0 或超过 (N-1)*4 的位置输出 0；内部只支持 4 相位（2 位小数）。
    与通用浮点路径在同一个 1/4 网格上的结果逐位一致（同一相位表、
    同一 f32 累加顺序）。
    """
    if phases is None:
        phases = 4
    phases = int(phases)
    if phases != 4:
        raise ValueError("q4 interpolation requires phases == 4")
    if taps is None:
        taps = V2_FRAC_TAPS
    if beta is None:
        beta = V2_FRAC_KAISER_BETA
    xs = [np.asarray(ch, dtype=np.float16) for ch in channels]
    if not xs:
        raise ValueError("at least one channel is required")
    if any(x.ndim != 1 for x in xs):
        raise ValueError("_interpolate_fractional_channels_q4 expects 1-D channels")
    n = int(xs[0].size)
    if any(int(x.size) != n for x in xs):
        raise ValueError("channels must have the same length")
    nc = len(xs)
    q4 = np.asarray(q4)
    if not np.issubdtype(q4.dtype, np.integer):
        raise ValueError("q4 must be an integer array")
    qs = q4.reshape(-1)
    m = int(qs.size)
    tab = _phase_table(int(taps), 4, float(beta))
    taps = int(taps)
    half = taps // 2
    pad_left = half - 1
    pad_right = half
    xpads = []
    for x in xs:
        xpad = np.empty(n + pad_left + pad_right, dtype=np.float16)
        xpad[:pad_left] = np.float16(0.0)
        xpad[pad_left:pad_left + n] = x
        xpad[pad_left + n:] = np.float16(0.0)
        xpads.append(xpad)
    outs = [np.zeros(m, dtype=np.float16) for _ in range(nc)]
    max_q4 = 4 * (n - 1)
    valid = (qs >= 0) & (qs <= max_q4)
    if not np.any(valid):
        return [o.reshape(q4.shape) for o in outs]
    q4v = np.where(valid, qs, np.zeros((), dtype=qs.dtype))
    tab32 = np.ascontiguousarray(tab.astype(np.float32))
    offs = [int(v) for v in range(-half + 1, half + 1)]
    CH = int(chunk)
    for c0 in range(0, m, CH):
        c1 = min(m, c0 + CH)
        qch = q4v[c0:c1]
        vch = valid[c0:c1]
        ib = qch >> 2
        p0 = qch & 3
        base = ib + pad_left
        if nc == 1:
            acc = np.zeros(c1 - c0, dtype=np.float32)
            xp0 = xpads[0]
            for j, off in enumerate(offs):
                acc += tab32[p0, j] * xp0[base + off]
            acc[~vch] = np.float32(0.0)
            outs[0][c0:c1] = acc
        elif nc == 2:
            acc0 = np.zeros(c1 - c0, dtype=np.float32)
            acc1 = np.zeros(c1 - c0, dtype=np.float32)
            xp0 = xpads[0]
            xp1 = xpads[1]
            for j, off in enumerate(offs):
                w = tab32[p0, j]
                idx = base + off
                acc0 += w * xp0[idx]
                acc1 += w * xp1[idx]
            acc0[~vch] = np.float32(0.0)
            acc1[~vch] = np.float32(0.0)
            outs[0][c0:c1] = acc0
            outs[1][c0:c1] = acc1
        else:
            accs = [np.zeros(c1 - c0, dtype=np.float32) for _ in range(nc)]
            for j, off in enumerate(offs):
                w = tab32[p0, j]
                idx = base + off
                for ci in range(nc):
                    accs[ci] += w * xpads[ci][idx]
            for ci in range(nc):
                accs[ci][~vch] = np.float32(0.0)
                outs[ci][c0:c1] = accs[ci]
    return [o.reshape(q4.shape) for o in outs]


# ---------------------------------------------------------------------------
# 浮点零交叉 / 浮点周期 / 浮点 insert 计划
# ---------------------------------------------------------------------------
def fractional_zero_crossings(x, scale=None):
    """与 v18.zero_crossings 同样的非零样本/符号变化筛选，位置做线性亚样本插值。

    返回 (z, up, near)：z 是浮点零交叉位置（相邻异号非零样本之间线性插值到零）。
    """
    x = np.asarray(x, dtype=np.float64)
    if x.size == 0:
        return np.empty(0), np.empty(0, dtype=bool), np.empty(0, dtype=bool)
    if scale is None:
        scale = float(np.max(np.abs(x)))
    if scale == 0.0:
        return np.empty(0), np.empty(0, dtype=bool), np.empty(0, dtype=bool)
    nz = np.flatnonzero(np.abs(x) > scale * 1e-12)
    if nz.size < 2:
        return np.empty(0), np.empty(0, dtype=bool), np.empty(0, dtype=bool)
    pos = x[nz] > 0.0
    ch = np.flatnonzero(pos[1:] != pos[:-1])
    if ch.size == 0:
        return np.empty(0), np.empty(0, dtype=bool), np.empty(0, dtype=bool)
    i0 = nz[ch]
    i1 = nz[ch + 1]
    x0 = x[i0]
    x1 = x[i1]
    frac = x0 / (x0 - x1)  # 异号：分母非零，frac∈(0,1)
    z = i0.astype(np.float64) + frac * (i1 - i0).astype(np.float64)
    up = pos[ch + 1].copy()
    return z, up, (i1 - i0) > 1


def plan_events_frac_v2(x, target_frames, dither_seed=None, profile=None,
                        quiet_mask=None, period_denom=None,
                        insert_accel=None, delete_accel=None):
    """V2-frac：左声道浮点零交叉/浮点周期/浮点累计误差的 insert/delete 计划。

    T==N identity；T>N insert（counts + gap_zero_insert）；T<N delete
    （skip + gap_delete_start/len，removed 为浮点周期之和）。
    静音平台处理沿用 V1：长 quiet 平台切活动岛，平台处补/删整数个零样本。
    返回 dict；kind ∈ {identity, silence_all, fallback_endpoint, insert, delete}。
    ``insert_accel`` / ``delete_accel`` 是可选的原生循环回调（GPU 路径
    使用）；None 时完全走本函数的纯 Python 参考循环，CPU 默认行为不变。
    """
    x = np.asarray(x, dtype=np.float64)
    if x.ndim != 1:
        raise ValueError("plan_events_frac_v2 expects 1-D signal")
    N = int(x.size)
    T = int(target_frames)
    if N < 1 or T < 1:
        raise ValueError("x and target_frames must be non-empty")
    rule = v1.V1_TRIGGER_RULE
    seed = v1.V1_DITHER_SEED if dither_seed is None else int(dither_seed)
    if profile is None:
        dither_mode = v1.V1_DITHER_MODE
        dither_amplitude = v1.V1_DITHER_AMPLITUDE
    elif profile == "ultrafast":
        dither_mode = v1.V1_FAST_DITHER_MODE
        dither_amplitude = v1.V1_FAST_DITHER_AMPLITUDE
    else:
        cfg = v1._profile_settings(profile)
        dither_mode = cfg["dither_mode"]
        dither_amplitude = cfg["dither_amplitude_frames"]
    denom = (V2_FRAC_PERIOD_DENOM if period_denom is None
             else int(period_denom))
    if denom < 1:
        raise ValueError("period_denom must be >= 1")
    plan = {
        "N": N, "T": T, "ratio": T / float(N),
        "trigger_rule": rule, "dither_mode": dither_mode, "dither_seed": seed,
        "dither_amplitude_frames": dither_amplitude,
        "period_denom": denom,
        "zero_crossing": "linear_subsample_interp",
        "periods_are_float": True,
        "silence_gap_count": 0,
    }
    if T == N:
        plan.update(kind="identity", natural_len=float(N))
        return plan
    scale = float(np.max(np.abs(x)))
    if scale == 0.0:
        plan.update(kind="silence_all", natural_len=float(N))
        return plan
    quiet = np.abs(x) <= scale * v1.V1_SILENCE_REL
    if quiet_mask is not None:
        quiet = np.asarray(quiet_mask, dtype=bool)
        if quiet.ndim != 1 or quiet.size != N:
            raise ValueError("quiet_mask must be a 1-D bool array matching x")
    x_clean = np.where(quiet, 0.0, x)
    z, upfull, near1 = fractional_zero_crossings(x_clean, scale)
    # 把零交叉位置量化到周期网格（标准 1/16，fast 1/4），这样 z[i+2]-z[i]
    # 与之后的 q[n] 都严格是该网格的倍数。
    z = np.round(z * denom) / denom
    if z.size < 4:
        plan.update(kind="fallback_endpoint", natural_len=float(N))
        return plan
    all_periods = z[2:] - z[:-2]
    typical_period = float(np.median(all_periods))
    gap_min = max(4, int(math.ceil(typical_period)))
    gap_starts, gap_ends = v1._quiet_runs_at_least(quiet, gap_min)
    ng = int(gap_starts.size)
    plan["silence_gap_count"] = ng
    plan["typical_period"] = typical_period
    plan["silence_gap_min_samples"] = int(gap_min)
    plan["near_gap_zero_crossings"] = int(np.count_nonzero(near1))
    if ng:
        a_list, e_list, r_list = [], [], []
        regions = []
        pos = 0
        for gs, ge in zip(gap_starts.tolist(), gap_ends.tolist()):
            if gs > pos:
                regions.append((pos, gs))
            pos = ge
        if pos < N:
            regions.append((pos, N))
        for rs, re_ in regions:
            if re_ - rs < 2:
                continue
            seg = x_clean[rs:re_]
            sc = float(np.max(np.abs(seg))) if seg.size else 0.0
            if sc == 0.0:
                continue
            zl, upl, _ = fractional_zero_crossings(seg, sc)
            zl = np.round(zl * denom) / denom
            if zl.size < 4:
                continue
            al = rs + zl[:-2]
            el = rs + zl[2:]
            a_list.append(al)
            e_list.append(el)
            r_list.append(upl[:-2])
        if not a_list:
            plan.update(kind="fallback_endpoint", natural_len=float(N))
            return plan
        anchors = np.concatenate(a_list).astype(np.float64)
        ends = np.concatenate(e_list).astype(np.float64)
        rising = np.concatenate(r_list)
    else:
        anchors = z[:-2].astype(np.float64)
        ends = z[2:].astype(np.float64)
        rising = upfull[:-2].copy()
    periods = (ends - anchors).astype(np.float64)
    m = int(anchors.size)
    plan["rising_anchor"] = rising
    if dither_mode == "uniform" and dither_amplitude != 0.0:
        rng = np.random.Generator(np.random.PCG64(int(seed)))
        dither = rng.uniform(-abs(dither_amplitude), abs(dither_amplitude), size=m)
    else:
        dither = np.zeros(m, dtype=np.float64)
    plan["dither_frames"] = dither

    gs_py = gap_starts.tolist()
    ge_py = gap_ends.tolist()
    T_over_N = T / float(N)
    td_over_N = (T - N) / float(N)
    has_dither = (dither_mode == "uniform" and dither_amplitude != 0.0)
    if T > N:
        if insert_accel is not None:
            # 等价于下面的 Python 循环；counts/gap_zero/inserted 由已验证
            # 的原生内核计算，失败时抛错而不是静默改走另一套结果。
            gap_starts_i = np.asarray(gap_starts, dtype=np.int64)
            gap_ends_i = np.asarray(gap_ends, dtype=np.int64)
            counts, gap_zero, inserted = insert_accel(
                N=N, T=T, anchors=anchors, periods=periods, dither=dither,
                gap_starts=gap_starts_i, gap_ends=gap_ends_i,
                rule_zero_sign=(rule == "zero_sign"),
                has_dither=has_dither)
            counts = np.asarray(counts, dtype=np.int32, order="C")
            gap_zero = np.asarray(gap_zero, dtype=np.int64, order="C")
            raw_zero = int(gap_zero.sum())
            plan.update(
                kind="insert", anchors=anchors, ends=ends, periods=periods,
                counts=counts, inserted=float(inserted),
                gap_zero_insert=gap_zero,
                gap_starts=gap_starts_i, gap_ends=gap_ends_i,
                raw_zero_inserted=raw_zero,
                natural_len=float(N + inserted + raw_zero),
            )
            return plan
        gap_zero = np.zeros(ng, dtype=np.int64)
        counts_py = []
        extra = 0.0          # 已插入的额外输出帧数（浮点：副本 p 之和 + 整数补零）
        inserted = 0.0       # 仅副本 p 之和
        gi = 0
        for start in range(0, m, V2_FRAC_PLAN_CHUNK):
            stop = min(start + V2_FRAC_PLAN_CHUNK, m)
            a_chunk = anchors[start:stop].tolist()
            # 与原来的 T_over_N * a - a 逐步同式；先向量化算出基项，
            # 内层循环只做 base - extra + d。
            base_chunk = (T_over_N * anchors[start:stop]
                          - anchors[start:stop]).tolist()
            p_chunk = periods[start:stop].tolist()
            d_chunk = dither[start:stop].tolist()
            for a, base, p, d in zip(a_chunk, base_chunk, p_chunk, d_chunk):
                while gi < ng and gs_py[gi] < a:
                    e_gap = ge_py[gi]
                    err_end = td_over_N * e_gap - extra
                    if err_end > 0.0:
                        zc = int(math.ceil(err_end))
                        gap_zero[gi] = zc
                        extra += float(zc)
                    gi += 1
                err = base - extra + d
                k = 0
                if rule == "zero_sign":
                    while err > 0.0:
                        k += 1
                        extra += p
                        inserted += p
                        err -= p
                else:
                    while 2.0 * err > p:
                        k += 1
                        extra += p
                        inserted += p
                        err -= p
                counts_py.append(k)
        while gi < ng:
            e_gap = ge_py[gi]
            err_end = td_over_N * e_gap - extra
            if err_end > 0.0:
                zc = int(math.ceil(err_end))
                gap_zero[gi] = zc
                extra += float(zc)
            gi += 1
        counts = np.asarray(counts_py, dtype=np.int32)
        raw_zero = int(gap_zero.sum())
        plan.update(
            kind="insert", anchors=anchors, ends=ends, periods=periods,
            counts=counts, inserted=float(inserted), gap_zero_insert=gap_zero,
            gap_starts=gap_starts.astype(np.int64),
            gap_ends=gap_ends.astype(np.int64),
            raw_zero_inserted=raw_zero,
            natural_len=float(N + inserted + raw_zero),
        )
        return plan

    # ---- T < N：浮点 delete（V1 delete 分支的浮点版） ----
    # 删除判据：err = (T-N)/N*a + removed_total + dither，其中 removed_total 是
    # 已删除周期帧数（浮点）与 gap 删零（整数）之和。half_period:
    # 2*err < -p 就跳过当前整周期；跳过下一锚点（i += 2）避免与当前周期重叠。
    # 长静音平台只从平台末尾删整数零样本，round 规则 floor(-err+0.5) 同 V1 的
    # (-err_end_num + N//2)//N；gap_delete_start/len 为整数。
    if delete_accel is not None:
        # 等价于下面的 Python 循环；skip/gap_delete/计数由原生内核计算。
        # removed 仍由本函数对 periods[skip] 做 np.sum，与参考逐位一致。
        gap_starts_i = np.asarray(gap_starts, dtype=np.int64)
        gap_ends_i = np.asarray(gap_ends, dtype=np.int64)
        (skip, gap_delete_start, gap_delete_len,
         skip_count, _removed_total) = delete_accel(
            N=N, T=T, anchors=anchors, periods=periods, dither=dither,
            gap_starts=gap_starts_i, gap_ends=gap_ends_i,
            rule_zero_sign=(rule == "zero_sign"))
        skip = np.asarray(skip, dtype=bool, order="C")
        gap_delete_start = np.asarray(
            gap_delete_start, dtype=np.int64, order="C")
        gap_delete_len = np.asarray(
            gap_delete_len, dtype=np.int64, order="C")
        removed = float(np.sum(periods[skip])) if np.any(skip) else 0.0
        raw_deleted = int(gap_delete_len.sum())
        plan.update(
            kind="delete", anchors=anchors, ends=ends, periods=periods,
            skip=skip, removed=removed, skip_count=int(skip_count),
            gap_delete_start=gap_delete_start,
            gap_delete_len=gap_delete_len,
            gap_starts=gap_starts_i, gap_ends=gap_ends_i,
            raw_deleted=raw_deleted,
            natural_len=float(N - removed - raw_deleted),
        )
        return plan
    gap_delete_start = np.full(ng, -1, dtype=np.int64)
    gap_delete_len = np.zeros(ng, dtype=np.int64)
    skip = np.zeros(m, dtype=bool)
    removed_total = 0.0    # 周期删除（浮点）+ gap 删零（整数）
    skip_count = 0
    i = 0
    gi = 0
    while i < m:
        stop = min(i + V2_FRAC_PLAN_CHUNK, m)
        a_chunk = anchors[i:stop].tolist()
        base_chunk = (td_over_N * anchors[i:stop]).tolist()
        p_chunk = periods[i:stop].tolist()
        d_chunk = dither[i:stop].tolist()
        j = 0
        nj = len(a_chunk)
        while j < nj:
            a = a_chunk[j]
            p = p_chunk[j]
            d = d_chunk[j]
            if ng:
                while gi < ng and gs_py[gi] < a:
                    e_gap = ge_py[gi]
                    err_end = td_over_N * e_gap + removed_total
                    if err_end < 0.0:
                        dlen = int(math.floor(-err_end + 0.5))
                        if dlen > 0:
                            dlen = min(ge_py[gi] - gs_py[gi], dlen)
                            if dlen > 0:
                                gap_delete_start[gi] = e_gap - dlen
                                gap_delete_len[gi] = dlen
                                removed_total += float(dlen)
                    gi += 1
            err = base_chunk[j] + removed_total + d
            skip_now = (err < 0.0) if rule == "zero_sign" else (2.0 * err < -p)
            if skip_now:
                skip[i + j] = True
                skip_count += 1
                removed_total += p
                j += 2
            else:
                j += 1
        i += j
    while gi < ng:
        e_gap = ge_py[gi]
        err_end = td_over_N * e_gap + removed_total
        if err_end < 0.0:
            dlen = int(math.floor(-err_end + 0.5))
            if dlen > 0:
                dlen = min(ge_py[gi] - gs_py[gi], dlen)
                if dlen > 0:
                    gap_delete_start[gi] = e_gap - dlen
                    gap_delete_len[gi] = dlen
                    removed_total += float(dlen)
        gi += 1
    removed = float(np.sum(periods[skip])) if np.any(skip) else 0.0
    raw_deleted = int(gap_delete_len.sum())
    plan.update(
        kind="delete", anchors=anchors, ends=ends, periods=periods,
        skip=skip, removed=removed, skip_count=int(skip_count),
        gap_delete_start=gap_delete_start, gap_delete_len=gap_delete_len,
        gap_starts=gap_starts.astype(np.int64),
        gap_ends=gap_ends.astype(np.int64),
        raw_deleted=raw_deleted,
        natural_len=float(N - removed - raw_deleted),
    )
    return plan


# ---------------------------------------------------------------------------
# 浮点源时间映射 q[n] + 可选副本接缝升余弦淡化
# ---------------------------------------------------------------------------
def _build_mapping(plan, fade_enabled=None):
    """把浮点 insert/delete 计划展开为 q[n]（NaN=补零）与淡化记录列表。

    返回 (q, fades)；fades 元素 (n0, F, delta, next_pos)：
    insert 时 delta=+p（前段延续=q+p）；delete 时 delta=-被删长度（延续=q-被删长度）。
    """
    if fade_enabled is None:
        fade_enabled = V2_FRAC_FADE
    if plan["kind"] == "delete":
        return _build_delete_mapping(plan, fade_enabled)
    N = int(plan["N"])
    T = int(plan["T"])
    anchors = plan["anchors"]
    periods = plan["periods"]
    counts = plan["counts"]
    gap_zero = plan["gap_zero_insert"]
    gap_starts = plan["gap_starts"]
    events = []
    for i in np.flatnonzero(counts).tolist():
        events.append((float(anchors[i]), 1, float(periods[i]),
                       int(counts[i])))
    for gi in np.flatnonzero(gap_zero).tolist():
        events.append((float(gap_starts[gi]), 0, 0.0, int(gap_zero[gi])))
    events.sort(key=lambda e: (e[0], e[1]))

    q = np.full(T, np.nan, dtype=np.float32)
    # One float32 index ramp per band instead of np.arange() per natural
    # segment / inserted cycle (events are dense: millions of tiny ranges
    # otherwise dominate the mapping step).
    n_all = np.arange(T, dtype=np.float32)
    out_pos = 0.0
    src_pos = 0.0
    fades = []
    ne = len(events)

    def _fill_nat(o0, s0, length):
        o1 = o0 + length
        n0 = int(math.ceil(o0))
        n1 = min(T, int(math.ceil(o1)))
        if n1 > n0:
            np.subtract(n_all[n0:n1], np.float32(o0 - s0),
                        out=q[n0:n1])
        return o1

    for idx, (pos, kind, p, count) in enumerate(events):
        if pos > src_pos:
            out_pos = _fill_nat(out_pos, src_pos, pos - src_pos)
        src_pos = pos
        if kind == 0:
            out_pos += float(count)  # 纯补零：q 保持 NaN
            continue
        next_pos = events[idx + 1][0] if idx + 1 < ne else float(N)
        for j in range(count):
            o0 = out_pos
            o1 = o0 + p
            n0 = int(math.ceil(o0))
            n1 = min(T, int(math.ceil(o1)))
            if n1 > n0:
                seg = q[n0:n1]
                np.subtract(n_all[n0:n1], np.float32(o0), out=seg)
                np.add(seg, np.float32(pos), out=seg)
            out_pos = o1
            if fade_enabled:
                F = max(1, int(round(p / 4.0)))
                if F >= 2:
                    fn = pos + p if j < count - 1 else next_pos
                    fades.append((n0, F, p, fn))
    if src_pos < N:
        out_pos = _fill_nat(out_pos, src_pos, float(N) - src_pos)
    return q, fades


def _build_delete_mapping(plan, fade_enabled):
    """浮点 delete 计划的源时间映射 q[n]：跳过被删区间（小数源时间连续读取）。

    删除区间 = skip 周期的 [anchor, end)（浮点）+ gap 末尾删零的
    [gap_delete_start, +len)（整数）。排序并合并重叠/相接的删除区间后，
    保留段 [prev,z) 在输出时间轴上紧接排布：n=ceil(o0)..ceil(o1)-1 读
    q[n]=prev+(n-o0)。被删段后第一个输出样本 n0=ceil(o0) 记录淡化
    (n0,F,-del_len,next_kept_end)：窗内用 q+delta=q-del_len（若没删的延续）
    与 q（实际恢复流）按互补升余弦混合；下一保留段边界 next_bound 截断。
    删除区间只来自小数组（period 数），不改变总帧数 T；q 末尾 NaN→补零。
    """
    N = int(plan["N"])
    T = int(plan["T"])
    anchors = plan["anchors"]
    ends = plan["ends"]
    skip = plan["skip"]
    spans = []
    if np.any(skip):
        spans.extend(zip(anchors[skip].tolist(), ends[skip].tolist()))
    gd = plan["gap_delete_len"] > 0
    if np.any(gd):
        gs = plan["gap_delete_start"][gd].tolist()
        gl = plan["gap_delete_len"][gd].tolist()
        for s0, ln in zip(gs, gl):
            spans.append((float(s0), float(s0 + ln)))
    spans.sort(key=lambda se: se[0])
    merged = []
    for z, e in spans:
        if e <= z:
            continue
        if merged and z <= merged[-1][1]:
            if e > merged[-1][1]:
                merged[-1] = (merged[-1][0], e)
        else:
            merged.append((float(z), float(e)))

    q = np.full(T, np.nan, dtype=np.float32)
    n_all = np.arange(T, dtype=np.float32)
    fades = []
    out_pos = 0.0
    src_pos = 0.0

    def _fill_kept(o0, s0, length):
        o1 = o0 + length
        n0 = int(math.ceil(o0))
        n1 = min(T, int(math.ceil(o1)))
        if n1 > n0:
            seg = q[n0:n1]
            np.subtract(n_all[n0:n1], np.float32(o0), out=seg)
            np.add(seg, np.float32(s0), out=seg)
        return o1

    for idx, (z, e) in enumerate(merged):
        if z > src_pos:
            out_pos = _fill_kept(out_pos, src_pos, z - src_pos)
        del_len = e - z
        if fade_enabled and e < N:
            F = max(1, int(round(del_len / 4.0)))
            if F >= 2:
                next_bound = (merged[idx + 1][0] if idx + 1 < len(merged)
                              else float(N))
                fades.append((int(math.ceil(out_pos)), F, -float(del_len),
                              float(next_bound)))
        src_pos = e
    if src_pos < N:
        out_pos = _fill_kept(out_pos, src_pos, float(N) - src_pos)
    return q, fades


def _build_mapping_q4_ref(plan, fade_enabled=None, fade_divisor=4):
    """fast 专用：把 insert/delete 计划展开为 1/4 样本整数坐标 q4。

    q4[n] = 4*q[n]；q4=-1 表示补零。整数边界、相位都在这个网格上，
    插值时只需要 q4>>2 与 q4&3。fades 为 (n0, F, delta_q4, next_pos_q4)。
    """
    if fade_enabled is None:
        fade_enabled = V2_FRAC_FADE
    if plan["kind"] == "delete":
        return _build_delete_mapping_q4(plan, fade_enabled, fade_divisor)
    N = int(plan["N"])
    T = int(plan["T"])
    anchors = np.asarray(plan["anchors"], dtype=np.float64)
    periods = np.asarray(plan["periods"], dtype=np.float64)
    counts = np.asarray(plan["counts"], dtype=np.int64)
    gap_zero = np.asarray(plan["gap_zero_insert"], dtype=np.int64)
    gap_starts = np.asarray(plan["gap_starts"], dtype=np.int64)
    anchors4 = np.rint(anchors * 4.0).astype(np.int64)
    periods4 = np.rint(periods * 4.0).astype(np.int64)
    if not np.allclose(anchors * 4.0, anchors4, atol=0.0):
        raise ValueError("fast q4 plan anchors are not on a 1/4-sample grid")
    if not np.allclose(periods * 4.0, periods4, atol=0.0):
        raise ValueError("fast q4 plan periods are not on a 1/4-sample grid")
    events = []
    for i in np.flatnonzero(counts).tolist():
        events.append((int(anchors4[i]), 1, int(periods4[i]),
                       int(counts[i])))
    for gi in np.flatnonzero(gap_zero).tolist():
        events.append((int(gap_starts[gi]) * 4, 0, 0, int(gap_zero[gi])))
    events.sort(key=lambda e: (e[0], e[1]))

    q4 = np.full(T, -1, dtype=np.int64)
    n4_all = np.arange(T, dtype=np.int64) * 4
    out_pos4 = 0
    src_pos4 = 0
    fades = []
    ne = len(events)
    N4 = N * 4

    def fill_linear(o0_4, offset4, length4):
        o1_4 = o0_4 + length4
        n0 = (o0_4 + 3) // 4
        n1 = min(T, (o1_4 + 3) // 4)
        if n1 > n0:
            np.add(n4_all[n0:n1], offset4, out=q4[n0:n1])
        return o1_4

    for idx, (pos4, kind, p4, count) in enumerate(events):
        if pos4 > src_pos4:
            out_pos4 = fill_linear(out_pos4, src_pos4 - out_pos4,
                                   pos4 - src_pos4)
        src_pos4 = pos4
        if kind == 0:
            out_pos4 += int(count) * 4
            continue
        next_pos4 = (events[idx + 1][0] if idx + 1 < ne else N4)
        for j in range(count):
            o0_4 = out_pos4
            o1_4 = fill_linear(o0_4, pos4 - o0_4, p4)
            if fade_enabled:
                F = max(1, int(round(p4 / (4.0 * int(fade_divisor)))))
                if F >= 2:
                    fn4 = (pos4 + p4 if j < count - 1 else next_pos4)
                    fades.append((int((o0_4 + 3) // 4), F, int(p4),
                                  int(fn4)))
            out_pos4 = o1_4
    if src_pos4 < N4:
        out_pos4 = fill_linear(out_pos4, src_pos4 - out_pos4,
                               N4 - src_pos4)
    return q4, fades


def _build_delete_mapping_q4(plan, fade_enabled, fade_divisor=4):
    """fast 专用 delete 计划的 q4 整数映射。"""
    N = int(plan["N"])
    T = int(plan["T"])
    anchors = np.asarray(plan["anchors"], dtype=np.float64)
    ends = np.asarray(plan["ends"], dtype=np.float64)
    skip = np.asarray(plan["skip"], dtype=bool)
    anchors4 = np.rint(anchors * 4.0).astype(np.int64)
    ends4 = np.rint(ends * 4.0).astype(np.int64)
    if not (np.allclose(anchors * 4.0, anchors4, atol=0.0)
            and np.allclose(ends * 4.0, ends4, atol=0.0)):
        raise ValueError("fast q4 delete plan is not on a 1/4-sample grid")
    spans = []
    if np.any(skip):
        spans.extend(zip(anchors4[skip].tolist(), ends4[skip].tolist()))
    gd = np.asarray(plan["gap_delete_len"]) > 0
    if np.any(gd):
        gs = (np.asarray(plan["gap_delete_start"])[gd] * 4).tolist()
        gl = (np.asarray(plan["gap_delete_len"])[gd] * 4).tolist()
        for s0, ln in zip(gs, gl):
            spans.append((int(s0), int(s0 + ln)))
    spans.sort(key=lambda se: se[0])
    merged = []
    for z, e in spans:
        if e <= z:
            continue
        if merged and z <= merged[-1][1]:
            if e > merged[-1][1]:
                merged[-1] = (merged[-1][0], e)
        else:
            merged.append((z, e))

    q4 = np.full(T, -1, dtype=np.int64)
    n4_all = np.arange(T, dtype=np.int64) * 4
    fades = []
    out_pos4 = 0
    src_pos4 = 0
    N4 = N * 4

    def fill_linear(o0_4, offset4, length4):
        o1_4 = o0_4 + length4
        n0 = (o0_4 + 3) // 4
        n1 = min(T, (o1_4 + 3) // 4)
        if n1 > n0:
            np.add(n4_all[n0:n1], offset4, out=q4[n0:n1])
        return o1_4

    for idx, (z4, e4) in enumerate(merged):
        if z4 > src_pos4:
            out_pos4 = fill_linear(out_pos4, src_pos4 - out_pos4,
                                   z4 - src_pos4)
        del_len4 = e4 - z4
        if fade_enabled and e4 < N4:
            F = max(1, int(round(del_len4 / (4.0 * int(fade_divisor)))))
            if F >= 2:
                next_bound4 = (merged[idx + 1][0] if idx + 1 < len(merged)
                               else N4)
                fades.append((int((out_pos4 + 3) // 4), F, -int(del_len4),
                              int(next_bound4)))
        src_pos4 = e4
    if src_pos4 < N4:
        out_pos4 = fill_linear(out_pos4, src_pos4 - out_pos4,
                               N4 - src_pos4)
    return q4, fades


@functools.lru_cache(maxsize=8)
def _q4_index_ramp(T, dtype_name="int64"):
    """4*n 只读缓存：同一个 T 的各频带共用，避免每个 worker 反复分配。"""
    a = (np.arange(int(T), dtype=np.int64) * 4).astype(dtype_name)
    a.flags.writeable = False
    return a


def _q4_dtype_for(N, T):
    """典型曲目用 int32 存 q4（每帧 4 字节，约为 int64 的一半内存）。"""
    if max(int(N), int(T)) * 4 <= np.iinfo(np.int32).max:
        return np.dtype(np.int32)
    return np.dtype(np.int64)


def _build_mapping_q4(plan, fade_enabled=None, fade_divisor=4):
    """fast 专用向量化 q4 映射（insert 走段表 + np.repeat，delete 走参考实现）。"""
    if fade_enabled is None:
        fade_enabled = V2_FRAC_FADE
    if plan["kind"] == "delete":
        return _build_delete_mapping_q4(plan, fade_enabled, fade_divisor)
    N = int(plan["N"])
    T = int(plan["T"])
    anchors = np.asarray(plan["anchors"], dtype=np.float64)
    periods = np.asarray(plan["periods"], dtype=np.float64)
    counts = np.asarray(plan["counts"], dtype=np.int64)
    gap_zero = np.asarray(plan["gap_zero_insert"], dtype=np.int64)
    gap_starts = np.asarray(plan["gap_starts"], dtype=np.int64)
    anchors4 = np.rint(anchors * 4.0).astype(np.int64)
    periods4 = np.rint(periods * 4.0).astype(np.int64)
    if not np.allclose(anchors * 4.0, anchors4, atol=0.0):
        raise ValueError("fast q4 plan anchors are not on a 1/4-sample grid")
    if not np.allclose(periods * 4.0, periods4, atol=0.0):
        raise ValueError("fast q4 plan periods are not on a 1/4-sample grid")
    events = []
    for i in np.flatnonzero(counts).tolist():
        events.append((int(anchors4[i]), 1, int(periods4[i]),
                       int(counts[i])))
    for gi in np.flatnonzero(gap_zero).tolist():
        events.append((int(gap_starts[gi]) * 4, 0, 0, int(gap_zero[gi])))
    events.sort(key=lambda e: (e[0], e[1]))
    seglens = []
    segoffs = []
    seggaps = []
    fades = []
    out_pos4 = 0
    src_pos4 = 0
    offset4 = 0
    N4 = N * 4
    ne = len(events)
    div = float(int(fade_divisor))
    qdtype = _q4_dtype_for(N, T)
    for idx, (pos4, kind, p4, count) in enumerate(events):
        if pos4 > src_pos4:
            n0 = (out_pos4 + 3) // 4
            out_pos4 += pos4 - src_pos4
            n1 = (out_pos4 + 3) // 4
            if n1 > n0:
                seglens.append(n1 - n0)
                segoffs.append(offset4)
                seggaps.append(False)
            src_pos4 = pos4
        if kind == 0:
            n0 = (out_pos4 + 3) // 4
            out_pos4 += int(count) * 4
            n1 = (out_pos4 + 3) // 4
            if n1 > n0:
                seglens.append(n1 - n0)
                segoffs.append(0)
                seggaps.append(True)
            offset4 = pos4 - out_pos4
            continue
        next_pos4 = events[idx + 1][0] if idx + 1 < ne else N4
        if fade_enabled:
            for j in range(count):
                o0_4 = out_pos4
                out_pos4 += p4
                n0 = (o0_4 + 3) // 4
                n1 = (out_pos4 + 3) // 4
                if n1 > n0:
                    seglens.append(n1 - n0)
                    segoffs.append(pos4 - o0_4)
                    seggaps.append(False)
                F = max(1, int(round(p4 / (4.0 * div))))
                if F >= 2:
                    fn4 = (pos4 + p4 if j < count - 1 else next_pos4)
                    fades.append((int(n0), F, int(p4), int(fn4)))
        else:
            for j in range(count):
                o0_4 = out_pos4
                out_pos4 += p4
                n0 = (o0_4 + 3) // 4
                n1 = (out_pos4 + 3) // 4
                if n1 > n0:
                    seglens.append(n1 - n0)
                    segoffs.append(pos4 - o0_4)
                    seggaps.append(False)
        offset4 = pos4 - out_pos4
    if src_pos4 < N4:
        n0 = (out_pos4 + 3) // 4
        out_pos4 += N4 - src_pos4
        n1 = (out_pos4 + 3) // 4
        if n1 > n0:
            seglens.append(n1 - n0)
            segoffs.append(offset4)
            seggaps.append(False)
    total = sum(seglens)
    if total > T:
        excess = total - T
        while excess > 0 and seglens:
            last = seglens[-1]
            if last <= excess:
                excess -= last
                seglens.pop()
                segoffs.pop()
                seggaps.pop()
            else:
                seglens[-1] = last - excess
                excess = 0
    elif total < T:
        seglens.append(T - total)
        segoffs.append(0)
        seggaps.append(True)
    lens_arr = np.asarray(seglens, dtype=np.int64)
    q4 = np.repeat(np.asarray(segoffs, dtype=qdtype), lens_arr)
    gaps = np.repeat(np.asarray(seggaps, dtype=bool), lens_arr)
    np.add(q4, _q4_index_ramp(T, qdtype.name), out=q4)
    if gaps.any():
        q4[gaps] = -1
    return q4, fades


def _render_channels(channels, q, fades, taps=None, phases=None, beta=None):
    """同一份 q 读取各声道；按 fades 做（always-on）互补升余弦淡化。"""
    ys = []
    valid = np.isfinite(q)
    q_safe = np.where(valid, q, np.float32(0.0)).astype(np.float32, copy=False)
    n = len(channels[0])
    ys = _interpolate_fractional_channels(
        channels, q_safe, taps=taps, phases=phases, beta=beta)
    if not valid.all():
        ys = [np.where(valid, y, np.float16(0.0)).astype(np.float16, copy=False)
              for y in ys]
    stats = {"fades_applied": 0, "fade_frames": 0, "fades_skipped": 0}
    if fades:
        T = q.size
        qcs = []
        wins = []
        meta = []
        for (n0, F, delta, next_pos) in fades:
            if n0 >= T or n0 < 0:
                stats["fades_skipped"] += 1
                continue
            F_eff = min(int(F), T - n0)
            if F_eff < 2:
                stats["fades_skipped"] += 1
                continue
            seg = q[n0:n0 + F_eff]
            if delta >= 0.0:
                qa_ok = (np.isfinite(seg) & (seg < next_pos)
                         & (seg + delta <= n - 1))
            else:
                qa_ok = (np.isfinite(seg) & (seg < next_pos)
                         & (seg + delta >= 0.0))
            # 取开头连续可用的前缀
            bad = np.flatnonzero(~qa_ok)
            if bad.size:
                F_eff = int(bad[0])
            if F_eff < 2:
                stats["fades_skipped"] += 1
                continue
            seg = seg[:F_eff]
            qcs.append((seg + np.float32(delta)).astype(np.float32, copy=False))
            w_in = 0.5 * (1.0 - np.cos(
                math.pi * np.arange(F_eff, dtype=np.float64)
                / float(F_eff - 1)))
            wins.append(w_in.astype(np.float32))
            meta.append((n0, F_eff))
            stats["fades_applied"] += 1
            stats["fade_frames"] += F_eff
        if qcs:
            # 批量读取所有淡化段的“前段延续”，避免每次 fps 很小的窗口单独调用。
            qc_all = np.concatenate(qcs)
            conts = _interpolate_fractional_channels(
                channels, qc_all, taps=taps, phases=phases, beta=beta)
            for ci in range(len(channels)):
                cont = conts[ci]
                y = ys[ci]
                pos = 0
                for (n0, F_eff), w_in in zip(meta, wins):
                    y[n0:n0 + F_eff] = ((np.float32(1.0) - w_in)
                                        * cont[pos:pos + F_eff]
                                        + w_in * y[n0:n0 + F_eff].copy())
                    pos += F_eff
    return ys, stats


def _render_channels_q4(channels, q4, fades, taps=None, phases=4, beta=None):
    """fast 专用：整数 q4 读取 + 可选（关闭/缩短）互补升余弦接缝淡化。"""
    q4 = np.asarray(q4)
    if not np.issubdtype(q4.dtype, np.integer):
        raise ValueError("q4 must be an integer array")
    valid = q4 >= 0
    q4_safe = np.where(valid, q4, np.zeros((), dtype=q4.dtype))
    n = len(channels[0])
    max_q4 = 4 * (n - 1)
    ys = _interpolate_fractional_channels_q4(
        channels, q4_safe, taps=taps, phases=phases, beta=beta)
    if not valid.all():
        ys = [np.where(valid, y, np.float16(0.0)).astype(np.float16, copy=False)
              for y in ys]
    stats = {"fades_applied": 0, "fade_frames": 0, "fades_skipped": 0}
    if fades:
        T = int(q4.size)
        qcs = []
        wins = []
        meta = []
        for (n0, F, delta4, next_pos4) in fades:
            if n0 >= T or n0 < 0:
                stats["fades_skipped"] += 1
                continue
            F_eff = min(int(F), T - n0)
            if F_eff < 2:
                stats["fades_skipped"] += 1
                continue
            seg = q4[n0:n0 + F_eff]
            qc = seg + np.asarray(delta4, dtype=np.int32
                                  if seg.dtype.itemsize < 8 else np.int64)
            qa_ok = ((seg >= 0) & (seg < next_pos4)
                     & (qc >= 0) & (qc <= max_q4))
            bad = np.flatnonzero(~qa_ok)
            if bad.size:
                F_eff = int(bad[0])
            if F_eff < 2:
                stats["fades_skipped"] += 1
                continue
            qcs.append(qc[:F_eff].astype(np.int64, copy=False))
            w_in = 0.5 * (1.0 - np.cos(
                math.pi * np.arange(F_eff, dtype=np.float64)
                / float(F_eff - 1)))
            wins.append(w_in.astype(np.float32))
            meta.append((n0, F_eff))
            stats["fades_applied"] += 1
            stats["fade_frames"] += F_eff
        if qcs:
            qc_all = np.concatenate(qcs)
            conts = _interpolate_fractional_channels_q4(
                channels, qc_all, taps=taps, phases=4, beta=beta)
            for ci in range(len(channels)):
                cont = conts[ci]
                y = ys[ci]
                pos = 0
                for (n0, F_eff), w_in in zip(meta, wins):
                    y[n0:n0 + F_eff] = ((np.float32(1.0) - w_in)
                                        * cont[pos:pos + F_eff]
                                        + w_in * y[n0:n0 + F_eff].copy())
                    pos += F_eff
    return ys, stats


# ---------------------------------------------------------------------------
# 单带入口与 V20 管线
# ---------------------------------------------------------------------------
def _quiet_mask(x):
    scale = float(np.max(np.abs(x))) if x.size else 0.0
    if scale <= 0.0:
        return np.ones(x.size, dtype=bool)
    return np.abs(x) <= scale * v1.V1_SILENCE_REL


def stretch_band_v2_frac_joint(x, fs, target_frames, lo_hz, hi_hz,
                               fade=None, taps=None, phases=None, beta=None,
                               profile=None, device="cpu"):
    """V2-frac 单带入口（v19.stretch_band_v19_joint 的替代）。

    nc=1/2；T>N 走浮点 insert；T<N 走浮点 delete（均为同一份浮点 q 供 L/R 共享）；
    左声道整段静音而右声道有声时仍回退原 V2（V1 逐声道 fallback）。
    """
    # fs/lo_hz/hi_hz 只为签名兼容（事件计划只用样点与累计时长；回退 V2 时需要 fs）。
    params = _frac_params(profile)
    device = str(device).lower()
    if device not in ("cpu", "gpu"):
        raise ValueError("device must be 'cpu' or 'gpu'")
    if device == "gpu" and params["q4"]:
        raise ValueError(
            "GPU backend first milestone supports profile='veryslow' "
            "(float q) only; use --device cpu for fast/ultrafast")

    def _note_gpu_fallback():
        if device == "gpu":
            from ..gpu import v2frac_gpu
            v2frac_gpu.note_fallback()

    if fade is None:
        fade = params["fade"]
    if taps is None:
        taps = params["taps"]
    if phases is None:
        phases = params["phases"]
    if beta is None:
        beta = params["beta"]
    if params["q4"] and int(phases) != 4:
        raise ValueError("fast q4 path requires phases == 4")
    x = np.asarray(x, dtype=np.float16)
    if x.ndim == 1:
        x = x[:, None]
    if x.ndim != 2:
        raise ValueError("stretch_band_v2_frac_joint expects 2-D (N,C)")
    N, nc = x.shape
    T = int(target_frames)
    if nc not in (1, 2):
        raise ValueError("V2-frac supports 1 or 2 channels, got %d" % (nc,))
    if T == N:
        _add_stats(bands_total=1, bands_identity=1)
        _note_gpu_fallback()
        return x.copy()
    L = np.ascontiguousarray(x[:, 0], dtype=np.float16)
    R = (np.ascontiguousarray(x[:, 1], dtype=np.float16) if nc == 2 else None)
    if not np.any(L != 0.0):
        if nc == 1 or not np.any(R != 0.0):
            _add_stats(bands_total=1, bands_all_zero=1)
            _note_gpu_fallback()
            return np.zeros((T, nc), dtype=np.float16)
        # 左全静音、右有声：回退原 V2 的 V1 逐声道 fallback
        _add_stats(bands_total=1, bands_fallback_v2=1)
        _note_gpu_fallback()
        return v2.stretch_band_v2_joint(x, fs, T, lo_hz, hi_hz).astype(
            np.float16, copy=False)
    quiet_mask = None
    if nc == 2:
        quiet_mask = _quiet_mask(L) & _quiet_mask(R)
    insert_accel = None
    delete_accel = None
    delete_mapping_accel = None
    if device == "gpu":
        # 原生规划器仅 GPU 路径启用；CPU 默认继续走纯 Python 参考循环。
        from ..gpu import planner_native
        insert_accel = planner_native.get_insert_accelerator()
        if insert_accel is not None:
            delete_accel = planner_native.get_delete_accelerator()
            delete_mapping_accel = (
                planner_native.get_delete_mapping_accelerator())
    plan = plan_events_frac_v2(L, T, dither_seed=v1.V1_DITHER_SEED,
                               profile=profile, quiet_mask=quiet_mask,
                               period_denom=params["period_denom"],
                               insert_accel=insert_accel,
                               delete_accel=delete_accel)
    kind = plan["kind"]
    if kind == "identity":
        _add_stats(bands_total=1, bands_identity=1)
        _note_gpu_fallback()
        return x.copy()
    if kind == "fallback_endpoint":
        _add_stats(bands_total=1, bands_fallback_endpoint=1)
        _note_gpu_fallback()
        if nc == 1:
            return v1._endpoint_fit(L, T)[:, None]
        return np.stack([v1._endpoint_fit(L, T), v1._endpoint_fit(R, T)], axis=1)
    if kind not in ("insert", "delete"):
        _add_stats(bands_total=1, bands_fallback_v2=1)
        _note_gpu_fallback()
        return v2.stretch_band_v2_joint(x, fs, T, lo_hz, hi_hz).astype(
            np.float16, copy=False)

    channels = [L] if nc == 1 else [L, R]
    if params["q4"]:
        q4, fades = _build_mapping_q4(
            plan, fade_enabled=fade,
            fade_divisor=params["fade_divisor"])
        ys, fst = _render_channels_q4(
            channels, q4, fades, taps=taps, phases=4, beta=beta)
    else:
        if device == "gpu":
            from ..gpu.v2frac_gpu import (
                render_insert_plan_gpu, render_channels_fractional_gpu)
            if kind == "insert":
                # 典型 T>N 路径：q/fade 构建也搬到 GPU，不再先在 CPU 建 q。
                ys, fst = render_insert_plan_gpu(
                    channels, plan, fade, taps=taps, phases=phases, beta=beta)
            else:
                if delete_mapping_accel is not None:
                    # q/fade 构造交给 AOT C 内核，调用期间释放 GIL；
                    # 仍是 CPU 构造 q 后上传（与参考逐位一致）。
                    q, fades = delete_mapping_accel(
                        plan["N"], plan["T"], plan["anchors"], plan["ends"],
                        plan["skip"], plan["gap_delete_start"],
                        plan["gap_delete_len"], bool(fade))
                else:
                    q, fades = _build_mapping(plan, fade_enabled=fade)
                ys, fst = render_channels_fractional_gpu(
                    channels, q, fades, taps=taps, phases=phases, beta=beta)
        else:
            q, fades = _build_mapping(plan, fade_enabled=fade)
            ys, fst = _render_channels(channels, q, fades, taps=taps,
                                       phases=phases, beta=beta)
    if kind == "insert":
        _add_stats(
            bands_total=1, bands_frac_insert=1,
            anchors_total=int(plan["anchors"].size),
            insert_events=int(np.count_nonzero(plan["counts"])),
            inserted_cycles=int(plan["counts"].sum()),
            inserted_frames=float(plan["inserted"]),
            gap_zero_frames=int(plan["raw_zero_inserted"]),
            max_period=(float(plan["periods"].max())
                        if plan["periods"].size else 0.0),
            **fst,
        )
    else:
        _add_stats(
            bands_total=1, bands_frac_delete=1,
            anchors_total=int(plan["anchors"].size),
            delete_events=int(plan["skip_count"]),
            deleted_cycles=int(plan["skip_count"]),
            deleted_frames=float(plan["removed"]),
            gap_deleted_frames=int(plan["raw_deleted"]),
            max_period=(float(plan["periods"].max())
                        if plan["periods"].size else 0.0),
            **fst,
        )
    if nc == 1:
        return ys[0][:, None]
    return np.stack(ys, axis=1)


@contextmanager
def _frac_core(profile="veryslow", fs=v1.V1_REFERENCE_FS, device="cpu"):
    """临时把 v19 单带入口换成 V2-frac，并套用随输入 fs 联动的目标表。"""
    profile = normalize_profile(profile)
    if profile not in ("veryslow", "fast", "ultrafast"):
        raise ValueError("unknown V1 profile: %r" % (profile,))
    device = str(device).lower()
    if device not in ("cpu", "gpu"):
        raise ValueError("device must be 'cpu' or 'gpu'")
    if device == "gpu" and profile != "veryslow":
        raise ValueError(
            "GPU backend first milestone supports profile='veryslow' only; "
            "use --device cpu for %s" % (profile,))
    if profile != "ultrafast":
        v1._profile_settings(profile)
    orig_joint = v19.stretch_band_v19_joint
    orig_std = v20.V20_CORE_BAND_TARGET_FS
    orig_fast = v20.V20_FAST_BAND_TARGET_FS
    orig_ultra = getattr(v20, "V20_ULTRA_BAND_TARGET_FS", None)
    orig_ratio = v1.V1_CORE_ADMISSION_RATIO
    orig_mode = v1.V1_DITHER_MODE
    orig_amp = v1.V1_DITHER_AMPLITUDE
    std_targets = v1.make_core_target_fs(
        v20.V20_BAND_EDGES, admission_ratio=v1.V1_CORE_ADMISSION_RATIO, fs=fs)
    fast_targets = v1.make_core_target_fs(
        v20.V20_FAST_BAND_EDGES,
        admission_ratio=V2_FRAC_FAST_ADMISSION_RATIO, fs=fs)
    ultra_targets = None
    if profile == "ultrafast":
        ultra_targets = v20._make_ultra_band_target_fs(
            v20.V20_ULTRA_BAND_EDGES,
            admission_ratio=V2_FRAC_ULTRA_ADMISSION_RATIO, fs=fs)

    def _profile_joint(x, fs_, target_frames, lo_hz, hi_hz):
        # 动态解析模块名：测试里 monkeypatch stretch_band_v2_frac_joint 仍生效。
        return stretch_band_v2_frac_joint(
            x, fs_, target_frames, lo_hz, hi_hz, profile=profile, device=device)

    v19.stretch_band_v19_joint = _profile_joint
    v20.V20_CORE_BAND_TARGET_FS = std_targets
    v20.V20_FAST_BAND_TARGET_FS = fast_targets
    if ultra_targets is not None:
        v20.V20_ULTRA_BAND_TARGET_FS = ultra_targets
    if profile == "fast":
        v1.V1_CORE_ADMISSION_RATIO = V2_FRAC_FAST_ADMISSION_RATIO
        v1.V1_DITHER_MODE = v1.V1_FAST_DITHER_MODE
        v1.V1_DITHER_AMPLITUDE = v1.V1_FAST_DITHER_AMPLITUDE
    elif profile == "ultrafast":
        v1.V1_CORE_ADMISSION_RATIO = V2_FRAC_ULTRA_ADMISSION_RATIO
        v1.V1_DITHER_MODE = v1.V1_FAST_DITHER_MODE
        v1.V1_DITHER_AMPLITUDE = v1.V1_FAST_DITHER_AMPLITUDE
    try:
        yield
    finally:
        v19.stretch_band_v19_joint = orig_joint
        v20.V20_CORE_BAND_TARGET_FS = orig_std
        v20.V20_FAST_BAND_TARGET_FS = orig_fast
        if orig_ultra is not None:
            v20.V20_ULTRA_BAND_TARGET_FS = orig_ultra
        v1.V1_CORE_ADMISSION_RATIO = orig_ratio
        v1.V1_DITHER_MODE = orig_mode
        v1.V1_DITHER_AMPLITUDE = orig_amp


def stretch_signal_v2_frac_components(data, fs, target_frames, verbose=False,
                                      workers=None, profile="veryslow",
                                      stats_out=None, device="cpu"):
    """V2-frac 标准核心：复用 V20 分带/cleanup/增益/RMS/后 EQ。"""
    profile = normalize_profile(profile)
    device = str(device).lower()
    if device not in ("cpu", "gpu"):
        raise ValueError("device must be 'cpu' or 'gpu'")
    if device == "gpu" and profile != "veryslow":
        raise ValueError(
            "GPU backend first milestone supports profile='veryslow' only; "
            "use --device cpu for %s" % (profile,))
    if workers is None:
        workers = (v20.V20_ULTRA_WORKERS if profile == "ultrafast"
                   else v1.V1_WORKERS)
    if profile != "ultrafast":
        v1._profile_settings(profile)
    data = np.ascontiguousarray(
        data, dtype=np.float16 if profile == "ultrafast" else np.float32)
    cleanup_fn = None
    if device == "gpu":
        from ..gpu import planner_native, v2frac_gpu
        planner_native.reset_counters()
        v2frac_gpu.reset_counters()
        cleanup_fn = v2frac_gpu.fft_cleanup_gpu
    with _collect_stats():
        with _frac_core(profile, fs=fs, device=device):
            call_kw = dict(
                verbose=verbose, workers=int(workers), profile=profile,
                shared_zone_acc=True)
            if cleanup_fn is not None:
                call_kw["cleanup_fn"] = cleanup_fn
            hi, lo = v20.stretch_signal_v20_components(
                data, fs, target_frames, **call_kw)
        if stats_out is not None:
            stats_out.update(get_stats())
    return hi, lo


def run_chunk_worker(job_path):
    """隐藏入口：在工作进程中渲染一组完整外层块，写出原始 float32 块文件。

    输入是父进程一次写好的 input.raw（N×C float32）；每个块调用与
    process_wav 完全相同的 V20+GPU V2-frac 路径，不改变块边界或参数。
    """
    import json
    from . import v18
    from ..gpu import planner_native, v2frac_gpu

    with open(job_path, "r", encoding="utf-8") as fh:
        job = json.load(fh)
    shape = tuple(int(x) for x in job["shape"])
    raw = np.memmap(job["input_raw"], dtype=np.float32, mode="r", shape=shape)
    fs = int(job["fs"])
    pitch = float(job["pitch"])
    out_dir = job["out_dir"]
    n_chunks = int(job["n_chunks"])

    profile = "veryslow"
    v1._profile_settings(profile)
    trace = chunk_trace.open_worker_trace()
    chunks_done = 0
    exit_error = None
    if trace is not None:
        trace.emit("worker_start", pid=os.getpid(),
                   worker_index=job.get("worker_index"),
                   dispatch=job.get("dispatch", "static"),
                   n_chunks=n_chunks, task_count=len(job["chunks"]),
                   shape=list(shape), fs=fs, pitch=pitch,
                   v20_workers=os.environ.get("V20_WORKERS"),
                   chunk_processes=os.environ.get(
                       "NOODLE_CHUNK_PROCESSES"))
    planner_native.reset_counters()
    v2frac_gpu.reset_counters()
    cleanup_fn = v2frac_gpu.fft_cleanup_gpu
    orig = v18.stretch_signal_v18_components

    def _stretch(data, fs_, target_frames, verbose=False):
        return v20.stretch_signal_v20_components(
            data, fs_, target_frames, verbose=False, profile=profile,
            shared_zone_acc=True, cleanup_fn=cleanup_fn)

    def _render_one(spec, done_count):
        i = int(spec["i"])
        start = int(spec["start"])
        end = int(spec["end"])
        m = int(spec["m"])
        if trace is not None:
            trace.emit("render_start", chunk_i=i, start=start, end=end, m=m,
                       done_count=done_count, total_chunks=n_chunks,
                       pid=os.getpid())
        t_render = time.perf_counter()
        y, _ = v18._render_full_array(
            np.asarray(raw[start:end], dtype=np.float32), fs,
            m / float(end - start), pitch, verbose=False,
            out_dtype=np.float32)
        t_render_done = time.perf_counter()
        if len(y) != m:
            if len(y) > m:
                y = y[:m]
            else:
                y = np.pad(y, ((0, m - len(y)), (0, 0)))
        path = os.path.join(out_dir, "chunk_%04d.raw" % i)
        tmp_path = path + ".part"
        np.ascontiguousarray(y, dtype="<f4").tofile(tmp_path)
        os.replace(tmp_path, path)
        if trace is not None:
            trace.emit(
                "render_done", chunk_i=i, done_count=done_count,
                total_chunks=n_chunks, pid=os.getpid(),
                frames=int(len(y)),
                render_s=round(t_render_done - t_render, 6),
                write_s=round(time.perf_counter() - t_render_done, 6))
        print("[chunk-worker] chunk %d/%d done i=%d pid=%d" %
              (done_count, n_chunks, i, os.getpid()), flush=True)

    v18.stretch_signal_v18_components = _stretch
    try:
        with _frac_core(profile, fs=fs, device="gpu"):
            if job.get("dispatch", "static") == "dynamic":
                done_count = 0
                for spec in job["chunks"]:
                    i = int(spec["i"])
                    claim = os.path.join(out_dir, "claim_%04d.lock" % i)
                    try:
                        fd = os.open(
                            claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    except FileExistsError:
                        continue
                    try:
                        os.write(fd, str(os.getpid()).encode("ascii"))
                    finally:
                        os.close(fd)
                    done_count += 1
                    chunks_done += 1
                    if trace is not None:
                        trace.emit("chunk_claim", chunk_i=i,
                                   done_count=done_count,
                                   total_chunks=n_chunks,
                                   pid=os.getpid(),
                                   lock=os.path.basename(claim))
                    _render_one(spec, done_count)
            else:
                for pos, spec in enumerate(job["chunks"], 1):
                    chunks_done = pos
                    if trace is not None:
                        trace.emit("chunk_assigned",
                                   chunk_i=int(spec["i"]), done_count=pos,
                                   total_chunks=n_chunks, pid=os.getpid())
                    _render_one(spec, pos)
    except BaseException as exc:
        exit_error = "%s: %s" % (type(exc).__name__, exc)
        raise
    finally:
        v18.stretch_signal_v18_components = orig
        try:
            raw._mmap.close()
        except Exception:
            pass
        if trace is not None:
            try:
                trace.emit("worker_exit", chunks_done=chunks_done,
                           error=exit_error,
                           planner_counters=planner_native.get_counters(),
                           gpu_counters=v2frac_gpu.get_counters())
            finally:
                trace.close()
    return 0


def process_wav(input_path, output_path, ratio=1.2, pitch_semitones=0.0,
                verbose=True, output_format="flac", profile="veryslow",
                device="cpu"):
    """V2-frac 整文件入口（标准线路）：每带事件核心用浮点周期 + 分数延迟。"""
    profile = normalize_profile(profile)
    device = str(device).lower()
    if device not in ("cpu", "gpu"):
        raise ValueError("device must be 'cpu' or 'gpu'")
    if device == "gpu" and profile != "veryslow":
        raise ValueError(
            "GPU backend first milestone supports profile='veryslow' only; "
            "use --device cpu for %s" % (profile,))
    if device == "gpu":
        from ..gpu import planner_native, v2frac_gpu
        planner_native.reset_counters()
        v2frac_gpu.reset_counters()
    cleanup_fn = None
    if device == "gpu":
        cleanup_fn = v2frac_gpu.fft_cleanup_gpu
    if profile == "ultrafast":
        effective = {
            "profile": "ultrafast",
            "core_admission_ratio": V2_FRAC_ULTRA_ADMISSION_RATIO,
            "dither_mode": v1.V1_FAST_DITHER_MODE,
            "dither_amplitude_frames": v1.V1_FAST_DITHER_AMPLITUDE,
        }
    else:
        effective = v1._profile_settings(profile)
    params = _frac_params(profile)
    fs = v1._input_working_fs(input_path, pitch_semitones)
    # 块级多进程原型只用于 GPU veryslow；其他组合即使继承了环境变量也不能
    # 误启只支持 GPU 的 worker。
    saved_chunk_env = os.environ.get("NOODLE_CHUNK_PROCESSES")
    saved_auto_env = os.environ.get("NOODLE_STRETCHER_GPU_CHUNK_AUTO")
    chunk_allowed = device == "gpu" and profile == "veryslow"
    # 1.5.1 起进程数在 GPU veryslow 路径默认自动推导；其他组合必须显式
    # 关闭，避免 CPU / fast 路径意外启用只支持 GPU 的 worker。
    # 自动推导只在本入口内由该标记开启，直接调用 v18/v20 的 CPU 路径
    # 不设置标记，仍保持原来的单进程默认。
    if chunk_allowed:
        os.environ["NOODLE_STRETCHER_GPU_CHUNK_AUTO"] = "1"
    else:
        os.environ["NOODLE_CHUNK_PROCESSES"] = "1"
    try:
        with _collect_stats():
            with _frac_core(profile, fs=fs, device=device):
                call_kw = dict(
                    input_path=input_path, output_path=output_path, ratio=ratio,
                    pitch_semitones=pitch_semitones, verbose=verbose,
                    output_format=output_format, profile=profile,
                    shared_zone_acc=True, stream_output=True)
                if cleanup_fn is not None:
                    call_kw["cleanup_fn"] = cleanup_fn
                info = v20.process_wav(**call_kw)
            stats = get_stats()
    finally:
        if chunk_allowed:
            if saved_auto_env is None:
                os.environ.pop("NOODLE_STRETCHER_GPU_CHUNK_AUTO", None)
            else:
                os.environ["NOODLE_STRETCHER_GPU_CHUNK_AUTO"] = saved_auto_env
        else:
            if saved_chunk_env is None:
                os.environ.pop("NOODLE_CHUNK_PROCESSES", None)
            else:
                os.environ["NOODLE_CHUNK_PROCESSES"] = saved_chunk_env
            if saved_auto_env is not None:
                os.environ["NOODLE_STRETCHER_GPU_CHUNK_AUTO"] = saved_auto_env
    info = dict(info)
    info["version"] = "V2-frac"
    if profile == "ultrafast":
        info["algorithm_label"] = (
            "V2-frac ultrafast (32 bands, FP16 chain, admission 0.24, "
            "2/3-fs zone)")
    elif profile == "fast":
        info["algorithm_label"] = (
            "V2-frac fast (44 bands, 1/4 period, q4 integer coords)")
    else:
        info["algorithm_label"] = "V2-frac veryslow (float period + fractional delay)"
    gpu_counters = None
    if device == "gpu":
        from ..gpu import planner_native, v2frac_gpu
        gpu_counters = v2frac_gpu.get_counters()
        planner_counters = planner_native.get_counters()
        chunk_worker_count = int(info.get("chunk_processes", 1))
        gpu_used = (int(gpu_counters.get("gpu_render_calls", 0)) > 0
                    or int(gpu_counters.get("gpu_cleanup_calls", 0)) > 0
                    or chunk_worker_count > 1)
        info["device"] = ("gpu_cuda_v2_frac" if gpu_used
                          else "cpu_fallback_v2_frac")
        info["gpu_accelerated"] = bool(gpu_used)
        info["gpu_counter_scope"] = (
            "parent_process_only_chunk_workers_not_aggregated"
            if chunk_worker_count > 1 else "parent_process")
        info["gpu_backend"] = (
            "torch_cuda_insert_q_shared_fade_sinc_and_fft_cleanup")
        info["gpu_accelerated_stage"] = (
            "insert_q_mapping_seam_fade_sinc_render_and_fft_cleanup")
        native_insert_calls = int(
            planner_counters.get("native_insert_calls", 0))
        native_delete_calls = int(
            planner_counters.get("native_delete_calls", 0))
        native_delete_mapping_calls = int(
            planner_counters.get("native_delete_mapping_calls", 0))
        native_calls = native_insert_calls + native_delete_calls
        info["gpu_planner_backend"] = (
            "native_aot_insert_delete_c" if native_calls
            else "python_reference")
        info["gpu_planner_native_calls"] = native_calls
        info["gpu_planner_native_insert_calls"] = native_insert_calls
        info["gpu_planner_native_delete_calls"] = native_delete_calls
        info["gpu_planner_native_delete_mapping_calls"] = (
            native_delete_mapping_calls)
        info["gpu_delete_mapping_backend"] = (
            "native_aot_delete_mapping_c" if native_delete_mapping_calls
            else "python_reference")
        info["gpu_planner_native_scope"] = (
            "parent_process_only_chunk_workers_not_aggregated"
            if chunk_worker_count > 1 else "parent_process")
        info["gpu_render_calls"] = int(gpu_counters.get("gpu_render_calls", 0))
        info["gpu_render_fallbacks"] = int(
            gpu_counters.get("gpu_render_fallbacks", 0))
        info["gpu_fade_segments"] = int(
            gpu_counters.get("gpu_fade_segments", 0))
        info["gpu_cleanup_calls"] = int(
            gpu_counters.get("gpu_cleanup_calls", 0))
        info["gpu_cleanup_fallbacks"] = int(
            gpu_counters.get("gpu_cleanup_fallbacks", 0))
        info["gpu_device_name"] = v2frac_gpu.device_name()
    else:
        info["device"] = "cpu_v2_frac"
        info["gpu_accelerated"] = False
    info["event_core"] = "v2_frac"
    info["stereo_mode"] = "per_band_left_fractional_plan_shared_by_right"
    info["stereo_linked"] = True
    info["inserted_cycle_scaled"] = False
    info["post_delete_neighbor_resampled"] = False
    info["trigger_rule"] = v1.V1_TRIGGER_RULE
    info["profile"] = profile
    info["core_admission_ratio"] = (
        V2_FRAC_ULTRA_ADMISSION_RATIO if profile == "ultrafast"
        else (V2_FRAC_FAST_ADMISSION_RATIO if profile == "fast"
              else effective["core_admission_ratio"]))
    info["dither_mode"] = effective["dither_mode"]
    info["dither_seed"] = v1.V1_DITHER_SEED
    info["dither_amplitude_frames"] = effective["dither_amplitude_frames"]
    info["quiet_mask_mode"] = "quietL_and_quietR"
    info["zero_crossing"] = "linear_subsample_interp"
    info["periods_are_float"] = True
    info["fractional_delay"] = (
        "kaiser_windowed_sinc_polyphase taps=%d phases=%d beta=%.3f"
        % (params["taps"], params["phases"], params["beta"]))
    info["interpolation_taps"] = int(params["taps"])
    info["phase_count"] = int(params["phases"])
    info["period_denom"] = int(params["period_denom"])
    info["period_fractional_bits"] = int(
        round(math.log2(float(params["period_denom"]))))
    info["coordinate_mode"] = (
        "q4_int_shift_mask" if params["q4"] else "float32_q")
    if params["fade"]:
        fd = int(params["fade_divisor"])
        info["fade_mode"] = (
            "always_cosine_round_p_over_4" if fd == 4
            else "always_cosine_round_p_over_%d" % fd)
    else:
        info["fade_mode"] = "off"
    info["fade_enabled"] = bool(params["fade"])
    info["fade_scope"] = "insert_copy_end_and_delete_resume"
    info["delete_seam_fade"] = "q_minus_deleted_len_to_q"
    info["seam_closure_check"] = "not_implemented"
    info["delete_frac_supported"] = True
    info["fractional_scope"] = "float_insert_and_delete"
    if profile == "ultrafast":
        info["audio_dtype"] = "float16_chain"
        info["input_decode_dtype"] = "float16"
        info["dtype_scope"] = (
            "input_decode_fp16; fft_compute_complex64_f32; "
            "band_after_irfft_to_f16; downsample_band_interp_cleanup_f16; "
            "accum_f16; low_branch_f16; q4_int32; period_plan_float64; "
            "posteq_compute_f32_out_f16; file_write_f32_boundary")
    else:
        info["audio_dtype"] = "hybrid_f32_fft_f16_band_f32_accum"
        info["dtype_scope"] = ("input_fft_f32; band_after_irfft_to_f16; "
                               "downsample_band_interp_cleanup_f16; "
                               "accum_f32; low_branch_f32; %s; "
                               "period_plan_float64") % (
            "q4_int64" if params["q4"] else "q_f32")
    if profile == "fast":
        info["v2_frac_fast"] = {
            "bands": "44_H46_merged",
            "admission_ratio": V2_FRAC_FAST_ADMISSION_RATIO,
            "taps": int(params["taps"]),
            "phases": int(params["phases"]),
            "beta": float(params["beta"]),
            "period_denom": int(params["period_denom"]),
            "coordinate_mode": info["coordinate_mode"],
            "fade": bool(params["fade"]),
            "fade_divisor": int(params["fade_divisor"]),
            "cleanup_order": int(v20.V20_FAST_CLEANUP_ORDER),
            "workers": int(v20.V20_FAST_WORKERS),
        }
    elif profile == "ultrafast":
        info["v2_frac_ultra"] = {
            "bands": "32_U32_low0.40_high0.45",
            "admission_ratio": V2_FRAC_ULTRA_ADMISSION_RATIO,
            "rate_numerators": list(v20.V20_ULTRA_RATE_NUMERATORS),
            "zones": 7,
            "extra_zone": "2/3_fs",
            "taps": int(params["taps"]),
            "phases": int(params["phases"]),
            "beta": float(params["beta"]),
            "period_denom": int(params["period_denom"]),
            "coordinate_mode": info["coordinate_mode"],
            "fade": bool(params["fade"]),
            "cleanup_order": int(v20.V20_ULTRA_CLEANUP_ORDER),
            "workers": int(v20.V20_ULTRA_WORKERS),
            "input_decode_dtype": "float16",
            "audio_dtype": "float16_chain",
        }
    info["v2_frac_stats"] = dict(stats)
    return info
