#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""音乐拉面师傅 · NOODLE STRETCHER —— 暖棕灰圆角界面的 V1 音频拉伸工作台。

界面只做界面该做的事：
  * 多文件队列（WAV / MP3 / OGG / OPUS / FLAC / M4A），拖放或点击添加；
  * V1 单一 CPU 引擎、输出格式（FLAC / Opus 220k VBR c9 / AAC 质量VBR q3）、音高与时长倍率；
  * 目标长度与时长倍率双向联动；
  * 开始 / 中断、输出目录和本地进度状态。

V1 是唯一对外算法（左右独立自然周期事件、CPU 多线程）：standard=87活动带、
核心准入0.11、时间误差抖动±0.1帧；fast=44活动带、准入0.16、关闭时间误差抖动。
后端由最终 PCM 直接写 FLAC（PCM24）/ Opus(.opus) / AAC(.m4a)，不再经 UI 母版转码。
启动前按“成品＋临时需求”做1.10倍磁盘预检；不足时显示提醒并禁用开始。
"""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

try:
    import av  # PyAV：M4A 解码（libsndfile 不支持 M4A 容器）
except Exception:  # pragma: no cover - 可在没有 av 时只支持 soundfile 的格式
    av = None

try:
    import soundfile as sf
except Exception:  # pragma: no cover
    sf = None

from PySide6.QtCore import (
    QEasingCurve,
    QElapsedTimer,
    QEvent,
    QLineF,
    QLocale,
    QPoint,
    QPointF,
    QProcess,
    QProcessEnvironment,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QIcon,
    QImage,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
    QShortcut,
    QTransform,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..export.audio import OUTPUT_FORMAT_SPECS, opus_input_rate_allowed


APP_NAME_CN = "音乐拉面师傅"
APP_NAME_EN = "NOODLE STRETCHER"
APP_VERSION = "v1.5.1"
SUPPORTED_EXT = {".wav", ".mp3", ".ogg", ".opus", ".flac", ".m4a"}

# ---------------------------------------------------------------------------
# 界面语言：zh / en；界面只显示当前语言的一套文案。
# 默认中文；可用环境变量 NOODLE_STRETCHER_LANG=en 指定启动语言。
# ---------------------------------------------------------------------------
_INITIAL_LANG = os.environ.get("NOODLE_STRETCHER_LANG", "zh").strip().lower()
_UI_LANGUAGE = _INITIAL_LANG if _INITIAL_LANG in ("zh", "en") else "zh"


def ui_language() -> str:
    return _UI_LANGUAGE


def set_ui_language(lang: str) -> None:
    global _UI_LANGUAGE
    if lang not in ("zh", "en"):
        raise ValueError("language must be 'zh' or 'en'")
    _UI_LANGUAGE = lang


def tr(zh: str, en: str) -> str:
    """按当前界面语言返回单语文案。"""
    return zh if _UI_LANGUAGE == "zh" else en
# 启动后的果冻晃动：截图整窗，顶边宽度在 0.74x~1.26x 之间往复，底边固定。
# 关闭方式：NOODLE_STRETCHER_JELLY=0（自动化/诊断时可临时禁用）。
JELLY_ANIMATION_ENABLED = os.environ.get("NOODLE_STRETCHER_JELLY", "1").strip() != "0"
JELLY_AMPLITUDE = 0.26
JELLY_WOBBLE_PERIOD_S = 1.2
JELLY_ENVELOPE_PERIOD_S = 9.6
JELLY_ENVELOPE_PHASE = 0.75   # 周期小数相位：0.75×2π=3π/2，t=0时包络为0
JELLY_EXPANDED_WIDTH = 1360
JELLY_ANCHOR_Y = 816       # 可见主窗口表面底边（window坐标），此高度处宽度缩放恒为1

# ---------------------------------------------------------------------------
# 配色
# ---------------------------------------------------------------------------
C_BG_TOP = "#2f2823"
C_BG_BOTTOM = "#201b18"
C_PANEL = "#27221e"
C_CARD = "#2c2622"
C_CARD_HOVER = "#332c26"
C_BORDER = "#443930"
C_BORDER_SOFT = "#352e28"
C_TEXT = "#f5efe8"
C_TEXT_SOFT = "#d6cbbf"
C_MUTED = "#9f9183"
C_DIM = "#7a6c60"
C_ACCENT = "#7be8c6"
C_ACCENT_BRIGHT = "#a3f4db"
C_ACCENT_DARK = "#162e29"
C_BLUE = "#75c9ff"
C_WARN = "#f3c777"
C_ERROR = "#ff9a9e"
C_DANGER_BG = "#3d2b2c"

FORMAT_COLORS = {
    "WAV": "#7be8c6",
    "MP3": "#f3c777",
    "FLAC": "#75c9ff",
    "OGG": "#c5a8ff",
    "M4A": "#ffa8ba",
}


# ---------------------------------------------------------------------------
# 少量通用函数
# ---------------------------------------------------------------------------
def font(family: str = "Microsoft YaHei UI", size: float = 10.0,
         weight: QFont.Weight = QFont.Weight.Normal, spacing: float | None = None) -> QFont:
    f = QFont(family, -1)
    f.setPixelSize(int(round(size * 4 / 3)))
    f.setWeight(weight)
    if spacing is not None:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return f


def mono_font(size: float, weight: QFont.Weight = QFont.Weight.Medium) -> QFont:
    # Bahnschrift 是 Windows 10/11 自带的窄体无衬线，数字很整洁。
    families = set(QFontDatabase.families())
    fam = "Bahnschrift" if "Bahnschrift" in families else "Segoe UI"
    return font(fam, size, weight, 0.2)


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 ** 2:
        return f"{n / 1024:.0f} KB"
    if n < 1024 ** 3:
        return f"{n / 1024 ** 2:.1f} MB"
    return f"{n / 1024 ** 3:.2f} GB"


DISK_SPACE_MARGIN = 1.10
# 默认输出目录优先取源文件所在目录。本机受控环境拒绝 Python/重建 exe 写用户
# Music 等目录，此时用用户确认过的工作区 output 作为可写回退。
V1_FALLBACK_OUTPUT_DIR = Path(os.environ.get(
    "NOODLE_STRETCHER_FALLBACK_OUTPUT",
    r"F:\DSH\default-workspace\output"))


def _directory_is_writable(path: Path) -> bool:
    """用一次真实创建/删除探针判断目录可写；不走 tempfile 的重试循环。"""
    try:
        if not path.is_dir():
            return False
        probe = path / f".noodle_write_probe_{os.getpid()}_{time.monotonic_ns()}"
        with open(probe, "xb"):
            pass
        try:
            probe.unlink()
        except OSError:
            pass
        return True
    except OSError:
        return False


# V1/v18 长输入分块参数（与 core/v18.py 的 V18_CHUNK_* 保持一致；仅用于磁盘预估算）。
V1_CHUNK_SECONDS = 45.0
V1_CHUNK_OVERLAP_SECONDS = 2.0
V1_CHUNK_WORK_FRAMES = 2_400_000


def estimate_job_disk(meta: "AudioMeta", zoom: float, pitch: float,
                      suffix: str = "",
                      output_format: str = "flac") -> Optional[dict]:
    """估算一个任务：交付成品大小、V1 临时文件、峰值需求（字节）。

    - FLAC成品按未压缩PCM24×1.01+2MiB作保守上限（不给FLAC压缩率记功）。
    - 交付格式为Opus/AAC时由V1的最终PCM直接编码，不再有FLAC母版；Opus按220kbps
      ×时长×1.05+512KiB上限计；AAC是纯质量VBR，无固定码率，磁盘预检用320kbps
      量级×时长×1.05+512KiB保守估（随素材可能偏小/偏大）。
    - M4A输入另加解码临时float32 WAV（所有M4A在本次UI运行结束前都保留）。
    - 输入超过一个分块窗口时，v18会在输出目录建流式 float32 spool
      （.noodle_v21_stream_*.f32；旧 memmap 为 .noodle_v20_*.f32）。
      这里按 float32 的 frames_out×声道×4 估算，并按同一分块公式判断；
      完成或取消后删除。
    """
    try:
        dur = float(meta.duration)
        sr = int(meta.sample_rate)
        ch = int(meta.channels)
        if not (math.isfinite(dur) and dur > 0.0 and sr > 0 and ch > 0):
            return None
        z = float(zoom)
        p = float(pitch)
        if not (math.isfinite(z) and z > 0.0 and math.isfinite(p)):
            return None
    except Exception:
        return None
    n_in = max(1, int(round(dur * sr)))
    # fs<44100 且 pitch>0 先上采到48k；输出帧数=round(输入帧数×时长倍率)，
    # 音高半音只改变核心中间长度，不再扩大最终帧数。
    if sr < 44100 and p > 0.0:
        n_work = max(1, int(round(dur * 48000.0)))
    else:
        n_work = n_in
    frames_out = max(1, int(round(n_work * z)))
    pcm24 = int(frames_out) * ch * 3
    flac_est = int(math.ceil(pcm24 * 1.01)) + 2 * 1024 * 1024
    if output_format not in OUTPUT_FORMAT_SPECS:
        return None
    if output_format == "flac":
        delivery_est = flac_est
    else:
        out_sr = 48000.0 if (sr < 44100 and p > 0.0) else float(sr)
        out_seconds = float(frames_out) / out_sr
        # Opus=220kbps VBR；AAC=纯质量VBR(q3)，无码率目标，磁盘预检用保守的
        # 320kbps量级估算（实际平均码率随素材变化，不能当编码参数）。
        bitrate = int(OUTPUT_FORMAT_SPECS[output_format].get("estimate_bitrate") or 0)
        if bitrate <= 0:
            return None
        delivery_est = int(math.ceil(out_seconds * bitrate / 8.0 * 1.05)) + (512 << 10)
    # V1/v18 分块判断：与 _v18_chunk_plan 相同（45s/2s/2.4M工作帧预算）。
    work_sr = 48000.0 if (sr < 44100 and p > 0.0) else float(sr)
    s = 2.0 ** (p / 12.0)
    factor = max(1.0, z, z * s)
    chunk_len = int(min(round(V1_CHUNK_SECONDS * work_sr),
                        V1_CHUNK_WORK_FRAMES / factor))
    chunk_len = max(1, chunk_len)
    chunk_overlap = int(min(round(V1_CHUNK_OVERLAP_SECONDS * work_sr),
                             max(1, chunk_len // 4)))
    chunked = n_work > chunk_len + chunk_overlap
    spool_est = int(frames_out) * ch * 4 if chunked else 0
    transient_est = spool_est
    m4a_temp_est = 0
    if str(suffix).lower() == ".m4a":
        # UI把M4A先解码为临时float32 WAV，也位于输出目录、运行结束才清。
        m4a_temp_est = int(math.ceil(n_in * ch * 4)) + (1 << 20)
    peak_est = delivery_est + transient_est + m4a_temp_est
    return {"final_bytes": int(delivery_est),
            "transient_bytes": int(transient_est),
            "spool_bytes": int(spool_est),
            "m4a_temp_bytes": int(m4a_temp_est),
            "temp_bytes": int(transient_est + m4a_temp_est),
            "peak_bytes": int(peak_est),
            "frames_out": frames_out, "chunked": bool(chunked),
            "output_format": output_format}


def fmt_duration(sec: Optional[float], show_ms: bool = False) -> str:
    if sec is None or not math.isfinite(sec) or sec < 0:
        return "--:--"
    total_ms = int(round(float(sec) * 1000.0))
    if show_ms:
        h, rem = divmod(total_ms, 3600000)
        m, rem = divmod(rem, 60000)
        s, ms = divmod(rem, 1000)
        if h:
            return f"{h}:{m:02d}:{s:02d}.{ms:03d}"
        return f"{m:02d}:{s:02d}.{ms:03d}"
    total_s = int(round(float(sec)))
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def parse_duration(text: str) -> float:
    """接受 'mm:ss.mmm'、'h:mm:ss.mmm' 或纯秒数。"""
    s = text.strip().replace("：", ":").replace("，", ".").replace("。", ".")
    if not s:
        raise ValueError("empty")
    if ":" in s:
        parts = s.split(":")
        if len(parts) not in (2, 3) or any(p.strip() == "" for p in parts):
            raise ValueError("bad colon format")
        try:
            nums = [float(p.strip()) for p in parts]
        except ValueError:
            raise ValueError("bad number")
        if any(x < 0 for x in nums):
            raise ValueError("negative")
        if len(nums) == 2:
            minutes, seconds = nums
            if seconds >= 60:
                # 允许用户填 1:75 这样的总秒吗？不允许，避免歧义。
                raise ValueError("seconds >= 60")
            total = minutes * 60.0 + seconds
        else:
            hours, minutes, seconds = nums
            if minutes >= 60 or seconds >= 60:
                raise ValueError("minutes/seconds >= 60")
            total = hours * 3600.0 + minutes * 60.0 + seconds
    else:
        try:
            total = float(s)
        except ValueError:
            raise ValueError("bad number")
        if total < 0:
            raise ValueError("negative")
    if not math.isfinite(total) or total <= 0:
        raise ValueError("not positive")
    return total


@dataclass
class AudioMeta:
    duration: Optional[float] = None
    sample_rate: Optional[int] = None
    channels: Optional[int] = None
    container: str = ""
    size_bytes: int = 0


def probe_audio(path: Path) -> AudioMeta:
    """读取时长、采样率、声道数。优先 libsndfile；M4A 退回 PyAV。"""
    meta = AudioMeta(size_bytes=path.stat().st_size if path.exists() else 0)
    if sf is not None:
        try:
            with sf.SoundFile(str(path)) as f:
                meta.sample_rate = int(f.samplerate)
                meta.channels = int(f.channels)
                frames = len(f)
                if f.samplerate:
                    meta.duration = frames / float(f.samplerate)
                meta.container = str(f.format)
                return meta
        except Exception:
            pass
    if av is not None:
        try:
            with av.open(str(path)) as container:
                if container.streams.audio:
                    st = container.streams.audio[0]
                    ctx = st.codec_context
                    sr = getattr(ctx, "sample_rate", None) or getattr(st, "rate", None)
                    meta.sample_rate = int(sr) if sr else None
                    lay = getattr(ctx, "layout", None)
                    ch = getattr(ctx, "channels", None)
                    if ch is None and lay is not None:
                        ch = getattr(lay, "nb_channels", None)
                    meta.channels = int(ch) if ch else None
                    dur = None
                    try:
                        if st.duration is not None and st.time_base is not None:
                            dur = float(st.duration * st.time_base)
                    except Exception:
                        dur = None
                    if dur is None and container.duration is not None:
                        dur = float(container.duration) / 1_000_000.0
                    meta.duration = dur
                    meta.container = getattr(ctx, "name", "AV") or "AV"
                    return meta
        except Exception:
            pass
    return meta


def tag_for_path(path: Path, meta: Optional[AudioMeta] = None) -> str:
    return path.suffix.lstrip(".").upper()


def meta_line(meta: AudioMeta, tag: str) -> str:
    bits = []
    if meta.sample_rate:
        bits.append(f"{meta.sample_rate / 1000:.1f} kHz")
    if meta.channels:
        if meta.channels == 2:
            bits.append(tr("双声道", "Stereo"))
        elif meta.channels == 1:
            bits.append(tr("单声道", "Mono"))
        else:
            bits.append(tr(f"{meta.channels} 声道", f"{meta.channels} channels"))
    bits.append(human_size(meta.size_bytes))
    return "  ·  ".join(bits)


# ---------------------------------------------------------------------------
# 图标 / 标志
# ---------------------------------------------------------------------------
def paint_wave_bars(p: QPainter, cx: float, cy: float, widths: list[float],
                    color: QColor | QBrush, unit: float = 1.0) -> None:
    """画一小组圆头竖条波形。"""
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    n = len(widths)
    gap = 4.2 * unit
    total = (n - 1) * gap
    x = cx - total / 2.0
    for height in widths:
        r = QRectF(x - 1.65 * unit, cy - height * unit / 2.0, 3.3 * unit, height * unit)
        p.drawRoundedRect(r, 1.65 * unit, 1.65 * unit)
        x += gap
    p.restore()


def paint_folded_ribbon(p: QPainter, rect: QRectF, color: QColor) -> None:
    """品牌标志：一根被抻开的面带——两端拉平，中间折成连续折褶。

    折褶是静止的几何折线，没有弹簧/回弹箭头：表达的是塑性滑移后的形状保留。
    两端的水平线与中部折线也像一段被拉长的波形。
    """
    x0, y0, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    pts = [
        (0.07, 0.55), (0.265, 0.55),
        (0.355, 0.285), (0.475, 0.715), (0.595, 0.285), (0.695, 0.55),
        (0.93, 0.55),
    ]
    path = QPainterPath()
    for i, (u, v) in enumerate(pts):
        pf = QPointF(x0 + u * w, y0 + v * h)
        if i == 0:
            path.moveTo(pf)
        else:
            path.lineTo(pf)
    p.save()
    pen = QPen(color)
    pen.setWidthF(max(1.7, min(w, h) * 0.095))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    p.restore()


class LogoMark(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(30, 30)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.8, 0.8, self.width() - 1.6, self.height() - 1.6)
        path = QPainterPath()
        path.addRoundedRect(rect, 8.5, 8.5)
        g = QLinearGradient(rect.topLeft(), rect.bottomRight())
        g.setColorAt(0.0, QColor("#91f2d6"))
        g.setColorAt(0.55, QColor("#6de0c0"))
        g.setColorAt(1.0, QColor("#5bc7f0"))
        p.fillPath(path, QBrush(g))
        paint_folded_ribbon(p, rect.adjusted(1.0, 0.6, -1.0, -0.6), QColor("#1a2822"))
        p.end()


def make_app_icon() -> QIcon:
    pm = QPixmap(128, 128)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    rect = QRectF(8, 8, 112, 112)
    path = QPainterPath()
    path.addRoundedRect(rect, 30, 30)
    g = QLinearGradient(rect.topLeft(), rect.bottomRight())
    g.setColorAt(0.0, QColor("#91f2d6"))
    g.setColorAt(0.55, QColor("#6de0c0"))
    g.setColorAt(1.0, QColor("#5bc7f0"))
    p.fillPath(path, QBrush(g))
    paint_folded_ribbon(p, rect.adjusted(3, 2, -3, -2), QColor("#1a2822"))
    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------------------
# 小部件
# ---------------------------------------------------------------------------
class ElidedLabel(QLabel):
    """长文件名中间省略，悬停显示全名。"""

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full = text
        self._jelly_suppress_paint = False
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setToolTip(text)
        self.setText(text)

    def setFullText(self, text: str):
        self._full = text
        self.setToolTip(text)
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        w = max(20, self.width() - 2)
        shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideMiddle, w)
        self.setText(shown)

    def paintEvent(self, event):
        if self._jelly_suppress_paint:
            # 抓果冻底图时跳过状态文字；截完图后由缓存合成器按当前文字画一次。
            return
        super().paintEvent(event)


class WindowButton(QPushButton):
    def __init__(self, text: str, danger: bool = False, parent=None):
        super().__init__(text, parent)
        self.setFixedSize(32, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setStyleSheet(
            "QPushButton{background:transparent;border:none;border-radius:9px;color:#b1a191;"
            "font-size:17px;font-family:'Segoe UI';padding-bottom:2px;}"
            "QPushButton:hover{background:#40362e;color:#f5efe8;}"
            + ("QPushButton:hover{background:#4a2d35;color:#ffb0b4;}" if danger else "")
        )


class BiLabel(QWidget):
    """单语标签：内部保留中文/英文两版文案，按当前界面语言只显示一种。"""

    def __init__(self, zh: str, en: str, zh_size: float = 12.0, en_size: float = 6.0,
                 color_zh: str = C_TEXT_SOFT, color_en: str = C_DIM,
                 weight: QFont.Weight = QFont.Weight.Medium, parent=None):
        super().__init__(parent)
        self._zh = zh
        self._en = en
        self._fzh = font("Microsoft YaHei UI", zh_size, weight)
        self._fen = mono_font(max(zh_size * 0.86, 7.0), weight)
        self._cz = QColor(color_zh)
        self._ce = QColor(color_en)
        self._fixed_width = False
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.refresh_language()

    def setFixedWidth(self, w):
        self._fixed_width = True
        super().setFixedWidth(w)

    def _current(self):
        if _UI_LANGUAGE == "zh":
            return self._zh, self._fzh, self._cz
        return self._en, self._fen, self._cz

    def current_text(self) -> str:
        return self._zh if _UI_LANGUAGE == "zh" else self._en

    def refresh_language(self):
        text, f, _ = self._current()
        fm = QFontMetrics(f)
        w = fm.horizontalAdvance(text) + 2
        h = fm.height() + 1
        if not self._fixed_width:
            self.setMinimumWidth(w)
            self.setMaximumWidth(16777215)
        self.setMinimumHeight(h)
        self.setMaximumHeight(h)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        text, f, _ = self._current()
        fm = QFontMetrics(f)
        return QSize(fm.horizontalAdvance(text) + 2, fm.height() + 1)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        text, f, color = self._current()
        fm = QFontMetrics(f)
        y = max(0.0, (self.height() - fm.height()) / 2.0)
        flags = int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        p.setFont(f)
        p.setPen(color)
        p.drawText(QRectF(0, y, self.width(), fm.height()), flags, text)
        p.end()


class BiButton(QPushButton):
    """单语按钮：内部保留中文/英文两版文案，按当前界面语言只显示一行。"""

    def __init__(self, zh: str, en: str, variant: str = "secondary", parent=None):
        super().__init__("", parent)
        self._zh = zh
        self._en = en
        self._variant = variant
        self._fixed_width = False
        if variant == "start":
            self.setObjectName("startButton")
            self._fzh = font("Microsoft YaHei UI", 13.8, QFont.Weight.Bold)
            self._fen = mono_font(11.6, QFont.Weight.Bold)
            h, pad = 46, 42
        elif variant == "stop":
            self.setObjectName("stopButton")
            self._fzh = font("Microsoft YaHei UI", 12.8, QFont.Weight.DemiBold)
            self._fen = mono_font(10.6, QFont.Weight.DemiBold)
            h, pad = 46, 36
        else:
            self.setObjectName("secondaryButton")
            self._fzh = font("Microsoft YaHei UI", 10.2, QFont.Weight.Medium)
            self._fen = mono_font(8.8, QFont.Weight.Medium)
            h, pad = 32, 26
        self._pad = pad
        self.setFixedHeight(h)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.refresh_language()

    def setFixedWidth(self, w):
        self._fixed_width = True
        super().setFixedWidth(w)

    def setFixedSize(self, *args):
        self._fixed_width = True
        super().setFixedSize(*args)

    def _current(self):
        if _UI_LANGUAGE == "zh":
            return self._zh, self._fzh
        return self._en, self._fen

    def current_text(self) -> str:
        return self._zh if _UI_LANGUAGE == "zh" else self._en

    def refresh_language(self):
        text, f = self._current()
        if not self._fixed_width:
            w = QFontMetrics(f).horizontalAdvance(text) + self._pad
            self.setMinimumWidth(int(w) if self._variant == "secondary" else max(int(w), 116))
            self.setMaximumWidth(16777215)
            self.updateGeometry()
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        enabled = self.isEnabled()
        if self._variant == "start":
            c1 = QColor("#12241f") if enabled else QColor("#786b5f")
            c2 = QColor("#1d463d") if enabled else QColor("#6b6056")
        elif self._variant == "stop":
            c1 = QColor("#ffb1b5") if enabled else QColor("#786b5f")
            c2 = QColor("#d89398") if enabled else QColor("#6b6056")
        else:
            c1 = QColor("#f5efe8" if (enabled and self.underMouse()) else "#d6cbbf") if enabled else QColor("#786b5f")
            c2 = QColor("#c1b3a3") if enabled else QColor("#6b6056")
        text, f = self._current()
        p.setFont(f)
        p.setPen(c1)
        p.drawText(QRectF(0, 0, self.width(), self.height()),
                   int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter), text)
        p.end()


class GlowProgress(QWidget):
    """真实阶段进度轨道：填充跟随解析到的阶段；未完成段每5秒扫过一次绿色光团。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(12)
        self._fraction = 0.0
        self._active = False
        self._anim_start = 0.0
        self._jelly_suppress_paint = False
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self.update)

    def set_progress(self, fraction: float):
        self._fraction = max(0.0, min(1.0, float(fraction)))
        self.update()

    def set_active(self, active: bool):
        self._active = bool(active)
        if self._active:
            self._anim_start = time.monotonic()
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def paintEvent(self, event):
        if self._jelly_suppress_paint:
            # 抓静态背景时跳过轨道；动画期间它在顶层按同一梯形矩阵单独实时重绘。
            return
        p = QPainter(self)
        self.paint_bar(p, float(self.width()), float(self.height()))
        p.end()

    def paint_bar(self, p: QPainter, w: float, h: float):
        """在给定 painter 上画进度条；可画到自身上，也可画到顶层透明QImage。"""
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        bar_h = 4.0
        y = (h - bar_h) / 2.0
        # groove
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#382f28"))
        p.drawRoundedRect(QRectF(0, y, w, bar_h), 2, 2)
        frac = self._fraction
        fw = max(0.0, min(w, w * frac))
        if fw > 0.4:
            g = QLinearGradient(0, 0, max(fw, 1.0), 0)
            g.setColorAt(0.0, QColor("#58d6b8"))
            g.setColorAt(0.55, QColor("#67dfc4"))
            g.setColorAt(1.0, QColor("#78cbFA"))
            p.setBrush(QBrush(g))
            p.drawRoundedRect(QRectF(0, y, fw, bar_h), 2, 2)
        # 模糊的鼓包：只有正在处理且有足够未走完段时出现。
        remaining = w - fw
        if self._active and remaining > 24:
            phase = (time.monotonic() - self._anim_start) % 5.0
            sweep = 0.85   # 0.85 秒迅速扫过，剩下4秒多留空，每5秒一次
            if phase < sweep:
                u = phase / sweep
                ease = u * u * (3.0 - 2.0 * u)
                rx = min(145.0, max(10.0, remaining * 0.5 - 3.0))
                ry = max(2.0, min(5.6, rx * 0.0386))
                x = (fw + rx + 3.0) + max(0.0, remaining - 2.0 * rx - 6.0) * ease
                fade = math.sin(math.pi * u) ** 0.6
                cy = h / 2.0
                # 径向渐变在缩放后的坐标里绘制，才能让整团光影都呈横向椭圆、从中心到边缘连续变淡。
                p.save()
                p.setClipRect(QRectF(fw, 0, remaining, h))
                p.translate(x, cy)
                p.scale(rx, ry)
                bump = QRadialGradient(0.0, 0.0, 1.0)
                bump.setColorAt(0.0, QColor(143, 246, 220, int(235 * fade)))
                bump.setColorAt(0.32, QColor(127, 238, 205, int(202 * fade)))
                bump.setColorAt(0.58, QColor(123, 232, 198, int(108 * fade)))
                bump.setColorAt(0.82, QColor(123, 232, 198, int(34 * fade)))
                bump.setColorAt(1.0, QColor(123, 232, 198, 0))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(bump))
                p.drawEllipse(QPointF(0.0, 0.0), 1.0, 1.0)
                p.restore()


