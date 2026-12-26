"""V21（用户定义的新事件算法）：左右独立 + 纯累计时间误差 + 零周期缩放。

与 V19/V20 的核心区别（只换事件计划/装配，其他 V20 表与后处理沿用）：
1. **左右声道不再对齐**：每个声道用自己的过零点自然周期和插入/删除点，
   不共享主声道 anchors、counts、qlen。
2. **插入周期完全不缩放**：候选事件是 [cz[r], cz[r+2]) 的整自然周期，
   触发时直接原样复制该周期 ``period`` 帧，不做带限/线性重采样，
   也不再取双声道平均后四舍五入成 qlen。
3. **删除周期后不缩放相邻周期**：直接跳过整自然周期；不保留 V19/V20 的
   “拼完后若长度不等于 T，再对整带做一次 bandlimited 微重采样”那一步。
4. **事件位置只由时间误差的符号决定**：对每个自然周期边界，维护
   ``err = T*anchor/N - 实际已输出长度``（目标时间 − 实际时间）。
   实现用精确整数分子 ``T*anchor − N*(anchor+delta)`` 比较正负，无浮点容差、
   无固定每5周期规则、也没有随当前周期长短变化的阈值（那样会偏向短周期）。
   - R>1：只要误差为正（输出落后目标）就原样插入当前整自然周期，每插一份
     误差减少 ``period``；直到不再落后于目标。即经典一阶误差累积器。
   - R<1：只要误差为负（输出超过目标）就删掉当前整周期；删后误差自然回正。
   插入/删除事件何时发生完全由该累计时间误差的符号驱动。
   没有 V17 的固定“每5周期/每组”、没有“按块补齐总长”的最大余数分配。
5. **整数取整余量只在末端处理**：事件全做完后的自然长度若与 T 差少量帧，
   只允许在输出末尾裁剪或补零；绝不重采样相邻周期/整带。

保留 V20 不变的部分：H46 / V20 87带等频带边界、六区核心降采样、每个自然
周期只升采样一次的六区累加、固定逐带增益、cleanup、逐声道 RMS 恢复、后EQ、
低通互补支路（0–首边界仍是 V20 的线性时间插值）以及末端条件升调/输入升采样。
当前没有接入 V21 第二阶段的 tile spool，也没有改 V20 的默认入口。
"""
from __future__ import annotations

import argparse
import os

import numpy as np

from . import v17, v18, v19, v20


V21_FREE_WORKERS = int(os.environ.get("V21_FREE_WORKERS", "8"))
def plan_events_v21_free(x, target_frames):
    """单声道单带的纯时间误差事件计划（不缩放、不重采样）。

    返回 dict；insert 时 counts 为每个锚点原样复制的份数，delete 时 skip 为跳过标记。
    anchors/ends/periods 都是该声道自己过零点的自然周期，不读另一声道。
    """
    x = np.asarray(x, dtype=np.float64)
    if x.ndim != 1:
        raise ValueError("plan_events_v21_free expects 1-D signal")
    N = int(x.size)
    T = int(target_frames)
    if N < 1 or T < 1:
        raise ValueError("x and target_frames must be non-empty")
    plan = {"N": N, "T": T, "ratio": T / float(N)}
    if T == N:
        plan.update(kind="identity", natural_len=N)
        return plan
    cz, _ = v18.zero_crossings(x)
    if cz.size < 4:
        # 无可用自然周期：不做任何重采样；只在末端裁/补。
        plan.update(kind="fallback_endpoint", natural_len=N)
        return plan
    rr = np.arange(0, int(cz.size) - 2, 2, dtype=np.int64)
    if rr.size == 0:
        plan.update(kind="fallback_endpoint", natural_len=N)
        return plan
    anchors = cz[rr].astype(np.int64)
    ends = cz[rr + 2].astype(np.int64)
    periods = (ends - anchors).astype(np.int64)
    m = int(anchors.size)
    R = T / float(N)
    plan["tolerance"] = 0.0
    plan["tolerance_rule"] = "sign_of_exact_integer_time_error"
    if R > 1.0:
        delta = 0  # 已插入 - 已删除；插入分支只用正数
        inserted = 0
        counts = np.zeros(m, dtype=np.int32)
        for i in range(m):
            a = int(anchors[i])
            c = int(periods[i])
            err_num = T * a - N * (a + delta)  # = N*err，精确整数
            k = 0
            while err_num > 0:
                k += 1
                delta += c
                inserted += c
                err_num -= N * c
            counts[i] = k
        plan.update(kind="insert", anchors=anchors, ends=ends, periods=periods,
                    counts=counts, inserted=int(inserted),
                    natural_len=N + int(inserted))
    else:
        delta = 0  # 负数，等于 -removed
        removed = 0
        skip = np.zeros(m, dtype=bool)
        for i in range(m):
            a = int(anchors[i])
            c = int(periods[i])
            err_num = T * a - N * (a + delta)
            if err_num < 0:
                skip[i] = True
                delta -= c
                removed += c
        plan.update(kind="delete", anchors=anchors, ends=ends, periods=periods,
                    skip=skip, removed=int(removed),
                    natural_len=N - int(removed))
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


