#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""音乐拉面师傅 · NOODLE STRETCHER —— 暖棕灰圆角界面的 V17 音频拉伸工作台。

界面只做界面该做的事：
  * 多文件队列（WAV / MP3 / OGG / FLAC / M4A），拖放或点击添加；
  * CPU / GPU 切换、输出格式（FLAC / Opus 220k VBR c9 / AAC 质量VBR q3）、音高与时长倍率；
  * 目标长度与时长倍率双向联动；
  * 开始 / 中断、输出目录和本地进度状态。

当前CPU按钮走旧V17串行后端；GPU按钮（默认选中）对双声道/输入fs≥44100/
时长倍率≥1走新版gpu2pipe（float32 tile/cleanup/EQ、front/decompose/累加float64，
长文件自动外层分段、段间process全释放、EQ前释放、raw float32+shuffle+zstd1），
其他不支持配置回退旧GPU路径。启动前按“成品＋峰值临时需求”做1.10倍磁盘预检；
不足时显示提醒并禁用开始。后端始终先生成无损FLAC PCM24母版；Opus/AAC在母版
成功后异步转码，完成后立即删母版。AAC用原生编码器封装M4A，Opus封装Ogg/Opus。
"""
from __future__ import annotations

import json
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
APP_VERSION = "v0.2.0"
ALGORITHM_NAME = "SLCI-TSM 子带局部周期插值时间尺度修正算法"
SUPPORTED_EXT = {".wav", ".mp3", ".ogg", ".flac", ".m4a"}
# CPU-only 预编译包由打包runtime hook置1：默认CPU、GPU按钮禁用且不发GPU子进程。
# 从源码运行/自行构建GPU版时该变量为空，保持原默认GPU行为。
CPU_ONLY_BUILD = os.environ.get("NOODLE_STRETCHER_CPU_ONLY", "").strip() == "1"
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


def new_gpu_eligible(meta: "AudioMeta", zoom: float) -> bool:
    """新版gpu2pipe的输入条件（其他情况回退旧V17 GPU路径）。"""
    try:
        return (int(meta.channels or 0) == 2 and int(meta.sample_rate or 0) >= 44100
                and meta.duration is not None and float(meta.duration) > 0.0
                and float(zoom) >= 1.0)
    except Exception:
        return False


def estimate_job_disk(meta: "AudioMeta", zoom: float, pitch: float,
                      use_new_gpu: bool, suffix: str = "",
                      output_format: str = "flac") -> Optional[dict]:
    """估算一个任务：交付成品大小、转码母版/flash临时、峰值需求（字节）。

    - FLAC母版按未压缩PCM24×1.01+2MiB作保守上限（不给FLAC压缩率记功）。
    - 新版GPU长文件临时含：段输入float64 WAV、段输出FLAC上限、**未压缩**float32 raw
      （不给zstd记功）、16MiB trace/元数据。
    - 交付格式为Opus/AAC时，后端先写FLAC母版到UI临时目录，再由PyAV转码；母版大小按
      FLAC上限计。Opus按220kbps×时长×1.05+512KiB上限计；AAC是纯质量VBR，无固定
      码率，磁盘预检用320kbps量级×时长×1.05+512KiB保守估（随素材可能偏小/偏大）。
      转码后立即删母版。
    - M4A输入另加解码临时float32 WAV（所有M4A在本次UI运行结束前都保留）。
    - 旧的CPU/旧GPU路径只有成品＋可能的M4A解码临时（若为lossy则另加FLAC母版）。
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
    # v17: fs<44100 且 pitch>0 先上采到48k；输出帧数=round(输入帧数×时长倍率)，
    # 音高半音只改变核心中间长度，不再扩大最终帧数。
    if sr < 44100 and p > 0.0:
        n_work = max(1, int(round(dur * 48000.0)))
    else:
        n_work = n_in
    frames_out = max(1, int(round(n_work * z)))
    pcm24 = int(frames_out) * ch * 3
    flac_master_est = int(math.ceil(pcm24 * 1.01)) + 2 * 1024 * 1024
    if output_format not in OUTPUT_FORMAT_SPECS:
        return None
    if output_format == "flac":
        delivery_est = flac_master_est
    else:
        out_sr = 48000.0 if (sr < 44100 and p > 0.0) else float(sr)
        out_seconds = float(frames_out) / out_sr
        # Opus=220kbps VBR；AAC=纯质量VBR(q3)，无码率目标，磁盘预检用保守的
        # 320kbps量级估算（实际平均码率随素材变化，不能当编码参数）。
        bitrate = int(OUTPUT_FORMAT_SPECS[output_format].get("estimate_bitrate") or 0)
        if bitrate <= 0:
            return None
        delivery_est = int(math.ceil(out_seconds * bitrate / 8.0 * 1.05)) + (512 << 10)
    gpu_temp_est = 0
    if use_new_gpu:
        # float64段WAV（两侧20ms重叠余量+1MiB）、段FLAC（按成品上限）、
        # 未压缩float32 raw、trace/元数据安全余量。
        work_wav = int(math.ceil(n_in * ch * 8 * 1.002)) + (1 << 20)
        seg_flac = flac_master_est
        raw_f32 = int(frames_out) * ch * 4 + (1 << 20)
        gpu_temp_est = work_wav + seg_flac + raw_f32 + (16 << 20)
    # 相对“本次最终交付物”额外需要的临时峰值：GPU工作文件＋lossy母版。
    # 新版GPU对lossy是最终PCM直编码，不再需FLAC母版；仅CPU/旧GPU回退路径保留
    # “FLAC母版→UI转码”的兼容流程，所以只在这类回退路径计母版临时。
    transient_est = gpu_temp_est + (flac_master_est
                                     if output_format != "flac" and not use_new_gpu else 0)
    m4a_temp_est = 0
    if str(suffix).lower() == ".m4a":
        # UI把M4A先解码为临时float32 WAV，也位于输出目录、运行结束才清。
        m4a_temp_est = int(math.ceil(n_in * ch * 4)) + (1 << 20)
    peak_est = delivery_est + transient_est + m4a_temp_est
    return {"final_bytes": int(delivery_est),
            "flac_master_bytes": int(flac_master_est),
            "transient_bytes": int(transient_est),
            "m4a_temp_bytes": int(m4a_temp_est),
            "temp_bytes": int(transient_est + m4a_temp_est),
            "peak_bytes": int(peak_est),
            "frames_out": frames_out, "used_new_gpu": bool(use_new_gpu),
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
        bits.append("双声道" if meta.channels == 2 else ("单声道" if meta.channels == 1 else f"{meta.channels} 声道"))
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
    """中文主标签 + 下方半字号英文小字。"""

    def __init__(self, zh: str, en: str, zh_size: float = 12.0, en_size: float = 6.0,
                 color_zh: str = C_TEXT_SOFT, color_en: str = C_DIM,
                 weight: QFont.Weight = QFont.Weight.Medium, parent=None):
        super().__init__(parent)
        self._zh = zh
        self._en = en
        self._fzh = font("Microsoft YaHei UI", zh_size, weight)
        self._fen = mono_font(en_size, QFont.Weight.Medium)
        self._cz = QColor(color_zh)
        self._ce = QColor(color_en)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._sync_size()

    def _sync_size(self):
        w = max(QFontMetrics(self._fzh).horizontalAdvance(self._zh),
                QFontMetrics(self._fen).horizontalAdvance(self._en)) + 2
        h = QFontMetrics(self._fzh).height() + QFontMetrics(self._fen).height() + 1
        self.setMinimumSize(w, h)
        self.setMaximumHeight(h)
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        fm1 = QFontMetrics(self._fzh)
        fm2 = QFontMetrics(self._fen)
        return QSize(max(fm1.horizontalAdvance(self._zh), fm2.horizontalAdvance(self._en)) + 2,
                     fm1.height() + fm2.height() + 1)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        fm1 = QFontMetrics(self._fzh)
        fm2 = QFontMetrics(self._fen)
        y = max(0.0, (self.height() - (fm1.height() + fm2.height() + 1)) / 2.0)
        # 英文相对中文再下移 3px，并让两行共用同一条纵向中线。
        flags = int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        p.setFont(self._fzh); p.setPen(self._cz)
        p.drawText(QRectF(0, y - 1, self.width(), fm1.height()), flags, self._zh)
        p.setFont(self._fen); p.setPen(self._ce)
        p.drawText(QRectF(0, y + fm1.height(), self.width(), fm2.height()), flags, self._en)
        p.end()


class BiButton(QPushButton):
    """双语按钮：中文主字 + 下方半字号英文；背景/圆角仍由 QSS 控制。"""

    def __init__(self, zh: str, en: str, variant: str = "secondary", parent=None):
        super().__init__("", parent)
        self._zh = zh
        self._en = en
        self._variant = variant
        if variant == "start":
            self.setObjectName("startButton")
            self._fzh = font("Microsoft YaHei UI", 13.8, QFont.Weight.Bold)
            self._fen = mono_font(6.8, QFont.Weight.DemiBold)
            h, pad = 46, 42
        elif variant == "stop":
            self.setObjectName("stopButton")
            self._fzh = font("Microsoft YaHei UI", 12.8, QFont.Weight.DemiBold)
            self._fen = mono_font(6.4, QFont.Weight.Medium)
            h, pad = 46, 36
        else:
            self.setObjectName("secondaryButton")
            self._fzh = font("Microsoft YaHei UI", 10.2, QFont.Weight.Medium)
            self._fen = mono_font(5.8, QFont.Weight.Medium)
            h, pad = 32, 26
        self.setFixedHeight(h)
        w = max(QFontMetrics(self._fzh).horizontalAdvance(zh),
                QFontMetrics(self._fen).horizontalAdvance(en)) + pad
        self.setMinimumWidth(int(w) if variant == "secondary" else max(int(w), 116))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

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
        fm1 = QFontMetrics(self._fzh)
        fm2 = QFontMetrics(self._fen)
        total_h = fm1.height() + fm2.height() - 2
        y = (self.height() - total_h) / 2.0
        p.setFont(self._fzh); p.setPen(c1)
        p.drawText(QRectF(0, y - 1, self.width(), fm1.height()),
                   int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter), self._zh)
        p.setFont(self._fen); p.setPen(c2)
        p.drawText(QRectF(0, y + fm1.height(), self.width(), fm2.height()),
                   int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter), self._en)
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
        self.setToolTip("拖入多个音频文件，或点击这里选择文件")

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
                   "把音频拖到这里")
        p.setPen(QColor(C_TEXT_SOFT if enabled else C_DIM))
        p.setFont(font("Microsoft YaHei UI", 10.5))
        p.drawText(QRectF(0, 92, w, 20), int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                   "或点击选择文件   ·   支持 WAV / MP3 / OGG / FLAC / M4A   ·   可一次拖入多个")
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
        p.drawText(QRectF(0, top + 56, w, 24),
                   int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter), "把音频拖到这里")
        p.setPen(QColor("#a99b8d" if self._hover else C_DIM))
        p.setFont(mono_font(6.8, QFont.Weight.Medium))
        p.drawText(QRectF(0, top + 78, w, 14),
                   int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter), "DROP AUDIO HERE")
        p.setPen(QColor(C_MUTED if self._hover else C_DIM))
        p.setFont(font("Microsoft YaHei UI", 9.8))
        p.drawText(QRectF(0, top + 95, w, 20),
                   int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                   "或点击添加文件   ·   支持 WAV / MP3 / OGG / FLAC / M4A   ·   可一次拖入多个")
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

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 12, 14, 12)
        lay.setSpacing(0)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        title = BiLabel("音频队列", "AUDIO QUEUE", 12.5, 6.2,
                        C_TEXT_SOFT, C_DIM, QFont.Weight.DemiBold)
        head.addWidget(title)
        self.count_pill = QLabel("0 个文件")
        self.count_pill.setFont(font("Microsoft YaHei UI", 9.0))
        self.count_pill.setStyleSheet(
            "color:#8fddca; background:rgba(123,232,198,18); border-radius:9px; padding:2px 9px;"
        )
        head.addWidget(self.count_pill)
        self.drag_tip = BiLabel("拖入音频即可添加", "DROP TO ADD", 9.0, 5.1,
                                C_DIM, "#6f6156")
        head.addWidget(self.drag_tip)
        head.addStretch(1)

        self.add_btn = BiButton("＋  添加文件", "ADD FILES")
        self.del_btn = BiButton("－  删除所选", "REMOVE")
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
        self.count_pill.setText(f"{n} 个文件")
        self._has_files = n > 0
        self.stack.setCurrentIndex(1 if self._has_files else 0)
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


