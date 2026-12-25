#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""V17 tiled 实验室 GPU 分支。

默认标准流程 decomp_mode="gpu2pipe"（2026-12-25 定稿）：
  2个合并“前置+分解”worker（每声道1个，GPU前置后连续上行1..44带）
  → 零容量会合（不设中间显存栈）
  → 6个GPU瓦片worker（15秒分块）
  → 零容量整带包会合（合成前也不设栈）
  → 2个合成worker（每声道1个：拼接raw/FFT cleanup/累加/RMS/后EQ）。

2026-12-25优化：clean带留GPU上乘逐带增益并累加，RMS/累加用float64，仅最终声道结果回CPU。
GPU混合精度（用户2026-12-25确定）：前置/分解的z累积和带间相减保持float64
（float32会在窄带相减中严重失真）；tile渲染、cleanup FFT、后EQ的数据张量为float32。
cleanup gain构造仍用float64复数z（避免零点相消）再转float32缓存；位置/频率坐标、
RMS、峰值与逐带累加保持float64。cleanup频率响应LRU跨声道用CUDA Event同步，
EQ gain在worker启动后预热。批处理用
--batch-manifest（JSON数组）同一进程连续处理，复用torch/CUDA上下文。

本模块是桌面界面和命令行默认使用的 GPU 后端，也为正式 CPU 主线（1–2 声道）提供
纯 CPU 的 gpu2pipe 数值实现：`v17.process_wav(device="cpu")` 调用
`process_wav_cpu_gpu_style()` → `decomp_mode="fused2"`。CPU 与默认 GPU 路径共用
固定 H46 合并带表、极低频线性支路、逐带能量校正以及 GPU 同式的 float32 cleanup/EQ；
CPU 侧不导入 torch/CUDA。当前 GPU 默认流程只覆盖双声道、io_mode=direct、ratio>=1。
gpu8/gpu8stack/gpu8full/gpu4full/gpu4pipe保留为历史对照。
"""
from __future__ import annotations

import gc
import json
import math
import os
import pickle
import queue
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import weakref
from collections import OrderedDict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from fractions import Fraction
from pathlib import Path

for _name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
              "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ.setdefault(_name, "1")

import numpy as np
import soundfile as sf
from scipy import signal

from ..core import v17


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
# gpu8stack：最多同时留在显存里的未消费整带数。30秒片段共88条活动带，
# 96可一次容纳两声道全部活动带；容量满仍会阻塞生产者（真回压）。
VRAM_STACK_BANDS = 96
# 栈版实测：最小达到消费吞吐平台的N=5，按用户规则留2个余量，实际取7。
GPU8STACK_TILE_WORKERS = 7
# gpu8full重测：最小达到消费吞吐平台的N=4（消费完成中位约2.02s）；按+N=6。
GPU8FULL_TILE_WORKERS = 6
# gpu4full：4分解worker/twosided4；全曲实测N4/S24最优且内存低于8分解版。
GPU4FULL_TILE_WORKERS = 4
GPU4FULL_VRAM_STACK_BANDS = 24
# gpu4pipe：4分解→4渲染→2合成（每声道1个）；合成队列每声道最多2条band包。
GPU4PIPE_TILE_WORKERS = 4
GPU4PIPE_VRAM_STACK_BANDS = 24
GPU4PIPE_SYNTH_QUEUE_BANDS = 2
# gpu2pipe合成前整带包队列容量：0=零容量会合（不设栈，tile必须直接交给等待的合成worker）。
GPU2PIPE_SYNTH_QUEUE_BANDS = 0
# gpu2pipe：每声道1个合并“前置+分解”worker（总2），8个15秒瓦片渲染，2个合成（每声道1）；
# 中间和合成前都用零容量会合队列（全程不设栈）。
GPU2PIPE_TILE_WORKERS = 6
GPU2PIPE_VRAM_STACK_BANDS = 0
GPU2PIPE_TILE_SECONDS = 15.0
GPU2PIPE_SYNTH_WORKERS = 2
GPU2PIPE_SYNTH_PER_CHANNEL = 1
# cleanup阶段提前释放：每条带cleanup和入累加器后，若allocator的reserved超过该软阈值，
# 就把当前已有的空闲块归还驱动（只清inactive缓存，不影响活跃张量/EQ必需的gain）。
# 可用STRETCH_CLEANUP_SOFT_MIB覆盖；0=关闭（仅对照）。默认3GiB。
GPU2PIPE_CLEANUP_SOFT_RESERVED_MIB = float(os.environ.get("STRETCH_CLEANUP_SOFT_MIB", "3072"))
# 当前全长标准路线的显存预检：用本机RTX4060Ti两实测点标定的reserved峰值
# （208.1s n=9,178,680→8686MiB；302.1s n=13,322,927→13512MiB），留10%余量。
# 这是经验守卫，不是分配器内部分解公式；超过预算必须走长文件分段流程。
GPU2PIPE_GUARD_FRACTION = 0.90
GPU2PIPE_GUARD_SLOPE_MIB_PER_FRAME = 0.00116450588
GPU2PIPE_GUARD_INTERCEPT_MIB = -2002.62683
_GPU_TOTAL_MEMORY_MIB_NOINIT_CACHE = None


def _gpu2pipe_estimate_reserved_mib(n):
    return max(1024.0, GPU2PIPE_GUARD_INTERCEPT_MIB
               + GPU2PIPE_GUARD_SLOPE_MIB_PER_FRAME * float(n))


def _gpu_total_memory_mib_noinit():
    """查询整卡显存但不在当前进程初始化CUDA（优先nvidia-smi；用于隔离执行的父进程）。"""
    global _GPU_TOTAL_MEMORY_MIB_NOINIT_CACHE
    if _GPU_TOTAL_MEMORY_MIB_NOINIT_CACHE is not None:
        return _GPU_TOTAL_MEMORY_MIB_NOINIT_CACHE
    env_mib = os.environ.get("STRETCH_GPU_TOTAL_MIB")
    if env_mib:
        _GPU_TOTAL_MEMORY_MIB_NOINIT_CACHE = float(env_mib)
        return _GPU_TOTAL_MEMORY_MIB_NOINIT_CACHE
    try:
        rr = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, check=True)
        vals = [float(x.strip()) for x in rr.stdout.splitlines() if x.strip()]
        if vals:
            _GPU_TOTAL_MEMORY_MIB_NOINIT_CACHE = float(vals[0])
            return _GPU_TOTAL_MEMORY_MIB_NOINIT_CACHE
    except Exception:
        pass
    # 极端回退：系统没nvidia-smi时才让torch查询（会初始化CUDA，仅影响隔离的彻底程度）。
    import torch
    if not torch.cuda.is_available():
        return None
    _GPU_TOTAL_MEMORY_MIB_NOINIT_CACHE = float(
        torch.cuda.get_device_properties(torch.cuda.current_device()).total_memory / 1048576.0)
    return _GPU_TOTAL_MEMORY_MIB_NOINIT_CACHE


def _gpu2pipe_memory_guard(n, target, decomp_mode):
    """全长gpu2pipe预算预检；返回模型信息或抛MemoryError。超预算先拒绝，避免CUDA OOM。"""
    if decomp_mode != "gpu2pipe" or os.environ.get("STRETCH_ALLOW_OVERBUDGET") == "1":
        return None
    total_mib = _gpu_total_memory_mib_noinit()
    if total_mib is None:
        return None
    budget_mib = total_mib * GPU2PIPE_GUARD_FRACTION
    est_mib = _gpu2pipe_estimate_reserved_mib(n)
    if est_mib > budget_mib:
        raise MemoryError(
            "gpu2pipe全长标准路线显存预算不足：n=%d,target=%d时按当前实测模型预计reserved≈%.0f MiB，"
            "超过本卡总显存%.0f MiB的%.0f%%(=%.0f MiB)。已拒绝，避免CUDA OOM。"
            "请使用长文件分段模式，或设置STRETCH_ALLOW_OVERBUDGET=1仅供人工试验。"
            % (int(n), int(target), est_mib, total_mib, 100 * GPU2PIPE_GUARD_FRACTION, budget_mib))
    return {"estimated_reserved_mib": round(est_mib, 1),
            "gpu_total_mib": round(total_mib, 1), "budget_mib": round(budget_mib, 1)}


def _preflight_output_write(output_path, fs, nch, probe_frames=256):
    """处理前写冒烟：在最终输出同目录真实写出FLAC PCM24小探针并读回，失败则立刻报错。

    这一步在读取整首音频/剪口规划/提交GPU或CPU线程之前调用；探针成功即删除，不把空文件
    冒充成品。若目标文件已存在，只用追加模式打开一次确认有写权限，不截断/改写原内容。
    """
    out = Path(output_path)
    parent = out.parent if str(out.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
        if out.exists() and out.is_dir():
            raise IsADirectoryError("输出路径是一个目录: %s" % out)
        probe = parent / (".stretch_write_probe_%d_%s.flac" % (os.getpid(), uuid.uuid4().hex[:10]))
        try:
            n = int(probe_frames)
            sf.write(str(probe), np.zeros((n, int(nch)), dtype=np.float64), int(fs),
                     format="FLAC", subtype="PCM_24")
            st = probe.stat()
            back = sf.info(str(probe))
            if st.st_size <= 0 or int(back.frames) != n:
                raise IOError("探针写出后不可读或为空: size=%d frames=%s" % (st.st_size, back.frames))
            if out.exists():
                with open(out, "ab"):
                    pass
            size = int(st.st_size)
        finally:
            try:
                probe.unlink()
            except FileNotFoundError:
                pass
    except Exception as exc:
        raise RuntimeError("输出目录写入冒烟失败，尚未开始处理音频：%s；目录=%s；原始错误=%s。"
                           "请检查目录权限/磁盘空间/输出文件是否被占用后重试。"
                           % (output_path, parent, exc)) from exc
    return {"dir": str(parent.resolve()), "probe_bytes": size, "probe_frames": int(n),
            "format": "FLAC", "subtype": "PCM_24"}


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


class _VRAMBandStack(queue.Queue):
    """GPU整带的线程安全FIFO；None为结束哨兵，不计入深度/条数。"""

    def __init__(self, max_items):
        super().__init__(maxsize=max(1, int(max_items)))
        self._stats_lock = threading.Lock()
        self.max_depth = 0
        self.put_wait_total = 0.0
        self.get_wait_total = 0.0
        self.puts = 0
        self.gets = 0

    def _put(self, item):
        super()._put(item)
        if item is not None:
            with self._stats_lock:
                self.puts += 1
                self.max_depth = max(self.max_depth, len(self.queue))

    def _get(self):
        item = super()._get()
        if item is not None:
            with self._stats_lock:
                self.gets += 1
        return item

    def put(self, item, block=True, timeout=None):
        t0 = time.perf_counter()
        super().put(item, block=block, timeout=timeout)
        if item is not None:
            with self._stats_lock:
                self.put_wait_total += time.perf_counter() - t0

    def get(self, block=True, timeout=None):
        t0 = time.perf_counter()
        item = super().get(block=block, timeout=timeout)
        if item is not None:
            with self._stats_lock:
                self.get_wait_total += time.perf_counter() - t0
        return item

    def snapshot(self):
        with self._stats_lock:
            return {"max_items": int(self.maxsize), "max_depth": int(self.max_depth),
                    "puts": int(self.puts), "gets": int(self.gets),
                    "put_wait_total_s": round(self.put_wait_total, 6),
                    "get_wait_total_s": round(self.get_wait_total, 6)}


_HANDOFF_EMPTY = object()


class _DirectBandHandoff:
    """零容量会合队列：put只有遇到正在get的消费者才返回，没有存储槽。

    每个等待的consumer先登记一个ticket；producer直接写进第一个等待者的ticket。
    因此队列永远没有缓冲整带，不是maxsize=1。
    """

    def __init__(self):
        self.cv = threading.Condition()
        self.waiters = deque()
        self.closed = False
        self.max_items = 0
        self.maxsize = 0
        self.max_depth = 0
        self.puts = 0
        self.gets = 0
        self.put_wait_total = 0.0
        self.get_wait_total = 0.0
        self._stats_lock = threading.Lock()

    def qsize(self):
        return 0

    def put(self, item):
        t0 = time.perf_counter()
        with self.cv:
            while not self.waiters and not self.closed:
                self.cv.wait()
            if self.closed:
                raise RuntimeError("direct handoff closed before producer delivery")
            ticket = self.waiters.popleft()
            ticket["item"] = item
            if item is not None:
                self.puts += 1
            self.cv.notify_all()
        with self._stats_lock:
            self.put_wait_total += time.perf_counter() - t0

    def get(self):
        t0 = time.perf_counter()
        ticket = {"item": _HANDOFF_EMPTY}
        with self.cv:
            self.waiters.append(ticket)
            self.cv.notify_all()
            while ticket["item"] is _HANDOFF_EMPTY and not self.closed:
                self.cv.wait()
            if ticket["item"] is _HANDOFF_EMPTY and self.closed:
                try:
                    self.waiters.remove(ticket)
                except ValueError:
                    pass
                return None
            item = ticket["item"]
            if item is not None:
                self.gets += 1
        with self._stats_lock:
            self.get_wait_total += time.perf_counter() - t0
        return item

    def snapshot(self):
        with self.cv:
            return {"max_items": 0, "max_depth": 0, "puts": int(self.puts),
                    "gets": int(self.gets),
                    "put_wait_total_s": round(self.put_wait_total, 6),
                    "get_wait_total_s": round(self.get_wait_total, 6),
                    "rendezvous": True}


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


def _gpu_import():
    """延迟导入torch；本模块的CPU默认路径完全不依赖或初始化CUDA。"""
    try:
        import torch
    except Exception as exc:
        raise RuntimeError("gpu8 不可用：未能导入 torch（%s）" % exc) from exc
    if not torch.cuda.is_available():
        raise RuntimeError("gpu8 不可用：torch 已导入但 CUDA 不可用")
    return torch


def _gpu_partition(edges):
    """44条活动带按带数四等分；返回4个连续块及高低半区共享的带号分界。

    当前表：活动带1..44，四分块[1,12)、[12,23)、[23,34)、[34,45)，
    每块11条。高低半区分界带号=23，频点是edges[23]=2940.667788792Hz；
    不是原先H46内部的5120Hz边界。带0的互补直通支路不参与计数。
    """
    last = len(edges) - 1
    active = last - 1
    if active < 4 or active % 4:
        raise ValueError("gpu8 需要活动带数可被4整除，实际%d" % active)
    q = active // 4
    cuts = [1 + i * q for i in range(5)]
    return {"last": last, "quarter": q, "cuts": cuts, "meet_idx": cuts[2]}


def _gpu_irfft_highpass(torch, X, freqs, edge, width, df, nyq, n, device):
    """CUDA float64：按v17._step同一公式生成上边界高通累积的irfft。

    返回 z_k=irfft(X*h_k)。k带信号=z_k-z_{k+1}。公式中保留[-60,60]
    clip、减去零频基线并归一化，避免把CPU版的掩码语义换成近似带窗。
    """
    if edge <= 0.0:
        F = X
    elif edge >= nyq:
        return torch.zeros(n, dtype=torch.float64, device=device)
    else:
        w = max(4.0 * df, 0.05 * edge if width is None else float(width))
        z = torch.clamp((freqs - float(edge)) / w, -60.0, 60.0)
        h = torch.exp(-z)
        h.add_(1.0)
        h.reciprocal_()
        base = 1.0 / (1.0 + math.exp(-min(60.0, max(-60.0, -float(edge) / w))))
        h.sub_(base).div_(1.0 - base)
        # torch 的 ComplexDouble 结果不能原地写回 Double；这里生成复数积。
        F = X * h
    return torch.fft.irfft(F, n=n)


def _gpu_front_task(rt, ch, xch, fs, low_dir=None, ratio=None, tile_seconds=None,
                    stream=None, need_cut=True, compute_meet=True):
    """每个声道一个GPU前置：rfft + z_first + 高低分界z_meet。

    gpu8full：前置另算z_meet并共享给4个中段起点worker。
    gpu4full/twosided4：不需要前置算z_meet；两段worker分别从z_first、z_top向中间。
    """
    _pin_worker_thread(rt, "front")
    t_start = time.perf_counter()
    c_start = time.thread_time()
    t = threading.current_thread().name
    torch = _gpu_import()
    device = torch.device("cuda")
    n = int(xch.size)
    edges = _fixed_band_edges()
    widths = v17.band_transition_widths(edges, float(fs) / n)
    part = _gpu_partition(edges)
    df = STANDARD_BAND_FS / n
    nyq = float(fs) / 2.0
    if stream is None:
        stream = torch.cuda.Stream()
    ev0 = torch.cuda.Event(enable_timing=True)
    ev1 = torch.cuda.Event(enable_timing=True)
    with torch.cuda.stream(stream):
        ev0.record(stream)
        # 前端/分解的z累积与带间相减必须保持float64：实测rfft/irfft float32会使
        # 窄带相减后全段波形失真（相关系数仅0.335）。tile/cleanup/EQ才是float32。
        xt = torch.from_numpy(np.ascontiguousarray(xch, dtype=np.float64)).to(device)
        X = torch.fft.rfft(xt)
        del xt
        freqs = torch.fft.rfftfreq(n, d=1.0 / float(fs), device=device,
                                  dtype=torch.float64)
        z_first_gpu = _gpu_irfft_highpass(
            torch, X, freqs, edges[1], widths[1], df, nyq, n, device)
        if compute_meet:
            z_meet_gpu = _gpu_irfft_highpass(
                torch, X, freqs, edges[part["meet_idx"]], widths[part["meet_idx"]],
                df, nyq, n, device)
        else:
            z_meet_gpu = None
        ev1.record(stream)
    stream.synchronize()
    gpu_ms = float(ev0.elapsed_time(ev1))
    z_first_cpu = z_first_gpu.detach().to("cpu", dtype=torch.float64).numpy().copy()

    # 与CPU前置相同的极低频互补支路：z_first以下=x-z_first，只做线性时间插值。
    low_records = None
    if low_dir is not None:
        low = np.ascontiguousarray(xch - z_first_cpu, dtype=np.float64)
        target = int(round(float(ratio) * n))
        low_records = _plan_linear_payloads(
            low, target, float(tile_seconds), float(fs), float(ratio), low_dir)
        del low
        gc.collect()
        rt.event("low_band_linearised", ch=ch, worker=t, target=target,
                 tiles=len(low_records), rms=False, post_eq=False,
                 cleanup=False, below_20=True, low_split_hz=float(edges[1]),
                 backend="gpu8")

    # cut 只保留作信息字段；gpu8 的调度切分按带号，不使用5120Hz z_cut。
    cut = next((i for i, e in enumerate(edges)
                if abs(e - v17.H46_SPLIT_HZ) < 1e-7), None)
    rt.event("front_done", ch=ch, worker=t, frames=n,
             bands=part["last"] - 2, cut=cut, fs=float(fs),
             wall_s=round(time.perf_counter() - t_start, 6),
             cpu_s=round(time.thread_time() - c_start, 6),
             backend="gpu8", gpu_ms=round(gpu_ms, 6),
             meet_idx=int(part["meet_idx"]),
             meet_hz=float(edges[part["meet_idx"]]))
    return {"X": X, "freqs": freqs, "edges": edges, "widths": widths,
            "z_first": z_first_gpu, "z_meet": z_meet_gpu,
            "z_cut": None, "cut": cut, "thread": t,
            "low_records": low_records, "gpu_quadrant": part,
            "gpu_device": str(device), "gpu_stream": stream.cuda_stream,
            "fs": float(fs), "n": int(n)}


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


def _gpu_decompose_group(rt, shared, ch, start, end, direction, source_key,
                         fs, ratio, n, run_dir, tile_seconds, tile_executor,
                         sem, band_slots, stream=None):
    """GPU分解worker：只负责一个11带连续块，方向up或down。

    每声道四条任务：
      up   [1,12)  从z_first(edge[1])出发；
      down [12,23) 从z_meet(edge[23])出发；
      up   [23,34) 从z_meet(edge[23])出发；
      down [34,45) 从z_top=0(edge[45])出发。
    高/低半区分界的z_meet是前置共享张量，不修改、不各算一套。每条带仍
    写成CPU数组后走与CPU版完全相同的找峰/瓦片计划/cleanup/后EQ路径。
    """
    t = threading.current_thread().name
    _pin_worker_thread(rt, "decomp")
    torch = _gpu_import()
    device = torch.device("cuda")
    if stream is None:
        stream = torch.cuda.Stream()
    if direction not in ("up", "down"):
        raise ValueError("direction must be up or down")
    edges = shared["edges"]
    widths = shared["widths"]
    X = shared["X"]
    freqs = shared["freqs"]
    last = len(edges) - 1
    df = STANDARD_BAND_FS / n
    nyq = float(fs) / 2.0
    gpu_band_ms_total = 0.0
    gpu_wall0 = time.perf_counter()
    evw0 = torch.cuda.Event(enable_timing=True)
    evw1 = torch.cuda.Event(enable_timing=True)
    with torch.cuda.stream(stream):
        evw0.record(stream)
        if direction == "up":
            z_prev = shared[source_key].clone()
            k_iter = range(start, end)
            z_above = None
        else:
            if source_key == "z_top":
                z_above = torch.zeros(n, dtype=torch.float64, device=device)
            else:
                # 只读同一份分界；后续循环只会把局部名换到新张量，不改这里的值。
                z_above = shared[source_key]
            k_iter = range(end - 1, start - 1, -1)
            z_prev = None
        evwp = evw1
        try:
            for k in k_iter:
                # 与CPU版同一背压：带生成前先确保有清理名额。等待算作上游阻塞。
                wait0 = time.perf_counter()
                band_slots.acquire()
                slot_wait = time.perf_counter() - wait0
                registered = False
                try:
                    bt0 = time.perf_counter()
                    bc0 = time.thread_time()
                    ev0 = torch.cuda.Event(enable_timing=True)
                    ev1 = torch.cuda.Event(enable_timing=True)
                    ev0.record(stream)
                    if direction == "up":
                        if k + 1 < last:
                            z_next = _gpu_irfft_highpass(
                                torch, X, freqs, edges[k + 1], widths[k + 1],
                                df, nyq, n, device)
                        else:
                            z_next = torch.zeros(n, dtype=torch.float64, device=device)
                        band_gpu = z_prev - z_next
                        z_prev = z_next
                    else:
                        z_cur = _gpu_irfft_highpass(
                            torch, X, freqs, edges[k], widths[k],
                            df, nyq, n, device)
                        band_gpu = z_cur - z_above
                        z_above = z_cur
                    ev1.record(stream)
                    band = band_gpu.detach().to("cpu", dtype=torch.float64).numpy()
                    del band_gpu
                    ev1.synchronize()
                    gpu_band_ms = float(ev0.elapsed_time(ev1))
                    gpu_band_ms_total += gpu_band_ms
                    band_nbytes = int(band.nbytes)
                    rt.band_in_power[(ch, k)] = float(
                        np.dot(band.ravel(), band.ravel()) / int(band.size))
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
                    plan_is_prerendered = isinstance(plan, dict) and plan.get("pre_rendered")
                    if not plan_is_prerendered:
                        records = plan["records"] if isinstance(plan, dict) else plan
                        pre_this = None
                    else:
                        records = []
                        pre_this = list(plan["records"])
                        rt.event("degenerate_prerender", ch=ch, k=k, tag=plan.get("tag"),
                                 worker=t)
                    band = None
                    rt.event("band_released", ch=ch, k=k, worker=t, nbytes=band_nbytes,
                             released=True, buffer_pooled=False, tiles=len(records),
                             gen_wall_s=round(gen_wall_s, 6), gen_cpu_s=round(gen_cpu_s, 6),
                             plan_wall_s=round(time.perf_counter() - pt0, 6),
                             plan_cpu_s=round(time.thread_time() - pc0, 6),
                             slot_wait_s=round(slot_wait, 6),
                             backend="gpu8", gpu_band_ms=round(gpu_band_ms, 6))
                    band_futs = []
                    sem_wait = 0.0
                    for rec in records:
                        sw = time.perf_counter()
                        sem.acquire()
                        sem_wait += time.perf_counter() - sw
                        try:
                            f = tile_executor.submit(_tile_worker, rec, sem, rt)
                        except Exception:
                            sem.release()
                            raise
                        band_futs.append(f)
                    rt.event("band_tiles_submitted", ch=ch, k=k, worker=t,
                             tiles=len(band_futs), sem_wait_s=round(sem_wait, 6),
                             backend="gpu8")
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
            evwp.record(stream)
        finally:
            if direction == "up":
                z_prev = None
            else:
                z_above = None
    stream.synchronize()
    worker_gpu_ms = float(evw0.elapsed_time(evw1)) if evw1.query() else 0.0
    gpu_wall = time.perf_counter() - gpu_wall0
    rt.event("group_done", ch=ch, start=start, end=end, worker=t,
             direction=direction, source=source_key, backend="gpu8",
             gpu_band_ms_total=round(gpu_band_ms_total, 6),
             gpu_wall_s=round(gpu_wall, 6),
             worker_gpu_event_ms=round(worker_gpu_ms, 6))
    return {"ok": True, "ch": ch, "start": start, "end": end, "worker": t,
            "bands": int(end - start), "backend": "gpu8",
            "direction": direction, "source": source_key}


def _gpu_decompose_stack_group(rt, shared, ch, start, end, direction, source_key,
                               stack, stream=None, backend_label="gpu8stack"):
    """显存栈生产端：只做GPU掩码/irfft，整带压栈；不D2H、不找峰、不计划。"""
    t = threading.current_thread().name
    _pin_worker_thread(rt, "decomp")
    torch = _gpu_import()
    device = torch.device("cuda")
    if stream is None:
        stream = torch.cuda.Stream()
    if direction not in ("up", "down"):
        raise ValueError("direction must be up or down")
    edges = shared["edges"]
    widths = shared["widths"]
    X = shared["X"]
    freqs = shared["freqs"]
    last = len(edges) - 1
    n = int(shared["n"])
    df = STANDARD_BAND_FS / n
    fs = float(shared["fs"])
    nyq = fs / 2.0
    gpu_band_ms_total = 0.0
    gpu_wall0 = time.perf_counter()
    with torch.cuda.stream(stream):
        if direction == "up":
            z_prev = shared[source_key].clone()
            k_iter = range(start, end)
            z_above = None
        else:
            if source_key == "z_top":
                z_above = torch.zeros(n, dtype=torch.float64, device=device)
            else:
                z_above = shared[source_key]
            k_iter = range(end - 1, start - 1, -1)
            z_prev = None
        try:
            for k in k_iter:
                bt0 = time.perf_counter()
                bc0 = time.thread_time()
                ev0 = torch.cuda.Event(enable_timing=True)
                ev1 = torch.cuda.Event(enable_timing=True)
                ev0.record(stream)
                if direction == "up":
                    if k + 1 < last:
                        z_next = _gpu_irfft_highpass(
                            torch, X, freqs, edges[k + 1], widths[k + 1],
                            df, nyq, n, device)
                    else:
                        z_next = torch.zeros(n, dtype=torch.float64, device=device)
                    band_gpu = z_prev - z_next
                    z_prev = z_next
                else:
                    z_cur = _gpu_irfft_highpass(
                        torch, X, freqs, edges[k], widths[k],
                        df, nyq, n, device)
                    band_gpu = z_cur - z_above
                    z_above = z_cur
                ev1.record(stream)
                # 只等本worker本次irfft完成，随后交出不依附于流调度的成品张量。
                ev1.synchronize()
                gpu_ms = float(ev0.elapsed_time(ev1))
                gpu_band_ms_total += gpu_ms
                gen_wall_s = time.perf_counter() - bt0
                gen_cpu_s = time.thread_time() - bc0
                nbytes = int(band_gpu.numel() * band_gpu.element_size())
                rt.event("gpu_band_ready", ch=ch, k=k, worker=t,
                         backend=backend_label, gpu_ms=round(gpu_ms, 6),
                         gen_wall_s=round(gen_wall_s, 6),
                         gen_cpu_s=round(gen_cpu_s, 6), nbytes=nbytes)
                tp = time.perf_counter()
                stack.put({"ch": ch, "k": k, "band": band_gpu,
                           "gpu_ms": gpu_ms, "producer": t})
                push_wait = time.perf_counter() - tp
                del band_gpu
                rt.event("vram_push", ch=ch, k=k, worker=t,
                         backend=backend_label, push_wait_s=round(push_wait, 6),
                         depth=int(stack.qsize()),
                         max_depth=int(stack.max_depth))
        finally:
            if direction == "up":
                z_prev = None
            else:
                z_above = None
    stream.synchronize()
    gpu_wall = time.perf_counter() - gpu_wall0
    rt.event("group_done", ch=ch, start=start, end=end, worker=t,
             direction=direction, source=source_key, backend=backend_label,
             gpu_band_ms_total=round(gpu_band_ms_total, 6),
             gpu_wall_s=round(gpu_wall, 6))
    with rt.lock:
        shared["remaining"] -= 1
        if shared["remaining"] == 0:
            shared.clear()
    rt.sample()
    return {"ok": True, "ch": ch, "start": start, "end": end, "worker": t,
            "bands": int(end - start), "backend": backend_label,
            "direction": direction, "source": source_key}


def _gpu_front_decompose_stack_channel(rt, ch, xch, fs, low_dir, ratio,
                                       tile_seconds, stack, stream, front_ready,
                                       front_shared, front_errors,
                                       backend_label="gpu2pipe"):
    """gpu2pipe的每声道1个合并worker：同一线程先做GPU前置，再连续上行1..44。"""
    try:
        shared = _gpu_front_task(
            rt, ch, xch, fs, low_dir, ratio, tile_seconds, stream,
            True, False)
        shared["remaining"] = 1
        front_shared[ch] = shared
        front_errors[ch] = None
        front_ready.set()
        edges = shared["edges"]
        last = len(edges) - 1
        return _gpu_decompose_stack_group(
            rt, shared, ch, 1, last, "up", "z_first", stack, stream, backend_label)
    except BaseException as exc:
        front_errors[ch] = exc
        front_ready.set()
        raise


def _vram_stack_consumer(rt, stack, fs, ratio, n, tile_seconds, target):
    """显存栈消费端：领一整带，D2H→找峰/计划→本带全部瓦片→cleanup。

    一个worker一次只领一条带，所有工作在本线程内顺序完成，不把子瓦片再投回
    同一个线程池等待，因此不会自占线程池死锁。多个worker之间只并行处理不同带。
    """
    _pin_worker_thread(rt, "tile")
    t = threading.current_thread().name
    done = 0
    while True:
        tg = time.perf_counter()
        rec = stack.get()
        get_wait = time.perf_counter() - tg
        if rec is None:
            break
        ch = int(rec["ch"]); k = int(rec["k"])
        gpu_ms = float(rec.get("gpu_ms", 0.0))
        producer = rec.get("producer", "")
        band_gpu = rec.pop("band")
        band = band_gpu.detach().cpu().numpy()
        del band_gpu
        d2h_done = time.perf_counter()
        d2h_s = d2h_done - tg
        band_nbytes = int(band.nbytes)
        rt.band_in_power[(ch, k)] = float(
            np.dot(band.ravel(), band.ravel()) / int(band.size))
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
        plan_is_prerendered = isinstance(plan, dict) and plan.get("pre_rendered")
        if not plan_is_prerendered:
            records = plan["records"] if isinstance(plan, dict) else plan
            pre_this = None
        else:
            records = []
            pre_this = list(plan["records"])
            rt.event("degenerate_prerender", ch=ch, k=k, tag=plan.get("tag"),
                     worker=t)
        plan_wall = time.perf_counter() - pt0
        plan_cpu = time.thread_time() - pc0
        band = None
        rt.event("band_released", ch=ch, k=k, worker=t, nbytes=band_nbytes,
                 released=True, buffer_pooled=False, tiles=len(records),
                 gen_wall_s=round(d2h_s, 6), gen_cpu_s=round(gpu_ms / 1000.0, 6),
                 plan_wall_s=round(plan_wall, 6), plan_cpu_s=round(plan_cpu, 6),
                 slot_wait_s=0.0, get_wait_s=round(get_wait, 6),
                 backend="gpu8stack", gpu_band_ms=round(gpu_ms, 6),
                 producer=producer)
        raw_arrays = []
        if not plan_is_prerendered:
            for trec in records:
                tt0 = time.perf_counter()
                cc0 = time.thread_time()
                result = _render_tile(trec)
                rr = {"path": None, "frames": int(result["frames"]),
                      "mode": result.get("mode"), "data": result["data"]}
                raw_arrays.append(np.ascontiguousarray(rr.pop("data"), dtype="<f8"))
                rt.event("tile_done", worker=t, mode=rr.get("mode"),
                         frames=int(result["frames"]),
                         wall_s=round(time.perf_counter() - tt0, 6),
                         cpu_s=round(time.thread_time() - cc0, 6),
                         backend="gpu8stack")
            cleanup_inputs = raw_arrays
        else:
            if pre_this and isinstance(pre_this[0], dict) and isinstance(pre_this[0].get("data"), np.ndarray):
                cleanup_inputs = [r["data"] for r in pre_this]
            else:
                cleanup_inputs = [str(r["path"]) for r in pre_this]
        if plan_is_prerendered:
            if cleanup_inputs and isinstance(cleanup_inputs[0], np.ndarray):
                raw_total = int(sum(int(a.size) for a in cleanup_inputs))
            else:
                raw_total = int(sum(Path(p).stat().st_size // 8 for p in cleanup_inputs))
        else:
            raw_total = int(sum(int(a.size) for a in raw_arrays))
        if raw_total != int(target):
            raise RuntimeError("stack consumer raw total mismatch ch%d k%d: %d vs %d"
                               % (ch, k, raw_total, int(target)))
        cc0 = time.perf_counter()
        outf = rt.run_dir / "_stage" / "clean" / ("ch%d" % ch) / ("k%03d.f64" % k)
        # 上下界从模块固定带表取，和CPU计划器同一表。
        _edges = _fixed_band_edges()
        cres = _cleanup_task(rt, cleanup_inputs, outf, float(_edges[k]),
                             float(_edges[k + 1]), fs, ch, k)
        with rt.lock:
            rt.final[(ch, k)] = cres
        raw_arrays = None
        done += 1
        rt.event("stack_band_done", ch=ch, k=k, worker=t,
                 backend="gpu8stack", get_wait_s=round(get_wait, 6),
                 d2h_s=round(d2h_s, 6), gpu_band_ms=round(gpu_ms, 6),
                 plan_s=round(plan_wall, 6), raw_total=raw_total,
                 tile_s=round(cc0 - d2h_done, 6),
                 cleanup_s=round(time.perf_counter() - cc0, 6))
        rt.sample()
    return {"ok": True, "worker": t, "bands": done, "backend": "gpu8stack"}


def _render_insert_gpu(payload, torch, device):
    """与 _render_insert 同式的float32 GPU渲染（insert方案，λ>1主路径）。

    所有大数组（源样本、峰、索引、目标）留在显存；Python只算标量lens。
    目标索引由同一组周期/副本位置生成，每个目标只写一次。
    """
    xs = torch.as_tensor(np.ascontiguousarray(payload["xs"], dtype=np.float32), device=device)
    peaks_np = payload["peaks"].astype(np.int64, copy=False)
    peaks = torch.as_tensor(peaks_np, device=device)
    d = torch.as_tensor(payload["copy_dlen"].astype(np.int64, copy=False), device=device)
    copy_cycle = torch.as_tensor(payload["copy_cycle"].astype(np.int64, copy=False), device=device)
    add = torch.as_tensor(payload["add"].astype(np.int64, copy=False), device=device)
    tail_len = int(payload["tail_len"])
    out_len = int(payload["out_len"])
    y = torch.empty(out_len, dtype=xs.dtype, device=device)
    cyc = peaks[1:] - peaks[:-1]
    p0 = int(peaks_np[0])
    if p0:
        y[:p0] = xs[:p0]
    shift = torch.cumsum(add, 0) - add
    span = int(peaks_np[-1] - p0)
    if span:
        off = torch.arange(span, dtype=torch.int64, device=device) - torch.repeat_interleave(
            torch.cumsum(cyc, 0) - cyc, cyc)
        dest = torch.repeat_interleave(peaks[:-1] + shift, cyc) + off
        src = torch.repeat_interleave(peaks[:-1], cyc) + off
        y[dest] = xs[src]
    if int(d.numel()):
        cumb = torch.cumsum(d, 0) - d
        total_d = int(d.sum().item())
        local = torch.arange(total_d, dtype=torch.int64, device=device) - torch.repeat_interleave(cumb, d)
        dst = torch.repeat_interleave(peaks[copy_cycle + 1] + cumb, d) + local
        drep = torch.repeat_interleave(d, d)
        cycle_of_copy = cyc[copy_cycle]
        Lrep = torch.repeat_interleave(cycle_of_copy, d)
        starts = torch.repeat_interleave(peaks[copy_cycle], d)
        pos = torch.zeros(total_d, dtype=torch.float64, device=device)
        moving = drep > 1
        pos[moving] = (local[moving].to(torch.float64) * (Lrep[moving].to(torch.float64) - 1.0)
                       / (drep[moving].to(torch.float64) - 1.0))
        left = torch.floor(pos).to(torch.int64)
        # 索引/相位坐标仍用float64计算，仅最终样本插值权重和样本张量为float32。
        frac = (pos - left.to(torch.float64)).to(dtype=xs.dtype)
        equal = drep == Lrep
        left = torch.where(equal, local, left)
        frac = torch.where(equal, torch.zeros_like(frac), frac)
        left = torch.minimum(torch.maximum(left, torch.zeros_like(left)), Lrep - 1)
        right = torch.minimum(left + 1, Lrep - 1)
        vals = xs[starts + left] * (1.0 - frac) + xs[starts + right] * frac
        y[dst] = vals
    if tail_len:
        ts = int(peaks_np[-1]) + int(payload["add"].sum())
        y[ts:] = xs[int(peaks_np[-1]):int(peaks_np[-1]) + tail_len]
    return y


def _resample_linear_gpu(seg, out_len, torch, device):
    out_len = int(out_len)
    if out_len <= 0:
        return torch.empty(0, dtype=seg.dtype, device=device)
    if out_len == int(seg.numel()):
        return seg.clone()
    if int(seg.numel()) == 0:
        return torch.zeros(out_len, dtype=seg.dtype, device=device)
    if int(seg.numel()) == 1:
        return torch.full((out_len,), seg[0], dtype=seg.dtype, device=device)
    new_x = torch.linspace(0.0, float(int(seg.numel()) - 1), out_len,
                           dtype=torch.float64, device=device)
    left = torch.floor(new_x).to(torch.int64)
    frac = (new_x - left.to(torch.float64)).to(dtype=seg.dtype)
    right = torch.minimum(left + 1, torch.full_like(left, int(seg.numel()) - 1))
    return seg[left] * (1.0 - frac) + seg[right] * frac


def _render_v17_gpu(payload, torch, device):
    """把 _render_v17 的向量运算对译到GPU；小整数分配仍用原CPU辅助函数。

    仅组大小/最大余数之类的短整数向量留在CPU，重数据gather/interp/scatter在GPU。
    """
    xs = torch.as_tensor(np.ascontiguousarray(payload["xs"], dtype=np.float32), device=device)
    peaks_np = payload["peaks"].astype(np.int64, copy=False)
    peaks = torch.as_tensor(peaks_np, device=device)
    bestks = payload["bestks"]
    ratio = float(payload["ratio"]); prefix = int(payload["prefix"])
    is_last = bool(payload["is_last"]); target_total = int(payload["target_total"])
    out_start = int(payload["out_start"])
    n_local = int(xs.numel())
    tile_groups = []
    i = 0
    total_out = prefix
    for best_k_raw in bestks:
        best_k = int(best_k_raw)
        p0 = int(peaks_np[i]); p1 = int(peaks_np[i + 5 * best_k])
        out_len = int(round(ratio * (p1 - p0)))
        tile_groups.append((i, best_k, p0, p1, out_len))
        total_out += out_len
        i += 5 * best_k
    tail_start = 0; tail_out_len = 0
    if is_last:
        tail_start = int(peaks_np[i]) if i < len(peaks_np) else n_local
        tail_out_len = int(round(ratio * (n_local - tail_start)))
        total_out += tail_out_len
    y = torch.empty(total_out, dtype=xs.dtype, device=device)
    if prefix:
        y[:prefix] = xs[:prefix]
    cursor = prefix
    for gi, best_k, p0, p1, out_len in tile_groups:
        S = p1 - p0
        idx = gi + 5 * torch.arange(best_k, dtype=torch.int64, device=device)
        block_lens = (peaks[idx + 5] - peaks[idx]).to("cpu").numpy()
        ins_lens = torch.as_tensor(np.asarray(v17._insert_lengths(block_lens, out_len),
                                               dtype=np.int64), device=device)
        third_end = peaks[idx + 3] - p0
        shift = torch.zeros(S, dtype=torch.int64, device=device)
        shift.index_add_(0, third_end, ins_lens)
        shift = torch.cumsum(shift, 0)
        gout = y[cursor:cursor + out_len]
        gout[torch.arange(S, dtype=torch.int64, device=device) + shift] = xs[p0:p1]
        cum = torch.cumsum(ins_lens, 0)
        cum_before = cum - ins_lens
        totalD = int(cum[-1].item())
        j = torch.arange(totalD, dtype=torch.int64, device=device) - torch.repeat_interleave(cum_before, ins_lens)
        dst_i = torch.repeat_interleave(third_end + cum_before, ins_lens) + j
        cs = peaks[idx + 2] - p0
        cyc_len = peaks[idx + 3] - peaks[idx + 2]
        drep = torch.repeat_interleave(ins_lens, ins_lens)
        Lrep = torch.repeat_interleave(cyc_len, ins_lens)
        csrep = torch.repeat_interleave(cs, ins_lens)
        pos = torch.zeros(totalD, dtype=torch.float64, device=device)
        moving = drep > 1
        pos[moving] = (j[moving].to(torch.float64) * (Lrep[moving].to(torch.float64) - 1.0)
                       / (drep[moving].to(torch.float64) - 1.0))
        left = torch.floor(pos).to(torch.int64)
        frac = (pos - left.to(torch.float64)).to(dtype=xs.dtype)
        equal = drep == Lrep
        left = torch.where(equal, j, left)
        frac = torch.where(equal, torch.zeros_like(frac), frac)
        left = torch.minimum(torch.maximum(left, torch.zeros_like(left)), Lrep - 1)
        right = torch.minimum(left + 1, Lrep - 1)
        vals = xs[p0 + csrep + left] * (1.0 - frac) + xs[p0 + csrep + right] * frac
        gout[dst_i] = vals
        cursor += out_len
    if is_last:
        m = int(len(peaks_np) - 1 - i)
        if m > 0:
            dups_tail = v17._dup_counts(m, ratio)
            tail_parts = []
            for kk in range(i, i + m):
                seg = xs[int(peaks_np[kk]):int(peaks_np[kk + 1])]
                for _ in range(1 + int(dups_tail[kk - i])):
                    tail_parts.append(seg)
            tail_parts.append(xs[int(peaks_np[-1]):])
            natural_tail = torch.cat(tail_parts) if len(tail_parts) > 1 else tail_parts[0]
        else:
            natural_tail = xs[tail_start:]
        tail_resampled = _resample_linear_gpu(natural_tail, tail_out_len, torch, device)
        y[cursor:cursor + tail_out_len] = tail_resampled
        cursor += tail_out_len
        if cursor != total_out:
            raise RuntimeError("v17 GPU tile natural output mismatch")
        allowed = target_total - out_start
        y = y[:allowed] if y.numel() >= allowed else torch.nn.functional.pad(y, (0, allowed - y.numel()))
    return y


def _render_linear_fallback_gpu(payload, torch, device):
    """极低频直通支路的线性插值瓦片：与numpy.interp相同为两端钳位的线性插值。"""
    xs = torch.as_tensor(np.ascontiguousarray(payload["xs"], dtype=np.float32), device=device)
    old_len = float(payload["old_len"])
    target_total = int(payload["target_total"])
    out_start = int(payload["out_start"]); out_len = int(payload["out_len"])
    s0 = int(payload["s0"])
    px = torch.linspace(0.0, old_len - 1.0, target_total, dtype=torch.float64,
                        device=device)[out_start:out_start + out_len]
    pos = torch.clamp(px - float(s0), 0.0, float(int(xs.numel()) - 1))
    left = torch.floor(pos).to(torch.int64)
    right = torch.minimum(left + 1, torch.full_like(left, int(xs.numel()) - 1))
    frac = (pos - left.to(torch.float64)).to(dtype=xs.dtype)
    return xs[left] * (1.0 - frac) + xs[right] * frac


def _render_tile_gpu(rec, torch, device):
    """消费端GPU渲染入口；payload已由CPU计划器生成（峰值位置仍与CPU同源）。"""
    if "payload_obj" in rec:
        payload = rec.pop("payload_obj")
    else:
        payload = _read_payload(rec["payload"])
    mode = payload["mode"]
    if mode == "insert":
        return _render_insert_gpu(payload, torch, device)
    if mode == "v17":
        return _render_v17_gpu(payload, torch, device)
    if mode == "linear_fallback":
        return _render_linear_fallback_gpu(payload, torch, device)
    # 极低频直通不是活动带；活动带若落到退化重采样，由调用方走已渲染数组。
    raise RuntimeError("gpu8full 渲染暂不支持payload mode=%r" % mode)


_CLEANUP_GAIN_CACHE = OrderedDict()
_CLEANUP_GAIN_LOCK = threading.Lock()
_CLEANUP_GAIN_MAX = 16
_CLEANUP_GAIN_STATS = {"computes": 0, "hits": 0}


def _cleanup_frequency_gain_gpu(torch, nfft, sos, device):
    """|H_sos(e^jw)|^2缓存，float32张量；计算式仍用复数z版本。

    同一带的下界/上界在两声道完全相同，且两合成worker基本同序处理44带，
    所以有限LRU（当前16）能让第二条声道复用第一条的响应，少跑一半gain构造。
    gain只写只读；缓存项带CUDA Event，跨流读取前wait_event后再用，不能裸读。
    """
    sos_arr = np.asarray(sos, dtype=np.float64)
    key = (str(device), int(nfft), tuple(np.round(sos_arr, 17).ravel().tolist()))
    with _CLEANUP_GAIN_LOCK:
        got = _CLEANUP_GAIN_CACHE.get(key)
        if got is not None:
            _CLEANUP_GAIN_CACHE.move_to_end(key)
            _CLEANUP_GAIN_STATS["hits"] += 1
            old_gain, old_event = got
            torch.cuda.current_stream(device).wait_event(old_event)
            return old_gain, True
    # 必须保留复数z路径：实数cos多项式在带阻零点附近发生严重相消，曾致全曲
    # PCM24输出错位（相对差约13%），不可用；这里只做跨声道缓存，不改公式。
    # 复数z多项式在窄带零点附近会相消：构造gain仍用complex128/float64，
    # 不把这一步降float32；只把返回/缓存的gain系数张量存为float32供FFT使用。
    w = torch.arange(nfft // 2 + 1, dtype=torch.float64, device=device) * (2.0 * math.pi / nfft)
    z = torch.exp(-1j * w)
    gain = torch.ones(nfft // 2 + 1, dtype=torch.float64, device=device)
    for row in sos:
        b0, b1, b2, a0, a1, a2 = map(float, row)
        num = b0 + b1 * z + b2 * z * z
        den = a0 + a1 * z + a2 * z * z
        gain *= ((num.real * num.real + num.imag * num.imag)
                 / torch.clamp(den.real * den.real + den.imag * den.imag, min=1e-300))
    gain = gain.to(dtype=torch.float32)
    ready_event = torch.cuda.Event()
    ready_event.record(torch.cuda.current_stream(device))
    with _CLEANUP_GAIN_LOCK:
        old = _CLEANUP_GAIN_CACHE.get(key)
        if old is not None:
            _CLEANUP_GAIN_STATS["hits"] += 1
            old_gain, old_event = old
            torch.cuda.current_stream(device).wait_event(old_event)
            return old_gain, True
        _CLEANUP_GAIN_CACHE[key] = (gain, ready_event)
        _CLEANUP_GAIN_STATS["computes"] += 1
        while len(_CLEANUP_GAIN_CACHE) > _CLEANUP_GAIN_MAX:
            _CLEANUP_GAIN_CACHE.popitem(last=False)
    return gain, False


def _fft_cleanup_gpu(torch, x, lo, hi, fs):
    """零相位cleanup改为GPU频域：|H_sos(e^jw)|^2，float32；返回同长GPU张量。

    两端做较长奇镜像延拓并补零到2的幂长度，再乘零相位Butterworth幅频响应，
    逆变换后裁回。与分段sosfiltfilt不等值（边界和浮点路径不同），必须另验收。
    """
    if x.dtype != torch.float32:
        x = x.to(dtype=torch.float32)
    total = int(x.numel())
    sos, edge = _cleanup_sos_and_edge(lo, hi, fs)
    if sos is None or edge == 0 or total < 64:
        return x, {"filtered": False, "edge": int(edge), "fft_len": total}
    # 原cleanup的edge只有几十点；频域滤波用更长的奇镜像延拓抑制环形卷积/边界瞬态。
    # nfft取2的幂，让cuFFT走快速基2路径；尾部补零，结果仍只裁回原total长度。
    pad = min(max(int(edge), 4096), max(0, total // 4))
    prefix = 2.0 * x[0] - torch.flip(x[1:pad + 1], dims=(0,))
    suffix = 2.0 * x[-1] - torch.flip(x[-(pad + 1):-1], dims=(0,))
    padded = torch.cat((prefix, x, suffix))
    nfft = 1 << max(0, (int(padded.numel()) - 1).bit_length())
    # 必须用与sosfiltfilt同样的“前向、反向”两次实系数滤波，合成幅度为|H|^2。
    # 原复数z公式 + 跨声道/批处理LRU缓存；第二条声道的跨CUDA流读取由缓存Event保护。
    gain, gain_hit = _cleanup_frequency_gain_gpu(torch, nfft, sos, x.device)
    spec = torch.fft.rfft(padded, n=nfft) * gain
    y = torch.fft.irfft(spec, n=nfft)
    return y[pad:pad + total], {"filtered": True, "edge": int(edge),
                                "fft_len": int(nfft), "pad": int(pad),
                                "pad_kind": "odd_reflection",
                                "gain_cache_hit": bool(gain_hit)}


def _gpu_mean_square_f64(torch, t):
    """频带能量只用于后续增益标量；归约到float64，避免百万样本float32累加损失。"""
    d = t.to(torch.float64)
    return float(torch.dot(d, d).item()) / float(d.numel())


# GPU后EQ的频率响应只取决于(target,fs,device)；两个合成worker共享同一份，
# 并限制跨文件缓存条目数，避免批处理时长文件不断累积显存。
_GPU_EQ_GAIN_CACHE = OrderedDict()
_GPU_EQ_GAIN_LOCK = threading.Lock()
_GPU_EQ_GAIN_MAX = 4
_GPU_EQ_GAIN_STATS = {"computes": 0, "hits": 0}


def _gpu_power_eq_gain(torch, n, fs, device):
    key = (str(device), int(n), float(fs))
    with _GPU_EQ_GAIN_LOCK:
        got = _GPU_EQ_GAIN_CACHE.get(key)
        if got is not None:
            _GPU_EQ_GAIN_CACHE.move_to_end(key)
            _GPU_EQ_GAIN_STATS["hits"] += 1
            old_gain, old_event = got
            torch.cuda.current_stream(device).wait_event(old_event)
            return old_gain
    table = v17.load_eq_table()
    freqs = np.fft.rfftfreq(int(n), 1.0 / float(fs))
    gain_db = np.interp(freqs, table[:, 0], table[:, 1], left=0.0, right=0.0)
    gain_np = np.ascontiguousarray(10.0 ** (gain_db / 20.0), dtype=np.float64)
    # 系数仍用CPU float64算，上传给GPU计算的张量是float32。
    gain = torch.from_numpy(gain_np).to(device=device, dtype=torch.float32)
    ready_event = torch.cuda.Event()
    ready_event.record(torch.cuda.current_stream(device))
    with _GPU_EQ_GAIN_LOCK:
        old = _GPU_EQ_GAIN_CACHE.get(key)
        if old is not None:
            _GPU_EQ_GAIN_STATS["hits"] += 1
            old_gain, old_event = old
            torch.cuda.current_stream(device).wait_event(old_event)
            return old_gain
        _GPU_EQ_GAIN_CACHE[key] = (gain, ready_event)
        _GPU_EQ_GAIN_STATS["computes"] += 1
        while len(_GPU_EQ_GAIN_CACHE) > _GPU_EQ_GAIN_MAX:
            _GPU_EQ_GAIN_CACHE.popitem(last=False)
    return gain


def _apply_power_equalizer_gpu(torch, y, fs):
    """与v17.apply_power_equalizer同式的GPU版；FFT/样点float32，RMS汇总float64。"""
    n = int(y.numel())
    if n == 0:
        return y.clone()
    y_fft = y if y.dtype == torch.float32 else y.to(dtype=torch.float32)
    gain = _gpu_power_eq_gain(torch, n, float(fs), y.device)
    spec = torch.fft.rfft(y_fft)
    spec.mul_(gain)
    out = torch.fft.irfft(spec, n=n)
    # 标量RMS用float64归约，避免几百万样本的float32累加误差。
    rms_before = torch.linalg.vector_norm(y.to(torch.float64)) / math.sqrt(n)
    rms_after = torch.linalg.vector_norm(out.to(torch.float64)) / math.sqrt(n)
    if float(rms_before.item()) > 0.0 and float(rms_after.item()) > 0.0:
        out.mul_(rms_before / rms_after)
    return out


class _BandDelivery:
    """消费者→声道累加线程的带交付槽；允许带乱序完成，累加仍按k升序。"""

    def __init__(self):
        self.cv = threading.Condition()
        self.items = {}
        self.error = None
        self.closed = False

    def put(self, k, value):
        with self.cv:
            if self.error is not None:
                raise self.error
            self.items[int(k)] = value
            self.cv.notify_all()

    def get(self, k):
        with self.cv:
            while int(k) not in self.items and self.error is None and not self.closed:
                self.cv.wait()
            if int(k) in self.items:
                return self.items.pop(int(k))
            if self.error is not None:
                raise self.error
            raise RuntimeError("channel band delivery closed before k=%d" % int(k))

    def fail(self, exc):
        with self.cv:
            if self.error is None:
                self.error = exc
            self.cv.notify_all()

    def close(self):
        with self.cv:
            self.closed = True
            self.cv.notify_all()


def _channel_stream_finalize(rt, ch, active, target, xch, fs, low_records,
                             delivery, include_sub):
    """两个声道各一线程：低频支路先拼；高频带按k原序到达即累加；最后RMS/后EQ。

    每条clean带在消费者里已算好power，这里现场计算逐带能量增益，不再读文件。
    """
    low = (_accumulate_low(rt, ch, low_records, target) if include_sub else None)
    y = np.zeros(target, dtype=np.float64)
    band_gain = {}
    for k in active:
        arr, pout = delivery.get(k)
        pin = rt.band_in_power.get((ch, k))
        gain_k = 1.0
        if pin is not None and pout is not None and pout > 0.0 and pin >= 0.0:
            r = float(pin) / float(pout)
            if r > 0.0 and math.isfinite(r):
                gain_k = min(max(math.sqrt(r), 10.0 ** (-12.0 / 20.0)),
                             10.0 ** (12.0 / 20.0))
        arr = np.asarray(arr, dtype=np.float64)
        if arr.size != target:
            raise RuntimeError("stream cleaned band length mismatch ch%d k%d: %d vs %d"
                               % (ch, k, arr.size, target))
        # 固定乘在副本上再加，保持逐带增益语义；arr所有权已转给本finalizer。
        arr *= gain_k
        y += arr
        band_gain[k] = gain_k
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
             input_energy_eq_bands=len(band_gain), streamed=True)
    high = _apply_power_equalizer_cpu_gpu_style(y, fs)
    return {"ch": int(ch), "high": high, "low": low}


def _vram_stack_consumer_gpu(rt, stack, fs, ratio, n, tile_seconds, target,
                             torch, consumer_stream, deliveries, backend_label="gpu8full"):
    """gpu8full消费端：整带D2H只为CPU找峰计划；渲染/cleanup在GPU当前流做，
    清带直接交声道累加线程，不写清带文件、不进rt.final路径。"""
    _pin_worker_thread(rt, "tile")
    t = threading.current_thread().name
    done = 0
    while True:
        tg = time.perf_counter()
        rec = stack.get()
        get_wait = time.perf_counter() - tg
        if rec is None:
            break
        ch = int(rec["ch"]); k = int(rec["k"])
        gpu_ms = float(rec.get("gpu_ms", 0.0))
        producer = rec.get("producer", "")
        try:
            with torch.cuda.stream(consumer_stream):
                band_gpu = rec.pop("band")
                band_gpu.record_stream(consumer_stream)
                t_d2h = time.perf_counter()
                band = band_gpu.detach().to("cpu", dtype=torch.float64).numpy()
                d2h_s = time.perf_counter() - t_d2h
                band_nbytes = int(band.nbytes)
                rt.band_in_power[(ch, k)] = float(
                    np.dot(band.ravel(), band.ravel()) / int(band.size))
                pt0 = time.perf_counter()
                pc0 = time.thread_time()
                bdir = rt.run_dir / "_stage" / "payload" / ("ch%d" % ch) / ("k%03d" % k)
                rdir = rt.run_dir / "_stage" / "raw" / ("ch%d" % ch) / ("k%03d" % k)
                if abs(float(ratio) - 1.2) <= 1e-12:
                    plan = _plan_v17_payloads(band, n, fs, ratio, tile_seconds, bdir, rdir)
                elif ratio > 1.0:
                    plan = _plan_insert_payloads(band, n, fs, ratio, tile_seconds, bdir)
                else:
                    raise RuntimeError("%s 当前只支持ratio>=1" % backend_label)
                plan_is_prerendered = isinstance(plan, dict) and plan.get("pre_rendered")
                if not plan_is_prerendered:
                    records = plan["records"] if isinstance(plan, dict) else plan
                    pre_this = None
                else:
                    records = []
                    pre_this = list(plan["records"])
                    rt.event("degenerate_prerender", ch=ch, k=k, tag=plan.get("tag"), worker=t)
                plan_wall = time.perf_counter() - pt0
                plan_cpu = time.thread_time() - pc0
                band = None
                rt.event("band_released", ch=ch, k=k, worker=t, nbytes=band_nbytes,
                         released=True, buffer_pooled=False, tiles=len(records),
                         gen_wall_s=round(d2h_s, 6), gen_cpu_s=round(gpu_ms / 1000.0, 6),
                         plan_wall_s=round(plan_wall, 6), plan_cpu_s=round(plan_cpu, 6),
                         slot_wait_s=0.0, get_wait_s=round(get_wait, 6),
                         backend=backend_label, gpu_band_ms=round(gpu_ms, 6),
                         producer=producer, render_backend="gpu",
                         cleanup_backend="gpu_fft")
                raw_parts = []
                if plan_is_prerendered:
                    for rr in pre_this:
                        raw_parts.append(torch.as_tensor(rr["data"], device=band_gpu.device,
                                                           dtype=torch.float32))
                else:
                    for trec in records:
                        tt0 = time.perf_counter(); cc0 = time.thread_time()
                        g = _render_tile_gpu(trec, torch, band_gpu.device)
                        raw_parts.append(g)
                        rt.event("tile_done", worker=t, mode=trec.get("mode"),
                                 frames=int(g.numel()),
                                 wall_s=round(time.perf_counter() - tt0, 6),
                                 cpu_s=round(time.thread_time() - cc0, 6),
                                 backend=backend_label, compute="gpu")
                    # 释放CPU计划器的payload副本；GPU已持有它所需的数据。
                    plan = None
                raw_gpu = raw_parts[0] if len(raw_parts) == 1 else torch.cat(raw_parts)
                raw_parts = None
                if int(raw_gpu.numel()) != int(target):
                    raise RuntimeError("%s GPU raw total mismatch ch%d k%d: %d vs %d"
                                       % (backend_label, ch, k, int(raw_gpu.numel()), target))
                c0 = time.perf_counter(); cp0 = time.thread_time()
                clean_gpu, cmeta = _fft_cleanup_gpu(
                    torch, raw_gpu, float(_fixed_band_edges()[k]),
                    float(_fixed_band_edges()[k + 1]), fs)
                pout = _gpu_mean_square_f64(torch, clean_gpu)
                cleaned = clean_gpu.detach().to("cpu", dtype=torch.float64).numpy()
                cleanup_wall = time.perf_counter() - c0
                cleanup_cpu = time.thread_time() - cp0
                if int(cleaned.size) != int(target):
                    raise RuntimeError("%s cleaned length mismatch" % backend_label)
                with rt.lock:
                    rt.final[(ch, k)] = {"frames": int(target), "power": pout,
                                         "streamed": True, "gpu_fft": cmeta}
                deliveries[ch].put(k, (cleaned, pout))
                rt.event("cleanup_done", ch=ch, k=k, worker=t, frames=int(target),
                         wall_s=round(cleanup_wall, 6), cpu_s=round(cleanup_cpu, 6),
                         seconds=round(cleanup_wall, 3),
                         unbounded=not math.isfinite(float(_fixed_band_edges()[k + 1])),
                         raw_in_memory=True,
                         cleanup_impl="gpu_fft_zerophase_butterworth_magnitude_squared",
                         fft_len=int(cmeta.get("fft_len", target)),
                         pad=int(cmeta.get("pad", 0)),
                         filtered=bool(cmeta.get("filtered", False)))
                done += 1
                rt.event("stack_band_done", ch=ch, k=k, worker=t,
                         backend=backend_label, get_wait_s=round(get_wait, 6),
                         d2h_s=round(d2h_s, 6), gpu_band_ms=round(gpu_ms, 6),
                         plan_s=round(plan_wall, 6), raw_total=int(target),
                         cleanup_s=round(cleanup_wall, 6), render_backend="gpu",
                         cleanup_backend="gpu_fft", streamed_accum=True)
                rt.sample()
        except BaseException as exc:
            for d in deliveries:
                d.fail(exc)
            raise
    return {"ok": True, "worker": t, "bands": done, "backend": backend_label}


def _channel_synthesis_finalize(rt, ch, active, target, xch, fs, low_records,
                                synth_queue, include_sub, torch, stream,
                                backend_label="gpu4pipe"):
    """后级合成worker（每声道1个）：收本声道带包→拼整带raw→FFT cleanup→
    按k原序逐带相加→RMS恢复→静态后EQ。清理GPU临时量只压在这2个线程上。"""
    _pin_worker_thread(rt, "synth")
    t = threading.current_thread().name
    low = (_accumulate_low(rt, ch, low_records, target) if include_sub else None)
    y = np.zeros(target, dtype=np.float64)
    pending = {}
    band_gain = {}
    next_pos = 0

    def take_ready():
        nonlocal y, next_pos
        while next_pos < len(active):
            k = active[next_pos]
            if k not in pending:
                break
            arr, pout = pending.pop(k)
            pin = rt.band_in_power.get((ch, k))
            gain_k = 1.0
            if pin is not None and pout is not None and pout > 0.0 and pin >= 0.0:
                r = float(pin) / float(pout)
                if r > 0.0 and math.isfinite(r):
                    gain_k = min(max(math.sqrt(r), 10.0 ** (-12.0 / 20.0)),
                                 10.0 ** (12.0 / 20.0))
            arr = np.asarray(arr, dtype=np.float64)
            if arr.size != target:
                raise RuntimeError("synth cleaned band length mismatch ch%d k%d: %d vs %d"
                                   % (ch, k, arr.size, target))
            arr *= gain_k
            y += arr
            band_gain[k] = gain_k
            next_pos += 1

    while True:
        tq0 = time.perf_counter()
        packet = synth_queue.get()
        queue_wait = time.perf_counter() - tq0
        if packet is None:
            break
        pk, kk = int(packet["ch"]), int(packet["k"])
        if pk != ch:
            raise RuntimeError("synth worker channel mismatch: got ch%d on ch%d" % (pk, ch))
        parts = packet.pop("parts")
        with torch.cuda.stream(stream):
            for g in parts:
                g.record_stream(stream)
            ts0 = time.perf_counter()
            raw_gpu = parts[0] if len(parts) == 1 else torch.cat(parts)
            concat_wall = time.perf_counter() - ts0
            parts = None
            if int(raw_gpu.numel()) != int(target):
                raise RuntimeError("%s raw concat mismatch ch%d k%d: %d vs %d"
                                   % (backend_label, ch, kk, int(raw_gpu.numel()), target))
            c0 = time.perf_counter(); cp0 = time.thread_time()
            clean_gpu, cmeta = _fft_cleanup_gpu(
                torch, raw_gpu, float(_fixed_band_edges()[kk]),
                float(_fixed_band_edges()[kk + 1]), fs)
            pout = _gpu_mean_square_f64(torch, clean_gpu)
            cleaned = clean_gpu.detach().to("cpu", dtype=torch.float64).numpy()
            cleanup_wall = time.perf_counter() - c0
            cleanup_cpu = time.thread_time() - cp0
        raw_gpu = None
        clean_gpu = None
        if int(cleaned.size) != int(target):
            raise RuntimeError("%s synth cleaned length mismatch" % backend_label)
        with rt.lock:
            rt.final[(ch, kk)] = {"frames": int(target), "power": pout,
                                  "streamed": True, "gpu_fft": cmeta}
        pending[kk] = (cleaned, pout)
        take_ready()
        rt.event("cleanup_done", ch=ch, k=kk, worker=t, frames=int(target),
                 wall_s=round(cleanup_wall, 6), cpu_s=round(cleanup_cpu, 6),
                 seconds=round(cleanup_wall, 3), concat_wall_s=round(concat_wall, 6),
                 queue_wait_s=round(queue_wait, 6),
                 unbounded=not math.isfinite(float(_fixed_band_edges()[kk + 1])),
                 raw_in_memory=True,
                 cleanup_impl="gpu_fft_zerophase_butterworth_magnitude_squared",
                 fft_len=int(cmeta.get("fft_len", target)),
                 pad=int(cmeta.get("pad", 0)),
                 filtered=bool(cmeta.get("filtered", False)),
                 synth_stage=True, backend=backend_label)
        rt.event("synth_band_done", ch=ch, k=kk, worker=t,
                 queue_wait_s=round(queue_wait, 6), concat_wall_s=round(concat_wall, 6),
                 cleanup_s=round(cleanup_wall, 6), backend=backend_label)
        rt.sample()
    if pending or next_pos != len(active):
        raise RuntimeError("synth finalizer missing bands ch%d: ready=%d/%d pending=%s"
                           % (ch, next_pos, len(active), sorted(pending)[:8]))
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
             input_energy_eq_bands=len(band_gain), streamed=True,
             synthesis_stage=True)
    high = _apply_power_equalizer_cpu_gpu_style(y, fs)
    return {"ch": int(ch), "high": high, "low": low}


class _GpuCleanupReleaseGovernor:
    """cleanup阶段的软阈值提前释放：每带结束后如reserved超过阈值，归还当前空闲块。

    只从PyTorch allocator释放inactive块，不释放活跃张量或仍需使用的EQ gain。
    nonblocking锁避免两声道同时调用empty_cache；若另一线程正在释放则本带跳过。
    """

    def __init__(self, rt, torch, device, soft_reserved_mib):
        self.rt = rt
        self.torch = torch
        self.device = device
        self.soft_bytes = max(0.0, float(soft_reserved_mib)) * 1048576.0
        self.lock = threading.Lock()
        self.checks = 0
        self.releases = 0
        self.max_reserved_mib = 0.0
        self.max_allocated_mib = 0.0

    def maybe_release(self, trigger="band_done"):
        if self.soft_bytes <= 0.0:
            return False
        if not self.lock.acquire(blocking=False):
            return False
        try:
            self.checks += 1
            reserved = int(self.torch.cuda.memory_reserved(self.device))
            allocated = int(self.torch.cuda.memory_allocated(self.device))
            self.max_reserved_mib = max(self.max_reserved_mib, reserved / 1048576.0)
            self.max_allocated_mib = max(self.max_allocated_mib, allocated / 1048576.0)
            if reserved <= self.soft_bytes:
                return False
            free_bytes = reserved - allocated
            if free_bytes < 256 * 1048576:
                return False
            t0 = time.perf_counter()
            self.torch.cuda.empty_cache()
            after = int(self.torch.cuda.memory_reserved(self.device))
            self.releases += 1
            self.rt.event("cleanup_cache_release", worker=threading.current_thread().name,
                          trigger=trigger, reserved_before_mib=round(reserved / 1048576.0, 1),
                          allocated_mib=round(allocated / 1048576.0, 1),
                          reserved_after_mib=round(after / 1048576.0, 1),
                          wall_s=round(time.perf_counter() - t0, 6))
            return True
        finally:
            self.lock.release()


class _GpuEqReleaseGate:
    """gpu2pipe两声道合成收尾门：等两声道cleanup/累加全部结束，清掉不再需要的
    cleanup gain缓存与allocator空闲块，然后让两声道EQ串行执行，避免一边EQ一边
    另一边仍在做FFT。只在同一gpu2pipe调用内使用。"""

    def __init__(self, rt, torch, nch=2):
        self.rt = rt
        self.torch = torch
        self.eq_lock = threading.Lock()
        self.barrier = threading.Barrier(int(nch), action=self._release)

    def _release(self):
        # 此时两声道所有cleanup已完成，_CLEANUP_GAIN_CACHE只被本段使用，可安全清。
        t0 = time.perf_counter()
        gc.collect()
        with _CLEANUP_GAIN_LOCK:
            cleared = len(_CLEANUP_GAIN_CACHE)
            _CLEANUP_GAIN_CACHE.clear()
        gc.collect()
        self.torch.cuda.empty_cache()
        self.rt.event("eq_pre_release", worker=threading.current_thread().name,
                      cleared_cleanup_gain_cache=bool(cleared),
                      released_allocator_cache=True, wall_s=round(time.perf_counter() - t0, 6))

    def wait_release(self):
        self.barrier.wait()


class _ChannelSynthState:
    """3条共享合成线程按声道共用的累加状态；每条cleanup结果仍按k原序加。"""

    def __init__(self, rt, ch, active, target, xch, fs, low_records, include_sub,
                 torch=None, device=None, eq_gate=None, release_governor=None):
        self.rt = rt
        self.ch = int(ch)
        self.active = list(active)
        self.target = int(target)
        self.xch = xch
        self.fs = float(fs)
        self.low_records = low_records
        self.include_sub = bool(include_sub)
        self.torch = torch
        self.device = device
        self.eq_gate = eq_gate
        self.release_governor = release_governor
        self.low_ready = not self.include_sub
        self.low = None
        self.low_lock = threading.Lock()
        self.lock = threading.Lock()
        self.pending = {}
        # 合成累加留在GPU：后续GPU RMS和GPU后EQ不再把每条带搬回CPU。
        self.y = torch.zeros(self.target, dtype=torch.float64, device=device)
        self.band_gain = {}
        self.next_pos = 0
        self.done_count = 0
        self.claimed = False
        self.result = None

    def ensure_low(self):
        if self.low_ready:
            return
        with self.low_lock:
            if not self.low_ready:
                self.low = (_accumulate_low(self.rt, self.ch, self.low_records, self.target)
                            if self.include_sub else None)
                self.low_ready = True

    def add_cleaned(self, k, arr, pout):
        """返回True时：本声道44条全到，y/band_gain归调用线程收尾。"""
        with self.lock:
            if self.claimed:
                raise RuntimeError("synth state already finalized ch%d" % self.ch)
            if k in self.pending:
                raise RuntimeError("duplicate synth band ch%d k%d" % (self.ch, k))
            self.pending[int(k)] = (arr, pout)
            self.done_count += 1
            while self.next_pos < len(self.active):
                kk = self.active[self.next_pos]
                if kk not in self.pending:
                    break
                a, p = self.pending.pop(kk)
                pin = self.rt.band_in_power.get((self.ch, kk))
                gain_k = 1.0
                if pin is not None and p is not None and p > 0.0 and pin >= 0.0:
                    r = float(pin) / float(p)
                    if r > 0.0 and math.isfinite(r):
                        gain_k = min(max(math.sqrt(r), 10.0 ** (-12.0 / 20.0)),
                                     10.0 ** (12.0 / 20.0))
                if not isinstance(a, self.torch.Tensor):
                    raise RuntimeError("GPU synth expected torch.Tensor ch%d k%d" % (self.ch, kk))
                if int(a.numel()) != self.target:
                    raise RuntimeError("synth cleaned band length mismatch ch%d k%d: %d vs %d"
                                       % (self.ch, kk, int(a.numel()), self.target))
                if a.dtype != self.torch.float64:
                    a = a.to(dtype=self.torch.float64)
                # 当前都在本声道合成worker的CUDA stream里；gain是Python标量。
                a.mul_(gain_k)
                self.y.add_(a)
                self.band_gain[kk] = gain_k
                self.next_pos += 1
            if self.done_count == len(self.active):
                if not self.claimed and self.next_pos == len(self.active):
                    self.claimed = True
                    return True
            return False

    def finalize(self):
        self.ensure_low()
        torch = self.torch
        y = self.y
        rms_in = float(np.sqrt(np.mean(self.xch * self.xch))) if self.xch.size else 0.0
        rms_raw = (float(torch.sqrt(torch.dot(y, y) / self.target).item())
                   if self.target else 0.0)
        gain = 1.0
        if rms_in > 0.0 and rms_raw > 0.0:
            gain = rms_in / rms_raw
            y.mul_(gain)
        self.rt.event("channel_summed", ch=self.ch, rms_in=rms_in, rms_raw=rms_raw,
                      gain=gain, frames=int(self.target),
                      worker=threading.current_thread().name,
                      input_energy_eq_min=round(min(self.band_gain.values()), 6),
                      input_energy_eq_max=round(max(self.band_gain.values()), 6),
                      input_energy_eq_bands=len(self.band_gain), streamed=True,
                      synthesis_stage=True, synth_per_channel=GPU2PIPE_SYNTH_PER_CHANNEL,
                      accumulation="gpu_float64", post_eq="gpu_fft_float32")
        eq0 = time.perf_counter()
        gate = self.eq_gate
        if gate is not None:
            gate.wait_release()
            lock = gate.eq_lock
        else:
            class _NullLock:
                def __enter__(self): return self
                def __exit__(self, *exc): return False
            lock = _NullLock()
        with lock:
            if gate is not None:
                # 第一声道EQ结束后归还它的临时块，再开始第二声道EQ。
                torch.cuda.empty_cache()
            high_gpu = _apply_power_equalizer_gpu(torch, y, self.fs)
            high = high_gpu.detach().to("cpu", dtype=torch.float64).numpy()
            # 累加器已不再需要；丢掉GPU引用，别让它拖到整个worker线程结束。
            self.y = None
            y = None
            del high_gpu
        eq_wall = time.perf_counter() - eq0
        self.rt.event("post_eq_done", ch=self.ch,
                      worker=threading.current_thread().name,
                      wall_s=round(eq_wall, 6), frames=int(self.target),
                      backend="gpu_fft_float32")
        self.result = {"ch": self.ch, "high": high, "low": self.low}
        return self.result


def _synth_cleanup_worker(rt, synth_queue, state, fs, torch, stream,
                          backend_label="gpu2pipe"):
    """gpu2pipe该声道合成worker：只处理本声道；最后一条到齐者收尾。"""
    _pin_worker_thread(rt, "synth")
    t = threading.current_thread().name
    state.ensure_low()
    done = 0
    while True:
        tq0 = time.perf_counter()
        packet = synth_queue.get()
        queue_wait = time.perf_counter() - tq0
        if packet is None:
            break
        ch, kk = int(packet["ch"]), int(packet["k"])
        if ch != state.ch:
            raise RuntimeError("synth worker bound to ch%d got ch%d" % (state.ch, ch))
        target = state.target
        parts = packet.pop("parts")
        with torch.cuda.stream(stream):
            for g in parts:
                g.record_stream(stream)
            ts0 = time.perf_counter()
            raw_gpu = parts[0] if len(parts) == 1 else torch.cat(parts)
            concat_wall = time.perf_counter() - ts0
            parts = None
            if int(raw_gpu.numel()) != target:
                raise RuntimeError("%s raw concat mismatch ch%d k%d: %d vs %d"
                                   % (backend_label, ch, kk, int(raw_gpu.numel()), target))
            c0 = time.perf_counter(); cp0 = time.thread_time()
            clean_gpu, cmeta = _fft_cleanup_gpu(
                torch, raw_gpu, float(_fixed_band_edges()[kk]),
                float(_fixed_band_edges()[kk + 1]), fs)
            # 输出clean带留GPU。filtered结果原本是nfft大buffer的切片，clone后
            # 才能释放大buffer；后续乘带增益/累加/RMS/EQ全部留在GPU。
            cleaned = (clean_gpu.detach().clone() if cmeta.get("filtered")
                       else clean_gpu.detach())
            pout = _gpu_mean_square_f64(torch, clean_gpu)
            cleanup_wall = time.perf_counter() - c0
            cleanup_cpu = time.thread_time() - cp0
            raw_gpu = None
            clean_gpu = None
            if int(cleaned.numel()) != target:
                raise RuntimeError("%s synth cleaned length mismatch" % backend_label)
            with rt.lock:
                rt.final[(ch, kk)] = {"frames": int(target), "power": pout,
                                      "streamed": True, "gpu_fft": cmeta}
            finished_channel = state.add_cleaned(kk, cleaned, pout)
            rt.event("cleanup_done", ch=ch, k=kk, worker=t, frames=int(target),
                     wall_s=round(cleanup_wall, 6), cpu_s=round(cleanup_cpu, 6),
                     seconds=round(cleanup_wall, 3), concat_wall_s=round(concat_wall, 6),
                     queue_wait_s=round(queue_wait, 6),
                     unbounded=not math.isfinite(float(_fixed_band_edges()[kk + 1])),
                     raw_in_memory=True,
                     cleanup_impl="gpu_fft_zerophase_butterworth_magnitude_squared",
                     fft_len=int(cmeta.get("fft_len", target)),
                     pad=int(cmeta.get("pad", 0)),
                     filtered=bool(cmeta.get("filtered", False)),
                     gain_cache_hit=bool(cmeta.get("gain_cache_hit", False)),
                     synth_stage=True, backend=backend_label,
                     synth_per_channel=GPU2PIPE_SYNTH_PER_CHANNEL,
                     accumulation="gpu_float64_cleanup_fp32")
            rt.event("synth_band_done", ch=ch, k=kk, worker=t,
                     queue_wait_s=round(queue_wait, 6), concat_wall_s=round(concat_wall, 6),
                     cleanup_s=round(cleanup_wall, 6), backend=backend_label)
            cleaned = None
            if state.release_governor is not None:
                state.release_governor.maybe_release()
            if finished_channel:
                state.finalize()
        done += 1
        rt.sample()
    return {"ok": True, "worker": t, "bands": done, "channel": state.ch,
            "backend": backend_label, "synth_per_channel": GPU2PIPE_SYNTH_PER_CHANNEL}


def _vram_stack_tile_consumer_gpu(rt, stack, fs, ratio, n, tile_seconds, target,
                                  torch, consumer_stream, synth_queues,
                                  synth_streams, backend_label="gpu4pipe"):
    """瓦片渲染级：只D2H找峰、GPU渲染各tile、把自己流同步后整包交给
    对应声道合成worker。拼接、cleanup、累加和EQ不在本阶段做。"""
    _pin_worker_thread(rt, "tile")
    t = threading.current_thread().name
    done = 0
    while True:
        tg = time.perf_counter()
        rec = stack.get()
        get_wait = time.perf_counter() - tg
        if rec is None:
            break
        ch = int(rec["ch"]); k = int(rec["k"])
        gpu_ms = float(rec.get("gpu_ms", 0.0))
        producer = rec.get("producer", "")
        with torch.cuda.stream(consumer_stream):
            band_gpu = rec.pop("band")
            band_gpu.record_stream(consumer_stream)
            t_d2h = time.perf_counter()
            band = band_gpu.detach().to("cpu", dtype=torch.float64).numpy()
            d2h_s = time.perf_counter() - t_d2h
            band_nbytes = int(band.nbytes)
            rt.band_in_power[(ch, k)] = float(
                np.dot(band.ravel(), band.ravel()) / int(band.size))
            pt0 = time.perf_counter(); pc0 = time.thread_time()
            bdir = rt.run_dir / "_stage" / "payload" / ("ch%d" % ch) / ("k%03d" % k)
            rdir = rt.run_dir / "_stage" / "raw" / ("ch%d" % ch) / ("k%03d" % k)
            if abs(float(ratio) - 1.2) <= 1e-12:
                plan = _plan_v17_payloads(band, n, fs, ratio, tile_seconds, bdir, rdir)
            elif ratio > 1.0:
                plan = _plan_insert_payloads(band, n, fs, ratio, tile_seconds, bdir)
            else:
                raise RuntimeError("%s 当前只支持ratio>=1" % backend_label)
            plan_is_prerendered = isinstance(plan, dict) and plan.get("pre_rendered")
            if not plan_is_prerendered:
                records = plan["records"] if isinstance(plan, dict) else plan
                pre_this = None
            else:
                records = []
                pre_this = list(plan["records"])
                rt.event("degenerate_prerender", ch=ch, k=k, tag=plan.get("tag"), worker=t)
            plan_wall = time.perf_counter() - pt0
            plan_cpu = time.thread_time() - pc0
            band = None
            tile_count = len(records)
            rt.event("band_released", ch=ch, k=k, worker=t, nbytes=band_nbytes,
                     released=True, buffer_pooled=False, tiles=tile_count,
                     gen_wall_s=round(d2h_s, 6), gen_cpu_s=round(gpu_ms / 1000.0, 6),
                     plan_wall_s=round(plan_wall, 6), plan_cpu_s=round(plan_cpu, 6),
                     slot_wait_s=0.0, get_wait_s=round(get_wait, 6),
                     backend=backend_label, gpu_band_ms=round(gpu_ms, 6),
                     producer=producer, render_backend="gpu",
                     cleanup_backend="gpu_fft_deferred_synth")
            raw_parts = []
            if plan_is_prerendered:
                for rr in pre_this:
                    raw_parts.append(torch.as_tensor(rr["data"], device=band_gpu.device,
                                                       dtype=torch.float32))
            else:
                for trec in records:
                    tt0 = time.perf_counter(); cc0 = time.thread_time()
                    g = _render_tile_gpu(trec, torch, band_gpu.device)
                    raw_parts.append(g)
                    rt.event("tile_done", worker=t, mode=trec.get("mode"),
                             frames=int(g.numel()),
                             wall_s=round(time.perf_counter() - tt0, 6),
                             cpu_s=round(time.thread_time() - cc0, 6),
                             backend=backend_label, compute="gpu", render_stage=True)
                plan = None
            if sum(int(g.numel()) for g in raw_parts) != int(target):
                raise RuntimeError("%s tile render total mismatch ch%d k%d" % (backend_label, ch, k))
            # 跨流交接：tile流已完成；向allocator登记合成流，防止tile流提前复用。
            for g in raw_parts:
                for st in synth_streams[ch]:
                    g.record_stream(st)
            ts0 = time.perf_counter()
            consumer_stream.synchronize()
            sync_wall = time.perf_counter() - ts0
            band_gpu = None
            records = None
        packet = {"ch": ch, "k": k, "parts": raw_parts,
                  "worker": t, "gpu_ms": gpu_ms}
        tq0 = time.perf_counter()
        synth_queues[ch].put(packet)
        queue_put_wait = time.perf_counter() - tq0
        raw_parts = None
        packet = None
        rt.event("render_band_done", ch=ch, k=k, worker=t, backend=backend_label,
                 get_wait_s=round(get_wait, 6), d2h_s=round(d2h_s, 6),
                 gpu_band_ms=round(gpu_ms, 6), plan_s=round(plan_wall, 6),
                 tiles=tile_count, raw_total=int(target),
                 stream_sync_s=round(sync_wall, 6),
                 queue_put_wait_s=round(queue_put_wait, 6),
                 synth_qsize=int(synth_queues[ch].qsize()),
                 synth_qcap=int(synth_queues[ch].maxsize),
                 render_backend="gpu", cleanup_backend="deferred_synth")
        done += 1
        rt.sample()
    return {"ok": True, "worker": t, "bands": done, "backend": backend_label}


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


def _cleanup_task_sosfilt_legacy(rt, raw_paths, out_path, lo, hi, fs, ch, k):
    """旧 CPU 时域 sosfilt 清理实现，仅保留作历史诊断，不再被正式路径调用。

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