class DropZone(QWidget):
    filesDropped = Signal(list)
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setFixedHeight(122)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._drag = False
        self._hover = False
        self.setToolTip(tr("拖入多个音频文件，或点击这里选择文件",
                           "Drop multiple audio files here, or click to choose files"))

    # ---- drag/drop --------------------------------------------------------
    @staticmethod
    def _paths_from_mime(mime) -> list[str]:
        out = []
        if mime is None or not mime.hasUrls():
            return out
        for url in mime.urls():
            if url.isLocalFile():
                p = url.toLocalFile()
                if p:
                    out.append(p)
        return out

    def dragEnterEvent(self, event):
        if self.isEnabled() and any(Path(p).suffix.lower() in SUPPORTED_EXT for p in self._paths_from_mime(event.mimeData())):
            self._drag = True
            self.update()
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self.isEnabled() and self._drag:
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._drag = False
        self.update()

    def dropEvent(self, event):
        self._drag = False
        paths = self._paths_from_mime(event.mimeData())
        self.update()
        if paths and self.isEnabled():
            event.acceptProposedAction()
            self.filesDropped.emit(paths)

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled() and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    # ---- painting ---------------------------------------------------------
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        enabled = self.isEnabled()
        rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)
        path = QPainterPath()
        path.addRoundedRect(rect, 17, 17)
        g = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if not enabled:
            g.setColorAt(0, QColor("#2a2420")); g.setColorAt(1, QColor("#26211d"))
        elif self._drag:
            g.setColorAt(0, QColor("#2e352f")); g.setColorAt(1, QColor("#2c2e27"))
        elif self._hover:
            g.setColorAt(0, QColor("#2f2e28")); g.setColorAt(1, QColor("#2b2923"))
        else:
            g.setColorAt(0, QColor("#302923")); g.setColorAt(1, QColor("#28221e"))
        p.fillPath(path, QBrush(g))
        pen = QPen(QColor(C_ACCENT if (self._drag or self._hover) and enabled else "#5a4a3c"))
        pen.setWidthF(1.5 if not (self._drag or self._hover) else 1.8)
        pen.setStyle(Qt.PenStyle.DashLine)
        pen.setDashPattern([5.0, 4.0])
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 17, 17)

        if not enabled:
            p.setOpacity(0.55)

        # 左侧波形标记
        cx = w / 2.0
        cy_icon = 40.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#2f3d38") if enabled else QColor("#302923"))
        p.drawRoundedRect(QRectF(cx - 29, cy_icon - 23, 58, 46), 14, 14)
        if self._drag:
            col = QColor(C_ACCENT_BRIGHT)
        elif self._hover:
            col = QColor(C_ACCENT)
        else:
            col = QColor("#8edcc3")
        paint_wave_bars(p, cx, cy_icon, [9, 15, 23, 29, 18, 11], col, unit=1.05)

        # 标题与副标题
        p.setPen(QColor(C_TEXT if enabled else C_MUTED))
        p.setFont(font("Microsoft YaHei UI", 15.0, QFont.Weight.DemiBold))
        p.drawText(QRectF(0, 68, w, 24), int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                   tr("把音频拖到这里", "Drop audio here"))
        p.setPen(QColor(C_TEXT_SOFT if enabled else C_DIM))
        p.setFont(font("Microsoft YaHei UI", 10.5))
        p.drawText(QRectF(0, 92, w, 20), int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                   tr("或点击选择文件   ·   支持 WAV / MP3 / OGG / OPUS / FLAC / M4A   ·   可一次拖入多个",
                      "or click to choose files   ·   Supports WAV / MP3 / OGG / OPUS / FLAC / M4A   ·   drop multiple at once"))
        p.end()


