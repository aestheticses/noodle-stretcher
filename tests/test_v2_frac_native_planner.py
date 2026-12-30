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


if __name__ == "__main__":
    unittest.main()
