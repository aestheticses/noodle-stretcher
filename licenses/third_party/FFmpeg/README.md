# FFmpeg 9.1 — notices and source information

## What is actually bundled

`音乐拉面师傅_CPU.exe` v0.1.0 ships the **PyAV 19.1.0** binary wheel.  Its `_internal/av.libs`
includes these FFmpeg shared libraries (DLL filename version suffixes are ABI/build
tags from the wheel; SHA-256 and library versions are recorded in `build-info.txt`):

- libavutil 61.19.100
- libavcodec 63.24.100
- libavformat 63.16.100
- libavdevice 63.5.100
- libavfilter 12.8.100
- libswscale 10.5.100
- libswresample 7.6.100

The Python wrapper PyAV is under BSD-3-Clause; that does **not** replace the licenses
of the bundled FFmpeg and codec libraries.  See `../PyAV/`.

## License of the bundled FFmpeg binaries

The actual `avcodec-63-...dll` in this environment self-reports:

> `GPL version 3 or later`

Its embedded configure string includes `--enable-version3 --enable-libx264
--enable-libx265` (full string in `build-info.txt`).  FFmpeg's official `LICENSE.md`
explains that enabling GPL libraries such as x264/x265 makes the combined FFmpeg build
GPL, and `--enable-version3` selects GPLv3-or-later.  For this distributed Windows
binary, treat the FFmpeg libraries as **GPL-3.0-or-later**.

Included official license texts:

- `LICENSE.md` — FFmpeg's own explanation of which parts are LGPL/GPL
- `COPYING.GPLv2` / `COPYING.GPLv3`
- `COPYING.LGPLv2.1` / `COPYING.LGPLv3`

The project as a whole is GPL-3.0-or-later; the root `LICENSE` contains the GPLv3 text.
These files are the pristine upstream files for FFmpeg tag `n9.1`, not a paraphrase.

Copyright: the FFmpeg Project and contributors; individual files retain their own
copyright notices as stated in the source.

## x264 and x265 linked by this FFmpeg build

The FFmpeg configure line enables `libx264` and `libx265`.  Actual bundled DLLs:

- **libx264 0.165.x / build 165** — GPL-2.0-or-later; copyright 2003–2025 x264 project.
  Source pin from PyAV's build is commit
  `0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee`.  See `../x264/README.md` and `../x264/COPYING`.
- **libx265 4.3+1-e9b8812** — GPL-2.0-or-later or a separate commercial license from
  MulticoreWare; this release relies on GPLv2+.  The upstream COPYING ends with the
  commercial-license availability statement.  See `../x265/README.md` and `../x265/COPYING`.

## Other libraries bundled by the same PyAV FFmpeg build

`av.libs` also contains these dependencies linked/used by FFmpeg (the pin list is
`pyav-ffmpeg-9.1-2/pkg.py`, from which the versions below come):