class QueueHint(QWidget):
    """合并后的音频队列面板里，没有文件时显示的拖放/点击提示。"""

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hover = False
        self._glow_cache: dict[tuple, QImage] = {}
        self.setMinimumHeight(150)

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def _dithered_glow(self, rx: float, ry: float, max_alpha: int) -> QImage:
        """把椭圆径向光晕渲染成 alpha，并用 Floyd–Steinberg 误差扩散抖动。

        这样低透明度尾部的相邻 1/255 色阶不会形成肉眼可见的同心台阶。
        """
        dpr = max(1.0, float(self.devicePixelRatioF()))
        key = (round(rx * dpr), round(ry * dpr), max_alpha, dpr)
        cached = self._glow_cache.get(key)
        if cached is not None:
            return cached
        iw = max(2, int(math.ceil(rx * 2.0 * dpr)))
        ih = max(2, int(math.ceil(ry * 2.0 * dpr)))
        buf = [[0.0] * iw for _ in range(ih)]
        for iy in range(ih):
            ny = ((iy + 0.5) / ih) * 2.0 - 1.0
            row = buf[iy]
            for ix in range(iw):
                nx = ((ix + 0.5) / iw) * 2.0 - 1.0
                r = math.hypot(nx, ny)
                if r < 1.0:
                    row[ix] = max_alpha * (1.0 - r)   # 到椭圆边界平滑归零
        img = QImage(iw, ih, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        c = QColor(C_ACCENT)
        r8, g8, b8 = c.red(), c.green(), c.blue()
        for iy in range(ih):
            forward = (iy % 2 == 0)
            xs = range(iw) if forward else range(iw - 1, -1, -1)
            direction = 1 if forward else -1
            row = buf[iy]
            below = buf[iy + 1] if iy + 1 < ih else None
            for ix in xs:
                old = row[ix]
                new = max(0, min(255, int(math.floor(old + 0.5))))
                err = old - new
                if 0 <= ix + direction < iw:
                    row[ix + direction] += err * 7.0 / 16.0
                if below is not None:
                    if 0 <= ix - direction < iw:
                        below[ix - direction] += err * 3.0 / 16.0
                    below[ix] += err * 5.0 / 16.0
                    if 0 <= ix + direction < iw:
                        below[ix + direction] += err * 1.0 / 16.0
                img.setPixelColor(ix, iy, QColor(r8, g8, b8, new))
        self._glow_cache[key] = img
        return img

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        top = max(2.0, (h - 116.0) / 2.0)
        cx = w / 2.0
        cy = top + 25.0
        # 图标背后的柔光
        glow = self._dithered_glow(68.0, 58.0, 46 if self._hover else 26)
        p.drawImage(QRectF(cx - 68.0, cy - 58.0, 136.0, 116.0), glow)
        # 圆角波形徽章
        tile = QRectF(cx - 30, top, 60, 50)
        tg = QLinearGradient(tile.topLeft(), tile.bottomRight())
        tg.setColorAt(0.0, QColor("#34443e" if self._hover else "#2f3b36"))
        tg.setColorAt(1.0, QColor("#25302c"))
        p.setBrush(QBrush(tg))
        p.setPen(QPen(QColor("#4e8a7a" if self._hover else "#3e5a52"), 1.1))
        p.drawRoundedRect(tile, 15, 15)
        paint_wave_bars(p, cx, cy, [10, 17, 26, 32, 20, 12], QColor(C_ACCENT), unit=1.1)
        p.setPen(QColor(C_TEXT if self._hover else C_TEXT_SOFT))
        p.setFont(font("Microsoft YaHei UI", 14.0, QFont.Weight.DemiBold))
        p.drawText(QRectF(0, top + 62, w, 24),
                   int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                   tr("拖入音频，或点击选择文件", "Drop audio here, or click to choose files"))
        p.setPen(QColor(C_MUTED if self._hover else C_DIM))
        p.setFont(font("Microsoft YaHei UI", 9.8))
        p.drawText(QRectF(0, top + 88, w, 20),
                   int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                   tr("支持 WAV / MP3 / OGG / OPUS / FLAC / M4A",
                      "Supports WAV / MP3 / OGG / OPUS / FLAC / M4A"))
        p.end()


class QueueFileList(QListWidget):
    """文件队列：始终把行宽限制在viewport内，长文件名只省略不撑破界面。"""

    ROW_HEIGHT = 59

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh_item_widths()

    def refresh_item_widths(self):
        w = max(40, int(self.viewport().width()) - 4)
        for i in range(self.count()):
            item = self.item(i)
            if item is not None:
                item.setSizeHint(QSize(w, self.ROW_HEIGHT))


class QueuePanel(QFrame):
    """拖放框与文件队列合并后的同一个圆角面板。"""

    filesDropped = Signal(list)
    addRequested = Signal()
    deleteRequested = Signal()
    clearRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("queuePanel")
        self.setAcceptDrops(True)
        self.setFixedHeight(292)
        self._drag = False
        self._has_files = False
        self._count = 0

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 12, 14, 12)
        lay.setSpacing(0)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        title = BiLabel("音频队列", "AUDIO QUEUE", 12.5, 6.2,
                        C_TEXT_SOFT, C_DIM, QFont.Weight.DemiBold)
        head.addWidget(title)
        self.count_pill = QLabel(tr("0 个文件", "0 files"))
        self.count_pill.setFont(font("Microsoft YaHei UI", 9.0))
        self.count_pill.setStyleSheet(
            "color:#8fddca; background:rgba(123,232,198,18); border-radius:9px; padding:2px 9px;"
        )
        head.addWidget(self.count_pill)
        head.addStretch(1)

        self.add_btn = BiButton("＋  添加文件", "ADD FILES")
        self.del_btn = BiButton("－  删除所选", "REMOVE SELECTED")
        self.clear_btn = BiButton("清空", "CLEAR")
        for b in (self.add_btn, self.del_btn, self.clear_btn):
            head.addWidget(b)
        self.clear_btn.setProperty("role", "danger")
        self.add_btn.clicked.connect(lambda: self.addRequested.emit())
        self.del_btn.clicked.connect(lambda: self.deleteRequested.emit())
        self.clear_btn.clicked.connect(lambda: self.clearRequested.emit())
        self.add_btn.setEnabled(True)
        self.del_btn.setEnabled(False)
        self.clear_btn.setEnabled(False)
        lay.addLayout(head)
        lay.addSpacing(7)

        self.stack = QStackedWidget()
        self.stack.setObjectName("queueStack")
        self.stack.setStyleSheet("QStackedWidget#queueStack{background:transparent;border:none;}")
        self.hint = QueueHint()
        self.file_list = QueueFileList()
        self.file_list.setObjectName("fileList")
        self.file_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.file_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.file_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.file_list.setFrameShape(QFrame.Shape.NoFrame)
        self.file_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.file_list.setUniformItemSizes(True)
        self.file_list.setAcceptDrops(False)
        self.file_list.viewport().setAcceptDrops(False)
        self.file_list.setSpacing(2)
        self.stack.addWidget(self.hint)
        self.stack.addWidget(self.file_list)
        self.stack.setCurrentIndex(0)
        lay.addWidget(self.stack, 1)
        self.hint.clicked.connect(lambda: self.addRequested.emit())

        # 无论拖到空白提示区还是列表/列表视口上，都走同一个 QueuePanel 的拖放处理。
        self._drop_targets = (self.hint, self.file_list, self.file_list.viewport())
        for target in self._drop_targets:
            target.installEventFilter(self)

    def set_count(self, n: int):
        self._count = int(n)
        self._update_count_text()
        self._has_files = n > 0
        self.stack.setCurrentIndex(1 if self._has_files else 0)
        self.update()

    def _update_count_text(self):
        n = int(getattr(self, "_count", 0))
        self.count_pill.setText(tr(f"{n} 个文件", f"{n} file" if n == 1 else f"{n} files"))

    def retranslate(self):
        """语言切换时刷新自绘文本与计数（BiLabel/BiButton 由窗口统一刷新）。"""
        self._update_count_text()
        self.hint.update()
        self.update()

    @staticmethod
    def _mime_paths(mime) -> list[str]:
        out = []
        if mime is not None and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    p = url.toLocalFile()
                    if p:
                        out.append(p)
        return out

    def eventFilter(self, obj, event):
        if obj in self._drop_targets and event.type() in (
                QEvent.Type.DragEnter, QEvent.Type.DragMove,
                QEvent.Type.DragLeave, QEvent.Type.Drop):
            et = event.type()
            if et == QEvent.Type.DragEnter:
                self.dragEnterEvent(event)
            elif et == QEvent.Type.DragMove:
                self.dragMoveEvent(event)
            elif et == QEvent.Type.DragLeave:
                self.dragLeaveEvent(event)
            else:
                self.dropEvent(event)
            return True
        return super().eventFilter(obj, event)

    def dragEnterEvent(self, event):
        paths = self._mime_paths(event.mimeData())
        if self.isEnabled() and any(Path(p).suffix.lower() in SUPPORTED_EXT for p in paths):
            self._drag = True
            self.update()
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self.isEnabled() and self._drag:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self._drag = False
        self.update()

    def dropEvent(self, event):
        self._drag = False
        paths = self._mime_paths(event.mimeData())
        self.update()
        if self.isEnabled() and paths:
            event.acceptProposedAction()
            self.filesDropped.emit(paths)
        else:
            event.ignore()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.8, 0.8, self.width() - 1.6, self.height() - 1.6)
        path = QPainterPath()
        path.addRoundedRect(rect, 18, 18)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if self._drag:
            grad.setColorAt(0.0, QColor("#313d35"))
            grad.setColorAt(1.0, QColor("#262c27"))
        else:
            grad.setColorAt(0.0, QColor("#2d2723"))
            grad.setColorAt(1.0, QColor("#231f1c"))
        p.fillPath(path, QBrush(grad))
        if self._drag:
            pen = QPen(QColor(C_ACCENT), 1.8)
            pen.setStyle(Qt.PenStyle.SolidLine)
        elif self._has_files:
            pen = QPen(QColor("#4a3d33"), 1.15)
            pen.setStyle(Qt.PenStyle.SolidLine)
        else:
            pen = QPen(QColor("#6a5545"), 1.35)
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setDashPattern([5.0, 4.0])
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 18, 18)
        p.end()


class AudioRow(QWidget):
    """列表里的一行：序号、格式徽标、文件名、元信息、时长。"""

    def __init__(self, index: int, path: Path, meta: AudioMeta, parent=None):
        super().__init__(parent)
        self.index = index
        self.path = path
        self.meta = meta
        self.tag = tag_for_path(path, meta) or "AUDIO"
        self._selected = False
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFixedHeight(58)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 5, 12, 5)
        lay.setSpacing(10)

        self.idx_label = QLabel(f"{index:02d}")
        self.idx_label.setFont(mono_font(9.0, QFont.Weight.Medium))
        self.idx_label.setStyleSheet("color:#968678; background:transparent;")
        self.idx_label.setFixedWidth(24)
        self.idx_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        color = FORMAT_COLORS.get(self.tag, C_ACCENT)
        rgb = QColor(color)
        self.badge = QLabel(self.tag)
        self.badge.setFont(mono_font(8.2, QFont.Weight.Bold))
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setFixedHeight(22)
        self.badge.setMinimumWidth(42)
        self.badge.setStyleSheet(
            f"color:{color}; background:rgba({rgb.red()},{rgb.green()},{rgb.blue()},30);"
            f" border:1px solid rgba({rgb.red()},{rgb.green()},{rgb.blue()},80);"
            "border-radius:6px; padding:0 6px;"
        )

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.name_label = ElidedLabel(path.name)
        self.name_label.setFont(font("Microsoft YaHei UI", 11.0, QFont.Weight.DemiBold))
        self.name_label.setStyleSheet(f"color:{C_TEXT}; background:transparent;")
        self.meta_label = QLabel(meta_line(meta, self.tag))
        self.meta_label.setFont(font("Microsoft YaHei UI", 8.8))
        self.meta_label.setStyleSheet("color:#9b8b7c; background:transparent;")
        col.addWidget(self.name_label)
        col.addWidget(self.meta_label)

        self.duration_label = QLabel(fmt_duration(meta.duration))
        self.duration_label.setFont(mono_font(10.0, QFont.Weight.Medium))
        self.duration_label.setStyleSheet("color:#c8b8a7; background:transparent;")
        self.duration_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.duration_label.setMinimumWidth(62)

        lay.addWidget(self.idx_label)
        lay.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(col, 1)
        lay.addWidget(self.duration_label)

    def retranslate(self):
        self.meta_label.setText(meta_line(self.meta, self.tag))

    def sizeHint(self):
        # 不把长文件名的文字宽度作为行宽提示；宽度由QueueFileList按viewport分配。
        return QSize(0, 58)

    def set_index(self, index: int):
        self.index = index
        self.idx_label.setText(f"{index:02d}")

    def set_selected(self, state: bool):
        if self._selected != state:
            self._selected = state
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        if self._selected:
            p.setPen(QPen(QColor("#4c9080"), 1.1))
            p.setBrush(QColor("#293b37"))
        else:
            p.setPen(QPen(QColor("#3b312a"), 0.8))
            p.setBrush(QColor("#2b2420"))
        p.drawRoundedRect(rect, 11, 11)
        if self._selected:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(C_ACCENT))
            p.drawRoundedRect(QRectF(0.5, 13, 3.0, self.height() - 26), 1.5, 1.5)
        p.end()


