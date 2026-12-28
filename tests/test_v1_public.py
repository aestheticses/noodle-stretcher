"""V1公共入口：CLI --backend-v1与run_backend接入；旧后端标志已移除。"""
from __future__ import annotations

import sys
import types
import unittest
import io
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from noodle_stretcher import cli


class V1PublicEntryTest(unittest.TestCase):
    def test_cpu_backend_flag_is_rejected_by_gpu_entry(self):
        buf = io.StringIO()
        with redirect_stderr(buf):
            rc = cli.main(["noodle", "--backend-v1", "in.wav", "out.flac",
                           "--ratio", "1.2", "--pitch", "0", "--profile", "fast"])
        self.assertEqual(rc, 2)
        self.assertIn("未知参数", buf.getvalue())

    def test_frozen_gpu_backend_flag_dispatches_to_core_v1(self):
        with mock.patch("noodle_stretcher.core.v1.main", return_value=0) as m:
            rc = cli.main(["noodle", "--gpu-backend", "in.wav", "out.flac",
                           "--profile", "veryslow", "--device", "gpu"])
        self.assertEqual(rc, 0)
        m.assert_called_once_with(["in.wav", "out.flac",
                                   "--profile", "veryslow", "--device", "gpu"])

    def test_legacy_backend_flags_are_rejected(self):
        # 旧公开标志全部移除；未知 -- 选项必须返回 2，且不能掉进界面启动。
        fake_ui = types.ModuleType("noodle_stretcher.ui.studio_gpu")
        fake_ui.main = mock.Mock(return_value=0)
        for flag in ("--backend", "--backend-v20", "--backend-lab", "--export-audio"):
            with self.subTest(flag=flag):
                with mock.patch.dict(sys.modules, {"noodle_stretcher.ui.studio_gpu": fake_ui}):
                    buf = io.StringIO()
                    with redirect_stderr(buf):
                        rc = cli.main(["noodle", flag, "in.wav", "out.flac"])
                self.assertEqual(rc, 2)
                self.assertIn("未知参数", buf.getvalue())
                fake_ui.main.assert_not_called()

    def test_unknown_cli_option_returns_2_without_ui(self):
        fake_ui = types.ModuleType("noodle_stretcher.ui.studio_gpu")
        fake_ui.main = mock.Mock(return_value=0)
        buf = io.StringIO()
        with mock.patch.dict(sys.modules, {"noodle_stretcher.ui.studio_gpu": fake_ui}):
            with redirect_stderr(buf):
                rc = cli.main(["noodle", "--no-such-flag", "in.wav", "out.flac"])
        self.assertEqual(rc, 2)
        self.assertIn("usage:", buf.getvalue().lower())
        fake_ui.main.assert_not_called()

    def test_direct_arguments_dispatch_to_gpu_cli(self):
        with mock.patch("noodle_stretcher.cli_gpu.main", return_value=0) as m:
            rc = cli.main(["noodle", "in.wav", "out.flac", "--profile", "fast"])
        self.assertEqual(rc, 0)
        m.assert_called_once_with(["in.wav", "out.flac", "--profile", "fast"])

    def test_no_args_dispatches_to_ui(self):
        fake_ui = types.ModuleType("noodle_stretcher.ui.studio_gpu")
        fake_ui.main = mock.Mock(return_value=7)
        with mock.patch.dict(sys.modules, {"noodle_stretcher.ui.studio_gpu": fake_ui}):
            rc = cli.main(["noodle"])
        self.assertEqual(rc, 7)
        fake_ui.main.assert_called_once_with(["noodle"])

    def test_run_backend_bat_targets_gpu_entry(self):
        bat = Path(cli.__file__).resolve().parents[2] / "run_backend.bat"
        s = bat.read_text(encoding="utf-8")
        self.assertIn("-m noodle_stretcher ", s + " ")
        self.assertNotIn("-m noodle_stretcher.core.v1", s)
        self.assertNotIn("gpu.gpu2pipe", s)

    def test_v1_module_public_names(self):
        import noodle_stretcher.core.v1 as v1
        self.assertEqual(v1.V1_DITHER_AMPLITUDE, 0.0)
        self.assertEqual(v1.V1_DITHER_MODE, "off")
        self.assertEqual(v1.V1_TRIGGER_RULE, "half_period")
        self.assertEqual(v1.V1_CORE_ADMISSION_RATIO, 0.16)
        self.assertTrue(hasattr(v1, "plan_events_v1"))
        self.assertTrue(hasattr(v1, "stretch_band_v1"))
        self.assertTrue(hasattr(v1, "process_wav"))
        self.assertFalse(hasattr(v1, "plan_events_v21_free"))


if __name__ == "__main__":
    unittest.main()
