# PyAV 19.1.0 — notice and source information

- Package: `av` 19.1.0 (PyPI wheel; `av.__version__ == "19.1.0"`)
- License of the **Python wrapper**: BSD-3-Clause.  Full text in `LICENSE.txt` and at
  the repository root `../PyAV-LICENSE.txt`; contributors in `AUTHORS.rst`.
- Copyright: PyAV contributors (see `AUTHORS.rst`).
- Source code: <https://github.com/PyAV-Org/PyAV/tree/v19.1.0>
  and source archive <https://github.com/PyAV-Org/PyAV/archive/refs/tags/v19.1.0.tar.gz>.
- Home: <https://pyav.basswood.io>.
- PyPI wheel/provenance: <https://pypi.org/project/av/19.1.0/>.

**Important:** the binary wheel also ships FFmpeg libraries and other codec libraries
inside `_internal/av.libs`.  Those binaries are not covered by PyAV's BSD-3-Clause.
In this build FFmpeg is 9.1 and self-reports GPL-3.0-or-later; x264 and x265 are also
included.  See `../FFmpeg/README.md`, `../x264/README.md`, `../x265/README.md` and
`../FFmpeg/build-info.txt` for the notices, license texts and exact source links.

PyAV v19.1.0's `scripts/ffmpeg-latest.json` points at
`https://github.com/PyAV-Org/pyav-ffmpeg/releases/download/9.1-2/ffmpeg-windows-x86_64.tar.gz`;
that is the vendor build whose libraries were found in this environment.  Copies of
the relevant pin/build files are in `../FFmpeg/pyav-ffmpeg-9.1-2/`.
