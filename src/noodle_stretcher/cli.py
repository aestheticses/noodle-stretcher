#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""统一入口：V1命令行后端已接入；现有桌面界面暂保留旧后端，待性能优化后再切V1。"""
from __future__ import annotations

import os
import sys


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    args = argv[1:]
    if args and args[0] == "--backend-v1":
        from noodle_stretcher.core.v1 import main as backend_v1_main
        return backend_v1_main(args[1:])
    # 现有界面/旧冻结包暂继续使用以下旧后端；V1界面接入待性能优化后单独进行。
    if args and args[0] == "--backend":
        from noodle_stretcher.core.v17 import main as backend_main
        return backend_main(args[1:])
    if args and args[0] == "--backend-v20":
        from noodle_stretcher.core.v20 import main as backend_main
        return backend_main(args[1:])
    if args and args[0] == "--backend-lab":
        if os.environ.get("NOODLE_STRETCHER_CPU_ONLY", "").strip() == "1":
            print("当前为 CPU-only 预编译版，不含 GPU 后端运行库。"
                  "需要 GPU 加速请从源码安装 CUDA 版 PyTorch 后运行或自行打包。",
                  file=sys.stderr)
            return 2
        from noodle_stretcher.gpu.gpu2pipe import main as backend_lab_main
        return backend_lab_main(args[1:])
    if args and args[0] == "--export-audio":
        from noodle_stretcher.export.audio import main as export_main
        return export_main(args[1:])
    from noodle_stretcher.ui.studio import main as ui_main
    return ui_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
