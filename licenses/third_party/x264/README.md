# x264 — bundled notice and source information

- Binary: `_internal/av.libs/libx264-165-c7e23393c28c2687d94852ea95e77377.dll`
- Windows version resource: `FileVersion 0.165.x`, product `x264`, build number 165
  (DLL ABI suffix `165`).
- Copyright: `Copyright (C) 2003-2025 x264 project`
- Project: <https://www.videolan.org/developers/x264.html> · repository
  <https://code.videolan.org/videolan/x264>
- License: **GPL-2.0-or-later** (the upstream `COPYING` is the GPLv2 text with the
  standard “either version 2 of the License, or (at your option) any later version”
  application notice).  Full text: `COPYING` in this directory; contributor list:
  `AUTHORS`.  The project's GPL licensing statement is at
  <https://code.videolan.org/videolan/x264/-/blob/master/COPYING>.
- Exact source pin used by PyAV's `pyav-ffmpeg` 9.1-2 build:
  commit `0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee`
  — <https://code.videolan.org/videolan/x264/-/archive/0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee/x264-0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee.tar.bz2>
  — SHA-256 from `../FFmpeg/pyav-ffmpeg-9.1-2/pkg.py`:
  `f05c59f2e83d494c36307025dca2d3afc6b4d185f3a3453d06cc4fecd7094057`.
- Build options (upstream pkg.py): `--disable-cli --disable-lsmash --disable-swscale
  --disable-ffms --disable-opencl --enable-strip` (plus `--disable-asm` on musl).

x264 is statically linked into/used by FFmpeg's libavcodec in the PyAV vendor build; the
x264 DLL is separately shipped in `av.libs`.  The exact `COPYING` and `AUTHORS` files in
this directory were fetched from the pinned x264 commit.
