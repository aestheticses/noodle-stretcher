# Third-Party Notices / 第三方许可通知

适用范围：**音乐拉面师傅 (NOODLE STRETCHER) v0.1.0，Windows x64 CPU-only Release**
（`音乐拉面师傅_CPU.exe` + `_internal`）的实际核验记录；v1.0.0 源码候选沿用同一组
运行时依赖，v1.0.0 未重建新二进制（发布前须重建并按本清单重新核对）。更新日期：2026-12-25。

本项目原创源码以 **Mozilla Public License 2.0（MPL-2.0）** 发布，见根目录 `LICENSE`。
MPL-2.0只覆盖本项目贡献者有权许可的原创部分，**不改变任何第三方组件的许可**。当前
CPU-only二进制仍捆绑GPL-3.0-or-later（FFmpeg实际DLL等）、GPL-2.0-or-later（x264、
x265等）及其他第三方组件；这些组件继续适用下表各自许可，分发二进制时应同时履行其
条款（包括相应GPL对应源码义务），不能把整个二进制只标为MPL-2.0。本文件是工程许可
清单与上游通知的索引，不构成法律意见。

## 1. CPU-only 预编译包实际包含的主要第三方组件

| 组件 | 本机实际版本/身份 | 许可证（以随附官方文本为准） | 许可文本/通知位置 |
|---|---|---|---|
| PySide6-Essentials / shiboken6 | 6.12.1（PyPI wheels） | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only；亦提供商业许可 | `licenses/third_party/Qt/`（README、SBOM、完整`LICENSES/`） |
| Qt 运行库 | Qt 6.12.1（PySide6 wheel 内`Qt6Core/Gui/Widgets/Network/Svg`及插件） | 同上；Qt 官方 SBOM/许可清单见目录 | `licenses/third_party/Qt/Qt-6.12.1-third-party-notices.html` |
| PyAV | 19.1.0（`av` PyPI wheel） | **BSD-3-Clause**（仅 Python 包装层） | `licenses/third_party/PyAV/LICENSE.txt`、`AUTHORS.rst` |
| FFmpeg | **9.1**（PyAV wheel 的 `av.libs`；libavcodec 63.24.100等） | 实际 DLL 自报 **GPL-3.0-or-later**（见下） | `licenses/third_party/FFmpeg/LICENSE.md`、`COPYING.*`、`build-info.txt` |
| x264 | **0.165.x / build 165**（`libx264-165-...dll`） | **GPL-2.0-or-later** | `licenses/third_party/x264/COPYING`、`README.md` |
| x265 | **4.3+1-e9b8812**（`libx265-...dll`） | **GPL-2.0-or-later OR commercial**（本发行选择GPL） | `licenses/third_party/x265/COPYING`、`README.md` |
| libopus | PyAV / libsndfile 随附的 libopus | BSD-3-Clause | `licenses/third_party/FFmpeg/README.md` 列出版本/源码；Qt 目录有BSD文本 |
| soundfile | 0.14.0 | BSD-3-Clause | `licenses/third_party/soundfile-LICENSE.txt` |
| libsndfile 及相关解码库 | soundfile wheel 内（libsndfile等） | LGPL-2.1；随轮内附 FLAC/Ogg/Opus/Vorbis等BSD、LAME LGPL-2+、mpg123 LGPL-2.1 | `licenses/third_party/libsndfile-COPYING.LGPL-2.1.txt` |
| NumPy | 2.5.5 | BSD-3-Clause及随附的其他许可（0BSD/MIT/Zlib/CC0等） | `licenses/third_party/NumPy-LICENSE.txt` |
| SciPy | 1.18.1 | BSD-3-Clause（许可文件含随附GCC Runtime Exception等） | `licenses/third_party/SciPy-LICENSE.txt` |
| psutil | 7.2.2（PyInstaller一并带入的依赖，约0.1MB） | BSD-3-Clause | 上游<https://github.com/giampaolo/psutil>；许可文本未单独归档（BSD-3-Clause标准文本见`Qt/LICENSES/BSD-3-Clause.txt`） |
| Visual C++ 运行库 | `MSVCP140*.dll`、`VCRUNTIME140*.dll`（PySide6/shiboken6/顶层） | Microsoft Visual C++ redistributable条款 | 微软官方条款；非本项目GPL授权范围 |
| PyInstaller bootloader | 6.22.3 | GPLv2-or-later + bootloader exception | 上游<https://pyinstaller.org/> |
| opengl32sw.dll | Qt wheel 内软件OpenGL | 由Qt随附第三方许可覆盖/Mesa等 | 见`Qt/Qt-6.12.1-third-party-notices.html`及`Qt/LICENSES/` |

