#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""V17 CPU tiled 实验室：2 前置 + 4 分解 + 4 瓦片，默认内存payload/raw栈。

本模块不改正式后端。只有 1/2 声道；固定H46边界合并1+2、3+4后为44活动带，R、p与正式同源。
每个瓦片都是约 tile_seconds 秒输入的小payload；整带只在分解线程里短暂存在。
默认io_mode="direct"：小payload只复制xs后直接作为瓦片任务参数，raw数组由future
回传，不经全局内存栈。io_mode="disk"保留为对照（λ<1暂自动回退disk）。
默认decomp_mode="fused2"：2个分解线程先做两声道前置，再继续做全部频带；无独立前置池。
默认15秒瓦片、6瓦片线程、FFT掩码分解（sosfiltfilt实验已否决并移除）。
"""
from __future__ import annotations

import gc
import json
import math
import os
import pickle
import sys
import threading
import time
import uuid
import weakref
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from fractions import Fraction
from pathlib import Path

for _name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
              "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ.setdefault(_name, "1")

import numpy as np
import soundfile as sf
from scipy import signal

from noodle_stretcher.core import v17


N_FRONT = 2
N_DECOMP = 4
N_TILE = 6
TILE_SECONDS = 15.0
# 固定H46边界从0Hz起的原带0+1合并为0–28.284Hz、原带2+3合并为28.284–56.568Hz：
# 删除原边界20Hz(索引1)、40Hz(索引3)，保留28.284/56.568Hz。总47带→45带，
# 其中0–28.284由低频互补支路处理，活动带上限随新表自动顺延。
MERGED_EDGE_INDICES = (1, 3)
# 分块生成Sigmoid掩码：每块约2MB，算完立即乘进复用的复数工作缓冲。
# 太小会放大NumPy调用/GIL交接，太大降低缓存收益；30秒扫描262144为折中。
MASK_BLOCK_BINS = 262144


def _normalize_cpu_affinity(value):
    """None不限制；支持[0,2,4,6]或'0,2,4,6'，返回升序逻辑CPU编号元组。"""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        vals = [int(x) for x in value.replace(";", ",").replace(" ", ",").split(",") if x != ""]
    elif isinstance(value, int):
        vals = [value]
    else:
        vals = [int(x) for x in value]
    if not vals:
        return None
    ncpu = os.cpu_count() or 0
    if any(x < 0 or x >= ncpu for x in vals):
        raise ValueError("cpu_affinity 逻辑CPU须在 0..%d：%r" % (ncpu - 1, vals))
    return tuple(sorted(set(vals)))


def _win_kernel32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t),
                                         ctypes.POINTER(ctypes.c_size_t)]
    k.GetProcessAffinityMask.restype = wintypes.BOOL
    k.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    k.SetProcessAffinityMask.restype = wintypes.BOOL
    return k, ctypes, wintypes


def _set_process_affinity(cpus):
    """Windows：限制整个进程（含之后创建的全部worker）到指定逻辑CPU，返回旧掩码。"""
    if sys.platform != "win32":
        raise RuntimeError("cpu_affinity 当前只实现了Windows路径")
    k, ctypes, wintypes = _win_kernel32()
    mask = sum(1 << int(x) for x in cpus)
    proc = k.GetCurrentProcess()
    old = ctypes.c_size_t(); system = ctypes.c_size_t()
    if not k.GetProcessAffinityMask(proc, ctypes.byref(old), ctypes.byref(system)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not k.SetProcessAffinityMask(proc, mask):
        raise ctypes.WinError(ctypes.get_last_error())
    return int(old.value)


def _restore_process_affinity(old_mask):
    if sys.platform != "win32":
        return
    k, ctypes, wintypes = _win_kernel32()
    if not k.SetProcessAffinityMask(k.GetCurrentProcess(), int(old_mask)):
        raise ctypes.WinError(ctypes.get_last_error())


def _normalize_thread_affinity(mapping):
    """角色亲和性。扁平列表=该角色共享的允许集合；嵌套列表=逐个worker单核。"""
    allowed_roles = {"decomp", "front", "tile", "other"}
    out = {}
    for role, value in mapping.items():
        if role not in allowed_roles:
            raise ValueError("cpu_affinity 角色必须是 %s" % sorted(allowed_roles))
        if (isinstance(value, (list, tuple)) and value
                and isinstance(value[0], (list, tuple))):
            per_worker = tuple(_normalize_cpu_affinity(v) for v in value)
            if any(not x for x in per_worker):
                raise ValueError("逐worker亲和性不能含空CPU列表")
            out[role] = per_worker
            continue
        cpus = _normalize_cpu_affinity(value)
        if cpus is not None:
            out[role] = cpus
    if not out:
        raise ValueError("cpu_affinity 角色映射不能为空")
    return out


def _set_current_thread_affinity(cpus):
    """只限制调用它的当前线程；返回旧mask。用于不同角色绑不同逻辑CPU。"""
    if sys.platform != "win32":
        raise RuntimeError("线程cpu_affinity当前只实现了Windows路径")
    k, ctypes, wintypes = _win_kernel32()
    k.GetCurrentThread.restype = wintypes.HANDLE
    k.SetThreadAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    k.SetThreadAffinityMask.restype = ctypes.c_size_t
    mask = sum(1 << int(x) for x in cpus)
    old = k.SetThreadAffinityMask(k.GetCurrentThread(), mask)
    if not old:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(old)


def _pin_worker_thread(rt, role):
    """每个worker线程首次执行任务时自主设置mask；只影响本线程，不改其他worker。"""
    mapping = getattr(rt, "thread_affinity", None)
    if not mapping:
        return
    spec = mapping.get(role)
    if spec is None and role in ("front", "tile"):
        spec = mapping.get("other")
    if spec is None:
        return
    name = threading.current_thread().name
    if spec and isinstance(spec[0], tuple):
        # 逐worker单核：v17-tile_0..5按序号拿各自的CPU，而不是共享整个池。
        idx = int(name.rsplit("_", 1)[1])
        if idx >= len(spec):
            raise ValueError("%s 的逐worker亲和性只有%d项，缺worker#%d"
                             % (role, len(spec), idx))
        cpus = spec[idx]
    else:
        cpus = spec
    with rt.lock:
        done_key = (name, role)
        if done_key in rt.thread_affinity_done:
            return
        rt.thread_affinity_done[done_key] = tuple(cpus)
    old = _set_current_thread_affinity(cpus)
    rt.event("thread_affinity", worker=name, role=role, allowed=list(cpus), old_mask=old)
PAYLOAD_VERSION = 1
STANDARD_BAND_FS = 48000.0

# 内存 tile 后端：一次只运行一个实验。payload 以完整小数组保存；raw 直接由瓦片
# future 返回，父线程在 cleanup 前按带收集。磁盘模式仍可用于复现与对照。
_TILE_IO = {"mode": "disk", "payloads": {}}


def _fixed_band_edges():
    """固定48kHz的H46边界，合并0–28.284与28.284–56.568两个低频带；最高带上限无上限。

    合并就是把两对带之间的内部边界删掉；剩下的边界仍来自同一张固定48k表。
    相邻宽度随后由band_transition_widths按新边界间距重算，带掩码仍互补。
    """
    edges = list(v17.band_edges(STANDARD_BAND_FS)[:-1]) + [float("inf")]
    return [e for i, e in enumerate(edges) if i not in MERGED_EDGE_INDICES]


def _rss_mib():
    """当前/峰值工作集，MiB；非 Windows 只返回当前 RSS 的近似。"""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            class _PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t),
                            ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t),
                            ("PeakPagefileUsage", ctypes.c_size_t)]
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            ctypes.windll.psapi.GetProcessMemoryInfo(
                ctypes.c_void_p(-1), ctypes.byref(pmc), pmc.cb)
            return pmc.WorkingSetSize / 1048576.0, pmc.PeakWorkingSetSize / 1048576.0
        except Exception:
            pass
    try:
        vals = Path("/proc/self/status").read_text().splitlines()
        rss = int(next(x for x in vals if x.startswith("VmRSS:")).split()[1]) / 1024.0
        hwm = int(next(x for x in vals if x.startswith("VmHWM:")).split()[1]) / 1024.0
        return rss, hwm
    except Exception:
        return 0.0, 0.0


class _Runtime:
    def __init__(self, run_dir):
        self.run_dir = Path(run_dir)
        self.t0 = time.perf_counter()
        self.cpu0 = time.process_time()
        self.lock = threading.Lock()
        self.events = []
        self.bands = {}
        self.final = {}
        self.decomp_results = []
        self.errors = []
        self.peak_rss = 0.0
        self.max_band_bytes = 0
        self.thread_affinity = None
        self.thread_affinity_done = {}
        self.band_in_power = {}

    def event(self, kind, **kw):
        now = time.perf_counter() - self.t0
        rss, peak = _rss_mib()
        with self.lock:
            self.peak_rss = max(self.peak_rss, rss, peak)
            item = {"t": round(now, 6), "event": kind, "rss_mib": round(rss, 3),
                    "peak_rss_mib": round(peak, 3)}
            item.update(kw)
            self.events.append(item)
        return item

    def sample(self):
        rss, peak = _rss_mib()
        with self.lock:
            self.peak_rss = max(self.peak_rss, rss, peak)


def _write_payload(path, obj):
    if _TILE_IO["mode"] == "direct":
        # 不进入任何全局栈：只复制与 band 共享的 xs，然后把小payload直接挂到任务参数。
        frozen = {}
        for k, v in obj.items():
            if k == "xs" and isinstance(v, np.ndarray):
                frozen[k] = np.array(v, dtype=v.dtype, order="C", copy=True)
            else:
                frozen[k] = v
        return frozen
    if _TILE_IO["mode"] == "memory":
        # 小瓦片必须独立于整带：xs 是 band 的 slice view，必须复制；其余计划数组
        # 都由计划器新分配（已压到 int32），无需再深复制一遍。
        frozen = {}
        for k, v in obj.items():
            if k == "xs" and isinstance(v, np.ndarray):
                frozen[k] = np.array(v, dtype=v.dtype, order="C", copy=True)
            else:
                frozen[k] = v
        _TILE_IO["payloads"][str(path)] = frozen
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        pickle.dump(obj, fh, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, path)


def _read_payload(path):
    if _TILE_IO["mode"] == "memory":
        return _TILE_IO["payloads"].pop(str(path))
    with open(path, "rb") as fh:
        obj = pickle.load(fh)
    if obj.get("version") != PAYLOAD_VERSION:
        raise RuntimeError("bad payload version: %s" % path)
    return obj


def _write_raw_tiles(arr, raw_dir, tile_frames):
    """退化带的直接输出切成小文件；不把整带交给瓦片线程。"""
    raw_dir = Path(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    records = []
    arr = np.asarray(arr, dtype="<f8")
    for i, s in enumerate(range(0, arr.size, max(1, int(tile_frames)))):
        part = np.ascontiguousarray(arr[s:s + int(tile_frames)], dtype="<f8")
        p = raw_dir / ("r%04d.f64" % i)
        part.tofile(str(p))
        records.append({"path": str(p), "out_len": int(part.size)})
    return records


def _choose_group_size(peaks, i, target_samples):
    remaining = int(peaks.size - 1 - i)
    k_max = remaining // 5
    threshold = int(peaks[i]) + int(np.ceil(target_samples))
    end_i = int(np.searchsorted(peaks, np.int64(threshold), side="left"))
    k_guess = int(round(float(end_i - i) / 5.0))
    candidates = {1, k_max}
    for d in (-2, -1, 0, 1, 2):
        candidates.add(min(k_max, max(1, k_guess + d)))
    def span_error(kk):
        return abs(int(peaks[i + 5 * kk]) - int(peaks[i]) - target_samples)
    return min(candidates, key=lambda kk: (span_error(kk), kk))


def _plan_v17_payloads(band, n, fs, ratio, tile_seconds, out_dir, raw_prefix):
    """V17 金标准 1.2 组的全局计划，按整组边界切小瓦片。"""
    target = int(round(ratio * n))
    tile_out_frames = int(round(ratio * float(tile_seconds) * float(fs)))
    peaks = signal.find_peaks(band)[0].astype(np.int64, copy=False)
    if peaks.size < 2:
        return _plan_linear_payloads(band, target, tile_seconds, fs, ratio, out_dir)

    target_samples = float(v17.TARGET_BATCH_SECONDS) * float(fs)
    groups = []
    i = 0
    while int(peaks.size - 1 - i) >= 5:
        best_k = _choose_group_size(peaks, i, target_samples)
        p0 = int(peaks[i])
        p1 = int(peaks[i + 5 * best_k])
        out_len = int(round(ratio * (p1 - p0)))
        groups.append((i, int(best_k), out_len))
        i += 5 * best_k
    if not groups:
        # 2~5 个峰的退化带，极少数短素材/极窄带才会走到。由分解线程调用
        # 正式金标准完整计算后仅写小文件，瓦片线程仍只接收小文件。
        return _plan_prerendered(v17.stretch_band_v17(band, fs, ratio), tile_out_frames,
                                 raw_prefix, "v17_short")

    tail_start = int(peaks[i]) if i < peaks.size else n
    tail_len = int(round(ratio * (n - tail_start)))
    spans = []
    start_g = 0
    acc_out = 0
    for gi, (_, _, out_len) in enumerate(groups):
        if gi > start_g and acc_out + out_len > tile_out_frames:
            spans.append((start_g, gi))
            start_g = gi
            acc_out = 0
        acc_out += out_len
    spans.append((start_g, len(groups)))

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    records = []
    out_cursor = 0
    for ti, (gs, ge) in enumerate(spans):
        is_last = ti == len(spans) - 1
        grp = groups[gs:ge]
        first_peak_idx = int(grp[0][0])
        src_start = 0 if ti == 0 else int(peaks[first_peak_idx])
        src_end = n if is_last else int(peaks[grp[-1][0] + 5 * grp[-1][1]])
        peak_lo = 0 if ti == 0 else first_peak_idx
        if is_last:
            peak_hi = peaks.size
        else:
            peak_hi = int(groups[ge][0]) + 1 if ge < len(groups) else peaks.size
        # 紧凑计划：位置/组大小都小于 MAX_WORK_FRAMES，int32 足够；与 xs 的 float64
        # 分开传。相对位置而不是全曲绝对峰位，也便于每块独立解码。
        peaks_rel = (peaks[peak_lo:peak_hi] - src_start).astype(np.int32, copy=True)
        bestks = np.array([g[1] for g in grp], dtype=np.int32)
        prefix = int(peaks[0]) if ti == 0 else 0
        out_len_groups = int(sum(g[2] for g in grp))
        natural_len = prefix + out_len_groups + (tail_len if is_last else 0)
        payload = {"version": PAYLOAD_VERSION, "mode": "v17", "ratio": float(ratio),
                   "xs": np.asarray(band[src_start:src_end], dtype=np.float64),
                   "peaks": peaks_rel, "bestks": bestks, "prefix": prefix,
                   "is_last": is_last, "fallback": False, "out_start": out_cursor,
                   "target_total": target, "out_len": natural_len}
        p = out_dir / ("t%04d.v17p" % ti)
        payload_for_task = _write_payload(p, payload)
        # 正式 core 的最后一个 V17 瓦片会被裁/补到全局 target；record 记最终长度。
        rec = {"payload": str(p), "out_path": str(out_dir / ("t%04d.raw" % ti)),
               "out_len": (target - out_cursor) if is_last else natural_len, "mode": "v17"}
        if payload_for_task is not None:
            rec["payload_obj"] = payload_for_task
        records.append(rec)
        out_cursor += natural_len
    return records


def _plan_linear_payloads(band, target, tile_seconds, fs, ratio, out_dir):
    """V17 无峰/单峰的 _resample_linear 等价分块，瓦片只拿源切片。"""
    n = int(band.size)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    step = max(1, int(round(float(tile_seconds) * float(fs) * float(ratio))))
    # 按输出范围切；每块只取它跨到的源区间加一个端点样本。
    new_x = np.linspace(0.0, float(n - 1), int(target))
    records = []
    for ti, a in enumerate(range(0, target, step)):
        b = min(target, a + step)
        px = new_x[a:b]
        s0 = max(0, int(np.floor(px[0])))
        s1 = min(n, int(np.ceil(px[-1])) + 1)
        payload = {"version": PAYLOAD_VERSION, "mode": "linear_fallback",
                   "xs": np.asarray(band[s0:s1], dtype=np.float64), "s0": s0,
                   "out_start": a, "out_len": b - a, "target_total": target,
                   "old_len": n}
        p = out_dir / ("t%04d.v17p" % ti)
        payload_for_task = _write_payload(p, payload)
        rec = {"payload": str(p), "out_path": str(out_dir / ("t%04d.raw" % ti)),
               "out_len": b - a, "mode": "linear_fallback"}
        if payload_for_task is not None:
            rec["payload_obj"] = payload_for_task
        records.append(rec)
    return records


def _plan_prerendered(arr, tile_frames, out_dir, tag):
    if _TILE_IO["mode"] in ("memory", "direct"):
        step = max(1, int(tile_frames))
        recs = []
        for s in range(0, int(arr.size), step):
            part = np.array(arr[s:s + step], dtype="<f8", order="C", copy=True)
            recs.append({"data": part, "out_len": int(part.size)})
        return {"pre_rendered": True, "records": recs, "tag": tag}
    out_dir = Path(out_dir)
    recs = _write_raw_tiles(arr, out_dir, tile_frames)
    # 调用方把 prerecorded 放到 decomp 状态里；payloads 为空。
    return {"pre_rendered": True, "records": recs, "tag": tag}


def _plan_insert_payloads(band, n, fs, ratio, tile_seconds, out_dir):
    """通用 λ>1：全局均匀插副本，按周期/输出位置切块；公式与正式 core 同序。"""
    target = int(round(ratio * n))
    extra = target - n
    peaks = signal.find_peaks(band)[0].astype(np.int64, copy=False)
    if peaks.size < 2:
        return _plan_prerendered(v17._resample_bandlimited_to_frames(band, target),
                                 int(round(float(tile_seconds) * fs * ratio)),
                                 out_dir / "raw", "insert_resample_fallback")
    prefix = int(peaks[0])
    span_end = int(peaks[-1])
    cyc = (peaks[1:] - peaks[:-1]).astype(np.int64)
    m = cyc.size
    span = int(cyc.sum())
    ncopy = max(1, int(round(extra * m / span)))
    ncopy = min(ncopy, extra)
    j = np.minimum(m - 1, np.floor((np.arange(ncopy) + 0.5) * m / ncopy).astype(np.int64))
    dlen = v17._allocate_positive_lengths(cyc[j], extra)
    add = np.zeros(m, dtype=np.int64)
    np.add.at(add, j, dlen)
    tile_frames = max(1, int(round(float(tile_seconds) * float(fs))))
    b = 0
    a = 0
    out_start = 0
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    records = []
    ti = 0
    while a < m:
        if b <= a:
            b = min(m, int(np.searchsorted(peaks, np.int64(int(peaks[a]) + tile_frames), side="left")))
            if b <= a:
                b = a + 1
        src_start = 0 if a == 0 else int(peaks[a])
        src_end = n if b == m else int(peaks[b])
        peaks_rel = (peaks[a:b + 1] - src_start).astype(np.int32, copy=True)
        rlo = int(np.searchsorted(j, a, side="left"))
        rhi = int(np.searchsorted(j, b, side="left"))
        copy_cycle = (j[rlo:rhi] - a).astype(np.int32, copy=True)
        copy_dlen = dlen[rlo:rhi].astype(np.int32, copy=True)
        ncyc = b - a
        add_tile = np.bincount(copy_cycle, weights=copy_dlen, minlength=ncyc).astype(np.int64)
        if int(add_tile.sum()) != int(copy_dlen.sum()):
            raise RuntimeError("copy allocation mismatch")
        tail_len = n - span_end if b == m else 0
        out_len = int(peaks_rel[-1]) + int(add_tile.sum()) + tail_len
        payload = {"version": PAYLOAD_VERSION, "mode": "insert",
                   "xs": np.asarray(band[src_start:src_end], dtype=np.float64),
                   "peaks": peaks_rel, "copy_cycle": copy_cycle, "copy_dlen": copy_dlen,
                   "add": add_tile.astype(np.int32), "tail_len": tail_len, "out_len": out_len,
                   "out_start": out_start, "target_total": target}
        p = out_dir / ("t%04d.v17p" % ti)
        payload_for_task = _write_payload(p, payload)
        rec = {"payload": str(p), "out_path": str(out_dir / ("t%04d.raw" % ti)),
               "out_len": out_len, "mode": "insert"}
        if payload_for_task is not None:
            rec["payload_obj"] = payload_for_task
        records.append(rec)
        out_start += out_len
        ti += 1
        a = b
    if out_start != target:
        raise RuntimeError("insert plan output mismatch: %d vs %d" % (out_start, target))
    return records


def _plan_delete_payloads(band, n, fs, ratio, tile_seconds, out_dir):
    """通用 λ<1：先全带选整周期删除并切自然输出瓦片；余数由后续流式重采样补齐。"""
    target = int(round(ratio * n))
    need = n - target
    peaks = signal.find_peaks(band)[0].astype(np.int64, copy=False)
    if peaks.size < 3:
        return _plan_prerendered(v17._resample_bandlimited_to_frames(band, target),
                                 int(round(float(tile_seconds) * fs * ratio)),
                                 out_dir / "raw", "delete_resample_fallback")
    prefix = int(peaks[0])
    span_end = int(peaks[-1])
    cyc = (peaks[1:] - peaks[:-1]).astype(np.int64)
    idx = v17._choose_deletion_indices(cyc, need)
    keep = np.ones(cyc.size, dtype=bool)
    keep[idx] = False
    lens = cyc[keep].astype(np.int64, copy=True)
    kept_starts = peaks[:-1][keep].astype(np.int64, copy=True)
    nat = n - int(cyc[idx].sum())
    tail_len = n - span_end
    tile_frames = max(1, int(round(float(tile_seconds) * fs)))
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    records = []
    a = 0
    ti = 0
    out_start = 0
    nk = int(lens.size)
    while a < nk:
        b = min(nk, int(np.searchsorted(kept_starts,
                                         np.int64(int(kept_starts[a]) + tile_frames), side="left")))
        if b <= a:
            b = a + 1
        src_start = 0 if a == 0 else int(kept_starts[a])
        is_last = b == nk
        src_end = n if is_last else int(kept_starts[b - 1] + lens[b - 1])
        starts_rel = (kept_starts[a:b] - src_start).astype(np.int64, copy=True)
        lens_tile = lens[a:b].astype(np.int64, copy=True)
        prefix_len = prefix if a == 0 else 0
        tl = tail_len if is_last else 0
        out_len = prefix_len + int(lens_tile.sum()) + tl
        payload = {"version": PAYLOAD_VERSION, "mode": "delete_natural",
                   "xs": np.asarray(band[src_start:src_end], dtype=np.float64),
                   "starts": starts_rel, "lens": lens_tile, "prefix_len": prefix_len,
                   "tail_len": tl, "out_len": out_len, "out_start": out_start,
                   "natural_total": nat}
        p = out_dir / ("t%04d.v17p" % ti)
        payload_for_task = _write_payload(p, payload)
        rec = {"payload": str(p), "out_path": str(out_dir / ("t%04d.raw" % ti)),
               "out_len": out_len, "mode": "delete_natural"}
        if payload_for_task is not None:
            rec["payload_obj"] = payload_for_task
        records.append(rec)
        out_start += out_len
        ti += 1
        a = b
    if out_start != nat:
        raise RuntimeError("delete natural plan mismatch: %d vs %d" % (out_start, nat))
    return {"records": records, "natural_total": nat, "target_total": target}


def _render_v17(payload):
    xs = payload["xs"]
    peaks = payload["peaks"].astype(np.int64, copy=False)
    bestks = payload["bestks"]
    ratio = float(payload["ratio"]); prefix = int(payload["prefix"])
    is_last = bool(payload["is_last"]); target_total = int(payload["target_total"])
    out_start = int(payload["out_start"])
    n_local = int(xs.size)
    tile_groups = []
    i = 0
    total_out = prefix
    for best_k_raw in bestks:
        best_k = int(best_k_raw)
        p0, p1 = int(peaks[i]), int(peaks[i + 5 * best_k])
        out_len = int(round(ratio * (p1 - p0)))
        tile_groups.append((i, best_k, p0, p1, out_len))
        total_out += out_len
        i += 5 * best_k
    tail_start = 0
    tail_out_len = 0
    if is_last:
        tail_start = int(peaks[i]) if i < peaks.size else n_local
        tail_out_len = int(round(ratio * (n_local - tail_start)))
        total_out += tail_out_len
    y = np.empty(total_out, dtype=np.float64)
    if prefix:
        y[:prefix] = xs[:prefix]
    cursor = prefix
    for gi, best_k, p0, p1, out_len in tile_groups:
        group_len = p1 - p0
        idx = gi + 5 * np.arange(best_k, dtype=np.int64)
        block_lens = (peaks[idx + 5] - peaks[idx]).astype(np.int64)
        ins_lens = np.asarray(v17._insert_lengths(block_lens, out_len), dtype=np.int64)
        S = group_len
        third_end = (peaks[idx + 3] - p0).astype(np.int64)
        shift = np.zeros(S, dtype=np.int64)
        np.add.at(shift, third_end, ins_lens)
        shift = np.cumsum(shift)
        gout = y[cursor:cursor + out_len]
        gout[np.arange(S, dtype=np.int64) + shift] = xs[p0:p1]
        cum = np.cumsum(ins_lens)
        cum_before = cum - ins_lens
        totalD = int(cum[-1])
        j = np.arange(totalD, dtype=np.int64) - np.repeat(cum_before, ins_lens)
        dst_i = np.repeat(third_end + cum_before, ins_lens) + j
        cs = (peaks[idx + 2] - p0).astype(np.int64)
        cyc_len = (peaks[idx + 3] - peaks[idx + 2]).astype(np.int64)
        drep = np.repeat(ins_lens, ins_lens)
        Lrep = np.repeat(cyc_len, ins_lens)
        csrep = np.repeat(cs, ins_lens)
        pos = np.zeros(totalD, dtype=np.float64)
        moving = drep > 1
        pos[moving] = j[moving] * (Lrep[moving] - 1.0) / (drep[moving] - 1.0)
        left = np.floor(pos).astype(np.int64)
        frac = pos - left
        equal = drep == Lrep
        left[equal] = j[equal]
        frac[equal] = 0.0
        left = np.clip(left, 0, Lrep - 1)
        right = np.minimum(left + 1, Lrep - 1)
        vals = xs[p0 + csrep + left] * (1.0 - frac) + xs[p0 + csrep + right] * frac
        gout[dst_i] = vals
        cursor += out_len
    if is_last:
        m = int(peaks.size - 1 - i)
        if m > 0:
            dups_tail = v17._dup_counts(m, ratio)
            tail_parts = []
            for kk in range(i, i + m):
                seg = xs[int(peaks[kk]):int(peaks[kk + 1])]
                for _ in range(1 + int(dups_tail[kk - i])):
                    tail_parts.append(seg)
            tail_parts.append(xs[int(peaks[-1]):])
            natural_tail = np.concatenate(tail_parts)
        else:
            natural_tail = xs[tail_start:]
        tail_resampled = v17._resample_linear(natural_tail, tail_out_len)
        y[cursor:cursor + tail_out_len] = tail_resampled
        cursor += tail_out_len
        if cursor != total_out:
            raise RuntimeError("v17 tile natural output mismatch")
        allowed = target_total - out_start
        y = y[:allowed] if y.size >= allowed else np.pad(y, (0, allowed - y.size))
    return y


def _render_insert(payload):
    xs = payload["xs"]
    peaks = payload["peaks"].astype(np.int64, copy=False)
    d = payload["copy_dlen"].astype(np.int64, copy=False)
    copy_cycle = payload["copy_cycle"]
    add = payload["add"].astype(np.int64, copy=False)
    tail_len = int(payload["tail_len"])
    cyc = np.diff(peaks).astype(np.int64)
    y = np.empty(int(payload["out_len"]), dtype=np.float64)
    # 1) 全部原样周期：在周期内连续，按各周期累计插入量整体后移。
    if peaks[0]:
        y[:peaks[0]] = xs[:peaks[0]]
    shift = np.cumsum(add) - add
    span = int(cyc.sum())
    off = np.arange(span, dtype=np.int64) - np.repeat(np.cumsum(cyc) - cyc, cyc)
    y[np.repeat(peaks[:-1] + shift, cyc) + off] = xs[np.repeat(peaks[:-1], cyc) + off]
    # 2) 所有副本：与 core 同样的全局近似均匀取样、最大余数分配、线性重采样。
    if d.size:
        cumb = np.cumsum(d) - d
        local = np.arange(int(d.sum()), dtype=np.int64) - np.repeat(cumb, d)
        dst = np.repeat(peaks[copy_cycle + 1] + cumb, d) + local
        drep = np.repeat(d, d)
        Lrep = np.repeat(cyc[copy_cycle], d)
        starts = np.repeat(peaks[copy_cycle], d)
        pos = np.zeros(drep.size, dtype=np.float64)
        moving = drep > 1
        pos[moving] = local[moving] * (Lrep[moving] - 1.0) / (drep[moving] - 1.0)
        left = np.floor(pos).astype(np.int64)
        frac = pos - left
        equal = drep == Lrep
        left[equal] = local[equal]
        frac[equal] = 0.0
        left = np.clip(left, 0, Lrep - 1)
        right = np.minimum(left + 1, Lrep - 1)
        y[dst] = xs[starts + left] * (1.0 - frac) + xs[starts + right] * frac
    if tail_len:
        ts = int(peaks[-1]) + int(add.sum())
        y[ts:] = xs[int(peaks[-1]):int(peaks[-1]) + tail_len]
    return y


def _render_delete_natural(payload):
    xs = payload["xs"]; starts = payload["starts"]; lens = payload["lens"]
    prefix = int(payload["prefix_len"]); tail = int(payload["tail_len"])
    y = np.empty(int(payload["out_len"]), dtype=np.float64)
    if prefix:
        y[:prefix] = xs[:prefix]
    dst = prefix + np.cumsum(lens) - lens
    cb = np.cumsum(lens) - lens
    k = np.arange(int(lens.sum()), dtype=np.int64)
    off = k - np.repeat(cb, lens)
    y[np.repeat(dst, lens) + off] = xs[np.repeat(starts, lens) + off]
    if tail:
        y[prefix + int(lens.sum()):] = xs[-tail:]
    return y


def _render_tile(rec):
    if "payload_obj" in rec:
        payload = rec.pop("payload_obj")
    else:
        payload = _read_payload(rec["payload"])
    mode = payload["mode"]
    if mode == "v17":
        y = _render_v17(payload)
    elif mode == "insert":
        y = _render_insert(payload)
    elif mode == "delete_natural":
        y = _render_delete_natural(payload)
    elif mode == "linear_fallback":
        px = np.linspace(0.0, float(int(payload["old_len"]) - 1),
                         int(payload["target_total"]))[int(payload["out_start"]):
                                                         int(payload["out_start"]) + int(payload["out_len"])]
        y = np.interp(px, np.arange(int(payload["s0"]), int(payload["s0"]) + payload["xs"].size,
                                   dtype=np.float64), payload["xs"])
    else:
        raise RuntimeError("unknown tile mode %r" % mode)
    if y.size != int(rec["out_len"]):
        raise RuntimeError("tile render length mismatch: %d vs %d" % (y.size, int(rec["out_len"])))
    if _TILE_IO["mode"] in ("memory", "direct"):
        # raw 留在内存栈：结果数组由 future 交给父线程，cleanup 完成后随任务释放。
        return {"path": None, "frames": int(y.size), "mode": mode,
                "data": np.ascontiguousarray(y, dtype="<f8")}
    p = Path(rec["out_path"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    np.ascontiguousarray(y, dtype="<f8").tofile(str(tmp))
    os.replace(tmp, p)
    # payload 已经渲染成 raw 小块，立即释放这块磁盘输入；raw 等 cleanup 用完删除。
    try:
        os.remove(rec["payload"])
    except OSError:
        pass
    return {"path": str(p), "frames": int(y.size), "mode": mode}


def _tile_worker(rec, sem, rt):
    _pin_worker_thread(rt, "tile")
    t0 = time.perf_counter()
    c0 = time.thread_time()
    mode = None
    try:
        result = _render_tile(rec)
        try:
            rt.event("tile_done", worker=threading.current_thread().name,
                     mode=result.get("mode"), frames=int(result["frames"]),
                     wall_s=round(time.perf_counter() - t0, 6),
                     cpu_s=round(time.thread_time() - c0, 6))
        finally:
            pass
        return result
    finally:
        sem.release()
        rt.sample()


def _front_task(rt, ch, xch, fs, low_dir=None, ratio=None, tile_seconds=None,
                need_cut=True):
    _pin_worker_thread(rt, "front")
    t_start = time.perf_counter()
    c_start = time.thread_time()
    t = threading.current_thread().name
    n = int(xch.size)
    X = np.fft.rfft(xch)
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    edges = _fixed_band_edges()
    df = STANDARD_BAND_FS / n
    nyq = fs / 2.0
    widths = v17.band_transition_widths(edges, df)
    if len(edges) - 1 < 2:
        raise ValueError("有效频带不足")
    h = v17._highpass_mask(freqs, edges[1], df, nyq, widths[1])
    z_first = np.fft.irfft(X * h, n=n)
    del h
    low_records = None
    if low_dir is not None:
        # 首边界以下（现0–28.284Hz）与活动带1..互补：low=x-hp_first(x)，相加恒等还原。
        # 它只做按时间的线性插值；不做峰检测/SLCI/cleanup/RMS/后EQ。
        low = np.asarray(xch - z_first, dtype=np.float64)
        low_ref = weakref.ref(low)
        target = int(round(float(ratio) * n))
        low_records = _plan_linear_payloads(
            low, target, float(tile_seconds), float(fs), float(ratio), low_dir)
        del low
        gc.collect()
        if low_ref() is not None:
            raise RuntimeError("low band 写瓦片后仍被引用 ch%d" % ch)
        rt.event("low_band_linearised", ch=ch, worker=t, target=target,
                 tiles=len(low_records), rms=False, post_eq=False,
                 cleanup=False, below_20=True, low_split_hz=float(edges[1]))
    cut = None
    z_cut = None
    if need_cut and float(fs) / 2.0 > v17.H46_SPLIT_HZ:
        cut = next((i for i, e in enumerate(edges) if abs(e - v17.H46_SPLIT_HZ) < 1e-7), None)
        if cut is not None and 1 < cut < len(edges) - 1:
            h = v17._highpass_mask(freqs, edges[cut], df, nyq, widths[cut])
            z_cut = np.fft.irfft(X * h, n=n)
            del h
        else:
            cut = None
    rt.event("front_done", ch=ch, worker=t, frames=n, bands=len(edges) - 2,
             cut=cut, fs=fs, wall_s=round(time.perf_counter() - t_start, 6),
             cpu_s=round(time.thread_time() - c_start, 6))
    return {"X": X, "freqs": freqs, "edges": edges, "widths": widths,
            "z_first": z_first, "z_cut": z_cut, "cut": cut, "thread": t,
            "low_records": low_records}


def _masked_irfft_into(X, freqs, edge, width, df, nyq, n, W, hblock, out):
    """按频率小块的同一Sigmoid序列填W=X*h，再让irfft写进复用的out。

    逐元素运算与v17._highpass_mask相同且顺序相同；不分配整条36.7MB掩码，
    不分配整条73.4MB的X*h临时数组。W/out是调用worker自己的复用缓冲。
    """
    if edge <= 0.0:
        np.copyto(W, X)
        return np.fft.irfft(W, n=n, out=out)
    if edge >= nyq:
        W.fill(0)
        return np.fft.irfft(W, n=n, out=out)
    w = max(4.0 * df, 0.05 * edge if width is None else width)
    base = v17._sigmoid(-edge / w)
    M = int(freqs.size)
    step = int(hblock.size)
    for a in range(0, M, step):
        b = min(M, a + step)
        hb = hblock[:b - a]
        np.subtract(freqs[a:b], edge, out=hb)
        np.divide(hb, w, out=hb)
        np.clip(hb, -60.0, 60.0, out=hb)
        np.negative(hb, out=hb)
        np.exp(hb, out=hb)
        np.add(1.0, hb, out=hb)
        np.divide(1.0, hb, out=hb)
        np.subtract(hb, base, out=hb)
        np.divide(hb, 1.0 - base, out=hb)
        np.multiply(X[a:b], hb, out=W[a:b])
    return np.fft.irfft(W, n=n, out=out)


def _decompose_group(rt, shared, ch, start, end, is_low, fs, ratio, n,
                     run_dir, tile_seconds, tile_executor, sem, band_slots,
                     direction="up"):
    """合并后的活动带号；up按[start,end)，down从end-1倒到start。

    每个worker只滚动相邻的完整z；每带写小瓦片后立即删整带。down从最高带
    z_top向下算，z_k=irfft(X*h_k)，band_k=z_k-z_{k+1}；与up的z逐位同式。
    """
    t = threading.current_thread().name
    _pin_worker_thread(rt, "decomp")
    edges = shared["edges"]; widths = shared["widths"]
    X = shared["X"]; freqs = shared["freqs"]
    last = len(edges) - 1
    df = STANDARD_BAND_FS / n
    nyq = fs / 2.0
    cut = shared["cut"]
    if direction not in ("up", "down"):
        raise ValueError("direction must be up or down")
    # 每个分解worker复用：一块复数频谱W、一块小掩码块、两块全长z/band缓冲。
    W = np.empty(freqs.size, dtype=np.complex128)
    hblock = np.empty(min(int(freqs.size), MASK_BLOCK_BINS), dtype=np.float64)
    zbuf = [np.empty(n, dtype=np.float64), np.empty(n, dtype=np.float64)]
    cur_idx = 0
    high_idx = None
    if direction == "up":
        src = shared["z_first"] if is_low else shared["z_cut"]
        if src is None:
            raise RuntimeError("start boundary absent")
        np.copyto(zbuf[0], src)      # 取得自有缓冲，不原地修改shared边界
    z_prev = None
    z_high = None
    z_lower = None
    band = None
    try:
        k_iter = range(start, end) if direction == "up" else range(end - 1, start - 1, -1)
        for k in k_iter:
            # 每带占一个磁盘队列名额；cleanup 完成才归还。名额满时分解线程停下，
            # 此时上一条整带早已 del，不会靠多占内存绕过背压。
            wait0 = time.perf_counter()
            band_slots.acquire()
            slot_wait = time.perf_counter() - wait0
            registered = False
            try:
                bt0 = time.perf_counter()
                bc0 = time.thread_time()
                if direction == "down":
                    if high_idx is None:
                        # 最高带先算z_top，保留它供下一条带；顶带另用第二缓冲做副本。
                        _masked_irfft_into(X, freqs, edges[k], widths[k], df, nyq, n,
                                           W, hblock, zbuf[0])
                        high_idx = 0
                        band = zbuf[1]
                        np.copyto(band, zbuf[0])
                    else:
                        out_idx = 1 - high_idx
                        z_lower = zbuf[out_idx]
                        _masked_irfft_into(X, freqs, edges[k], widths[k], df, nyq, n,
                                           W, hblock, z_lower)
                        # z_high的原缓冲原地变成band_k=z_high-z_lower；下一边界的
                        # z_prev由刚写好的z_lower缓冲接管，两块交替复用。
                        np.subtract(zbuf[high_idx], z_lower, out=zbuf[high_idx])
                        band = zbuf[high_idx]
                        high_idx = out_idx
                        z_lower = None
                else:
                    if k + 1 < last:
                        if is_low and cut is not None and k + 1 == cut:
                            np.copyto(zbuf[1 - cur_idx], shared["z_cut"])
                        else:
                            _masked_irfft_into(X, freqs, edges[k + 1], widths[k + 1], df, nyq, n,
                                               W, hblock, zbuf[1 - cur_idx])
                        # 自己拥有的旧边界缓冲原地相减成为band；另一块接管z_prev。
                        np.subtract(zbuf[cur_idx], zbuf[1 - cur_idx], out=zbuf[cur_idx])
                        band = zbuf[cur_idx]
                        cur_idx = 1 - cur_idx
                    else:
                        band = zbuf[cur_idx]
                band_nbytes = int(band.nbytes)
                # 输入参考能量：拉伸前、cleanup前的本条带均方功率；供后段逐带能量校正。
                rt.band_in_power[(ch, k)] = float(np.dot(band.ravel(), band.ravel())
                                                   / int(band.size))
                gen_wall_s = time.perf_counter() - bt0
                gen_cpu_s = time.thread_time() - bc0
                pt0 = time.perf_counter()
                pc0 = time.thread_time()
                bdir = rt.run_dir / "_stage" / "payload" / ("ch%d" % ch) / ("k%03d" % k)
                rdir = rt.run_dir / "_stage" / "raw" / ("ch%d" % ch) / ("k%03d" % k)
                if abs(float(ratio) - 1.2) <= 1e-12:
                    plan = _plan_v17_payloads(band, n, fs, ratio, tile_seconds, bdir, rdir)
                elif ratio > 1.0:
                    plan = _plan_insert_payloads(band, n, fs, ratio, tile_seconds, bdir)
                else:
                    plan = _plan_delete_payloads(band, n, fs, ratio, tile_seconds, bdir)
                # 计划只保留小切片/int 数组；整带引用在写盘返回后主动断开。
                plan_is_prerendered = isinstance(plan, dict) and plan.get("pre_rendered")
                if not plan_is_prerendered:
                    records = plan["records"] if isinstance(plan, dict) else plan
                    pre_this = None
                else:
                    records = []
                    pre_this = list(plan["records"])
                    rt.event("degenerate_prerender", ch=ch, k=k, tag=plan.get("tag"),
                             worker=t)
                # 计划只取小切片；band缓冲归还本worker的zbuf池，下一条带复用。
                band = None
                rt.event("band_released", ch=ch, k=k, worker=t, nbytes=band_nbytes,
                         released=True, buffer_pooled=True, tiles=len(records),
                         gen_wall_s=round(gen_wall_s, 6), gen_cpu_s=round(gen_cpu_s, 6),
                         plan_wall_s=round(time.perf_counter() - pt0, 6),
                         plan_cpu_s=round(time.thread_time() - pc0, 6),
                         slot_wait_s=round(slot_wait, 6))
                band_futs = []
                sem_wait = 0.0
                for rec in records:
                    sw = time.perf_counter()
                    sem.acquire()              # 未渲染 payload 队列的硬上限
                    sem_wait += time.perf_counter() - sw
                    try:
                        f = tile_executor.submit(_tile_worker, rec, sem, rt)
                    except Exception:
                        sem.release()
                        raise
                    band_futs.append(f)
                rt.event("band_tiles_submitted", ch=ch, k=k, worker=t,
                         tiles=len(band_futs), sem_wait_s=round(sem_wait, 6))
                if isinstance(plan, dict) and "natural_total" in plan:
                    nat = int(plan["natural_total"])
                    target = int(plan["target_total"])
                elif plan_is_prerendered:
                    nat = target = int(sum(x["out_len"] for x in plan["records"]))
                else:
                    nat = target = int(round(ratio * n))
                if plan_is_prerendered and _TILE_IO["mode"] in ("memory", "direct"):
                    raw_records_meta = []
                else:
                    raw_records_meta = [
                        {"path": str(r["path"] if "path" in r else r["out_path"]),
                         "out_len": int(r["out_len"])}
                        for r in (pre_this if plan_is_prerendered else records)]
                info = {"ch": ch, "k": k, "lo": float(edges[k]), "hi": float(edges[k + 1]),
                        "target": target, "natural_total": nat,
                        "pre_rendered": bool(plan_is_prerendered),
                        "raw_count": len(pre_this) if plan_is_prerendered else len(records),
                        "pre_records": pre_this,
                        "raw_records": raw_records_meta}
                state = {"info": info, "futs": band_futs, "pre_records": pre_this,
                         "raw_records": info["raw_records"], "stage": "await"}
                with rt.lock:
                    rt.bands[(ch, k)] = state
                registered = True
                del plan
            finally:
                if not registered:
                    band_slots.release()
        rt.event("group_done", ch=ch, start=start, end=end, worker=t)
        return {"ok": True, "ch": ch, "start": start, "end": end, "worker": t,
                "bands": int(end - start)}
    finally:
        # 退出时释放本worker的全部复用缓冲，不跟随结果返回主线程。
        band = None
        z_prev = None
        z_high = None
        z_lower = None
        zbuf = None
        W = None
        hblock = None
        with rt.lock:
            shared["remaining"] -= 1
            if shared["remaining"] == 0:
                shared.clear()
        rt.sample()


def _read_virtual(records, starts, start, end):
    """从磁盘小块按全局 [start,end) 读取，不把整带读入。"""
    out = np.empty(end - start, dtype=np.float64)
    for i, rec in enumerate(records):
        a = starts[i]; b = a + int(rec["out_len"])
        x0 = max(start, a); x1 = min(end, b)
        if x1 <= x0:
            continue
        arr = np.fromfile(rec["path"], dtype="<f8", count=int(rec["out_len"]))
        if arr.size != int(rec["out_len"]):
            raise RuntimeError("short raw tile %s" % rec["path"])
        out[x0 - start:x1 - start] = arr[x0 - a:x1 - a]
    return out


def _resample_stream(records, total, target, out_dir, tile_seconds, fs, ratio):
    """把整带 resample_poly 分成有上下文的块，等价于一次性 _resample_bandlimited_to_frames。

    每块输入起点取 down 的整数倍，保证多相相位一致；块边界之外的输入重叠只用于卷积，
    最终只把对应输出区间拼接。内存上界约为一块，不是整带。
    """
    if total == target:
        return records
    fr = Fraction(int(target), int(total)).limit_denominator(2048)
    up, down = int(fr.numerator), int(fr.denominator)
    if up == down == 1:
        # 正式 _resample_bandlimited_to_frames 在有理近似=1/1 时虽调用
        # resample_poly(1,1)，随后仍裁/补到 target。磁盘流也必须真裁/补。
        out_dir = Path(out_dir)
        if out_dir.exists():
            import shutil
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        results = []
        left = int(target)
        for i, rec in enumerate(records):
            if left <= 0:
                break
            take = min(int(rec["out_len"]), left)
            arr = np.fromfile(rec["path"], dtype="<f8", count=take)
            if arr.size != take:
                raise RuntimeError("short natural tile for trim")
            p = out_dir / ("t%04d.raw" % i)
            np.ascontiguousarray(arr, dtype="<f8").tofile(str(p))
            results.append({"path": str(p), "out_len": int(take)})
            left -= take
        if left > 0:
            with open(results[-1]["path"], "ab") as fh:
                fh.write(np.zeros(left, dtype="<f8").tobytes())
            results[-1]["out_len"] += int(left)
        return results
    half_len = 10 * max(up, down)
    max_rate = max(up, down)
    # upfirdn + 居中移位的边界余量（输入样本计）。
    ctx = int(np.ceil(half_len / float(up))) + int(np.ceil(2.0 * down / float(up))) + 8
    want = max(1, int(round(float(tile_seconds) * float(fs) * float(ratio))))
    blocks = max(1, int(round(want / float(down))))
    B = max(blocks * down, int(np.ceil((2 * ctx + down) / float(down))) * down)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    starts = np.cumsum([0] + [int(r["out_len"]) for r in records])
    results = []
    got = 0
    for bi, in0 in enumerate(range(0, total, B)):
        in1 = min(total, in0 + B)
        k0 = (in0 // down) * up
        k1 = k0 + int(np.ceil((in1 - in0) * up / float(down)))
        s0 = max(0, (in0 - ctx) // down * down)
        s1 = min(total, in1 + ctx)
        src = _read_virtual(records, starts, s0, s1)
        yl = signal.resample_poly(src, up, down)
        j0 = k0 - (s0 // down) * up
        j1 = j0 + (k1 - k0)
        if j0 < 0 or j1 > yl.size:
            raise RuntimeError("resample chunk context insufficient %d:%d of %d" % (j0, j1, yl.size))
        part = np.ascontiguousarray(yl[j0:j1], dtype="<f8")
        take = min(part.size, target - got)
        if take > 0:
            p = out_dir / ("t%04d.raw" % bi)
            part[:take].tofile(str(p))
            results.append({"path": str(p), "out_len": int(take)})
            got += take
        if got >= target:
            break
    if got < target:
        # 与正式 _resample_bandlimited_to_frames 一致：尾部补零到目标帧数。
        p = results[-1]["path"] if results else str(out_dir / "t0000.raw")
        with open(p, "ab") as fh:
            fh.write(np.zeros(target - got, dtype="<f8").tobytes())
        if results:
            results[-1]["out_len"] += target - got
        else:
            results.append({"path": p, "out_len": target})
        got = target
    if got != target:
        raise RuntimeError("resample output frame mismatch")
    return results


def _correct_delete_task(rt, records, nat, target, out_dir, tile_seconds, fs, ratio):
    t0 = time.perf_counter()
    out = _resample_stream(records, nat, target, out_dir, tile_seconds, fs, ratio)
    if out is not records:
        for rec in records:
            try:
                os.remove(rec["path"])
            except OSError:
                pass
    rt.event("delete_corrected", natural_total=nat, target=target, out_tiles=len(out),
             worker=threading.current_thread().name, seconds=round(time.perf_counter() - t0, 3))
    return out


def _cleanup_sos_and_edge(lo, hi, fs):
    nyq = fs / 2.0
    if not math.isfinite(hi):
        # 固定48k表的最高带：上界无上限。cleanup也只做高通；margin按标准48k
        # 最高带的名义宽度计算，不能拿 48000-lo 当宽度，否则会吞进很多低带。
        nominal_hi = v17.band_edges(STANDARD_BAND_FS)[-1]
        hp = max(0.0, lo - v17.CLEANUP_MARGIN_RATIO * (nominal_hi - lo))
        if hp <= 0.0:
            return None, 0
        if hp >= nyq:
            # 输入Nyquist还没到这个高通边界，该带恒为零，不需要滤波。
            return None, 0
        sos = signal.butter(4, hp, btype="highpass", fs=fs, output="sos")
        nsec = sos.shape[0]
        ntaps = 2 * nsec + 1 - min(int(np.sum(sos[:, 2] == 0)),
                                    int(np.sum(sos[:, 5] == 0)))
        return sos, 3 * ntaps
    hp, lp = v17.cleanup_bounds(lo, hi, fs)
    if hp > 0.0 and lp < nyq:
        sos = signal.butter(4, [hp, lp], btype="bandpass", fs=fs, output="sos")
    elif hp > 0.0:
        sos = signal.butter(4, hp, btype="highpass", fs=fs, output="sos")
    elif lp < nyq:
        sos = signal.butter(4, lp, btype="lowpass", fs=fs, output="sos")
    else:
        sos = None
    if sos is None:
        return None, 0
    nsec = sos.shape[0]
    ntaps = 2 * nsec + 1 - min(int(np.sum(sos[:, 2] == 0)), int(np.sum(sos[:, 5] == 0)))
    return sos, 3 * ntaps


def _cleanup_task(rt, raw_paths, out_path, lo, hi, fs, ch, k):
    """无前向盘的零相位 cleanup：前向块暂存在本任务内存，再倒序做反向滤波。

    与旧两遍逐块接续 sosfilt 同序（同一块、同一state、同一舍入），省去整条 .fwd
    的写入/回读，也不多做一遍前向滤波。临时缓冲按块保存在cleanup任务内，任务结束
    释放；它不进入长驻内存栈，不扩大在途 band 上限。
    """
    t0 = time.perf_counter()
    c0 = time.thread_time()
    memory_input = bool(raw_paths) and isinstance(raw_paths[0], np.ndarray)
    if memory_input:
        raw_items = list(raw_paths)
        sizes = [int(a.size) for a in raw_items]
    else:
        raw_items = [str(p) for p in raw_paths]
        sizes = [Path(p).stat().st_size // 8 for p in raw_items]
    out_path = Path(out_path)
    fwd_path = out_path.with_suffix(".fwd")
    total = int(sum(sizes))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if total != sum(sizes):
        raise RuntimeError("bad cleanup sizes")
    if total < 64:
        with open(out_path, "wb") as out:
            if memory_input:
                for arr in raw_items:
                    np.ascontiguousarray(arr, dtype="<f8").tofile(out)
            else:
                for p in raw_items:
                    out.write(Path(p).read_bytes())
        if not memory_input:
            for p in raw_items:
                try: os.remove(p)
                except OSError: pass
        _clean = np.fromfile(out_path, dtype="<f8", count=total)
        _power = float(np.dot(_clean, _clean) / total) if total else 0.0
        return {"path": str(out_path), "frames": total, "short": True,
                "seconds": time.perf_counter() - t0, "power": _power}
    sos, edge = _cleanup_sos_and_edge(lo, hi, fs)
    if sos is None:
        with open(out_path, "wb") as out:
            if memory_input:
                for arr in raw_items:
                    np.ascontiguousarray(arr, dtype="<f8").tofile(out)
            else:
                for p in raw_items:
                    out.write(Path(p).read_bytes())
        if not memory_input:
            for p in raw_items:
                try: os.remove(p)
                except OSError: pass
        _clean = np.fromfile(out_path, dtype="<f8", count=total)
        _power = float(np.dot(_clean, _clean) / total) if total else 0.0
        return {"path": str(out_path), "frames": total, "no_filter": True,
                "seconds": time.perf_counter() - t0, "power": _power}
    if total <= edge:
        raise RuntimeError("band shorter than sos edge")
    zi0 = signal.sosfilt_zi(sos)

    def raw_block(bi):
        arr = raw_items[bi] if memory_input else np.fromfile(raw_items[bi], dtype="<f8", count=sizes[bi])
        if arr.size != sizes[bi]:
            raise RuntimeError("short raw %s" % raw_items[bi])
        parts = []
        if bi == 0:
            parts.append(2.0 * arr[0] - arr[edge:0:-1])
        parts.append(arr)
        if bi == len(raw_items) - 1:
            parts.append(2.0 * arr[-1] - arr[-2:-(edge + 2):-1])
        return parts[0] if len(parts) == 1 else np.concatenate(parts)

    # 第一次前向：按原块顺序计算，结果暂存在本 cleanup 任务的临时内存，不入长驻栈。
    state = None
    fwd_blocks = []
    for bi in range(len(raw_items)):
        block = raw_block(bi)
        if state is None:
            state = zi0 * block[0]
        fwd, state = signal.sosfilt(sos, block, zi=state)
        fwd_blocks.append(fwd)
        last = float(fwd[-1])
        del block
    bls = []
    for bi, sz in enumerate(sizes):
        extra = (edge if bi == 0 else 0) + (edge if bi == len(sizes) - 1 else 0)
        bls.append(sz + extra)
    starts = np.cumsum([0] + bls)
    state_b = zi0 * last
    energy_out = 0.0
    with open(out_path, "wb") as fo:
        fo.truncate(total * 8)
    with open(out_path, "r+b", buffering=0) as fo:
        for bi in range(len(raw_items) - 1, -1, -1):
            fwd = fwd_blocks[bi]
            fwd_blocks[bi] = None       # 反向用完即释放该块前向结果
            rev = np.ascontiguousarray(fwd[::-1])
            out_rev, state_b = signal.sosfilt(sos, rev, zi=state_b)
            w = out_rev[::-1]
            gs = int(starts[bi])
            a = max(gs, edge); b = min(gs + int(bls[bi]), edge + total)
            if b > a:
                piece = np.ascontiguousarray(w[a - gs:b - gs])
                energy_out += float(np.dot(piece, piece))
                fo.seek((a - edge) * 8)
                piece.tofile(fo)
            del fwd, rev, out_rev, w
    if not memory_input:
        for p in raw_items:
            try: os.remove(p)
            except OSError: pass
    rt.event("cleanup_done", ch=ch, k=k, worker=threading.current_thread().name,
             frames=total, seconds=round(time.perf_counter() - t0, 3),
             wall_s=round(time.perf_counter() - t0, 6),
             cpu_s=round(time.thread_time() - c0, 6),
             unbounded=not math.isfinite(hi), raw_in_memory=memory_input,
             cleanup_impl="forward_memory_buffer_no_fwd_file")
    return {"path": str(out_path), "frames": total, "edge": int(edge),
            "seconds": time.perf_counter() - t0,
            "power": energy_out / total if total else 0.0}


def _cleanup_worker(rt, raw_paths, out_path, lo, hi, fs, ch, k, band_slots):
    _pin_worker_thread(rt, "tile")
    try:
        return _cleanup_task(rt, raw_paths, out_path, lo, hi, fs, ch, k)
    finally:
        band_slots.release()


def _accumulate_channel(rt, ch, active, target, xch, fs, run_dir):
    """读clean带并相加；逐带按输入能量校正，再整体RMS恢复和静态后EQ。"""
    y = np.zeros(target, dtype=np.float64)
    tile = max(1, int(round(TILE_SECONDS * fs * 2.0)))
    band_gain = {}
    for k in active:
        pin = rt.band_in_power.get((ch, k))
        pout = rt.final[(ch, k)].get("power")
        gain_k = 1.0
        if pin is not None and pout is not None and pout > 0.0 and pin >= 0.0:
            ratio = float(pin) / float(pout)
            if ratio > 0.0 and math.isfinite(ratio):
                # 输入音乐片段驱动：每条带输出RMS回到该带原始RMS。限幅±12dB防止
                # 极静/零带把浮点残差或底噪放大。
                gain_k = min(max(math.sqrt(ratio), 10.0 ** (-12.0 / 20.0)),
                             10.0 ** (12.0 / 20.0))
        band_gain[k] = gain_k
    for k in active:
        rec = rt.final[(ch, k)]
        p = Path(rec["path"])
        total = int(rec["frames"])
        if total != target:
            raise RuntimeError("cleaned band length mismatch ch%d k%d" % (ch, k))
        for a in range(0, total, tile):
            b = min(total, a + tile)
            arr = np.fromfile(p, dtype="<f8", count=b - a, offset=a * 8)
            if arr.size != b - a:
                raise RuntimeError("short cleaned tile")
            arr *= band_gain[k]
            y[a:b] += arr
    rms_in = float(np.sqrt(np.mean(xch * xch))) if xch.size else 0.0
    rms_raw = float(np.sqrt(np.mean(y * y))) if y.size else 0.0
    gain = 1.0
    if rms_in > 0.0 and rms_raw > 0.0:
        gain = rms_in / rms_raw
        y *= gain
    rt.event("channel_summed", ch=ch, rms_in=rms_in, rms_raw=rms_raw,
             gain=gain, frames=int(y.size),
             input_energy_eq_min=round(min(band_gain.values()), 6),
             input_energy_eq_max=round(max(band_gain.values()), 6),
             input_energy_eq_bands=len(band_gain))
    return v17.apply_power_equalizer(y, fs)


def _accumulate_low(rt, ch, records, target):
    """把首边界以下(现0–28.284Hz)的线性插值 raw 瓦片拼回；不缩放、不滤波、不做EQ。"""
    y = np.empty(int(target), dtype=np.float64)
    pos = 0
    memory_input = bool(records) and isinstance(records[0], np.ndarray)
    for rec in records:
        if memory_input:
            arr = rec
            n = int(arr.size)
        else:
            n = int(rec["out_len"])
            arr = np.fromfile(rec["path"], dtype="<f8", count=n)
        if arr.size != n:
            raise RuntimeError("short low-band tile")
        if pos + n > target:
            raise RuntimeError("low-band frames exceed target")
        y[pos:pos + n] = arr
        pos += n
        if not memory_input:
            try:
                os.remove(rec["path"])
            except OSError:
                pass
    if pos != target:
        raise RuntimeError("low-band frame count mismatch: %d vs %d" % (pos, target))
    rt.event("low_band_accumulated", ch=ch, frames=int(target),
             rms=False, post_eq=False, cleanup=False)
    return y


def _split_identity_components(data, fs):
    """λ=1 时只拆首边界(现28.284Hz)分路；高频支路不经任何核心变换。"""
    src = np.asarray(data, dtype="<f8")
    mono = src.ndim == 1
    src2 = src[:, None] if mono else src
    n, nch = src2.shape
    dt = np.float64
    edges = _fixed_band_edges()
    freqs = np.fft.rfftfreq(n, 1.0 / float(fs))
    df = STANDARD_BAND_FS / n
    widths = v17.band_transition_widths(edges, df)
    h1 = v17._highpass_mask(freqs, edges[1], df, float(fs) / 2.0, widths[1])
    high = np.empty_like(src2, dtype=dt)
    low = np.empty_like(src2, dtype=dt)
    for ch in range(nch):
        z1 = np.fft.irfft(np.fft.rfft(src2[:, ch]) * h1, n=n)
        high[:, ch] = z1
        low[:, ch] = src2[:, ch] - z1
    del h1
    if mono:
        return high[:, 0], low[:, 0]
    return high, low


def stretch_signal_cpu_lab(x, fs=44100.0, ratio=1.2, workdir=None,
                           tile_seconds=TILE_SECONDS, keep_work=False, verbose=True,
                           include_sub=True, return_components=False, io_mode="direct",
                           decomp_mode="fused2", tile_workers=N_TILE,
                           cpu_affinity=None):
    """1/2 声道 tiled CPU 流水线；返回值形状与 stretch_signal 相同。

    include_sub=True：首边界以下(现0–28.284Hz)互补低通只做线性时间插值，不参与
    SLCI/cleanup/RMS/后EQ。return_components=True返回(处理后活动支路, 未做RMS/EQ的低支路)。
    include_sub=False 只用于复现旧实验室对拍（等于正式 keep_sub=False 的行为）。
    """
    start = time.perf_counter()
    fs = float(fs); ratio = float(ratio)
    src = np.asarray(x, dtype="<f8")
    mono = src.ndim == 1
    if mono:
        src2 = src[:, None]
    elif src.ndim == 2:
        src2 = src
    else:
        raise ValueError("x 只能是 1-D 或 2-D")
    n, nch = src2.shape
    if nch not in (1, 2):
        raise ValueError("实验室当前只支持 1/2 声道（正式后端不限）")
    if n < 1 or not np.isfinite(fs) or fs <= 40.0 or ratio <= 0.0:
        raise ValueError("输入无效")
    if io_mode not in ("disk", "memory", "direct"):
        raise ValueError("io_mode 必须是 disk、memory 或 direct")
    if decomp_mode not in ("split4", "merged2", "twosided4", "fused2"):
        raise ValueError("decomp_mode 必须是 split4、merged2、twosided4 或 fused2")
    tile_workers = int(tile_workers)
    if tile_workers < 1:
        raise ValueError("tile_workers 必须 >= 1")
    if isinstance(cpu_affinity, dict):
        affinity_cpus = None
        thread_affinity = _normalize_thread_affinity(cpu_affinity)
    else:
        affinity_cpus = _normalize_cpu_affinity(cpu_affinity)
        thread_affinity = None
    if return_components and not include_sub:
        raise ValueError("return_components=True 需要 include_sub=True")
    if target_eq(ratio):
        if include_sub and return_components:
            return _split_identity_components(src, fs)
        return src.copy()
    if float(tile_seconds) <= 0.0:
        raise ValueError("tile_seconds must be >0")
    requested_io_mode = io_mode
    if io_mode in ("memory", "direct") and ratio < 1.0:
        # 删除倍率还带余数带限重采样的磁盘修正路径；本版内存栈先只用于 λ>=1。
        io_mode = "disk"
    root = Path(workdir if workdir is not None else (
        Path(__file__).resolve().parent / "_cpu_tiled_lab_tmp"))
    root.mkdir(parents=True, exist_ok=True)
    run_dir = root / ("run_" + time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8])
    (run_dir / "_stage").mkdir(parents=True, exist_ok=True)
    rt = _Runtime(run_dir)
    rt.thread_affinity = thread_affinity
    old_io_mode = _TILE_IO["mode"]
    old_io_payloads = _TILE_IO["payloads"]
    _TILE_IO["mode"] = io_mode
    _TILE_IO["payloads"] = {}
    target = int(round(ratio * n))
    sem = threading.Semaphore(max(2, 2 * tile_workers))
    # 已完成/处理中但尚未 cleanup 的 band 数上限：控制磁盘 spool 积压。
    band_slots = threading.Semaphore(max(8, 2 * N_DECOMP))
    fused_front = decomp_mode == "fused2"
    front_workers = 0 if fused_front else N_FRONT
    front_exec = (None if fused_front else
                  ThreadPoolExecutor(max_workers=N_FRONT, thread_name_prefix="v17-front"))
    decomp_workers = N_DECOMP if decomp_mode in ("split4", "twosided4") else 2
    if thread_affinity:
        for role, expected in (("front", N_FRONT), ("decomp", decomp_workers),
                               ("tile", tile_workers)):
            spec = thread_affinity.get(role)
            if spec and isinstance(spec[0], tuple) and len(spec) != expected:
                raise ValueError("%s逐worker亲和性需要%d项，给了%d项"
                                 % (role, expected, len(spec)))
    decomp_exec = ThreadPoolExecutor(max_workers=decomp_workers, thread_name_prefix="v17-decomp")
    tile_exec = ThreadPoolExecutor(max_workers=tile_workers, thread_name_prefix="v17-tile")
    old_affinity = (_set_process_affinity(affinity_cpus)
                    if affinity_cpus is not None else None)
    shared_by_ch = {}
    try:
        rt.event("start", frames=n, channels=nch, fs=fs, ratio=ratio, target=target,
                 tile_seconds=float(tile_seconds), workers=[front_workers, decomp_workers, tile_workers],
                 include_sub=bool(include_sub), sub_method="linear_time_interp",
                 io_mode=io_mode, requested_io_mode=requested_io_mode,
                 decomp_mode=decomp_mode, decomp_workers=decomp_workers,
                 cpu_affinity=({k: list(v) for k, v in thread_affinity.items()}
                               if thread_affinity is not None else
                               (list(affinity_cpus) if affinity_cpus is not None else None)))
        front_pool = decomp_exec if fused_front else front_exec
        fronts = [front_pool.submit(
                      _front_task, rt, ch, np.array(src2[:, ch], copy=True), fs,
                      (run_dir / "_stage" / "low" / ("ch%d" % ch)) if include_sub else None,
                      ratio, float(tile_seconds), decomp_mode != "twosided4")
                  for ch in range(nch)]
        for f in fronts:
            shared_by_ch[len(shared_by_ch)] = f.result()
        edges = next(iter(shared_by_ch.values()))["edges"]
        last = len(edges) - 1
        cut0 = shared_by_ch[0]["cut"]
        if verbose:
            if include_sub:
                print("[lab] <%.6gHz: complementary lowband, linear time interpolation only; "
                      "no SLCI/cleanup/RMS/postEQ" % edges[1], file=sys.stderr)
            print("[lab] H46-merged edges=%d active=%d cut=%s fs=%g n=%d ch=%d ratio=%.12g"
                  % (len(edges), last - 1, cut0, fs, n, nch, ratio), file=sys.stderr)
        low_raw_by_ch = {}
        if include_sub:
            # 极低频仍是小瓦片：在前置线程写 payload，由同一 4 瓦片线程池渲染；
            # 它们没有 cleanup 任务，直接作为未缩放分量保留到最终合成。
            low_futs = []
            for ch in range(nch):
                for rec in shared_by_ch[ch]["low_records"]:
                    sem.acquire()
                    try:
                        f = tile_exec.submit(_tile_worker, rec, sem, rt)
                    except Exception:
                        sem.release()
                        raise
                    low_futs.append((ch, f))
            if io_mode in ("memory", "direct"):
                low_arrays = {ch: [] for ch in range(nch)}
                for ch, f in low_futs:
                    low_arrays[ch].append(f.result()["data"])
                low_raw_by_ch = low_arrays
            else:
                for ch, f in low_futs:
                    f.result()
                for ch in range(nch):
                    low_raw_by_ch[ch] = [
                        {"path": r["out_path"], "out_len": int(r["out_len"])}
                        for r in shared_by_ch[ch]["low_records"]]
            del low_futs
        active = list(range(1, last))
        for ch in range(nch):
            sh = shared_by_ch[ch]
            if decomp_mode == "twosided4":
                sh["remaining"] = 2
            else:
                sh["remaining"] = 1 if decomp_mode in ("merged2", "fused2") else (
                    2 if sh["cut"] is not None else 1)
        # 前置结果留在共享字典；所有分解任务只读引用，最后一个组退出时清空。
        pending_decomp = set()
        for ch in range(nch):
            if decomp_mode in ("merged2", "fused2"):
                # 每声道一个worker，从低带一直滚到最高带（中间复用前置z_cut）。
                jobs = [(1, last, True, "up")]
            elif decomp_mode == "twosided4":
                # 每声道2个worker：底端向上算1..meet-1，顶端向下算meet..last-1。
                # 自动取中：44活动带时meet=23；原46带时也是24，保持两半平衡。
                meet = max(2, (last + 1) // 2)
                jobs = [(1, meet, True, "up"), (meet, last, False, "down")]
            else:
                jobs = [(1, shared_by_ch[ch]["cut"] or last, True, "up")]
                if shared_by_ch[ch]["cut"] is not None:
                    jobs.append((shared_by_ch[ch]["cut"], last, False, "up"))
            for st, en, is_low, direction in jobs:
                fut = decomp_exec.submit(_decompose_group, rt, shared_by_ch[ch], ch,
                                         st, en, is_low, fs, ratio, n, run_dir,
                                         float(tile_seconds), tile_exec, sem, band_slots,
                                         direction)
                pending_decomp.add(fut)
        correction_futs = {}
        cleanup_futs = {}
        # 盘模式父线程只存路径；内存模式下 raw 小数组由 future 归到 state，
        # cleanup 取走并在完成后释放，永远不会持有完整 band。
        while pending_decomp or correction_futs or cleanup_futs or rt.bands:
            rt.sample()
            fsets = [x for x in (pending_decomp, set(correction_futs.values()),
                                  set(cleanup_futs.values())) if x]
            if fsets:
                all_futs = set().union(*fsets)
                done, _ = wait(all_futs, timeout=0.05, return_when=FIRST_COMPLETED)
            else:
                done = set(); time.sleep(0.01)
            for f in list(done):
                if f in pending_decomp:
                    res = f.result()
                    pending_decomp.remove(f)
                    rt.decomp_results.append({"ch": res["ch"], "start": res["start"],
                                              "end": res["end"], "worker": res["worker"]})
                elif f in correction_futs.values():
                    key = next(k for k, v in correction_futs.items() if v is f)
                    recs = f.result()
                    del correction_futs[key]
                    rt.bands[key]["post"] = recs
                    rt.bands[key]["stage"] = "clean_submit"
                elif f in cleanup_futs.values():
                    key = next(k for k, v in cleanup_futs.items() if v is f)
                    cres = f.result()
                    rt.final[key] = cres
                    del cleanup_futs[key]
                    with rt.lock:
                        del rt.bands[key]
            # 已注册的 band，等它所有 raw 渲染 future 全完成后才 cleanup。
            with rt.lock:
                band_snapshot = list(rt.bands.items())
            for key, state in band_snapshot:
                if state["stage"] != "await":
                    continue
                # decomp 尚未完成的 band 不在 rt.bands 中；进入这里时记录已齐全。
                futs = state.get("futs", [])
                if futs and not all(f.done() for f in futs):
                    continue
                if io_mode in ("memory", "direct") and futs:
                    state["memory_raw_arrays"] = [f.result()["data"] for f in futs]
                    state["futs"] = []       # 同时释放 future 对结果数组的重复引用
                else:
                    for f in futs:
                        f.result()
                info = state["info"]
                if info["natural_total"] != info["target"]:
                    crdir = run_dir / "_stage" / "corrected" / ("ch%d_k%08d" % (info["ch"], info["k"]))
                    srcs = state.get("post")
                    if srcs is None:
                        # 常规删除路径：raw futs 已完成，路径来自 payload rec；此处从 raw 目录重建。
                        srcs = state["raw_records"]
                    cf = tile_exec.submit(_correct_delete_task, rt, srcs,
                                          info["natural_total"], info["target"], crdir,
                                          float(tile_seconds), fs, ratio)
                    correction_futs[key] = cf
                    state["stage"] = "correcting"
                else:
                    state["stage"] = "clean_submit"
                continue
            # cleanup 需要一个完整的路径列表；提交后在父线程只留 future。
            with rt.lock:
                band_snapshot = list(rt.bands.items())
            for key, state in band_snapshot:
                if state["stage"] != "clean_submit":
                    continue
                info = state["info"]
                if state.get("memory_raw_arrays") is not None:
                    cleanup_inputs = state["memory_raw_arrays"]
                elif "post" in state:
                    raw_recs = state["post"]
                elif state.get("pre_records") is not None:
                    raw_recs = state.get("pre_records")
                else:
                    raw_recs = state["raw_records"]
                if state.get("memory_raw_arrays") is None:
                    if not raw_recs:
                        raise RuntimeError("missing raw tiles before cleanup %s" % (key,))
                    if (_TILE_IO["mode"] in ("memory", "direct") and isinstance(raw_recs[0], dict)
                            and isinstance(raw_recs[0].get("data"), np.ndarray)):
                        cleanup_inputs = [r["data"] for r in raw_recs]
                    else:
                        cleanup_inputs = [r["path"] for r in raw_recs]
                outf = run_dir / "_stage" / "clean" / ("ch%d" % info["ch"]) / ("k%03d.f64" % info["k"])
                cf = tile_exec.submit(_cleanup_worker, rt, cleanup_inputs,
                                      outf, info["lo"], info["hi"], fs, info["ch"], info["k"],
                                      band_slots)
                cleanup_futs[key] = cf
                state["stage"] = "cleanup"
            # 所有 future 完成后循环条件退出。
        for fut in pending_decomp:
            fut.result()
        for fut in correction_futs.values():
            fut.result()
        for fut in cleanup_futs.values():
            fut.result()
        if len(rt.final) != nch * len(active):
            raise RuntimeError("cleanup result count mismatch %d vs %d" % (len(rt.final), nch * len(active)))
        high = np.empty((target, nch), dtype=np.float64)
        low = np.empty((target, nch), dtype=np.float64) if include_sub else None
        for ch in range(nch):
            high[:, ch] = _accumulate_channel(rt, ch, active, target, src2[:, ch], fs, run_dir)
            if include_sub:
                low[:, ch] = _accumulate_low(rt, ch, low_raw_by_ch[ch], target)
        rt.event("done", seconds=round(time.perf_counter() - start, 3))
        stats = {"run_dir": str(run_dir), "seconds": time.perf_counter() - start,
                 "events": rt.events, "peak_rss_mib": rt.peak_rss,
                 "process_cpu_s": time.process_time() - rt.cpu0,
                 "avg_core_busy": ((time.process_time() - rt.cpu0)
                                   / max(time.perf_counter() - start, 1e-9)),
                 "decomp_threads": sorted(set(r["worker"] for r in rt.decomp_results)),
                 "worker_pool_sizes": [front_workers, decomp_workers, tile_workers],
                 "decomp_mode": decomp_mode,
                 "tile_workers": tile_workers,
                 "include_sub": bool(include_sub),
                 "io_mode": io_mode, "requested_io_mode": requested_io_mode,
                 "sub_method": ("linear_time_interp_no_slci_no_cleanup_no_rms_no_posteq"
                                if include_sub else "dropped_legacy")}
        (run_dir / "trace.json").write_text(json.dumps(stats, ensure_ascii=False), encoding="utf-8")
        if verbose:
            print("[lab] done seconds=%.3f peak_rss=%.1f MiB decomp_threads=%s"
                  % (stats["seconds"], stats["peak_rss_mib"], stats["decomp_threads"]),
                  file=sys.stderr)
        if return_components:
            return ((high.reshape(-1), low.reshape(-1)) if mono
                    else (high, low))
        if include_sub:
            high += low
            del low
        return high.reshape(-1) if mono else high
    finally:
        if front_exec is not None:
            front_exec.shutdown(wait=True)
        decomp_exec.shutdown(wait=True)
        tile_exec.shutdown(wait=True)
        if old_affinity is not None:
            _restore_process_affinity(old_affinity)
        _TILE_IO["payloads"].clear()
        _TILE_IO["mode"] = old_io_mode
        _TILE_IO["payloads"] = old_io_payloads
        if not keep_work and "stats" in locals():
            # trace 保留到诊断；删除大中间文件，小 trace 另存到 _lab_traces。
            tr = _LAB_TRACES; tr.mkdir(parents=True, exist_ok=True)
            (tr / (run_dir.name + ".json")).write_text(json.dumps(stats, ensure_ascii=False), encoding="utf-8")
            import shutil
            shutil.rmtree(run_dir, ignore_errors=True)


_LAB_TRACES = Path(__file__).resolve().parent / "_cpu_tiled_lab_traces"


def target_eq(ratio):
    return abs(float(ratio) - 1.0) <= 1e-15


def process_wav_lab(input_path, output_path, ratio=1.2, pitch_semitones=0.0,
                    tile_seconds=TILE_SECONDS, workdir=None, keep_work=False, verbose=True,
                    io_mode="direct", decomp_mode="fused2", tile_workers=N_TILE,
                    cpu_affinity=None):
    """与正式 process_wav(device=cpu) 同参数、同末端 R/p/RMS/EQ，CPU核心走实验室流水线。"""
    input_data, fs_read = sf.read(input_path, always_2d=True, dtype="float64")
    n_input, nch = input_data.shape
    if n_input < 1:
        raise ValueError("输入音频为空")
    input_fs = int(fs_read)
    up = v17.should_upsample_input(input_fs, pitch_semitones)
    gains_up = np.ones(nch, dtype=np.float64)
    if up:
        data, gains_up = v17._upsample_input_to_48000(input_data, input_fs)
        fs_int = int(v17.INPUT_UPSAMPLE_TARGET_FS); n = int(data.shape[0])
    else:
        data = input_data; fs_int = input_fs; n = n_input
    plan = v17.plan_controls(n, fs_int, ratio, pitch_semitones)
    if verbose:
        print("[lab] plan fs=%d frames=%d channels=%d ratio=%.12g pitch=%+.12g target=%d core=%d"
              % (fs_int, n, nch, plan.duration_factor, plan.pitch_semitones,
                 plan.frames_out, plan.frames_core), file=sys.stderr)
    if plan.needs_core:
        high_core, low_core = stretch_signal_cpu_lab(
            data, fs_int, ratio=plan.core_ratio, workdir=workdir,
            tile_seconds=tile_seconds, keep_work=keep_work, verbose=verbose,
            include_sub=True, return_components=True, io_mode=io_mode,
            decomp_mode=decomp_mode, tile_workers=tile_workers,
            cpu_affinity=cpu_affinity)
    else:
        if plan.needs_pitch_resample:
            # 无核心拉伸但有末端重采样：仍需拆出极低频，防止它吃到末端 RMS。
            high_core, low_core = _split_identity_components(data, fs_int)
        else:
            high_core = low_core = None
    if plan.needs_pitch_resample:
        # 末端变调必须走：高频支路照旧做带限重采样+正式 RMS；极低频支路只做
        # 同一个带限重采样，不乘 RMS 增益。
        high_out = v17._resample_bandlimited_to_frames(high_core, plan.frames_out, axis=0)
        low_out = v17._resample_bandlimited_to_frames(low_core, plan.frames_out, axis=0)
        del high_core, low_core
        rms_in = np.sqrt(np.mean(data * data, axis=0))
        rms_out = np.sqrt(np.mean(high_out * high_out, axis=0))
        g = np.divide(rms_in, rms_out, out=np.ones(nch), where=rms_out > 0)
        high_out *= g
        y_out = high_out
        y_out += low_out
        del high_out, low_out
    else:
        if plan.needs_core:
            y_out = high_core
            y_out += low_core
            del high_core, low_core
        else:
            y_out = data.copy()
    if y_out.shape[0] != plan.frames_out:
        raise RuntimeError("output frames mismatch")
    pre = float(np.max(np.abs(y_out))) if y_out.size else 0.0
    norm_gain = 1.0
    if pre > 1.0:
        norm_gain = 1.0 / pre
        y_out *= norm_gain
    post = float(np.max(np.abs(y_out))) if y_out.size else 0.0
    sf.write(str(output_path), y_out, fs_int, format="FLAC", subtype="PCM_24")
    info = {"frames": int(plan.frames_out), "fs": fs_int, "channels": nch,
            "band_layout": v17.BAND_LAYOUT_NAME, "device": "cpu_lab",
            "input_fs": input_fs, "input_frames": n_input, "working_fs": fs_int,
            "working_frames": n, "input_upsampled_to_48000": bool(up),
            "below_20": "complementary_lowband_linear_time_interp",
            "below_20_rms_restore": False, "below_20_post_eq": False,
            "below_20_pitch_resample": True, "below_20_peak_normalize": True,
            "low_split_hz": float(_fixed_band_edges()[1]),
            "post_eq": "input_band_energy_eq_then_static_white_noise",
            "io_mode": ("disk" if io_mode in ("memory", "direct") and plan.needs_core
                        and plan.core_ratio < 1.0 else io_mode),
            "requested_io_mode": io_mode,
            "decomp_mode": decomp_mode,
            "tile_workers": int(tile_workers),
            "cpu_affinity": ({k: list(v) for k, v in _normalize_thread_affinity(cpu_affinity).items()}
                             if isinstance(cpu_affinity, dict) else
                             (list(_normalize_cpu_affinity(cpu_affinity))
                              if _normalize_cpu_affinity(cpu_affinity) is not None else None)),
            "peak": post, "pre_normalize_peak": pre,
            "normalized_to_0dbfs": bool(pre > 1.0), "normalize_gain": norm_gain,
            "ratio": float(ratio), "pitch_semitones": float(pitch_semitones),
            "core_ratio": plan.core_ratio, "core_frames": plan.frames_core,
            "path": str(output_path), "tile_seconds": float(tile_seconds)}
    if verbose:
        print("[lab] written %s format=FLAC subtype=PCM_24 peak=%.9f" % (output_path, post), file=sys.stderr)
    return info


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="V17 CPU 2+4+4 tiled 实验室版")
    ap.add_argument("input"); ap.add_argument("output")
    ap.add_argument("--ratio", type=float, default=1.1034)
    ap.add_argument("--pitch", type=float, default=1.0)
    ap.add_argument("--tile-seconds", type=float, default=TILE_SECONDS)
    ap.add_argument("--workdir", default=None)
    ap.add_argument("--keep-work", action="store_true")
    ap.add_argument("--io-mode", choices=("direct", "memory", "disk"), default="direct")
    ap.add_argument("--decomp-mode", choices=("split4", "merged2", "twosided4", "fused2"),
                    default="fused2")
    ap.add_argument("--tile-workers", type=int, default=N_TILE)
    ap.add_argument("--cpu-affinity", default=None,
                    help="限制整个处理进程的逻辑CPU，如 0,2,4,6；默认不限制")
    a = ap.parse_args(argv)
    process_wav_lab(a.input, a.output, a.ratio, a.pitch, a.tile_seconds,
                    a.workdir, a.keep_work, io_mode=a.io_mode, decomp_mode=a.decomp_mode,
                    tile_workers=a.tile_workers, cpu_affinity=a.cpu_affinity)


if __name__ == "__main__":
    main()
