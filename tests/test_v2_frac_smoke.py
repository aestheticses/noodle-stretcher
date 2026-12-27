"""V2-frac 局部原型烟测（不是完整回归/听感/性能）。

覆盖：亚样本零交叉与浮点周期、32-tap Kaiser-windowed-sinc 分数延迟（整数位置
精确、与解析正弦吻合）、浮点 insert 计划、左右共享同一 q 映射（R=-L 时
outR==-outL）、周期稳定度与频谱纯度对比（浮点 vs V1 整数）、always-on
升余弦淡化、T<N 浮点 delete（比例 0.8/0.5/0.85、gap 删零、与 V1/原 V2 对照）、
左全静音回退原 V2、V20 管线与 process_wav、默认 V1/V2 不受影响。
"""
from __future__ import annotations

import os
import tempfile
import unittest

import numpy as np
import soundfile as sf

from noodle_stretcher.core import v1, v2, v18, v19, v20, v2_frac as vf


def _out_of_lobe_db(sig):
    w = np.hanning(len(sig))
    spec = np.abs(np.fft.rfft((sig - sig.mean()) * w)) ** 2
    k = int(np.argmax(spec))
    mask = np.abs(np.arange(spec.size) - k) <= 10
    return 10.0 * np.log10(max(float(spec[~mask].sum()), 1e-300)
                           / float(spec.sum()))


