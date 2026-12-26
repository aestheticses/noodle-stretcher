"""V1公共入口：CLI --backend-v1与run_backend接入；旧界面暂保留旧后端。"""
from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from noodle_stretcher import cli


class V1PublicEntryTest(unittest.TestCase):
    def test_backend_v1_dispatches_to_v1_module(self):
        with mock.patch("noodle_stretcher.core.v1.main", return_value=0) as m:
            rc = cli.main(["noodle", "--backend-v1", "in.wav", "out.flac",
                           "--ratio", "1.2", "--pitch", "0", "--profile", "fast"])
        self.assertEqual(rc, 0)
        m.assert_called_once_with(["in.wav", "out.flac", "--ratio", "1.2",
                                   "--pitch", "0", "--profile", "fast"])

    def test_legacy_backend_flags_still_keep_existing_ui_working(self):
        # 界面这一轮不改，仍使用旧V20/旧GPU入口；不得提前破坏。
        with mock.patch("noodle_stretcher.core.v20.main", return_value=0) as m:
            rc = cli.main(["noodle", "--backend-v20", "in.wav", "out.flac",
                           "--ratio", "1.2", "--pitch", "0", "--profile", "fast"])
        self.assertEqual(rc, 0)
        m.assert_called_once()

    def test_run_backend_bat_targets_v1(self):
        bat = Path(cli.__file__).resolve().parents[2] / "run_backend.bat"
        s = bat.read_text(encoding="utf-8")
        self.assertIn("-m noodle_stretcher.core.v1", s)
        self.assertNotIn("gpu.gpu2pipe", s)

    def test_v1_module_public_names(self):
        import noodle_stretcher.core.v1 as v1
        self.assertEqual(v1.V1_DITHER_AMPLITUDE, 0.1)
        self.assertEqual(v1.V1_DITHER_MODE, "uniform")
        self.assertEqual(v1.V1_TRIGGER_RULE, "half_period")
        self.assertEqual(v1.V1_CORE_ADMISSION_RATIO, 0.11)
        self.assertTrue(hasattr(v1, "plan_events_v1"))
        self.assertTrue(hasattr(v1, "stretch_band_v1"))
        self.assertTrue(hasattr(v1, "process_wav"))
        self.assertFalse(hasattr(v1, "plan_events_v21_free"))


if __name__ == "__main__":
    unittest.main()