class CleanDoubleSpinBox(QDoubleSpinBox):
    """无上下箭头、去掉尾随零的数值框；输入不受滑块范围限制。"""

    def __init__(self, decimals: int = 2, parent=None):
        super().__init__(parent)
        self._decimals = decimals
        self.setDecimals(decimals)
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.setKeyboardTracking(False)   # 输入过程中不频繁抖动滑块
        self.setFixedHeight(36)
        self.setStyleSheet(
            "QDoubleSpinBox{background:#1d1815;border:1px solid #4a3d33;border-radius:9px;"
            "color:#e6f6f1;padding:0 10px 0 8px;selection-background-color:#3a7d6e;}"
            "QDoubleSpinBox:focus{border:1px solid #62c9ad;background:#211c18;}"
            "QDoubleSpinBox:disabled{color:#7b6e62;border-color:#322b25;background:#201b18;}"
        )

    def textFromValue(self, value):
        s = format(float(value), f".{self._decimals}f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        if s in ("", "-0"):
            s = "0"
        return s

    def valueFromText(self, text: str):
        try:
            return float(text.replace(",", "."))
        except Exception:
            return self.value()


# ---------------------------------------------------------------------------
# 主窗口
# ---------------------------------------------------------------------------
class StretchStudioWindow(QWidget):
    # 版式、队列与导出逻辑共用；CPU 与 GPU 两个入口只覆盖这里的版本身份和运行档位。
    EDITION_NAME_CN = APP_NAME_CN
    EDITION_NAME_EN = APP_NAME_EN
    EDITION_VERSION = APP_VERSION
    EDITION_BADGE = None
    EDITION_LOCAL_ZH = "●  本地处理"
    EDITION_LOCAL_EN = "●  Local processing"
    QUALITY_LABEL_ZH = "质量"
    QUALITY_LABEL_EN = "QUALITY"
    QUALITY_CHOICES = (
        ("标准", "Standard", "standard"),
        ("快速", "Fast", "fast"),
    )
    QUALITY_TOOLTIP_ZH = "标准：质量优先。快速：速度优先。"
    QUALITY_TOOLTIP_EN = "Standard: quality first. Fast: speed priority."
    BACKEND_DEVICE = "cpu"
    STEREO_MODE = "v2frac"

    def __init__(self):
        super().__init__()
        self.setWindowTitle(self._window_title())
        self.setWindowIcon(make_app_icon())
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(1040, 836)
        self._drag_pos: Optional[QPoint] = None
        self._drag_active = False
        self._syncing = False
        self._rows: list[AudioRow] = []
        self._running = False
        self._queue: list[AudioRow] = []
        self._queue_index = 0
        self._done = 0
        self._failed: list[str] = []
        self._stopping = False
        self._process: Optional[QProcess] = None
        self._current_output: Optional[Path] = None
        self._tempdir: Optional[tempfile.TemporaryDirectory] = None
        self._log_tail = ""
        self._log_buf = ""
        self._progress_fraction = 0.0
        self._status_pair = ("", "")
        self._status_tone = "muted"
        self._run_ratio = 1.2
        self._run_pitch = 0.0
        self._run_format = "flac"
        self._run_engine = "v1"
        self._run_profile = "standard"
        self._disk_guard_ok = True
        self._disk_guard_message = ""
        self._disk_guard_message_en = ""
        self._disk_info = None
        self._opus_available = True
        self._run_tmp_before = set()
        self._output_auto = True
        self._auto_output_fallback = False
        self._run_chunk_total = 0
        self._elapsed = QElapsedTimer()
        self._elapsed.start()
        # 果冻动画状态（启动时抓整窗截图，晃动期间隐藏真实控件，仅映射“中断”点击区）。
        self._jelly_active = False
        self._jelly_pending = False
        self._jelly_image: Optional[QImage] = None
        self._jelly_clean_image: Optional[QImage] = None
        self._jelly_base_geometry: Optional[QRect] = None
        self._jelly_stop_rect: Optional[QRectF] = None
        self._jelly_progress_rect: Optional[QRectF] = None
        self._jelly_status_rect: Optional[QRectF] = None
        self._jelly_stop_polygon: Optional[QPolygonF] = None
        self._jelly_t0 = 0.0
        self._jelly_timer = QTimer(self)
        self._jelly_timer.setInterval(16)
        self._jelly_timer.timeout.connect(self._on_jelly_tick)

        self._build_ui()
        self._apply_qss()
        self._center_on_screen()
        self._refresh_target_text()
        self._set_status("就绪  ·  添加音频后开始", "muted",
                         en="Ready  ·  Add audio to begin")
        self._ensure_output_dir(announce=False)
        self._refresh_disk_estimate()

    # ------------------------------------------------------------------ UI
    def _window_title(self) -> str:
        return f"{tr(self.EDITION_NAME_CN, self.EDITION_NAME_EN)}  {self.EDITION_VERSION}"

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 20)
        outer.setSpacing(0)

        self.surface = QFrame()
        self.surface.setObjectName("surface")
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(46)
        shadow.setOffset(0, 14)
        shadow.setColor(QColor(0, 0, 0, 190))
        self.surface.setGraphicsEffect(shadow)
        outer.addWidget(self.surface)

        root = QVBoxLayout(self.surface)
        root.setContentsMargins(32, 15, 32, 13)
        root.setSpacing(0)

        root.addWidget(self._build_titlebar())
        root.addSpacing(7)
        # 拖放提示、文件队列、添加/删除/清空合并在同一个圆角面板里。
        self.queue_panel = QueuePanel()
        self.drop = self.queue_panel          # 兼容旧自检 / 运行中禁用的别名
        self.queue_panel.filesDropped.connect(self.add_files)
        self.queue_panel.addRequested.connect(self.pick_files)
        self.queue_panel.deleteRequested.connect(self.remove_selected)
        self.queue_panel.clearRequested.connect(self.clear_files)
        self.file_list = self.queue_panel.file_list
        self.count_pill = self.queue_panel.count_pill
        self.add_btn = self.queue_panel.add_btn
        self.del_btn = self.queue_panel.del_btn
        self.clear_btn = self.queue_panel.clear_btn
        self.file_list.itemSelectionChanged.connect(self._on_selection_changed)
        root.addWidget(self.queue_panel)
        root.addSpacing(10)
        root.addWidget(self._build_controls())
        root.addSpacing(12)
        root.addLayout(self._build_actions())
        root.addSpacing(5)
        self.progress_bar = GlowProgress()
        self.progress = self.progress_bar      # 兼容旧测试中对进度条对象的引用
        root.addWidget(self.progress_bar)
        root.addSpacing(7)
        root.addWidget(self._build_output_row())
        root.addSpacing(2)
        self.disk_label = ElidedLabel("")
        self.disk_label.setObjectName("diskEstimate")
        self.disk_label.setFont(font("Microsoft YaHei UI", 9.4))
        self.disk_label.setStyleSheet(f"color:{C_MUTED}; padding-left:22px;")
        self.disk_label.setFixedHeight(18)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(9)
        bottom.addWidget(self.disk_label, 1)
        self.lang_zh = self._make_lang_checkbox("中文", "zh")
        self.lang_en = self._make_lang_checkbox("ENGLISH", "en")
        bottom.addWidget(self.lang_zh, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        bottom.addWidget(self.lang_en, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(bottom)
        root.addStretch(1)
        self._sync_language_switches()

    def _make_lang_checkbox(self, text: str, lang: str) -> QCheckBox:
        cb = QCheckBox(text)
        cb.setObjectName("langToggle")
        cb.setFont(font("Microsoft YaHei UI", 8.0))
        cb.setCursor(Qt.CursorShape.PointingHandCursor)
        cb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        cb.setFixedHeight(18)
        cb.clicked.connect(lambda checked=False, lang=lang: self._on_language_clicked(lang))
        return cb

    def _sync_language_switches(self):
        for cb, lang in ((getattr(self, "lang_zh", None), "zh"),
                         (getattr(self, "lang_en", None), "en")):
            if cb is not None:
                cb.blockSignals(True)
                cb.setChecked(ui_language() == lang)
                cb.blockSignals(False)

    def _on_language_clicked(self, lang: str):
        if lang == ui_language():
            self._sync_language_switches()
            return
        set_ui_language(lang)
        self._apply_language()

    def _build_titlebar(self) -> QWidget:
        bar = QWidget()
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(LogoMark())
        brand = BiLabel(self.EDITION_NAME_CN, self.EDITION_NAME_EN, 15.0, 7.0,
                        C_TEXT, C_MUTED, QFont.Weight.DemiBold)
        lay.addWidget(brand)
        ver = QLabel(self.EDITION_BADGE or self.EDITION_VERSION)
        ver.setFont(mono_font(7.6, QFont.Weight.Medium))
        ver.setStyleSheet(
            f"color:{C_ACCENT}; background:rgba(123,232,198,22); border:1px solid rgba(123,232,198,62);"
            "border-radius:8px; padding:1px 6px;"
        )
        lay.addWidget(ver)
        lay.addStretch(1)
        local = QLabel(tr(self.EDITION_LOCAL_ZH, self.EDITION_LOCAL_EN))
        local.setFont(font("Microsoft YaHei UI", 9.0))
        local.setStyleSheet("color:#a49586;")
        self.local_label = local
        lay.addWidget(local)
        lay.addSpacing(8)
        self.min_btn = WindowButton("—")
        self.close_btn = WindowButton("×", danger=True)
        self.min_btn.clicked.connect(self.showMinimized)
        self.close_btn.clicked.connect(self.close)
        lay.addWidget(self.min_btn)
        lay.addWidget(self.close_btn)
        return bar

    def _make_secondary_button(self, text: str, parent=None) -> QPushButton:
        b = QPushButton(text, parent)
        b.setObjectName("secondaryButton")
        b.setFont(font("Microsoft YaHei UI", 10.0, QFont.Weight.Medium))
        b.setFixedHeight(32)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return b

    def _build_queue_toolbar(self) -> QHBoxLayout:
        lay = QHBoxLayout()
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(8)
        title = QLabel(tr("文件队列", "FILE QUEUE"))
        title.setFont(font("Microsoft YaHei UI", 12.5, QFont.Weight.DemiBold))
        title.setStyleSheet(f"color:{C_TEXT_SOFT};")
        lay.addWidget(title)
        self.count_pill = QLabel(tr("0 个文件", "0 files"))
        self.count_pill.setFont(font("Microsoft YaHei UI", 9.0))
        self.count_pill.setStyleSheet(
            "color:#8fddca; background:rgba(123,232,198,18); border-radius:9px; padding:2px 9px;"
        )
        lay.addWidget(self.count_pill)
        lay.addStretch(1)
        self.add_btn = self._make_secondary_button(tr("＋  添加文件", "+  ADD FILES"))
        self.del_btn = self._make_secondary_button(tr("－  删除所选", "−  REMOVE SELECTED"))
        self.clear_btn = self._make_secondary_button(tr("清空", "CLEAR"))
        self.clear_btn.setProperty("role", "danger")
        self.add_btn.clicked.connect(self.pick_files)
        self.del_btn.clicked.connect(self.remove_selected)
        self.clear_btn.clicked.connect(self.clear_files)
        lay.addWidget(self.add_btn)
        lay.addWidget(self.del_btn)
        lay.addWidget(self.clear_btn)
        return lay

    def _slider_block(self, slider: QSlider, left: str, center: str, right: str) -> QWidget:
        w = QWidget()
        w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(slider)
        ticks = QHBoxLayout()
        ticks.setContentsMargins(2, 0, 2, 0)
        ticks.setSpacing(0)
        lbl_style = "color:#7e7064; font-size:9px; background:transparent;"
        l = QLabel(left); l.setStyleSheet(lbl_style); l.setFont(mono_font(8.0))
        c = QLabel(center); c.setStyleSheet(lbl_style); c.setFont(mono_font(8.0))
        r = QLabel(right); r.setStyleSheet(lbl_style); r.setFont(mono_font(8.0))
        ticks.addWidget(l)
        ticks.addStretch(1); ticks.addWidget(c); ticks.addStretch(1)
        ticks.addWidget(r)
        v.addLayout(ticks)
        return w

    def _track_label(self, zh: str, en: str) -> BiLabel:
        lab = BiLabel(zh, en, 12.0, 6.0, C_TEXT_SOFT, C_DIM)
        lab.setFixedWidth(104)
        return lab

    @staticmethod
    def _style_slider(s: QSlider):
        s.setStyleSheet(
            "QSlider{background:transparent;height:22px;outline:none;}"
            "QSlider::groove:horizontal{height:4px;background:#483c33;border-radius:2px;}"
            "QSlider::sub-page:horizontal{background:qlineargradient(x1:0,y1:0,x2:1,y2:0,"
            "stop:0 #58d4b5,stop:1 #86ebd0);border-radius:2px;}"
            "QSlider::add-page:horizontal{background:#483c33;border-radius:2px;}"
            "QSlider::handle:horizontal{background:#f0fbf8;width:16px;height:16px;margin:-7px 0;"
            "border:2px solid #69d9bd;border-radius:9px;}"
            "QSlider::handle:hover{background:#ffffff;border-color:#96f2da;}"
            "QSlider::handle:pressed{background:#a6f1de;border-color:#c7ffef;}"
            "QSlider::handle:disabled{background:#7d7064;border-color:#786b5f;}"
        )
        s.setFixedHeight(22)
        s.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        s.setCursor(Qt.CursorShape.PointingHandCursor)

    def _build_controls(self) -> QFrame:
        card = QFrame()
        card.setObjectName("controlPanel")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 12, 22, 13)
        lay.setSpacing(0)

        # --- processing row ------------------------------------------------
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(10)
        section = BiLabel("处理参数", "PROCESSING", 12.5, 6.2,
                          C_TEXT_SOFT, C_DIM, QFont.Weight.DemiBold)
        head.addWidget(section)
        head.addStretch(1)
        qual_lab = BiLabel(self.QUALITY_LABEL_ZH, self.QUALITY_LABEL_EN,
                           10.5, 5.6, C_MUTED, C_DIM)
        head.addWidget(qual_lab)
        self.quality_combo = QComboBox()
        self.quality_combo.setObjectName("formatCombo")
        self.quality_combo.setFont(font("Microsoft YaHei UI", 9.8))
        self.quality_combo.setFixedWidth(140 if _UI_LANGUAGE == "en" else 120)
        self.quality_combo.setFixedHeight(34)
        self.quality_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for zh, en, data in self.QUALITY_CHOICES:
            self.quality_combo.addItem(tr(zh, en), data)
        self.quality_combo.setToolTip(tr(self.QUALITY_TOOLTIP_ZH,
                                         self.QUALITY_TOOLTIP_EN))
        self.quality_combo.currentIndexChanged.connect(self._on_quality_changed)
        head.addWidget(self.quality_combo)
        head.addSpacing(6)
        fmt_lab = BiLabel("输出格式", "FORMAT", 10.5, 5.6, C_MUTED, C_DIM)
        head.addWidget(fmt_lab)
        self.format_combo = QComboBox()
        self.format_combo.setObjectName("formatCombo")
        self.format_combo.setFont(font("Microsoft YaHei UI", 9.8))
        self.format_combo.setFixedWidth(170)
        self.format_combo.setFixedHeight(34)
        self.format_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for fmt_id in ("flac", "opus", "aac"):
            spec = OUTPUT_FORMAT_SPECS[fmt_id]
            # 下拉框内用短标题，完整规格保留在提示和运行状态/导出信息里。
            short_label = {"flac": (tr("FLAC 无损", "FLAC lossless")),
                           "opus": "Opus 220k",
                           "aac": "AAC VBR"}.get(fmt_id, spec["label"])
            self.format_combo.addItem(short_label, fmt_id)
        self.format_combo.setToolTip(tr("FLAC 无损；Opus、AAC 有损。",
                                        "FLAC is lossless; Opus and AAC are lossy."))
        self.format_combo.currentIndexChanged.connect(self._on_format_changed)
        head.addWidget(self.format_combo)
        lay.addLayout(head)
        lay.addSpacing(8)
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background:#392f28;border:none;")
        lay.addWidget(sep)
        lay.addSpacing(10)

        # --- pitch row ------------------------------------------------------
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(11)
        row.addWidget(self._track_label("音高", "PITCH"))
        self.pitch_slider = QSlider(Qt.Orientation.Horizontal)
        self.pitch_slider.setRange(-120, 120)          # 0.1 半音一步
        self.pitch_slider.setSingleStep(1)
        self.pitch_slider.setPageStep(10)
        self.pitch_slider.setValue(0)
        self.pitch_slider.setMinimumWidth(380)
        self._style_slider(self.pitch_slider)
        row.addWidget(self._slider_block(self.pitch_slider, "−12", "0", "+12"), 1)
        self.pitch_spin = CleanDoubleSpinBox(decimals=2)
        self.pitch_spin.setRange(-1200.0, 1200.0)
        self.pitch_spin.setSingleStep(0.1)
        self.pitch_spin.setValue(0.0)
        self.pitch_spin.setFixedWidth(94)
        self.pitch_spin.setToolTip(tr("单位：半音。正数升调，负数降调。",
                                      "Semitones. Positive raises pitch; negative lowers it."))
        self.pitch_slider.valueChanged.connect(self._on_pitch_slider)
        self.pitch_spin.valueChanged.connect(self._on_pitch_spin)
        row.addWidget(self.pitch_spin)
        unit = BiLabel("半音", "ST", 9.6, 5.2, C_MUTED, C_DIM)
        unit.setFixedWidth(38)
        row.addWidget(unit)
        lay.addLayout(row)

        # --- zoom row -------------------------------------------------------
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(11)
        row.addWidget(self._track_label("时长倍率", "TIME SCALE"))
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(20, 400)             # 0.20 … 4.00，步长 0.01
        self.zoom_slider.setSingleStep(1)
        self.zoom_slider.setPageStep(10)
        self.zoom_slider.setValue(120)
        self._style_slider(self.zoom_slider)
        row.addWidget(self._slider_block(self.zoom_slider, "0.20×", "", "4.00×"), 1)
        self.zoom_spin = CleanDoubleSpinBox(decimals=4)
        self.zoom_spin.setRange(0.0001, 1000000.0)
        self.zoom_spin.setSingleStep(0.05)
        self.zoom_spin.setValue(1.2)
        self.zoom_spin.setFixedWidth(94)
        self.zoom_spin.setToolTip(tr("大于 1 变长，小于 1 变短。",
                                     "Above 1 stretches; below 1 shortens."))
        self.zoom_slider.valueChanged.connect(self._on_zoom_slider)
        self.zoom_spin.valueChanged.connect(self._on_zoom_spin)
        row.addWidget(self.zoom_spin)
        unit = BiLabel("倍", "×", 9.6, 5.2, C_MUTED, C_DIM)
        unit.setFixedWidth(38)
        row.addWidget(unit)
        lay.addLayout(row)

        # --- target row -----------------------------------------------------
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(11)
        row.addWidget(self._track_label("目标长度", "TARGET LENGTH"))
        self.target_edit = QLineEdit()
        self.target_edit.setObjectName("targetEdit")
        self.target_edit.setFont(mono_font(11.5, QFont.Weight.Medium))
        self.target_edit.setFixedWidth(170)
        self.target_edit.setFixedHeight(36)
        self.target_edit.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.target_edit.setPlaceholderText("—")
        self.target_edit.setToolTip(tr("可输入 mm:ss.mmm 或秒数。",
                                       "Enter mm:ss.mmm or seconds."))
        self.target_edit.editingFinished.connect(self._on_target_edited)
        row.addWidget(self.target_edit)
        self.ref_label = ElidedLabel(tr("与时长倍率联动", "Linked to time scale"))
        self.ref_label.setFont(font("Microsoft YaHei UI", 9.3))
        self.ref_label.setStyleSheet(f"color:{C_DIM};")
        row.addWidget(self.ref_label, 1)
        lay.addLayout(row)
        lay.addSpacing(2)
        return card

    def _build_actions(self) -> QHBoxLayout:
        lay = QHBoxLayout()
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.start_btn = BiButton("▶  开始", "START", "start")
        self.start_btn.setFixedSize(150, 46)
        self.start_btn.clicked.connect(self.start_processing)
        self.stop_btn = BiButton("■  中断", "STOP", "stop")
        self.stop_btn.setFixedSize(122, 46)
        self.stop_btn.clicked.connect(self.interrupt_processing)
        self.stop_btn.setEnabled(False)
        self.status_label = ElidedLabel("")
        self.status_label.setFont(font("Microsoft YaHei UI", 10.3))
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.status_label.setStyleSheet(f"color:{C_MUTED};")
        lay.addWidget(self.start_btn)
        lay.addWidget(self.stop_btn)
        lay.addSpacing(6)
        lay.addWidget(self.status_label, 1)
        return lay

    def _build_output_row(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("outputBar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(22, 8, 22, 8)
        lay.setSpacing(11)
        lab = BiLabel("输出目录", "OUTPUT FOLDER", 12.0, 6.0, C_TEXT_SOFT, C_DIM)
        lab.setFixedWidth(104)
        lay.addWidget(lab)
        self.output_edit = QLineEdit()
        self.output_edit.setObjectName("outputEdit")
        self.output_edit.setFont(font("Microsoft YaHei UI", 10.5))
        self.output_edit.setFixedHeight(36)
        self.output_edit.setPlaceholderText(tr("（默认）原始文件夹", "(default) source folder"))
        self.output_edit.setToolTip(
            tr(f"默认写入源文件所在目录；源目录不可写时改用 {V1_FALLBACK_OUTPUT_DIR}。",
               f"Writes next to the source file by default; if the source folder is not writable, uses {V1_FALLBACK_OUTPUT_DIR}."))
        self.output_edit.editingFinished.connect(self._on_output_edited)
        lay.addWidget(self.output_edit, 1)
        self.browse_btn = BiButton("浏览…", "BROWSE")
        self.browse_btn.setFixedHeight(36)
        self.browse_btn.clicked.connect(self.choose_output_dir)
        lay.addWidget(self.browse_btn)
        return bar

    # ------------------------------------------------------------------ QSS
    def _apply_qss(self):
        self.setStyleSheet(f"""
        QWidget {{
            color: {C_TEXT};
            font-family: "Microsoft YaHei UI";
            font-size: 13px;
        }}
        QFrame#surface {{
            background: qlineargradient(x1:0, y1:0, x2:0.25, y2:1,
                stop:0 {C_BG_TOP}, stop:0.55 #28221e, stop:1 {C_BG_BOTTOM});
            border: 1px solid #4c4036;
            border-radius: 26px;
        }}
        QFrame#controlPanel {{
            background: {C_PANEL};
            border: 1px solid {C_BORDER_SOFT};
            border-radius: 17px;
        }}
        QFrame#outputBar {{
            background: {C_PANEL};
            border: 1px solid {C_BORDER_SOFT};
            border-radius: 14px;
        }}
        QListWidget#fileList {{
            background: transparent;
            border: none;
            border-radius: 0px;
            padding: 2px 0px 0px 0px;
            outline: 0;
            color: {C_TEXT};
            selection-background-color: transparent;
        }}
        QListWidget#fileList::item {{
            background: transparent;
            border: none;
        }}
        QListWidget#fileList::item:selected {{
            background: transparent;
        }}
        QScrollBar:vertical {{
            background: transparent;
            width: 8px;
            margin: 6px 0 6px 0;
        }}
        QScrollBar::handle:vertical {{
            background: #57493d;
            border-radius: 4px;
            min-height: 28px;
        }}
        QScrollBar::handle:vertical:hover {{ background: #756150; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        QPushButton#secondaryButton {{
            background: #312a25;
            border: 1px solid #493d33;
            border-radius: 9px;
            color: #e8dccf;
            padding: 0 13px;
        }}
        QPushButton#secondaryButton:hover {{
            background: #42382f;
            border-color: #6b5747;
            color: #fbf6ef;
        }}
        QPushButton#secondaryButton:pressed {{ background: #2b2420; }}
        QPushButton#secondaryButton[role="danger"]:hover {{
            background: {C_DANGER_BG};
            border-color: #6c424b;
            color: #ffb1b5;
        }}
        QPushButton#secondaryButton:disabled {{
            background: #2a2420;
            border-color: #352d26;
            color: #756a5f;
        }}
        QLineEdit {{
            background: #1d1815;
            border: 1px solid #4a3d33;
            border-radius: 9px;
            color: #f4ebe0;
            padding: 0 11px;
            selection-background-color: #3a7d6e;
            selection-color: #f4fbf8;
        }}
        QLineEdit:focus {{ border: 1px solid #62c9ad; background: #211c18; }}
        QLineEdit:disabled {{ color: #7f7165; border-color: #322b25; background: #201b18; }}
        QLineEdit#targetEdit {{
            background: #1d1815;
            border: 1px solid #4a3d33;
            color: #def7ef;
            padding: 0 12px;
        }}
        QLineEdit#targetEdit:focus {{ border: 1px solid #62c9ad; background: #211c18; }}
        QLineEdit#targetEdit:disabled {{ color: #7c6e62; background: #201b18; }}
        QPushButton#startButton {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                stop:0 #8fefd6, stop:0.55 #70e0c2, stop:1 #62cfed);
            color: #12241f;
            border: none;
            border-radius: 12px;
            font-size: 14px;
            font-weight: 700;
            padding: 0 22px;
        }}
        QPushButton#startButton:hover {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                stop:0 #b2fae7, stop:0.55 #8cf1d7, stop:1 #7fddf7);
        }}
        QPushButton#startButton:pressed {{ background: #58cdaa; }}
        QPushButton#startButton:disabled {{
            background: #3a2f28;
            color: #7a6c60;
        }}
        QPushButton#stopButton {{
            background: #2d2722;
            border: 1px solid #4e403f;
            border-radius: 12px;
            color: #a49586;
            font-size: 13px;
            font-weight: 600;
            padding: 0 18px;
        }}
        QPushButton#stopButton:enabled {{
            background: #38292a;
            border: 1px solid #6c4650;
            color: #ffb1b5;
        }}
        QPushButton#stopButton:enabled:hover {{
            background: #49323a;
            border-color: #a25d6c;
            color: #ffd0d2;
        }}
        QPushButton#stopButton:disabled {{
            background: #2a2420;
            border: 1px solid #372e27;
            color: #786b5f;
        }}
        QToolTip {{
            background: #1a1512;
            color: #efe4d6;
            border: 1px solid #5c4d40;
            padding: 5px 8px;
        }}
        QComboBox#formatCombo {{
            background: #1d1815;
            color: {C_TEXT_SOFT};
            border: 1px solid #4a3d33;
            border-radius: 9px;
            padding: 0 28px 0 11px;
            font-weight: 600;
        }}
        QComboBox#formatCombo:hover {{ border-color: {C_ACCENT}; color: #ffffff; }}
        QComboBox#formatCombo:disabled {{ color: #776a5e; border-color: #372e27; }}
        QComboBox#formatCombo::drop-down {{ border: none; width: 24px; }}
        QComboBox#formatCombo::down-arrow {{
            width: 0px; height: 0px;
            border-left: 5px solid transparent;
            border-right: 5px solid transparent;
            border-top: 6px solid {C_ACCENT};
            margin-right: 8px;
        }}
        QComboBox#formatCombo QAbstractItemView {{
            background: #241f1b;
            color: {C_TEXT};
            selection-background-color: #31554b;
            selection-color: #ffffff;
            border: 1px solid #5c4d40;
            outline: 0;
            padding: 4px;
            font-size: 13px;
        }}
        QCheckBox#langToggle {{
            color: #7f7165;
            background: transparent;
            spacing: 4px;
            padding: 0px;
        }}
        QCheckBox#langToggle:hover {{ color: #c7b8a7; }}
        QCheckBox#langToggle::indicator {{
            width: 10px;
            height: 10px;
            border: 1px solid #6b5a4c;
            border-radius: 2px;
            background: #1d1815;
        }}
        QCheckBox#langToggle::indicator:hover {{ border-color: #9d8b79; }}
        QCheckBox#langToggle::indicator:checked {{
            background: #7be8c6;
            border-color: #7be8c6;
        }}
        """)

    # ------------------------------------------------------------------ language
    def _apply_language(self):
        """把整个界面切换到当前语言（zh / en），状态、队列与计数一起刷新。"""
        self.setWindowTitle(self._window_title())
        app = QApplication.instance()
        if app is not None:
            app_name = tr(self.EDITION_NAME_CN, self.EDITION_NAME_EN)
            app.setApplicationName(app_name)
            app.setApplicationDisplayName(app_name)
        for w in self.findChildren(BiLabel):
            w.refresh_language()
        for w in self.findChildren(BiButton):
            w.refresh_language()
        self.local_label.setText(tr(self.EDITION_LOCAL_ZH, self.EDITION_LOCAL_EN))
        self._apply_combo_language()
        self._apply_tooltip_language()
        for row in getattr(self, "_rows", []):
            row.retranslate()
        self.queue_panel.retranslate()
        self._refresh_target_text()
        self._render_status()
        self._sync_language_switches()
        self.update()

    def _apply_combo_language(self):
        self.quality_combo.setFixedWidth(140 if _UI_LANGUAGE == "en" else 120)
        quality = ((zh, en) for zh, en, _data in self.QUALITY_CHOICES)
        for idx, pair in enumerate(quality):
            if idx < self.quality_combo.count():
                self.quality_combo.setItemText(idx, tr(*pair))
        self.quality_combo.setToolTip(tr(self.QUALITY_TOOLTIP_ZH,
                                         self.QUALITY_TOOLTIP_EN))
        fmt_labels = {"flac": ("FLAC 无损", "FLAC lossless"),
                      "opus": ("Opus 220k", "Opus 220k"),
                      "aac": ("AAC VBR", "AAC VBR")}
        for idx in range(self.format_combo.count()):
            fid = self.format_combo.itemData(idx)
            if fid in fmt_labels:
                self.format_combo.setItemText(idx, tr(*fmt_labels[fid]))
        self.format_combo.setToolTip(tr("FLAC 无损；Opus、AAC 有损。",
                                        "FLAC is lossless; Opus and AAC are lossy."))

    def _apply_tooltip_language(self):
        self.pitch_spin.setToolTip(tr("单位：半音。正数升调，负数降调。",
                                      "Semitones. Positive raises pitch; negative lowers it."))
        self.zoom_spin.setToolTip(tr("大于 1 变长，小于 1 变短。",
                                     "Above 1 stretches; below 1 shortens."))
        self.target_edit.setToolTip(tr("可输入 mm:ss.mmm 或秒数。",
                                       "Enter mm:ss.mmm or seconds."))
        self.output_edit.setPlaceholderText(tr("（默认）原始文件夹", "(default) source folder"))
        self.output_edit.setToolTip(
            tr(f"默认写入源文件所在目录；源目录不可写时改用 {V1_FALLBACK_OUTPUT_DIR}。",
               f"Writes next to the source file by default; if the source folder is not writable, uses {V1_FALLBACK_OUTPUT_DIR}."))

    # ------------------------------------------------------------------ window
    def _center_on_screen(self):
        screen = QApplication.instance().primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.center().x() - self.width() // 2, geo.center().y() - self.height() // 2)

    # ------------------------------------------------------------------ jelly
    def _jelly_period_factor(self) -> float:
        """V1 单一 CPU 路径：保持原动画周期。"""
        return 1.0

    def _jelly_envelope(self, elapsed: float) -> float:
        """慢幅度包络：相位0.75起步，t=0时恰为0；周期9.6秒。"""
        period = JELLY_ENVELOPE_PERIOD_S * self._jelly_period_factor()
        phase = (elapsed / period + JELLY_ENVELOPE_PHASE) % 1.0
        return 0.5 * (1.0 + math.sin(2.0 * math.pi * phase))

    def _jelly_top_scale(self, elapsed: float) -> float:
        """顶边宽度倍率：快正弦晃动 × 慢正弦幅度包络。"""
        factor = self._jelly_period_factor()
        envelope = self._jelly_envelope(elapsed)
        wave = math.sin(2.0 * math.pi * elapsed / (JELLY_WOBBLE_PERIOD_S * factor))
        return 1.0 - JELLY_AMPLITUDE * envelope * wave

    def _jelly_transform(self, top_scale: float) -> Optional[QTransform]:
        """把原窗口截图(1040×836)映射为底边固定在y=816的对称梯形。"""
        geo = self._jelly_base_geometry
        if geo is None:
            return None
        bw = float(geo.width())
        bh = float(geo.height())
        anchor = float(getattr(self, "_jelly_anchor_y", JELLY_ANCHOR_Y))
        # 投影矩阵在整张图上线性改变x缩放；反推y=height处倍率，使y=anchor处恰为1。
        # anchor以下只有透明外沿/阴影余量，可见的圆角主表面底边宽度严格不动。
        bottom_scale = top_scale + (1.0 - top_scale) * (bh / anchor)
        cx = float(self.width()) / 2.0
        half = bw / 2.0
        src = QPolygonF([QPointF(0.0, 0.0), QPointF(bw, 0.0),
                         QPointF(bw, bh), QPointF(0.0, bh)])
        dst = QPolygonF([
            QPointF(cx - half * top_scale, 0.0),
            QPointF(cx + half * top_scale, 0.0),
            QPointF(cx + half * bottom_scale, bh),
            QPointF(cx - half * bottom_scale, bh),
        ])
        t = QTransform()
        if not QTransform.quadToQuad(src, dst, t):
            return None
        return t

    def _jelly_stop_polygon_at(self, top_scale: float) -> Optional[QPolygonF]:
        rect = self._jelly_stop_rect
        t = self._jelly_transform(top_scale)
        if rect is None or t is None:
            return None
        corners = [QPointF(rect.left(), rect.top()), QPointF(rect.right(), rect.top()),
                   QPointF(rect.right(), rect.bottom()), QPointF(rect.left(), rect.bottom())]
        return QPolygonF([t.map(p) for p in corners])

    def _jelly_hits_stop(self, pos: QPointF) -> bool:
        if not self._jelly_active or self._jelly_stop_rect is None:
            return False
        scale = self._jelly_top_scale(time.monotonic() - self._jelly_t0)
        poly = self._jelly_stop_polygon_at(scale)
        if poly is None:
            return False
        # 小量容差；映射后的“中断”按钮仍是凸四边形。
        return poly.containsPoint(pos, Qt.FillRule.WindingFill)

    def _begin_jelly_animation(self):
        self._jelly_pending = False
        if (not JELLY_ANIMATION_ENABLED or not self._running or self._stopping
                or self._jelly_active or self._jelly_image is not None):
            return
        try:
            # 背景截图跳过进度条与状态文字。进度条保留顶层逐帧实时绘制；
            # 状态文字只在变化时重合成底图，不逐帧重画、不逐帧额外分配。
            self.progress_bar._jelly_suppress_paint = True
            self.status_label._jelly_suppress_paint = True
            try:
                image = self.grab().toImage()
            finally:
                self.progress_bar._jelly_suppress_paint = False
                self.status_label._jelly_suppress_paint = False
            geo = QRect(self.geometry())
            # Qt高DPI(如125%)时grab返回物理像素图(1040×836逻辑→1300×1045像素)。
            # 果冻底图、状态文字和命中坐标全部按逻辑像素在同一坐标系里合成，
            # 否则状态文字会按未缩放的物理尺寸画到错误位置，甚至伸出窗口。
            if image.width() != geo.width() or image.height() != geo.height():
                image = image.scaled(
                    geo.width(), geo.height(),
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)
            image.setDevicePixelRatio(1.0)
        except Exception:
            return
        if image.isNull():
            return
        self._jelly_clean_image = image.copy()   # 无进度条/无状态文字的干净底图
        self._jelly_image = image
        self._jelly_base_geometry = geo
        self._jelly_anchor_y = float(self.surface.geometry().bottom() + 1)
        top_left = self.stop_btn.mapTo(self, QPoint(0, 0))
        self._jelly_stop_rect = QRectF(float(top_left.x()), float(top_left.y()),
                                       float(self.stop_btn.width()), float(self.stop_btn.height()))
        bar_origin = self.progress_bar.mapTo(self, QPoint(0, 0))
        self._jelly_progress_rect = QRectF(
            float(bar_origin.x()), float(bar_origin.y()),
            float(self.progress_bar.width()), float(self.progress_bar.height()))
        status_origin = self.status_label.mapTo(self, QPoint(0, 0))
        self._jelly_status_rect = QRectF(
            float(status_origin.x()), float(status_origin.y()),
            float(self.status_label.width()), float(self.status_label.height()))
        # 把当前状态文字画进缓存的整窗截图；之后只有状态变化时才重合成。
        self._refresh_jelly_status_snapshot()
        # 隐藏真实控件：之后的整窗都是截图，仅父窗口的鼠标事件处理“中断”热区。
        self.surface.hide()
        expanded_w = max(int(JELLY_EXPANDED_WIDTH), geo.width())
        if (expanded_w - geo.width()) % 2:
            expanded_w += 1
        self.setFixedSize(expanded_w, geo.height())
        self.move(geo.x() - (expanded_w - geo.width()) // 2, geo.y())
        self._jelly_active = True
        self._jelly_t0 = time.monotonic()
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._jelly_timer.start()
        self.update()

    def _refresh_jelly_status_snapshot(self):
        """仅在状态文字变化时重合成整窗截图，保留原逐帧渲染路径。"""
        clean = getattr(self, "_jelly_clean_image", None)
        rect = getattr(self, "_jelly_status_rect", None)
        if clean is None or rect is None or clean.isNull():
            return
        # 用干净底图重开，避免旧的长状态文字残留；QWidget.grab 可对隐藏控件渲染。
        image = clean.copy()
        label_image = self.status_label.grab().toImage()
        if not label_image.isNull():
            tw = max(1, int(round(rect.width())))
            th = max(1, int(round(rect.height())))
            if label_image.width() != tw or label_image.height() != th:
                label_image = label_image.scaled(
                    tw, th,
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)
            label_image.setDevicePixelRatio(1.0)
            painter = QPainter(image)
            painter.drawImage(int(round(rect.x())), int(round(rect.y())), label_image)
            painter.end()
        self._jelly_image = image
        if getattr(self, "_jelly_active", False):
            self.update()

    def _end_jelly_animation(self):
        self._jelly_pending = False
        if self._jelly_timer.isActive():
            self._jelly_timer.stop()
        was_active = self._jelly_active
        self._jelly_active = False
        self._jelly_stop_polygon = None
        if was_active and self._jelly_base_geometry is not None:
            geo = QRect(self._jelly_base_geometry)
            self.setFixedSize(geo.width(), geo.height())
            self.setGeometry(geo)
            self.surface.show()
            self.unsetCursor()
            self._drag_active = False
            self._drag_pos = None
            try:
                self.layout().activate()
            except Exception:
                pass
            self.update()
        self._jelly_image = None
        self._jelly_clean_image = None
        self._jelly_base_geometry = None
        self._jelly_stop_rect = None
        self._jelly_progress_rect = None
        self._jelly_status_rect = None
        self._jelly_stop_polygon = None

    def _on_jelly_tick(self):
        if not self._running or not self._jelly_active:
            return
        self.update()

    def paintEvent(self, event):
        if self._jelly_active and self._jelly_image is not None and self._jelly_base_geometry is not None:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            scale = self._jelly_top_scale(time.monotonic() - self._jelly_t0)
            t = self._jelly_transform(scale)
            if t is not None:
                p.setTransform(t)
                geo = self._jelly_base_geometry
                p.drawImage(QRectF(0.0, 0.0, float(geo.width()), float(geo.height())),
                            self._jelly_image)
                # 进度条位于顶层：不烙进截图，每帧按当前进度/流光实时取像并用同一矩阵变形。
                if self._jelly_progress_rect is not None:
                    bar_image = QImage(int(self._jelly_progress_rect.width()),
                                       int(self._jelly_progress_rect.height()),
                                       QImage.Format.Format_ARGB32_Premultiplied)
                    bar_image.fill(Qt.GlobalColor.transparent)
                    bp = QPainter(bar_image)
                    self.progress_bar.paint_bar(bp, float(bar_image.width()),
                                                float(bar_image.height()))
                    bp.end()
                    bar_image.setDevicePixelRatio(1.0)
                    p.drawImage(self._jelly_progress_rect, bar_image)
            p.end()
            return
        super().paintEvent(event)

    def mousePressEvent(self, event):
        if self._jelly_active:
            if (event.button() == Qt.MouseButton.LeftButton and not self._stopping
                    and self._jelly_hits_stop(event.position())):
                event.accept()
                self.interrupt_processing()
            else:
                event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() < 66:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._drag_active = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._jelly_active:
            if self._jelly_hits_stop(event.position()):
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        if self._drag_active and self._drag_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._jelly_active:
            self._drag_active = False
            self._drag_pos = None
            event.accept()
            return
        self._drag_active = False
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def closeEvent(self, event):
        if self._running:
            self._set_status("正在处理中  ·  请先点击“中断”再关闭", "warn",
                             en="Processing  ·  click STOP before closing")
            event.ignore()
            return
        event.accept()

    # ------------------------------------------------------------------ status
    def _set_status(self, text: str, tone: str = "muted", en: Optional[str] = None):
        self._status_pair = (text, en if en is not None else text)
        self._status_tone = tone
        self._render_status()

    def _render_status(self):
        pair = getattr(self, "_status_pair", None)
        if not pair:
            return
        text = tr(pair[0], pair[1])
        tone = getattr(self, "_status_tone", "muted")
        colors = {"muted": C_MUTED, "ok": C_ACCENT, "warn": C_WARN,
                  "error": C_ERROR, "running": "#a9ddf7"}
        self.status_label._full = text
        self.status_label.setToolTip(text)
        self.status_label.setStyleSheet(f"color:{colors.get(tone, C_MUTED)}; background:transparent;")
        self.status_label._elide()
        if getattr(self, "_jelly_active", False):
            self._refresh_jelly_status_snapshot()

    # ------------------------------------------------------------------ files
    def _apply_auto_output_dir(self):
        """默认输出跟着第一个源文件的目录；源目录不可写时回退到可写工作区。"""
        self._auto_output_fallback = False
        if not self._output_auto:
            return
        if not self._rows:
            self.output_edit.clear()
            return
        src_dir = self._rows[0].path.parent
        if _directory_is_writable(src_dir):
            self.output_edit.setText(str(src_dir))
            return
        fallback = V1_FALLBACK_OUTPUT_DIR
        try:
            fallback.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self.output_edit.setText(str(fallback))
        self._auto_output_fallback = True

    def pick_files(self):
        if self._running:
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, tr("选择音频文件", "Select audio files"), str(Path.home()),
            tr("音频文件 (*.wav *.mp3 *.ogg *.opus *.flac *.m4a);;所有文件 (*.*)",
               "Audio files (*.wav *.mp3 *.ogg *.opus *.flac *.m4a);;All files (*.*)")
        )
        if paths:
            self.add_files(paths)

    def add_files(self, paths: list[str]):
        if self._running:
            return
        added = 0
        skipped = 0
        existing = {os.path.normcase(str(r.path.resolve())) for r in self._rows}
        first_new_item = None
        for raw in paths:
            try:
                p = Path(raw).expanduser()
                if not p.exists() or not p.is_file():
                    skipped += 1
                    continue
                p = p.resolve()
                if p.suffix.lower() not in SUPPORTED_EXT:
                    skipped += 1
                    continue
                key = os.path.normcase(str(p))
                if key in existing:
                    skipped += 1
                    continue
                meta = probe_audio(p)
                row = AudioRow(len(self._rows) + 1, p, meta)
                item = QListWidgetItem()
                item.setSizeHint(QSize(
                    max(40, int(self.file_list.viewport().width()) - 4), 59))
                item.setToolTip(str(p))
                self.file_list.addItem(item)
                self.file_list.setItemWidget(item, row)
                self._rows.append(row)
                existing.add(key)
                if first_new_item is None:
                    first_new_item = item
                added += 1
            except Exception:
                skipped += 1
        if first_new_item is not None:
            self.file_list.setCurrentItem(first_new_item)
            self.file_list.scrollToTop()
        self.file_list.refresh_item_widths()
        self._renumber_rows()
        if added and self._output_auto:
            self._apply_auto_output_dir()
        self._on_selection_changed()
        self._update_buttons()
        self._refresh_target_text()
        if added:
            if self._output_auto and self._auto_output_fallback:
                self._set_status(
                    f"已添加 {added} 个文件  ·  源目录不可写，输出已回退到 "
                    f"{self.output_edit.text()}", "warn",
                    en=f"Added {added} file(s)  ·  source folder not writable; "
                       f"output folder set to {self.output_edit.text()}")
            else:
                self._set_status(f"已添加 {added} 个文件  ·  就绪", "muted",
                                 en=f"Added {added} file(s)  ·  Ready")
        elif skipped:
            self._set_status("没有添加新文件（重复或不支持的格式）", "warn",
                             en="No new files added (duplicates or unsupported formats)")
        else:
            self._set_status("没有可添加的音频文件", "warn",
                             en="No audio files to add")

    def _renumber_rows(self):
        for i, row in enumerate(self._rows, 1):
            row.set_index(i)
        self.queue_panel.set_count(len(self._rows))

    def remove_selected(self):
        if self._running:
            return
        items = self.file_list.selectedItems()
        if not items:
            return
        for it in items:
            r = self.file_list.row(it)
            if r >= 0:
                taken = self.file_list.takeItem(r)
                row = self.file_list.itemWidget(taken) if taken is not None else None
        # takeItem 之后 itemWidget 已经不可靠：按剩余 item 重建 _rows
        self._rows = []
        for i in range(self.file_list.count()):
            w = self.file_list.itemWidget(self.file_list.item(i))
            if isinstance(w, AudioRow):
                self._rows.append(w)
        self._renumber_rows()
        if self._output_auto:
            if self._rows:
                self._apply_auto_output_dir()
            else:
                self.output_edit.clear()
                self._auto_output_fallback = False
        self._on_selection_changed()
        self._update_buttons()
        self._refresh_target_text()
        self._set_status(f"已删除 {len(items)} 个文件" if items else "就绪", "muted",
                         en=f"Removed {len(items)} file(s)" if items else "Ready")

    def clear_files(self):
        if self._running:
            return
        if not self._rows:
            return
        self.file_list.clear()
        self._rows = []
        self._renumber_rows()
        if self._output_auto:
            self.output_edit.clear()
            self._auto_output_fallback = False
        self._on_selection_changed()
        self._update_buttons()
        self._refresh_target_text()
        self._set_status("已清空文件队列  ·  就绪", "muted",
                         en="Queue cleared  ·  Ready")

    def _on_selection_changed(self):
        for i in range(self.file_list.count()):
            item = self.file_list.item(i)
            row = self.file_list.itemWidget(item)
            if isinstance(row, AudioRow):
                row.set_selected(item.isSelected())
        self._refresh_target_text()
        self._update_buttons()

    def _ref_row(self) -> Optional[AudioRow]:
        cur = self.file_list.currentItem()
        if cur is not None and cur.isSelected():
            w = self.file_list.itemWidget(cur)
            if isinstance(w, AudioRow):
                return w
        for it in self.file_list.selectedItems():
            w = self.file_list.itemWidget(it)
            if isinstance(w, AudioRow):
                return w
        return self._rows[0] if self._rows else None

    def _update_buttons(self):
        n = len(self._rows)
        sel = len(self.file_list.selectedItems()) if hasattr(self, "file_list") else 0
        if self._running:
            self.add_btn.setEnabled(False)
            self.del_btn.setEnabled(False)
            self.clear_btn.setEnabled(False)
            self.start_btn.setEnabled(False)
            self.stop_btn.setEnabled(True)
            self.start_btn.setToolTip("")
        else:
            self.add_btn.setEnabled(True)
            self.del_btn.setEnabled(sel > 0)
            self.clear_btn.setEnabled(n > 0)
            can_start = n > 0 and bool(self._disk_guard_ok)
            self.start_btn.setEnabled(can_start)
            self.start_btn.setToolTip(
                "" if can_start else tr(self._disk_guard_message,
                                        getattr(self, "_disk_guard_message_en", "")))
            self.stop_btn.setEnabled(False)
        self.drop.setEnabled(not self._running)
        for w in (self.quality_combo, self.format_combo, self.pitch_slider, self.pitch_spin,
                  self.zoom_slider, self.zoom_spin, self.browse_btn, self.output_edit):
            w.setEnabled(not self._running)
        # 目标长度：运行中也只读；无参照文件或无时长时禁用
        ref = self._ref_row()
        self.target_edit.setEnabled((not self._running) and ref is not None and ref.meta.duration is not None)

    # ------------------------------------------------------------------ sliders
    def _on_pitch_slider(self, v: int):
        if self._syncing:
            return
        self._syncing = True
        try:
            self.pitch_spin.setValue(v / 10.0)
        finally:
            self._syncing = False
        self._refresh_disk_estimate()

    def _on_pitch_spin(self, val: float):
        if self._syncing:
            return
        self._syncing = True
        try:
            self.pitch_slider.setValue(int(max(-120, min(120, round(val * 10.0)))))
        finally:
            self._syncing = False
        self._refresh_disk_estimate()

    def _on_zoom_slider(self, v: int):
        if self._syncing:
            return
        self._syncing = True
        try:
            self.zoom_spin.setValue(v / 100.0)
        finally:
            self._syncing = False
        self._refresh_target_text()

    def _on_zoom_spin(self, val: float):
        if self._syncing:
            return
        self._syncing = True
        try:
            self.zoom_slider.setValue(int(max(20, min(400, round(val * 100.0)))))
        finally:
            self._syncing = False
        self._refresh_target_text()

    def _refresh_format_availability(self):
        """Opus仅当队列所有输入采样率<88200Hz时可选；否则禁用该项。"""
        rows = list(getattr(self, "_rows", []))
        allow = True
        for r in rows:
            if not opus_input_rate_allowed(r.meta.sample_rate):
                allow = False
                break
        self._opus_available = bool(allow)
        try:
            item = self.format_combo.model().item(1)
            if item is not None:
                item.setEnabled(bool(allow))
                item.setToolTip(tr("Opus 有损编码。", "Opus is lossy.") if allow
                                else tr("当前输入不支持 Opus。",
                                        "Opus is not available for the current input."))
        except Exception:
            pass
        if not allow and (self.format_combo.currentData() == "opus"):
            # 已有高采样率文件时自动退回无损，别把不支持的任务留在Opus档。
            self.format_combo.blockSignals(True)
            try:
                self.format_combo.setCurrentIndex(0)
            finally:
                self.format_combo.blockSignals(False)
            if not self._running:
                self._set_status("当前输入不支持 Opus，已改用 FLAC。", "warn",
                                 en="The current input does not support Opus; switched to FLAC.")

    def _refresh_disk_estimate(self):
        """显示预计成品/峰值需求/目标目录可用空间；不足时禁用开始。"""
        if not hasattr(self, "disk_label"):
            return
        self._refresh_format_availability()
        rows = list(getattr(self, "_rows", []))
        out_text = self.output_edit.text().strip() if hasattr(self, "output_edit") else ""
        free = None
        out_path = None
        if out_text:
            try:
                out_path = Path(os.path.expandvars(os.path.expanduser(out_text)))
                free = int(shutil.disk_usage(str(out_path)).free)
            except Exception:
                free = None
        if not rows:
            self._disk_info = None
            self._disk_guard_ok = True
            self._disk_guard_message = ""
            self._disk_guard_message_en = ""
            msg = tr(f"可用空间 {human_size(free)}", f"{human_size(free)} free") if free is not None else ""
            self.disk_label.setStyleSheet(f"color:{C_MUTED}; padding-left:22px;")
            self.disk_label.setFullText(msg)
            self._update_buttons()
            return
        if free is None:
            self._disk_info = None
            self._disk_guard_ok = False
            self._disk_guard_message = "输出目录不可用，已禁止启动。"
            self._disk_guard_message_en = "Output folder is unavailable; starting is disabled."
            self.disk_label.setStyleSheet(f"color:{C_ERROR}; font-weight:600; padding-left:22px;")
            self.disk_label.setFullText(
                tr(self._disk_guard_message, self._disk_guard_message_en))
            self._update_buttons()
            return
        zoom = float(self.zoom_spin.value())
        pitch = float(self.pitch_spin.value())
        output_format = self.format_combo.currentData() or "flac"
        total_final = 0
        max_temp = 0
        m4a_temp_total = 0
        unknown = 0
        chunk_jobs = 0
        for r in rows:
            est = estimate_job_disk(r.meta, zoom, pitch, r.path.suffix,
                                    output_format=output_format)
            if est is None:
                unknown += 1
                continue
            total_final += int(est["final_bytes"])
            # transient：长输入分块 spool 只在单个文件处理期存在，故队列取最大值；
            # M4A 解码 WAV 整 run 保留，按全部累计。V1 无 FLAC 母版临时。
            max_temp = max(max_temp, int(est["transient_bytes"]))
            m4a_temp_total += int(est["m4a_temp_bytes"])
            if est.get("chunked"):
                chunk_jobs += 1
        if unknown:
            self._disk_info = None
            self._disk_guard_ok = False
            self._disk_guard_message = "无法读取部分文件时长，已禁止启动。"
            self._disk_guard_message_en = "Some file durations could not be read; starting is disabled."
            self.disk_label.setStyleSheet(f"color:{C_ERROR}; font-weight:600; padding-left:22px;")
            self.disk_label.setFullText(
                tr(self._disk_guard_message, self._disk_guard_message_en))
            self._update_buttons()
            return
        peak = int(total_final) + int(m4a_temp_total) + int(max_temp)
        required = int(math.ceil(peak * DISK_SPACE_MARGIN))
        ok = free > required
        detail = {
            "rows": len(rows), "chunk_jobs": chunk_jobs, "output_format": output_format,
            "final_bytes": int(total_final), "temp_max_bytes": int(max_temp),
            "m4a_temp_total_bytes": int(m4a_temp_total),
            "peak_required_bytes": int(peak),
            "required_with_margin_bytes": int(required),
            "free_bytes": int(free), "margin": DISK_SPACE_MARGIN, "ok": bool(ok),
        }
        self._disk_info = detail
        self._disk_guard_ok = bool(ok)
        if ok:
            msg = tr(f"预估成品 {human_size(total_final)}  ·  预计占用 {human_size(required)}"
                     f"  ·  可用 {human_size(free)}",
                     f"Estimated output {human_size(total_final)}  ·  estimated peak usage {human_size(required)}"
                     f"  ·  free {human_size(free)}")
            self._disk_guard_message = ""
            self._disk_guard_message_en = ""
            self.disk_label.setStyleSheet(f"color:{C_MUTED}; padding-left:22px;")
        else:
            zh_msg = f"磁盘空间不足：需要 {human_size(required)}，可用 {human_size(free)}。"
            en_msg = (f"Not enough disk space: need {human_size(required)}, "
                      f"available {human_size(free)}.")
            msg = tr(zh_msg, en_msg)
            self._disk_guard_message = zh_msg
            self._disk_guard_message_en = en_msg
            self.disk_label.setStyleSheet(f"color:{C_ERROR}; font-weight:600; padding-left:22px;")
        self.disk_label.setFullText(msg)
        self._update_buttons()

    def _refresh_target_text(self):
        self._refresh_target_text_core()
        self._refresh_disk_estimate()

    def _refresh_target_text_core(self):
        if not hasattr(self, "target_edit"):
            return
        ref = self._ref_row()
        # 只同步文件名提示；不覆盖正在编辑的文本（editingFinished 之后调用时也一致）。
        if ref is None:
            self.target_edit.setText("")
            self.ref_label.setFullText(tr("添加文件后，由时长倍率自动计算",
                                          "Add a file; calculated automatically from time scale"))
            return
        self.ref_label.setFullText(
            tr(f"参照  {ref.path.name}   ·   目标长度 ↔ 时长倍率",
               f"Reference  {ref.path.name}   ·   target length ↔ time scale"))
        dur = ref.meta.duration
        if dur is None or dur <= 0:
            self.target_edit.setText("")
            self.ref_label.setFullText(
                tr(f"参照  {ref.path.name}   ·   无法读取时长",
                   f"Reference  {ref.path.name}   ·   duration unreadable"))
            return
        val = self.zoom_spin.value()
        self.target_edit.setText(fmt_duration(dur * val, show_ms=True))

    def _on_target_edited(self):
        if self._syncing or self._running:
            return
        ref = self._ref_row()
        if ref is None or not ref.meta.duration or ref.meta.duration <= 0:
            self._refresh_target_text()
            return
        text = self.target_edit.text()
        try:
            target = parse_duration(text)
        except Exception:
            self._refresh_target_text()
            self._set_status("目标长度格式：mm:ss.mmm 或秒数，且必须大于 0", "warn",
                             en="Target length must be mm:ss.mmm or seconds, and greater than 0")
            return
        zoom = target / ref.meta.duration
        if zoom <= 0 or not math.isfinite(zoom):
            self._refresh_target_text()
            self._set_status("目标长度无效", "warn", en="Invalid target length")
            return
        self._syncing = True
        try:
            self.zoom_spin.setValue(min(self.zoom_spin.maximum(), max(self.zoom_spin.minimum(), zoom)))
            self.zoom_slider.setValue(int(max(20, min(400, round(zoom * 100.0)))))
        finally:
            self._syncing = False
        self._refresh_target_text()
        self._set_status(f"目标长度已更新  ·  时长倍率 {self.zoom_spin.value():g}×", "muted",
                         en=f"Target length updated  ·  time scale {self.zoom_spin.value():g}×")

    # ------------------------------------------------------------------ quality
    def _on_quality_changed(self, index: int = 0):
        if getattr(self, "_running", False):
            return
        self._refresh_disk_estimate()

    def _on_format_changed(self, index: int = 0):
        if hasattr(self, "format_combo"):
            self._refresh_disk_estimate()

    # ------------------------------------------------------------------ output
    def _ensure_output_dir(self, announce: bool = True) -> Optional[Path]:
        """把输出目录输入框解析成目录并当场创建（不存在时）。失败返回 None。"""
        text = self.output_edit.text().strip()
        if not text:
            if announce:
                self._set_status("请先指定输出目录", "warn",
                                 en="Please specify an output folder")
            return None
        out = Path(text)
        try:
            out = Path(os.path.expandvars(os.path.expanduser(text)))
            existed = out.exists()
            out.mkdir(parents=True, exist_ok=True)
            if not out.is_dir():
                raise NotADirectoryError(str(out))
            out = out.resolve()
            if not _directory_is_writable(out):
                if announce:
                    self._set_status(
                        f"输出目录不可写：{out}。请点“浏览…”换一个可写目录。", "error",
                        en=f"Output folder is not writable: {out}. Click BROWSE to choose a writable folder.")
                return None
            self.output_edit.setText(str(out))
            if announce and not existed:
                self._set_status(f"已创建输出目录  ·  {out}", "ok",
                                 en=f"Output folder created  ·  {out}")
            return out
        except PermissionError:
            if announce:
                self._set_status(
                    f"输出目录不可写：{out}。请点“浏览…”换一个可写目录。", "error",
                    en=f"Output folder is not writable: {out}. Click BROWSE to choose a writable folder.")
            return None
        except Exception:
            if announce:
                self._set_status("输出目录无法创建或不是目录", "error",
                                 en="Output folder could not be created or is not a directory")
            return None

    def _on_output_edited(self):
        if self._running:
            return
        if self.output_edit.text().strip():
            self._output_auto = False
        else:
            self._output_auto = True
            self._apply_auto_output_dir()
        self._ensure_output_dir(announce=True)
        self._refresh_disk_estimate()

    def choose_output_dir(self):
        if self._running:
            return
        start = self.output_edit.text().strip() or str(Path.home())
        d = QFileDialog.getExistingDirectory(
            self, tr("选择输出目录", "Select output folder"), start)
        if d:
            self.output_edit.setText(str(Path(d)))
            self._output_auto = False
            if self._ensure_output_dir(announce=False) is not None:
                self._set_status(f"输出目录已就绪  ·  {self.output_edit.text()}", "muted",
                                 en=f"Output folder ready  ·  {self.output_edit.text()}")
                self._refresh_disk_estimate()

    # ------------------------------------------------------------------ process
    def _unsupported_reason(self) -> Optional[tuple[str, str]]:
        pitch = self.pitch_spin.value()
        zoom = self.zoom_spin.value()
        if not math.isfinite(pitch) or not math.isfinite(zoom) or zoom <= 0:
            return ("音高须有限，时长倍率须为大于 0 的有限数",
                    "Pitch must be finite, and time scale must be finite and greater than 0")
        try:
            semis = 2.0 ** (pitch / 12.0)
        except OverflowError:
            semis = math.inf
        if not math.isfinite(semis) or semis <= 0:
            return ("音高偏移过大，超出可处理范围",
                    "Pitch shift is too large to process")
        ref = self._ref_row()
        if ref is not None and ref.meta.sample_rate and ref.meta.duration:
            # 仅作运行前的量级保护；真正取整与校验由后端子进程按解码帧数执行。
            # 后端规则：输入 fs<44100 且目标音高>0 → 先上采到48000再全程48000处理。
            in_sr = float(ref.meta.sample_rate)
            work_sr = 48000.0 if (in_sr < 44100.0 and pitch > 0.0) else in_sr
            n_est = max(1, int(round(ref.meta.duration * work_sr)))
            m_est = int(round(zoom * n_est))
            l_est = m_est * semis
            if m_est < 1 or l_est < 1:
                return ("当前时长倍率/音高组合过小，处理结果不足 1 帧；请增大倍率或提高音高",
                        "Time-scale/pitch combination is too small (result under 1 frame); "
                        "increase the time scale or pitch")
            if not math.isfinite(l_est) or max(m_est, l_est) > 2_000_000_000:
                return ("当前音高×时长组合需要超过 20 亿帧，超出单次处理上限；请减小倍率或音高",
                        "Pitch × time-scale combination exceeds 2 billion frames, "
                        "the per-run limit; reduce time scale or pitch")
        return None

    def start_processing(self):
        if self._running:
            return
        if not self._rows:
            self._set_status("请先添加音频文件", "warn",
                             en="Please add audio files first")
            return
        reason = self._unsupported_reason()
        if reason:
            self._set_status(reason[0], "warn", en=reason[1])
            return
        out_dir = self._ensure_output_dir(announce=True)
        if out_dir is None:
            return
        self._refresh_disk_estimate()
        if not self._disk_guard_ok:
            self._set_status(
                self._disk_guard_message or "磁盘空间不足，已禁止启动", "error",
                en=self._disk_guard_message_en or "Not enough disk space; starting is disabled")
            return

        # 固定开始时的队列快照，运行中不允许改列表。
        self._run_ratio = float(self.zoom_spin.value())
        self._run_pitch = float(self.pitch_spin.value())
        self._run_format = self.format_combo.currentData() or "flac"
        self._run_profile = self.quality_combo.currentData() or "standard"
        self._queue = list(self._rows)
        self._queue_index = 0
        self._done = 0
        self._failed = []
        self._stopping = False
        self._output_dir = out_dir
        # 记录运行前已存在的 v18 分块 spool；结束/失败/中断只删本次新增的。
        self._run_tmp_before = {
            p.name for p in out_dir.iterdir()
            if p.is_file() and (p.name.startswith(".noodle_v20_") or
                                p.name.startswith(".noodle_v21_stream_"))
        }
        # 临时目录也放在输出文件夹（M4A解码用），运行结束后统一清理。
        try:
            self._tempdir = tempfile.TemporaryDirectory(prefix="noodle_stretcher_",
                                                        dir=str(self._output_dir))
        except OSError as exc:
            self._tempdir = None
            self._set_status(
                f"无法在输出目录创建临时目录：{exc}。请点“浏览…”换一个可写目录。", "error",
                en=f"Could not create a temporary folder in the output folder: {exc}. "
                   f"Click BROWSE to choose a writable folder.")
            return
        self._progress_fraction = 0.0
        self._log_buf = ""
        self._run_chunk_total = 0
        self.progress_bar.set_progress(0.0)
        self._set_running(True)
        self._start_next_file()

    def _set_running(self, running: bool):
        self._running = running
        self.progress_bar.set_active(running)
        self._update_buttons()
        if running:
            if (JELLY_ANIMATION_ENABLED and not self._jelly_active
                    and not self._jelly_pending):
                self._jelly_pending = True
                # 等 _start_next_file 写完“正在处理 i/N”等状态后再截图。
                QTimer.singleShot(0, self._begin_jelly_animation)
        else:
            self._end_jelly_animation()

    def _start_next_file(self):
        if self._stopping:
            return
        total = len(self._queue)
        if self._queue_index >= total:
            self._finish_run(False)
            return
        row = self._queue[self._queue_index]
        self._set_status(f"正在处理 {self._queue_index + 1} / {total}  ·  {row.path.name}", "running",
                         en=f"Processing {self._queue_index + 1} / {total}  ·  {row.path.name}")
        self._log_tail = ""
        self._log_buf = ""
        self._run_chunk_total = 0
        self._run_engine = "v1"
        self._set_file_progress(0.04)
        src = row.path
        if src.suffix.lower() == ".m4a":
            tmp_in = Path(self._tempdir.name) / f"input_{self._queue_index:03d}.wav"
            try:
                decode_to_wav(src, tmp_in)
            except Exception as e:
                self._failed.append(tr(f"{src.name}（M4A 解码失败）",
                                       f"{src.name} (M4A decode failed)"))
                self._set_file_progress(1.0)
                self._queue_index += 1
                QTimer.singleShot(0, self._start_next_file)
                return
            src = tmp_in
        out_path = self._unique_output_path(row.path)
        self._current_output = out_path
        proc = QProcess(self)
        self._process = proc
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.setWorkingDirectory(str(APP_DIR))
        proc.readyReadStandardOutput.connect(self._on_process_output)
        proc.finished.connect(self._on_process_finished)
        proc.errorOccurred.connect(self._on_process_error)
        # V1 是唯一后端：最终 PCM 直接写 FLAC/Opus/AAC，不再经 UI 的 FLAC 母版转码。
        run_args = [
            str(src), str(out_path),
            "--ratio", repr(float(self._run_ratio)),
            "--pitch", repr(float(self._run_pitch)),
            "--profile", self._run_profile,
            "--output-format", self._run_format,
        ]
        if self.BACKEND_DEVICE != "cpu":
            run_args += ["--device", self.BACKEND_DEVICE,
                         "--stereo-mode", self.STEREO_MODE]
        if getattr(sys, "frozen", False):
            # GPU exe：用内部标志回到 GPU 核心；隐藏子进程自己的控制台。
            env = QProcessEnvironment.systemEnvironment()
            env.insert("NOODLE_STRETCHER_HIDDEN_CHILD", "1")
            proc.setProcessEnvironment(env)
            child = [sys.executable, "--gpu-backend"] + run_args
        else:
            child = [sys.executable, "-B", "-m", "noodle_stretcher.core.v1"] + run_args
        proc.start(sys.executable, child[1:])

    def _output_algo_tag(self) -> str:
        return "V1fast" if getattr(self, "_run_profile", "standard") == "fast" else "V1"

    def _unique_output_path(self, src: Path) -> Path:
        stem = src.stem
        ratio = f"{self._run_ratio:.7g}"
        pitch = ""
        if abs(self._run_pitch) > 1e-12:
            pitch = f"_p{self._run_pitch:+g}st"
        spec = OUTPUT_FORMAT_SPECS.get(self._run_format) or OUTPUT_FORMAT_SPECS["flac"]
        algo_tag = self._output_algo_tag()
        base = self._output_dir / f"{stem}_{algo_tag}_x{ratio}{pitch}{spec['tag']}{spec['suffix']}"
        candidate = base
        n = 2
        while candidate.exists():
            candidate = self._output_dir / f"{stem}_{algo_tag}_x{ratio}{pitch}{spec['tag']}_{n}{spec['suffix']}"
            n += 1
        return candidate

    def _on_process_output(self):
        proc = self._process
        if proc is None:
            return
        try:
            data = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace")
            self._log_tail = (self._log_tail + data)[-6000:]
            self._log_buf += data
        except Exception:
            return
        while "\n" in self._log_buf:
            line, self._log_buf = self._log_buf.split("\n", 1)
            self._handle_log_line(line)

    def _handle_log_line(self, line: str):
        """V1 子进程的阶段日志 → 阶段进度（底层 v18/v19 仍用原日志标签）。"""
        s = line.strip()
        if not s:
            return
        low = s.lower()
        if low.startswith("[v18] chunked plan"):
            mc = re.search(r"chunks=(\d+)", low)
            if mc:
                self._run_chunk_total = max(1, int(mc.group(1)))
                self._set_chunk_status(0, self._run_chunk_total)
            self._set_file_progress(0.03)
            return
        m = re.match(r"\[v18\] chunk (\d+)/(\d+) done", low)
        if m:
            i = int(m.group(1))
            n = max(1, int(m.group(2)))
            self._run_chunk_total = n
            self._set_file_progress(0.05 + 0.80 * i / n)
            self._set_chunk_status(i, n)
            return
        if low.startswith("[v18] plan "):
            self._set_file_progress(0.08)
            return
        m = re.match(r"\[v19\] band (\d+)/(\d+) done", low)
        if m:
            i = int(m.group(1))
            n = max(1, int(m.group(2)))
            self._set_file_progress(0.08 + 0.76 * i / n)
            return
        if low.startswith("[v19] parallel bands done"):
            self._set_file_progress(0.86)
            return
        if low.startswith("[v18] written "):
            self._set_file_progress(0.985)
            return

    def _set_chunk_status(self, done: int, total: int):
        """长文件每完成一块（约35s）刷新状态，让用户看见进度而不是“卡住”。"""
        if not self._queue:
            return
        idx = min(self._queue_index, len(self._queue) - 1)
        name = self._queue[idx].path.name
        if done >= total:
            self._set_status(
                f"正在处理 {idx + 1} / {len(self._queue)}  ·  {name}  ·  分块 {total}/{total} 完成，收尾",
                "running",
                en=f"Processing {idx + 1} / {len(self._queue)}  ·  {name}  ·  "
                   f"chunk {total}/{total} done, finishing")
        else:
            self._set_status(
                f"正在处理 {idx + 1} / {len(self._queue)}  ·  {name}  ·  第 {done + 1}/{total} 块处理中",
                "running",
                en=f"Processing {idx + 1} / {len(self._queue)}  ·  {name}  ·  "
                   f"chunk {done + 1}/{total} in progress")

    def _set_file_progress(self, stage_fraction: float):
        total = len(self._queue)
        if total <= 0:
            return
        stage = max(0.0, min(1.0, float(stage_fraction)))
        absolute = (self._queue_index + stage) / float(total)
        self._progress_fraction = max(self._progress_fraction, min(1.0, absolute))
        self.progress_bar.set_progress(self._progress_fraction)

    def _on_process_error(self, err):
        if err == QProcess.ProcessError.FailedToStart:
            self._log_tail = (self._log_tail + "\nFailed to start backend")[-6000:]

    def _on_process_finished(self, exit_code: int, exit_status):
        if self._process is not None:
            self._on_process_output()
        self._process = None
        if self._log_buf:
            self._handle_log_line(self._log_buf)
            self._log_buf = ""
        if self._stopping:
            # 中断：删除当前半成品与本次新增的 spool，后面的队列不再跑。
            self._cleanup_current_output()
            self._cleanup_run_temp_files()
            self._finish_run(True)
            return
        out = self._current_output
        ok = bool(exit_code == 0 and out is not None and out.exists()
                  and out.stat().st_size > 0)
        self._accept_current_result(ok)

    def _accept_current_result(self, ok: bool):
        if ok:
            self._done += 1
        else:
            self._failed.append(self._queue[self._queue_index].path.name)
            self._cleanup_current_output()
        self._set_file_progress(1.0)
        self._queue_index += 1
        self._cleanup_run_temp_files()
        QTimer.singleShot(0, self._start_next_file)

    def _cleanup_current_output(self):
        out = self._current_output
        try:
            if out is not None and out.exists():
                out.unlink()
            if out is not None:
                Path(str(out) + ".part").unlink(missing_ok=True)
        except Exception:
            pass
    def _cleanup_run_temp_files(self):
        """清掉本次运行新出现的 v18 分块 spool。

        v18 会在输出目录建 spool（V1 流式路径 .noodle_v21_stream_*.f32；
        旧 memmap 路径 .noodle_v20_*.f32），正常退出由后端 finally 删除；
        UI 的 taskkill /F 不会跑 finally，所以这里按
        运行前快照兜底删除本次新出现的文件，不碰用户原有文件（也不删旧 run 的遗留）。
        """
        out = getattr(self, "_output_dir", None)
        if out is None:
            return
        try:
            for p in out.iterdir():
                if not p.is_file():
                    continue
                name = p.name
                if not (name.startswith(".noodle_v20_") or
                        name.startswith(".noodle_v21_stream_")):
                    continue
                if name in getattr(self, "_run_tmp_before", set()):
                    continue
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
        except Exception:
            pass

    def _finish_run(self, interrupted: bool):
        total = len(self._queue)
        self._set_running(False)
        if not interrupted:
            self._progress_fraction = 1.0
        self.progress_bar.set_progress(self._progress_fraction)
        if interrupted:
            self._set_status(f"已中断  ·  已完成 {self._done} / {total} 个文件", "warn",
                             en=f"Stopped  ·  {self._done} / {total} files completed")
        elif self._failed:
            self._set_status(f"处理结束  ·  成功 {self._done}，失败 {len(self._failed)} 个文件", "error",
                             en=f"Finished  ·  {self._done} succeeded, {len(self._failed)} failed")
        else:
            spec = OUTPUT_FORMAT_SPECS.get(self._run_format, OUTPUT_FORMAT_SPECS["flac"])
            self._set_status(f"全部完成  ·  {self._done} 个 {spec['label']} 已写入输出目录", "ok",
                             en=f"All done  ·  {self._done} {spec['label']} file(s) written to the output folder")
        # 清理临时目录
        if self._tempdir is not None:
            try:
                self._tempdir.cleanup()
            except Exception:
                pass
            self._tempdir = None
        self._queue = []
        self._cleanup_run_temp_files()
        self._refresh_disk_estimate()

    def interrupt_processing(self):
        if not self._running:
            return
        self._stopping = True
        self._set_status("正在中断…", "warn", en="Stopping…")
        proc = self._process
        if proc is not None:
            if os.name == "nt":
                try:
                    subprocess.run(["taskkill", "/PID", str(int(proc.processId())), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                   timeout=10)
                except Exception:
                    proc.kill()
            else:
                proc.kill()
        else:
            self._cleanup_current_output()
            self._cleanup_run_temp_files()
            self._finish_run(True)

    # ------------------------------------------------------------------ progress
    def _set_progress(self, done: int, total: int):
        """兼容旧调用：把已完成文件数换算成总进度。"""
        self.progress_bar.set_progress(float(done) / float(max(1, int(total))))


# ---------------------------------------------------------------------------
# M4A / 通用容器解码（PyAV → 临时 WAV float32）
# ---------------------------------------------------------------------------
def decode_to_wav(src: Path, dst: Path) -> None:
    """把 PyAV 能读的容器（主要 M4A/AAC）流式解码成临时 float32 WAV。"""
    if av is None or sf is None:
        raise RuntimeError("缺少 PyAV（av）或 soundfile，无法解码此文件")
    with av.open(str(src)) as container:
        if not container.streams.audio:
            raise RuntimeError("没有音频流")
        st = container.streams.audio[0]
        ctx = st.codec_context
        sr = getattr(ctx, "sample_rate", None) or getattr(st, "rate", None)
        lay = getattr(ctx, "layout", None)
        ch = getattr(ctx, "channels", None)
        if ch is None and lay is not None:
            ch = getattr(lay, "nb_channels", None)
        if not sr or not ch:
            raise RuntimeError("无法读取音频参数")
        # 统一重采样为 packed float32，避免平面/交错与整数格式差异。
        resampler = av.AudioResampler(format="flt", layout=lay.name if lay is not None else None, rate=sr)
        with sf.SoundFile(str(dst), "w", samplerate=int(sr), channels=int(ch), format="WAV", subtype="FLOAT") as out:
            for frame in container.decode(st):
                for rf in resampler.resample(frame):
                    arr = rf.to_ndarray()
                    # packed float32: shape (1, samples*channels) 或 (samples*channels,)
                    if arr.ndim == 2 and arr.shape[0] == 1:
                        arr = arr.reshape(-1, int(ch))
                    elif arr.ndim == 2 and arr.shape[1] == 1:
                        arr = arr.reshape(-1, int(ch))
                    else:
                        arr = arr.reshape(-1, int(ch))
                    out.write(arr.astype("float32", copy=False))
            for rf in resampler.resample(None):
                arr = rf.to_ndarray().reshape(-1, int(ch))
                out.write(arr.astype("float32", copy=False))


# 源码运行时为src/根；`python -m noodle_stretcher...`子进程需以src为工作目录。
APP_DIR = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
def main(argv=None, window_class=None):
    argv = list(sys.argv if argv is None else argv)
    window_class = StretchStudioWindow if window_class is None else window_class
    app = QApplication(argv)
    app_name = tr(window_class.EDITION_NAME_CN, window_class.EDITION_NAME_EN)
    app.setApplicationName(app_name)
    app.setApplicationDisplayName(app_name)
    app.setWindowIcon(make_app_icon())
    app.setStyle("Fusion")
    # 固定用一套与深色界面一致的调色板，避免系统主题把原生控件变亮。
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#201b18"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#1d1815"))
    pal.setColor(QPalette.ColorRole.Text, QColor(C_TEXT))
    pal.setColor(QPalette.ColorRole.Button, QColor("#312a25"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(C_TEXT))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#3b8c7a"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    app.setPalette(pal)
    win = window_class()
    win.show()
    return app.exec()


if __name__ == "__main__":
    # 统一分发入口（桌面界面与冻结 exe 的 --backend-v1）。
    from ..cli import main as cli_main
    raise SystemExit(cli_main())
