"""FP16 hybrid 烟测（perf/fp16-hybrid）。

精度边界按用户安排：
- 输入、FFT/分频掩膜、低频支路为 float32（FFT 是 complex64）；
- irfft 出来的每个活动频带立即转 float16；之后的大区降采样、
  V2-frac 事件/分数延迟插值、cleanup 都以 float16 存储/返回；
- 频带累加器 acc 和最终 high/postEQ/文件写出回到 float32；
- 相位表 float16，q 源坐标 float32，事件计划/零交叉/周期 float64。
"""
from __future__ import annotations

import os
import tempfile
import unittest

import numpy as np
import soundfile as sf

from noodle_stretcher.core import v17, v18, v19, v20, v2_frac as vf


class FP16SmokeTest(unittest.TestCase):
    def test_shared_weight_channels_grid_and_nongrid_q(self):
        """L/R 共用权重（tp==0 单表快路径 + 一般相位回退）与单声道逐位一致。"""
        n = 2000
        t = np.arange(n, dtype=np.float64)
        xl = (0.2 * np.sin(2 * np.pi * t / 13.5 + 0.3)).astype(np.float16)
        xr = (0.12 * np.sin(2 * np.pi * t / 13.5 + 0.9)
              + 0.03 * np.sin(2 * np.pi * t / 7.3)).astype(np.float16)
        # 第一组完全在 1/16 网格上（tp==0 快路径）；第二组故意用非网格 q
        # （至少一个 tp!=0，走原相位表线性混合回退）。
        for q in (np.arange(500, dtype=np.float32) / np.float32(16.0),
                  np.arange(500, dtype=np.float32) * np.float32(0.37)
                  + np.float32(0.123)):
            pair = vf._interpolate_fractional_channels([xl, xr], q)
            self.assertEqual(pair[0].dtype, np.float16)
            self.assertEqual(pair[1].dtype, np.float16)
            self.assertTrue(np.array_equal(
                pair[0], vf.interpolate_fractional(xl, q)))
            self.assertTrue(np.array_equal(
                pair[1], vf.interpolate_fractional(xr, q)))

    def test_phase_table_interp_and_joint_fp16(self):
        n = 2000
        t = np.arange(n, dtype=np.float64)
        x = 0.2 * np.sin(2 * np.pi * t / 13.5 + 0.3)
        tab = vf._phase_table(vf.V2_FRAC_TAPS, vf.V2_FRAC_PHASES,
                              vf.V2_FRAC_KAISER_BETA)
        self.assertEqual(tab.dtype, np.float16)
        y = vf.interpolate_fractional(
            x, np.arange(500, dtype=np.float64) + 0.25)
        self.assertEqual(y.dtype, np.float16)
        ref = 0.2 * np.sin(2 * np.pi * (np.arange(500) + 0.25) / 13.5 + 0.3)
        self.assertLess(float(np.max(np.abs(y.astype(np.float64) - ref))), 2e-3)
        yi = vf.interpolate_fractional(x, np.arange(n, dtype=np.float64))
        self.assertEqual(yi.dtype, np.float16)
        self.assertLess(float(np.max(np.abs(yi.astype(np.float64) - x))), 2e-4)

        T = 2400
        plan = vf.plan_events_frac_v2(x, T)
        self.assertEqual(plan["kind"], "insert")
        q, _ = vf._build_mapping(plan, fade_enabled=True)
        self.assertEqual(q.dtype, np.float32)  # 源坐标 f32；不是音频样本
        pd = vf.plan_events_frac_v2(x, int(round(0.8 * n)))
        self.assertEqual(pd["kind"], "delete")
        qd, _ = vf._build_mapping(pd, fade_enabled=True)
        self.assertEqual(qd.dtype, np.float32)

        xx = np.stack([x, -x], axis=1).astype(np.float64)
        for ratio in (1.2, 0.8):
            T = int(round(ratio * n))
            j = vf.stretch_band_v2_frac_joint(xx, 8000, T, 300, 700)
            self.assertEqual(j.dtype, np.float16)
            self.assertEqual(j.shape, (T, 2))
            self.assertTrue(np.isfinite(j).all())
            # R=-L → outR==-outL：同一 q、同一 f32 权重、f32 累加后回 f16。
            self.assertTrue(np.array_equal(j[:, 1], -j[:, 0]))
            jm = vf.stretch_band_v2_frac_joint(x[:, None], 8000, T, 300, 700)
            self.assertEqual(jm.dtype, np.float16)
            self.assertEqual(jm.shape, (T, 1))

    def test_meticulous_components_stage_dtypes(self):
        fs = 48000
        n = 4800
        t = np.arange(n, dtype=np.float64) / fs
        L = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1)
        R = (0.15 * np.sin(2 * np.pi * 440.0 * t + 0.6)
             + 0.05 * np.sin(2 * np.pi * 330.0 * t))
        x = np.stack([L, R], axis=1)
        T = int(round(1.2 * n))
        seen = {}

        def rec(key, fn, out_is_tuple=False):
            def wrap(*a, **k):
                arr = a[0] if a else k.get("x")
                seen.setdefault(key + "_in", set()).add(
                    str(np.asarray(arr).dtype))
                out = fn(*a, **k)
                dt = out[0].dtype if out_is_tuple else out.dtype
                seen.setdefault(key + "_out", set()).add(str(dt))
                return out
            return wrap

        origs = {}

        def patch(obj, name, fn):
            origs[(obj, name)] = getattr(obj, name)
            setattr(obj, name, fn)

        try:
            patch(vf, "stretch_band_v2_frac_joint",
                  rec("joint", vf.stretch_band_v2_frac_joint))
            patch(v17, "_highpass_mask",
                  rec("mask", v17._highpass_mask))
            patch(v17, "_resample_linear",
                  rec("linear", v17._resample_linear))
            patch(v18, "_fft_cleanup_cpu_cached",
                  rec("cleanup", v18._fft_cleanup_cpu_cached,
                      out_is_tuple=True))
            patch(v18, "_v18_resample_bandlimited_cached",
                  rec("resample", v18._v18_resample_bandlimited_cached))
            patch(v19, "_apply_posteq_table",
                  rec("posteq", v19._apply_posteq_table))
            st = {}
            hi, lo = vf.stretch_signal_v2_frac_components(
                x, fs, T, verbose=False, workers=2, profile="meticulous",
                stats_out=st)
        finally:
            for (obj, name), orig in origs.items():
                setattr(obj, name, orig)
        self.assertEqual(hi.dtype, np.float32)
        self.assertEqual(lo.dtype, np.float32)
        self.assertEqual(hi.shape, (T, 2))
        self.assertTrue(np.isfinite(hi).all() and np.isfinite(lo).all())
        self.assertGreater(st["bands_frac_insert"], 0)
        # 音频存储/读写环节：f16。
        self.assertEqual(seen["joint_in"], {"float16"})
        self.assertEqual(seen["joint_out"], {"float16"})
        self.assertEqual(seen["linear_in"], {"float32"})
        self.assertEqual(seen["linear_out"], {"float32"})
        self.assertEqual(seen["cleanup_in"], {"float16"})
        self.assertEqual(seen["cleanup_out"], {"float16"})
        # resample：f16 频带下采样时 f16→f16；大区 f32 累加器升采样时 f32→f32。
        self.assertTrue(seen["resample_in"] <= {"float16", "float32"})
        self.assertEqual(seen["resample_in"], seen["resample_out"])
        self.assertNotIn("float64", seen["resample_in"])
        # mask/后EQ 在 f32 上计算（freqs f32；acc f32）。
        self.assertEqual(seen["mask_in"], {"float32"})
        self.assertEqual(seen["mask_out"], {"float32"})
        self.assertEqual(seen["posteq_in"], {"float32"})
        self.assertEqual(seen["posteq_out"], {"float32"})

    def test_process_wav_float16_metadata_and_v20_input(self):
        fs = 48000
        n = 4800
        t = np.arange(n, dtype=np.float64) / fs
        L = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1)
        R = 0.15 * np.sin(2 * np.pi * 440.0 * t + 0.6)
        x = np.stack([L, R], axis=1)
        T = int(round(1.2 * n))
        seen = {}
        orig = v20.stretch_signal_v20_components

        def wrap(data, fs_, tf, verbose=False, workers=None,
                 profile="meticulous", shared_zone_acc=False):
            seen["in"] = str(np.asarray(data).dtype)
            hi, lo = orig(data, fs_, tf, verbose=verbose, workers=workers,
                          profile=profile, shared_zone_acc=shared_zone_acc)
            seen["hi"] = str(hi.dtype)
            seen["lo"] = str(lo.dtype)
            return hi, lo

        v20.stretch_signal_v20_components = wrap
        try:
            with tempfile.TemporaryDirectory() as td:
                inp = os.path.join(td, "in.wav")
                out = os.path.join(td, "out.flac")
                sf.write(inp, x, fs, subtype="PCM_24")
                info = vf.process_wav(inp, out, ratio=1.2, pitch_semitones=0.0,
                                      verbose=False, output_format="flac",
                                      profile="fast")
                y, sr = sf.read(out, dtype="float64", always_2d=True)
        finally:
            v20.stretch_signal_v20_components = orig
        self.assertEqual(seen, {"in": "float32", "hi": "float32",
                                "lo": "float32"})
        self.assertEqual(info["audio_dtype"],
                         "hybrid_f32_fft_f16_band_f32_accum")
        self.assertIn("band_after_irfft_to_f16", info["dtype_scope"])
        self.assertEqual(info["frames"], T)
        self.assertEqual(y.shape, (T, 2))
        self.assertTrue(np.isfinite(y).all())

    def test_fp16_delete_identity_and_fallbacks(self):
        fs = 8000
        n = 4000
        t = np.arange(n, dtype=np.float64)
        L = 0.2 * np.sin(2 * np.pi * t / 13.5 + 0.3)
        R = 0.6 * L
        # T==N identity：输出 float16、与 f16 输入相同。
        yid = vf.stretch_band_v2_frac_joint(
            np.stack([L, R], axis=1), fs, n, 300, 700)
        self.assertEqual(yid.dtype, np.float16)
        self.assertTrue(np.array_equal(
            yid, np.stack([L, R], axis=1).astype(np.float16)))
        # T<N delete：f16、长度 T、finite。
        Td = int(round(0.8 * n))
        vf.reset_stats()
        yd = vf.stretch_band_v2_frac_joint(
            np.stack([L, R], axis=1), fs, Td, 300, 700)
        self.assertEqual(yd.dtype, np.float16)
        self.assertEqual(yd.shape, (Td, 2))
        self.assertTrue(np.isfinite(yd).all())
        self.assertEqual(vf.get_stats()["bands_frac_delete"], 1)
        self.assertEqual(vf.get_stats()["bands_fallback_v2"], 0)
        # 左全静音/右有声仍回退原 V2 的 V1 逐声道 fallback；返回 f16。
        vf.reset_stats()
        ym = vf.stretch_band_v2_frac_joint(
            np.stack([np.zeros(n), R], axis=1), fs, int(round(1.2 * n)),
            300, 700)
        self.assertEqual(ym.dtype, np.float16)
        self.assertEqual(ym.shape, (int(round(1.2 * n)), 2))
        self.assertTrue(np.isfinite(ym).all())
        self.assertEqual(vf.get_stats()["bands_fallback_v2"], 1)
        # 双声道全 0 → 输出 T 个 0（f16）。
        yz = vf.stretch_band_v2_frac_joint(
            np.stack([np.zeros(n), np.zeros(n)], axis=1), fs, 5000, 300, 700)
        self.assertEqual(yz.dtype, np.float16)
        self.assertTrue(np.all(yz == 0.0))


if __name__ == "__main__":
    unittest.main()
