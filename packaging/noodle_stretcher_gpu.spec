# -*- mode: python ; coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

# GPU 本地自用版：PyInstaller onedir，包含 torch/CUDA 依赖。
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
        # AOT insert/delete 规划与 delete 映射内核（.gitignore 忽略 DLL，
        # 构建前需用 tools/build_planner_native.py 生成）。
        (str(ROOT / "src" / "noodle_stretcher" / "gpu" / "planner_kernel.dll"),
         "noodle_stretcher/gpu"),
    ],
    hiddenimports=[
        "noodle_stretcher.ui.studio",
        "noodle_stretcher.ui.studio_gpu",
        "noodle_stretcher.cli_gpu",
        "noodle_stretcher.core.v1",
        "noodle_stretcher.core.v2_frac",
        "noodle_stretcher.core.v17",
        "noodle_stretcher.core.v18",
        "noodle_stretcher.core.v19",
        "noodle_stretcher.core.v20",
        "noodle_stretcher.gpu.gpu2pipe",
        "noodle_stretcher.gpu.v2frac_gpu",
        "noodle_stretcher.export.audio",
        "torch",
        "torch.fft",
        "pynvml",
        "av",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "torchvision",
        "torchaudio",
        "triton",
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
    name="音乐拉面师傅_GPU",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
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
    upx=False,
    upx_exclude=[],
    name="音乐拉面师傅_GPU",
)
