"""V20：V19重建版累计误差/共享立体声核心；三种质量档位。

profile="veryslow"（默认，旧名 standard / meticulous）：87活动带、半音中点边界、
最快6区核心降采样、最终多倍率后EQ（按实际核心倍率 T/N 选表/插值）与联动过渡带；
profile="fast"（低质量更快）：44活动带H46 merged表、同六区/抽帧/大区累计；
profile="ultrafast"（最快，仅 V2-frac 使用）：32活动带U32表、七区（含2/3×fs）、
准入0.24、全链FP16存储；由 v2_frac 的 _frac_core 驱动，固定逐带增益改为动态校准。
veryslow/fast 各有自己的固定逐带增益；veryslow 使用最终多倍率后EQ表
posteq5_tables_final.npz（按实际核心倍率选择），fast 与 ultrafast 仍使用各自原有的
单倍率后EQ校准表；最终多倍率表只按 veryslow 核心标定，不代表 fast/ultrafast 的校准结果。

频带设计（A4=440，十二平均律）：
- 极低频支路：0–B1（B1=A0/A#0中点=28.3058Hz），线性插值，不设更低边界；
- 活动带1：[B1,B3]=28.3058–35.656Hz（合并原来的前两个2半音带）；
- 活动带2～27：26个2半音带，35.656–718.923Hz；
- 活动带28～86：59个1半音带，718.923–21714.33Hz；
- 活动带87：[21714.33Hz,+inf)，最上面一带不设上限。
合计1条极低频支路 + 87个活动带 = 88个总频带（H46 merged为45总/44活动）。
所有有限边界均为 MIDI n+0.5（相邻标准音的几何中点）。
分频过渡带沿用V19的宽度函数：基准0.02×相邻较窄带宽（下限4df），
拉伸时由V19按target_frames/N联动加宽（1.25x为0.03、2x为0.08，
之后继续平滑趋近约0.084，均以相邻较窄带宽为基准），压缩和原速保持0.02。
"""
from __future__ import annotations

import argparse
import json
import math
import os

import numpy as np

from . import v17, v18, v19
from .profiles import normalize_profile
from ..gpu import gpu2pipe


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
V20_FAST_WORKERS = int(os.environ.get("V20_FAST_WORKERS", "8"))
V20_FAST_CLEANUP_ORDER = int(os.environ.get("V2_FRAC_FAST_CLEANUP_ORDER", "4"))
V20_ULTRA_WORKERS = int(os.environ.get("V20_ULTRA_WORKERS", "8"))
V20_ULTRA_CLEANUP_ORDER = 4

# 静态校准表：4个校准信号(test.wav、最终测试.wav、testau.wav、固定种子白噪声)
# 在R1.038/pitch+1下测得的逐带增益(log平均)和中位响应反算的后EQ。
_CAL_PATH = os.path.join(os.path.dirname(__file__), "v20_calibration.npz")
with np.load(_CAL_PATH) as _cal:
    V20_FIXED_GAINS = _cal["band_gain"].astype(np.float64).copy()
    V20_POSTEQ_FREQ = _cal["posteq_freq"].astype(np.float64).copy()
    V20_POSTEQ_GAIN_DB = _cal["posteq_gain_db"].astype(np.float64).copy()
V20_POSTEQ_TABLE = np.column_stack(
    [V20_POSTEQ_FREQ, V20_POSTEQ_GAIN_DB])

# ---- veryslow 最终多倍率后EQ（2027-01-01 用户采纳；1.25x 行 dB 增益×0.5）----
# 该表由 44.1 kHz、veryslow 默认核心的多倍率白噪声标定得到；频率轴 0–22050 Hz。
# V20_POSTEQ_TABLE 是旧单倍率校准，保留给旧实验/兼容调用；生产 veryslow 路径
# 改为按每次核心调用的实际倍率 T/N 从下表选行/插值。
V20_POSTEQ_FINAL_PATH = os.path.join(
    os.path.dirname(__file__), "posteq5_tables_final.npz")
V20_POSTEQ_FINAL_SHA256 = (
    "3cb3ea29bb22db24857c577ce9f4de000822fb2d2baa53b324cc56e81da92117")
V20_POSTEQ_FINAL_SELECTION_RULE = (
    "r<=0.5: 0.5 row; 0.5<r<=0.8: log2 interpolation 0.5/0.8; "
    "0.8<r<1.0: log2 interpolation 0.8/1.0(zero); r==1.0: zero row; "
    "1.0<r<=1.038: 1.038 row; 1.038<r<2.0: log2 interpolation among "
    "1.038/1.1/1.25/2.0; r>=2.0: 2.0 row")
