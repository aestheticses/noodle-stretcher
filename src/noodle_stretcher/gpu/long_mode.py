#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""实验室长文件模式：低响度零交叉分段 -> CPU/GPU原标准逐段 -> 短重叠交叉淡化。

这是“粗粒度分段执行器”原型：每段内仍调用完整标准，所以单段显存/内存与段长
同阶，不随整首1小时增长；播放时长靠BOUNDED段序列控制。段边界来自
noodle_stretcher.core.long_cuts.plan_long_cuts；重叠区间以剪口为中心，等功率(sin/cos)交叉淡化。

范围/已知边界：
  - 当前仅支持44.1/48k等无需条件升采样的输入（fs<44100且pitch>0的长文件会拒绝）；
  - 每段由现有process_wav_lab完整处理后回读float64，再拼接/全局峰值归一/F写作；
    段间全局RMS/相位与“整首一次标准”不是逐样点等价；这仅是长文件流式接入原型。
"""
from __future__ import annotations

import json
import math
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import zstandard as zstd

from . import gpu2pipe as lab
from ..core.long_cuts import plan_long_cuts


def _read_frames(path, start, end):
    with sf.SoundFile(str(path)) as f:
        f.seek(int(start))
        a = f.read(int(end - start), dtype="float64", always_2d=True)
        return a, int(f.samplerate), int(f.channels)


_RAW_MAGIC = b"STF32S1\n"
_RAW_HEADER = struct.Struct("<8sIIQ")   # magic, chunk_frames, channels, total_frames


class _F32ShuffleZstdWriter:
    """float32 raw的无损流式写：分块byte-shuffle -> zstd level1。

    每块的8个字节位置（2声道×float32）分开排列后送zstd；逆变换由Reader完成。
    只用固定8MiB缓冲，不把整条raw留在内存。
    """

    def __init__(self, path, channels, chunk_frames=1 << 20, level=1):
        self.path = Path(path)
        self.channels = int(channels)
        self.chunk_frames = int(chunk_frames)
        self._file = open(self.path, "wb")
        self._file.write(_RAW_HEADER.pack(_RAW_MAGIC, self.chunk_frames,
                                          self.channels, 0))
        self._zw = zstd.ZstdCompressor(level=int(level)).stream_writer(
            self._file, closefd=False)
        self._buf = np.empty((self.chunk_frames, self.channels), dtype="<f4")
        self._fill = 0
        self.total_frames = 0
        self._closed = False

    def _flush(self):
        if self._fill <= 0:
            return
        u8 = self._buf[:self._fill].view(np.uint8).reshape(
            self._fill, self.channels * 4)
        planes = np.ascontiguousarray(u8.T)
        self._zw.write(planes.tobytes(order="C"))
        self._fill = 0

    def write(self, arr):
        a = np.ascontiguousarray(arr, dtype="<f4")
        if a.ndim != 2 or int(a.shape[1]) != self.channels:
            raise ValueError("raw writer形状不符")
        pos = 0
        n = int(len(a))
        while pos < n:
            take = min(self.chunk_frames - self._fill, n - pos)
            self._buf[self._fill:self._fill + take] = a[pos:pos + take]
            self._fill += take
            pos += take
            if self._fill == self.chunk_frames:
                self._flush()
        self.total_frames += n

    def close(self):
        if self._closed:
            return
        self._flush()
        self._zw.close()
        self._file.seek(0)
        self._file.write(_RAW_HEADER.pack(_RAW_MAGIC, self.chunk_frames,
                                          self.channels, int(self.total_frames)))
        self._file.flush()
        self._file.close()
        self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class _F32ShuffleZstdReader:
    """_F32ShuffleZstdWriter的逆过程；按原始帧顺序返回float32数组。"""

    def __init__(self, path):
        self.path = Path(path)
        self._file = open(self.path, "rb")
        got = self._file.read(_RAW_HEADER.size)
        if len(got) != _RAW_HEADER.size:
            raise RuntimeError("raw压缩文件头不完整")
        magic, chunk_frames, channels, total_frames = _RAW_HEADER.unpack(got)
        if magic != _RAW_MAGIC:
            raise RuntimeError("raw压缩文件头magic不符")
        self.chunk_frames = int(chunk_frames)
        self.channels = int(channels)
        self.total_frames = int(total_frames)
        self._remaining = self.total_frames
        self._reader = zstd.ZstdDecompressor().stream_reader(self._file, closefd=False)
        self._current = None
        self._pos = 0

    def _fill(self):
        if self._remaining <= 0:
            self._current = None
            self._pos = 0
            return False
        nf = min(self.chunk_frames, self._remaining)
        nbytes = nf * self.channels * 4
        data = bytearray(nbytes)
        got = 0
        while got < nbytes:
            piece = self._reader.read(nbytes - got)
            if not piece:
                raise EOFError("raw压缩流提前结束")
            data[got:got + len(piece)] = piece
            got += len(piece)
        planes = np.frombuffer(data, dtype=np.uint8).reshape(
            self.channels * 4, nf)
        # planes.T形状(nf,planes)按帧连续；其每帧8B又能原样看作2个float32。
        self._current = np.ascontiguousarray(planes.T).view("<f4").reshape(
            nf, self.channels)
        self._pos = 0
        self._remaining -= nf
        return True

    def read_frames(self, n):
        out = np.empty((int(n), self.channels), dtype="<f4")
        filled = 0
        while filled < n:
            if self._current is None or self._pos >= len(self._current):
                if not self._fill():
                    break
            take = min(n - filled, len(self._current) - self._pos)
            out[filled:filled + take] = self._current[self._pos:self._pos + take]
            filled += take
            self._pos += take
        return out[:filled]

    def close(self):
        try:
            self._reader.close()
        except Exception:
            pass
        try:
            self._file.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def _process_wav_segmented_impl(input_path, output_path, ratio=1.2, pitch_semitones=0.0,
                           tile_seconds=lab.TILE_SECONDS, workdir=None, keep_work=False,
                           verbose=True, io_mode="direct", decomp_mode="gpu2pipe",
                           tile_workers=None, cpu_affinity=None, vram_stack_bands=None,
                           cut_plan=None, keep_segments=False, gpu_reset="process",
                           _run_tmp=None, output_format="flac"):
    """按低响度零交叉剪口分段执行；每段调用相同decomp_mode的现有标准。

    返回输出信息dict（含segmented_mode、cuts、每段耗时/输出帧数）。
    """
    t_all = time.perf_counter()
    if gpu_reset not in ("process", "cache", "none"):
        raise ValueError("gpu_reset必须是process、cache或none")
    if output_format not in ("flac", "opus", "aac"):
        raise ValueError("output_format必须是flac、opus或aac")
    info = sf.info(str(input_path))
    N = int(info.frames); fs = int(info.samplerate); nch = int(info.channels)
    if nch not in (1, 2):
        raise ValueError("长文件模式只支持1/2声道")
    if fs < 44100 and float(pitch_semitones) > 0:
        raise ValueError("长文件分段模式暂不支持fs<44100且升调的条件上采样路径")
    # 供直接调用本函数时也先验证最终目标目录可写（经process_wav_lab进来已先测过一次）。
    write_probe = lab._preflight_output_write(output_path, fs, nch)
    if verbose:
        print("[long] write smoke OK: dir=%s bytes=%d" %
              (write_probe["dir"], write_probe["probe_bytes"]), file=sys.stderr, flush=True)
    if cut_plan is None:
        cut_plan = plan_long_cuts(str(input_path))
    cuts = [int(c["zero_cross_sample"]) for c in cut_plan.get("cuts", []) if c.get("zero_cross_ok", False)]
    cuts = [c for c in cuts if 0 < c < N]
    if not cuts:
        # 没有可切点：退化为原标准整首（仍回调long_mode="full"避免auto递归）。
        if verbose:
            print("[long] no cut points; fallback whole standard", file=sys.stderr, flush=True)
        return lab.process_wav_lab(input_path, output_path, ratio=ratio,
                                   pitch_semitones=pitch_semitones, tile_seconds=tile_seconds,
                                   workdir=workdir, keep_work=keep_work, verbose=verbose,
                                   io_mode=io_mode, decomp_mode=decomp_mode,
                                   tile_workers=tile_workers, cpu_affinity=cpu_affinity,
                                   vram_stack_bands=vram_stack_bands, long_mode="full",
                                   output_format=output_format)
    # 每段两侧的上下文重叠：用规划器中记录的20ms（xfade_samples）总长度，取半窗。
    xfs = [int(c.get("xfade_samples", 0)) for c in cut_plan["cuts"] if c.get("zero_cross_ok", False)]
    xf = int(xfs[0]) if xfs else max(2, int(round(0.020 * fs)))
    half = xf // 2
    bounds = [0] + cuts + [N]
    S = len(bounds) - 1
    # 每段：首段右扩half；中间段两侧各扩half；末段左扩half。
    seg_ranges = []
    for i in range(S):
        a = max(0, bounds[i] - (half if i > 0 else 0))
        b = min(N, bounds[i + 1] + (half if i + 1 < S else 0))
        seg_ranges.append((a, b))

    # 全局计划：用于指定最终目标帧数（不依赖段内独立四舍五入）。
    plan = lab.v17.plan_controls(N, fs, ratio, pitch_semitones)
    target_frames = int(plan.frames_out)
    if _run_tmp is None:
        raise RuntimeError("internal error: temp directory not prepared")
    run_tmp = Path(_run_tmp)
    run_tmp.mkdir(parents=True, exist_ok=True)
    seg_infos = []
    use_process = (decomp_mode == "gpu2pipe" and gpu_reset == "process"
                   and not isinstance(cpu_affinity, dict))
    if decomp_mode == "gpu2pipe" and gpu_reset == "process" and not use_process:
        if verbose:
            print("[long] cpu_affinity是dict，子进程接口只支持统一亲和串；本文件改用cache模式",
                  file=sys.stderr, flush=True)
    child_work = run_tmp / "gpu_child_work"
    for i, ((a, b), xs) in enumerate(zip(seg_ranges, [xf] * S)):
        # 各段重叠总长取相邻规划值的最小者；本实现默认同一种20ms。
        buf, _, _ = _read_frames(input_path, a, b)
        sin = run_tmp / ("seg%02d_in.wav" % i)
        sout = run_tmp / ("seg%02d_out.flac" % i)
        sf.write(str(sin), buf, fs, format="WAV", subtype="DOUBLE")
        if verbose:
            print("[long] seg %d/%d input [%d,%d) %.3fs -> %s" %
                  (i + 1, S, a, b, (b - a) / fs, decomp_mode), file=sys.stderr, flush=True)
        t0 = time.perf_counter()
        if use_process:
            # 每段一个全新Python进程：结束即退出，CUDA context/cuFFT/cuBLAS/
            # allocator和gain LRU全部由驱动回收；下一段重新import torch并初始化CUDA。
            child_work.mkdir(parents=True, exist_ok=True)
            if getattr(sys, "frozen", False):
                # 冻结exe没有可直接执行的lab源码脚本：同exe走--backend-lab子命令。
                cmd = [sys.executable, "--backend-lab", str(sin), str(sout),
                       "--ratio", repr(float(ratio)), "--pitch", repr(float(pitch_semitones)),
                       "--tile-seconds", repr(float(tile_seconds)),
                       "--io-mode", str(io_mode), "--decomp-mode", "gpu2pipe",
                       "--long-mode", "full", "--workdir", str(child_work)]
            else:
                # 源码运行时也用模块入口，避免直接执行.py时相对导入失效。
                cmd = [sys.executable, "-B", "-m", "noodle_stretcher.gpu.gpu2pipe",
                       str(sin), str(sout),
                       "--ratio", repr(float(ratio)), "--pitch", repr(float(pitch_semitones)),
                       "--tile-seconds", repr(float(tile_seconds)),
                       "--io-mode", str(io_mode), "--decomp-mode", "gpu2pipe",
                       "--long-mode", "full", "--workdir", str(child_work)]
            if tile_workers is not None:
                cmd += ["--tile-workers", str(int(tile_workers))]
            if vram_stack_bands is not None:
                cmd += ["--vram-stack-bands", str(int(vram_stack_bands))]
            if cpu_affinity is not None:
                aff = cpu_affinity if isinstance(cpu_affinity, str) else ",".join(str(x) for x in cpu_affinity)
                cmd += ["--cpu-affinity", aff]
            if keep_work:
                cmd += ["--keep-work"]
            if verbose:
                print("[long] seg %d/%d spawn fresh GPU subprocess (new CUDA context)" % (i + 1, S),
                      file=sys.stderr, flush=True)
            if verbose:
                proc = subprocess.run(cmd)
                child_out = ""
            else:
                proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                child_out = proc.stdout or ""
            if proc.returncode != 0:
                raise RuntimeError("GPU分段子进程失败 seg=%d returncode=%d\n%s" %
                                   (i + 1, proc.returncode, child_out[-4000:]))
            inf = {"segment_child_process": True, "returncode": proc.returncode}
        else:
            inf = lab.process_wav_lab(str(sin), str(sout), ratio=ratio,
                                      pitch_semitones=pitch_semitones, tile_seconds=tile_seconds,
                                      workdir=workdir, keep_work=keep_work, verbose=verbose,
                                      io_mode=io_mode, decomp_mode=decomp_mode,
                                      tile_workers=tile_workers, cpu_affinity=cpu_affinity,
                                      vram_stack_bands=vram_stack_bands, long_mode="full")
        sout_info = sf.info(str(sout))
        if int(sout_info.samplerate) != fs or int(sout_info.channels) != nch:
            raise RuntimeError("segment output format mismatch")
        seg_infos.append({"index": i + 1, "input_start": a, "input_end": b,
                          "output_frames": int(sout_info.frames),
                          "wall_seconds": round(time.perf_counter() - t0, 4),
                          "merge_seconds": None,
                          "exec": ("subprocess_fresh" if use_process else "in_process")})
        # 只有同进程cache模式才需要清空闲块；process模式子进程已经退出，无需也无法在
        # 父进程调用torch.cuda（父进程保持CUDA未初始化）。注意empty_cache不等于清LRU。
        if decomp_mode == "gpu2pipe" and not use_process and gpu_reset == "cache":
            import gc
            import torch
            gc.collect()
            torch.cuda.empty_cache()
        # 释放输入缓冲；每段原始音频不跨段保留。
        buf = None
        if keep_segments:
            (run_tmp / ("seg%02d_meta.json" % i)).write_text(
                json.dumps(seg_infos[-1] + {"input_flac": inf}, ensure_ascii=False), encoding="utf-8")
    # 用实际输出与输入比例估计每侧重叠输出帧数。
    def m_for(i):
        ylen = seg_infos[i]["output_frames"]; ilen = seg_ranges[i][1] - seg_ranges[i][0]
        return int(round(ylen * xf / float(ilen)))

    boundary_m = []
    for i in range(S - 1):
        ml = m_for(i); mr = m_for(i + 1)
        m = max(2, min(ml, mr, seg_infos[i]["output_frames"] - 1,
                       seg_infos[i + 1]["output_frames"] - 1))
        boundary_m.append(m)
        seg_infos[i + 1]["merge_seconds"] = round(m / float(fs), 6)
    # ---- 磁盘流式拼接：不把全曲或逐次concatenate的新数组留在RAM ----
    # 每段输出已在run_tmp的FLAC里。重新按段读取（一次只持有一段float64），
    # 边做等功率交叉淡化边写float32；分块byte-shuffle后zstd level1无损压缩。
    # 之后流式解码回float32，转float64做全局归一并分块编码最终FLAC PCM24。
    raw_path = run_tmp / "assembled_f32.raw.zst"
    pre_peak = 0.0
    total_frames = 0
    with _F32ShuffleZstdWriter(raw_path, nch) as raw_writer:
        def emit(a):
            # 内层函数只更新下面的可变状态字典，避免nonlocal在不同Python版本上的歧义。
            arr = np.asarray(a, dtype="<f8")
            if len(arr) == 0:
                return
            if not arr.flags.c_contiguous:
                arr = np.ascontiguousarray(arr)
            pk = float(np.max(np.abs(arr)))
            if pk > _state["pre_peak"]:
                _state["pre_peak"] = pk
            raw_writer.write(arr.astype("<f4", copy=False))
            _state["total_frames"] += int(len(arr))
        _state = {"pre_peak": 0.0, "total_frames": 0}
        for i in range(S):
            y, ofs = sf.read(str(run_tmp / ("seg%02d_out.flac" % i)),
                             dtype="float64", always_2d=True)
            if ofs != fs or int(y.shape[1]) != nch or len(y) != seg_infos[i]["output_frames"]:
                raise RuntimeError("segment reread mismatch at %d" % i)
            if S == 1:
                emit(y)
            elif i == 0:
                mr = boundary_m[0]
                emit(y[:-mr])
                carry = y[-mr:].copy()
            elif i < S - 1:
                ml = boundary_m[i - 1]; mr = boundary_m[i]
                t = (np.arange(ml, dtype=np.float64) + 0.5) / float(ml)
                win = 0.5 * math.pi * t
                w_out = np.cos(win)[:, None]; w_in = np.sin(win)[:, None]
                emit(carry * w_out + y[:ml] * w_in)
                emit(y[ml:len(y) - mr])
                carry = y[-mr:].copy()
            else:
                ml = boundary_m[-1]
                t = (np.arange(ml, dtype=np.float64) + 0.5) / float(ml)
                win = 0.5 * math.pi * t
                w_out = np.cos(win)[:, None]; w_in = np.sin(win)[:, None]
                emit(carry * w_out + y[:ml] * w_in)
                emit(y[ml:])
            del y
        raw_uncompressed_bytes = int(raw_writer.total_frames * nch * 4)
    pre_peak = float(_state["pre_peak"])
    total_frames = int(_state["total_frames"])
    raw_bytes = raw_path.stat().st_size if raw_path.exists() else 0
    # 目标总帧数：优先严格对齐 plan.frames_out；差几个样本是逐段独立规划舍入。
    before_fix = total_frames
    diff = before_fix - target_frames
    norm_gain = 1.0 if pre_peak <= 1.0 else 1.0 / pre_peak
    # 第二遍：固定块大小从zstd+byte-shuffle流解码float32，转float64做可选全局
    # 峰值归一，再写最终输出：FLAC PCM24，或直接喂Opus/AAC编码器（不落整首FLAC母版）。
    # 不建整首数组，也不建整段解压缓冲；长文件内部seg*.flac仍保留（内部中转）。
    # 不足目标帧数时在尾部补0；多于目标只写前target_frames帧（等价于旧版裁尾）。
    ENCODE_CHUNK_FRAMES = 262144
    direct_encode_info = None
    if output_format == "flac":
        sink = sf.SoundFile(str(output_path), "w", samplerate=fs, channels=nch,
                           format="FLAC", subtype="PCM_24")
    else:
        from ..export.audio import PCMStreamEncoder
        sink = PCMStreamEncoder(output_path, output_format, fs, nch)
    sink_ok = False
    try:
        with _F32ShuffleZstdReader(raw_path) as rawr:
            left = int(target_frames)
            while left > 0:
                n = min(ENCODE_CHUNK_FRAMES, left)
                a32 = rawr.read_frames(n)
                got = int(len(a32))
                if got <= 0:
                    break
                a = np.asarray(a32[:got], dtype="<f8")
                if norm_gain != 1.0:
                    a = a * norm_gain
                sink.write(a)
                left -= got
            if left > 0:
                zeros = np.zeros((ENCODE_CHUNK_FRAMES, nch), dtype="<f8")
                while left > 0:
                    n = min(ENCODE_CHUNK_FRAMES, left)
                    sink.write(zeros[:n])
                    left -= n
        if output_format == "flac":
            sink.close()
        else:
            direct_encode_info = sink.finish()
        sink_ok = True
    finally:
        if not sink_ok:
            try:
                sink.abort() if output_format != "flac" else sink.close()
            except Exception:
                pass
    try:
        raw_path.unlink()
    except OSError:
        pass
    wall = time.perf_counter() - t_all
    if verbose and output_format != "flac":
        print("[long] final encoded format=%s direct_from_pcm=True bytes=%d frames=%d" %
              (output_format, int(Path(output_path).stat().st_size), int(target_frames)),
              file=sys.stderr, flush=True)
    info_out = {"segmented_mode": True, "decomp_mode": decomp_mode, "segments": S,
                "cuts": cuts, "segment_info": seg_infos, "input_frames": N,
                "frames": int(target_frames), "output_frames_before_fix": int(before_fix),
                "length_fix_samples": int(diff), "input_fs": fs, "working_fs": fs,
                "channels": nch, "band_layout": lab.v17.BAND_LAYOUT_NAME,
                "device": ("gpu2pipe" if decomp_mode == "gpu2pipe" else "cpu_lab"),
                "merge_method": "equal_power_sin_cos", "merge_input_overlap_samples": xf,
                "segment_exec": ("subprocess_fresh_per_segment" if use_process
                                 else (("in_process_cache" if gpu_reset == "cache" else "in_process_none")
                                       if decomp_mode == "gpu2pipe" else "in_process_cpu")),
                "gpu_reset_requested": gpu_reset,
                "parent_torch_imported_at_end": ("torch" in sys.modules),
                "normalize_gain_after_merge": norm_gain, "pre_normalize_peak": pre_peak,
                "output_format": output_format, "direct_encode": direct_encode_info,
                "assembly_mode": ("streaming_disk_float32_shuffle_zstd1_then_direct_%s" % output_format
                                  if output_format != "flac" else
                                  "streaming_disk_float32_shuffle_zstd1_then_block_encode"),
                "assembly_scratch_bytes": int(raw_bytes),
                "assembly_uncompressed_float32_bytes": int(raw_uncompressed_bytes),
                "assembly_raw_codec": "float32_le_interleaved + byte_shuffle_chunk + zstd_level1",
                "assembly_raw_chunk_frames": 1 << 20,
                "wall_seconds": round(wall, 3), "temp_dir": str(run_tmp),
                "ratio": float(ratio), "pitch_semitones": float(pitch_semitones)}
    (run_tmp / "long_mode_info.json").write_text(json.dumps(info_out, ensure_ascii=False, indent=2), encoding="utf-8")
    if verbose:
        print("[long] done segments=%d frames=%d length_fix=%d wall=%.3fs temp=%s" %
              (S, int(target_frames), diff, wall, run_tmp), file=sys.stderr, flush=True)
    return info_out


def process_wav_segmented(input_path, output_path, ratio=1.2, pitch_semitones=0.0,
                           tile_seconds=lab.TILE_SECONDS, workdir=None, keep_work=False,
                           verbose=True, io_mode="direct", decomp_mode="gpu2pipe",
                           tile_workers=None, cpu_affinity=None, vram_stack_bands=None,
                           cut_plan=None, keep_segments=False, gpu_reset="process",
                           output_format="flac"):
    """外层分段入口。

    默认在工作输出文件所在文件夹创建本次run专用的 `longrun_*` 临时目录
    （输出文件夹不足以放下临时文件时由调用方/后续界面预检处理）。
    `workdir` 只作为显式调试覆盖；`keep_work`/`keep_segments`只用于保留现场。
    默认无论成功或失败，离开本函数前都清理本次创建的临时目录；保留现场
    必须显式传keep标志。
    """
    out_path = Path(output_path).resolve()
    tmp_parent = Path(workdir).resolve() if workdir is not None else out_path.parent
    tmp_parent.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    run_tmp = Path(tempfile.mkdtemp(prefix="longrun_" + stamp + "_", dir=str(tmp_parent)))
    try:
        return _process_wav_segmented_impl(
            input_path, output_path, ratio=ratio, pitch_semitones=pitch_semitones,
            tile_seconds=tile_seconds, workdir=workdir, keep_work=keep_work,
            verbose=verbose, io_mode=io_mode, decomp_mode=decomp_mode,
            tile_workers=tile_workers, cpu_affinity=cpu_affinity,
            vram_stack_bands=vram_stack_bands, cut_plan=cut_plan,
            keep_segments=keep_segments, gpu_reset=gpu_reset, _run_tmp=run_tmp,
            output_format=output_format)
    finally:
        if not keep_segments and not keep_work:
            shutil.rmtree(str(run_tmp), ignore_errors=True)
