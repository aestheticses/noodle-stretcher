# PySide6 / shiboken6 / Qt 6.12.1 — notices and source information

This directory covers the Qt GUI stack actually bundled in `音乐拉面师傅_CPU.exe` v0.1.0
(and the optional GPU full build made from the same dependency set).

## Components and versions

- **PySide6-Essentials 6.12.1** (PyPI wheel)
- **shiboken6 6.12.1** (PyPI wheel)
- **Qt 6.12.1** runtime libraries (from the PySide6 wheel; `QtCore.qVersion() == 6.12.1`)
- Actual CPU-only package uses `Qt6Core.dll`, `Qt6Gui.dll`, `Qt6Widgets.dll`,
  `Qt6Network.dll`, `Qt6Svg.dll`, the corresponding PySide6 extension modules,
  `pyside6.abi3.dll`, `shiboken6/Shiboken.pyd`, `shiboken6/shiboken6.abi3.dll`
  and the Qt platform/image/style/TLS plugins listed in `build-info.txt`.
  The image-format plugins (`qgif`, `qjpeg`, `qtiff`, `qwebp`, etc.) come from the
  **qtimageformats** module in addition to the qtbase/qtsvg modules.

## License

The PySide6-Essentials and shiboken6 wheel metadata declares:

> `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`

The same three open-source alternatives plus a commercial option are recorded for the Qt
modules in the official SBOM shipped with the wheel.  This project is licensed as
GPL-3.0-or-later.  The full standard license texts are copied from the official Qt
source release in `LICENSES/` (all 40 license files from `qtbase`, `qtsvg` and
`qtimageformats`, including `libtiff.txt`).
Most relevant are:

- `LICENSES/LGPL-3.0-only.txt` — GNU Lesser General Public License v3
- `LICENSES/GPL-2.0-only.txt` — GNU General Public License v2
- `LICENSES/GPL-3.0-only.txt` — GNU General Public License v3
- `LICENSES/LGPL-2.1-or-later.txt`
- `LICENSES/Qt-GPL-exception-1.0.txt`
- `LicenseRef-Qt-Commercial.txt` — the commercial alternative text copied from the wheel;
  it is **not** the license option used here.

Qt is copyright The Qt Company Ltd. and other contributors.  Qt licensing overview:
<https://www.qt.io/licensing/>.  The PySide6/shiboken6 wheel metadata links to
<https://www.qt.io/terms-conditions> for commercial terms.

## Third-party code in Qt

Qt libraries include third-party code.  This directory includes an unmodified snapshot
of the official **Qt 6.12.1** page “Third-Party Code Used in Qt”:

- `Qt-6.12.1-third-party-notices.html` (open in a browser)

The page lists third-party components by Qt module with their license and copyright
details.  Live copy: <https://doc.qt.io/qt-6/licenses-used-in-qt.html>.
The shipped Qt runtime modules in this package are Qt Core, Gui, Widgets, Network,
Svg, Image Formats and their plugins; follow the page's sections for those modules.
Qt's own `LICENSES/` directories are included in full; the 40 files cover the licenses
referenced by those Qt source trees.

## Machine-readable SBOMs from the actual wheels

- `pyside6-essentials-6.12.1.cdx.json` — copied from
  `pyside6_essentials-6.12.1.dist-info/sboms/` in the installed wheel
- `shiboken6-6.12.1.cdx.json` — copied from `shiboken6-6.12.1.dist-info/sboms/`
- `build-info.txt` — local build/runtime versions, files and SHA-256 of the SBOM snapshots

These SBOMs are CycloneDX documents published by the QtCompany.  Some Qt module
entries declare no license field there; the package-level declared expression is
`LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only` as quoted above.

## Corresponding source

Qt for Python / PySide6 6.12.1 official source archive:

- <https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/pyside-setup-everywhere-src-6.12.1.tar.xz>
  (also available as `.zip` in the same directory)
- Source repository: <https://code.qt.io/cgit/pyside/pyside-setup.git/>; tag `v6.12.1`
  was verified reachable at <https://code.qt.io/cgit/pyside/pyside-setup.git/plain/README.md?h=v6.12.1>

Qt 6.12.1 modules used by the shipped Qt runtime:

- `qtbase` source: <https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/qtbase-everywhere-src-6.12.1.tar.xz>
- `qtsvg` source: <https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/qtsvg-everywhere-src-6.12.1.tar.xz>
- `qtimageformats` source (image-format plugins): <https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/qtimageformats-everywhere-src-6.12.1.tar.xz>
- Module index: <https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/>
- Source repository: <https://code.qt.io/cgit/qt/qtbase.git/> and <https://code.qt.io/cgit/qt/qtsvg.git/> (tags `v6.12.1`)

These are the official upstream source archives for the exact PySide6/Qt version in
this build.  The project does not modify PySide6, shiboken6 or Qt source; it links
dynamically against the unmodified libraries.  For LGPLv3 compliance, a recipient must
be able to replace the Qt libraries; the onedir layout keeps `_internal/PySide6/*.dll`
as ordinary files, and no license/DRM check prevents replacement with a compatible
modified build.

## Notes

- Microsoft Visual C++ runtime DLLs shipped beside Qt (`MSVCP140.dll`,
  `VCRUNTIME140.dll`, etc.) are Microsoft redistributables under Microsoft's own terms.
  They are not covered by the Qt license.
- The optional full GPU build is not published; if a user rebuilds it from source, the
  same Qt/PySide6 notices apply.
