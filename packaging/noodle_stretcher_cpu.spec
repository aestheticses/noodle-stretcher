# -*- mode: python ; coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

# V1-only CPU 统一 onedir 构建：同一 exe 无参数=桌面界面，有参数=命令行。
# console=True 以支持在 cmd/PowerShell 里正常阻塞与输出；双击 GUI 时入口会隐藏本进程
# 独占的控制台（从已有终端启动则不动终端）。
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent

a = Analysis(
    [str(ROOT / "src" / "noodle_stretcher" / "cli.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[
        (str(ROOT / "src" / "noodle_stretcher" / "core" / "eq_v17_insduration_notch_gain.csv"),
         "noodle_stretcher/core"),
        (str(ROOT / "src" / "noodle_stretcher" / "core" / "v20_calibration.npz"),
         "noodle_stretcher/core"),
        (str(ROOT / "src" / "noodle_stretcher" / "core" / "v20_fast_calibration.npz"),
         "noodle_stretcher/core"),
        (str(ROOT / "src" / "noodle_stretcher" / "core" / "posteq5_tables_final.npz"),
         "noodle_stretcher/core"),
    ],
    hiddenimports=[
        "noodle_stretcher.ui.studio",
        "noodle_stretcher.cli_v1",
        "noodle_stretcher.core.v17",
        "noodle_stretcher.core.v18",
        "noodle_stretcher.core.v19",
        "noodle_stretcher.core.v20",
        "noodle_stretcher.core.v1",
        "scipy.fft",
        "scipy.signal",
        "noodle_stretcher.gpu.gpu2pipe",
        "noodle_stretcher.export.audio",
        "av",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "torch",
        "torchvision",
        "torchaudio",
        "triton",
        "nvidia",
        "pynvml",
        "noodle_stretcher.gpu.long_mode",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="音乐拉面师傅_CPU",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="音乐拉面师傅_CPU",
)
