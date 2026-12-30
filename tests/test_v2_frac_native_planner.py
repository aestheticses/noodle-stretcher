"""AOT native insert/delete planner (GPU path only) vs pure-Python reference."""
import importlib.util
import unittest

import numpy as np

from noodle_stretcher.core import v1
from noodle_stretcher.core import v2_frac as vf
from noodle_stretcher.gpu import planner_native

HAS_NATIVE = planner_native.get_insert_accelerator() is not None
HAS_TORCH_CUDA = False
if importlib.util.find_spec("torch") is not None:
    import torch
    HAS_TORCH_CUDA = bool(torch.cuda.is_available())


def _signal(with_gap=False):
    fs = 8000
    n = int(fs * 0.8)
    t = np.arange(n, dtype=np.float64) / fs
    rng = np.random.default_rng(20261228)
    x = (0.3 * np.sin(2 * np.pi * 220.25 * t)
         + 0.12 * np.sin(2 * np.pi * 440.5 * t + 0.4)
         + 0.004 * rng.standard_normal(n))
    qmask = None
    if with_gap:
        a = n // 4
        b = a + n // 15
        x[a:b] = 0.0
        qmask = np.zeros(n, dtype=bool)
        qmask[a:b] = True
    return x, qmask


def _mapping_plan(N, T, anchors, ends, skip,
                  gap_delete_start=(), gap_delete_len=()):
    return {
        "kind": "delete",
        "N": np.int64(N),
        "T": np.int64(T),
        "anchors": np.asarray(anchors, dtype=np.float64),
        "ends": np.asarray(ends, dtype=np.float64),
        "skip": np.asarray(skip, dtype=bool),
        "gap_delete_start": np.asarray(gap_delete_start, dtype=np.int64),
        "gap_delete_len": np.asarray(gap_delete_len, dtype=np.int64),
    }