def _assemble_plan_v21_free(x, plan):
    """按计划把原样整自然周期插入/跳过；只做原样复制，绝不重采样。"""
    x = np.asarray(x, dtype=np.float64)
    N = int(x.size)
    T = int(plan["T"])
    kind = plan["kind"]
    if kind == "identity":
        return x.copy()
    if kind == "fallback_endpoint":
        return _endpoint_fit(x, T)
    anchors, ends = plan["anchors"], plan["ends"]
    periods = plan["periods"]
    natural_len = int(plan["natural_len"])
    out = np.empty(natural_len, dtype=np.float64)
    op = 0
    if kind == "insert":
        counts = plan["counts"]
        src = 0
        for i in range(int(anchors.size)):
            k = int(counts[i])
            if k <= 0:
                continue
            z = int(anchors[i])
            c = int(periods[i])
            if z > src:
                n = z - src
                out[op:op + n] = x[src:z]
                op += n
            cyc = x[z:z + c]
            for _ in range(k):
                out[op:op + c] = cyc
                op += c
            src = z
        n = N - src
        out[op:op + n] = x[src:]
        op += n
    elif kind == "delete":
        skip = plan["skip"]
        src = 0
        for i in range(int(anchors.size)):
            if not bool(skip[i]):
                continue
            z = int(anchors[i])
            e = int(ends[i])
            if e <= src:
                continue
            if z > src:
                n = z - src
                out[op:op + n] = x[src:z]
                op += n
            src = e
        n = N - src
        out[op:op + n] = x[src:]
        op += n
    else:
        raise ValueError("unknown event plan kind: %r" % kind)
    if op != natural_len:
        raise RuntimeError("v21_free natural length mismatch: %d != %d" %
                           (op, natural_len))
    return _endpoint_fit(out, T)


def stretch_band_v21_free(x, target_frames, return_stats=False):
    """单声道单带：纯自然周期整块插/删 + 末端裁/补，无任何周期缩放。"""
    plan = plan_events_v21_free(x, target_frames)
    y = _assemble_plan_v21_free(x, plan)
    if not return_stats:
        return y
    kind = plan["kind"]
    if kind == "insert":
        arr = plan["counts"]
        event_count = int(np.count_nonzero(arr))
        copies = int(arr.sum())
        extra = int(plan["inserted"])
    elif kind == "delete":
        arr = plan["skip"]
        event_count = int(np.count_nonzero(arr))
        copies = event_count
        extra = int(plan["removed"])
    else:
        event_count = copies = extra = 0
    return y, {
        "kind": kind, "natural_len": int(plan["natural_len"]),
        "target": int(target_frames), "event_count": event_count,
        "copies_or_deleted": copies, "extra_or_removed": extra,
        "endpoint_trim": max(0, int(plan["natural_len"]) - int(target_frames)),
        "endpoint_pad": max(0, int(target_frames) - int(plan["natural_len"])),
    }


def stretch_band_v21_free_joint(x, fs, target_frames, lo_hz, hi_hz):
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
        out[:, ch] = stretch_band_v21_free(x[:, ch], target_frames)
    return out


def stretch_signal_v21_free_components(data, fs, target_frames, verbose=False,
                                        workers=None, profile="standard"):
    """V21-free 核心：临时替换 V19 的单带核心，其余完全复用 V20 流程。"""
    if workers is None:
        workers = V21_FREE_WORKERS
    orig = v19.stretch_band_v19_joint
    v19.stretch_band_v19_joint = stretch_band_v21_free_joint
    try:
        return v20.stretch_signal_v20_components(
            data, fs, target_frames, verbose=verbose, workers=int(workers),
            profile=profile)
    finally:
        v19.stretch_band_v19_joint = orig


def process_wav(input_path, output_path, ratio=1.2, pitch_semitones=0.0,
                verbose=True, output_format="flac", profile="standard"):
    """整文件入口：仅换事件核心为 V21-free，V20 外层/保存/低通支路不变。"""
    orig = v19.stretch_band_v19_joint
    v19.stretch_band_v19_joint = stretch_band_v21_free_joint
    try:
        info = v20.process_wav(
            input_path, output_path, ratio=ratio, pitch_semitones=pitch_semitones,
            verbose=verbose, output_format=output_format, profile=profile)
    finally:
        v19.stretch_band_v19_joint = orig
    info = dict(info)
    info["device"] = "cpu_v21_free_perchannel_no_scale"
    info["event_core"] = "v21_free"
    info["stereo_linked"] = False
    info["inserted_cycle_scaled"] = False
    info["post_delete_neighbor_resampled"] = False
    info["event_threshold"] = "zero_sign_of_exact_integer_time_error"
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="V21-free：左右独立事件、整自然周期原样插入/删除、零重采样")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--ratio", type=float, default=1.2)
    ap.add_argument("--pitch", type=float, default=0.0)
    ap.add_argument("--output-format", choices=("flac", "opus", "aac"), default="flac")
    ap.add_argument("--profile", choices=("standard", "fast"), default="standard")
    a = ap.parse_args(argv)
    process_wav(a.input, a.output, ratio=a.ratio, pitch_semitones=a.pitch,
                verbose=True, output_format=a.output_format, profile=a.profile)


if __name__ == "__main__":
    main()
