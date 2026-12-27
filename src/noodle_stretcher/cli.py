#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""统一入口：无参数启动桌面界面；带参数使用标准命令行（V2-frac，旧路径可显式选）。"""
from __future__ import annotations

import os
import sys

_LEGACY_FLAGS = ("--backend", "--backend-v20", "--backend-lab", "--export-audio")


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
        from noodle_stretcher.ui.studio import main as ui_main
        return ui_main(argv)
    if args[0] == "--backend-v1":
        from noodle_stretcher.core.v1 import main as backend_v1_main
        return backend_v1_main(args[1:])
    if args[0] in _LEGACY_FLAGS:
        print(f"未知参数：{args[0]}（用 --help 查看命令行用法；无参数启动桌面界面）", file=sys.stderr)
        return 2
    from noodle_stretcher.cli_v1 import main as cli_main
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
