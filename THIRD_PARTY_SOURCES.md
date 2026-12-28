# 第三方对应源码说明（v1.0.0 与 v1.5.0 构建核验）

本文是 `THIRD_PARTY_NOTICES.md` 的配套文件，列出 `音乐拉面师傅` v1.0.0 / v1.5.0 CPU-only
Windows 发布包实际使用的第三方组件版本、许可选择和精确源码位置。文中链接均已在本机
核对可访问；实际随包证据见 `licenses/third_party/`。本文件是工程清单，不是法律意见。
v1.5.0（2026-12-28）与 v1.0.0、v0.1.0 使用同一组运行时依赖；许可文本、版本与下列
精确源码归档不变。v1.5.0 Release 也随附同样 9 份归档与总清单 `SHA256SUMS.txt`。

## 0. 本项目源码

本项目原创代码与打包配置以 **Mozilla Public License 2.0（MPL-2.0）** 发布。对应源码即本仓库
（`noodle-stretcher`）中与发布二进制相同的版本；发布时在该版本上打 tag
（`v1.0.0`、`v1.5.0`）并保留完整提交历史。根目录 `LICENSE` 为MPL-2.0全文，
`THIRD_PARTY_NOTICES.md` 是第三方清单。**MPL-2.0仅覆盖本项目原创部分；随包第三方
GPL/LGPL等组件继续按各自许可提供，尤其FFmpeg/x264/x265的GPL义务不因本项目改用
MPL-2.0而消失。**

打包时的 CPU-only 入口/spec 均在仓库：
`packaging/noodle_stretcher_cpu.spec`、`src/noodle_stretcher/cli.py`。
CPU-only Release 不包含 PyTorch/CUDA/cuDNN；旧 GPU 全量模板已移出当前树。

## 1. 精确版本与源码位置

| 组件 | 实际版本/识别 | 许可选择 | 官方源码（精确到tag/commit/归档） | 本地文本 |
|---|---|---|---|---|
| PySide6-Essentials | 6.12.1 | LGPL-3.0-only 或 GPL-2.0-only 或 GPL-3.0-only（三选一） | <https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/pyside-setup-everywhere-src-6.12.1.tar.xz> ；源码库 <https://code.qt.io/cgit/pyside/pyside-setup.git/> tag `v6.12.1` | `licenses/third_party/Qt/` (SBOM、README、LICENSES) |
| shiboken6 | 6.12.1 | 同上 | 同上 PySide6源码归档 | 同上 |
| Qt | 6.12.1（QtCore 6.12.1、QtGui/Widgets/Network/Svg/plugins，含qtimageformats提供的图像插件） | LGPL-3.0-only 或 GPL-2.0-only 或 GPL-3.0-only；亦商业 | qtbase: <https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/qtbase-everywhere-src-6.12.1.tar.xz> ；qtsvg: <https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/qtsvg-everywhere-src-6.12.1.tar.xz> ；qtimageformats: <https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/qtimageformats-everywhere-src-6.12.1.tar.xz> | `Qt/Qt-6.12.1-third-party-notices.html`、`Qt/LICENSES/` |
| PyAV | 19.1.0 | BSD-3-Clause（仅Python包装层） | <https://github.com/PyAV-Org/PyAV/archive/refs/tags/v19.1.0.tar.gz> （tag `v19.1.0`） | `PyAV/LICENSE.txt`、`AUTHORS.rst` |
| FFmpeg | 9.1（实际DLL自报GPLv3 or later；见`FFmpeg/build-info.txt`） | **GPL-3.0-or-later**（因version3 + GPL编解码库） | <https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz> （SHA256 `1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433`，来自PyAV pin） | `FFmpeg/LICENSE.md`、`COPYING.GPLv3`、`COPYING.GPLv2`、`COPYING.LGPLv2.1`、`COPYING.LGPLv3` |
| x264 | 0.165.x / build 165 | **GPL-2.0-or-later** | commit `0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee`：<https://code.videolan.org/videolan/x264/-/archive/0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee/x264-0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee.tar.bz2> （SHA256 `f05c59f2e83d494c36307025dca2d3afc6b4d185f3a3453d06cc4fecd7094057`） | `x264/COPYING`、`AUTHORS`、`README.md` |
| x265 | 4.3+1-e9b8812（源码tar 4.3） | **GPL-2.0-or-later OR commercial**（本发行选GPL） | <https://github.com/Multicorewareinc/x265/releases/download/4.3/x265_4.3.tar.gz> （SHA256 `83c53e4c8bbb8f1e33ed59e10a7d621d1d7801ca853910c3eb41f038b8ffb121`） | `x265/COPYING`、`README.md` |
| pyav-ffmpeg vendor build | tag **9.1-2**（Windows x86_64） | 构建工具/补丁不单独授权，沿用所构建组件 | <https://github.com/PyAV-Org/pyav-ffmpeg/tree/9.1-2> ；二进制记录 <https://github.com/PyAV-Org/pyav-ffmpeg/releases/tag/9.1-2> | `FFmpeg/pyav-ffmpeg-9.1-2/` (README/pkg.py/build脚本/ffmpeg补丁/x265补丁) |