class V2FracSmokeTest(unittest.TestCase):
    def setUp(self):
        vf.reset_stats()

    def test_subsample_zero_crossings_and_float_period(self):
        fs = 8000
        n = 8000
        t = np.arange(n, dtype=np.float64)
        P = 13.5
        L = 0.2 * np.sin(2 * np.pi * t / P + 0.3)
        z, up, near = vf.fractional_zero_crossings(L)
        self.assertGreater(z.size, 100)
        self.assertTrue(np.all(np.diff(z) > 0.0))
        periods = z[2:] - z[:-2]
        self.assertLess(float(np.max(np.abs(periods - P))), 0.02)
        self.assertTrue(np.any(np.abs(z - np.round(z)) > 0.01))
        # 旧整数过零：周期只能落在 13/14 两个整数上。
        cz, _ = v18.zero_crossings(L)
        ip = (cz[2:] - cz[:-2]).astype(np.float64)
        self.assertLessEqual(float(np.max(np.abs(ip - P))), 0.5 + 1e-9)
        self.assertTrue(np.any(ip == 13.0) and np.any(ip == 14.0))
        self.assertEqual(int(near.sum()), 0)

    def test_fractional_delay_interpolation_accuracy(self):
        n = 2000
        t = np.arange(n, dtype=np.float64)
        L = 0.2 * np.sin(2 * np.pi * t / 13.5 + 0.3)
        # 整数源坐标：相位表第 0 行是 delta；hybrid 的 FP16 输出存储误差
        # 为 f16 半 LSB 量级（约 5.8e-5），不再按 f32 的 1e-6 断言。
        yi = vf.interpolate_fractional(L, np.arange(n, dtype=np.float64))
        self.assertLess(float(np.max(np.abs(yi - L))), 1e-4)
        # 半整数源坐标：与解析正弦的误差远小于线性插值的量级。
        q = np.arange(0.25, 999.0, 0.5)
        y = vf.interpolate_fractional(L, q)
        ref = 0.2 * np.sin(2 * np.pi * q / 13.5 + 0.3)
        err = float(np.max(np.abs(y - ref)))
        self.assertLess(err, 2e-3)
        # q 超界/NaN 位置返回 0。
        z = vf.interpolate_fractional(L, np.array([-3.0, np.nan, n + 5.0]))
        self.assertTrue(np.all(z == 0.0))

    def test_float_insert_plan_and_period_stability_vs_integer(self):
        fs = 8000
        n = 8000
        t = np.arange(n, dtype=np.float64)
        P = 13.5
        L = 0.2 * np.sin(2 * np.pi * t / P + 0.3)
        R = 0.6 * L
        T = int(round(1.2 * n))
        plan = vf.plan_events_frac_v2(L, T)
        self.assertEqual(plan["kind"], "insert")
        self.assertGreater(int(plan["counts"].sum()), 0)
        self.assertAlmostEqual(float(plan["inserted"]),
                               float(np.sum(plan["counts"] * plan["periods"])),
                               places=6)
        # 周期 p 用 4 位小数采样点：n + k/16（不是取整后的 13/14）。
        self.assertTrue(np.allclose(plan["periods"] * 16.0,
                                    np.round(plan["periods"] * 16.0),
                                    atol=1e-9))
        self.assertTrue(np.allclose(plan["anchors"] * 16.0,
                                    np.round(plan["anchors"] * 16.0),
                                    atol=1e-9))
        self.assertTrue(np.any(np.abs(plan["periods"]
                                      - np.round(plan["periods"])) > 0.05))

        # 默认 fade 开：跑通、有限、frames==T。
        y = vf.stretch_band_v2_frac_joint(np.stack([L, R], axis=1), fs, T, 300, 700)
        self.assertEqual(y.shape, (T, 2))
        self.assertTrue(np.isfinite(y).all())
        st = vf.get_stats()
        self.assertEqual(st["bands_frac_insert"], 1)
        self.assertEqual(st["inserted_cycles"], int(plan["counts"].sum()))
        self.assertGreater(st["fades_applied"], 0)
        self.assertGreater(st["fade_frames"], 0)

        # 关闭 fade 的版本用于纯净的周期/频谱对比。
        vf.reset_stats()
        y0 = vf.stretch_band_v2_frac_joint(np.stack([L, R], axis=1), fs, T,
                                           300, 700, fade=False)
        self.assertEqual(y0.shape, (T, 2))
        self.assertEqual(vf.get_stats()["fades_applied"], 0)
        # 共享 q 与同一组 f16 权重，允许左右各自的 f16 舍入（半 LSB 级）。
        self.assertTrue(np.allclose(y0[:, 1], 0.6 * y0[:, 0],
                                    rtol=2e-3, atol=1e-4))

        # V1 整数周期：零交叉周期在 13/14 间跳，std 明显大。
        yv1 = v1.stretch_band_v1(L, T, dither_seed=v1.V1_DITHER_SEED)
        zf, _, _ = vf.fractional_zero_crossings(y0[:, 0])
        per_f = zf[2:] - zf[:-2]
        zi, _, _ = vf.fractional_zero_crossings(yv1)
        per_i = zi[2:] - zi[:-2]
        self.assertLess(float(per_f.std()), 0.02)
        self.assertGreater(float(per_i.std()), 0.10)
        self.assertLess(float(per_f.std()), float(per_i.std()) * 0.25)

        # 频谱纯度：Hann 窗 FFT，主瓣 ±10 bin 之外的相对能量。
        db_f = _out_of_lobe_db(y0[:, 0])
        db_i = _out_of_lobe_db(yv1)
        self.assertLess(db_f, -45.0)
        self.assertGreater(db_i, -30.0)
        self.assertLess(db_f, db_i - 20.0)
        # 右声道共享同一 q → R=-L 时逐样本 outR == -outL（含 fade）。
        ym = vf.stretch_band_v2_frac_joint(np.stack([L, -L], axis=1), fs, T,
                                           300, 700)
        self.assertTrue(np.array_equal(ym[:, 1], -ym[:, 0]))

    def test_fade_toggle_and_fallbacks(self):
        fs = 8000
        n = 8000
        t = np.arange(n, dtype=np.float64)
        L = 0.2 * np.sin(2 * np.pi * t / 13.5 + 0.3)
        R = 0.15 * np.sin(2 * np.pi * t / 13.5 + 0.8) + 0.05 * np.sin(2 * np.pi * t / 7.3)
        T = int(round(1.2 * n))
        for fade in (True, False):
            vf.reset_stats()
            y = vf.stretch_band_v2_frac_joint(np.stack([L, R], axis=1), fs, T,
                                              300, 700, fade=fade)
            self.assertEqual(y.shape, (T, 2))
            self.assertTrue(np.isfinite(y).all())
            st = vf.get_stats()
            if fade:
                self.assertGreater(st["fades_applied"], 0)
            else:
                self.assertEqual(st["fades_applied"], 0)

        # T == N：原样复制。
        yid = vf.stretch_band_v2_frac_joint(np.stack([L, R], axis=1), fs, n,
                                            300, 700)
        self.assertTrue(np.array_equal(
            yid, np.stack([L, R], axis=1).astype(np.float16)))
        # T < N（delete）：走浮点 delete（不再回退原 V2 整数计划）。
        Td = int(round(0.8 * n))
        pdel = vf.plan_events_frac_v2(L, Td)
        self.assertEqual(pdel["kind"], "delete")
        vf.reset_stats()
        yd = vf.stretch_band_v2_frac_joint(np.stack([L, R], axis=1), fs, Td,
                                           300, 700)
        self.assertEqual(yd.shape, (Td, 2))
        self.assertTrue(np.isfinite(yd).all())
        self.assertEqual(vf.get_stats()["bands_frac_delete"], 1)
        self.assertEqual(vf.get_stats()["bands_fallback_v2"], 0)
        # 左全静音、右有声：回退原 V2（V1 逐声道 fallback），长度仍 T。
        vf.reset_stats()
        ym = vf.stretch_band_v2_frac_joint(
            np.stack([np.zeros(n), R], axis=1), fs, T, 300, 700)
        self.assertEqual(ym.shape, (T, 2))
        self.assertTrue(np.isfinite(ym).all())
        self.assertEqual(vf.get_stats()["bands_fallback_v2"], 1)
        # 单声道也走浮点 insert。
        vf.reset_stats()
        y1 = vf.stretch_band_v2_frac_joint(L[:, None], fs, T, 300, 700)
        self.assertEqual(y1.shape, (T, 1))
        self.assertTrue(np.isfinite(y1).all())
        self.assertEqual(vf.get_stats()["bands_frac_insert"], 1)

    def test_float_delete_plan_period_stability_and_shared_q(self):
        fs = 8000
        n = 8000
        t = np.arange(n, dtype=np.float64)
        P = 13.5
        L = 0.2 * np.sin(2 * np.pi * t / P + 0.3)
        R = 0.6 * L
        for ratio in (0.8, 0.5):
            T = int(round(ratio * n))
            plan = vf.plan_events_frac_v2(L, T)
            self.assertEqual(plan["kind"], "delete")
            self.assertGreater(int(plan["skip_count"]), 0)
            self.assertGreater(float(plan["removed"]), 0.0)
            self.assertAlmostEqual(float(plan["natural_len"]),
                                   n - float(plan["removed"])
                                   - int(plan["raw_deleted"]), places=6)
            self.assertLess(abs(float(plan["natural_len"]) - T), 20.0)
            self.assertEqual(int(plan["skip"].sum()), int(plan["skip_count"]))
            sk = np.flatnonzero(plan["skip"])
            self.assertAlmostEqual(float(plan["removed"]),
                                   float(plan["periods"][sk].sum()), places=6)
            # 周期/锚点是 n+k/16 网格；周期未被取整。
            self.assertTrue(np.allclose(plan["periods"] * 16.0,
                                        np.round(plan["periods"] * 16.0),
                                        atol=1e-9))
            self.assertTrue(np.allclose(plan["anchors"] * 16.0,
                                        np.round(plan["anchors"] * 16.0),
                                        atol=1e-9))
            self.assertTrue(np.any(np.abs(plan["periods"]
                                          - np.round(plan["periods"])) > 0.05))
            # 删除整周期不重叠、不越界（i += 2 的语义）。
            starts = plan["anchors"][sk]
            ends = plan["ends"][sk]
            self.assertTrue(np.all(starts >= 0.0))
            self.assertTrue(np.all(ends <= n))
            self.assertTrue(np.all(starts[1:] >= ends[:-1] - 1e-9))

            vf.reset_stats()
            y = vf.stretch_band_v2_frac_joint(np.stack([L, R], axis=1), fs,
                                              T, 300, 700)
            self.assertEqual(y.shape, (T, 2))
            self.assertTrue(np.isfinite(y).all())
            st = vf.get_stats()
            self.assertEqual(st["bands_frac_delete"], 1)
            self.assertEqual(st["bands_frac_insert"], 0)
            self.assertEqual(st["bands_fallback_v2"], 0)
            self.assertEqual(st["delete_events"], int(plan["skip_count"]))
            self.assertEqual(st["deleted_frames"], float(plan["removed"]))
            self.assertGreater(st["fades_applied"], 0)

            # fade 关闭版本用于隔离的纯度/共享权重检查。
            vf.reset_stats()
            y0 = vf.stretch_band_v2_frac_joint(np.stack([L, R], axis=1), fs,
                                               T, 300, 700, fade=False)
            self.assertEqual(vf.get_stats()["fades_applied"], 0)
            self.assertTrue(np.allclose(y0[:, 1], 0.6 * y0[:, 0],
                                        rtol=2e-3, atol=1e-4))
            # 右声道共享同一 q：R=-L 时逐样本 outR == -outL（含 fade）。
            ym = vf.stretch_band_v2_frac_joint(np.stack([L, -L], axis=1), fs,
                                               T, 300, 700)
            self.assertTrue(np.array_equal(ym[:, 1], -ym[:, 0]))
            # 单声道也走浮点 delete。
            vf.reset_stats()
            y1 = vf.stretch_band_v2_frac_joint(L[:, None], fs, T, 300, 700)
            self.assertEqual(y1.shape, (T, 1))
            self.assertTrue(np.isfinite(y1).all())
            self.assertEqual(vf.get_stats()["bands_frac_delete"], 1)

            # 对照 V1 整数、原 V2 整数（都是各自独立的整数周期 delete）。
            yv1 = v1.stretch_band_v1(L, T, dither_seed=v1.V1_DITHER_SEED)
            yv2 = v2.stretch_band_v2_joint(np.stack([L, R], axis=1), fs, T,
                                           300, 700)[:, 0]
            zf, _, _ = vf.fractional_zero_crossings(y0[:, 0])
            per_f = zf[2:] - zf[:-2]
            zi, _, _ = vf.fractional_zero_crossings(yv1)
            per_i = zi[2:] - zi[:-2]
            zv2, _, _ = vf.fractional_zero_crossings(yv2)
            per_v2 = zv2[2:] - zv2[:-2]
            self.assertLess(float(per_f.std()), 0.02)
            self.assertGreater(float(per_i.std()), 0.10)
            self.assertGreater(float(per_v2.std()), 0.10)
            self.assertLess(float(per_f.std()),
                            min(float(per_i.std()), float(per_v2.std())) * 0.25)
            db_f = _out_of_lobe_db(y[:, 0])
            db_i = _out_of_lobe_db(yv1)
            db_v2 = _out_of_lobe_db(yv2)
            self.assertLess(db_f, -45.0)
            self.assertGreater(db_i, -30.0)
            self.assertLess(db_f, db_i - 20.0)
            self.assertLess(db_f, db_v2 - 20.0)

            # q 映射不越界、单调进；ratio 0.8/0.5 的 natural_len>=T → 无 NaN。
            q, _fades = vf._build_mapping(plan, fade_enabled=True)
            self.assertTrue(np.all(np.isfinite(q)))
            self.assertGreaterEqual(float(np.min(q)), 0.0)
            self.assertLess(float(np.max(q)), float(n))
            self.assertTrue(np.all(np.diff(q) > 0.0))

        # natural_len < T 的补零端：ratio 0.85（natural_len=6798.5 < 6800）。
        Tp = int(round(0.85 * n))
        pp = vf.plan_events_frac_v2(L, Tp)
        self.assertEqual(pp["kind"], "delete")
        self.assertLess(float(pp["natural_len"]), Tp)
        qp, _ = vf._build_mapping(pp, fade_enabled=True)
        n_valid = int(np.isfinite(qp).sum())
        self.assertLess(n_valid, Tp)
        self.assertTrue(np.all(qp[:n_valid] >= 0.0))
        self.assertTrue(np.all(qp[:n_valid] < n))
        yp = vf.stretch_band_v2_frac_joint(np.stack([L, R], axis=1), fs, Tp,
                                           300, 700)
        self.assertEqual(yp.shape, (Tp, 2))
        self.assertTrue(np.isfinite(yp).all())
        self.assertTrue(np.all(yp[n_valid:] == 0.0))

    def test_delete_gap_fallback_and_pipeline(self):
        fs = 8000
        n = 16000
        t = np.arange(n, dtype=np.float64)
        tone = 0.2 * np.sin(2 * np.pi * t / 13.5 + 0.3)
        L = tone.copy()
        R = tone.copy()
        L[3000:11000] = 0.0
        R[2500:11000] = 0.0
        qmask = vf._quiet_mask(L) & vf._quiet_mask(R)
        T = int(round(0.8 * n))
        plan = vf.plan_events_frac_v2(L, T, quiet_mask=qmask)
        self.assertEqual(plan["kind"], "delete")
        self.assertEqual(int(plan["silence_gap_count"]), 1)
        self.assertGreater(int(plan["raw_deleted"]), 0)
        gd = plan["gap_delete_len"] > 0
        self.assertTrue(np.any(gd))
        gs = plan["gap_delete_start"][gd]
        gl = plan["gap_delete_len"][gd]
        self.assertTrue(np.all(gs >= plan["gap_starts"][gd]))
        self.assertTrue(np.all(gs + gl <= plan["gap_ends"][gd]))
        self.assertTrue(np.all(gl > 0))
        vf.reset_stats()
        y = vf.stretch_band_v2_frac_joint(np.stack([L, R], axis=1), fs, T,
                                          300, 700)
        self.assertEqual(y.shape, (T, 2))
        self.assertTrue(np.isfinite(y).all())
        st = vf.get_stats()
        self.assertEqual(st["bands_frac_delete"], 1)
        self.assertEqual(st["gap_deleted_frames"], int(plan["raw_deleted"]))
        self.assertGreater(st["fades_applied"], 0)
        qmap, _ = vf._build_mapping(plan, fade_enabled=True)
        fq = qmap[np.isfinite(qmap)]
        self.assertGreaterEqual(float(fq.min()), 0.0)
        self.assertLess(float(fq.max()), float(n))
        self.assertTrue(np.all(np.diff(fq) > 0.0))

        # 左全静音、右有声：仍回退原 V2（V1 逐声道），T<N 也一样。
        vf.reset_stats()
        ym = vf.stretch_band_v2_frac_joint(
            np.stack([np.zeros(n), tone], axis=1), fs, T, 300, 700)
        self.assertEqual(ym.shape, (T, 2))
        self.assertTrue(np.isfinite(ym).all())
        self.assertEqual(vf.get_stats()["bands_fallback_v2"], 1)
        self.assertEqual(vf.get_stats()["bands_frac_delete"], 0)
        # 双声道全 0：输出 T 个 0。
        vf.reset_stats()
        yz = vf.stretch_band_v2_frac_joint(
            np.stack([np.zeros(n), np.zeros(n)], axis=1), fs, T, 300, 700)
        self.assertEqual(yz.shape, (T, 2))
        self.assertTrue(np.all(yz == 0.0))
        self.assertEqual(vf.get_stats()["bands_all_zero"], 1)

        # T<N 全管线（meticulous / fast + FLAC）跑通。
        fs2 = 48000
        n2 = 4800
        t2 = np.arange(n2, dtype=np.float64) / fs2
        L2 = 0.2 * np.sin(2 * np.pi * 440.0 * t2 + 0.1)
        R2 = (0.15 * np.sin(2 * np.pi * 440.0 * t2 + 0.6)
              + 0.05 * np.sin(2 * np.pi * 330.0 * t2))
        x2 = np.stack([L2, R2], axis=1)
        T2 = int(round(0.8 * n2))
        orig_joint = v19.stretch_band_v19_joint
        st2 = {}
        hi, lo = vf.stretch_signal_v2_frac_components(
            x2, fs2, T2, verbose=False, workers=2, profile="meticulous",
            stats_out=st2)
        self.assertEqual(hi.shape, (T2, 2))
        self.assertEqual(lo.shape, (T2, 2))
        self.assertTrue(np.isfinite(hi).all() and np.isfinite(lo).all())
        self.assertGreater(st2["bands_frac_delete"], 0)
        self.assertEqual(st2["bands_frac_insert"], 0)
        self.assertEqual(st2["bands_fallback_v2"], 0)
        self.assertIs(v19.stretch_band_v19_joint, orig_joint)
        with tempfile.TemporaryDirectory() as td:
            inp = os.path.join(td, "frac_del_in.wav")
            out = os.path.join(td, "frac_del_out.flac")
            sf.write(inp, x2, fs2, subtype="PCM_24")
            info = vf.process_wav(inp, out, ratio=0.8, verbose=False,
                                  output_format="flac", profile="fast")
            y2, sr2 = sf.read(out, dtype="float64", always_2d=True)
            self.assertEqual(sr2, fs2)
            self.assertEqual(y2.shape, (T2, 2))
            self.assertTrue(np.isfinite(y2).all())
            self.assertEqual(info["frames"], T2)
            self.assertEqual(info["version"], "V2-frac")
            self.assertTrue(info["delete_frac_supported"])
            self.assertEqual(info["fade_scope"],
                             "insert_copy_end_and_delete_resume")
            self.assertGreater(info["v2_frac_stats"]["bands_frac_delete"], 0)
            self.assertIs(v19.stretch_band_v19_joint, orig_joint)

    def test_fast_q4_mapping_and_render_equivalence(self):
        """fast 的 4 相位/q4 路径与通用浮点参考在同一 1/4 网格上逐位一致。"""
        fs = 8000
        n = 6000
        t = np.arange(n, dtype=np.float64)
        P = 13.5
        L = (0.2 * np.sin(2 * np.pi * t / P + 0.3)
             + 0.05 * np.sin(2 * np.pi * t / 7.3 + 0.1)).astype(np.float16)
        R = (0.6 * L + 0.02 * np.sin(2 * np.pi * t / 9.7)).astype(np.float16)
        beta = vf.V2_FRAC_FAST_BETA
        self.assertEqual(vf._phase_table(16, 4, beta).shape, (5, 16))
        for ratio in (1.2, 0.8):
            T = int(round(ratio * n))
            plan = vf.plan_events_frac_v2(
                L.astype(np.float64), T, period_denom=4, profile="fast")
            self.assertEqual(plan["period_denom"], 4)
            self.assertIn(plan["kind"], ("insert", "delete"))
            for fade in (False, True):
                for div in (4, 8):
                    q4_ref, f_ref = vf._build_mapping_q4_ref(
                        plan, fade_enabled=fade, fade_divisor=div)
                    q4_vec, f_vec = vf._build_mapping_q4(
                        plan, fade_enabled=fade, fade_divisor=div)
                    self.assertTrue(np.array_equal(q4_ref, q4_vec))
                    self.assertEqual(f_ref, f_vec)
                q_float, f_float = vf._build_mapping(
                    plan, fade_enabled=fade)
                q4_vec, f_vec = vf._build_mapping_q4(
                    plan, fade_enabled=fade, fade_divisor=4)
                valid = np.isfinite(q_float)
                self.assertTrue(np.array_equal(
                    q4_vec[valid],
                    np.rint(q_float[valid] * 4.0).astype(np.int64)))
                self.assertTrue(np.all(q4_vec[~valid] == -1))
                self.assertEqual(len(f_float), len(f_vec))
                for a, b in zip(f_float, f_vec):
                    self.assertEqual(a[0], b[0])
                    self.assertEqual(a[1], b[1])
                    self.assertAlmostEqual(a[2] * 4.0, b[2], places=9)
                    self.assertAlmostEqual(a[3] * 4.0, b[3], places=9)
                y_float, sf = vf._render_channels(
                    [L, R], q_float, f_float, taps=16, phases=4, beta=beta)
                y_q4, sq = vf._render_channels_q4(
                    [L, R], q4_vec, f_vec, taps=16, phases=4, beta=beta)
                self.assertEqual(sf, sq)
                for a, b in zip(y_float, y_q4):
                    self.assertEqual(a.dtype, np.float16)
                    self.assertTrue(np.array_equal(a, b))
            # fast 单带入口走同一 q4 路径且输出有限。
            y = vf.stretch_band_v2_frac_joint(
                np.stack([L, R], axis=1), fs, T, 300, 700, profile="fast")
            self.assertEqual(y.dtype, np.float16)
            self.assertEqual(y.shape, (T, 2))
            self.assertTrue(np.isfinite(y).all())

    def test_fast_profile_metadata_and_isolation(self):
        """fast 的 44带/0.20/16tap/4相位/q4/fade off 生效，且不污染标准与旧V1 fast。"""
        fs = 48000
        n = 4800
        t = np.arange(n, dtype=np.float64) / fs
        L = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1)
        R = (0.15 * np.sin(2 * np.pi * 440.0 * t + 0.6)
             + 0.05 * np.sin(2 * np.pi * 330.0 * t))
        x = np.stack([L, R], axis=1)
        T = int(round(1.2 * n))
        orig_joint = v19.stretch_band_v19_joint
        orig_ratio = v1.V1_CORE_ADMISSION_RATIO
        orig_legacy_fast = v1.V1_FAST_CORE_ADMISSION_RATIO
        with tempfile.TemporaryDirectory() as td:
            inp = os.path.join(td, "fast_in.wav")
            out_fast = os.path.join(td, "fast_out.flac")
            out_std = os.path.join(td, "std_out.flac")
            sf.write(inp, x, fs, subtype="PCM_24")
            info = vf.process_wav(inp, out_fast, ratio=1.2,
                                  verbose=False, output_format="flac",
                                  profile="fast")
            self.assertEqual(info["profile"], "fast")
            self.assertEqual(info["core_admission_ratio"], 0.20)
            self.assertEqual(info["interpolation_taps"], 16)
            self.assertEqual(info["phase_count"], 4)
            self.assertEqual(info["period_denom"], 4)
            self.assertEqual(info["period_fractional_bits"], 2)
            self.assertEqual(info["coordinate_mode"], "q4_int_shift_mask")
            self.assertEqual(info["fade_mode"], "off")
            self.assertFalse(info["fade_enabled"])
            self.assertGreater(info["v2_frac_stats"]["bands_total"], 0)
            self.assertLessEqual(info["v2_frac_stats"]["bands_total"], 44)
            self.assertEqual(info["v2_frac_stats"]["fades_applied"], 0)
            self.assertEqual(info["v2_frac_fast"]["admission_ratio"], 0.20)
            y, sr = sf.read(out_fast, dtype="float64", always_2d=True)
            self.assertEqual(sr, fs)
            self.assertEqual(y.shape, (T, 2))
            self.assertTrue(np.isfinite(y).all())

            # 旧 V1 fast 的 0.16 定义不能被 V2-frac fast 改掉。
            self.assertEqual(v1.V1_FAST_CORE_ADMISSION_RATIO, 0.16)
            self.assertEqual(v1._profile_settings("fast")
                             ["core_admission_ratio"], 0.16)
            with vf._frac_core("fast", fs=44100):
                exp_fast = v1.make_core_target_fs(
                    v20.V20_FAST_BAND_EDGES, admission_ratio=0.20,
                    fs=44100)
                self.assertTrue(np.array_equal(
                    v20.V20_FAST_BAND_TARGET_FS, exp_fast))
                self.assertEqual(v1.V1_CORE_ADMISSION_RATIO, 0.20)
            self.assertIs(v19.stretch_band_v19_joint, orig_joint)
            self.assertEqual(v1.V1_CORE_ADMISSION_RATIO, orig_ratio)

            # 接着跑 meticulous：仍为 0.16/32tap/16相位/1/16网格/float q/always fade。
            info_s = vf.process_wav(inp, out_std, ratio=1.2,
                                    verbose=False, output_format="flac",
                                    profile="meticulous")
            self.assertEqual(info_s["profile"], "meticulous")
            self.assertEqual(info_s["core_admission_ratio"], 0.16)
            self.assertEqual(info_s["interpolation_taps"], 32)
            self.assertEqual(info_s["phase_count"], 16)
            self.assertEqual(info_s["period_denom"], 16)
            self.assertEqual(info_s["period_fractional_bits"], 4)
            self.assertEqual(info_s["coordinate_mode"], "float32_q")
            self.assertEqual(info_s["fade_mode"],
                             "always_cosine_round_p_over_4")
            self.assertTrue(info_s["fade_enabled"])
            self.assertGreater(
                info_s["v2_frac_stats"]["fades_applied"], 0)
            ys, sr2 = sf.read(out_std, dtype="float64", always_2d=True)
            self.assertEqual(sr2, fs)
            self.assertEqual(ys.shape, (T, 2))
            self.assertTrue(np.isfinite(ys).all())
            self.assertIs(v19.stretch_band_v19_joint, orig_joint)
            self.assertEqual(v1.V1_CORE_ADMISSION_RATIO, orig_ratio)
            self.assertEqual(v1.V1_FAST_CORE_ADMISSION_RATIO,
                             orig_legacy_fast)

    def test_fast_cleanup_order_option(self):
        """fast cleanup 阶数选项：4 阶与原式一致；2 阶可用且更短；默认仍是4。"""
        from noodle_stretcher.gpu import gpu2pipe
        fs = 48000
        lo, hi = 500.0, 1500.0
        sos0, edge0 = gpu2pipe._cleanup_sos_and_edge(lo, hi, fs)
        sos4, edge4 = v18._v18_cleanup_sos_and_edge(lo, hi, fs, order=4)
        self.assertEqual(edge4, edge0)
        self.assertTrue(np.array_equal(sos4, sos0))
        sos2, edge2 = v18._v18_cleanup_sos_and_edge(lo, hi, fs, order=2)
        self.assertLess(edge2, edge4)
        self.assertLess(sos2.shape[0], sos4.shape[0])
        x = (0.1 * np.sin(2 * np.pi * 300.0 * np.arange(3000) / fs)
             ).astype(np.float16)
        y4, _ = v18._fft_cleanup_cpu_cached(x, lo, hi, fs, {}, order=4)
        y2, _ = v18._fft_cleanup_cpu_cached(x, lo, hi, fs, {}, order=2)
        self.assertEqual(y4.dtype, np.float16)
        self.assertEqual(y2.dtype, np.float16)
        self.assertEqual(y4.shape, x.shape)
        self.assertEqual(y2.shape, x.shape)
        self.assertTrue(np.isfinite(y2).all())

    def test_components_and_process_wav_and_defaults_untouched(self):
        fs = 48000
        n = 4800
        t = np.arange(n, dtype=np.float64) / fs
        # 440 Hz @48k：周期 109.09… 非整数；含非闭合成分给右声道。
        L = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1)
        R = (0.15 * np.sin(2 * np.pi * 440.0 * t + 0.6)
             + 0.05 * np.sin(2 * np.pi * 330.0 * t))
        x = np.stack([L, R], axis=1)
        T = int(round(1.2 * n))
        orig_joint = v19.stretch_band_v19_joint
        orig_std = v20.V20_CORE_BAND_TARGET_FS
        orig_fast = v20.V20_FAST_BAND_TARGET_FS

        st = {}
        hi, lo = vf.stretch_signal_v2_frac_components(
            x, fs, T, verbose=False, workers=2, profile="meticulous",
            stats_out=st)
        self.assertEqual(hi.shape, (T, 2))
        self.assertEqual(lo.shape, (T, 2))
        self.assertTrue(np.isfinite(hi).all() and np.isfinite(lo).all())
        self.assertGreater(st["bands_total"], 0)
        self.assertGreater(st["bands_frac_insert"], 0)
        self.assertIs(v19.stretch_band_v19_joint, orig_joint)
        self.assertIs(v20.V20_CORE_BAND_TARGET_FS, orig_std)
        self.assertIs(v20.V20_FAST_BAND_TARGET_FS, orig_fast)

        with tempfile.TemporaryDirectory() as td:
            inp = os.path.join(td, "frac_in.wav")
            out = os.path.join(td, "frac_out.flac")
            sf.write(inp, x, fs, subtype="PCM_24")
            calls = {"n": 0}
            real_joint = vf.stretch_band_v2_frac_joint

            def counting_joint(*a, **k):
                calls["n"] += 1
                return real_joint(*a, **k)

            vf.stretch_band_v2_frac_joint = counting_joint
            try:
                # 默认 V1 不经过 V2-frac。
                out1 = os.path.join(td, "v1.flac")
                i1 = v1.process_wav(inp, out1, ratio=1.2, verbose=False,
                                    output_format="flac", profile="fast")
                self.assertEqual(calls["n"], 0)
                info = vf.process_wav(inp, out, ratio=1.2, verbose=False,
                                      output_format="flac", profile="fast")
                self.assertGreater(calls["n"], 0)
            finally:
                vf.stretch_band_v2_frac_joint = real_joint
            y, sr = sf.read(out, dtype="float64", always_2d=True)
            self.assertEqual(sr, fs)
            self.assertEqual(y.shape, (T, 2))
            self.assertTrue(np.isfinite(y).all())
            self.assertEqual(i1["version"], "V1")
            self.assertFalse(i1["stereo_linked"])
            self.assertEqual(info["version"], "V2-frac")
            self.assertEqual(info["device"], "cpu_v2_frac")
            self.assertTrue(info["stereo_linked"])
            self.assertEqual(info["seam_closure_check"], "not_implemented")
            self.assertTrue(info["delete_frac_supported"])
            self.assertEqual(info["fractional_scope"], "float_insert_and_delete")
            self.assertEqual(info["frames"], T)
            # fast 是独立产品档：关闭接缝 fade、q4 整数坐标、1/4 周期网格。
            self.assertEqual(info["fade_mode"], "off")
            self.assertFalse(info["fade_enabled"])
            self.assertEqual(info["coordinate_mode"], "q4_int_shift_mask")
            self.assertEqual(info["period_denom"], 4)
            self.assertEqual(info["phase_count"], 4)
            self.assertEqual(info["interpolation_taps"], 16)
            self.assertGreater(info["v2_frac_stats"]["bands_total"], 0)
            self.assertEqual(info["v2_frac_stats"]["fades_applied"], 0)
            self.assertIs(v19.stretch_band_v19_joint, orig_joint)
            self.assertIs(v20.V20_CORE_BAND_TARGET_FS, orig_std)
            self.assertIs(v20.V20_FAST_BAND_TARGET_FS, orig_fast)

        # 六档目标率随输入 fs 联动；v2-frac 的上下文也要套用同一张联动表。
        tfs44 = v1.make_core_target_fs(v20.V20_BAND_EDGES, fs=44100)
        with vf._frac_core("meticulous", fs=44100):
            self.assertTrue(np.array_equal(v20.V20_CORE_BAND_TARGET_FS, tfs44))
            self.assertEqual(int(v20.V20_CORE_BAND_TARGET_FS[-1]), 44100)
        self.assertIs(v20.V20_CORE_BAND_TARGET_FS, orig_std)


if __name__ == "__main__":
    unittest.main()
