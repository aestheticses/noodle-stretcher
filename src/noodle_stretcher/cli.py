#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""GPU 版统一入口：无参数启动 GPU 桌面界面；带参数使用 GPU 命令行。"""
from __future__ import annotations

import os
import sys

_LEGACY_FLAGS = ("--backend", "--backend-v1", "--backend-v20", "--backend-lab",
                 "--export-audio")


def _hide_own_console_for_gui() -> None:
    """Console 子系统的 exe 双击打开 GUI 时，只隐藏本进程独占的黑色控制台。

    从已有 cmd/PowerShell 启动时 GetConsoleProcessList 会包含父 shell（count>1），
    这时不动控制台，避免隐藏用户自己的窗口。
    """
    if os.name != "nt":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            return
        procs = (ctypes.c_uint * 8)()
        count = kernel32.GetConsoleProcessList(procs, len(procs))
        hidden_child = os.environ.get("NOODLE_STRETCHER_HIDDEN_CHILD") == "1"
        if hidden_child or (getattr(sys, "frozen", False) and count == 1):
            ctypes.windll.user32.ShowWindow(hwnd, 0)  # SW_HIDE
    except Exception:
        pass


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    args = argv[1:]
    _hide_own_console_for_gui()
    if not args:
        from noodle_stretcher.ui.studio_gpu import main as ui_main
        return ui_main(argv)
    if args[0] == "--gpu-backend":
        # 冻结 GUI 的内部子进程入口，不进入公开帮助。
        from noodle_stretcher.core.v1 import main as backend_main
        return backend_main(args[1:])
    if args[0] == "--chunk-worker":
        # 长文件块级多进程的内部入口；不进入公开帮助。
        if len(args) != 2:
            print("--chunk-worker 需要恰好一个 job JSON 路径", file=sys.stderr)
            return 2
        from noodle_stretcher.core.v2_frac import run_chunk_worker
        return run_chunk_worker(args[1])
    if args[0] in _LEGACY_FLAGS:
        print(f"未知参数：{args[0]}（GPU 版不使用 CPU 专用标志；"
              "用 --help 查看命令行用法；无参数启动 GPU 桌面界面）", file=sys.stderr)
        return 2
    from noodle_stretcher.cli_gpu import main as cli_main
    try:
        return cli_main(args)
    except SystemExit as exc:
        # argparse 的 --help/--version/参数错误在普通调用里是 SystemExit；入口统一转退出码。
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 1


if __name__ == "__main__":
    raise SystemExit(main())
