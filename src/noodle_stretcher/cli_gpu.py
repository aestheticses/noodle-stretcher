# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""GPU 版命令行：固定 CUDA + V2-frac + veryslow，不暴露 CPU 或快档。"""
from __future__ import annotations

import argparse
import sys


def _gpu_profile(value: str) -> str:
    value = {"standard": "veryslow", "meticulous": "veryslow"}.get(value, value)
    if value != "veryslow":
        raise argparse.ArgumentTypeError(
            "invalid GPU profile %r (GPU edition supports only veryslow)" % value)
    return value


def main(argv=None) -> int:
    from . import __version__

    args = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(
        prog="noodle-stretcher-gpu",
        description="音乐拉面师傅 GPU 版 — 时间伸缩命令行（V2-frac + CUDA）",
        epilog="示例: noodle-stretcher-gpu input.wav output.flac --ratio 1.2 --output-format flac")
    ap.add_argument("input", help="输入音频文件：WAV / MP3 / OGG / OPUS / FLAC")
    ap.add_argument("output", help="输出音频文件（由 --output-format 决定编码；FLAC 为无损）")
    ap.add_argument("--ratio", type=float, default=1.2,
                    help="时长倍率：输出时长 / 输入时长（默认 1.2）")
    ap.add_argument("--pitch", type=float, default=0.0,
                    help="音高偏移，单位半音（默认 0）")
    ap.add_argument("--output-format", choices=("flac", "opus", "aac"), default="flac",
                    help="输出编码（默认 flac）")
    ap.add_argument("--profile", type=_gpu_profile, default="veryslow",
                    help="GPU 版仅支持 veryslow（质量优先）；standard / meticulous 仅作兼容别名")
    ap.add_argument("--device", choices=("gpu",), default="gpu",
                    help="GPU 版固定使用 gpu")
    ap.add_argument("--stereo-mode", choices=("v2frac",), default="v2frac",
                    help="GPU 版固定使用 v2frac（每带右声道共享左声道浮点映射）")
    ap.add_argument("--version", action="version",
                    version=f"NOODLE STRETCHER GPU CLI {__version__}")
    a = ap.parse_args(args)
    from .core import v2_frac
    v2_frac.process_wav(
        a.input, a.output, ratio=a.ratio, pitch_semitones=a.pitch,
        verbose=True, output_format=a.output_format, profile=a.profile,
        device="gpu",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
