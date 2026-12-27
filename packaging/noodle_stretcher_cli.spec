# -*- mode: python ; coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

# V1-only 命令行版本：console exe，无 PySide6/界面；与 GUI 使用同一个 V1 核心。
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent

a = Analysis(
    [str(ROOT / "src" / "noodle_stretcher" / "cli_v1.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[
        (str(ROOT / "src" / "noodle_stretcher" / "core" / "eq_v17_insduration_notch_gain.csv"),
         "noodle_stretcher/core"),
        (str(ROOT / "src" / "noodle_stretcher" / "core" / "v20_calibration.npz"),
         "noodle_stretcher/core"),
        (str(ROOT / "src" / "noodle_stretcher" / "core" / "v20_fast_calibration.npz"),
         "noodle_stretcher/core"),
    ],
    hiddenimports=[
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
        "PySide6",
        "shiboken6",
        "noodle_stretcher.ui",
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
    name="noodle-stretcher-cli",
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
    name="noodle-stretcher-cli",
)