with np.load(V20_POSTEQ_FINAL_PATH, allow_pickle=False) as _final:
    V20_POSTEQ_FINAL_FREQ = _final["freq_hz"].astype(np.float64).copy()
    V20_POSTEQ_FINAL_RATIOS = _final["ratios"].astype(np.float64).copy()
    V20_POSTEQ_FINAL_GAINS_DB = _final["gains_db"].astype(np.float64).copy()
    V20_POSTEQ_FINAL_NOTES = json.loads(str(_final["notes"].item()))

if V20_POSTEQ_FINAL_FREQ.shape != (32769,):
    raise RuntimeError("final postEQ frequency axis has unexpected shape")
if not np.array_equal(
        V20_POSTEQ_FINAL_RATIOS,
        np.asarray([0.5, 0.8, 1.0, 1.038, 1.1, 1.25, 2.0])):
    raise RuntimeError("final postEQ ratio axis mismatch")
if V20_POSTEQ_FINAL_GAINS_DB.shape != (7, 32769):
    raise RuntimeError("final postEQ gains have unexpected shape")
if not np.all(np.isfinite(V20_POSTEQ_FINAL_GAINS_DB)):
    raise RuntimeError("final postEQ gains contain non-finite values")
if not np.all(V20_POSTEQ_FINAL_GAINS_DB[2] == 0.0):
    raise RuntimeError("final postEQ unity row must be exactly zero dB")
V20_POSTEQ_FINAL_ROW = {
    float(r): i for i, r in enumerate(V20_POSTEQ_FINAL_RATIOS.tolist())
}


def v20_posteq_table_for_ratio(core_ratio):
    """按实际核心倍率 T/N 返回 veryslow 的最终后EQ表（freq, gain_db）。

    1x 完全旁路，零表只用于 r==1.0 本身；1x 以上立即进入分带核心，
    1<r<=1.038 直接取 1.038 表以跨过这一物理不连续点。0.5x 以下和
    2x 以上夹取端点表；区间内以 log2(r) 为权重线性插值 dB 增益。
    表本身已经包含用户采纳的 1.25x 行减半，调用方不得再次缩放。
    """
    r = float(core_ratio)
    if not math.isfinite(r) or r <= 0.0:
        raise ValueError("core_ratio must be a finite positive number")

    def gain(anchor):
        return V20_POSTEQ_FINAL_GAINS_DB[V20_POSTEQ_FINAL_ROW[anchor]]

    def interp(r0, r1):
        w = math.log2(r / r0) / math.log2(r1 / r0)
        return (1.0 - w) * gain(r0) + w * gain(r1)

    if r <= 0.5:
        g = gain(0.5)
    elif r < 1.0:
        if r <= 0.8:
            g = interp(0.5, 0.8)
        else:
            g = interp(0.8, 1.0)
    elif r == 1.0:
        g = np.zeros_like(V20_POSTEQ_FINAL_FREQ)
    elif r <= 1.038:
        g = gain(1.038)
    elif r < 2.0:
        for r0, r1 in ((1.038, 1.1), (1.1, 1.25), (1.25, 2.0)):
            if r0 <= r <= r1:
                g = interp(r0, r1)
                break
        else:
            raise AssertionError("final postEQ interpolation range not matched")
    else:
        g = gain(2.0)
    return np.column_stack(
        [V20_POSTEQ_FINAL_FREQ, np.asarray(g, dtype=np.float64)]).astype(
            np.float64, copy=False)


def _make_band_target_fs(edges):
    """四大区（只用于核心后的cleanup线性阶段；核心仍在原fs）：
    <=2418.16Hz → 6000；2418.16..4836.32Hz → 12000；
    4836.32..10247.80Hz → 24000；>10247.80Hz → 原fs不降采样。
    上界约为目标采样率的0.4倍（留有余量），取最近V20半音边界。
    """
    cuts = (float(edges[49]), float(edges[61]), float(edges[74]))
    rates = []
    for k in range(1, len(edges) - 1):
        hi = float(edges[k + 1])
        if hi <= cuts[0]:
            rates.append(6000)
        elif hi <= cuts[1]:
            rates.append(12000)
        elif hi <= cuts[2]:
            rates.append(24000)
        else:
            rates.append(48000)
    return np.asarray(rates, dtype=np.int32)


V20_BAND_TARGET_FS = _make_band_target_fs(V20_BAND_EDGES)


