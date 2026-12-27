"""V3 跑通测试：相位拆三组（双声道）、右声道相对左误差、短合成双声道整链。

只验证“能跑通 + 关键结构性质”（方向/和为1/还原/右用自己周期/相对误差判据/
长度/有限值/上下文恢复），不做全面回归、听感或性能。
"""
from __future__ import annotations

import os
import tempfile
import unittest

import numpy as np
import soundfile as sf

from noodle_stretcher.core import v1, v3, v19, v20


def _ref_right_plan(plan_l, base_r, T, N):
    """按 docs/V3.md 的伪代码逐条重算右声道的 counts/skip（独立参考实现）。"""
    a = base_r["anchors"]
    q = base_r["periods"]
    m = int(a.size)

    def S_L(x):
        s = 0
        if plan_l["kind"] == "insert":
            for i in range(len(plan_l["anchors"])):
                c = int(plan_l["counts"][i])
                if c and int(plan_l["anchors"][i]) < x:
                    s += c * int(plan_l["periods"][i])
            for gs, z in zip(plan_l["gap_starts"], plan_l["gap_zero_insert"]):
                if int(z) and int(gs) < x:
                    s += int(z)
        else:
            for i in range(len(plan_l["anchors"])):
                if bool(plan_l["skip"][i]) and int(plan_l["anchors"][i]) < x:
                    s -= int(plan_l["periods"][i])
            # 删除实际从 gap_delete_start 生效（v1._assemble_plan_v1），不是平台起点。
            for gs, d in zip(plan_l["gap_delete_start"], plan_l["gap_delete_len"]):
                if int(d) and int(gs) < x:
                    s -= int(d)
        return s

    if T > N:
        gz = base_r["gap_zero_insert"]
        gst = base_r["gap_starts"]
        counts = np.zeros(m, dtype=np.int64)
        S_R = 0
        gi = 0
        for j in range(m):
            while gi < len(gz) and int(gst[gi]) < int(a[j]):
                S_R += int(gz[gi])
                gi += 1
            delta = S_L(int(a[j])) - S_R
            while 2 * delta > int(q[j]):
                counts[j] += 1
                S_R += int(q[j])
                delta -= int(q[j])
        return counts
    gd = base_r["gap_delete_len"]
    gst = base_r["gap_delete_start"]
    skip = np.zeros(m, dtype=bool)
    S_R = 0
    gi = 0
    j = 0
    while j < m:
        while gi < len(gd) and int(gst[gi]) < int(a[j]):
            S_R -= int(gd[gi])
            gi += 1
        delta = S_L(int(a[j])) - S_R
        if 2 * delta < -int(q[j]):
            skip[j] = True
            S_R -= int(q[j])
            j += 2
        else:
            j += 1
    return skip


