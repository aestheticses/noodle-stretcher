#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""统一入口：桌面界面与 --backend-v1 都只走 V1 CPU 后端。"""
from __future__ import annotations

import sys


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    args = argv[1:]
    if args and args[0] == "--backend-v1":
        from noodle_stretcher.core.v1 import main as backend_v1_main
        return backend_v1_main(args[1:])
    # 旧 CLI 标志已移除；未知 -- 选项明确报错，不能掉进 GUI 启动后挂住。
    if args and args[0].startswith("--"):
        print(f"未知参数：{args[0]}（仅支持 --backend-v1；无参数启动桌面界面）",
              file=sys.stderr)
        return 2
    from noodle_stretcher.ui.studio import main as ui_main
    return ui_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