def _make_core_band_target_fs(edges):
    """实验最快6区（大区1～6从低频到高频）：目标采样率
    [8000,9600,12000,16000,24000,48000]，全部是48000的整数分之一。

    每个低rate区准入上界≈0.22×目标采样率（取不超上界的最近V20边界）：
      大区1 ≤1709.90→8000；大区2 ≤2033.42→9600；
      大区3 ≤2561.95→12000；大区4 ≤3419.79→16000；
      大区5 ≤5123.90→24000；大区6 其余→48000不降。
    """
    cuts = (float(edges[43]), float(edges[46]), float(edges[50]),
            float(edges[55]), float(edges[62]))
    rates = (8000, 9600, 12000, 16000, 24000)
    out = []
    for k in range(1, len(edges) - 1):
        hi = float(edges[k + 1])
        rate = 48000
        for j, cut in enumerate(cuts):
            if hi <= cut:
                rate = rates[j]
                break
        out.append(rate)
    return np.asarray(out, dtype=np.int32)


V20_CORE_BAND_TARGET_FS = _make_core_band_target_fs(V20_BAND_EDGES)
V20_CORE_DOWN = os.environ.get("V20_CORE_DOWN", "1") == "1"

# ---- V20-Fast：44活动带的H46 merged表（低质量/更快档） ----
V20_FAST_BAND_EDGES = list(gpu2pipe._fixed_band_edges())


def _make_fast_band_target_fs(edges):
    """Fast版六区：与标准版相同采样率梯度[8000..48000]，按0.22×rate准入。"""
    rates = (8000, 9600, 12000, 16000, 24000)
    out = []
    for k in range(1, len(edges) - 1):
        hi = float(edges[k + 1])
        cand = [r for r in rates if hi <= 0.22 * r]
        out.append(min(cand) if cand else 48000)
    return np.asarray(out, dtype=np.int32)


V20_FAST_BAND_TARGET_FS = _make_fast_band_target_fs(V20_FAST_BAND_EDGES)
_FAST_CAL_PATH = os.path.join(os.path.dirname(__file__), "v20_fast_calibration.npz")
with np.load(_FAST_CAL_PATH) as _fcal:
    V20_FAST_FIXED_GAINS = _fcal["band_gain"].astype(np.float64).copy()
    _ff = _fcal["posteq_freq"].astype(np.float64).copy()
    _fg = _fcal["posteq_gain_db"].astype(np.float64).copy()
V20_FAST_POSTEQ_TABLE = np.column_stack([_ff, _fg])

# ---- V2-frac ultrafast：32 活动带 + 7 大区（新增 2/3 fs）+ 0.24 准入 ----
def _make_ultra_band_edges():
    """U32 边表：<5120Hz 密度0.40；>=5120Hz 密度0.45；去掉24k Nyquist 边界接 inf。

    48 kHz 与 44.1 kHz 下都是 32 条非空活动带（顶带 20480Hz–inf）。
    """
    low = v17.band_edges(48000.0, density_scale=0.40)
    high = v17.band_edges(48000.0, density_scale=0.45)
    i = next((k for k, x in enumerate(low) if abs(x - v17.H46_SPLIT_HZ) < 1e-7), None)
    j = next((k for k, x in enumerate(high) if abs(x - v17.H46_SPLIT_HZ) < 1e-7), None)
    if i is None or j is None:
        raise RuntimeError("U32 band table split frequency mismatch")
    merged = low[:i + 1] + high[j + 1:]
    # merged 末尾是 24k Nyquist；丢掉它接 inf，得到 32 条非空活动带。
    return [0.0] + [float(x) for x in merged[1:-1]] + [float("inf")]


V20_ULTRA_BAND_EDGES = _make_ultra_band_edges()
V20_ULTRA_RATE_NUMERATORS = (8000, 9600, 12000, 16000, 24000, 32000, 48000)


def _make_ultra_band_target_fs(edges=None, admission_ratio=0.24, fs=48000):
    if edges is None:
        edges = V20_ULTRA_BAND_EDGES
    scale = float(fs) / 48000.0
    rates = tuple(int(round(r * scale)) for r in V20_ULTRA_RATE_NUMERATORS)
    out = []
    for k in range(1, len(edges) - 1):
        hi = float(edges[k + 1])
        rate = rates[-1]
        for cand in rates[:-1]:
            if hi <= float(admission_ratio) * cand:
                rate = cand
                break
        out.append(rate)
    return np.asarray(out, dtype=np.int32)


V20_ULTRA_BAND_TARGET_FS = _make_ultra_band_target_fs()


