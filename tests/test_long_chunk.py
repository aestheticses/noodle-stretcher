"""长音频分块内存控制：小块强制的端到端回归（不依赖真实长文件）。"""
from __future__ import annotations

import os
import tempfile
import unittest

import numpy as np
import soundfile as sf

from noodle_stretcher.core import v1, v18, v20, v21


class LongChunkTest(unittest.TestCase):
    def test_chunk_plan_budget(self):
        L, O = v18._v18_chunk_plan(44100, 1.2, 0)
        self.assertEqual((L, O), (1764000, 8820))
        # 大倍率/升调时自动缩短输入块，避免工作帧超预算
        for ratio, pitch in ((4.0, 0.0), (1.0, 12.0), (1.0, -12.0)):
            L, O = v18._v18_chunk_plan(48000, ratio, pitch)
            s = 2.0 ** (pitch / 12.0)
            self.assertLessEqual(L * max(1.0, ratio, ratio * s),
                                 v18.V18_CHUNK_WORK_FRAMES + 2)
            self.assertGreaterEqual(O, 1)
            self.assertLessEqual(O, L)

    def test_low_loudness_cut_near_nominal_and_overlap_02s(self):
        fs = 8000
        n = fs * 3
        t = np.arange(n) / fs
        x = 0.3 * np.sin(2 * np.pi * 220.0 * t)
        # 在 1.4 s 附近做一段窄的极低响度窗，剪口应落在这里，而不是恰好 1.0 s。
        dip = np.exp(-0.5 * ((t - 1.4) / 0.02) ** 2)
        x = (x * (1.0 - 0.999 * dip)).astype(np.float32)
        data = np.stack([x, 0.7 * x], axis=1)
        old = (v18.V18_CHUNK_SECONDS, v18.V18_CHUNK_OVERLAP_SECONDS,
               v18.V18_CHUNK_SEARCH_SECONDS)
        v18.V18_CHUNK_SECONDS = 1.0
        v18.V18_CHUNK_OVERLAP_SECONDS = 0.2
        v18.V18_CHUNK_SEARCH_SECONDS = 0.5
        try:
            spans, recs, L, O = v18._v18_chunk_spans(data, fs, 1.0, 0.0)
        finally:
            (v18.V18_CHUNK_SECONDS, v18.V18_CHUNK_OVERLAP_SECONDS,
             v18.V18_CHUNK_SEARCH_SECONDS) = old
        self.assertEqual(O, 1600)
        self.assertTrue(recs)
        self.assertLess(abs(recs[0]["cut_s"] - 1.4), 0.05)
        self.assertEqual(recs[0]["zero_cross"], True)
        # 每一刀两侧共享 O 帧，输出覆盖 [0,N]，不是均匀起点。
        self.assertEqual(spans[0][0], 0)
        self.assertEqual(spans[-1][1], n)
        for a, b in zip(spans, spans[1:]):
            self.assertEqual(a[1] - b[0], O)

    def test_forced_small_chunks_exact_frames(self):
        fs = 16000
        n = fs  # 1s
        t = np.arange(n) / fs
        x = np.stack([0.2 * np.sin(2 * np.pi * 440 * t),
                      0.2 * np.sin(2 * np.pi * 440 * t + 0.4)], axis=1)
        old_l, old_o = v18.V18_CHUNK_SECONDS, v18.V18_CHUNK_OVERLAP_SECONDS
        v18.V18_CHUNK_SECONDS = 0.25
        v18.V18_CHUNK_OVERLAP_SECONDS = 0.05
        try:
            with tempfile.TemporaryDirectory() as td:
                inp = os.path.join(td, "in.wav")
                out = os.path.join(td, "out.flac")
                sf.write(inp, x, fs, subtype="PCM_24")
                info = v20.process_wav(inp, out, ratio=1.2,
                                       pitch_semitones=0, verbose=False,
                                       profile="fast")
                y, fs2 = sf.read(out, always_2d=True)
                self.assertTrue(info.get("long_file_chunked"))
                self.assertGreaterEqual(info.get("chunk_count", 0), 2)
                self.assertEqual(fs2, fs)
                self.assertEqual(y.shape, (int(round(1.2 * n)), 2))
                self.assertTrue(np.isfinite(y).all())
                self.assertGreater(float(np.sqrt(np.mean(y * y))), 0.01)
        finally:
            v18.V18_CHUNK_SECONDS, v18.V18_CHUNK_OVERLAP_SECONDS = old_l, old_o

    def test_v21_shared_acc_streaming_output(self):
        fs = 16000
        n = fs
        t = np.arange(n) / fs
        x = np.stack([0.2 * np.sin(2 * np.pi * 440 * t),
                      0.2 * np.sin(2 * np.pi * 440 * t + 0.4)], axis=1)
        old_l, old_o = v18.V18_CHUNK_SECONDS, v18.V18_CHUNK_OVERLAP_SECONDS
        v18.V18_CHUNK_SECONDS = 0.25
        v18.V18_CHUNK_OVERLAP_SECONDS = 0.05
        try:
            with tempfile.TemporaryDirectory() as td:
                inp = os.path.join(td, "in.wav")
                out = os.path.join(td, "out.flac")
                sf.write(inp, x, fs, subtype="PCM_24")
                info = v21.process_wav(inp, out, ratio=1.2, pitch_semitones=0,
                                       verbose=False, profile="fast")
                y, fs2 = sf.read(out, always_2d=True)
                self.assertTrue(info.get("long_file_chunked"))
                self.assertTrue(info.get("streaming_output"))
                self.assertEqual(info.get("device"), "cpu_v21_shared_acc_stream")
                self.assertEqual(fs2, fs)
                self.assertEqual(y.shape, (int(round(1.2 * n)), 2))
                self.assertTrue(np.isfinite(y).all())
                self.assertGreater(float(np.sqrt(np.mean(y * y))), 0.01)
        finally:
            v18.V18_CHUNK_SECONDS, v18.V18_CHUNK_OVERLAP_SECONDS = old_l, old_o

    def test_v1_uses_streaming_output_without_changing_samples(self):
        fs = 16000
        n = fs
        t = np.arange(n) / fs
        x = np.stack([0.2 * np.sin(2 * np.pi * 440 * t),
                      0.2 * np.sin(2 * np.pi * 440 * t + 0.4)], axis=1)
        old_l, old_o = v18.V18_CHUNK_SECONDS, v18.V18_CHUNK_OVERLAP_SECONDS
        v18.V18_CHUNK_SECONDS = 0.25
        v18.V18_CHUNK_OVERLAP_SECONDS = 0.05
        try:
            with tempfile.TemporaryDirectory() as td:
                inp = os.path.join(td, "in.wav")
                out_ref = os.path.join(td, "ref.flac")
                out_new = os.path.join(td, "new.flac")
                sf.write(inp, x, fs, subtype="PCM_24")
                with v1._v1_core("fast", fs=fs):
                    ref = v20.process_wav(
                        inp, out_ref, ratio=1.2, pitch_semitones=0,
                        verbose=False, profile="fast",
                        shared_zone_acc=True, stream_output=False)
                info = v1.process_wav(
                    inp, out_new, ratio=1.2, pitch_semitones=0,
                    verbose=False, profile="fast")
                y_ref, sr_ref = sf.read(out_ref, dtype="float64", always_2d=True)
                y_new, sr_new = sf.read(out_new, dtype="float64", always_2d=True)
                self.assertTrue(info.get("long_file_chunked"))
                self.assertTrue(info.get("streaming_output"))
                self.assertEqual(info.get("device"), "cpu_v1")
                self.assertEqual(sr_ref, sr_new)
                self.assertEqual(y_ref.shape, y_new.shape)
                # FP32 实验：同一算法在 shared_zone_acc 下 float32 加法顺序
                # 不固定，重复运行最多差几个 PCM24 LSB（观测 max 1.19e-7）。
                self.assertLessEqual(float(np.max(np.abs(y_ref - y_new))), 1e-6)
                self.assertTrue(np.allclose(y_ref, y_new, rtol=1e-5, atol=3e-6))
                self.assertEqual(ref.get("chunk_count"), info.get("chunk_count"))
        finally:
            v18.V18_CHUNK_SECONDS, v18.V18_CHUNK_OVERLAP_SECONDS = old_l, old_o


if __name__ == "__main__":
    unittest.main()
