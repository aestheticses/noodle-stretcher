# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""GPU 命名空间。

- ``gpu2pipe``：历史 V17 GPU 实验室后端，同时提供当前 CPU 主线的频带表与
  cleanup/EQ 数值辅助函数。
- ``v2frac_gpu``：当前 V2-frac 的可选速度原型（仅显式 device="gpu" 时
  延迟导入 torch；默认 CPU 路径不导入本模块）。
"""