def stretch_signal_v20_components(data, fs, target_frames, verbose=False,
                                  workers=None, profile="veryslow",
                                  shared_zone_acc=False, cleanup_fn=None):
    profile = normalize_profile(profile)
    if workers is None:
        if profile == "fast":
            workers = V20_FAST_WORKERS
        elif profile == "ultrafast":
            workers = V20_ULTRA_WORKERS
        else:
            workers = V20_WORKERS
    if profile == "ultrafast":
        return v19.stretch_signal_v19_components(
            data, fs, target_frames, verbose=verbose,
            edges=V20_ULTRA_BAND_EDGES,
            workers=int(workers), band_target_fs=V20_ULTRA_BAND_TARGET_FS,
            fixed_gains=None, posteq_table=V20_FAST_POSTEQ_TABLE,
            downsample_core=True, shared_zone_acc=bool(shared_zone_acc),
            cleanup_order=int(V20_ULTRA_CLEANUP_ORDER), fp16_chain=True)
    if profile == "fast":
        return v19.stretch_signal_v19_components(
            data, fs, target_frames, verbose=verbose,
            edges=V20_FAST_BAND_EDGES,
            workers=int(workers), band_target_fs=V20_FAST_BAND_TARGET_FS,
            fixed_gains=V20_FAST_FIXED_GAINS,
            posteq_table=V20_FAST_POSTEQ_TABLE,
            downsample_core=True, shared_zone_acc=bool(shared_zone_acc),
            cleanup_order=int(V20_FAST_CLEANUP_ORDER))
    if profile != "veryslow":
        raise ValueError("unknown V20 profile: %r" % (profile,))
    core_ratio = float(target_frames) / float(data.shape[0])
    posteq_table = v20_posteq_table_for_ratio(core_ratio)
    if V20_CORE_DOWN:
        # 默认：核心/cleanup都用最快6区（0.22×采样率准入、抽帧+大区累计）。
        # 固定逐带增益已按这条路径重新标定；后EQ按本次实际核心倍率选最终表。
        kw = dict(
            verbose=verbose, edges=V20_BAND_EDGES,
            workers=int(workers), band_target_fs=V20_CORE_BAND_TARGET_FS,
            fixed_gains=V20_FIXED_GAINS, posteq_table=posteq_table,
            downsample_core=True, shared_zone_acc=bool(shared_zone_acc))
        if cleanup_fn is not None:
            kw["cleanup_fn"] = cleanup_fn
        return v19.stretch_signal_v19_components(data, fs, target_frames, **kw)
    kw = dict(
        verbose=verbose, edges=V20_BAND_EDGES,
        workers=int(workers), band_target_fs=V20_BAND_TARGET_FS,
        fixed_gains=None, posteq_table=posteq_table,
        shared_zone_acc=bool(shared_zone_acc))
    if cleanup_fn is not None:
        kw["cleanup_fn"] = cleanup_fn
    return v19.stretch_signal_v19_components(data, fs, target_frames, **kw)


def process_wav(input_path, output_path, ratio=1.038, pitch_semitones=0.0,
                verbose=True, output_format="flac", profile="veryslow",
                shared_zone_acc=False, stream_output=False, cleanup_fn=None):
    profile = normalize_profile(profile)
    orig = v18.stretch_signal_v18_components

    def _stretch_for_profile(data, fs, target_frames, verbose=False):
        kw = dict(verbose=verbose, profile=profile,
                  shared_zone_acc=bool(shared_zone_acc))
        if cleanup_fn is not None:
            kw["cleanup_fn"] = cleanup_fn
        return stretch_signal_v20_components(data, fs, target_frames, **kw)

    v18.stretch_signal_v18_components = _stretch_for_profile
    try:
        dtype_kw = ({"decode_dtype": "float16", "fp16_chain": True}
                    if profile == "ultrafast" else {})
        info = v18.process_wav(
            input_path, output_path, ratio=ratio,
            pitch_semitones=pitch_semitones, verbose=verbose,
            output_format=output_format,
            stream_output=bool(stream_output), **dtype_kw)
        info = dict(info)
        if profile == "veryslow":
            info["posteq_table"] = "posteq5_tables_final.npz"
            info["posteq_table_sha256"] = V20_POSTEQ_FINAL_SHA256
            info["posteq_selection"] = V20_POSTEQ_FINAL_SELECTION_RULE
        else:
            info["posteq_table"] = "v20_fast_calibration.npz"
            info["posteq_selection"] = "legacy single-ratio table for this profile"
        return info
    finally:
        v18.stretch_signal_v18_components = orig


def main(argv=None):
    ap = argparse.ArgumentParser(description="V20：半音中点双倍密度频带 + 累计误差周期核心")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--ratio", type=float, default=1.2)
    ap.add_argument("--pitch", type=float, default=0.0)
    ap.add_argument("--output-format", choices=("flac", "opus", "aac"), default="flac")
    ap.add_argument("--profile", type=normalize_profile,
                    choices=("veryslow", "fast"), default="veryslow",
                    help="veryslow=87带高质量默认（旧名 standard / meticulous 仍兼容）；"
                         "fast=44带H46低频带表，更快、质量稍低")
    a = ap.parse_args(argv)
    process_wav(a.input, a.output, ratio=a.ratio, pitch_semitones=a.pitch,
                output_format=a.output_format, profile=a.profile)


if __name__ == "__main__":
    main()