@unittest.skipUnless(HAS_NATIVE, "native planner DLL not built")
class NativePlannerReferenceTest(unittest.TestCase):
    def _assert_plans_equal(self, accel, **kw):
        x, qmask = _signal(with_gap=kw.pop("with_gap"))
        T = int(round(1.2 * x.size))
        p_ref = vf.plan_events_frac_v2(
            x, T, quiet_mask=qmask, period_denom=16, insert_accel=None, **kw)
        p_nat = vf.plan_events_frac_v2(
            x, T, quiet_mask=qmask, period_denom=16,
            insert_accel=accel, **kw)
        self.assertEqual(p_ref["kind"], "insert")
        self.assertEqual(p_nat["kind"], "insert")
        self.assertTrue(np.array_equal(p_ref["counts"], p_nat["counts"]))
        self.assertTrue(np.array_equal(
            p_ref["gap_zero_insert"], p_nat["gap_zero_insert"]))
        self.assertTrue(np.array_equal(
            p_ref["anchors"], p_nat["anchors"]))
        self.assertTrue(np.array_equal(
            p_ref["periods"], p_nat["periods"]))
        self.assertEqual(float(p_ref["inserted"]), float(p_nat["inserted"]))
        self.assertEqual(int(p_ref["raw_zero_inserted"]),
                         int(p_nat["raw_zero_inserted"]))
        self.assertEqual(float(p_ref["natural_len"]),
                         float(p_nat["natural_len"]))

    def test_default_insert_with_and_without_gap(self):
        accel = planner_native.get_insert_accelerator()
        self._assert_plans_equal(accel, with_gap=False, profile="veryslow")
        self._assert_plans_equal(accel, with_gap=True, profile="veryslow")

    def test_generic_zero_sign_and_dither_paths(self):
        accel = planner_native.get_insert_accelerator()
        rule = v1.V1_TRIGGER_RULE
        mode = v1.V1_DITHER_MODE
        amp = v1.V1_DITHER_AMPLITUDE
        try:
            v1.V1_TRIGGER_RULE = "zero_sign"
            v1.V1_DITHER_MODE = "uniform"
            v1.V1_DITHER_AMPLITUDE = 0.25
            self._assert_plans_equal(accel, with_gap=True, profile=None)
            v1.V1_TRIGGER_RULE = "half_period"
            self._assert_plans_equal(accel, with_gap=True, profile=None)
        finally:
            v1.V1_TRIGGER_RULE = rule
            v1.V1_DITHER_MODE = mode
            v1.V1_DITHER_AMPLITUDE = amp

    def test_cpu_default_does_not_pass_accelerator(self):
        # CPU branch is still the pure-Python reference; direct call without
        # insert_accel must not increment the GPU-planner counter.
        before = planner_native.get_counters()
        x, _ = _signal()
        vf.plan_events_frac_v2(x, int(round(1.2 * x.size)))
        self.assertEqual(planner_native.get_counters(), before)

    def _assert_delete_plans_equal(self, accel, ratio, **kw):
        with_gap = kw.pop("with_gap", True)
        x, qmask = _signal(with_gap=with_gap)
        T = int(round(ratio * x.size))
        p_ref = vf.plan_events_frac_v2(
            x, T, quiet_mask=qmask, period_denom=16, **kw)
        p_nat = vf.plan_events_frac_v2(
            x, T, quiet_mask=qmask, period_denom=16,
            delete_accel=accel, **kw)
        self.assertEqual(p_ref["kind"], "delete")
        self.assertEqual(p_nat["kind"], "delete")
        self.assertTrue(np.array_equal(p_ref["skip"], p_nat["skip"]))
        self.assertTrue(np.array_equal(
            p_ref["gap_delete_start"], p_nat["gap_delete_start"]))
        self.assertTrue(np.array_equal(
            p_ref["gap_delete_len"], p_nat["gap_delete_len"]))
        self.assertEqual(int(p_ref["skip_count"]), int(p_nat["skip_count"]))
        self.assertEqual(float(p_ref["removed"]), float(p_nat["removed"]))
        self.assertEqual(int(p_ref["raw_deleted"]),
                         int(p_nat["raw_deleted"]))
        self.assertEqual(float(p_ref["natural_len"]),
                         float(p_nat["natural_len"]))
        self.assertTrue(np.array_equal(
            p_ref["anchors"], p_nat["anchors"]))
        self.assertTrue(np.array_equal(
            p_ref["periods"], p_nat["periods"]))
        # The native path must actually have skipped periods / deleted gap
        # samples on these cases; otherwise the test would not exercise it.
        self.assertGreater(int(p_nat["skip_count"]), 0)
        if with_gap:
            self.assertGreater(int(p_nat["raw_deleted"]), 0)

    def test_delete_with_and_without_gap(self):
        accel = planner_native.get_delete_accelerator()
        self._assert_delete_plans_equal(
            accel, 0.92, with_gap=True, profile="veryslow")
        self._assert_delete_plans_equal(
            accel, 0.72, with_gap=True, profile="veryslow")
        self._assert_delete_plans_equal(
            accel, 0.92, with_gap=False, profile="veryslow")

    def test_delete_generic_zero_sign_and_dither_paths(self):
        accel = planner_native.get_delete_accelerator()
        rule = v1.V1_TRIGGER_RULE
        mode = v1.V1_DITHER_MODE
        amp = v1.V1_DITHER_AMPLITUDE
        try:
            v1.V1_TRIGGER_RULE = "zero_sign"
            v1.V1_DITHER_MODE = "uniform"
            v1.V1_DITHER_AMPLITUDE = 0.25
            self._assert_delete_plans_equal(
                accel, 0.92, with_gap=True, profile=None)
            v1.V1_TRIGGER_RULE = "half_period"
            self._assert_delete_plans_equal(
                accel, 0.92, with_gap=True, profile=None)
        finally:
            v1.V1_TRIGGER_RULE = rule
            v1.V1_DITHER_MODE = mode
            v1.V1_DITHER_AMPLITUDE = amp

    def test_cpu_default_delete_does_not_pass_accelerator(self):
        before = planner_native.get_counters()
        x, qmask = _signal(with_gap=True)
        vf.plan_events_frac_v2(x, int(round(0.92 * x.size)),
                               quiet_mask=qmask)
        self.assertEqual(planner_native.get_counters(), before)

    def _assert_delete_mapping_equal(self, plan, fade_enabled):
        accel = planner_native.get_delete_mapping_accelerator()
        self.assertIsNotNone(accel)
        q_ref, fades_ref = vf._build_mapping(plan, fade_enabled=fade_enabled)
        q_nat, fades_nat = accel(
            plan["N"], plan["T"], plan["anchors"], plan["ends"],
            plan["skip"], plan["gap_delete_start"], plan["gap_delete_len"],
            fade_enabled)
        self.assertEqual(q_ref.dtype, q_nat.dtype)
        self.assertEqual(q_ref.shape, q_nat.shape)
        # NaNs are expected on removed source positions; compare their
        # positions exactly and all remaining float32 bit patterns.
        self.assertTrue(np.array_equal(np.isnan(q_ref), np.isnan(q_nat)))
        ok = ~np.isnan(q_ref)
        self.assertTrue(np.array_equal(
            q_ref.view(np.uint32)[ok], q_nat.view(np.uint32)[ok]))
        fn0, fF, fdelta, fnext = fades_nat
        self.assertEqual(fn0.size, len(fades_ref))
        if fades_ref:
            arr = np.asarray(fades_ref, dtype=np.float64)
            self.assertTrue(np.array_equal(
                fn0, arr[:, 0].astype(np.int64)))
            self.assertTrue(np.array_equal(
                fF, arr[:, 1].astype(np.int64)))
            self.assertTrue(np.array_equal(
                fdelta, arr[:, 2].astype(np.float32)))
            self.assertTrue(np.array_equal(
                fnext, arr[:, 3].astype(np.float32)))
        else:
            self.assertEqual(fF.size, 0)
            self.assertEqual(fdelta.size, 0)
            self.assertEqual(fnext.size, 0)

    def test_delete_mapping_matches_python_reference(self):
        for with_gap, ratio in ((True, 0.92), (True, 0.72), (False, 0.92)):
            x, qmask = _signal(with_gap=with_gap)
            T = int(round(ratio * x.size))
            plan = vf.plan_events_frac_v2(
                x, T, quiet_mask=qmask, period_denom=16,
                profile="veryslow")
            self.assertEqual(plan["kind"], "delete")
            self._assert_delete_mapping_equal(plan, True)
            self._assert_delete_mapping_equal(plan, False)

    def test_delete_mapping_merge_overlap_and_gap(self):
        plan = _mapping_plan(
            1000, 600,
            [100.25, 200.0, 400.0, 450.0, 700.0],
            [220.5, 230.25, 460.0, 445.0, 800.0],
            [True, True, True, True, False],
            [210, 440, 900], [30, 15, 0])
        self._assert_delete_mapping_equal(plan, True)
        self._assert_delete_mapping_equal(plan, False)
        # Also cover unsorted anchors, adjacent intervals and a deletion
        # touching the natural end (no fade when e == N).
        plan2 = _mapping_plan(
            1000, 600,
            [500.0, 100.0, 300.0],
            [1000.0, 200.0, 300.0],
            [True, True, True],
            [190], [30])
        self._assert_delete_mapping_equal(plan2, True)
        self._assert_delete_mapping_equal(plan2, False)

    def test_delete_mapping_fade_round_half_even(self):
        # del_len / 4 = 2.5, 3.5, 1.5, 0.5 -> F = 2, 4, 2, 1 (no fade).
        plan = _mapping_plan(
            1000, 500,
            [100, 200, 300, 400],
            [110, 214, 306, 402],
            [True, True, True, True])
        self._assert_delete_mapping_equal(plan, True)
        _, fades = planner_native.get_delete_mapping_accelerator()(
            plan["N"], plan["T"], plan["anchors"], plan["ends"],
            plan["skip"], plan["gap_delete_start"], plan["gap_delete_len"],
            True)
        self.assertEqual(fades[1].tolist(), [2, 4, 2])

    def test_delete_mapping_empty_spans_and_fade_disabled(self):
        plan = _mapping_plan(1000, 600, [], [], [])
        self._assert_delete_mapping_equal(plan, True)
        self._assert_delete_mapping_equal(plan, False)
        plan2 = _mapping_plan(
            1000, 600, [100.5, 300.0], [150.5, 320.0],
            [True, True], [0], [10])
        self._assert_delete_mapping_equal(plan2, False)

    def test_delete_mapping_float32_index_above_2pow24(self):
        # NumPy's float32 arange and the C (float)n conversion must agree
        # once integer indices are no longer exactly representable.
        T = (1 << 24) + 64
        N = T + 5000
        plan = _mapping_plan(
            N, T,
            [100.25, float(1 << 24)],
            [200.75, float((1 << 24) + 230)],
            [True, True],
            [N - 300], [100])
        self._assert_delete_mapping_equal(plan, True)

    def test_delete_mapping_counter_and_reset(self):
        accel = planner_native.get_delete_mapping_accelerator()
        plan = _mapping_plan(
            1000, 500, [100.0], [150.0], [True])
        planner_native.reset_counters()
        accel(plan["N"], plan["T"], plan["anchors"], plan["ends"],
              plan["skip"], plan["gap_delete_start"], plan["gap_delete_len"],
              True)
        counts = planner_native.get_counters()
        self.assertEqual(counts["native_delete_mapping_calls"], 1)
        self.assertEqual(counts["native_insert_calls"], 0)
        self.assertEqual(counts["native_delete_calls"], 0)
        planner_native.reset_counters()
        self.assertEqual(planner_native.get_counters()[
            "native_delete_mapping_calls"], 0)
        with self.assertRaises(ValueError):
            accel(plan["N"], plan["T"], plan["anchors"],
                  plan["ends"][:0], plan["skip"],
                  plan["gap_delete_start"], plan["gap_delete_len"], True)


