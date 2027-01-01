"""V21：V20核心算法 + V17式内存优化（第一阶段）。

与V20相同的veryslow(87带，旧名standard)/fast(44带)算法、六区核心降采样、固定逐带增益；
veryslow 的静态后EQ按实际核心倍率使用最终多倍率表，fast 保留原有单倍率后EQ表；
区别只在内存/输出路径：
1. 所有worker直接累加到全进程唯一的6个大区累加数组（按大区加锁）；
2. 长音频分块仍为45s/2s交叠，但结果写普通临时float32文件，不再映射整首输出。
"""
from __future__ import annotations

import argparse
import os

from . import v18, v19, v20
from .profiles import normalize_profile

V21_WORKERS = int(os.environ.get("V21_WORKERS", "8"))


def stretch_signal_v21_components(data, fs, target_frames, verbose=False,
                                  workers=None, profile="veryslow"):
    profile = normalize_profile(profile)
    if workers is None:
        workers = V21_WORKERS
    if profile == "veryslow":
        edges = v20.V20_BAND_EDGES
        target = v20.V20_CORE_BAND_TARGET_FS
        gains = v20.V20_FIXED_GAINS
        posteq = v20.v20_posteq_table_for_ratio(
            float(target_frames) / float(data.shape[0]))
    elif profile == "fast":
        edges = v20.V20_FAST_BAND_EDGES
        target = v20.V20_FAST_BAND_TARGET_FS
        gains = v20.V20_FAST_FIXED_GAINS
        posteq = v20.V20_FAST_POSTEQ_TABLE
    else:
        raise ValueError("unknown V21 profile: %r" % (profile,))
    return v19.stretch_signal_v19_components(
        data, fs, target_frames, verbose=verbose, edges=edges,
        workers=int(workers), band_target_fs=target,
        fixed_gains=gains, posteq_table=posteq,
        downsample_core=True, shared_zone_acc=True)


def process_wav(input_path, output_path, ratio=1.2, pitch_semitones=0.0,
                verbose=True, output_format="flac", profile="veryslow"):
    profile = normalize_profile(profile)
    orig = v18.stretch_signal_v18_components

    def _stretch(data, fs, target_frames, verbose=False):
        return stretch_signal_v21_components(
            data, fs, target_frames, verbose=verbose, profile=profile)

    v18.stretch_signal_v18_components = _stretch
    try:
        return v18.process_wav(
            input_path, output_path, ratio=ratio,
            pitch_semitones=pitch_semitones, verbose=verbose,
            output_format=output_format, stream_output=True)
    finally:
        v18.stretch_signal_v18_components = orig


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="V21：V20核心（veryslow 87带/fast 44带）+ 共享大区累加 + 流式输出")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--ratio", type=float, default=1.2)
    ap.add_argument("--pitch", type=float, default=0.0)
    ap.add_argument("--output-format", choices=("flac", "opus", "aac"), default="flac")
    ap.add_argument("--profile", type=normalize_profile,
                    choices=("veryslow", "fast"), default="veryslow")
    a = ap.parse_args(argv)
    process_wav(a.input, a.output, ratio=a.ratio, pitch_semitones=a.pitch,
                output_format=a.output_format, profile=a.profile)


if __name__ == "__main__":
    main()
