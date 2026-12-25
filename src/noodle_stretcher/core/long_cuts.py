#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""长文件分段的低响度剪口规划器（不渲染音频）。

用户设计（2026-12-25）：
  第一个目标=120秒；此后每个目标=上一个实际剪口+120秒（递推，不是固定网格）
       -> 先看目标为中心的60秒窗（±30秒），找最低RMS的1秒粗窗（期望<-18dBFS）
       -> 若该60秒没有达标的粗窗，就改看紧接着的下一个60秒（不再继续延后）
       -> 在该粗窗里面找最低RMS的0.2秒细窗（期望<-30dBFS）
       -> 在细窗内找跨0点的采样边界，并记录以该点为中心的短重叠交叉淡化区间。

口径：双声道合并平均功率的RMS dBFS（单声道同式）。这是实现最简单、可复现的
能量口径，不等同于LUFS，也不做人耳频响加权。只写入分段计划，不修改音频。
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import soundfile as sf


DEFAULTS = {
    "interval_s": 120.0,       # 首目标=间隔；此后目标=上个实际剪口+间隔（递推）
    "search_s": 60.0,          # 搜索窗长度；首个窗口以目标为中心（±30秒）
    "hop_s": 0.01,             # RMS统计帧移
    "coarse_window_s": 1.0,    # 粗低响度窗
    "coarse_threshold_db": -18.0,
    "fine_window_s": 0.2,      # 粗窗内再找的细低响度窗
    "fine_threshold_db": -30.0,
    "head_guard_s": 10.0,      # 首部保护
    "tail_guard_s": 20.0,      # 尾部保护（不从最后20秒里切）
    "min_spacing_s": 60.0,     # 与上一剪口的最小间距
    "xfade_ms": 20.0,          # 剪口周围短重叠/等功率淡化总长度
}