| Library | Version/pin | Upstream source |
|---|---|---|
| bwlame | 4.1.0 | <https://github.com/basswood-io/bwlame> |
| opus | 1.6.1 | <https://ftp.osuosl.org/pub/xiph/releases/opus/opus-1.6.1.tar.gz> |
| dav1d | 1.5.5 | <https://code.videolan.org/videolan/dav1d/-/archive/1.5.5/dav1d-1.5.5.tar.bz2> |
| SVT-AV1 | 4.3.0 | <https://gitlab.com/AOMediaCodec/SVT-AV1/-/archive/v4.3.0/SVT-AV1-v4.3.0.tar.bz2> |
| libvpx | 1.17.0 | <https://github.com/webmproject/libvpx/archive/refs/tags/v1.17.0.tar.gz> |
| libwebp | 1.6.0 | <https://github.com/webmproject/libwebp/archive/refs/tags/v1.6.0.tar.gz> |
| libvmaf | 3.2.1 | <https://github.com/Netflix/vmaf/archive/refs/tags/v3.2.1.tar.gz> |
| freetype | 2.15.0 | <https://download.savannah.gnu.org/releases/freetype/freetype-2.15.0.tar.xz> |
| fribidi | 1.0.18 | <https://github.com/fribidi/fribidi/releases/download/v1.0.18/fribidi-1.0.18.tar.xz> |
| harfbuzz | 15.2.0 | <https://github.com/harfbuzz/harfbuzz/releases/download/15.2.0/harfbuzz-15.2.0.tar.xz> |
| libunibreak | 8.0.1 | <https://github.com/adah1972/libunibreak/releases/download/libunibreak_8_0_1/libunibreak-8.0.1.tar.gz> |
| libass | 0.17.5 | <https://github.com/libass/libass/releases/download/0.17.5/libass-0.17.5.tar.xz> |
| libvpl | 2.17.0 | <https://github.com/intel/libvpl/archive/refs/tags/v2.17.0.tar.gz> |
| nv-codec-headers | n13.0.19.1 | <https://github.com/FFmpeg/nv-codec-headers/archive/refs/tags/n13.0.19.1.tar.gz> |
| AMF headers | 1.5.3 | <https://github.com/GPUOpen-LibrariesAndSDKs/AMF/releases/download/v1.5.3/AMF-headers-v1.5.3.tar.gz> |
| zlib | bundled build (libz-1 DLL) | <https://zlib.net/> |
| libiconv | bundled build (libiconv-2 DLL) | <https://www.gnu.org/software/libiconv/> |
| GNU libgcc/libstdc++/libwinpthread | MinGW runtime DLLs | GCC runtime; GPLv3 + GCC Runtime Library Exception / respective runtime exception |

The upstream `pyav-ffmpeg-9.1-2/README.md` lists the enabled feature packages.  The
`pkg.py` copied beside it is the exact source-pin manifest used for the build (including
SHA-256 for each tarball).  For the other permissively-licensed libraries, follow their
own license texts/copyright files in the corresponding upstream source archives.
Qt's `../Qt/LICENSES` copies several common texts (MIT, BSD, Zlib, LGPL-2.1, etc.) for
convenience, but each library's upstream README/COPYING is authoritative.

## Corresponding source for FFmpeg / x264 / x265

Exact pin from PyAV v19.1.0 (`scripts/ffmpeg-latest.json` →
`pyav-ffmpeg` release **9.1-2**, Windows x86_64 asset):

- Vendor binary record: <https://github.com/PyAV-Org/pyav-ffmpeg/releases/tag/9.1-2>
- Build scripts/patches/source pins: <https://github.com/PyAV-Org/pyav-ffmpeg/tree/9.1-2>
  (`scripts/pkg.py`, `scripts/build-ffmpeg.py`, `patches/`, and `pyav-ffmpeg-9.1-2/` here)
- **FFmpeg 9.1 source tarball:** <https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz>
- **x264 source** at pinned commit 0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee:
  <https://code.videolan.org/videolan/x264/-/archive/0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee/x264-0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee.tar.bz2>
- **x265 4.3 source:** <https://github.com/Multicorewareinc/x265/releases/download/4.3/x265_4.3.tar.gz>
- PyAV v19.1.0 source: <https://github.com/PyAV-Org/PyAV/archive/refs/tags/v19.1.0.tar.gz>
- PyAV source repo: <https://github.com/PyAV-Org/PyAV/tree/v19.1.0>

PyAV's build includes the patches `patches/ffmpeg.patch` and `patches/x265.patch`
copies are in `pyav-ffmpeg-9.1-2/`.  Other dependencies' exact source URLs are in
`pyav-ffmpeg-9.1-2/pkg.py`.

## IMPORTANT for redistribution

This notice pack gives full license texts and source locations.  When you publish the
binary zip on GitHub Releases, the GPLv3/GPLv2 corresponding-source obligation still
applies.  The safest implementation is to attach the exact upstream source archives
listed above (plus the small pyav-ffmpeg patch/build tree) to the **same GitHub
Release**, or provide them in an equivalent archive server together with a written
offer.  Merely linking to this page/these URLs is informational and may not by itself
satisfy every GPL source-delivery requirement.  This file is an engineering
notice/inventory, not legal advice.
