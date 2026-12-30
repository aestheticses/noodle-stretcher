# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""V2-frac 可选 GPU 加速：insert 映射/fade、分数延迟渲染与逐带 cleanup FFT。

定位（2026-12-28 第一轮速度原型）：
- CPU 仍是默认与参考实现；本模块仅在显式 device="gpu" 时延迟导入 torch。
- CPU 侧仍负责左声道事件规划（保留 per_band_left_fractional_plan_shared_by_right
  语义来源的计划）；对典型 insert 路径，GPU 负责由该计划展开一份左右共享
  的 q、fade 元数据/权重、带限 sinc 读取与逐带 cleanup FFT。delete 的 q
  仍由 CPU `_build_mapping` 构造。
- 只覆盖 veryslow 的浮点 q 路径（32-tap/16 相位默认；参数显式传入）。
  fast/ultrafast 的 q4/FP16 链继续走 CPU，不在首轮原型中。
- 本模块不做显存缓存/池化/释放策略，也不改变 CPU 的数组 dtype、帧数、
  归一化或外层 cleanup/累加顺序。所有 GPU 张量随调用结束释放。

数值口径：
- 相位表仍是 CPU 生成的 float16 表（v2_frac._phase_table），上传前转 float32；
  x 以原 float16 上传后仅做无损 float32 提升；q 为 CPU 原 float32。
- 相位表查找、q 的有效域 [0, n-1]、NaN/越界清零均与 CPU 一致。GPU 一次
  构造 [L, taps] 的 gather/乘加矩阵后用张量归约求和；归约次序与 CPU 逐
  tap 循环不同，只有 f32 末位差异。