补充说明：
- PyAV v19.1.0 的 `scripts/ffmpeg-latest.json` 指向
  `https://github.com/PyAV-Org/pyav-ffmpeg/releases/download/9.1-2/ffmpeg-windows-x86_64.tar.gz`。
  本机实际 `av.libs` 中的 `avcodec-63-...dll` FileVersion 63.24.100 / ProductVersion 9.1，
  自报许可字符串 `GPL version 3 or later`。`FFmpeg/build-info.txt`记录其SHA256、
  `av.library_versions`、内嵌 configure 配置。
- `FFmpeg/pyav-ffmpeg-9.1-2/pkg.py` 是所有依赖源码URL与SHA256的原始pin文件；
  `FFmpeg/pyav-ffmpeg-9.1-2/build-ffmpeg.py` 是实际构建参数与包选择逻辑。
- 本机 PySide6/Qt 文件：PySide6 6.12.1 官方 wheel 的 SBOM（`pyside6-essentials-6.12.1.cdx.json`、
  `shiboken6-6.12.1.cdx.json`）与 Qt 官方文档快照 `Qt-6.12.1-third-party-notices.html` 已归档。
- Qt官方源码归档核验：qtbase 2026-12-25下载SHA256 `cd837bb9fd631e20439a04eaa0c2f252f19ad92fdf5adf10229d0fbc2fab2d53`；
  qtsvg SHA256 `6a7157a9a0556a129ae6582c7fbe57a0d6c0b83083cfcbd38d5d4a93b30c46e1`。
  qtimageformats SHA256 `20a40732228cf0734c5b2335d4a816c1cab97dcdcc6d13073c0b1065e1c6c608`。
  PySide6源码归档已从官方目录下载并核对：18,260,624B，SHA256 `0aa1cc6fccad1a3d326c01a793597d2c7cc9c81a9da2c2dd37e5d0bab04f2300`（来自官方同名`.sha256`文件）。
- PySide6/shiboken6版本：`PySide6.__version__=6.12.1`、`shiboken6.__version__=6.12.1`、
  `QtCore.qVersion()=6.12.1`。官方wheel metadata许可表达式：
  `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`。
- PyAV 19.1.0 license metadata: BSD-3-Clause；`av.__version__=19.1.0`；`av.ffmpeg_version_info=9.1`。

## 2. PyAV FFmpeg wheel 里的其他依赖（在 av.libs 出现）

`pyav-ffmpeg` 9.1-2的README/pkg.py pin：bwlame 4.1.0、opus 1.6.1、dav1d 1.5.5、
SVT-AV1 4.3.0、libvpx 1.17.0、libwebp 1.6.0、libvmaf 3.2.1、freetype 2.15.0、
fribidi 1.0.18、harfbuzz 15.2.0、libunibreak 8.0.1、libass 0.17.5、libvpl 2.17.0、
nv-codec-headers n13.0.19.1、AMF headers 1.5.3、nasm 3.02（构建工具）等。
逐项URL与SHA256见 `licenses/third_party/FFmpeg/pyav-ffmpeg-9.1-2/pkg.py` 与
`licenses/third_party/FFmpeg/README.md`。这些库各有自己的许可/版权文件，使用时以
各自上游源码为准；Qt目录的`LICENSES/`附带了BSD/MIT/Zlib/LGPL-2.1等通用文本。
`av.libs`还出现 libgcc/libstdc++/libwinpthread（MinGW/GCC运行时，GPLv3+GCC Runtime
Library Exception）与 libz/libiconv。当前包不包含Windows系统驱动或CUDA运行时。