def _cpu_gpu_cleanup_gain(sos, nfft):
    """CPU 版 GPU cleanup 增益：float64 复数多项式求 |H_sos|^2，结果存 float32。"""
    w = np.arange(nfft // 2 + 1, dtype=np.float64) * (2.0 * math.pi / nfft)
    z = np.exp(-1j * w)
    gain = np.ones(nfft // 2 + 1, dtype=np.float64)
    for row in np.asarray(sos, dtype=np.float64):
        b0, b1, b2, a0, a1, a2 = map(float, row)
        num = b0 + b1 * z + b2 * z * z
        den = a0 + a1 * z + a2 * z * z
        gain *= ((num.real * num.real + num.imag * num.imag)
                 / np.maximum(den.real * den.real + den.imag * den.imag, 1e-300))
    return gain.astype(np.float32)


def _fft_cleanup_cpu(x, lo, hi, fs):
    """CPU 版 GPU 频域 cleanup：同奇镜像延拓、同 float32 响应、同幅频平方。

    与 `_fft_cleanup_gpu` 同式；不依赖 torch/CUDA，供 CPU 主线与 CPU-only 构建使用。
    cuFFT 与 CPU FFT 的末位舍入可能不同，结果在 float32 精度内一致。
    """
    x = np.asarray(x, dtype=np.float32)
    total = int(x.size)
    sos, edge = _cleanup_sos_and_edge(lo, hi, fs)
    if sos is None or edge == 0 or total < 64:
        return x, {"filtered": False, "edge": int(edge), "fft_len": total}
    pad = min(max(int(edge), 4096), max(0, total // 4))
    prefix = np.float32(2.0) * x[0] - x[1:pad + 1][::-1]
    suffix = np.float32(2.0) * x[-1] - x[-(pad + 1):-1][::-1]
    padded = np.concatenate((prefix, x, suffix)).astype(np.float32, copy=False)
    nfft = 1 << max(0, (int(padded.size) - 1).bit_length())
    gain = _cpu_gpu_cleanup_gain(sos, nfft)
    spec = np.fft.rfft(padded, n=nfft) * gain
    y = np.fft.irfft(spec, n=nfft)[pad:pad + total].astype(np.float32, copy=False)
    return y, {"filtered": True, "edge": int(edge), "fft_len": int(nfft),
               "pad": int(pad), "pad_kind": "odd_reflection"}


def _apply_power_equalizer_cpu_gpu_style(y, fs):
    """CPU 仿 GPU 后 EQ：float32 FFT、同表同增益、RMS 用 float64 计算。"""
    y64 = np.asarray(y, dtype=np.float64)
    n = int(y64.size)
    if n == 0:
        return y64.copy()
    table = v17.load_eq_table()
    freqs = np.fft.rfftfreq(n, 1.0 / float(fs))
    gain_db = np.interp(freqs, table[:, 0], table[:, 1], left=0.0, right=0.0)
    gain = (10.0 ** (gain_db / 20.0)).astype(np.float32)
    out = np.fft.irfft(np.fft.rfft(y64.astype(np.float32)) * gain, n=n).astype(np.float32, copy=False)
    rms_before = float(np.linalg.norm(y64) / math.sqrt(n))
    rms_after = float(np.linalg.norm(out.astype(np.float64)) / math.sqrt(n))
    if rms_before > 0.0 and rms_after > 0.0:
        out = (out * np.float32(rms_before / rms_after)).astype(np.float32, copy=False)
    return out.astype(np.float64)


def _cleanup_task(rt, raw_paths, out_path, lo, hi, fs, ch, k):
    """CPU 主线 cleanup：按 GPU 路径的频域 float32 数值口径处理并落盘 float64。"""
    t0 = time.perf_counter()
    c0 = time.thread_time()
    memory_input = bool(raw_paths) and isinstance(raw_paths[0], np.ndarray)
    if memory_input:
        raw_items = [np.asarray(a, dtype=np.float32).ravel() for a in raw_paths]
        total = int(sum(int(a.size) for a in raw_items))
        x = (raw_items[0] if len(raw_items) == 1 else
             np.concatenate(raw_items) if raw_items else np.zeros(0, dtype=np.float32))
        raw_items = None
    else:
        raw_items = [str(p) for p in raw_paths]
        sizes = [Path(p).stat().st_size // 8 for p in raw_items]
        total = int(sum(sizes))
        pieces = []
        for p, n in zip(raw_items, sizes):
            a = np.fromfile(p, dtype="<f8", count=n)
            if a.size != n:
                raise RuntimeError("short raw %s" % p)
            pieces.append(a.astype(np.float32, copy=False))
        x = (pieces[0] if len(pieces) == 1 else
             np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.float32))
        pieces = None
    if int(x.size) != total:
        raise RuntimeError("bad cleanup sizes")
    cleaned, cmeta = _fft_cleanup_cpu(x, lo, hi, fs)
    del x
    y64 = cleaned.astype(np.float64, copy=False)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    y64.tofile(str(out_path))
    if not memory_input:
        for p in raw_items:
            try:
                os.remove(p)
            except OSError:
                pass
    power = float(np.dot(y64, y64) / total) if total else 0.0
    rt.event("cleanup_done", ch=ch, k=k, worker=threading.current_thread().name,
             frames=total, seconds=round(time.perf_counter() - t0, 3),
             wall_s=round(time.perf_counter() - t0, 6),
             cpu_s=round(time.thread_time() - c0, 6),
             unbounded=not math.isfinite(hi), raw_in_memory=memory_input,
             cleanup_impl="cpu_emulated_gpu_fft_zerophase_butterworth_magnitude_squared",
             fft_len=int(cmeta.get("fft_len", total)),
             pad=int(cmeta.get("pad", 0)),
             filtered=bool(cmeta.get("filtered", False)))
    return {"path": str(out_path), "frames": total,
            "edge": int(cmeta.get("edge", 0)),
            "seconds": time.perf_counter() - t0, "power": power}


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
    return _apply_power_equalizer_cpu_gpu_style(y, fs)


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
                           decomp_mode="gpu2pipe", tile_workers=None,
                           cpu_affinity=None, vram_stack_bands=None):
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
    if decomp_mode not in ("split4", "merged2", "twosided4", "fused2", "gpu8", "gpu8stack", "gpu8full", "gpu4full", "gpu4pipe", "gpu2pipe"):
        raise ValueError("decomp_mode 必须是 split4、merged2、twosided4、fused2、gpu8、gpu8stack、gpu8full、gpu4full、gpu4pipe 或 gpu2pipe")
    gpu8 = decomp_mode == "gpu8"
    gpu8stack = decomp_mode == "gpu8stack"
    gpu8full = decomp_mode == "gpu8full"
    gpu4full = decomp_mode == "gpu4full"
    gpu4pipe = decomp_mode == "gpu4pipe"
    gpu2pipe = decomp_mode == "gpu2pipe"
    gpu4_layout = gpu4full or gpu4pipe
    gpu_pipe_mode = gpu4pipe or gpu2pipe
    gpu_fast = gpu8full or gpu4_layout or gpu2pipe
    gpu_stack = gpu8stack or gpu_fast
    gpu_any = gpu8 or gpu_stack
    if gpu_any and nch != 2:
        raise ValueError("GPU支路当前只支持双声道：2个前置各负责一个声道，再分4条半声道")
    if gpu_stack:
        if io_mode != "direct":
            raise ValueError("gpu8stack/gpu8full 当前只支持 io_mode=direct")
        if ratio < 1.0:
            raise ValueError("gpu8stack/gpu8full 当前只支持 ratio>=1；λ<1 的余数带限重采样尚未接入")
    if tile_workers is None:
        tile_workers = (GPU2PIPE_TILE_WORKERS if gpu2pipe else
                        GPU4PIPE_TILE_WORKERS if gpu4pipe else
                        GPU4FULL_TILE_WORKERS if gpu4full else
                        GPU8FULL_TILE_WORKERS if gpu8full else
                        GPU8STACK_TILE_WORKERS if gpu8stack else N_TILE)
    if vram_stack_bands is None:
        vram_stack_bands = (GPU2PIPE_VRAM_STACK_BANDS if gpu2pipe else
                            GPU4PIPE_VRAM_STACK_BANDS if gpu4pipe else
                            GPU4FULL_VRAM_STACK_BANDS if gpu4full
                            else VRAM_STACK_BANDS)
    vram_stack_bands = int(vram_stack_bands)
    if gpu_stack and vram_stack_bands < 0:
        raise ValueError("vram_stack_bands 必须 >=0；0=无栈零容量直接交接")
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
    gpu_mem_guard_info = _gpu2pipe_memory_guard(n, target, decomp_mode)
    sem = threading.Semaphore(max(2, 2 * tile_workers))
    # 已完成/处理中但尚未 cleanup 的 band 数上限：控制磁盘 spool 积压。
    band_slots = threading.Semaphore(max(8, 2 * N_DECOMP))
    fused_front = decomp_mode == "fused2"
    front_workers = 0 if (fused_front or gpu2pipe) else N_FRONT
    front_exec = (None if (fused_front or gpu2pipe) else
                  ThreadPoolExecutor(max_workers=N_FRONT, thread_name_prefix="v17-front"))
    decomp_workers = (2 if gpu2pipe else 4 if gpu4_layout else 8 if gpu_any else
                      N_DECOMP if decomp_mode in ("split4", "twosided4") else 2)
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
    gpu_torch = None
    gpu_streams_front = []
    gpu_streams_decomp = []
    gpu_streams_consumer = []
    gpu_synth_streams = []
    acc_exec = None
    acc_futs = []
    deliveries = None
    synth_queues = None
    synth_states = []
    vram_stack = None
    fused_gpu_futs = []
    try:
        if gpu_any:
            gpu_torch = _gpu_import()
            gpu_torch.cuda.reset_peak_memory_stats()
            # 每条并行任务独立non-default stream；否则PyTorch会落在同一个默认
            # stream上互相串行，测得的“8 worker”就不是真并发。
            gpu_streams_front = [gpu_torch.cuda.Stream() for _ in range(nch)]
            gpu_streams_decomp = [gpu_torch.cuda.Stream() for _ in range(8)]
            if gpu_fast:
                gpu_streams_consumer = [gpu_torch.cuda.Stream() for _ in range(tile_workers)]
            if gpu_pipe_mode:
                gpu_synth_streams = [gpu_torch.cuda.Stream()
                                     for _ in range(GPU2PIPE_SYNTH_WORKERS
                                                    if gpu2pipe else nch)]
            rt.event("gpu_backend", device=gpu_torch.cuda.get_device_name(0),
                     torch_version=gpu_torch.__version__,
                     cuda_version=gpu_torch.version.cuda,
                     float64="mixed",
                     gpu_data_dtype="tile_cleanup_eq=float32;front_decomp=float64",
                     double_for="front_decomposition,accumulation,rms,positions,gain_construction",
                     dnn_off=True)
        rt.event("start", frames=n, channels=nch, fs=fs, ratio=ratio, target=target,
                 tile_seconds=float(tile_seconds), workers=[front_workers, decomp_workers, tile_workers],
                 synth_workers=(GPU2PIPE_SYNTH_WORKERS if gpu2pipe else
                                nch if gpu_pipe_mode else 0),
                 include_sub=bool(include_sub), sub_method="linear_time_interp",
                 io_mode=io_mode, requested_io_mode=requested_io_mode,
                 decomp_mode=decomp_mode, decomp_workers=decomp_workers,
                 cpu_affinity=({k: list(v) for k, v in thread_affinity.items()}
                                 if thread_affinity is not None else
                                 (list(affinity_cpus) if affinity_cpus is not None else None)))
        front_pool = decomp_exec if fused_front else front_exec
        if gpu2pipe:
            # 每声道1个合并worker：先做GPU前置，再同一线程连续分解1..44。
            # 该worker自己把shared的front结果登记出来，主线程据此先做低频直通渲染。
            if int(vram_stack_bands) == 0:
                vram_stack = _DirectBandHandoff()
            else:
                vram_stack = _VRAMBandStack(vram_stack_bands)
            rt.event("vram_stack_init", backend=decomp_mode,
                     max_items=int(vram_stack_bands), n=n, band_bytes=int(n * 8))
            front_ready = [threading.Event() for _ in range(nch)]
            front_shared = {}
            front_errors = {}
            for ch in range(nch):
                fused_gpu_futs.append(decomp_exec.submit(
                    _gpu_front_decompose_stack_channel, rt, ch,
                    np.array(src2[:, ch], copy=True), fs,
                    (run_dir / "_stage" / "low" / ("ch%d" % ch)) if include_sub else None,
                    ratio, float(tile_seconds), vram_stack,
                    gpu_streams_decomp[ch], front_ready[ch],
                    front_shared, front_errors, decomp_mode))
            for ch in range(nch):
                front_ready[ch].wait()
                if front_errors.get(ch) is not None:
                    raise front_errors[ch]
                shared_by_ch[ch] = front_shared[ch]
        elif gpu_any:
            fronts = [front_pool.submit(
                          _gpu_front_task, rt, ch, np.array(src2[:, ch], copy=True), fs,
                          (run_dir / "_stage" / "low" / ("ch%d" % ch)) if include_sub else None,
                          ratio, float(tile_seconds), gpu_streams_front[ch], True, not gpu4_layout)
                      for ch in range(nch)]
        else:
            fronts = [front_pool.submit(
                          _front_task, rt, ch, np.array(src2[:, ch], copy=True), fs,
                          (run_dir / "_stage" / "low" / ("ch%d" % ch)) if include_sub else None,
                          ratio, float(tile_seconds), decomp_mode != "twosided4")
                      for ch in range(nch)]
        if not gpu2pipe:
            for f in fronts:
                shared_by_ch[len(shared_by_ch)] = f.result()
        if gpu_any:
            gpu_torch.cuda.synchronize()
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
            if gpu_fast:
                # 4个极低频直通小瓦片也走同一GPU线性插值渲染；结果D2H进低频累加。
                low_arrays = {ch: [] for ch in range(nch)}
                with gpu_torch.cuda.stream(gpu_streams_consumer[0]):
                    for ch in range(nch):
                        for rec in shared_by_ch[ch]["low_records"]:
                            tt0 = time.perf_counter(); cc0 = time.thread_time()
                            g = _render_tile_gpu(rec, gpu_torch, gpu_torch.device("cuda"))
                            low_arrays[ch].append(
                                g.detach().to("cpu", dtype=gpu_torch.float64).numpy())
                            rt.event("tile_done", worker="gpu-low",
                                     mode="linear_fallback", frames=int(g.numel()),
                                     wall_s=round(time.perf_counter() - tt0, 6),
                                     cpu_s=round(time.thread_time() - cc0, 6),
                                     backend=decomp_mode, compute="gpu", low_band=True)
                low_raw_by_ch = low_arrays
            else:
                # 旧路径：极低频小瓦片由CPU线程池渲染。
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
            if gpu2pipe:
                sh["remaining"] = 1
            elif gpu4_layout:
                sh["remaining"] = 2
            elif gpu_any:
                sh["remaining"] = 4
            elif decomp_mode == "twosided4":
                sh["remaining"] = 2
            else:
                sh["remaining"] = 1 if decomp_mode in ("merged2", "fused2") else (
                    2 if sh["cut"] is not None else 1)
        # 前置结果留在共享字典；所有分解任务只读引用，最后一个组退出时清空。
        pending_decomp = set(fused_gpu_futs) if gpu2pipe else set()
        stack_futs = []
        stack_closed = False
        if gpu_stack:
            if vram_stack is None:
                if int(vram_stack_bands) == 0:
                    vram_stack = _DirectBandHandoff()
                else:
                    vram_stack = _VRAMBandStack(vram_stack_bands)
                rt.event("vram_stack_init", backend=decomp_mode,
                         max_items=int(vram_stack_bands), n=n,
                         band_bytes=int(n * 8))
            if gpu_fast:
                v17.load_eq_table()
                if gpu_pipe_mode:
                    if gpu2pipe:
                        # gpu2pipe：每声道1个合成worker（共2）；合成前容量可配，
                        # 0时使用真正的零容量会合（queue.Queue(maxsize=0)是无界，不能这么设）。
                        synth_stack_depth = GPU2PIPE_SYNTH_QUEUE_BANDS
                        if int(synth_stack_depth) <= 0:
                            synth_queues = [_DirectBandHandoff() for _ in range(nch)]
                        else:
                            synth_queues = [queue.Queue(maxsize=int(synth_stack_depth))
                                            for _ in range(nch)]
                        eq_release_gate = _GpuEqReleaseGate(rt, gpu_torch, nch)
                        cleanup_release_governor = _GpuCleanupReleaseGovernor(
                            rt, gpu_torch, gpu_torch.device("cuda"),
                            GPU2PIPE_CLEANUP_SOFT_RESERVED_MIB)
                        rt.gpu_cleanup_release_governor = cleanup_release_governor
                        synth_states = [
                            _ChannelSynthState(rt, ch, active, target, src2[:, ch], fs,
                                               low_raw_by_ch.get(ch), bool(include_sub),
                                               gpu_torch, gpu_torch.device("cuda"),
                                               eq_gate=eq_release_gate,
                                               release_governor=cleanup_release_governor)
                            for ch in range(nch)]
                        acc_exec = ThreadPoolExecutor(
                            max_workers=GPU2PIPE_SYNTH_WORKERS,
                            thread_name_prefix="v17-synth")
                        acc_futs = []
                        for ch in range(nch):
                            for local_i in range(GPU2PIPE_SYNTH_PER_CHANNEL):
                                wi = ch * GPU2PIPE_SYNTH_PER_CHANNEL + local_i
                                acc_futs.append(acc_exec.submit(
                                    _synth_cleanup_worker, rt, synth_queues[ch],
                                    synth_states[ch], fs, gpu_torch,
                                    gpu_synth_streams[wi], decomp_mode))
                        tile_synth_streams = [
                            [gpu_synth_streams[ch * GPU2PIPE_SYNTH_PER_CHANNEL + j]
                             for j in range(GPU2PIPE_SYNTH_PER_CHANNEL)]
                            for ch in range(nch)]
                    else:
                        # gpu4pipe仍为每声道1个合成worker，容量2整带包队列。
                        synth_queues = [queue.Queue(maxsize=GPU4PIPE_SYNTH_QUEUE_BANDS)
                                        for _ in range(nch)]
                        acc_exec = ThreadPoolExecutor(max_workers=nch,
                                                      thread_name_prefix="v17-synth")
                        acc_futs = [acc_exec.submit(
                                        _channel_synthesis_finalize, rt, ch, active, target,
                                        src2[:, ch], fs, low_raw_by_ch.get(ch),
                                        synth_queues[ch], bool(include_sub), gpu_torch,
                                        gpu_synth_streams[ch], decomp_mode)
                                    for ch in range(nch)]
                        tile_synth_streams = [[gpu_synth_streams[ch]] for ch in range(nch)]
                    stack_futs = [tile_exec.submit(
                                      _vram_stack_tile_consumer_gpu, rt, vram_stack, fs,
                                      ratio, n, float(tile_seconds), target, gpu_torch,
                                      gpu_streams_consumer[i], synth_queues,
                                      tile_synth_streams, decomp_mode)
                                  for i in range(tile_workers)]
                    if gpu2pipe:
                        # 预热后EQ的频率响应，在已有worker跑起来后由主线程并行完成；
                        # 避免最后一个声道进入尾段时才花约0.3秒首次构造/上传gain。
                        pw0 = time.perf_counter()
                        _gpu_power_eq_gain(
                            gpu_torch, target, fs,
                            gpu_torch.device("cuda", gpu_torch.cuda.current_device()))
                        gpu_torch.cuda.current_stream().synchronize()
                        rt.event("eq_gain_prewarmed", wall_s=round(time.perf_counter() - pw0, 6),
                                 frames=int(target), fs=float(fs))
                else:
                    # 两条声道收尾线程：各自按k=1..44等待到达的clean带并累加；
                    # 运行在GPU消费者旁边，把原来的2.09秒串行尾段叠进消费阶段。
                    deliveries = [_BandDelivery() for _ in range(nch)]
                    acc_exec = ThreadPoolExecutor(max_workers=nch, thread_name_prefix="v17-accum")
                    acc_futs = [acc_exec.submit(
                                    _channel_stream_finalize, rt, ch, active, target,
                                    src2[:, ch], fs, low_raw_by_ch.get(ch),
                                    deliveries[ch], bool(include_sub))
                                for ch in range(nch)]
                    stack_futs = [tile_exec.submit(
                                      _vram_stack_consumer_gpu, rt, vram_stack, fs, ratio,
                                      n, float(tile_seconds), target, gpu_torch,
                                      gpu_streams_consumer[i], deliveries, decomp_mode)
                                  for i in range(tile_workers)]
            else:
                # 旧gpu8stack对照：N个瓦片线程进入取带循环。
                stack_futs = [tile_exec.submit(
                                  _vram_stack_consumer, rt, vram_stack, fs, ratio,
                                  n, float(tile_seconds), target)
                              for _ in range(tile_workers)]
        gpu_task_no = 0
        for ch in range(nch):
            if gpu2pipe:
                # 2个合并worker已在前置阶段提交：它们完成front后自行连续分解。
                continue
            if gpu_any:
                if gpu4_layout:
                    # twosided4：每声道2个worker，1..22从z_first上行、23..44从z_top下行，在23相遇。
                    meet = max(2, (last + 1) // 2)
                    gpu_jobs = [(1, meet, "up", "z_first"),
                                (meet, last, "down", "z_top")]
                else:
                    cuts = shared_by_ch[ch]["gpu_quadrant"]["cuts"]
                    gpu_jobs = [
                        (cuts[0], cuts[1], "up", "z_first"),
                        (cuts[1], cuts[2], "down", "z_meet"),
                        (cuts[2], cuts[3], "up", "z_meet"),
                        (cuts[3], cuts[4], "down", "z_top"),
                    ]
                for st, en, direction, source_key in gpu_jobs:
                    if gpu_stack:
                        fut = decomp_exec.submit(
                            _gpu_decompose_stack_group, rt, shared_by_ch[ch], ch,
                            st, en, direction, source_key, vram_stack,
                            gpu_streams_decomp[gpu_task_no], decomp_mode)
                    else:
                        fut = decomp_exec.submit(
                            _gpu_decompose_group, rt, shared_by_ch[ch], ch,
                            st, en, direction, source_key, fs, ratio, n, run_dir,
                            float(tile_seconds), tile_exec, sem, band_slots,
                            gpu_streams_decomp[gpu_task_no])
                    gpu_task_no += 1
                    pending_decomp.add(fut)
                continue
            elif decomp_mode in ("merged2", "fused2"):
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
        while pending_decomp or correction_futs or cleanup_futs or rt.bands or stack_futs:
            rt.sample()
            if gpu_stack and not stack_closed and not pending_decomp:
                # 所有生产者已退出，FIFO尾巴之后放N个哨兵；每个消费worker取到一个就退出。
                for _ in range(len(stack_futs)):
                    vram_stack.put(None)
                stack_closed = True
            fsets = [x for x in (pending_decomp, set(correction_futs.values()),
                                  set(cleanup_futs.values()), set(stack_futs)) if x]
            if fsets:
                all_futs = set().union(*fsets)
                done, _ = wait(all_futs, timeout=0.05, return_when=FIRST_COMPLETED)
            else:
                done = set(); time.sleep(0.01)
            for f in list(done):
                if f in stack_futs:
                    stack_futs.remove(f)
                    f.result()
                elif f in pending_decomp:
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
        for fut in stack_futs:
            fut.result()
        if gpu_pipe_mode:
            # 所有瓦片渲染worker已退出；每个合成绩线程各收一个队尾哨兵。
            if gpu2pipe:
                for q in synth_queues:
                    for _ in range(GPU2PIPE_SYNTH_PER_CHANNEL):
                        q.put(None)
            else:
                for q in synth_queues:
                    q.put(None)
        if gpu_fast:
            for fut in acc_futs:
                fut.result()
        if len(rt.final) != nch * len(active):
            raise RuntimeError("cleanup result count mismatch %d vs %d" % (len(rt.final), nch * len(active)))
        high = np.empty((target, nch), dtype=np.float64)
        low = np.empty((target, nch), dtype=np.float64) if include_sub else None
        if gpu_fast:
            # 两声道已在合成阶段并行做完累加、RMS恢复、静态后EQ和低支路拼接。
            if gpu2pipe:
                for ch in range(nch):
                    cres = synth_states[ch].result
                    if cres is None or cres["ch"] != ch:
                        raise RuntimeError("gpu2pipe channel synthesis missing ch%d" % ch)
                    high[:, ch] = cres["high"]
                    if include_sub:
                        low[:, ch] = cres["low"]
            else:
                for ch in range(nch):
                    cres = acc_futs[ch].result()
                    if cres["ch"] != ch:
                        raise RuntimeError("channel finalizer ch mismatch")
                    high[:, ch] = cres["high"]
                    if include_sub:
                        low[:, ch] = cres["low"]
        else:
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
                 "synth_workers": (GPU2PIPE_SYNTH_WORKERS if gpu2pipe else
                                   nch if gpu_pipe_mode else 0),
                 "synth_stack_bands": (GPU2PIPE_SYNTH_QUEUE_BANDS if gpu2pipe
                                       else GPU4PIPE_SYNTH_QUEUE_BANDS
                                       if gpu4pipe else 0),
                 "front_decomp_fused": bool(gpu2pipe),
                 "front_decomp_workers": (decomp_workers if gpu2pipe else 0),
                 "gpu_synth_tail": ("gpu_float64_accum+torch_cuda_fft_float32_eq"
                                    if gpu2pipe else "legacy_cpu"),
                 "gpu_memory_guard": gpu_mem_guard_info,
                 "cleanup_gain_cache": (
                     dict(_CLEANUP_GAIN_STATS, entries=len(_CLEANUP_GAIN_CACHE),
                          max_entries=_CLEANUP_GAIN_MAX) if gpu2pipe else None),
                 "gpu_eq_gain_cache": (
                     dict(_GPU_EQ_GAIN_STATS, entries=len(_GPU_EQ_GAIN_CACHE),
                          max_entries=_GPU_EQ_GAIN_MAX) if gpu2pipe else None),
                 "decomp_mode": decomp_mode,
                 "tile_workers": tile_workers,
                 "vram_stack": (vram_stack.snapshot() if vram_stack is not None else None),
                 "gpu_max_allocated_mib": (round(gpu_torch.cuda.max_memory_allocated() / 1048576.0, 3)
                                           if gpu_torch is not None else None),
                 "gpu_max_reserved_mib": (round(gpu_torch.cuda.max_memory_reserved() / 1048576.0, 3)
                                          if gpu_torch is not None else None),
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
    except BaseException:
        import traceback
        traceback.print_exc()
        raise
    finally:
        if front_exec is not None:
            front_exec.shutdown(wait=True)
        decomp_exec.shutdown(wait=True)
        tile_exec.shutdown(wait=True)
        if acc_exec is not None:
            acc_exec.shutdown(wait=True)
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
                    io_mode="direct", decomp_mode="gpu2pipe", tile_workers=None,
                    cpu_affinity=None, vram_stack_bands=None, long_mode="auto",
                    gpu_reset="process", output_format="flac"):
    """与正式 process_wav(device=cpu) 同参数、同末端 R/p/RMS/EQ，CPU核心走实验室流水线。

    long_mode: auto（默认，超过全长显存预算自动分段）/ segmented（强制分段）/ full（全长）。
    gpu_reset: GPU分段时process（默认，每段新子进程，退出即释放全部CUDA显存再重载）/
               cache（同进程，仅empty_cache，CUDA context不卸载）/
               none（仅基准诊断：同进程且段间不主动释放；不建议生产，显存可能累积）。
    """
    if long_mode not in ("auto", "segmented", "full"):
        raise ValueError("long_mode必须是auto、segmented或full")
    if gpu_reset not in ("process", "cache", "none"):
        raise ValueError("gpu_reset必须是process、cache或none")
    if output_format not in ("flac", "opus", "aac"):
        raise ValueError("output_format必须是flac、opus或aac")
    probe = sf.info(str(input_path))
    if output_format == "opus":
        from ..export.audio import opus_input_rate_allowed
        fx = int(probe.samplerate)
        if v17.should_upsample_input(fx, pitch_semitones):
            fx = int(v17.INPUT_UPSAMPLE_TARGET_FS)
        if not opus_input_rate_allowed(fx):
            raise ValueError("Opus只允许输入采样率<88200Hz；当前输出采样率%dHz，不可选Opus" % fx)
    # 先验证最终输出目录真的能写出东西，再做读整首/剪口/GPU等任何耗时工作。
    write_probe = _preflight_output_write(output_path, int(probe.samplerate), int(probe.channels))
    if verbose:
        print("[lab] write smoke OK: dir=%s FLAC_PCM24 bytes=%d" %
              (write_probe["dir"], write_probe["probe_bytes"]), file=sys.stderr, flush=True)
    if long_mode != "full":
        n_est = int(probe.frames)
        if int(probe.samplerate) < 44100 and float(pitch_semitones) > 0:
            n_est = int(round(n_est * 48000.0 / float(probe.samplerate)))
        try:
            _gpu2pipe_memory_guard(n_est, n_est, "gpu2pipe")
            over_budget = False
        except MemoryError:
            over_budget = True
        if long_mode == "segmented" or (long_mode == "auto" and over_budget):
            if int(probe.samplerate) < 44100 and float(pitch_semitones) > 0:
                raise ValueError("长文件分段模式暂不支持fs<44100且升调的条件上采样路径")
            from .long_mode import process_wav_segmented
            return process_wav_segmented(
                input_path, output_path, ratio=ratio, pitch_semitones=pitch_semitones,
                tile_seconds=tile_seconds, workdir=workdir, keep_work=keep_work,
                verbose=verbose, io_mode=io_mode, decomp_mode=decomp_mode,
                tile_workers=tile_workers, cpu_affinity=cpu_affinity,
                vram_stack_bands=vram_stack_bands, gpu_reset=gpu_reset,
                output_format=output_format)
    input_data, fs_read = sf.read(input_path, always_2d=True, dtype="float64")
    if tile_workers is None:
        tile_workers = (GPU2PIPE_TILE_WORKERS if decomp_mode == "gpu2pipe" else
                        GPU4PIPE_TILE_WORKERS if decomp_mode == "gpu4pipe" else
                        GPU4FULL_TILE_WORKERS if decomp_mode == "gpu4full" else
                        GPU8FULL_TILE_WORKERS if decomp_mode == "gpu8full" else
                        GPU8STACK_TILE_WORKERS if decomp_mode == "gpu8stack" else N_TILE)
    if vram_stack_bands is None:
        vram_stack_bands = (GPU2PIPE_VRAM_STACK_BANDS if decomp_mode == "gpu2pipe" else
                            GPU4PIPE_VRAM_STACK_BANDS if decomp_mode == "gpu4pipe" else
                            GPU4FULL_VRAM_STACK_BANDS if decomp_mode == "gpu4full"
                            else VRAM_STACK_BANDS)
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
            cpu_affinity=cpu_affinity, vram_stack_bands=vram_stack_bands)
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
    direct_encode_info = None
    if output_format == "flac":
        sf.write(str(output_path), y_out, fs_int, format="FLAC", subtype="PCM_24")
    else:
        # 最终整首PCM直接进Opus/AAC编码器，不先写整首FLAC母版（内部段FLAC不变）。
        from ..export.audio import PCMStreamEncoder
        with PCMStreamEncoder(output_path, output_format, fs_int, nch) as enc:
            enc.write(y_out)
            direct_encode_info = enc.finish()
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
            "vram_stack_bands": int(vram_stack_bands),
            "cpu_affinity": ({k: list(v) for k, v in _normalize_thread_affinity(cpu_affinity).items()}
                             if isinstance(cpu_affinity, dict) else
                             (list(_normalize_cpu_affinity(cpu_affinity))
                              if _normalize_cpu_affinity(cpu_affinity) is not None else None)),
            "peak": post, "pre_normalize_peak": pre,
            "normalized_to_0dbfs": bool(pre > 1.0), "normalize_gain": norm_gain,
            "ratio": float(ratio), "pitch_semitones": float(pitch_semitones),
            "core_ratio": plan.core_ratio, "core_frames": plan.frames_core,
            "path": str(output_path), "tile_seconds": float(tile_seconds),
            "output_format": output_format, "direct_encode": direct_encode_info}
    if verbose:
        if output_format == "flac":
            print("[lab] written %s format=FLAC subtype=PCM_24 peak=%.9f" % (output_path, post), file=sys.stderr)
        else:
            print("[lab] written %s format=%s direct_from_pcm=True peak=%.9f bytes=%d" %
                  (output_path, output_format, post, int(Path(output_path).stat().st_size)),
                  file=sys.stderr)
    return info


def process_wav_cpu_gpu_style(input_path, output_path, ratio=1.2,
                              pitch_semitones=0.0, verbose=True):
    """正式 CPU 入口：纯 CPU 运行与默认 GPU 路径同式的 gpu2pipe 数值管线。

    1–2 声道：CPU tiled 参考路径（fused2），固定 H46 合并频带、极低频线性支路、
    GPU 同式 float32 cleanup/EQ，以及同一逐带能量校正；不导入或初始化 CUDA。
    临时文件放在目标文件同盘目录，结束后自动清理。
    """
    probe = sf.info(str(input_path))
    if int(probe.channels) not in (1, 2):
        raise ValueError("CPU统一路径只支持1/2声道；当前%d声道" % int(probe.channels))
    parent = Path(output_path).resolve().parent
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".noodle_stretcher_cpu_", dir=str(parent)) as td:
        info = process_wav_lab(
            input_path, output_path, ratio=ratio, pitch_semitones=pitch_semitones,
            workdir=td, keep_work=False, verbose=verbose, io_mode="direct",
            decomp_mode="fused2", long_mode="full")
    info["device"] = "cpu"
    info["cpu_numeric"] = "gpu2pipe_float32_emulation"
    return info


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        description="V17 实验室标准GPU流程gpu2pipe：2合并前级→零容量会合→6瓦片(15s)→零容量会合→2合成(每声道1)，全程不设栈")
    ap.add_argument("input", nargs="?"); ap.add_argument("output", nargs="?")
    ap.add_argument("--batch-manifest", default=None,
                    help="JSON数组（或'-'读stdin），每项含input/output，可选ratio/pitch/tile_seconds；"
                         "同一进程依次处理复用torch/CUDA上下文，输出用--batch-summary可写JSON汇总")
    ap.add_argument("--batch-summary", default=None,
                    help="批处理逐文件耗时JSON汇总输出路径")
    ap.add_argument("--ratio", type=float, default=1.1034)
    ap.add_argument("--pitch", type=float, default=1.0)
    ap.add_argument("--tile-seconds", type=float, default=TILE_SECONDS)
    ap.add_argument("--workdir", default=None,
                    help="仅调试覆盖：默认在输出文件所在文件夹创建本次专用临时目录；成功或失败后默认自动清理")
    ap.add_argument("--keep-work", action="store_true")
    ap.add_argument("--io-mode", choices=("direct", "memory", "disk"), default="direct")
    ap.add_argument("--long-mode", choices=("auto", "segmented", "full"), default="auto",
                    help="auto=超全长预算自动按低响度剪口分段（CPU/GPU都可用）；segmented=强制分段；full=全长原流程")
    ap.add_argument("--gpu-reset", choices=("process", "cache", "none"), default="process",
                    help="GPU分段显存重置：process=每段新子进程（默认，整体释放并重载）；cache=同进程仅empty_cache；none=仅基准诊断，段间不主动释放")
    ap.add_argument("--output-format", choices=("flac", "opus", "aac"), default="flac",
                    help="最终交付格式。flac=FLAC PCM24母版(原行为)；opus/aac=最终PCM直接进编码器，"
                         "不落整首FLAC母版。长文件内部seg*.flac仍保留（内部中转）。")
    ap.add_argument("--decomp-mode", choices=("split4", "merged2", "twosided4", "fused2", "gpu8", "gpu8stack", "gpu8full", "gpu4full", "gpu4pipe", "gpu2pipe"),
                    default="gpu2pipe",
                    help="默认标准gpu2pipe（2合并前级→6瓦片→2合成，全程零容量会合、不设栈）")
    ap.add_argument("--tile-workers", type=int, default=None,
                    help="瓦片端worker数；默认CPU fused2=6、gpu8stack=7、gpu8full=6、gpu4full/gpu4pipe=4、gpu2pipe=6")
    ap.add_argument("--vram-stack-bands", type=int, default=None,
                    help="gpu4full/gpu4pipe默认24带、gpu2pipe默认0（无栈零容量会合）、其他GPU默认96带")
    ap.add_argument("--cpu-affinity", default=None,
                    help="限制整个处理进程的逻辑CPU，如 0,2,4,6；默认不限制")
    a = ap.parse_args(argv)
    common = dict(workdir=a.workdir, keep_work=a.keep_work, io_mode=a.io_mode,
                  decomp_mode=a.decomp_mode, tile_workers=a.tile_workers,
                  cpu_affinity=a.cpu_affinity, vram_stack_bands=a.vram_stack_bands,
                  long_mode=a.long_mode, gpu_reset=a.gpu_reset,
                  output_format=a.output_format)
    if a.batch_manifest:
        if a.input is not None or a.output is not None:
            ap.error("--batch-manifest不能和位置参数input/output同时使用")
        if a.batch_manifest == "-":
            jobs = json.load(sys.stdin)
            base_dir = Path.cwd()
        else:
            manifest = Path(a.batch_manifest).resolve()
            jobs = json.loads(manifest.read_text(encoding="utf-8-sig"))
            base_dir = manifest.parent
        if not isinstance(jobs, list) or not jobs:
            raise ValueError("batch manifest必须是非空JSON数组")

        def _job_path(job, key):
            if key not in job:
                raise ValueError("batch job缺少字段: %s" % key)
            p = Path(str(job[key]))
            return str((base_dir / p).resolve() if not p.is_absolute() else p)

        batch_start = time.perf_counter()
        summaries = []
        for i, job in enumerate(jobs, 1):
            input_path = _job_path(job, "input")
            output_path = _job_path(job, "output")
            ratio = float(job.get("ratio", a.ratio))
            pitch = float(job.get("pitch", job.get("pitch_semitones", a.pitch)))
            tile_seconds = float(job.get("tile_seconds", a.tile_seconds))
            print("[batch] job %d/%d %s -> %s" % (i, len(jobs), input_path, output_path),
                  file=sys.stderr, flush=True)
            t0 = time.perf_counter()
            info = process_wav_lab(input_path, output_path, ratio, pitch, tile_seconds,
                                   verbose=True, **common)
            wall = time.perf_counter() - t0
            summaries.append({"index": i, "input": input_path, "output": output_path,
                              "ratio": ratio, "pitch_semitones": pitch,
                              "tile_seconds": tile_seconds,
                              "wall_seconds": round(wall, 6),
                              "status": "ok"})
            print("[batch] done %d/%d wall=%.3fs" % (i, len(jobs), wall),
                  file=sys.stderr, flush=True)
            del info
        total = time.perf_counter() - batch_start
        if a.batch_summary:
            Path(a.batch_summary).write_text(
                json.dumps({"jobs": summaries, "total_wall_seconds": round(total, 6)},
                           ensure_ascii=False, indent=2), encoding="utf-8")
        print("[batch] all done jobs=%d total_wall=%.3fs" % (len(jobs), total),
              file=sys.stderr, flush=True)
    else:
        if a.input is None or a.output is None:
            ap.error("需要位置参数input output，或使用--batch-manifest")
        if a.batch_summary:
            ap.error("--batch-summary只能和--batch-manifest一起使用")
        process_wav_lab(a.input, a.output, a.ratio, a.pitch, a.tile_seconds, verbose=True,
                        **common)


if __name__ == "__main__":
    main()
