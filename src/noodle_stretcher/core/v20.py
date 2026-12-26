"""V20：新双倍密度频带（半音中点边界）+ V19重建版累计误差/共享立体声核心。

频带设计（A4=440，十二平均律）：
- 极低频支路：0–B1（B1=A0/A#0中点=28.3058Hz），线性插值，不设更低边界；
- 活动带1：[B1,B3]=28.3058–35.656Hz（合并原来的前两个2半音带）；
- 活动带2～27：26个2半音带，35.656–718.923Hz；
- 活动带28～86：59个1半音带，718.923–21714.33Hz；
- 活动带87：[21714.33Hz,+inf)，最上面一带不设上限。
合计1条极低频支路 + 87个活动带 = 88个总频带（H46 merged为45总/44活动）。
所有有限边界均为 MIDI n+0.5（相邻标准音的几何中点）。
分频过渡带沿用V19的0.02×相邻较窄带宽（下限4df）。
"""
from __future__ import annotations

import argparse
import os

import numpy as np

from . import v18, v19


def _midi_to_hz(m):
    return 440.0 * 2.0 ** ((float(m) - 69.0) / 12.0)


def _make_band_edges():
    # 原半音中点网格：B1=21.5；B2..B29 每2半音到77.5；B30..B88 每1半音到136.5。
    # 合并最下面两个活动带 => 删去B2=23.5。
    finite_midi = (
        [21.5]
        + list(np.arange(25.5, 77.5 + 0.1, 2.0))
        + list(np.arange(78.5, 136.5 + 0.1, 1.0))
    )
    return [0.0] + [_midi_to_hz(m) for m in finite_midi] + [float("inf")]


V20_BAND_EDGES = _make_band_edges()
V20_WORKERS = int(os.environ.get("V20_WORKERS", "8"))


def stretch_signal_v20_components(data, fs, target_frames, verbose=False,
                                  workers=None):
    if workers is None:
        workers = V20_WORKERS
    return v19.stretch_signal_v19_components(
        data, fs, target_frames, verbose=verbose, edges=V20_BAND_EDGES,
        workers=int(workers))


def process_wav(input_path, output_path, ratio=1.038, pitch_semitones=0.0,
                verbose=True, output_format="flac"):
    orig = v18.stretch_signal_v18_components
    v18.stretch_signal_v18_components = stretch_signal_v20_components
    try:
        return v18.process_wav(input_path, output_path, ratio=ratio,
                               pitch_semitones=pitch_semitones, verbose=verbose,
                               output_format=output_format)
    finally:
        v18.stretch_signal_v18_components = orig


def main(argv=None):
    ap = argparse.ArgumentParser(description="V20：半音中点双倍密度频带 + 累计误差周期核心")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--ratio", type=float, default=1.2)
    ap.add_argument("--pitch", type=float, default=0.0)
    ap.add_argument("--output-format", choices=("flac", "opus", "aac"), default="flac")
    a = ap.parse_args(argv)
    process_wav(a.input, a.output, ratio=a.ratio, pitch_semitones=a.pitch,
                output_format=a.output_format)


if __name__ == "__main__":
    main()