def _hop_energy(path):
    """流式读取，返回每个hop的平均功率（双声道先平方再平均）。"""
    info = sf.info(str(path))
    fs = int(info.samplerate)
    n = int(info.frames)
    nch = int(info.channels)
    if nch not in (1, 2):
        raise ValueError("长文件当前只支持1/2声道")
    hop = max(1, int(round(DEFAULTS["hop_s"] * fs)))
    hops = n // hop
    out = np.empty(hops, dtype=np.float64)
    pos = 0
    at = 0
    # 每次读1000个hop（约10秒），内存固定；最后不足一个hop的尾巴不参与RMS。
    with sf.SoundFile(str(path)) as f:
        while pos + hop <= n:
            want = min(hop * 1000, ((n - pos) // hop) * hop)
            a = f.read(want, dtype="float64", always_2d=True)
            m = a.shape[0] // hop
            if m <= 0:
                break
            blocks = a[:m * hop].reshape(m, hop, nch)
            out[at:at + m] = np.mean(blocks * blocks, axis=(1, 2))
            at += m
            pos += m * hop
            if m < 1000:
                break
    return out[:at], fs, n, hop


def _rolling_db(hop_e, wH):
    if len(hop_e) < wH:
        return np.empty(0, dtype=np.float64)
    cs = np.concatenate(([0.0], np.cumsum(hop_e, dtype=np.float64)))
    mean_power = (cs[wH:] - cs[:-wH]) / float(wH)
    return 10.0 * np.log10(np.maximum(mean_power, 1e-30))


def _best_start(db, lo, hi):
    """[lo,hi)为候选窗起点索引；返回RMS最低的起点索引。"""
    lo = max(0, int(lo))
    hi = min(len(db), int(hi))
    if hi <= lo:
        return None
    return lo + int(np.argmin(db[lo:hi]))


def _mid_and_channels(path, start, frames, nch):
    with sf.SoundFile(str(path)) as f:
        f.seek(int(start))
        a = f.read(int(frames), dtype="float64", always_2d=True)
    if nch == 1:
        return a[:, 0], a
    return (a[:, 0] + a[:, 1]) * 0.5, a


def _near_zero_cross(path, start, end, nch):
    """在[start,end)内找mid=(L+R)/2的跨0采样边界，取离细窗中心最近的。

    跨0边界i表示 mid[i-1]与mid[i]异号（或任一端恰为0）。返回的cut是右段
    第一个样本索引，即左段为[...,cut)。完全没有过0时退化为|mid|最小的位置。
    """
    center = (int(start) + int(end)) // 2
    pad = 1
    lo = max(0, int(start) - pad)
    hi = int(end) + pad
    mid, a = _mid_and_channels(path, lo, hi - lo, nch)
    if len(mid) == 0:
        return center, False, 1e9
    cross = []
    for i in range(1, len(mid)):
        a0, a1 = mid[i - 1], mid[i]
        if a0 == 0.0 or a1 == 0.0 or (a0 < 0.0 < a1) or (a1 < 0.0 < a0):
            sample_idx = lo + i
            if int(start) <= sample_idx < int(end):
                cross.append(sample_idx)
    if cross:
        cut = min(cross, key=lambda i: (abs(i - center), i))
        return int(cut), True, float(abs(mid[cut - lo]))
    mid_abs = np.abs(mid)
    valid = (np.arange(len(mid)) + lo >= int(start)) & (np.arange(len(mid)) + lo < int(end))
    if np.any(valid):
        idxs = np.nonzero(valid)[0]
        j = idxs[int(np.argmin(mid_abs[idxs]))]
        return int(lo + j), False, float(mid_abs[j])
    return center, False, 1e9


def plan_long_cuts(path, **overrides):
    """返回剪口计划dict。阈值/窗口全部可覆盖，默认按用户确认的简单RMS规则。"""
    p = dict(DEFAULTS)
    p.update(overrides)
    path = str(path)
    info = sf.info(path)
    dur = info.frames / float(info.samplerate)
    energies, fs, nframes, hop = _hop_energy(path)
    hop_s = hop / float(fs)
    wC = max(1, int(round(float(p["coarse_window_s"]) / hop_s)))
    wF = max(1, int(round(float(p["fine_window_s"]) / hop_s)))
    dbC = _rolling_db(energies, wC)
    dbF = _rolling_db(energies, wF)
    if wF > wC:
        raise ValueError("fine_window_s不能大于coarse_window_s")
    tail_limit = dur - float(p["tail_guard_s"])
    head_limit = float(p["head_guard_s"])
    cuts = []
    prev_cut = -1e30
    nominal = float(p["interval_s"])
    while nominal < dur:
        # 首目标=interval；后续目标从上一个实际剪口递推 +interval。
        windows = []
        for retry in range(2):
            # 首个60秒窗以目标为中心；若没达标，换到紧接其后的下一个60秒。
            ws = nominal - 0.5 * float(p["search_s"]) + retry * float(p["search_s"])
            we = ws + float(p["search_s"])
            ws_eff = max(ws, head_limit, prev_cut + float(p["min_spacing_s"]))
            we_eff = min(we, tail_limit)
            windows.append((ws, we, ws_eff, we_eff))
        chosen = None
        retried = False
        for wi, (ws, we, wse, wee) in enumerate(windows):
            if wee - wse < float(p["coarse_window_s"]):
                continue
            s_lo = int(math.ceil(wse / hop_s))
            s_hi = int(math.floor((wee - float(p["coarse_window_s"])) / hop_s)) + 1
            jc = _best_start(dbC, s_lo, s_hi)
            if jc is None:
                continue
            coarse_db = float(dbC[jc])
            coarse_ok = coarse_db < float(p["coarse_threshold_db"])
            if wi == 0 and not coarse_ok:
            # 中心60秒没达到-18：换到紧接的下一个60秒；不继续向后延。
                retried = True
                continue
            chosen = (wi, ws, we, wse, wee, jc, coarse_db, coarse_ok)
            break
        if chosen is None:
            # 第二个窗口也不可用：退回第一个窗口中能量最低的粗窗并标记未达标。
            ws, we, wse, wee = windows[0]
            if wee - wse >= float(p["coarse_window_s"]):
                s_lo = int(math.ceil(wse / hop_s))
                s_hi = int(math.floor((wee - float(p["coarse_window_s"])) / hop_s)) + 1
                jc = _best_start(dbC, s_lo, s_hi)
                if jc is not None:
                    chosen = (0, ws, we, wse, wee, jc, float(dbC[jc]), False)
        if chosen is not None:
            wi, ws, we, wse, wee, jc, coarse_db, coarse_ok = chosen
            coarse_start = jc * hop
            coarse_end = coarse_start + wC * hop
            f_hi = jc + (wC - wF) + 1
            jf = _best_start(dbF, jc, f_hi)
            fine_start = jf * hop
            fine_end = fine_start + wF * hop
            fine_db = float(dbF[jf])
            fine_ok = fine_db < float(p["fine_threshold_db"])
            cut, zero_ok, abs_mid = _near_zero_cross(path, fine_start, fine_end, int(info.channels))
            xf = max(2, int(round(float(p["xfade_ms"]) * 1e-3 * fs)))
            left = xf // 2
            right = xf - left
            # cut是右段第一个样本；以cut为中心的前后重叠区间。
            x0 = max(0, int(cut) - left)
            x1 = min(int(nframes), int(cut) + right)
            rec = {
                "index": len(cuts) + 1,
                "nominal_s": float(nominal),
                "window_s": [float(ws), float(wse), float(wee)],
                "used_retry_window": bool(wi > 0),
                "retried_after_failed_threshold": bool(retried),
                "coarse_s": [float(coarse_start / fs), float(coarse_end / fs)],
                "coarse_db": round(coarse_db, 4), "coarse_threshold_ok": bool(coarse_ok),
                "fine_s": [float(fine_start / fs), float(fine_end / fs)],
                "fine_db": round(fine_db, 4), "fine_threshold_ok": bool(fine_ok),
                "zero_cross_sample": int(cut), "zero_cross_s": round(float(cut / fs), 6),
                "zero_cross_ok": bool(zero_ok), "abs_mid_at_cut": float(abs_mid),
                "xfade_samples": int(xf), "xfade_s": [float(x0 / fs), float(x1 / fs)],
            }
            cuts.append(rec)
            prev_cut = float(cut) / float(fs)
            nominal = prev_cut + float(p["interval_s"])
        else:
            # 理论上只有目标已越过尾部保护时才走到这里。
            break
    return {"input": path, "fs": int(fs), "frames": int(nframes), "duration_s": float(dur),
            "params": p, "cuts": cuts}


def main(argv=None):
    ap = argparse.ArgumentParser(description="低响度区域剪口规划（只分析，不改音频）")
    ap.add_argument("input")
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--interval-s", type=float, default=DEFAULTS["interval_s"])
    ap.add_argument("--search-s", type=float, default=DEFAULTS["search_s"])
    ap.add_argument("--coarse-db", type=float, default=DEFAULTS["coarse_threshold_db"])
    ap.add_argument("--fine-db", type=float, default=DEFAULTS["fine_threshold_db"])
    ap.add_argument("--coarse-window-s", type=float, default=DEFAULTS["coarse_window_s"])
    ap.add_argument("--fine-window-s", type=float, default=DEFAULTS["fine_window_s"])
    ap.add_argument("--head-guard-s", type=float, default=DEFAULTS["head_guard_s"])
    ap.add_argument("--tail-guard-s", type=float, default=DEFAULTS["tail_guard_s"])
    ap.add_argument("--min-spacing-s", type=float, default=DEFAULTS["min_spacing_s"])
    ap.add_argument("--xfade-ms", type=float, default=DEFAULTS["xfade_ms"])
    a = ap.parse_args(argv)
    kw = {"interval_s": a.interval_s, "search_s": a.search_s,
          "coarse_threshold_db": a.coarse_db, "fine_threshold_db": a.fine_db,
          "coarse_window_s": a.coarse_window_s, "fine_window_s": a.fine_window_s,
          "head_guard_s": a.head_guard_s, "tail_guard_s": a.tail_guard_s,
          "min_spacing_s": a.min_spacing_s, "xfade_ms": a.xfade_ms}
    out = plan_long_cuts(a.input, **kw)
    if a.json_out:
        Path(a.json_out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[longcuts] %s %.1fs fs=%d frames=%d cuts=%d" %
          (a.input, out["duration_s"], out["fs"], out["frames"], len(out["cuts"])), flush=True)
    for c in out["cuts"]:
        print("  cut %d: nominal=%.1fs coarse[%s] %.2fdB ok=%s; fine[%s] %.2fdB ok=%s; "
              "zero=%s %.6fs ok=%s; xfade=[%.3f,%.3f]s%s%s" %
              (c["index"], c["nominal_s"],
               "/".join("%.2f" % x for x in c["coarse_s"]), c["coarse_db"], c["coarse_threshold_ok"],
               "/".join("%.2f" % x for x in c["fine_s"]), c["fine_db"], c["fine_threshold_ok"],
               c["zero_cross_sample"], c["zero_cross_s"], c["zero_cross_ok"],
               c["xfade_s"][0], c["xfade_s"][1],
               " RETRY_WINDOW" if c["used_retry_window"] else "",
               " BELOW_THRESHOLD" if not (c["coarse_threshold_ok"] and c["fine_threshold_ok"]) else ""), flush=True)


if __name__ == "__main__":
    main()
