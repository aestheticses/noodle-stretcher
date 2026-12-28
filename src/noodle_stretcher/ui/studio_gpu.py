# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""GPU 版桌面界面：沿用 CPU 版的布局与队列，只把运行档位切到 CUDA 后端。"""
from __future__ import annotations

from .studio import StretchStudioWindow
from .studio import main as _studio_main
from .studio import tr


class GpuStudioWindow(StretchStudioWindow):
    EDITION_NAME_CN = "音乐拉面师傅 GPU"
    EDITION_NAME_EN = "NOODLE STRETCHER GPU"
    EDITION_VERSION = "v1.5.0"
    EDITION_BADGE = "v1.5.0 GPU"
    EDITION_LOCAL_ZH = "●  本地 GPU 处理"
    EDITION_LOCAL_EN = "●  Local GPU processing"
    QUALITY_LABEL_ZH = "GPU 质量"
    QUALITY_LABEL_EN = "GPU QUALITY"
    QUALITY_CHOICES = (("质量优先", "Quality", "veryslow"),)
    QUALITY_TOOLTIP_ZH = (
        "GPU 版只使用 CUDA 后端，当前仅支持质量优先（veryslow）；"
        "快速档仅在 CPU 版提供。"
    )
    QUALITY_TOOLTIP_EN = (
        "The GPU edition uses CUDA only and currently supports quality-first "
        "(veryslow); Fast is available in the CPU edition only."
    )
    BACKEND_DEVICE = "gpu"
    STEREO_MODE = "v2frac"

    def __init__(self):
        super().__init__()
        self._apply_gpu_tooltips()

    def _apply_gpu_tooltips(self):
        self.local_label.setToolTip(tr(
            "本地 CUDA 处理，不上传音频；需要可用的 PyTorch + CUDA。",
            "Local CUDA processing; audio is never uploaded. Requires PyTorch + CUDA.",
        ))

    def _apply_language(self):
        super()._apply_language()
        self._apply_gpu_tooltips()

    def _output_algo_tag(self) -> str:
        return "GPU"


def main(argv=None):
    return _studio_main(argv, window_class=GpuStudioWindow)


if __name__ == "__main__":
    raise SystemExit(main())
