"""桌面界面真实端到端（offscreen，不 mock 后端）。

用真实 QProcess 调 ``-m noodle_stretcher.core.v1``（默认分派到 V2-frac 标准线路），短样本与直接
``v2_frac.process_wav`` 的 PCM 对比，并覆盖旧控件消失、opus/aac 直出、
长输入取消清理、后端失败与坏输入。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

# 必须在 import PySide6 / studio 之前设定：offscreen 且关闭启动时的果冻动画。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["NOODLE_STRETCHER_JELLY"] = "0"

import av
import numpy as np
import soundfile as sf
from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from noodle_stretcher.core import v1, v2_frac
from noodle_stretcher.ui import studio
from noodle_stretcher.ui.studio import StretchStudioWindow


def _pump(app, pred, timeout=180.0):
    """跑事件循环直到 pred() 为真或超时（让 QProcess 的信号被派发）。"""
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return False


def _make_tone(path: Path, seconds: float, sr: int = 44100, ch: int = 2):
    n = int(sr * seconds)
    t = np.arange(n, dtype=np.float64) / sr
    x = (0.2 * np.sin(2.0 * np.pi * 440.0 * t) +
         0.05 * np.sin(2.0 * np.pi * 1318.5 * t)).astype("float32")
    sf.write(str(path), np.stack([x] * ch, axis=1), sr, subtype="PCM_16")


def _decode_pcm(path: Path) -> np.ndarray:
    """PyAV 解码成 (samples, channels) float32（opus/aac 容器用）。"""
    with av.open(str(path)) as container:
        frames = list(container.decode(container.streams.audio[0]))
    if not frames:
        return np.zeros((0, 0), dtype=np.float32)
    arr = np.concatenate([f.to_ndarray() for f in frames],
                         axis=1 if frames[0].to_ndarray().ndim == 2 else 0)
    if arr.ndim == 2 and arr.shape[0] <= 2 and arr.shape[1] > arr.shape[0]:
        arr = arr.T
    return arr


class UiV1IntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_home = (os.environ.get("USERPROFILE"), os.environ.get("HOME"))
        cls._tmp = tempfile.TemporaryDirectory(prefix="noodle_ui_v1_test_")
        cls.tmpdir = Path(cls._tmp.name)
        # 窗口构造会按 Path.home() 建默认输出目录；隔离到临时目录。
        os.environ["USERPROFILE"] = str(cls.tmpdir)
        os.environ["HOME"] = str(cls.tmpdir)
        cls.app = QApplication.instance() or QApplication([])

        cls.wav = cls.tmpdir / "tone_05s.wav"
        _make_tone(cls.wav, 0.5)
        cls.opus = cls.tmpdir / "tone_05s.opus"
        v2_frac.process_wav(str(cls.wav), str(cls.opus), ratio=1.0, pitch_semitones=0.0,
                            verbose=False, output_format="opus", profile="fast")
        cls.wav50 = cls.tmpdir / "tone_50s.wav"
        _make_tone(cls.wav50, 50.0)
        cls.wav3 = cls.tmpdir / "three_channel.wav"
        _make_tone(cls.wav3, 0.3, ch=3)
        cls.bad = cls.tmpdir / "bad.wav"
        cls.bad.write_bytes(b"this is not a real wav file")
        cls.txt = cls.tmpdir / "note.txt"
        cls.txt.write_text("x", encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        for key, old in zip(("USERPROFILE", "HOME"), cls._saved_home):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old

    def _new_window(self, name: str):
        out = self.tmpdir / ("out_" + name)
        out.mkdir(exist_ok=True)
        w = StretchStudioWindow()
        w.output_edit.setText(str(out))
        w._on_output_edited()
        return w, out

    def _close(self, w):
        if w._running:
            w.interrupt_processing()
            _pump(self.app, lambda: not w._running, 30.0)
        w.close()
        w.deleteLater()
        self.app.processEvents()

    def _start(self, w, wav: Path, profile: str, fmt: str):
        w.add_files([str(wav)])
        w.quality_combo.setCurrentIndex(w.quality_combo.findData(profile))
        w.format_combo.setCurrentIndex(w.format_combo.findData(fmt))
        w.zoom_spin.setValue(1.2)
        w.pitch_spin.setValue(0.0)
        w.start_processing()
        return w._process

    def _assert_v1_args(self, proc, wav: Path, profile: str, fmt: str):
        self.assertIsNotNone(proc)
        args = list(proc.arguments())
        self.assertEqual(Path(proc.program()).name.lower(),
                         Path(sys.executable).name.lower())
        self.assertIn("-m", args)
        self.assertEqual(args[args.index("-m") + 1], "noodle_stretcher.core.v1")
        self.assertEqual(args[args.index("--profile") + 1], profile)
        self.assertEqual(args[args.index("--output-format") + 1], fmt)
        self.assertIn(str(wav), args)
        for bad in ("--decomp-mode", "--long-mode", "--gpu-reset",
                    "--backend-v20", "--backend-lab", "--export-audio"):
            self.assertNotIn(bad, args)
        self.assertFalse(any(("gpu.gpu2pipe" in a) or ("core.v20" in a) for a in args))
        return args

    # ------------------------------------------------------------------ static
    def test_01_no_legacy_controls(self):
        w, _ = self._new_window("controls")
        try:
            self.assertFalse(hasattr(w, "device_switch"))
            self.assertFalse(hasattr(w, "device_note"))
            self.assertFalse(hasattr(studio, "DeviceSwitch"))
            btns = [b.text() for b in w.findChildren(QPushButton)]
            self.assertNotIn("CPU", btns)
            self.assertNotIn("GPU", btns)
            blob = " ".join(
                [l.text() for l in w.findChildren(QLabel)] +
                [x.toolTip() for x in w.findChildren(QWidget)] +
                [w.windowTitle()])
            for bad in ("V17", "V20", "V21", "gpu2pipe", "GPU", "CUDA", "运算设备"):
                self.assertNotIn(bad, blob)
            self.assertEqual(
                [w.quality_combo.itemData(i) for i in range(w.quality_combo.count())],
                ["standard", "fast"])
            self.assertEqual(
                [w.quality_combo.itemText(i) for i in range(w.quality_combo.count())],
                ["标准", "快速"])
            self.assertEqual(
                [w.format_combo.itemData(i) for i in range(w.format_combo.count())],
                ["flac", "opus", "aac"])
            all_text = blob + " " + " ".join(
                w.quality_combo.itemText(i) for i in range(w.quality_combo.count()))
            for bad in ("准入", "活动带", "0.11", "0.16", "±0.1", "时间误差", "抖动"):
                self.assertNotIn(bad, all_text)
            self.assertEqual(
                sum(1 for l in w.findChildren(QLabel) if "本地处理" in l.text()), 1)
            self.assertEqual(studio.APP_VERSION, "v1.5.1")
            self.assertIn("v1.5.1", w.windowTitle())
            self.assertEqual(w._run_engine, "v1")
        finally:
            self._close(w)

    # ------------------------------------------------------------------ e2e
    def _flac_e2e(self, profile: str, name: str, tag: str):
        w, out = self._new_window(name)
        try:
            proc = self._start(w, self.wav, profile, "flac")
            self._assert_v1_args(proc, self.wav, profile, "flac")
            self.assertTrue(_pump(self.app, lambda: not w._running, 180.0),
                            "UI 未在超时内结束")
            self.assertEqual((w._done, w._failed), (1, []))
            self.assertIn("全部完成", w.status_label._full)
            self.assertEqual(w._run_engine, "v1")
            self.assertEqual(len(w.findChildren(QProcess)), 1)  # 没有第二次 UI 转码
            outs = list(out.glob("*.flac"))
            self.assertEqual(len(outs), 1, [p.name for p in out.iterdir()])
            self.assertIn("_" + tag + "_", outs[0].name)
            self.assertEqual([p.name for p in out.iterdir()], [outs[0].name])
            ref = self.tmpdir / ("ref_" + name + ".flac")
            v2_frac.process_wav(str(self.wav), str(ref), ratio=1.2, pitch_semitones=0.0,
                                verbose=False, output_format="flac", profile=profile)
            a, _ = sf.read(str(outs[0]), dtype="int32")
            b, _ = sf.read(str(ref), dtype="int32")
            self.assertTrue(np.array_equal(a, b))
        finally:
            self._close(w)

    def test_02_standard_flac_e2e_matches_direct_v1(self):
        self._flac_e2e("standard", "std", "V1")

    def test_03_fast_flac_e2e_matches_direct_v1(self):
        self._flac_e2e("fast", "fast", "V1fast")

    def test_04_direct_opus_and_aac_e2e(self):
        for fmt, suffix in (("opus", ".opus"), ("aac", ".m4a")):
            with self.subTest(fmt=fmt):
                w, out = self._new_window("lossy_" + fmt)
                try:
                    proc = self._start(w, self.wav, "fast", fmt)
                    self._assert_v1_args(proc, self.wav, "fast", fmt)
                    self.assertTrue(_pump(self.app, lambda: not w._running, 180.0),
                                    "UI 未在超时内结束")
                    self.assertEqual((w._done, w._failed), (1, []))
                    self.assertEqual(len(w.findChildren(QProcess)), 1)
                    files = list(out.iterdir())
                    self.assertEqual(len(files), 1, [p.name for p in files])
                    outfile = files[0]
                    self.assertEqual(outfile.suffix, suffix)
                    self.assertIn("_V1fast_", outfile.name)
                    # 直出：输出目录不存在多余 FLAC 母版。
                    self.assertEqual(list(out.glob("*.flac")), [])
                    ref = self.tmpdir / ("ref_" + fmt + suffix)
                    v2_frac.process_wav(str(self.wav), str(ref), ratio=1.2,
                                        pitch_semitones=0.0, verbose=False,
                                        output_format=fmt, profile="fast")
                    a = _decode_pcm(outfile)
                    b = _decode_pcm(ref)
                    self.assertEqual(a.shape, b.shape)
                    self.assertTrue(np.array_equal(a, b))
                finally:
                    self._close(w)

    # ------------------------------------------------------------------ cancel
    def test_05_cancel_long_input_leaves_no_new_spool(self):
        w, out = self._new_window("cancel")
        pre = out / ".noodle_v20_preexisting.f32"
        pre.write_bytes(b"keep-me")
        pre_stream = out / ".noodle_v21_stream_preexisting.f32"
        pre_stream.write_bytes(b"keep-me-too")
        pre_names = {pre.name, pre_stream.name}
        try:
            proc = self._start(w, self.wav50, "fast", "flac")
            self._assert_v1_args(proc, self.wav50, "fast", "flac")
            # V1 现在走 v18 的 chunked_stream 路径，spool 是 .noodle_v21_stream_*；
            # 同时兼容旧的 .noodle_v20_* 前缀。50s 在 ratio 1.2 下会进入分块。
            saw_spool = _pump(
                self.app,
                lambda: any(
                    (p.name.startswith(".noodle_v20_") or
                     p.name.startswith(".noodle_v21_stream_")) and
                    p.name not in pre_names for p in out.iterdir()),
                60.0)
            self.assertTrue(saw_spool, "50s fast 未进入 chunked spool 路径")
            self.assertTrue(_pump(self.app, lambda: w._run_chunk_total > 0, 5.0),
                            "界面没有收到分块进度")
            self.assertIn("块处理中", w.status_label._full)
            self.assertTrue(w._running)
            w.interrupt_processing()
            self.assertTrue(_pump(self.app, lambda: not w._running, 60.0),
                            "取消后 UI 未结束")
            self.assertEqual(w._done, 0)
            self.assertEqual(w._failed, [])
            self.assertIn("已中断", w.status_label._full)
            self.assertIsNone(w._tempdir)
            # 本次新增的 spool / 半成品全部清掉；运行前已有的文件必须保留。
            self.assertEqual(sorted(p.name for p in out.iterdir()),
                             sorted(pre_names))
            self.assertEqual(pre.read_bytes(), b"keep-me")
            self.assertEqual(pre_stream.read_bytes(), b"keep-me-too")
        finally:
            self._close(w)

    # ------------------------------------------------------------------ output
    def test_08_default_output_is_next_to_source(self):
        srcdir = self.tmpdir / "auto_src"
        srcdir.mkdir(exist_ok=True)
        src = srcdir / "auto_tone.wav"
        _make_tone(src, 0.3)
        w = StretchStudioWindow()
        try:
            self.assertTrue(w._output_auto)
            self.assertEqual(w.output_edit.text(), "")
            self.assertEqual(w.output_edit.placeholderText(), "（默认）原始文件夹")
            w.add_files([str(src)])
            self.assertEqual(Path(w.output_edit.text()), srcdir)
            self.assertFalse(w._auto_output_fallback)
            w.quality_combo.setCurrentIndex(w.quality_combo.findData("fast"))
            w.start_processing()
            self.assertTrue(_pump(self.app, lambda: not w._running, 120.0))
            self.assertEqual((w._done, w._failed), (1, []))
            outs = list(srcdir.glob("auto_tone_V1fast_*.flac"))
            self.assertEqual(len(outs), 1)
            self.assertEqual(list(srcdir.glob(".noodle*")), [])
        finally:
            self._close(w)
            for p in srcdir.glob("auto_tone_V1fast_*.flac"):
                p.unlink()

    def test_09_auto_output_falls_back_when_source_unwritable(self):
        srcdir = self.tmpdir / "auto_blocked_src"
        srcdir.mkdir(exist_ok=True)
        src = srcdir / "blocked_tone.wav"
        _make_tone(src, 0.3)
        fallback = self.tmpdir / "auto_fallback_out"
        w = StretchStudioWindow()
        try:
            with patch.object(
                    studio, "_directory_is_writable",
                    side_effect=lambda p: Path(p).resolve() == fallback.resolve()), \
                    patch.object(studio, "V1_FALLBACK_OUTPUT_DIR", fallback):
                w.add_files([str(src)])
                self.assertTrue(w._output_auto)
                self.assertTrue(w._auto_output_fallback)
                self.assertEqual(Path(w.output_edit.text()).resolve(), fallback.resolve())
            self.assertIn("源目录不可写", w.status_label._full)
            self.assertIn("回退", w.status_label._full)
            self.assertTrue(fallback.is_dir())
        finally:
            self._close(w)

    def test_10_unwritable_output_rejected_without_tempdir_hang(self):
        out = self.tmpdir / "blocked_out"
        out.mkdir(exist_ok=True)
        w = StretchStudioWindow()
        try:
            with patch.object(studio, "_directory_is_writable", return_value=False), \
                    patch.object(studio.tempfile, "TemporaryDirectory",
                                 side_effect=AssertionError("unwritable output must not enter tempfile retry")):
                w.output_edit.setText(str(out))
                w._on_output_edited()
                self.assertIn("输出目录不可写", w.status_label._full)
                w.add_files([str(self.wav)])
                self.assertFalse(w._output_auto)
                w.start_processing()
                self.assertFalse(w._running)
                self.assertIsNone(w._process)
                self.assertIsNone(w._tempdir)
                self.assertIn("输出目录不可写", w.status_label._full)
        finally:
            self._close(w)

    def test_11_opus_input_e2e(self):
        w, out = self._new_window("opus_in")
        try:
            self.assertIn(".opus", studio.SUPPORTED_EXT)
            w.add_files([str(self.opus)])
            self.assertEqual(len(w._rows), 1)
            self.assertEqual(w._rows[0].path, self.opus)
            self.assertIsNotNone(w._rows[0].meta.duration)
            proc = self._start(w, self.opus, "fast", "flac")
            self._assert_v1_args(proc, self.opus, "fast", "flac")
            self.assertTrue(_pump(self.app, lambda: not w._running, 120.0))
            self.assertEqual((w._done, w._failed), (1, []))
            outs = list(out.glob("*.flac"))
            self.assertEqual(len(outs), 1)
            ref = self.tmpdir / "ref_opus_in.flac"
            v2_frac.process_wav(str(self.opus), str(ref), ratio=1.2, pitch_semitones=0.0,
                                verbose=False, output_format="flac", profile="fast")
            a, _ = sf.read(str(outs[0]), dtype="int32")
            b, _ = sf.read(str(ref), dtype="int32")
            self.assertTrue(np.array_equal(a, b))
        finally:
            self._close(w)
            for p in out.glob("*.flac"):
                p.unlink()

    # ------------------------------------------------------------------ errors
    def test_06_backend_failure_three_channel(self):
        w, out = self._new_window("fail3")
        try:
            proc = self._start(w, self.wav3, "fast", "flac")
            self.assertIsNotNone(proc)
            self.assertTrue(_pump(self.app, lambda: not w._running, 120.0),
                            "3 声道后端失败后 UI 未结束")
            self.assertEqual(w._done, 0)
            self.assertEqual(len(w._failed), 1)
            self.assertIn("three_channel", w._failed[0])
            self.assertIn("失败 1 个文件", w.status_label._full)
            self.assertEqual(list(out.iterdir()), [])
            self.assertIsNone(w._process)
        finally:
            self._close(w)

    def test_07_bad_input_blocked_without_process(self):
        w, _ = self._new_window("bad")
        try:
            w.add_files([str(self.bad)])
            self.assertEqual(len(w._rows), 1)
            self.assertFalse(w._disk_guard_ok)
            self.assertIn("无法读取", w.disk_label._full)
            self.assertFalse(w.start_btn.isEnabled())
            w.start_processing()
            self.assertFalse(w._running)
            self.assertIsNone(w._process)
            self.assertIn("无法读取", w.status_label._full)
            # 不支持的扩展名被跳过并提示。
            w.add_files([str(self.txt)])
            self.assertIn("没有添加新文件", w.status_label._full)
            self.assertEqual(len(w._rows), 1)
        finally:
            self._close(w)


if __name__ == "__main__":
    unittest.main()