class V3SmokeTest(unittest.TestCase):
    def test_phase_weights_direction_sum_and_reconstruction(self):
        fs = 48000
        n = 4800
        t = np.arange(n) / fs
        L = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1)
        sl = slice(n // 20, n - n // 20)
        # δ=angle(zR)−angle(zL)≈φ：φ>0（R 超前）→ 右相位组；φ<0（R 落后）→ 左相位组。
        for phi, expect in ((0.0, "C"), (0.6, "R"), (-0.6, "L"),
                            (1.0, "R"), (-1.0, "L")):
            R = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1 + phi)
            wL, wC, wR = v3.phase_weights_v3(L, R)
            self.assertTrue(np.all(wL >= 0.0) and np.all(wC >= 0.0) and np.all(wR >= 0.0))
            self.assertTrue(np.allclose(wL + wC + wR, 1.0, atol=1e-12))
            means = {"L": float(wL[sl].mean()), "C": float(wC[sl].mean()),
                     "R": float(wR[sl].mean())}
            self.assertGreater(means[expect], 0.95, (phi, means))
            for k in ("L", "C", "R"):
                if k != expect:
                    self.assertLess(means[k], 0.05, (phi, k, means))
            groups = v3.phase_split_band(L, R)
            self.assertEqual(set(groups), {"L", "C", "R"})
            for k in ("L", "C", "R"):
                self.assertEqual(groups[k].shape, (n, 2))  # 三组都保持双声道
            recon = groups["L"] + groups["C"] + groups["R"]
            self.assertLess(float(np.max(np.abs(
                recon - np.column_stack([L, R])))), 1e-12)

        # 低能量 fallback：后半段静音处角度不稳定 → 软门限退回中相位组。
        tone = 0.2 * np.sin(2 * np.pi * 440.0 * t)
        Lz = np.zeros(n)
        Rz = np.zeros(n)
        Lz[:n // 2] = tone[:n // 2]
        Rz[:n // 2] = 0.8 * tone[:n // 2]
        wL0, wC0, wR0 = v3.phase_weights_v3(Lz, Rz)
        self.assertTrue(np.allclose(wC0[3 * n // 4:], 1.0, atol=1e-12))
        self.assertTrue(np.allclose(wL0[3 * n // 4:], 0.0, atol=1e-12))
        self.assertTrue(np.allclose(wR0[3 * n // 4:], 0.0, atol=1e-12))
        self.assertTrue(np.allclose(wL0 + wC0 + wR0, 1.0, atol=1e-12))

    def test_right_plan_own_periods_and_relative_left_error(self):
        fs = 48000
        n = 4800
        t = np.arange(n) / fs
        # 左右不同频率/相位：右声道的锚点、周期都与左不同（用来识别是否误用了左周期）。
        L = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1) + 0.01 * np.sin(2 * np.pi * 1234.0 * t)
        R = 0.18 * np.sin(2 * np.pi * 587.3 * t + 0.7) + 0.01 * np.sin(2 * np.pi * 987.0 * t)
        quiet = v3._quiet_mask_own(L) & v3._quiet_mask_own(R)
        for ratio in (1.2, 0.8):
            T = int(round(n * ratio))
            pL = v1.plan_events_v1(L, T, profile="fast", quiet_mask=quiet)
            base_R = v1.plan_events_v1(R, T, profile="fast", quiet_mask=quiet)
            pR, locked, why = v3.plan_right_from_left(
                R, pL, quiet_mask=quiet, profile="fast")
            self.assertTrue(locked, why)
            self.assertIsNone(why)
            self.assertEqual(pR["kind"], "insert" if T > n else "delete")
            # 右的锚点/周期 = 右自己的过零点自然周期，不平均、不用左周期。
            self.assertTrue(np.array_equal(pR["anchors"], base_R["anchors"]))
            self.assertTrue(np.array_equal(pR["periods"], base_R["periods"]))
            self.assertFalse(np.array_equal(pR["periods"], pL["periods"][:pR["periods"].size]))
            self.assertEqual(pR["periods"].dtype, base_R["periods"].dtype)
            # 与 docs 伪代码的独立参考实现逐项一致（Δ=S_L(b_j)−S_R；半周期阈值）。
            if T > n:
                ref = _ref_right_plan(pL, base_R, T, n)
                self.assertTrue(np.array_equal(pR["counts"], ref))
                # 触发依据是“相对左”的误差，所以与右独立 V1 的计划不同。
                self.assertFalse(np.array_equal(pR["counts"], base_R["counts"]))
                self.assertEqual(
                    pR["natural_len"],
                    n + int(np.sum(pR["counts"] * pR["periods"]))
                    + int(pR["raw_zero_inserted"]))
                self.assertEqual(pR["trigger_reference"],
                                 "v3_relative_left_time_error")
            else:
                ref = _ref_right_plan(pL, base_R, T, n)
                self.assertTrue(np.array_equal(pR["skip"], ref))
                self.assertFalse(np.array_equal(pR["skip"], base_R["skip"]))
                # 删除一个周期后必须跳过下一个候选锚点（与 V1 删除分支同）。
                sk = np.flatnonzero(pR["skip"])
                self.assertTrue(np.all(np.diff(sk) >= 2))
                self.assertEqual(
                    pR["natural_len"],
                    n - int(np.sum(pR["periods"][pR["skip"]]))
                    - int(pR["raw_deleted"]))

        # 若左计划没有任何事件（S_L≡0），右侧不应凭空插/删：Δ=0 永不触发，
        # 只剩 V1 的末端裁/补。这验证触发量确实是 S_L−S_R，而不是右独立累计误差。
        T = int(round(n * 1.2))
        pL = v1.plan_events_v1(L, T, profile="fast", quiet_mask=quiet)
        base_R = v1.plan_events_v1(R, T, profile="fast", quiet_mask=quiet)
        pL_zero = dict(pL)
        pL_zero["counts"] = np.zeros_like(pL["counts"])
        pL_zero["gap_zero_insert"] = np.zeros_like(pL["gap_zero_insert"])
        pR0, locked0, _ = v3.plan_right_from_left(
            R, pL_zero, quiet_mask=quiet, profile="fast")
        self.assertTrue(locked0)
        self.assertEqual(int(pR0["counts"].sum()), 0)
        self.assertEqual(int(pR0["natural_len"]), n)

        T = int(round(n * 0.8))
        pL = v1.plan_events_v1(L, T, profile="fast", quiet_mask=quiet)
        pL_zero = dict(pL)
        pL_zero["skip"] = np.zeros_like(pL["skip"])
        pL_zero["gap_delete_len"] = np.zeros_like(pL["gap_delete_len"])
        pR0, locked0, _ = v3.plan_right_from_left(
            R, pL_zero, quiet_mask=quiet, profile="fast")
        self.assertTrue(locked0)
        self.assertFalse(bool(np.any(pR0["skip"])))
        self.assertEqual(int(pR0["natural_len"]), n)

    def test_band_joint_three_groups_stereo_insert_delete(self):
        fs = 48000
        n = 4800
        t = np.arange(n) / fs
        L = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1)
        cases = (("same_phase", L.copy(), "C"),
                 ("right_leads", 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1 + 0.9), "R"),
                 ("right_lags", 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1 - 0.9), "L"))
        for name, R, dom in cases:
            x = np.column_stack([L, R])
            for ratio in (1.2, 0.8):
                T = int(round(n * ratio))
                y, st = v3.stretch_band_v3_joint(
                    x, fs, T, 400.0, 500.0, profile="fast", return_stats=True)
                self.assertEqual(y.shape, (T, 2), (name, ratio))
                self.assertTrue(np.isfinite(y).all(), (name, ratio))
                self.assertGreater(float(np.max(np.abs(y))), 0.01, (name, ratio))
                self.assertEqual(len(st["groups"]), 3)
                dom_idx = {"L": 0, "C": 1, "R": 2}[dom]
                self.assertGreater(st["groups"][dom_idx]["weight_max"], 0.9,
                                   (name, ratio))
                for g in st["groups"]:
                    if g["weight_max"] == 0.0:
                        continue
                    self.assertTrue(g["locked"], (name, ratio, g))
                    self.assertEqual(g["left_plan_kind"],
                                     "insert" if T > n else "delete")
                    self.assertEqual(g["right_plan_kind"],
                                     "insert" if T > n else "delete")

    def test_unlocked_group_falls_back_to_v1_per_channel(self):
        fs = 48000
        n = 4800
        t = np.arange(n) / fs
        R = 0.2 * np.sin(2 * np.pi * 440.0 * t)
        x = np.column_stack([np.zeros(n), R])  # 左全零、右有声：单边静音回退
        for ratio in (1.2, 0.8):
            T = int(round(n * ratio))
            y, st = v3.stretch_band_v3_joint(
                x, fs, T, 400.0, 500.0, profile="fast", return_stats=True)
            self.assertEqual(y.shape, (T, 2))
            self.assertTrue(np.isfinite(y).all())
            self.assertTrue(np.all(y[:, 0] == 0.0))
            self.assertGreater(float(np.max(np.abs(y[:, 1]))), 0.01)
            cg = st["groups"][1]
            self.assertFalse(cg["locked"])
            self.assertIn("silence_all", cg["fallback_reason"])
            # 回退后右声道等价于 V1 单声道路径。
            exp = v1.stretch_band_v1(R, T, dither_seed=v1.V1_DITHER_SEED + 1,
                                    profile="fast")
            self.assertTrue(np.array_equal(y[:, 1], exp))

    def test_shift_timeline_gap_delete_at_gap_delete_start(self):
        """长静音平台删除：S_L 在 gap_delete_start 之前不提前计负，过了才计入 -len。

        回归点：_shift_events 的 delete 分支曾用 gap_starts（静音段起点）当删除时间，
        而 v1._assemble_plan_v1 实际从 plan["gap_delete_start"] 开始删静音样本。
        insert 的 gap_zero 仍按 gap_starts 生效（零样本写在平台起点）。
        """
        fs = 48000
        n = 48000
        t = np.arange(n) / fs
        tone = 0.2 * np.sin(2 * np.pi * 440.0 * t)
        x = np.zeros(n)
        x[:14400] = tone[:14400]
        x[33600:] = tone[33600:]

        # ---- 删除（R<1）：长静音平台内部末尾有一段 gap_delete ----
        T = int(round(0.8 * n))
        plan = v1.plan_events_v1(x, T, profile="fast")
        self.assertEqual(plan["kind"], "delete")
        self.assertEqual(plan["silence_gap_count"], 1)
        gd = int(plan["gap_delete_len"][0])
        gs = int(plan["gap_starts"][0])
        ge = int(plan["gap_ends"][0])
        gds = int(plan["gap_delete_start"][0])
        self.assertGreater(gd, 0)
        self.assertLess(gs, gds)
        self.assertLess(gds, ge)
        tl = v3._ShiftTimeline(plan)
        s_before = tl.before(gds)          # 严格早于 gap_delete_start：不含这笔删除
        self.assertEqual(tl.before(gds + 1) - s_before, -gd)  # 过了它就计入 -gd
        # 从平台起点到 gap_delete_start 之间：不提前计负（旧 bug 在 gs 就计负）。
        self.assertEqual(tl.before(gs + 1), s_before)
        self.assertEqual(tl.before(gds - 1), s_before)
        pos, amt = v3._shift_events(plan)
        at_gds = pos == gds
        self.assertEqual(int(amt[at_gds].sum()), -gd)  # gap 删除事件定位在 gds
        # 实际装配仍能跑：输出长 T、有限（删的是平台里那段静音样本）。
        y = v1._assemble_plan_v1(x, plan)
        self.assertEqual(y.shape, (T,))
        self.assertTrue(np.isfinite(y).all())

        # ---- 插入（R>1）：gap_zero 仍按 gap_starts 生效（平台起点写零） ----
        T = int(round(1.2 * n))
        plan_i = v1.plan_events_v1(x, T, profile="fast")
        self.assertEqual(plan_i["kind"], "insert")
        gz = int(plan_i["gap_zero_insert"][0])
        gs_i = int(plan_i["gap_starts"][0])
        self.assertGreater(gz, 0)
        tli = v3._ShiftTimeline(plan_i)
        self.assertEqual(tli.before(gs_i), tli.before(gs_i + 1) - gz)
        pos_i, amt_i = v3._shift_events(plan_i)
        self.assertEqual(int(amt_i[pos_i == gs_i].sum()), gz)

        # 合成最小计划：只有一笔 gap 删除时，位置就是 gap_delete_start；
        # 在 gap_starts（平台起点）附近不应看到负位移。
        synth = {
            "kind": "delete",
            "anchors": np.empty(0, dtype=np.int64),
            "periods": np.empty(0, dtype=np.int64),
            "skip": np.zeros(0, dtype=bool),
            "gap_delete_len": np.array([88], dtype=np.int64),
            "gap_starts": np.array([500], dtype=np.int64),
            "gap_delete_start": np.array([700], dtype=np.int64),
        }
        ts = v3._ShiftTimeline(synth)
        self.assertEqual(ts.before(500), 0)
        self.assertEqual(ts.before(700), 0)
        self.assertEqual(ts.before(701), -88)

        # 合成最小计划：只有一笔 gap 补零时，按 gap_starts 生效。
        synth_i = {
            "kind": "insert",
            "anchors": np.empty(0, dtype=np.int64),
            "periods": np.empty(0, dtype=np.int64),
            "counts": np.zeros(0, dtype=np.int64),
            "gap_zero_insert": np.array([77], dtype=np.int64),
            "gap_starts": np.array([500], dtype=np.int64),
        }
        tsi = v3._ShiftTimeline(synth_i)
        self.assertEqual(tsi.before(500), 0)
        self.assertEqual(tsi.before(501), 77)

    def test_components_and_process_wav_smoke_and_patch_restored(self):
        fs = 48000
        n = 6000  # 0.125 s
        t = np.arange(n) / fs
        L = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1) + 0.05 * np.sin(2 * np.pi * 1234.0 * t)
        R = 0.18 * np.sin(2 * np.pi * 440.0 * t + 0.1 + 0.6) + 0.05 * np.sin(2 * np.pi * 1234.0 * t + 0.4)
        x = np.stack([L, R], axis=1)
        orig_joint = v19.stretch_band_v19_joint
        orig_v1_joint = v1.stretch_band_v1_joint
        orig_std = v20.V20_CORE_BAND_TARGET_FS
        orig_ratio = v1.V1_CORE_ADMISSION_RATIO
        for ratio in (1.2, 0.8):
            T = int(round(n * ratio))
            hi, lo = v3.stretch_signal_v3_components(
                x, fs, T, verbose=False, workers=2, profile="fast",
                theta=0.5, smoothing=0.2, low_energy_rel=1e-3)
            self.assertEqual(hi.shape, (T, 2))
            self.assertEqual(lo.shape, (T, 2))
            self.assertTrue(np.isfinite(hi).all())
            self.assertTrue(np.isfinite(lo).all())
            self.assertGreater(float(np.max(np.abs(hi))), 0.0)
            self.assertIs(v19.stretch_band_v19_joint, orig_joint)
            self.assertIs(v1.stretch_band_v1_joint, orig_v1_joint)
            self.assertIs(v20.V20_CORE_BAND_TARGET_FS, orig_std)
            self.assertEqual(v1.V1_CORE_ADMISSION_RATIO, orig_ratio)

        with tempfile.TemporaryDirectory() as td:
            inp = os.path.join(td, "v3_in.wav")
            sf.write(inp, x, fs, subtype="PCM_24")
            for ratio in (1.2, 0.8):
                out = os.path.join(td, "v3_out_%s.flac" % ratio)
                T = int(round(n * ratio))
                info = v3.process_wav(inp, out, ratio=ratio, pitch_semitones=0.0,
                                      verbose=False, output_format="flac",
                                      profile="fast", theta=0.5, smoothing=0.2,
                                      low_energy_rel=1e-3)
                y, sr = sf.read(out, dtype="float64", always_2d=True)
                self.assertEqual(sr, fs)
                self.assertEqual(y.shape, (T, 2))
                self.assertTrue(np.isfinite(y).all())
                self.assertGreater(float(np.sqrt(np.mean(y * y))), 0.01)
                self.assertEqual(info.get("version"), "V3")
                self.assertEqual(info.get("algorithm_label"), "V3")
                self.assertEqual(info.get("device"), "cpu_v3")
                self.assertEqual(info.get("event_core"), "v3")
                self.assertTrue(info.get("stereo_linked"))
                self.assertEqual(info.get("profile"), "fast")
                self.assertAlmostEqual(info.get("v3_theta"), 0.5)
                self.assertAlmostEqual(info.get("v3_smoothing"), 0.2)
                self.assertEqual(info.get("dither_mode"), "off")
                self.assertIs(v19.stretch_band_v19_joint, orig_joint)
                self.assertIs(v1.stretch_band_v1_joint, orig_v1_joint)
                self.assertIs(v20.V20_CORE_BAND_TARGET_FS, orig_std)
                self.assertEqual(v1.V1_CORE_ADMISSION_RATIO, orig_ratio)
                # 默认 V1 入口仍是自己的实现（没有被 V3 上下文替换后残留）。
                y1 = v1.stretch_band_v1(L[:2400], int(round(1.2 * 2400)),
                                        dither_seed=v1.V1_DITHER_SEED)
                p1 = v1.plan_events_v1(L[:2400], int(round(1.2 * 2400)),
                                       dither_seed=v1.V1_DITHER_SEED)
                self.assertTrue(np.array_equal(
                    y1, v1._assemble_plan_v1(L[:2400], p1)))


if __name__ == "__main__":
    unittest.main()
