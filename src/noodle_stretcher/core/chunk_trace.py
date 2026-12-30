"""可选：块级多进程流水线轻量 trace（默认关闭）。

设置环境变量 ``NOODLE_CHUNK_TRACE_DIR`` 后，父进程与每个 chunk worker 各自
写一个 JSONL 文件到该目录；未设置时不创建目录、文件或输出任何日志。trace
只记录时间、块编号、pid 与计数器，不改变调度、计算或输出。目录应由调用方
按每次运行单独创建；同一目录并发运行会互相覆盖同名 trace 文件。
"""
from __future__ import annotations

import json
import os
import time

TRACE_ENV = "NOODLE_CHUNK_TRACE_DIR"


def trace_dir_from_env():
    """返回配置的 trace 目录；空字符串/未设置返回 None（关闭）。"""
    raw = os.environ.get(TRACE_ENV, "").strip()
    return raw or None


class TraceWriter:
    """单个进程独占的 JSONL trace；每行立即 flush。"""

    def __init__(self, path):
        self.path = str(path)
        self._fh = open(self.path, "w", encoding="utf-8", buffering=1)
        self._seq = 0
        self._t0 = time.perf_counter()

    def emit(self, event, **fields):
        self._seq += 1
        record = {
            "seq": self._seq,
            "event": str(event),
            "ts_ns": time.time_ns(),
            "t_rel_s": round(time.perf_counter() - self._t0, 6),
        }
        record.update(fields)
        self._fh.write(json.dumps(
            record, ensure_ascii=False, separators=(",", ":")) + "\n")
        self._fh.flush()

    def close(self):
        fh = self._fh
        self._fh = None
        if fh is not None:
            fh.close()


def open_trace(filename):
    """按环境变量打开 trace；关闭时返回 None。显式开启但不可写时抛错。"""
    directory = trace_dir_from_env()
    if directory is None:
        return None
    os.makedirs(directory, exist_ok=True)
    return TraceWriter(os.path.join(directory, filename))


def open_worker_trace(pid=None):
    """打开当前 worker 独占的 trace 文件（按 pid 命名）。"""
    if pid is None:
        pid = os.getpid()
    return open_trace("worker_trace_%d.jsonl" % int(pid))
