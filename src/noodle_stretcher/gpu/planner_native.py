"""可选 AOT 原生事件规划加速（仅 ``device="gpu"`` 路径使用）。

把 V2-frac insert 的串行累计循环交给已编译的 C 函数，运行时通过 ctypes
调用（CDLL 在 C 调用期间释放 GIL）；不引入 JIT、不需要运行时编译。
无 DLL / ABI 不匹配时返回 None，调用方自动走纯 Python 参考实现。
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading

import numpy as np

_c_int64 = ctypes.c_int64
_c_int32 = ctypes.c_int32
_c_double = ctypes.c_double
_p_double = ctypes.POINTER(_c_double)
_p_int64 = ctypes.POINTER(_c_int64)
_p_int32 = ctypes.POINTER(_c_int32)

_LOCK = threading.Lock()
_LIB = None
_TRIED = False
_COUNTERS = {"native_insert_calls": 0}
_COUNTERS_LOCK = threading.Lock()
_DLL_NAME = {"win32": "planner_kernel.dll",
             "darwin": "planner_kernel.dylib"}.get(
                 sys.platform, "planner_kernel.so")


def _dll_path():
    return os.environ.get(
        "NOODLE_PLANNER_DLL",
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     _DLL_NAME))


def _load():
    global _LIB, _TRIED
    if _LIB is not None:
        return _LIB
    with _LOCK:
        if _TRIED:
            return _LIB
        _TRIED = True
        if os.environ.get("NOODLE_DISABLE_NATIVE_PLANNER", "").strip().lower() in (
                "1", "true", "yes", "on"):
            return None
        path = _dll_path()
        if not os.path.isfile(path):
            return None
        try:
            lib = ctypes.CDLL(path)
            lib.planner_abi_version.argtypes = []
            lib.planner_abi_version.restype = ctypes.c_int32
            if int(lib.planner_abi_version()) != 1:
                return None
            fn = lib.plan_insert_f64
            fn.argtypes = [
                _c_int64, _c_int64, _c_int64, _c_int64,
                _p_double, _p_double, _p_double,
                _p_int64, _p_int64,
                _p_int32, _p_int64,
                _p_double, _p_double,
                _c_int32, _c_int32,
            ]
            fn.restype = _c_int32
        except OSError:
            return None
        _LIB = lib
        return _LIB


def _ptr(arr, typ):
    return ctypes.cast(arr.ctypes.data, ctypes.POINTER(typ))


def _insert_accel(N, T, anchors, periods, dither, gap_starts, gap_ends,
                  rule_zero_sign, has_dither):
    """供 ``plan_events_frac_v2(insert_accel=...)`` 调用的回调。

    输入数组由 plan_events_frac_v2 提供（f64/int64 连续数组）；
    返回 (counts int32[m], gap_zero int64[ng], inserted float)。
    """
    lib = _LIB
    if lib is None:
        raise RuntimeError("native planner DLL is not loaded")
    # 规划器内部构造的数组已是 f64/int64 连续数组；这里只做廉价检查，
    # 非连续时再复制（不会改变原输入）。
    if (anchors.dtype != np.float64 or not anchors.flags.c_contiguous):
        anchors = np.ascontiguousarray(anchors, dtype=np.float64)
    if (periods.dtype != np.float64 or not periods.flags.c_contiguous):
        periods = np.ascontiguousarray(periods, dtype=np.float64)
    if (dither.dtype != np.float64 or not dither.flags.c_contiguous):
        dither = np.ascontiguousarray(dither, dtype=np.float64)
    if gap_starts.dtype != np.int64 or not gap_starts.flags.c_contiguous:
        gap_starts = np.ascontiguousarray(gap_starts, dtype=np.int64)
    if gap_ends.dtype != np.int64 or not gap_ends.flags.c_contiguous:
        gap_ends = np.ascontiguousarray(gap_ends, dtype=np.int64)
    m = int(anchors.size)
    ng = int(gap_starts.size)
    counts = np.zeros(m, dtype=np.int32)
    gap_zero = np.zeros(ng, dtype=np.int64)
    inserted = _c_double(0.0)
    extra = _c_double(0.0)
    rc = lib.plan_insert_f64(
        int(N), int(T), m, ng,
        _ptr(anchors, _c_double), _ptr(periods, _c_double),
        _ptr(dither, _c_double),
        _ptr(gap_starts, _c_int64), _ptr(gap_ends, _c_int64),
        _ptr(counts, _c_int32), _ptr(gap_zero, _c_int64),
        ctypes.byref(inserted), ctypes.byref(extra),
        int(bool(rule_zero_sign)), int(bool(has_dither)),
    )
    if rc != 0:
        raise RuntimeError("native planner kernel returned %d" % int(rc))
    with _COUNTERS_LOCK:
        _COUNTERS["native_insert_calls"] += 1
    return counts, gap_zero, inserted.value


def get_insert_accelerator():
    """返回原生 insert 循环（仅 DLL 可用且未禁用时），否则 None。"""
    lib = _load()
    if lib is None:
        return None
    # 把当前已加载的 lib 绑定到回调，避免调用时再检查/重载。
    global _LIB
    _LIB = lib

    def _bound(*args, **kwargs):
        return _insert_accel(*args, **kwargs)

    return _bound


def reset_counters():
    with _COUNTERS_LOCK:
        _COUNTERS["native_insert_calls"] = 0


def get_counters():
    with _COUNTERS_LOCK:
        return dict(_COUNTERS)