- 输出/淡化结果在写回前转 float16（与 CPU 的 f16 存储边界一致）。
"""
from __future__ import annotations

import math
import os
import threading

import numpy as np

# GPU 插值 chunk。临时 gather/权重矩阵大小与 chunk 成正比；旧默认
# 262144 在 8 个 band worker 并发时峰值分配约 1.4 GiB。默认降到 65536
# 后峰值明显降低、实测耗时基本不变（数字见 docs/GPU_BACKEND.md）。
# 可用环境变量覆盖以做显存/速度对照。
_GPU_CHUNK_ENV = os.environ.get("V2_FRAC_GPU_CHUNK")
if not _GPU_CHUNK_ENV:
    GPU_INTERP_CHUNK = 1 << 16
else:
    try:
        GPU_INTERP_CHUNK = int(_GPU_CHUNK_ENV)
    except ValueError:
        raise ValueError(
            "V2_FRAC_GPU_CHUNK must be a positive integer") from None
if GPU_INTERP_CHUNK <= 0:
    raise ValueError("V2_FRAC_GPU_CHUNK must be positive")

_COUNTERS_LOCK = threading.Lock()
_COUNTERS = {"gpu_render_calls": 0, "gpu_render_fallbacks": 0,
             "gpu_fade_segments": 0, "gpu_cleanup_calls": 0,
             "gpu_cleanup_fallbacks": 0}


def reset_counters():
    with _COUNTERS_LOCK:
        for k in _COUNTERS:
            _COUNTERS[k] = 0


def get_counters():
    with _COUNTERS_LOCK:
        return dict(_COUNTERS)


def note_fallback():
    with _COUNTERS_LOCK:
        _COUNTERS["gpu_render_fallbacks"] += 1


def _require_cuda():
    import torch
    if not torch.cuda.is_available():
        raise RuntimeError(
            "请求 GPU 后端，但当前 PyTorch 无可用 CUDA（torch=%s, "
            "torch.version.cuda=%s）。GPU 版不提供 CPU 回退；请确认显卡驱动"
            "与 CUDA 版 PyTorch 可用。" % (torch.__version__, torch.version.cuda))
    return torch, torch.device("cuda")


def device_name():
    try:
        import torch
    except Exception:
        return None
    if not torch.cuda.is_available():
        return None
    return torch.cuda.get_device_name(torch.cuda.current_device())


def _interpolate_cuda(xpads, q_t, tab_t, n, half, phases, chunk, torch):
    """GPU 版 _interpolate_fractional_channels（1 or 2 个声道共用同一 q）。

    xpads 已在 GPU 上、float32、两端已按 half-1/half 补零；tab_t 为
    (phases+1, taps) float32。返回 f16 GPU 张量列表，与 CPU 的 f16 输出
    存储边界一致。
    """
    nc = len(xpads)
    m = int(q_t.numel())
    outs = [torch.empty(m, dtype=torch.float16, device=q_t.device) for _ in range(nc)]
    valid = torch.isfinite(q_t) & (q_t >= 0.0) & (q_t <= float(n - 1))
    zero = torch.zeros((), dtype=torch.float32, device=q_t.device)
    q_safe = torch.where(valid, q_t, zero)
    pad_left = half - 1
    # 索引只用于 band 内位置；用 int32 让 [L, taps] 的 gather 矩阵和
    # index_select 索引减半（每个 worker 每 chunk 省约 8 MiB）。极端长
    # band 超过 int32 时回退 int64，数值与 int64 索引相同。
    index_dtype = (torch.int32 if n + 2 * half <= 2147483647
                   else torch.int64)
    offs = torch.arange(-half + 1, half + 1, dtype=index_dtype,
                        device=q_t.device)
    for c0 in range(0, m, chunk):
        c1 = min(m, c0 + chunk)
        qch = q_safe[c0:c1]
        vch = valid[c0:c1]
        ib = torch.floor(qch).to(index_dtype).clamp_(0, n - 1)
        pf = (qch - ib.to(torch.float32)) * float(phases)
        p0 = torch.floor(pf).to(torch.long).clamp_(0, phases - 1)
        tp = pf - p0.to(torch.float32)
        base = ib + pad_left
        # 一次构造 [L, taps] 的 gather 矩阵并用张量归约求和。对 tp==0 的
        # 网格 q，通用双表式 tab[p0]*1 + tab[p0+1]*0 与单表逐元素相同，
        # 但去掉了每 chunk 的 GPU→CPU zero_tp 同步（item()）。
        idx = base.unsqueeze(1) + offs.unsqueeze(0)
        omt = (1.0 - tp).unsqueeze(1)
        w = tab_t[p0] * omt + tab_t[p0 + 1] * tp.unsqueeze(1)
        for ci in range(nc):
            xg = xpads[ci].index_select(0, idx.reshape(-1)).reshape(idx.shape)
            acc = torch.sum(w * xg, dim=1)
            acc = torch.where(vch, acc, torch.zeros_like(acc))
            outs[ci][c0:c1] = acc.to(torch.float16)
    return outs


def _apply_fades_cuda(gpu_ys, xpads, q_t, tab_t, n, half, phases, chunk,
                      torch, device, fades, T, known_disjoint=False):
    """在 GPU 上向量化执行 v2_frac._render_channels 的 fade 语义。

    CPU 只把 fade 元数据转成 4 列数组并一次性上传；有效性前缀截断、
    w_in 权重、qc 插值、无重叠时的 scatter 均在 GPU 完成。重叠 fade 是
    既有映射不会生成的异常输入，此时保留逐段顺序覆盖语义（仅该分支
    才回 CPU 取段边界，正常运行不会走到）。
    """
    precomputed = (isinstance(fades, tuple) and len(fades) == 4 and
                   all(isinstance(x, np.ndarray) for x in fades))
    if precomputed:
        n0_np, F_np, delta_np, next_np = [
            np.ascontiguousarray(x) for x in fades]
        E = int(n0_np.size)
    else:
        fa = np.asarray(fades, dtype=np.float64)
        E = int(fa.shape[0]) if fa.ndim == 2 and fa.shape[1] >= 4 else 0
        if E == 0:
            return {"fades_applied": 0, "fade_frames": 0, "fades_skipped": 0}
        n0_np = fa[:, 0].astype(np.int64)
        F_np = fa[:, 1].astype(np.int64)
        delta_np = fa[:, 2].astype(np.float32)
        next_np = fa[:, 3].astype(np.float32)
    if E == 0:
        return {"fades_applied": 0, "fade_frames": 0, "fades_skipped": 0}
    # F0/总帧数在 CPU 上用几个小数组运算求出，避免在 GPU 上 sum().item()
    # 强制同步；GPU 只接收长度为 E 的元数据。
    n0_i = np.ascontiguousarray(n0_np, dtype=np.int64)
    F_i = np.ascontiguousarray(F_np, dtype=np.int64)
    valid_n0 = (n0_i >= 0) & (n0_i < T)
    f0_i = np.minimum(F_i, T - n0_i)
    f0_i = np.where(valid_n0 & (f0_i >= 2), f0_i, 0).astype(np.int64)
    total = int(f0_i.sum())
    if total == 0:
        return {"fades_applied": 0, "fade_frames": 0, "fades_skipped": E}
    n0 = torch.from_numpy(n0_i).to(device)
    F0 = torch.from_numpy(np.ascontiguousarray(f0_i)).to(device)
    delta = torch.from_numpy(
        np.ascontiguousarray(delta_np, dtype=np.float32)).to(device)
    nxt = torch.from_numpy(
        np.ascontiguousarray(next_np, dtype=np.float32)).to(device)
    starts = torch.cumsum(F0, 0) - F0
    seg_ids = torch.repeat_interleave(
        torch.arange(E, dtype=torch.long, device=device), F0)
    local = (torch.arange(total, dtype=torch.long, device=device)
             - starts[seg_ids])
    idx0 = n0[seg_ids] + local
    qv = q_t.index_select(0, idx0)
    de = delta[seg_ids]
    ne = nxt[seg_ids]
    qc_candidate = qv + de
    ok = torch.isfinite(qv) & (qv < ne)
    ok = ok & torch.where(de >= 0.0, qc_candidate <= float(n - 1),
                          qc_candidate >= 0.0)
    # 每段内从第 0 帧起的连续有效前缀长度（不是全段 True 的总数）：
    # 用一个累计无效计数判断当前帧之前是否有过无效帧。
    bad = (~ok).to(torch.int64)
    cs = torch.cumsum(bad, 0)
    cs_prev = torch.cat([
        torch.zeros(1, dtype=torch.int64, device=device), cs[:-1]])
    # n0 >= T 的尾部 fade 不参与淡化，但它的 start 会等于 total；
    # 这些记录不在 seg_ids 中，索引 cs_prev 前把 starts 夹到最后一个有效位置，
    # 避免 CUDA 的 index out of bounds 断言。
    base_bad = cs_prev[torch.clamp(starts, max=total - 1)]
    prefix_ok = (cs == base_bad[seg_ids]) & (F0[seg_ids] > 0)
    valid_len = torch.zeros(E, dtype=torch.int64, device=device)
    valid_len.index_add_(0, seg_ids, prefix_ok.to(torch.int64))
    accept = (F0 > 0) & (valid_len >= 2)
    keep = prefix_ok & accept[seg_ids]
    qc = (qv[keep] + de[keep]).to(torch.float32)
    idx_keep = idx0[keep]
    local_keep = local[keep]
    flen_keep = valid_len[seg_ids][keep]
    w = (0.5 * (1.0 - torch.cos(
        math.pi * local_keep.to(torch.float64)
        / (flen_keep - 1).to(torch.float64)))).to(torch.float32)
    conts = _interpolate_cuda(xpads, qc, tab_t, n, half, phases, chunk, torch)
    if known_disjoint:
        unique_ok = True
    else:
        unique_ok = (int(torch.unique(idx_keep).numel())
                     == int(idx_keep.numel()))
    if unique_ok:
        for ci in range(len(gpu_ys)):
            y = gpu_ys[ci]
            ycur = y.index_select(0, idx_keep)
            blended = ((1.0 - w) * conts[ci].to(torch.float32)
                       + w * ycur.to(torch.float32)).to(torch.float16)
            y.index_copy_(0, idx_keep, blended)
    else:
        acc_len = valid_len[accept]
        off = torch.cumsum(acc_len, 0) - acc_len
        off_list = off.cpu().tolist()
        len_list = acc_len.cpu().tolist()
        for ci in range(len(gpu_ys)):
            y = gpu_ys[ci]
            for o, ln in zip(off_list, len_list):
                ii = idx_keep[o:o + ln]
                wi = w[o:o + ln]
                cont = conts[ci][o:o + ln]
                ycur = y.index_select(0, ii)
                blended = ((1.0 - wi) * cont.to(torch.float32)
                           + wi * ycur.to(torch.float32)).to(torch.float16)
                y.index_copy_(0, ii, blended)
    sv = torch.stack([accept.sum(), valid_len[accept].sum()]).detach().cpu().tolist()
    applied = int(sv[0])
    return {
        "fades_applied": applied,
        "fade_frames": int(sv[1]),
        "fades_skipped": int(E - applied),
    }


def _insert_mapping_arrays(plan, fade_enabled):
    """把 V2-frac insert 计划向量化成 GPU 填 q 所需的分段表 + fade 元数据。

    CPU 只做规则 NumPy 数组构造（无逐事件 Python 循环）；实际逐输出帧的
    q 计算/写入在 GPU 上完成。分段表保持与 CPU `_build_mapping` 相同的
    f32 两步舍入顺序：q = (n - f32(sub)) + f32(add)。
    """
    N = int(plan["N"])
    T = int(plan["T"])
    anchors = np.asarray(plan["anchors"], dtype=np.float64)
    periods = np.asarray(plan["periods"], dtype=np.float64)
    counts = np.asarray(plan["counts"], dtype=np.int64)
    gap_zero = np.asarray(plan["gap_zero_insert"], dtype=np.int64)
    gap_starts = np.asarray(plan["gap_starts"], dtype=np.int64)
    ins_idx = np.flatnonzero(counts)
    gap_idx = np.flatnonzero(gap_zero)
    K = int(ins_idx.size + gap_idx.size)
    if K == 0:
        ln = np.array([min(T, N)], dtype=np.int64)
        return (np.array([0], dtype=np.int64), ln,
                np.array([0.0], dtype=np.float32),
                np.array([0.0], dtype=np.float32),
                (np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64),
                 np.empty(0, dtype=np.float32), np.empty(0, dtype=np.float32)))

    ev_pos = np.concatenate([
        anchors[ins_idx], gap_starts[gap_idx].astype(np.float64)])
    ev_kind = np.concatenate([
        np.ones(ins_idx.size, dtype=np.int8),
        np.zeros(gap_idx.size, dtype=np.int8)])
    ev_p = np.concatenate([
        periods[ins_idx], np.zeros(gap_idx.size, dtype=np.float64)])
    ev_cnt = np.concatenate([counts[ins_idx], gap_zero[gap_idx]])
    order = np.lexsort((ev_kind, ev_pos))
    ev_pos = ev_pos[order]
    ev_kind = ev_kind[order]
    ev_p = ev_p[order]
    ev_cnt = ev_cnt[order]

    d = np.where(ev_kind == 1, ev_cnt.astype(np.float64) * ev_p,
                 ev_cnt.astype(np.float64))
    pref_before = np.empty(K, dtype=np.float64)
    pref_before[0] = 0.0
    if K > 1:
        np.cumsum(d[:-1], out=pref_before[1:])
    total_d = float(pref_before[-1] + d[-1])
    prev_pos = np.empty(K, dtype=np.float64)
    prev_pos[0] = 0.0
    if K > 1:
        prev_pos[1:] = ev_pos[:-1]
    ev_next = np.empty(K, dtype=np.float64)
    ev_next[:-1] = ev_pos[1:]
    ev_next[-1] = float(N)

    out_nat_start = prev_pos + pref_before
    out_nat_end = ev_pos + pref_before
    nat_start = np.ceil(out_nat_start).astype(np.int64)
    nat_end = np.ceil(out_nat_end).astype(np.int64)
    nat_len = nat_end - nat_start
    nat_sub = (out_nat_start - prev_pos).astype(np.float32)
    # CPU _fill_nat 只做一次减法 q = n - f32(o0 - s0)，不再加 s0。
    nat_add = np.zeros(K, dtype=np.float32)

    ins_ev = np.flatnonzero(ev_kind == 1)
    cnt_ins = ev_cnt[ins_ev]
    total_copies = int(cnt_ins.sum())
    if total_copies > 0:
        rep_cnt = cnt_ins
        base_starts = ev_pos[ins_ev] + pref_before[ins_ev]
        rep_starts = np.repeat(base_starts, rep_cnt)
        rep_p = np.repeat(ev_p[ins_ev], rep_cnt)
        rep_pos = np.repeat(ev_pos[ins_ev], rep_cnt)
        rep_next = np.repeat(ev_next[ins_ev], rep_cnt)
        rep_ins_ev = np.repeat(np.arange(ins_ev.size, dtype=np.int64), rep_cnt)
        cum = np.cumsum(rep_cnt)
        base_j = np.repeat(cum - rep_cnt, rep_cnt)
        j = np.arange(total_copies, dtype=np.int64) - base_j
        o = rep_starts + j * rep_p
        c_start = np.ceil(o).astype(np.int64)
        c_end = np.ceil(o + rep_p).astype(np.int64)
        c_len = c_end - c_start
        c_sub = o.astype(np.float32)
        c_add = rep_pos.astype(np.float32)
        F = np.maximum(1, np.rint(rep_p / 4.0).astype(np.int64))
        fm = F >= 2
        fade_n0 = c_start[fm]
        fade_F = F[fm]
        fade_delta = rep_p[fm].astype(np.float32)
        rep_cnt_per_copy = rep_cnt[rep_ins_ev]
        fade_next = np.where(
            j[fm] < (rep_cnt_per_copy[fm] - 1),
            rep_pos[fm] + rep_p[fm], rep_next[fm]).astype(np.float32)
    else:
        c_start = np.empty(0, dtype=np.int64)
        c_len = np.empty(0, dtype=np.int64)
        c_sub = np.empty(0, dtype=np.float32)
        c_add = np.empty(0, dtype=np.float32)
        fade_n0 = np.empty(0, dtype=np.int64)
        fade_F = np.empty(0, dtype=np.int64)
        fade_delta = np.empty(0, dtype=np.float32)
        fade_next = np.empty(0, dtype=np.float32)

    out_final = ev_pos[-1] + total_d
    fin_start = np.array([int(np.ceil(out_final))], dtype=np.int64)
    fin_len = np.array(
        [int(np.ceil(float(N) + total_d)) - int(np.ceil(out_final))],
        dtype=np.int64)
    fin_sub = np.array(
        [np.float32(out_final - ev_pos[-1])], dtype=np.float32)
    fin_add = np.array([0.0], dtype=np.float32)

    seg_start = np.concatenate([nat_start, c_start, fin_start])
    seg_len = np.concatenate([nat_len, c_len, fin_len])
    seg_sub = np.concatenate([nat_sub, c_sub, fin_sub])
    seg_add = np.concatenate([nat_add, c_add, fin_add])
    keep = (seg_len > 0) & (seg_start >= 0) & (seg_start < T)
    seg_start = seg_start[keep]
    seg_len = np.minimum(seg_len[keep], T - seg_start)
    seg_sub = seg_sub[keep]
    seg_add = seg_add[keep]
    keep_len = seg_len > 0
    return (np.ascontiguousarray(seg_start[keep_len]),
            np.ascontiguousarray(seg_len[keep_len]),
            np.ascontiguousarray(seg_sub[keep_len]),
            np.ascontiguousarray(seg_add[keep_len]),
            (np.ascontiguousarray(fade_n0), np.ascontiguousarray(fade_F),
             np.ascontiguousarray(fade_delta),
             np.ascontiguousarray(fade_next)))


def render_insert_plan_gpu(channels, plan, fade_enabled, taps, phases, beta,
                           chunk=GPU_INTERP_CHUNK):
    """GPU 版 insert 映射 + 分数延迟渲染 + fade（不先在 CPU 构造 q）。

    仅用于 plan kind == "insert" 的 veryslow 浮点 q 路径；delete 仍由
    CPU `_build_mapping` 构造 q 后交给 render_channels_fractional_gpu。
    """
    torch, device = _require_cuda()
    channels = [np.ascontiguousarray(ch, dtype=np.float16)
                for ch in np.atleast_1d(channels)]
    if not channels:
        raise ValueError("at least one channel is required")
    if any(ch.ndim != 1 for ch in channels):
        raise ValueError("render_insert_plan_gpu expects 1-D channels")
    n = int(channels[0].size)
    if any(int(ch.size) != n for ch in channels):
        raise ValueError("channels must have the same length")
    T = int(plan["T"])
    taps = int(taps)
    phases = int(phases)
    half = taps // 2
    pad_left = half - 1
    pad_right = half
    from ..core.v2_frac import _phase_table
    tab_t = torch.from_numpy(
        np.ascontiguousarray(_phase_table(taps, phases, float(beta)),
                             dtype=np.float32)).to(device)
    (seg_start_np, seg_len_np, seg_sub_np, seg_add_np,
     fade_np) = _insert_mapping_arrays(plan, bool(fade_enabled))
    seg_total = int(seg_len_np.sum())
    with torch.no_grad():
        q_t = _build_insert_q_gpu(
            seg_start_np, seg_len_np, seg_sub_np, seg_add_np, T, torch, device,
            total=seg_total)
        xpads = []
        for ch in channels:
            xt = torch.from_numpy(ch).to(device).to(torch.float16).to(torch.float32)
            xpads.append(torch.nn.functional.pad(xt, (pad_left, pad_right)))
        gpu_ys = _interpolate_cuda(xpads, q_t, tab_t, n, half, phases, chunk, torch)
        f_n0, f_F, f_delta, f_next = fade_np
        if f_n0.size:
            stats = _apply_fades_cuda(
                gpu_ys, xpads, q_t, tab_t, n, half, phases, chunk,
                torch, device, fade_np, T, known_disjoint=True)
        else:
            stats = {"fades_applied": 0, "fade_frames": 0, "fades_skipped": 0}
        ys = _gpu_ys_to_numpy(gpu_ys, torch)
    with _COUNTERS_LOCK:
        _COUNTERS["gpu_render_calls"] += 1
        _COUNTERS["gpu_fade_segments"] += int(stats["fades_applied"])
    return ys, stats


def _gpu_ys_to_numpy(gpu_ys, torch):
    """单次 D2H 取回声道结果（2 声道先 stack，减少一次同步）。"""
    if len(gpu_ys) == 1:
        arr = gpu_ys[0].detach().cpu().numpy()
        return [np.ascontiguousarray(arr, dtype=np.float16)]
    arr = torch.stack(gpu_ys, dim=1).detach().cpu().numpy()
    return [np.ascontiguousarray(arr[:, i], dtype=np.float16)
            for i in range(arr.shape[1])]


def _build_insert_q_gpu(seg_start_np, seg_len_np, seg_sub_np, seg_add_np,
                        T, torch, device, total=None):
    q_t = torch.full((T,), float("nan"), dtype=torch.float32, device=device)
    if seg_start_np.size:
        st = torch.from_numpy(seg_start_np).to(device)
        ln = torch.from_numpy(seg_len_np).to(device)
        if total is None:
            total = int(ln.sum().item())
        off = torch.cumsum(ln, 0) - ln
        nframe = (torch.repeat_interleave(st, ln)
                  + torch.arange(total, dtype=torch.long, device=device)
                  - torch.repeat_interleave(off, ln))
        sub = torch.repeat_interleave(
            torch.from_numpy(seg_sub_np).to(device), ln)
        add = torch.repeat_interleave(
            torch.from_numpy(seg_add_np).to(device), ln)
        vals = (nframe.to(torch.float32) - sub) + add
        q_t.index_copy_(0, nframe, vals)
    return q_t


def render_channels_fractional_gpu(channels, q, fades, taps, phases, beta,
                                   chunk=GPU_INTERP_CHUNK):
    """与 v2_frac._render_channels 对齐的 GPU 版本（仅浮点 q / veryslow）。

    参数：
      channels: 1–2 条一维数组（CPU，f16/f32 均可，内部按 CPU 口径转 f16）
      q: CPU float32/float64 一维数组，长度 T；NaN 视为补零
      fades: 与 CPU _build_mapping 相同的列表 [(n0,F,delta,next_pos), ...]
      taps/phases/beta: 当前档位参数，必须与 CPU 路径显式一致
    返回 (ys, stats)：ys 为 f16 NumPy 数组列表（长度 T），stats 键与 CPU 相同。
    """
    torch, device = _require_cuda()
    channels = [np.ascontiguousarray(ch, dtype=np.float16)
                for ch in np.atleast_1d(channels)]
    if not channels:
        raise ValueError("at least one channel is required")
    if any(ch.ndim != 1 for ch in channels):
        raise ValueError("render_channels_fractional_gpu expects 1-D channels")
    n = int(channels[0].size)
    if any(int(ch.size) != n for ch in channels):
        raise ValueError("channels must have the same length")
    q_arr = np.asarray(q, dtype=np.float32)
    if q_arr.ndim != 1:
        raise ValueError("render_channels_fractional_gpu expects a 1-D q")
    q_np = np.ascontiguousarray(q_arr)
    T = int(q_np.size)
    taps = int(taps)
    phases = int(phases)
    half = taps // 2
    pad_left = half - 1
    pad_right = half
    # 复用 CPU 的相位表缓存，保证权重逐元素相同。
    from ..core.v2_frac import _phase_table
    tab_t = torch.from_numpy(
        np.ascontiguousarray(_phase_table(taps, phases, float(beta)),
                             dtype=np.float32)).to(device)
    with torch.no_grad():
        q_t = torch.from_numpy(q_np).to(device)
        # CPU 输入是 f16 存储；这里先转 f16 后再无损提升为 f32，等价于
        # NumPy 中 f16 数组与 f32 相位权重相乘时逐元素提升。
        xpads = []
        for ch in channels:
            xt = torch.from_numpy(ch).to(device).to(torch.float16).to(torch.float32)
            xpads.append(torch.nn.functional.pad(xt, (pad_left, pad_right)))
        gpu_ys = _interpolate_cuda(xpads, q_t, tab_t, n, half, phases, chunk, torch)

        stats = {"fades_applied": 0, "fade_frames": 0, "fades_skipped": 0}
        if fades:
            stats = _apply_fades_cuda(
                gpu_ys, xpads, q_t, tab_t, n, half, phases, chunk,
                torch, device, fades, T)
        ys = _gpu_ys_to_numpy(gpu_ys, torch)
    with _COUNTERS_LOCK:
        _COUNTERS["gpu_render_calls"] += 1
        _COUNTERS["gpu_fade_segments"] += int(stats["fades_applied"])
    return ys, stats


def fft_cleanup_gpu(x, lo, hi, fs, cache=None, order=4):
    """GPU 版 v18._fft_cleanup_cpu_cached（速度原型；不缓存 GPU gain）。

    数值路径与 CPU 参考对齐：
    - 滤波器设计沿用 v18._v18_cleanup_sos_and_edge（scipy.butter）；
    - 奇镜像延拓、pad 长度、next_fast_len(real=True) 与 CPU 相同；
    - |H_sos|^2 用与 v18._v18_cleanup_gain_cos 相同的余弦实值 Horner
      式在 GPU float64 上构造，再以 float32 乘 rfft 结果；
    - FFT 在 GPU complex64 上执行，结果按 f16 输入口径转回 float16。
    ``cache`` 参数仅为签名兼容保留；本轮不做 GPU 显存缓存/池化。
    """
    torch, device = _require_cuda()
    from scipy import fft as _sfft
    from ..core import v18

    x_in = np.asarray(x)
    is16 = (x_in.dtype == np.float16)
    x32 = np.asarray(x_in, dtype=np.float32)
    total = int(x32.size)
    order = int(order)
    sos, edge = v18._v18_cleanup_sos_and_edge(lo, hi, fs, order=order)
    if sos is None or edge == 0 or total < 64:
        with _COUNTERS_LOCK:
            _COUNTERS["gpu_cleanup_fallbacks"] += 1
        return (x_in if is16 else x32), {
            "filtered": False, "edge": int(edge), "fft_len": total,
            "gpu": False}
    pad = min(max(int(edge), 4096), max(0, total // 4))
    prefix = np.float32(2.0) * x32[0] - x32[1:pad + 1][::-1]
    suffix = np.float32(2.0) * x32[-1] - x32[-(pad + 1):-1][::-1]
    padded = np.concatenate((prefix, x32, suffix)).astype(np.float32, copy=False)
    nfft = int(_sfft.next_fast_len(int(padded.size), real=True))
    M = nfft // 2 + 1
    rows = np.asarray(sos, dtype=np.float64)
    coefs = []
    for row in rows:
        b0, b1, b2, a0, a1, a2 = map(float, row)
        mb0 = b0 * b0 + b1 * b1 + b2 * b2 - 2.0 * b0 * b2
        mb1 = 2.0 * (b0 * b1 + b1 * b2)
        mb2 = 4.0 * b0 * b2
        ma0 = a0 * a0 + a1 * a1 + a2 * a2 - 2.0 * a0 * a2
        ma1 = 2.0 * (a0 * a1 + a1 * a2)
        ma2 = 4.0 * a0 * a2
        coefs.append((mb0, mb1, mb2, ma0, ma1, ma2))
    with torch.no_grad():
        padded_t = torch.from_numpy(padded).to(device)
        w = torch.arange(M, dtype=torch.float64, device=device) * (
            2.0 * math.pi / float(nfft))
        cs = torch.cos(w)
        gb = torch.ones(M, dtype=torch.float64, device=device)
        for mb0, mb1, mb2, ma0, ma1, ma2 in coefs:
            nb = (mb2 * cs + mb1) * cs + mb0
            db = (ma2 * cs + ma1) * cs + ma0
            db = torch.clamp_min(db, 1e-300)
            gb = gb * (nb / db)
        gain = gb.to(torch.float32)
        spec = torch.fft.rfft(padded_t, n=nfft) * gain
        y = torch.fft.irfft(spec, n=nfft)[pad:pad + total].to(torch.float32)
        if is16:
            y = y.to(torch.float16)
        out = y.detach().cpu().numpy()
    with _COUNTERS_LOCK:
        _COUNTERS["gpu_cleanup_calls"] += 1
    return out, {
        "filtered": True, "edge": int(edge), "fft_len": int(nfft),
        "pad": int(pad), "pad_kind": "odd_reflection", "gpu": True,
    }