FFmpeg wheel 同时还捆绑了其他音视频/字体库（opus 1.6.1、dav1d 1.5.5、SVT-AV1 4.3.0、
libvpx 1.17.0、libwebp 1.6.0、libvmaf 3.2.1、freetype 2.15.0、fribidi 1.0.18、
harfbuzz 15.2.0、libunibreak 8.0.1、libass 0.17.5、libvpl 2.17.0、ncodec headers、
AMF headers、zlib/iconv/MinGW runtime等）。逐项版本、源码URL见
`licenses/third_party/FFmpeg/README.md` 及 `pyav-ffmpeg-9.1-2/{README.md,pkg.py}`。

**仅源码/自行构建才会出现的组件（当前CPU-only Release不包含）：**

| 组件 | 版本（源码环境） | 许可 | 说明 |
|---|---|---|---|
| PyTorch | 2.11.0+cu128 | BSD-3-Clause及随附多份第三方许可 | `PyTorch-LICENSE.txt`、`PyTorch-NOTICE.txt`；GPU版由用户自行从源码安装/打包 |
| NVIDIA CUDA/cuDNN等 | torch CUDA wheel内 | NVIDIA专有EULA | 不随CPU-only Release分发；GPU自行构建者需自行遵守 |
| zstandard | 0.26.0 | BSD-3-Clause | `zstandard-LICENSE.txt`；CPU-only包未打入 |

## 2. 本次已补齐的官方材料

### PySide6 / Qt 6.12.1

- `licenses/third_party/Qt/README.md`：版本、随包模块清单、许可选择、源码说明。
- `licenses/third_party/Qt/LICENSES/`：从官方 Qt 6.12.1源码（qtbase+qtsvg+qtimageformats）复制的
  **40** 份标准许可文本，包括 `LGPL-3.0-only.txt`、`GPL-2.0-only.txt`、
  `GPL-3.0-only.txt`、`LGPL-2.1-or-later.txt`、`Qt-GPL-exception-1.0.txt`、
  `LicenseRef-Qt-Commercial.txt` 等。
- `licenses/third_party/Qt/Qt-6.12.1-third-party-notices.html`：Qt 6.12.1官方页面
  “Third-Party Code Used in Qt”的原始快照；按模块列出Qt内部第三方组件及其许可证。
- `licenses/third_party/Qt/pyside6-essentials-6.12.1.cdx.json`、
  `shiboken6-6.12.1.cdx.json`：直接来自实际安装的PyPI wheel的官方SBOM。
- `licenses/third_party/Qt/build-info.txt`：实际版本、随包DLL/插件和SBOM SHA256。
- 实际wheel元数据的许可表达式：`LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`；
  官方SBOM记录Qt模块和PySide6同时有这三项开源选择以及商业许可（商业选项未使用）。
- 源码：PySide6官方源归档
  <https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/pyside-setup-everywhere-src-6.12.1.tar.xz>，
  Qt `qtbase`/`qtsvg`/`qtimageformats` 6.12.1官方源归档（精确链接见`Qt/README.md`）。
  本机构建未修改PySide6/shiboken6/Qt源码；DLL以onedir可替换文件形式随包。

### PyAV / FFmpeg 9.1 / x264 / x265

- `licenses/third_party/PyAV/`：PyAV 19.1.0的BSD-3-Clause `LICENSE.txt`、`AUTHORS.rst`，
  以及说明（BSD只适用于Python包装层）。
