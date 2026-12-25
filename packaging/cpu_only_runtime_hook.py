# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""PyInstaller CPU-only 构建的运行钩子：在界面导入前打开 CPU-only 开关。"""
import os

os.environ["NOODLE_STRETCHER_CPU_ONLY"] = "1"