@unittest.skipUnless(HAS_NATIVE and HAS_TORCH_CUDA,
                     "native planner DLL or CUDA unavailable")
class NativePlannerGpuIntegrationTest(unittest.TestCase):
    def test_gpu_band_passes_accelerator(self):
        import torch
        from noodle_stretcher.gpu import v2frac_gpu  # noqa: F401
        # Small intentional insert band: the native call should be counted.
        x, _ = _signal()
        band = x.astype(np.float16)[:, None]
        planner_native.reset_counters()
        y = vf.stretch_band_v2_frac_joint(
            band, 8000, int(round(1.2 * band.shape[0])), 300, 700,
            profile="veryslow", device="gpu")
        self.assertEqual(y.shape, (int(round(1.2 * band.shape[0])), 1))
        self.assertGreater(
            planner_native.get_counters()["native_insert_calls"], 0)
        self.assertEqual(
            planner_native.get_counters()[
                "native_delete_mapping_calls"], 0)

    def test_gpu_band_passes_delete_accelerator(self):
        x, _ = _signal()
        band = x.astype(np.float16)[:, None]
        planner_native.reset_counters()
        y = vf.stretch_band_v2_frac_joint(
            band, 8000, int(round(0.92 * band.shape[0])), 300, 700,
            profile="veryslow", device="gpu")
        self.assertEqual(y.shape, (int(round(0.92 * band.shape[0])), 1))
        self.assertGreater(
            planner_native.get_counters()["native_delete_calls"], 0)
        self.assertGreater(
            planner_native.get_counters()[
                "native_delete_mapping_calls"], 0)


if __name__ == "__main__":
    unittest.main()