## 3. GPL/LGPL对应源码交付（v1.0.0、v1.5.0已执行）

**v1.0.0 与 v1.5.0 Release 均已随附下列9份归档，以及总清单`SHA256SUMS.txt`**
（v1.0.0：<https://github.com/aestheticses/noodle-stretcher/releases/tag/v1.0.0>；
v1.5.0：<https://github.com/aestheticses/noodle-stretcher/releases/tag/v1.5.0>）。
GitHub同时为对应 tag 自动提供本项目源码`zip`/`tar.gz`；`pyav-ffmpeg`构建补丁也已在仓库`licenses/third_party/FFmpeg/pyav-ffmpeg-9.1-2/`。

| Release附件 | 字节 | SHA256 |
|---|---:|---|
| `pyside-setup-everywhere-src-6.12.1.tar.xz` | 18,260,624 | `0aa1cc6fccad1a3d326c01a793597d2c7cc9c81a9da2c2dd37e5d0bab04f2300` |
| `qtbase-everywhere-src-6.12.1.tar.xz` | 51,507,200 | `cd837bb9fd631e20439a04eaa0c2f252f19ad92fdf5adf10229d0fbc2fab2d53` |
| `qtsvg-everywhere-src-6.12.1.tar.xz` | 2,342,960 | `6a7157a9a0556a129ae6582c7fbe57a0d6c0b83083cfcbd38d5d4a93b30c46e1` |
| `qtimageformats-everywhere-src-6.12.1.tar.xz` | 1,847,108 | `20a40732228cf0734c5b2335d4a816c1cab97dcdcc6d13073c0b1065e1c6c608` |
| `ffmpeg-9.1.tar.xz` | 12,557,532 | `1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433` |
| `x264-0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee.tar.bz2` | 848,652 | `f05c59f2e83d494c36307025dca2d3afc6b4d185f3a3453d06cc4fecd7094057` |
| `x265_4.3.tar.gz` | 2,052,112 | `83c53e4c8bbb8f1e33ed59e10a7d621d1d7801ca853910c3eb41f038b8ffb121` |
| `av-19.1.0.tar.gz`（PyAV sdist） | 4,253,410 | `ad3b5d28670c1fe1ea8d4754f723ed9a05748fc882ff1af41455c9c76e6262b8` |
| `pyav-ffmpeg-9.1-2-buildtree.tar.gz`（6个构建/补丁文件） | 12,550 | `14ea0bb96b9ae313a2700b9329d9e1ca73b7a577592e1f017986d1f8b89b5c0f` |

下载后可用Release里的`SHA256SUMS.txt`校验；已逐份核对官方来源/期望值：FFmpeg、x264、x265、PyAV的SHA256来自`pyav-ffmpeg/pkg.py`或PyPI `av==19.1.0` sdist摘要；PySide6来自Qt官方同名`.sha256`；Qt三包为已下载官方归档。归档均能正常遍历读取（8个上游包加本地打包的构建树）。

**义务并不止于附件齐全**：再次分发CPU二进制仍须保留本项目MPL-2.0 `LICENSE`、`THIRD_PARTY_NOTICES.md`、`THIRD_PARTY_SOURCES.md`、`licenses/third_party/`与对应源码；不得用禁止替换/调试合规库的条款或技术措施覆盖GPL/LGPL权利；不改动第三方名称/版权声明，若分发修改过的Qt等LGPL库还需公开修改部分。随包GPL组件（FFmpeg GPL-3.0-or-later、x264/x265 GPL-2.0-or-later等）不因本项目源码采用MPL-2.0而改变许可，Release notes已注明。清单与校验为工程记录，不构成法律意见；正式商业发布仍建议律师复核。