class DeviceSwitch(QWidget):
    """CPU / GPU 两段式拨动开关。"""

    deviceChanged = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(168, 36)
        self.setStyleSheet(
            "QWidget#deviceSwitch{background:#1d1815;border:1px solid #40362e;border-radius:11px;}"
            "QPushButton#segButton{background:transparent;border:none;border-radius:8px;"
            "color:#9a8a7b;font-size:12px;font-weight:600;padding:0 15px;}"
            "QPushButton#segButton:hover{color:#eaded0;background:#302822;}"
            "QPushButton#segButton:checked{background:#31463f;color:#9af3d8;}"
            "QPushButton#segButton:disabled{color:#776a5e;}"
        )
        self.setObjectName("deviceSwitch")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(2)
        self.cpu_btn = QPushButton("CPU")
        self.gpu_btn = QPushButton("GPU")
        self.cpu_btn.setObjectName("segButton")
        self.gpu_btn.setObjectName("segButton")
        self.cpu_btn.setCheckable(True)
        self.gpu_btn.setCheckable(True)
        self.cpu_btn.setChecked(CPU_ONLY_BUILD)
        self.gpu_btn.setChecked(not CPU_ONLY_BUILD)
        self.cpu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.gpu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cpu_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.gpu_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cpu_btn.setToolTip("CPU：已验证的旧V17串行后端（长文件不走新版GPU优化）")
        if CPU_ONLY_BUILD:
            self.gpu_btn.setEnabled(False)
            self.gpu_btn.setToolTip(
                "此CPU预编译版不含GPU运行库。需要GPU加速请从源码安装CUDA版PyTorch后运行，"
                "或按README自行打包GPU版。")
        else:
            self.gpu_btn.setToolTip("GPU：新版优化gpu2pipe（float32 tile/cleanup/EQ、外层分段全释放、raw float32+zstd）；需要 NVIDIA GPU 与 CUDA 版 PyTorch")
        lay.addWidget(self.cpu_btn, 1)
        lay.addWidget(self.gpu_btn, 1)
        self.cpu_btn.clicked.connect(lambda: self._choose("CPU"))
        self.gpu_btn.clicked.connect(lambda: self._choose("GPU"))

    def _choose(self, which: str):
        # 两段互斥；点已选中的一段也保持选中。
        if CPU_ONLY_BUILD and which == "GPU":
            which = "CPU"
        self.cpu_btn.setChecked(which == "CPU")
        self.gpu_btn.setChecked(which == "GPU")
        self.deviceChanged.emit(which)

    def device(self) -> str:
        return "CPU" if self.cpu_btn.isChecked() else "GPU"

    def set_device(self, which: str):
        if CPU_ONLY_BUILD and which == "GPU":
            which = "CPU"
        self.cpu_btn.setChecked(which == "CPU")
        self.gpu_btn.setChecked(which == "GPU")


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
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME_CN} · {APP_NAME_EN}  {APP_VERSION}")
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
        self._current_master: Optional[Path] = None
        self._tempdir: Optional[tempfile.TemporaryDirectory] = None
        self._log_tail = ""
        self._log_buf = ""
        self._progress_fraction = 0.0
        self._channel_idx = 0
        self._channel_count = 1
        self._run_ratio = 1.2
        self._run_pitch = 0.0
        self._run_device = "cpu" if CPU_ONLY_BUILD else "gpu"
        self._run_format = "flac"
        self._run_phase = "render"
        self._run_engine = "v20"
        self._run_profile = "standard"
        self._last_export_info = None
        self._last_export_error = ""
        self._lab_seg_index = 0
        self._lab_seg_total = 0
        self._disk_guard_ok = True
        self._disk_guard_message = ""
        self._disk_info = None
        self._opus_available = True
        self._lab_tmp_before = set()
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
        self._set_status(
            "就绪  ·  CPU预编译版（GPU加速需从源码安装）  ·  添加音频后即可开始"
            if CPU_ONLY_BUILD else "就绪  ·  添加音频后即可开始", "muted")
        self._ensure_output_dir(announce=False)
        self._refresh_disk_estimate()

    # ------------------------------------------------------------------ UI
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
        root.addWidget(self.disk_label)
        root.addStretch(1)
        root.addWidget(self._build_footer())

    def _build_titlebar(self) -> QWidget:
        bar = QWidget()
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(LogoMark())
        brand = BiLabel(APP_NAME_CN, APP_NAME_EN, 15.0, 7.0,
                        C_TEXT, C_MUTED, QFont.Weight.DemiBold)
        lay.addWidget(brand)
        ver = QLabel(APP_VERSION)
        ver.setFont(mono_font(7.6, QFont.Weight.Medium))
        ver.setStyleSheet(
            f"color:{C_ACCENT}; background:rgba(123,232,198,22); border:1px solid rgba(123,232,198,62);"
            "border-radius:8px; padding:1px 6px;"
        )
        lay.addWidget(ver)
        lay.addStretch(1)
        local = BiLabel("●  本地离线处理", "LOCAL ONLY", 9.0, 5.3, "#a49586", "#7a6c60")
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
        title = QLabel("文件队列")
        title.setFont(font("Microsoft YaHei UI", 12.5, QFont.Weight.DemiBold))
        title.setStyleSheet(f"color:{C_TEXT_SOFT};")
        lay.addWidget(title)
        self.count_pill = QLabel("0 个文件")
        self.count_pill.setFont(font("Microsoft YaHei UI", 9.0))
        self.count_pill.setStyleSheet(
            "color:#8fddca; background:rgba(123,232,198,18); border-radius:9px; padding:2px 9px;"
        )
        lay.addWidget(self.count_pill)
        lay.addStretch(1)
        self.add_btn = self._make_secondary_button("＋  添加文件")
        self.del_btn = self._make_secondary_button("－  删除所选")
        self.clear_btn = self._make_secondary_button("清空")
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

        # --- device row ----------------------------------------------------
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(10)
        section = BiLabel("处理参数", "PROCESSING", 12.5, 6.2,
                          C_TEXT_SOFT, C_DIM, QFont.Weight.DemiBold)
        head.addWidget(section)
        head.addStretch(1)
        dev_lab = BiLabel("运算设备", "DEVICE", 10.5, 5.6, C_MUTED, C_DIM)
        head.addWidget(dev_lab)
        self.device_switch = DeviceSwitch()
        self.device_switch.deviceChanged.connect(self._on_device_changed)
        head.addWidget(self.device_switch)
        self.device_note = QLabel("CPU版 · GPU需源码" if CPU_ONLY_BUILD else "GPU · 新版就绪")
        self.device_note.setFont(font("Microsoft YaHei UI", 9.0))
        self.device_note.setStyleSheet(f"color:{C_MUTED if CPU_ONLY_BUILD else C_ACCENT};")
        self.device_note.setMinimumWidth(118 if CPU_ONLY_BUILD else 104)
        if CPU_ONLY_BUILD:
            self.device_note.setToolTip(
                "当前是CPU-only预编译包，不包含PyTorch/CUDA GPU运行库。"
                "需要GPU加速请从源码安装CUDA版PyTorch后运行，或自行打包GPU版。")
        head.addWidget(self.device_note)
        head.addSpacing(6)
        qual_lab = BiLabel("质量", "QUALITY", 10.5, 5.6, C_MUTED, C_DIM)
        head.addWidget(qual_lab)
        self.quality_combo = QComboBox()
        self.quality_combo.setObjectName("formatCombo")
        self.quality_combo.setFont(font("Microsoft YaHei UI", 9.8))
        self.quality_combo.setFixedWidth(166)
        self.quality_combo.setFixedHeight(34)
        self.quality_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.quality_combo.addItem("standard 高质量", "standard")
        self.quality_combo.addItem("fast 更快略低", "fast")
        self.quality_combo.setToolTip(
            "V20 CPU质量档：standard=87活动带（默认高质量）；"
            "fast=44活动带H46、速度约2倍但质量稍低。"
            "两档各有独立的固定逐带增益与后EQ校准。")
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
            short_label = {"flac": "FLAC 无损", "opus": "Opus 220k",
                           "aac": "AAC VBR"}.get(fmt_id, spec["label"])
            self.format_combo.addItem(short_label, fmt_id)
        self.format_combo.setToolTip(
            "输出格式：FLAC无损母版；Opus 220kbps VBR、复杂度9（.opus，仅输入采样率<88.2kHz可选，"
            "输出标准48k并加24bit级轻微TPDF dither）；AAC纯质量VBR q3（.m4a，保持FLAC最终采样率，"
            "没有固定码率目标、平均码率随内容变）。后两者先无损处理再转码，不改变时长/音高。")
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
        self.pitch_spin.setToolTip(
            "音高偏移：半音，正升负降；两位小数即音分（0.01 半音=1 cent）。"
            "可直接输入 ±12 以外的值，滑块只显示 −12…+12")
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
        self.zoom_spin.setToolTip(
            "时长倍率=输出时长÷输入时长（>1 变长，<1 变短）；"
            "可直接输入 0.2…4 以外的正数，滑块只显示 0.2…4")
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
        self.target_edit.setToolTip("可编辑：输入 mm:ss.mmm 或秒数；目标长度 = 时长倍率 × 当前参照文件时长，会反算时长倍率")
        self.target_edit.editingFinished.connect(self._on_target_edited)
        row.addWidget(self.target_edit)
        self.ref_label = ElidedLabel("与时长倍率联动")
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
        self.output_edit.setText(str(Path.home() / "Music" / "StretchStudio"))
        self.output_edit.setToolTip("处理结果的写入目录；不存在时会在编辑完成或点击开始时当场创建")
        self.output_edit.editingFinished.connect(self._on_output_edited)
        lay.addWidget(self.output_edit, 1)
        self.browse_btn = BiButton("浏览…", "BROWSE")
        self.browse_btn.setFixedHeight(36)
        self.browse_btn.clicked.connect(self.choose_output_dir)
        lay.addWidget(self.browse_btn)
        return bar

    def _build_footer(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(2, 4, 2, 0)
        lay.setSpacing(10)
        left = BiLabel("只在你的电脑上处理  ·  音频不上传", "LOCAL ONLY   ·   NO UPLOAD",
                       8.8, 5.0, "#8e8072", "#6f6156")
        lay.addWidget(left)
        lay.addStretch(1)
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(1)
        l1 = QLabel(f"{APP_NAME_CN}  ·  {APP_NAME_EN}   {APP_VERSION}")
        l1.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        l1.setFont(font("Microsoft YaHei UI", 8.8, QFont.Weight.DemiBold, 0.3))
        l1.setStyleSheet("color:#c3b3a2;")
        l2 = QLabel(f"算法  {ALGORITHM_NAME}    ·    由 DeepSeek 代写")
        l2.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        l2.setFont(font("Microsoft YaHei UI", 8.2))
        l2.setStyleSheet("color:#8a7a6c;")
        right.addWidget(l1)
        right.addWidget(l2)
        lay.addLayout(right)
        return w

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
        """)

    # ------------------------------------------------------------------ window
    def _center_on_screen(self):
        screen = QApplication.instance().primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.center().x() - self.width() // 2, geo.center().y() - self.height() // 2)

    # ------------------------------------------------------------------ jelly
    def _jelly_period_factor(self) -> float:
        """选了GPU模式时两个动画周期缩短一半；CPU模式保持原周期。"""
        ds = getattr(self, "device_switch", None)
        return 0.5 if ds is not None and ds.device() == "GPU" else 1.0

    def _jelly_envelope(self, elapsed: float) -> float:
        """慢幅度包络：相位0.75起步，t=0时恰为0；CPU周期9.6秒，GPU模式4.8秒。"""
        period = JELLY_ENVELOPE_PERIOD_S * self._jelly_period_factor()
        phase = (elapsed / period + JELLY_ENVELOPE_PHASE) % 1.0
        return 0.5 * (1.0 + math.sin(2.0 * math.pi * phase))

    def _jelly_top_scale(self, elapsed: float) -> float:
        """顶边宽度倍率：快正弦晃动 × 慢正弦幅度包络；GPU模式两个周期均减半。"""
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
            self._set_status("正在处理中  ·  请先点击“中断”再关闭", "warn")
            event.ignore()
            return
        event.accept()

    # ------------------------------------------------------------------ status
    def _set_status(self, text: str, tone: str = "muted"):
        colors = {"muted": C_MUTED, "ok": C_ACCENT, "warn": C_WARN,
                  "error": C_ERROR, "running": "#a9ddf7"}
        self.status_label._full = text
        self.status_label.setToolTip(text)
        self.status_label.setStyleSheet(f"color:{colors.get(tone, C_MUTED)}; background:transparent;")
        self.status_label._elide()
        if getattr(self, "_jelly_active", False):
            self._refresh_jelly_status_snapshot()

    # ------------------------------------------------------------------ files
    def pick_files(self):
        if self._running:
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择音频文件", str(Path.home()),
            "音频文件 (*.wav *.mp3 *.ogg *.flac *.m4a);;所有文件 (*.*)"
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
        self._on_selection_changed()
        self._update_buttons()
        self._refresh_target_text()
        if added:
            if self.device_switch.device() == "GPU":
                self._set_status(f"已添加 {added} 个文件  ·  GPU 就绪", "muted")
            else:
                self._set_status(f"已添加 {added} 个文件  ·  就绪", "muted")
        elif skipped:
            self._set_status("没有添加新文件（重复或不支持的格式）", "warn")
        else:
            self._set_status("没有可添加的音频文件", "warn")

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
        self._on_selection_changed()
        self._update_buttons()
        self._refresh_target_text()
        self._set_status(f"已删除 {len(items)} 个文件" if items else "就绪", "muted")

    def clear_files(self):
        if self._running:
            return
        if not self._rows:
            return
        self.file_list.clear()
        self._rows = []
        self._renumber_rows()
        self._on_selection_changed()
        self._update_buttons()
        self._refresh_target_text()
        self._set_status("已清空文件队列  ·  就绪", "muted")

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
            self.start_btn.setToolTip("" if can_start else self._disk_guard_message)
            self.stop_btn.setEnabled(False)
        self.drop.setEnabled(not self._running)
        for w in (self.device_switch, self.quality_combo, self.format_combo, self.pitch_slider, self.pitch_spin,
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

    # ------------------------------------------------------------------ target
    def _use_new_gpu(self, row: Optional[AudioRow] = None) -> bool:
        """当前参数/设备是否走新版GPU管线；不满足则回退旧V17 backend。"""
        if CPU_ONLY_BUILD:
            return False
        if self.device_switch.device() != "GPU":
            return False
        if row is None:
            row = self._ref_row()
        if row is None:
            return False
        return new_gpu_eligible(row.meta, self.zoom_spin.value())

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
                item.setToolTip(
                    "Opus：输入采样率<88.2kHz可选；输出标准48k，220kbps VBR、复杂度9。"
                    if allow else
                    "不可选：队列中至少一个输入采样率≥88.2kHz（或未知）；请选FLAC或AAC。")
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
                self._set_status("输入采样率≥88.2kHz：Opus不可选，已切回 FLAC 无损", "warn")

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
            if free is not None:
                msg = f"预估文件大小：添加音频后计算  ·  目标文件夹可用空间 {human_size(free)}"
            else:
                msg = "预估文件大小：添加音频后计算  ·  目标文件夹不可用"
            self.disk_label.setStyleSheet(f"color:{C_MUTED}; padding-left:22px;")
            self.disk_label.setFullText(msg)
            self._update_buttons()
            return
        if free is None:
            self._disk_info = None
            self._disk_guard_ok = False
            self._disk_guard_message = "⚠ 目标输出文件夹不可用，无法检查磁盘空间；禁止启动。"
            self.disk_label.setStyleSheet(f"color:{C_ERROR}; font-weight:600; padding-left:22px;")
            self.disk_label.setFullText(self._disk_guard_message)
            self._update_buttons()
            return
        zoom = float(self.zoom_spin.value())
        pitch = float(self.pitch_spin.value())
        output_format = self.format_combo.currentData() or "flac"
        total_final = 0
        max_temp = 0
        m4a_temp_total = 0
        unknown = 0
        gpu_jobs = 0
        for r in rows:
            use_new = self._use_new_gpu(r)
            est = estimate_job_disk(r.meta, zoom, pitch, use_new, r.path.suffix,
                                    output_format=output_format)
            if est is None:
                unknown += 1
                continue
            total_final += int(est["final_bytes"])
            # transient：新版GPU工作文件，或lossy需保留的FLAC母版；单文件完成转码后
            # 母版立删，故队列只取最大值。M4A解码WAV整run保留，按全部累计。
            max_temp = max(max_temp, int(est["transient_bytes"]))
            m4a_temp_total += int(est["m4a_temp_bytes"])
            if use_new:
                gpu_jobs += 1
        if unknown:
            self._disk_info = None
            self._disk_guard_ok = False
            self._disk_guard_message = "⚠ 无法读取部分文件的时长/采样率，不能预估所需空间；禁止启动。"
            self.disk_label.setStyleSheet(f"color:{C_ERROR}; font-weight:600; padding-left:22px;")
            self.disk_label.setFullText(self._disk_guard_message)
            self._update_buttons()
            return
        peak = int(total_final) + int(m4a_temp_total) + int(max_temp)
        required = int(math.ceil(peak * DISK_SPACE_MARGIN))
        ok = free > required
        detail = {
            "rows": len(rows), "gpu_new_jobs": gpu_jobs, "output_format": output_format,
            "final_bytes": int(total_final), "gpu_temp_max_bytes": int(max_temp),
            "m4a_temp_total_bytes": int(m4a_temp_total),
            "peak_required_bytes": int(peak),
            "required_with_margin_bytes": int(required),
            "free_bytes": int(free), "margin": DISK_SPACE_MARGIN, "ok": bool(ok),
        }
        self._disk_info = detail
        self._disk_guard_ok = bool(ok)
        if ok:
            msg = (f"预估成品 {human_size(total_final)}  ·  预计峰值占用 {human_size(peak)}"
                   f"  ·  目标文件夹可用 {human_size(free)}（需 > {human_size(required)}，已含10%余量）")
            self._disk_guard_message = ""
            self.disk_label.setStyleSheet(f"color:{C_MUTED}; padding-left:22px;")
        else:
            msg = (f"⚠ 磁盘空间不足：预计峰值占用 {human_size(peak)}，需 > {human_size(required)}"
                   f"（含10%余量），目标文件夹仅 {human_size(free)}；请更换输出目录或释放空间，已禁止启动。")
            self._disk_guard_message = msg
            self.disk_label.setStyleSheet(f"color:{C_ERROR}; font-weight:600; padding-left:22px;")
        if not self._opus_available:
            msg += "  ·  Opus不可选（输入含≥88.2kHz）"
        if any((r.meta.duration or 0.0) >= 60.0 and not self._use_new_gpu(r)
               for r in rows):
            msg += "  ·  长音频自动分块，内存峰值受控"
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
            self.ref_label.setFullText("添加文件后，由时长倍率自动计算")
            return
        self.ref_label.setFullText(f"参照  {ref.path.name}   ·   目标长度 ↔ 时长倍率")
        dur = ref.meta.duration
        if dur is None or dur <= 0:
            self.target_edit.setText("")
            self.ref_label.setFullText(f"参照  {ref.path.name}   ·   无法读取时长")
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
            self._set_status("目标长度格式：mm:ss.mmm 或秒数，且必须大于 0", "warn")
            return
        zoom = target / ref.meta.duration
        if zoom <= 0 or not math.isfinite(zoom):
            self._refresh_target_text()
            self._set_status("目标长度无效", "warn")
            return
        self._syncing = True
        try:
            self.zoom_spin.setValue(min(self.zoom_spin.maximum(), max(self.zoom_spin.minimum(), zoom)))
            self.zoom_slider.setValue(int(max(20, min(400, round(zoom * 100.0)))))
        finally:
            self._syncing = False
        self._refresh_target_text()
        self._set_status(f"目标长度已更新  ·  时长倍率 {self.zoom_spin.value():g}×", "muted")

    # ------------------------------------------------------------------ device
    def _on_device_changed(self, which: str):
        if CPU_ONLY_BUILD:
            self.device_note.setText("CPU版 · GPU需源码")
            self.device_note.setStyleSheet(f"color:{C_MUTED};")
            if not self._running:
                self._set_status("当前为CPU预编译版；GPU加速需从源码安装CUDA版PyTorch后运行", "muted")
            self._refresh_disk_estimate()
            return
        if which == "GPU":
            self.device_note.setText("GPU · 新版就绪")
            self.device_note.setStyleSheet(f"color:{C_ACCENT};")
            if not self._running:
                self._set_status("已切换 GPU  ·  新版优化 gpu2pipe 就绪", "muted")
        else:
            self.device_note.setText("CPU · V20就绪")
            self.device_note.setStyleSheet(f"color:{C_MUTED};")
            if not self._running:
                self._set_status("已切换 CPU  ·  V20后端就绪（standard/fast可选）", "muted")
        self._refresh_disk_estimate()

    def _on_quality_changed(self, index: int = 0):
        if getattr(self, "_running", False):
            return
        prof = self.quality_combo.currentData() or "standard"
        if prof == "fast":
            self._set_status("CPU质量档：fast（44带，稍低质量，更快）", "muted")
        else:
            self._set_status("CPU质量档：standard（87带，高质量默认）", "muted")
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
                self._set_status("请先指定输出目录", "warn")
            return None
        try:
            out = Path(os.path.expandvars(os.path.expanduser(text)))
            existed = out.exists()
            out.mkdir(parents=True, exist_ok=True)
            if not out.is_dir():
                raise NotADirectoryError(str(out))
            out = out.resolve()
            self.output_edit.setText(str(out))
            if announce and not existed:
                self._set_status(f"已创建输出目录  ·  {out}", "ok")
            return out
        except PermissionError:
            if announce:
                self._set_status("输出目录无法写入：当前进程权限受限（或被沙盒降权）。请改用独立 exe 从普通桌面启动，或换到当前进程可写目录", "error")
            return None
        except Exception:
            if announce:
                self._set_status("输出目录无法创建或不是目录", "error")
            return None

    def _on_output_edited(self):
        if not self._running:
            self._ensure_output_dir(announce=True)
            self._refresh_disk_estimate()

    def choose_output_dir(self):
        if self._running:
            return
        start = self.output_edit.text().strip() or str(Path.home())
        d = QFileDialog.getExistingDirectory(self, "选择输出目录", start)
        if d:
            self.output_edit.setText(str(Path(d)))
            if self._ensure_output_dir(announce=False) is not None:
                self._set_status(f"输出目录已就绪  ·  {self.output_edit.text()}", "muted")
                self._refresh_disk_estimate()

    # ------------------------------------------------------------------ process
    def _unsupported_reason(self) -> Optional[str]:
        pitch = self.pitch_spin.value()
        zoom = self.zoom_spin.value()
        if not math.isfinite(pitch) or not math.isfinite(zoom) or zoom <= 0:
            return "音高须有限，时长倍率须为大于 0 的有限数"
        try:
            semis = 2.0 ** (pitch / 12.0)
        except OverflowError:
            semis = math.inf
        if not math.isfinite(semis) or semis <= 0:
            return "音高偏移过大，超出可处理范围"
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
                return "当前时长倍率/音高组合过小，处理结果不足 1 帧；请增大倍率或提高音高"
            if not math.isfinite(l_est) or max(m_est, l_est) > 2_000_000_000:
                return "当前音高×时长组合需要超过 20 亿帧，超出单次处理上限；请减小倍率或音高"
        return None

    def start_processing(self):
        if self._running:
            return
        if not self._rows:
            self._set_status("请先添加音频文件", "warn")
            return
        reason = self._unsupported_reason()
        if reason:
            self._set_status(reason, "warn")
            return
        out_dir = self._ensure_output_dir(announce=True)
        if out_dir is None:
            return
        self._refresh_disk_estimate()
        if not self._disk_guard_ok:
            self._set_status(self._disk_guard_message or "磁盘空间不足，已禁止启动", "error")
            return

        # 固定开始时的队列快照，运行中不允许改列表。
        self._run_ratio = float(self.zoom_spin.value())
        self._run_pitch = float(self.pitch_spin.value())
        self._run_device = self.device_switch.device().lower()
        self._run_format = self.format_combo.currentData() or "flac"
        self._run_profile = self.quality_combo.currentData() or "standard"
        self._run_phase = "render"
        self._queue = list(self._rows)
        self._queue_index = 0
        self._done = 0
        self._failed = []
        self._stopping = False
        self._output_dir = out_dir
        self._lab_tmp_before = {p.name for p in out_dir.glob("longrun_*") if p.is_dir()}
        # 临时目录也放在输出文件夹（M4A解码用），运行结束后统一清理。
        self._tempdir = tempfile.TemporaryDirectory(prefix="noodle_stretcher_",
                                                    dir=str(self._output_dir))
        self._progress_fraction = 0.0
        self._log_buf = ""
        self._channel_idx = 0
        self._channel_count = 1
        self._current_master = None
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
        self._set_status(f"正在处理 {self._queue_index + 1} / {total}  ·  {row.path.name}", "running")
        self._log_tail = ""
        self._log_buf = ""
        self._channel_idx = 0
        self._channel_count = max(1, int(row.meta.channels or 1))
        self._lab_seg_index = 0
        self._lab_seg_total = 0
        self._last_export_info = None
        self._last_export_error = ""
        self._run_phase = "render"
        self._run_engine = "gpu2pipe" if self._use_new_gpu(row) else "v20"
        self._set_file_progress(0.04)
        src = row.path
        if src.suffix.lower() == ".m4a":
            tmp_in = Path(self._tempdir.name) / f"input_{self._queue_index:03d}.wav"
            try:
                decode_to_wav(src, tmp_in)
            except Exception as e:
                self._failed.append(f"{src.name}（M4A 解码失败）")
                self._set_file_progress(1.0)
                self._queue_index += 1
                QTimer.singleShot(0, self._start_next_file)
                return
            src = tmp_in
        out_path = self._unique_output_path(row.path)
        self._current_output = out_path
        self._current_master = None
        backend_out = out_path
        if self._run_format != "flac" and self._run_engine != "gpu2pipe":
            # 旧CPU/旧GPU回退路径仍写无损FLAC母版，成功后再由UI转码成lossy。
            # 新版GPU路径由后端最终PCM直接编码，backend_out就是最终交付文件。
            backend_out = Path(self._tempdir.name) / f"master_{self._queue_index:03d}.flac"
            self._current_master = backend_out
        proc = QProcess(self)
        self._process = proc
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.setWorkingDirectory(str(APP_DIR))
        proc.readyReadStandardOutput.connect(self._on_process_output)
        proc.finished.connect(self._on_process_finished)
        proc.errorOccurred.connect(self._on_process_error)
        if self._run_engine == "gpu2pipe":
            # 新版GPU：gpu2pipe + 外层低响度分段(auto) + 每段process全释放；
            # 默认把临时目录建在输出文件夹并在结束/异常时清理。
            run_args = [
                str(src), str(backend_out),
                "--ratio", repr(float(self._run_ratio)),
                "--pitch", repr(float(self._run_pitch)),
                "--decomp-mode", "gpu2pipe",
                "--long-mode", "auto",
                "--gpu-reset", "process",
                "--output-format", self._run_format,
            ]
        else:
            run_args = [
                str(src), str(backend_out),
                "--ratio", repr(float(self._run_ratio)),
                "--pitch", repr(float(self._run_pitch)),
                "--profile", self._run_profile,
            ]
        if getattr(sys, "frozen", False):
            # PyInstaller 应用：同一个 exe --backend 进入命令行后端，不再找源码脚本。
            if self._run_engine == "gpu2pipe":
                backend_flag = "--backend-lab"
            else:
                backend_flag = "--backend-v20"
            child = [sys.executable, backend_flag] + run_args
        elif self._run_engine == "gpu2pipe":
            child = [sys.executable, "-B", "-m", "noodle_stretcher.gpu.gpu2pipe"] + run_args
        else:
            child = [sys.executable, "-B", "-m", "noodle_stretcher.core.v20"] + run_args
        proc.start(sys.executable, child[1:])

    def _unique_output_path(self, src: Path) -> Path:
        stem = src.stem
        ratio = f"{self._run_ratio:.7g}"
        pitch = ""
        if abs(self._run_pitch) > 1e-12:
            pitch = f"_p{self._run_pitch:+g}st"
        spec = OUTPUT_FORMAT_SPECS.get(self._run_format) or OUTPUT_FORMAT_SPECS["flac"]
        if getattr(self, "_run_engine", "v20") == "v20":
            algo_tag = "V20fast" if getattr(self, "_run_profile", "standard") == "fast" else "V20"
        else:
            algo_tag = "V17"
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
        """V17 子进程的阶段日志 → 真实阶段进度（含条件输入上采样阶段）。"""
        s = line.strip()
        if not s:
            return
        low = s.lower()
        if self._run_engine == "gpu2pipe":
            # 新版GPU日志：外层段号→进度；段子进程完成再推进该段进度。
            m = re.match(r"^\[long\] seg (\d+)/(\d+) input ", s)
            if m:
                self._lab_seg_index = int(m.group(1))
                self._lab_seg_total = max(1, int(m.group(2)))
                self._set_file_progress(0.04 + 0.88 * (self._lab_seg_index - 1) / self._lab_seg_total)
                return
            if s.startswith("[long] done segments="):
                self._set_file_progress(0.97)
                return
            if "[lab] done seconds=" in s:
                if self._lab_seg_total > 0:
                    self._set_file_progress(0.04 + 0.88 * self._lab_seg_index / self._lab_seg_total)
                else:
                    self._set_file_progress(0.9)
                return
        if self._run_engine == "v20":
            if low.startswith("[v18] chunked plan"):
                self._set_file_progress(0.03)
                return
            m = re.match(r"\[v18\] chunk (\d+)/(\d+) done", low)
            if m:
                i = int(m.group(1))
                n = max(1, int(m.group(2)))
                self._set_file_progress(0.05 + 0.80 * i / n)
                return
            if low.startswith("[v18] plan "):
                self._set_file_progress(0.08)
                return
            if low.startswith("[v19] parallel bands done"):
                self._set_file_progress(0.86)
                return
            if low.startswith("[v18] written "):
                self._set_file_progress(0.985)
                return
        if "input upsample " in low:
            self._set_file_progress(0.06)
        elif low.startswith("[v17] plan "):
            self._set_file_progress(0.08)
        elif "[v17 ch " in low:
            try:
                self._channel_idx = int(s.split("[v17 ch ", 1)[1].split("]", 1)[0])
            except Exception:
                pass
            self._set_file_progress(0.14 + min(0.06, self._channel_idx * 0.03))
        elif "energy:" in low:
            c = max(1, int(self._channel_count))
            idx = max(0, min(c - 1, int(self._channel_idx)))
            self._set_file_progress(0.18 + 0.66 * ((idx + 1) / c))
        elif "[v17] core done ch=" in low:
            try:
                idx = int(s.split("ch=", 1)[1].strip())
            except Exception:
                return
            c = max(1, int(self._channel_count))
            if idx >= c - 1:
                self._set_file_progress(0.88)
        elif "level restore after pitch resample" in low:
            self._set_file_progress(0.94)
        elif "pitch resample " in low:
            self._set_file_progress(0.92)
        elif low.startswith("[v17] normalize ->") or low.startswith("[v17] no clipping:"):
            self._set_file_progress(0.96)
        elif low.startswith("written "):
            self._set_file_progress(0.985)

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

    def _start_export(self, master: Path, out: Path):
        """渲染/母版完成后，用独立QProcess异步转码，保持界面可响应、可中断。"""
        spec = OUTPUT_FORMAT_SPECS.get(self._run_format, {})
        self._run_phase = "export"
        self._set_status(f"正在转码 {spec.get('label', self._run_format)}  ·  " +
                         self._queue[self._queue_index].path.name, "running")
        self._set_file_progress(0.985)
        proc = QProcess(self)
        self._process = proc
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.setWorkingDirectory(str(APP_DIR))
        proc.readyReadStandardOutput.connect(self._on_process_output)
        proc.finished.connect(self._on_process_finished)
        proc.errorOccurred.connect(self._on_process_error)
        self._log_buf = ""
        if getattr(sys, "frozen", False):
            # 冻结exe没有可执行的.py脚本：同exe走--export-audio子命令（CPU/旧GPU回退路径用）。
            proc.start(sys.executable, ["--export-audio", str(master), str(out),
                                        "--format", self._run_format])
        else:
            proc.start(sys.executable, ["-B", "-m", "noodle_stretcher.export.audio",
                                        str(master), str(out), "--format", self._run_format])

    def _on_process_finished(self, exit_code: int, exit_status):
        proc = self._process
        if proc is not None:
            self._on_process_output()
        self._process = None
        phase = getattr(self, "_run_phase", "render")
        if phase == "export":
            # 转码器输出一行JSON摘要；失败时保留其日志供排查。
            if self._log_buf.strip():
                tail_lines = [x.strip() for x in (self._log_buf + "\n" +
                                                  self._log_tail).splitlines() if x.strip()]
                self._log_buf = ""
            else:
                tail_lines = [x.strip() for x in self._log_tail.splitlines() if x.strip()]
            master = self._current_master
            out = self._current_output
            ok = bool(exit_code == 0 and out is not None and out.exists()
                      and out.stat().st_size > 0 and not self._stopping)
            self._last_export_info = None
            self._last_export_error = ""
            if tail_lines:
                try:
                    info = json.loads(tail_lines[-1])
                    if isinstance(info, dict) and info.get("format") in ("opus", "aac"):
                        self._last_export_info = info
                except Exception:
                    pass
            if not ok:
                self._last_export_error = (tail_lines[-1] if tail_lines else
                                           f"exporter exit={exit_code}")
            if master is not None:
                try:
                    master.unlink(missing_ok=True)
                except Exception:
                    pass
            self._current_master = None
            self._run_phase = "render"
            if self._stopping:
                self._cleanup_current_output()
                self._cleanup_lab_temp_dirs()
                self._finish_run(True)
                return
            self._accept_current_result(ok)
            return
        # ---- 渲染后端（FLAC母版）完成 ----
        if self._log_buf:
            self._handle_log_line(self._log_buf)
            self._log_buf = ""
        if self._stopping:
            # 中断：删除当前半成品文件/母版，后面的队列不再跑。
            self._cleanup_current_output()
            self._cleanup_lab_temp_dirs()
            self._finish_run(True)
            return
        out = self._current_output
        if exit_code == 0 and self._run_format != "flac" and self._run_engine != "gpu2pipe":
            master = self._current_master
            if (master is not None and master.exists() and master.stat().st_size > 0
                    and out is not None):
                self._start_export(master, out)
                return
        ok = bool(exit_code == 0 and out is not None and out.exists()
                  and out.stat().st_size > 0)
        if ok and self._run_engine == "gpu2pipe" and self._run_format != "flac":
            self._last_export_info = {
                "format": self._run_format, "direct_from_pcm": True,
                "output_file": str(out), "output_bytes": int(out.stat().st_size),
                "codec_rate_policy": ("VBR" if self._run_format == "opus"
                                      else "pure quality VBR (QSCALE)"),
            }
        self._accept_current_result(ok)

    def _accept_current_result(self, ok: bool):
        if ok:
            self._done += 1
        else:
            self._failed.append(self._queue[self._queue_index].path.name)
            self._cleanup_current_output()
        self._set_file_progress(1.0)
        self._queue_index += 1
        self._cleanup_lab_temp_dirs()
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
        try:
            if getattr(self, "_current_master", None) is not None:
                self._current_master.unlink(missing_ok=True)
        except Exception:
            pass
        self._current_master = None

    def _cleanup_lab_temp_dirs(self):
        """清掉本次UI运行中新版GPU后端在输出目录创建的临时目录。

        后端正常/异常退出本来会自己finally清理；这里主要兜底硬中断（taskkill无法
        跑finally）或异常崩溃。只删除开工前不存在的longrun_*，不碰以后可能并行的
        其它运行遗留（开工前快照）。"""
        out = getattr(self, "_output_dir", None)
        if out is None:
            return
        try:
            for p in out.glob("longrun_*"):
                if p.is_dir() and p.name not in getattr(self, "_lab_tmp_before", set()):
                    shutil.rmtree(p, ignore_errors=True)
        except Exception:
            pass

    def _finish_run(self, interrupted: bool):
        total = len(self._queue)
        self._set_running(False)
        if not interrupted:
            self._progress_fraction = 1.0
        self.progress_bar.set_progress(self._progress_fraction)
        if interrupted:
            self._set_status(f"已中断  ·  已完成 {self._done} / {total} 个文件", "warn")
        elif self._failed:
            self._set_status(f"处理结束  ·  成功 {self._done}，失败 {len(self._failed)} 个文件", "error")
        else:
            spec = OUTPUT_FORMAT_SPECS.get(self._run_format, OUTPUT_FORMAT_SPECS["flac"])
            self._set_status(f"全部完成  ·  {self._done} 个 {spec['label']} 已写入输出目录", "ok")
        # 清理临时目录
        if self._tempdir is not None:
            try:
                self._tempdir.cleanup()
            except Exception:
                pass
            self._tempdir = None
        self._queue = []
        self._cleanup_lab_temp_dirs()
        self._refresh_disk_estimate()

    def interrupt_processing(self):
        if not self._running:
            return
        self._stopping = True
        self._set_status("正在中断…", "warn")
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
def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    app = QApplication(argv)
    app.setApplicationName(f"{APP_NAME_CN} {APP_NAME_EN}")
    app.setApplicationDisplayName(f"{APP_NAME_CN} · {APP_NAME_EN}")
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
    win = StretchStudioWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    # 统一分发入口（同时支持桌面界面与冻结exe的 --backend-lab / --export-audio）。
    from ..cli import main as cli_main
    raise SystemExit(cli_main())
