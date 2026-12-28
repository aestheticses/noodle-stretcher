"""GPU 独立版：专属界面、固定 GPU 参数与 GPU 命令行入口。"""
from __future__ import annotations

import io
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["NOODLE_STRETCHER_JELLY"] = "0"

import numpy as np
import soundfile as sf
from PySide6.QtWidgets import QApplication

from noodle_stretcher import cli_gpu
from noodle_stretcher.ui import studio
from noodle_stretcher.ui.studio_gpu import GpuStudioWindow


def _pump(app, pred, timeout=180.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return False


def _cuda_available():
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:
        return False


class GpuUiEditionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_home = (os.environ.get("USERPROFILE"), os.environ.get("HOME"))
        cls._tmp = tempfile.TemporaryDirectory(prefix="noodle_ui_gpu_test_")
        cls.tmpdir = Path(cls._tmp.name)
        os.environ["USERPROFILE"] = str(cls.tmpdir)
        os.environ["HOME"] = str(cls.tmpdir)
        cls.app = QApplication.instance() or QApplication([])
        cls.wav = cls.tmpdir / "tone_10s.wav"
        sr = 44100
        n = sr
        t = np.arange(n) / sr
        x = np.stack([0.1 * np.sin(2 * np.pi * 440 * t)] * 2, axis=1)
        sf.write(str(cls.wav), x, sr, subtype="PCM_16")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        for key, old in zip(("USERPROFILE", "HOME"), cls._saved_home):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old

    def setUp(self):
        studio.set_ui_language("zh")

    def tearDown(self):
        studio.set_ui_language("zh")

    def test_window_identity_and_quality_choice(self):
        w = GpuStudioWindow()
        try:
            self.assertEqual(w.windowTitle(), "音乐拉面师傅 GPU  v1.5.0")
            self.assertEqual(w.local_label.text(), "●  本地 GPU 处理")
            self.assertEqual(
                [w.quality_combo.itemData(i) for i in range(w.quality_combo.count())],
                ["veryslow"])
            self.assertEqual(
                [w.quality_combo.itemText(i) for i in range(w.quality_combo.count())],
                ["质量优先"])
            blob = " ".join([w.windowTitle(), w.local_label.text(),
                             w.quality_combo.toolTip(),
                             w.quality_combo.itemText(0)])
            for word in ("GPU", "CUDA", "veryslow"):
                self.assertIn(word, blob)
            studio.set_ui_language("en")
            w._apply_language()
            self.assertEqual(w.windowTitle(), "NOODLE STRETCHER GPU  v1.5.0")
            self.assertEqual(w.local_label.text(), "●  Local GPU processing")
            self.assertEqual(w.quality_combo.itemText(0), "Quality")
        finally:
            w.close()

    def test_job_arguments_force_gpu_veryslow(self):
        w = GpuStudioWindow()
        try:
            out = self.tmpdir / "out_args"
            out.mkdir(exist_ok=True)
            w.output_edit.setText(str(out))
            w._on_output_edited()
            w.add_files([str(self.wav)])
            w.quality_combo.setCurrentIndex(w.quality_combo.findData("veryslow"))
            w.zoom_spin.setValue(1.2)
            w.pitch_spin.setValue(0.0)
            w.start_processing()
            proc = w._process
            self.assertIsNotNone(proc)
            args = list(proc.arguments())
            self.assertEqual(args[args.index("--profile") + 1], "veryslow")
            self.assertEqual(args[args.index("--device") + 1], "gpu")
            self.assertEqual(args[args.index("--stereo-mode") + 1], "v2frac")
            self.assertEqual(w._output_algo_tag(), "GPU")
            self.assertTrue(_pump(self.app, lambda: not w._running, 30.0))
        finally:
            if w._running:
                w.interrupt_processing()
                _pump(self.app, lambda: not w._running, 30.0)
            w.close()

    @unittest.skipUnless(_cuda_available(), "CUDA unavailable; GPU e2e skipped")
    def test_gpu_end_to_end_creates_gpu_named_flac(self):
        w = GpuStudioWindow()
        try:
            out = self.tmpdir / "out_e2e"
            out.mkdir(exist_ok=True)
            w.output_edit.setText(str(out))
            w._on_output_edited()
            w.add_files([str(self.wav)])
            w.zoom_spin.setValue(1.2)
            w.pitch_spin.setValue(0.0)
            w.format_combo.setCurrentIndex(w.format_combo.findData("flac"))
            w.start_processing()
            self.assertTrue(_pump(self.app, lambda: not w._running, 180.0),
                            "GPU 界面未在超时内结束")
            self.assertEqual((w._done, w._failed), (1, []))
            self.assertIn("全部完成", w.status_label._full)
            outs = list(out.glob("*_GPU_*.flac"))
            self.assertEqual(len(outs), 1, [p.name for p in out.iterdir()])
            self.assertEqual([p.name for p in out.iterdir()], [outs[0].name])
            data, sr = sf.read(str(outs[0]), dtype="float32")
            self.assertEqual(sr, 44100)
            self.assertEqual(data.shape, (52920, 2))
            self.assertTrue(np.isfinite(data).all())
        finally:
            if w._running:
                w.interrupt_processing()
                _pump(self.app, lambda: not w._running, 30.0)
            w.close()


class GpuCliTest(unittest.TestCase):
    def test_help_and_version_are_gpu_branded(self):
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            cli_gpu.main(["--help"])
        self.assertEqual(cm.exception.code, 0)
        text = out.getvalue()
        for word in ("usage:", "GPU", "veryslow", "--ratio", "--pitch",
                     "--output-format"):
            self.assertIn(word, text)
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            cli_gpu.main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertIn("NOODLE STRETCHER GPU CLI 1.5.0", out.getvalue())

    def test_cli_forces_gpu_veryslow_and_rejects_cpu_or_fast(self):
        with mock.patch("noodle_stretcher.core.v2_frac.process_wav") as m:
            rc = cli_gpu.main(["in.wav", "out.flac", "--ratio", "0.8",
                               "--pitch", "-2.5", "--output-format", "aac",
                               "--profile", "standard"])
        self.assertEqual(rc, 0)
        m.assert_called_once_with(
            "in.wav", "out.flac", ratio=0.8, pitch_semitones=-2.5,
            verbose=True, output_format="aac", profile="veryslow", device="gpu")
        for args in (["in.wav", "out.flac", "--device", "cpu"],
                     ["in.wav", "out.flac", "--profile", "fast"],
                     ["in.wav", "out.flac", "--stereo-mode", "v1"]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    cli_gpu.main(args)
            self.assertEqual(cm.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
