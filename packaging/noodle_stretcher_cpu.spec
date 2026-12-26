# -*- mode: python ; coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

# CPU-only onedir 构建：不打包 torch/CUDA/cuDNN，界面默认CPU并禁用GPU选项。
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
    ],
    hiddenimports=[
        "noodle_stretcher.ui.studio",
        "noodle_stretcher.core.v17",
        "noodle_stretcher.core.v18",
        "noodle_stretcher.core.v19",
        "noodle_stretcher.core.v20",
        "noodle_stretcher.core.v1",
        "scipy.fft",
        "scipy.signal",
        "noodle_stretcher.core.long_cuts",
        "noodle_stretcher.gpu.gpu2pipe",
        "noodle_stretcher.export.audio",
        "av",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(ROOT / "packaging" / "cpu_only_runtime_hook.py")],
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
    console=False,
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
