"""标准 V2-frac 全链 float32 实验烟测（perf/float32-standard）。

证明主数据路径 dtype：输入解码 float32 → V19 频带/FFT/cleanup/累加/后EQ float32
→ V2-frac q/相位表/输出 float32 → 写文件；周期计划/事件标量仍是 float64（允许）。
只做小样本，不是性能/听感/完整回归。
"""
from __future__ import annotations

import os
import tempfile
import unittest

import numpy as np
import soundfile as sf

from noodle_stretcher.core import v1, v17, v18, v19, v20, v2_frac as vf


class Float32SmokeTest(unittest.TestCase):
    def test_interp_table_mapping_and_joint_dtype(self):
        n = 2000
        t = np.arange(n, dtype=np.float64)
        x = 0.2 * np.sin(2 * np.pi * t / 13.5 + 0.3)
        tab = vf._phase_table(vf.V2_FRAC_TAPS, vf.V2_FRAC_PHASES,
                              vf.V2_FRAC_KAISER_BETA)
        self.assertEqual(tab.dtype, np.float32)
        y = vf.interpolate_fractional(
            x, np.arange(500, dtype=np.float64) + 0.25)
        self.assertEqual(y.dtype, np.float32)
        T = 2400
        plan = vf.plan_events_frac_v2(x, T)
        self.assertEqual(plan["kind"], "insert")
        q, _ = vf._build_mapping(plan, fade_enabled=True)
        self.assertEqual(q.dtype, np.float32)
        pd = vf.plan_events_frac_v2(x, int(round(0.8 * n)))
        self.assertEqual(pd["kind"], "delete")
        qd, _ = vf._build_mapping(pd, fade_enabled=True)
        self.assertEqual(qd.dtype, np.float32)
        # 调用方给 float64：joint 强制转 float32 主数据。
        xx = np.stack([x, 0.6 * x], axis=1).astype(np.float64)
        j = vf.stretch_band_v2_frac_joint(xx, 8000, T, 300, 700)
        self.assertEqual(j.dtype, np.float32)
        self.assertEqual(j.shape, (T, 2))
        self.assertTrue(np.isfinite(j).all())

    def test_standard_components_all_audio_stages_float32(self):
        fs = 48000
        n = 4800
        t = np.arange(n, dtype=np.float64) / fs
        L = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1)
        R = (0.15 * np.sin(2 * np.pi * 440.0 * t + 0.6)
             + 0.05 * np.sin(2 * np.pi * 330.0 * t))
        x = np.stack([L, R], axis=1)  # float64 输入，验证被显式降到 f32
        T = int(round(1.2 * n))
        seen = {}

        def rec(key, fn, out_is_tuple=False):
            def wrap(*a, **k):
                arr = a[0] if a else k.get("x")
                if key != "posteq_in":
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
                x, fs, T, verbose=False, workers=2, profile="standard",
                stats_out=st)
        finally:
            for (obj, name), orig in origs.items():
                setattr(obj, name, orig)
        self.assertEqual(hi.dtype, np.float32)
        self.assertEqual(lo.dtype, np.float32)
        self.assertEqual(hi.shape, (T, 2))
        self.assertTrue(np.isfinite(hi).all() and np.isfinite(lo).all())
        self.assertGreater(st["bands_frac_insert"], 0)
        for key in ("joint", "mask", "linear", "cleanup", "resample",
                    "posteq"):
            self.assertEqual(seen.get(key + "_in"), {"float32"},
                             (key, seen.get(key + "_in")))
            self.assertEqual(seen.get(key + "_out"), {"float32"},
                             (key, seen.get(key + "_out")))

    def test_process_wav_float32_metadata_and_v20_input(self):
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
                 profile="standard", shared_zone_acc=False):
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
        self.assertEqual(info["audio_dtype"], "float32")
        self.assertIn("float32", info["dtype_scope"])
        self.assertEqual(info["frames"], T)
        self.assertEqual(y.shape, (T, 2))
        self.assertTrue(np.isfinite(y).all())
        # 主数据没有在 process 层被悄悄抬回 float64 的证据：v18 info。
        self.assertEqual(info.get("audio_dtype"), "float32")


if __name__ == "__main__":
    unittest.main()
