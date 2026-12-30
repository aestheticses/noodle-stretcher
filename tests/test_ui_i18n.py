"""GUI 语言切换：单语界面、中文/ENGLISH 小方块与 v1.5.1 版本号。"""
from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path

# 必须在 import PySide6 / studio 之前设定：offscreen 且关闭启动果冻动画。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["NOODLE_STRETCHER_JELLY"] = "0"

import numpy as np
import soundfile as sf
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

from noodle_stretcher.ui import studio
from noodle_stretcher.ui.studio import BiButton, BiLabel, StretchStudioWindow


_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


class UiLanguageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_home = (os.environ.get("USERPROFILE"), os.environ.get("HOME"))
        cls._tmp = tempfile.TemporaryDirectory(prefix="noodle_ui_i18n_test_")
        cls.tmpdir = Path(cls._tmp.name)
        os.environ["USERPROFILE"] = str(cls.tmpdir)
        os.environ["HOME"] = str(cls.tmpdir)
        cls.app = QApplication.instance() or QApplication([])
        cls.wav = cls.tmpdir / "tone.wav"
        sr = 44100
        n = sr // 5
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

    def test_chinese_default_and_english_switch(self):
        w = StretchStudioWindow()
        try:
            self.assertEqual(studio.APP_VERSION, "v1.5.1")
            self.assertTrue(w.lang_zh.isChecked())
            self.assertFalse(w.lang_en.isChecked())
            self.assertEqual(w.windowTitle(), "音乐拉面师傅  v1.5.1")
            self.assertEqual(w.local_label.text(), "●  本地处理")
            self.assertEqual([w.quality_combo.itemData(i) for i in range(2)],
                             ["standard", "fast"])
            self.assertEqual([w.quality_combo.itemText(i) for i in range(2)],
                             ["标准", "快速"])
            self.assertEqual(w.output_edit.placeholderText(), "（默认）原始文件夹")
            self.assertEqual(w.status_label._full, "就绪  ·  添加音频后开始")

            w.add_files([str(self.wav)])
            self.assertIn("已添加 1 个文件", w.status_label._full)
            self.assertEqual(w.count_pill.text(), "1 个文件")
            self.assertIn("双声道", w._rows[0].meta_label.text())
            self.assertEqual(w.output_edit.text(), str(self.tmpdir))

            w.lang_en.click()
            self.assertEqual(studio.ui_language(), "en")
            self.assertFalse(w.lang_zh.isChecked())
            self.assertTrue(w.lang_en.isChecked())
            self.assertEqual(w.windowTitle(), "NOODLE STRETCHER  v1.5.1")
            self.assertEqual(w.local_label.text(), "●  Local processing")
            self.assertEqual([w.quality_combo.itemText(i) for i in range(2)],
                             ["Standard", "Fast"])
            self.assertEqual([w.quality_combo.itemData(i) for i in range(2)],
                             ["standard", "fast"])
            self.assertEqual([w.format_combo.itemText(i) for i in range(3)],
                             ["FLAC lossless", "Opus 220k", "AAC VBR"])
            self.assertEqual(w.output_edit.placeholderText(), "(default) source folder")
            self.assertIn("Writes next to the source file", w.output_edit.toolTip())
            self.assertEqual(w.count_pill.text(), "1 file")
            self.assertIn("Stereo", w._rows[0].meta_label.text())
            self.assertIn("Added 1 file(s)", w.status_label._full)
            self.assertIn("target length", w.ref_label._full)
            self.assertIn("Opus is lossy", w.format_combo.model().item(1).toolTip())
            self.assertGreaterEqual(w.quality_combo.width(), 140)

            # 英文模式下界面上不再出现中文（文件名/路径等用户数据除外）。
            for lab in w.findChildren(BiLabel):
                self.assertIsNone(_CJK.search(lab.current_text()), lab.current_text())
            for btn in w.findChildren(BiButton):
                self.assertIsNone(_CJK.search(btn.current_text()), btn.current_text())
            for lab in w.findChildren(QLabel):
                self.assertIsNone(_CJK.search(lab.text()), lab.text())
            for cb in w.findChildren(QComboBox):
                for i in range(cb.count()):
                    self.assertIsNone(_CJK.search(cb.itemText(i)), cb.itemText(i))
            for typ in (QWidget, QLabel, QPushButton, QLineEdit, QComboBox):
                for x in w.findChildren(typ):
                    self.assertIsNone(_CJK.search(x.toolTip()), x.toolTip())
            for x in w.findChildren(QLineEdit):
                self.assertIsNone(_CJK.search(x.placeholderText()), x.placeholderText())

            # 再点已选语言保持勾选；点中文切回单语中文。
            w.lang_en.click()
            self.assertEqual(studio.ui_language(), "en")
            self.assertTrue(w.lang_en.isChecked())
            w.lang_zh.click()
            self.assertEqual(studio.ui_language(), "zh")
            self.assertTrue(w.lang_zh.isChecked())
            self.assertFalse(w.lang_en.isChecked())
            self.assertEqual(w.windowTitle(), "音乐拉面师傅  v1.5.1")
            self.assertEqual(w.count_pill.text(), "1 个文件")
            self.assertIn("双声道", w._rows[0].meta_label.text())
            self.assertIn("已添加 1 个文件", w.status_label._full)
            self.assertEqual(w.output_edit.placeholderText(), "（默认）原始文件夹")
        finally:
            w.close()

    def test_english_initial_build_and_no_file_status(self):
        studio.set_ui_language("en")
        w = StretchStudioWindow()
        try:
            self.assertFalse(w.lang_zh.isChecked())
            self.assertTrue(w.lang_en.isChecked())
            self.assertEqual(w.windowTitle(), "NOODLE STRETCHER  v1.5.1")
            self.assertEqual(w.local_label.text(), "●  Local processing")
            self.assertEqual(w.status_label._full, "Ready  ·  Add audio to begin")
            self.assertEqual([w.quality_combo.itemText(i) for i in range(2)],
                             ["Standard", "Fast"])
            w.start_processing()
            self.assertEqual(w.status_label._full, "Please add audio files first")
            w.lang_zh.click()
            self.assertEqual(w.windowTitle(), "音乐拉面师傅  v1.5.1")
            self.assertEqual(w.status_label._full, "请先添加音频文件")
        finally:
            w.close()

    def test_status_respects_language_switch(self):
        w = StretchStudioWindow()
        try:
            w._set_status("测试状态", "warn", en="Test status")
            self.assertEqual(w.status_label._full, "测试状态")
            w.lang_en.click()
            self.assertEqual(w.status_label._full, "Test status")
            w.lang_zh.click()
            self.assertEqual(w.status_label._full, "测试状态")
        finally:
            w.close()


if __name__ == "__main__":
    unittest.main()
