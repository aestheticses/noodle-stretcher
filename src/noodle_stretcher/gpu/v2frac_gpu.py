# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""V2-frac 可选 GPU 加速：替换分数延迟 sinc 渲染/接缝淡化与逐带 cleanup FFT。

定位（2026-12-28 第一轮速度原型）：
- CPU 仍是默认与参考实现；本模块仅在显式 device="gpu" 时延迟导入 torch。
- CPU 侧仍负责左声道事件规划与共享浮点映射 q 的构建（保留
  per_band_left_fractional_plan_shared_by_right 语义）；GPU 只执行对每个输出
  样本独立的带限 sinc 读取、互补升余弦 fade，以及逐带独立、可批处理的
  cleanup FFT。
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
import threading

import numpy as np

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
            "请求 --device gpu，但当前 PyTorch 无可用 CUDA（torch=%s, "
            "torch.version.cuda=%s）。CPU 仍是默认路径；请装好可选 GPU "
            "依赖或改用 --device cpu。" % (torch.__version__, torch.version.cuda))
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
    offs = torch.arange(-half + 1, half + 1, dtype=torch.long,
                        device=q_t.device)
    for c0 in range(0, m, chunk):
        c1 = min(m, c0 + chunk)
        qch = q_safe[c0:c1]
        vch = valid[c0:c1]
        ib = torch.floor(qch).to(torch.long).clamp_(0, n - 1)
        pf = (qch - ib.to(torch.float32)) * float(phases)
        p0 = torch.floor(pf).to(torch.long).clamp_(0, phases - 1)
        tp = pf - p0.to(torch.float32)
        base = ib + pad_left
        # CPU 以 1<<18 为一个 chunk 检查 tp 是否全零；这里同粒度复现。
        zero_tp = (torch.count_nonzero(tp).item() == 0)
        # 一次构造 [L, taps] 的 gather 矩阵并用张量归约求和（GPU 上比
        # 32 次逐 tap kernel 发射快得多）。归约顺序与 CPU 逐 tap 累加不同，
        # 仅有 f32 末位差异；输出仍按 f16 存储边界写回。
        idx = base.unsqueeze(1) + offs.unsqueeze(0)
        if zero_tp:
            w = tab_t[p0]
        else:
            omt = (1.0 - tp).unsqueeze(1)
            w = tab_t[p0] * omt + tab_t[p0 + 1] * tp.unsqueeze(1)
        for ci in range(nc):
            xg = xpads[ci].index_select(0, idx.reshape(-1)).reshape(idx.shape)
            acc = torch.sum(w * xg, dim=1)
            acc = torch.where(vch, acc, torch.zeros_like(acc))
            outs[ci][c0:c1] = acc.to(torch.float16)
    return outs


def render_channels_fractional_gpu(channels, q, fades, taps, phases, beta,
                                   chunk=1 << 18):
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
        qcs = []
        wins = []
        n0s = []
        if fades:
            for (n0, F, delta, next_pos) in fades:
                n0 = int(n0)
                if n0 >= T or n0 < 0:
                    stats["fades_skipped"] += 1
                    continue
                F_eff = min(int(F), T - n0)
                if F_eff < 2:
                    stats["fades_skipped"] += 1
                    continue
                seg = q_np[n0:n0 + F_eff]
                if delta >= 0.0:
                    qa_ok = (np.isfinite(seg) & (seg < next_pos)
                             & (seg + delta <= n - 1))
                else:
                    qa_ok = (np.isfinite(seg) & (seg < next_pos)
                             & (seg + delta >= 0.0))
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
                n0s.append(n0)
                stats["fades_applied"] += 1
                stats["fade_frames"] += F_eff
            if qcs:
                qc_all = torch.from_numpy(
                    np.concatenate(qcs).astype(np.float32, copy=False)).to(device)
                conts = _interpolate_cuda(
                    xpads, qc_all, tab_t, n, half, phases, chunk, torch)
                # 逐段重建下标，同时检查是否互不重叠。现有映射生成的 fade
                # 互不重叠（insert 在副本末尾、间隔 p；delete 在保留段开头
                # 且在下一删除/自然段前截断）；只有外部自定义 fades 才可能重叠。
                idx_np = np.concatenate([
                    n0 + np.arange(int(w.size), dtype=np.int64)
                    for n0, w in zip(n0s, wins)])
                order = sorted(range(len(n0s)),
                               key=lambda k: (n0s[k], int(wins[k].size)))
                overlap = False
                last_end = -1
                for k in order:
                    if n0s[k] < last_end:
                        overlap = True
                        break
                    last_end = n0s[k] + int(wins[k].size)
                idx_all = torch.from_numpy(idx_np).to(device)
                w_all = torch.from_numpy(
                    np.concatenate(wins).astype(np.float32, copy=False)).to(device)
                for ci in range(len(channels)):
                    if not overlap:
                        y = gpu_ys[ci]
                        # qc_all 与 idx_all 按同一 fade 顺序拼接，conts[ci]
                        # 的第 k 个样本就对应 idx_all[k] 这个输出位置。
                        cont = conts[ci]
                        ycur = y.index_select(0, idx_all)
                        blended = ((1.0 - w_all) * cont.to(torch.float32)
                                   + w_all * ycur.to(torch.float32)).to(torch.float16)
                        y.index_copy_(0, idx_all, blended)
                    else:
                        # 重叠时按 CPU 的顺序覆盖语义逐段处理。
                        y = gpu_ys[ci]
                        off = 0
                        for n0, w in zip(n0s, wins):
                            F_eff = int(w.size)
                            cont = conts[ci][off:off + F_eff]
                            ii = torch.from_numpy(idx_np[off:off + F_eff]).to(device)
                            off += F_eff
                            wg = torch.from_numpy(w).to(device)
                            ycur = y.index_select(0, ii)
                            blended = ((1.0 - wg) * cont.to(torch.float32)
                                       + wg * ycur.to(torch.float32)).to(torch.float16)
                            y.index_copy_(0, ii, blended)
        ys = [y.detach().cpu().numpy().astype(np.float16, copy=False)
              for y in gpu_ys]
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
