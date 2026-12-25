#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""界面输出格式转码：FLAC母版 → Opus(.opus) / AAC(.m4a)。

用已安装的 PyAV（libopus、原生aac编码器）。只做容器/编码转换，不改时长/音高算法。
输入始终是当前V17后端生成的无损FLAC PCM24母版。

编码参数（用户2026-12-25指定）：
- Opus：complexity=9，220kbps VBR；仅输入采样率<88200Hz可选，输出统一48kHz并加
  24bit级别TPDF轻微dither。Opus标准/本机libopus不支持44.1k/88.2k+直出；
- AAC：纯质量VBR(q=3，global_quality+AV_CODEC_FLAG_QSCALE，不是按比特率ABR)，
  平均码率随内容变化，不保证256kbps；保持FLAC最终采样率。
"""
from __future__ import annotations

import argparse
import json
import os
import time
from fractions import Fraction
from pathlib import Path


OPUS_INPUT_SAMPLE_RATE_LIMIT = 88200
OPUS_OUTPUT_RATE = 48000
OPUS_BITRATE_BPS = 220000
OPUS_COMPLEXITY = 9
OPUS_VBR = "on"
OPUS_DITHER_BITS = 24
OPUS_DITHER_SEED = 0x4F505553  # "OPUS"；每次转码从头开始，结果可复现
AAC_VBR_QUALITY = 3            # 原生AAC纯质量VBR档；本机FFmpeg q2约199k/q3约277k
AAC_ESTIMATE_BITRATE_BPS = 320000  # 只用于磁盘预检的保守量级，不是编码目标

OUTPUT_FORMAT_SPECS = {
    "flac": {"label": "FLAC 无损（PCM24）", "suffix": ".flac", "bitrate": None,
             "estimate_bitrate": None, "tag": "", "mode": "lossless"},
    "opus": {"label": "Opus 220k VBR · c9", "suffix": ".opus", "bitrate": OPUS_BITRATE_BPS,
             "estimate_bitrate": OPUS_BITRATE_BPS, "tag": "_opus220k_vbr",
             "mode": "vbr", "complexity": OPUS_COMPLEXITY,
             "input_rate_limit": OPUS_INPUT_SAMPLE_RATE_LIMIT},
    "aac": {"label": "AAC 质量VBR · q3", "suffix": ".m4a", "bitrate": None,
            "estimate_bitrate": AAC_ESTIMATE_BITRATE_BPS, "tag": "_aac_q3vbr",
            "mode": "quality_vbr", "quality": AAC_VBR_QUALITY},
}


def opus_input_rate_allowed(input_sample_rate) -> bool:
    """Opus选项只允许输入采样率<88200Hz；FLAC上采后的结果仍<88200。"""
    try:
        return 0 < int(input_sample_rate) < OPUS_INPUT_SAMPLE_RATE_LIMIT
    except Exception:
        return False


def tpdf_dither_frame(av, frame, rng):
    """对libopus前的flt帧加24bit级TPDF dither：两路均匀噪声之和，±1 LSB峰值。

    rng为numpy.random.Generator。生成新AudioFrame并保留PTS/time_base。
    噪声RMS约0.408 LSB@24bit（相对满幅约-137.8dBFS），属于极轻微dither。
    """
    import numpy as np
    arr = frame.to_ndarray()
    lsb = 1.0 / float(1 << (OPUS_DITHER_BITS - 1))
    noise = (rng.random(arr.shape, dtype=np.float32) -
             rng.random(arr.shape, dtype=np.float32)) * np.float32(lsb)
    data = np.ascontiguousarray(arr + noise, dtype=np.float32)
    nf = av.AudioFrame.from_ndarray(data, format=frame.format.name,
                                    layout=frame.layout.name)
    nf.pts = frame.pts
    nf.time_base = frame.time_base
    nf.sample_rate = frame.sample_rate
    return nf


class PCMStreamEncoder:
    """后端最终PCM直接编码成Opus/AAC（不落整首FLAC母版）。

    用法：
        with PCMStreamEncoder(dst, "opus", sample_rate, channels) as enc:
            enc.write(np_array_float64_或_float32_shape_nch)
        info = enc.info

    编码参数与transcode_file完全一致；输入按块喂入，AudioResampler跨块保留状态，
    最后flush补齐/尾帧。先写.part，finish()成功后才原子改名到dst。
    """

    def __init__(self, dst, format_id: str, sample_rate: int, channels: int):
        if format_id not in ("opus", "aac"):
            raise ValueError("direct encoder format_id必须是opus或aac")
        self._av = __import__("av")
        self._np = __import__("numpy")
        av = self._av
        self.dst = Path(dst)
        self.format_id = format_id
        self.src_rate = int(sample_rate)
        self.channels = int(channels)
        if self.channels == 1:
            self.layout = "mono"
        elif self.channels == 2:
            self.layout = "stereo"
        else:
            raise ValueError("直接编码只支持单声道/双声道")
        self.dst.parent.mkdir(parents=True, exist_ok=True)
        self.tmp = self.dst.with_name(self.dst.name + ".part")
        if self.tmp.exists():
            self.tmp.unlink()
        self._t0 = time.perf_counter()
        self._out = None
        self._finished = False
        self._aborted = False
        self._in_pts = 0
        self._encoded_frames = 0
        self._encoded_samples = 0
        if format_id == "opus":
            if not opus_input_rate_allowed(self.src_rate):
                raise ValueError("Opus只允许输入采样率<88200Hz；当前%dHz，不可选Opus" % self.src_rate)
            self.container_format = "opus"
            self.codec = "libopus"
            self.out_rate = OPUS_OUTPUT_RATE
            self.out_fmt = "flt"
            self.bit_rate = OPUS_BITRATE_BPS
            self.dither = True
        else:
            self.container_format = "ipod"
            self.codec = "aac"
            self.out_rate = self.src_rate
            self.out_fmt = "fltp"
            self.bit_rate = None
            self.dither = False
        self._out = av.open(str(self.tmp), "w", format=self.container_format)
        self._stream = self._out.add_stream(self.codec, rate=self.out_rate, layout=self.layout)
        cc = self._stream.codec_context
        if format_id == "opus":
            cc.bit_rate = OPUS_BITRATE_BPS
            cc.compression_level = OPUS_COMPLEXITY
            cc.options = {"vbr": OPUS_VBR}
        else:
            cc.global_quality = AAC_VBR_QUALITY
            cc.flags = int(cc.flags) | 2
            cc.options = {}
        # FLAC最终采样率的浮点PCM在这里转编码器需要的flt/fltp；Opus另做48k转换。
        self._resampler = av.AudioResampler(format=self.out_fmt, rate=self.out_rate,
                                            layout=self.layout)
        if self.dither:
            self._rng = self._np.random.Generator(self._np.random.PCG64(OPUS_DITHER_SEED))
        else:
            self._rng = None
        self.info = None

    def write(self, samples):
        """写shape=(frames, channels)的float PCM块；支持float64/float32。"""
        if self._out is None or self._finished or self._aborted:
            raise RuntimeError("PCMStreamEncoder已关闭")
        arr = self._np.asarray(samples, dtype=self._np.float64)
        if arr.ndim == 1:
            arr = arr[:, None]
        if arr.ndim != 2 or int(arr.shape[1]) != self.channels:
            raise ValueError("PCM块形状与声道数不符: %r vs %d" % (arr.shape, self.channels))
        # 与长文件最终写块同量级上限；小块也直接接受。
        pos = 0
        n_all = int(len(arr))
        while pos < n_all:
            n = min(262144, n_all - pos)
            block = self._np.ascontiguousarray(arr[pos:pos + n].T, dtype=self._np.float64)
            frame = self._av.AudioFrame.from_ndarray(block, format="dblp", layout=self.layout)
            frame.sample_rate = self.src_rate
            frame.time_base = Fraction(1, self.src_rate)
            frame.pts = self._in_pts
            self._in_pts += n
            for f in self._resampler.resample(frame):
                self._encode(f)
            pos += n

    def _encode(self, frame):
        if self.dither:
            frame = tpdf_dither_frame(self._av, frame, self._rng)
        self._encoded_frames += 1
        self._encoded_samples += int(frame.samples)
        for packet in self._stream.encode(frame):
            self._out.mux(packet)

    def finish(self):
        if self._finished:
            return self.info
        if self._aborted or self._out is None:
            raise RuntimeError("PCMStreamEncoder已abort")
        for f in self._resampler.resample(None):
            self._encode(f)
        for packet in self._stream.encode(None):
            self._out.mux(packet)
        self._out.close()
        self._out = None
        os.replace(self.tmp, self.dst)
        self._finished = True
        info = {
            "format": self.format_id,
            "codec": self.codec,
            "bitrate_requested": self.bit_rate,
            "vbr_mode": (OPUS_VBR if self.format_id == "opus" else "pure_quality"),
            "output_file": str(self.dst),
            "output_bytes": int(self.dst.stat().st_size),
            "wall_seconds": round(time.perf_counter() - self._t0, 3),
            "encoded_samples": int(self._encoded_samples),
            "encoded_frames": int(self._encoded_frames),
            "input_rate": int(self.src_rate),
            "out_rate": int(self.out_rate),
            "direct_from_pcm": True,
        }
        if self.format_id == "opus":
            info.update({"complexity": OPUS_COMPLEXITY, "codec_rate_policy": "VBR",
                         "dither": "TPDF +/-1 LSB, 24-bit; seed 0x%X" % OPUS_DITHER_SEED})
        else:
            info.update({"global_quality": AAC_VBR_QUALITY, "bitrate_target": None,
                         "codec_rate_policy": "pure quality VBR (QSCALE); average varies with content"})
        self.info = info
        return info

    def abort(self):
        if self._aborted or self._finished:
            return
        self._aborted = True
        try:
            if self._out is not None:
                self._out.close()
        except Exception:
            pass
        self._out = None
        try:
            self.tmp.unlink(missing_ok=True)
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if not self._finished:
            self.abort()
        return False


def transcode_file(src, dst, format_id: str) -> dict:
    """把FLAC/PCM母版转成Opus或AAC；先写.part，成功后原子替换。

    - Opus：libopus，complexity9，220kbps VBR(on)，48k，编码前24bit TPDF dither；
      要求FLAC母版采样率<88200Hz，否则报错。
    - AAC：原生aac，纯质量VBR(q=3)，保持FLAC母版采样率；不设bit_rate/ABR。
    返回实际输出字节/编码器参数。失败时删掉.part，原母版不动。
    """
    if format_id not in ("opus", "aac"):
        raise ValueError("lossy format_id必须是opus或aac")
    import av
    src = Path(src)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    if tmp.exists():
        tmp.unlink()
    t0 = time.perf_counter()
    inp = None
    out = None
    ok = False
    try:
        inp = av.open(str(src), "r")
        if not inp.streams.audio:
            raise RuntimeError("母版没有音频流")
        ist = inp.streams.audio[0]
        c = ist.codec_context
        src_rate = int(c.sample_rate)
        src_fmt = str(c.format.name)
        layout = c.layout.name
        if format_id == "opus":
            if not opus_input_rate_allowed(src_rate):
                raise ValueError("Opus只允许输入采样率<88200Hz；母版为%dHz，不可选Opus" % src_rate)
            container_format = "opus"      # Ogg/Opus
            codec = "libopus"
            out_rate = OPUS_OUTPUT_RATE
            out_fmt = "flt"
            bitrate = OPUS_BITRATE_BPS
            dither = True
        else:
            container_format = "ipod"      # MP4/M4A
            codec = "aac"
            out_rate = src_rate
            out_fmt = "fltp"
            bitrate = None
            dither = False
        out = av.open(str(tmp), "w", format=container_format)
        stream = out.add_stream(codec, rate=out_rate, layout=layout)
        cc = stream.codec_context
        if format_id == "opus":
            # libopus私有选项：显式VBR=on；complexity是AVCodecContext的编码档。
            cc.bit_rate = int(bitrate)
            cc.compression_level = OPUS_COMPLEXITY
            cc.options = {"vbr": OPUS_VBR}
        else:
            # 原生AAC纯质量VBR：必须同时设global_quality和AV_CODEC_FLAG_QSCALE(2)；
            # 不设bit_rate，否则会变成码率控制(CBR/ABR)模式。质量q随内容变码率。
            cc.global_quality = AAC_VBR_QUALITY
            cc.flags = int(cc.flags) | 2
            cc.options = {}
        need_resample = (out_rate != src_rate or out_fmt != src_fmt)
        resampler = (av.AudioResampler(format=out_fmt, rate=out_rate, layout=layout)
                     if (need_resample or format_id == "opus") else None)
        if dither:
            import numpy as np
            rng = np.random.Generator(np.random.PCG64(OPUS_DITHER_SEED))
            frame_iter = (frame for frame in inp.decode(audio=0))
            n_in_frames = 0
            n_out_samples = 0
            for frame in frame_iter:
                # Opus总是显式走flt/48k resampler，随后在编码前加轻微TPDF dither。
                for f in resampler.resample(frame):
                    f = tpdf_dither_frame(av, f, rng)
                    n_in_frames += 1
                    n_out_samples += int(f.samples)
                    for packet in stream.encode(f):
                        out.mux(packet)
            for f in resampler.resample(None):
                f = tpdf_dither_frame(av, f, rng)
                n_in_frames += 1
                n_out_samples += int(f.samples)
                for packet in stream.encode(f):
                    out.mux(packet)
        else:
            n_in_frames = 0
            n_out_samples = 0
            for frame in inp.decode(audio=0):
                got = resampler.resample(frame) if resampler is not None else [frame]
                for f in got:
                    n_in_frames += 1
                    n_out_samples += int(f.samples)
                    # 保留resampler给出的PTS：AAC/M4A靠它生成正确的编辑表/prime处理。
                    for packet in stream.encode(f):
                        out.mux(packet)
            if resampler is not None:
                for f in resampler.resample(None):
                    n_in_frames += 1
                    n_out_samples += int(f.samples)
                    for packet in stream.encode(f):
                        out.mux(packet)
        for packet in stream.encode(None):
            out.mux(packet)
        out.close()
        out = None
        inp.close()
        inp = None
        os.replace(tmp, dst)
        ok = True
    finally:
        try:
            if out is not None:
                out.close()
        except Exception:
            pass
        try:
            if inp is not None:
                inp.close()
        except Exception:
            pass
        if not ok:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
    info = {
        "format": format_id,
        "codec": codec,
        "bitrate_requested": (OPUS_BITRATE_BPS if format_id == "opus" else None),
        "vbr_mode": (OPUS_VBR if format_id == "opus" else "pure_quality"),
        "output_file": str(dst),
        "output_bytes": int(dst.stat().st_size),
        "wall_seconds": round(time.perf_counter() - t0, 3),
        "encoded_samples": int(n_out_samples),
        "encoded_frames": int(n_in_frames),
        "input_rate": int(src_rate),
        "out_rate": int(out_rate),
    }
    if format_id == "opus":
        info.update({"complexity": OPUS_COMPLEXITY, "codec_rate_policy": "VBR",
                     "dither": "TPDF +/-1 LSB, 24-bit; seed 0x%X" % OPUS_DITHER_SEED})
    else:
        info.update({"global_quality": AAC_VBR_QUALITY, "bitrate_target": None,
                     "codec_rate_policy": "pure quality VBR (QSCALE); average varies with content"})
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description="FLAC母版转Opus220k VBR c9或AAC纯质量VBR")
    ap.add_argument("source")
    ap.add_argument("destination")
    ap.add_argument("--format", choices=("opus", "aac"), required=True)
    a = ap.parse_args(argv)
    print(json.dumps(transcode_file(a.source, a.destination, a.format),
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
