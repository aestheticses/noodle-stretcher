# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""音乐拉面师傅命令行版入口（与桌面版同一标准路由；默认 V2-frac，可 --stereo-mode 选旧路径）。"""
from __future__ import annotations

import sys


def main(argv=None):
    from noodle_stretcher.core.v1 import main as v1_main
    return v1_main(list(sys.argv[1:] if argv is None else argv)) or 0


if __name__ == "__main__":
    raise SystemExit(main())
