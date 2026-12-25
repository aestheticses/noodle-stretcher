# x265 — bundled notice and source information

- Binary: `_internal/av.libs/libx265-b6ce589a9447a92f155b07deef386dbb.dll`
- Windows version resource: `FileVersion 4.3+1-e9b8812`, product `x265`.
  The resource string “Multicoreware: GPLv2 or commercial” is embedded in the DLL.
- Copyright: MulticoreWare, Inc. and contributors.  The upstream COPYING carries the
  GPLv2 text and ends with the commercial-license availability statement:
  “This program is also available under a commercial proprietary license. For more
  information, contact us at license @ x265.com.”
- License: **GPL-2.0-or-later OR commercial**.  The project's upstream source `COPYING`
  is copied here in full (`COPYING`); GPLv2 is also in `../Qt/LICENSES/GPL-2.0-only.txt`.
- Project: <https://x265.org/> · repository <https://bitbucket.org/multicoreware/x265_git>
  · GitHub mirror <https://github.com/Multicorewareinc/x265>
- Exact source archive from PyAV's `pyav-ffmpeg` 9.1-2 pin:
  **x265 4.3** <https://github.com/Multicorewareinc/x265/releases/download/4.3/x265_4.3.tar.gz>
  — SHA-256 from `../FFmpeg/pyav-ffmpeg-9.1-2/pkg.py`:
  `83c53e4c8bbb8f1e33ed59e10a7d621d1d7801ca853910c3eb41f038b8ffb121`.
- PyAV's build applies `patches/x265.patch`; a copy is at
  `../FFmpeg/pyav-ffmpeg-9.1-2/x265.patch`.
- Build system: CMake; source directory in tarball is `source/`.

x265 is used by FFmpeg's libavcodec in the PyAV vendor build and its DLL is separately
shipped in `av.libs`.  This distribution relies on the GPLv2-or-later option, not the
commercial license.  Commercial licensing questions go to MulticoreWare; the free
option is governed by the included `COPYING`.