- `licenses/third_party/FFmpeg/LICENSE.md`：FFmpeg官方9.1 `LICENSE.md`；
  以及 `COPYING.GPLv2`、`COPYING.GPLv3`、`COPYING.LGPLv2.1`、`COPYING.LGPLv3`。
- `licenses/third_party/FFmpeg/build-info.txt`：实际 `avcodec-63-...dll` 的SHA256、
  库版本与**内嵌配置字符串**，并记录它自报 `GPL version 3 or later`。
- `licenses/third_party/FFmpeg/pyav-ffmpeg-9.1-2/`：PyAV实际使用的vendor构建
  tag `9.1-2` 的 `README.md`、`pkg.py`（精确源码URL/SHA256 pin）、
  `build-ffmpeg.py`、`build-ffmpeg.yml` 以及 `ffmpeg.patch`、`x265.patch`。
- `licenses/third_party/x264/COPYING`、`AUTHORS`、`README.md`：x264
  commit `0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee` 的官方GPLv2文本/作者/源码URL。
- `licenses/third_party/x265/COPYING`、`README.md`：x265 4.3官方GPLv2文本（含商业
  许可声明）/源码URL/构建补丁信息。

**FFmpeg许可判定依据**：PyAV 19.1.0的 `scripts/ffmpeg-latest.json` pin到
`pyav-ffmpeg` release `9.1-2`的 `ffmpeg-windows-x86_64.tar.gz`；本机实际
`avcodec-63-...dll`内嵌的license字符串是 `GPL version 3 or later`，configure含
`--enable-version3 --enable-libx264 --enable-libx265`。因此不能把本包内的
FFmpeg按纯LGPL处理；本通知按**GPL-3.0-or-later**处理其随包二进制。x264/x265
均按GPLv2-or-later处理（x265另有商业选项，本发行未使用）。

## 3. 完整源码说明与发布建议

详见根目录的 **`THIRD_PARTY_SOURCES.md`**，其中列出所有精确版本、不可变源码URL/
commit以及PyAV vendor构建pin。摘要：

- PySide6/shiboken6 6.12.1 source archive（Qt官方下载站）
- Qt 6.12.1 `qtbase`、`qtsvg` source archives（Qt官方下载站；校验与本地使用记录见Qt/README）
- FFmpeg 9.1: <https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz>
- x264 pinned commit tarball（见上）
- x265 4.3 source tarball（见上）
- PyAV 19.1.0 source tag `v19.1.0`
- `pyav-ffmpeg` 9.1-2 build scripts/patches/source pins

**二进制发布时的重要提醒**：本项目源代码采用MPL-2.0，不等于随包GPL组件也改成MPL-2.0。
以上是第三方许可文本和源码位置说明，不自动替代GPL的
“对应源码”交付义务。正式在GitHub Release发布CPU包时，建议把上述精确源码归档
（以及`pyav-ffmpeg-9.1-2`补丁/构建脚本）作为**同一Release的附件**一起上传，或
提供同等可获取的源码镜像与书面要约。LGPLv3/GPLv3保留用户替换/调试合规库的权利；
请勿用禁止替换/逆向的EULA或技术措施覆盖这些权利。本文件仅为工程合规整理，
正式商业发布前建议由熟悉开源许可的律师复核。

## 4. 上游参考链接

- Qt licensing: <https://www.qt.io/licensing/>
- Qt 6.12 third-party code: <https://doc.qt.io/qt-6/licenses-used-in-qt.html>
- Qt SBOM: <https://doc.qt.io/qt-6/sbom.html>
- FFmpeg legal: <https://ffmpeg.org/legal.html> · LICENSE: <https://github.com/FFmpeg/FFmpeg/blob/n9.1/LICENSE.md>
- x264: <https://code.videolan.org/videolan/x264> · x265: <https://x265.org/>
- PyAV: <https://pyav.basswood.io/> · <https://github.com/PyAV-Org/PyAV/tree/v19.1.0>
- pyav-ffmpeg: <https://github.com/PyAV-Org/pyav-ffmpeg/tree/9.1-2>
- GNU GPLv3: <https://www.gnu.org/licenses/gpl-3.0.html> · LGPLv3: <https://www.gnu.org/licenses/lgpl-3.0.html>
