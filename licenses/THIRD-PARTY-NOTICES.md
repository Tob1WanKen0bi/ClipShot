# Third-party software in ClipShot

ClipShot itself is free software under the GNU General Public License, version 3 or later
(see `LICENSE`). Its source code, for every release, is at
https://github.com/Tob1WanKen0bi/ClipShot.

The Windows program built with `build.bat` (`ClipShot.exe`) and the Mac app built with
`build-mac.sh` (`ClipShot.app`) also contain the software below, each under its own licence.
The licence texts are inside the program (**About ClipShot › Licences…** in the tray menu, or
in the ClipShot menu on a Mac) and next to it in the download. The source version
(`run.bat`, `install-linux.sh`) contains none of it: pip installs these packages from PyPI,
together with their licences.

| Software | Licence | Where its source is |
|---|---|---|
| Qt 6 and Qt for Python (PySide6, Shiboken6) © The Qt Company Ltd. | LGPL-3.0 (`LGPL-3.0.txt`, which adds to the GPL-3.0 in `LICENSE`) | https://download.qt.io/official_releases/qt/ and https://code.qt.io/cgit/pyside/pyside-setup.git/ |
| Qt Virtual Keyboard, which Qt's input plugins bring along | GPL-3.0 (`LICENSE`) | https://download.qt.io/official_releases/qt/ |
| Libraries inside Qt, such as FreeType, HarfBuzz, libpng, libjpeg, libwebp, zlib, PCRE2 and PDFium | Their own licences, listed at https://doc.qt.io/qt-6/licenses-used-in-qt.html. Portions of this software are copyright © The FreeType Project (www.freetype.org). All rights reserved. | the same Qt source |
| FFmpeg libraries used by Qt Multimedia (avcodec, avformat, avutil, swresample, swscale) | LGPL-2.1 or later | https://ffmpeg.org/download.html |
| OpenSSL (libssl, libcrypto), used for secure connections | Apache-2.0 (`Apache-2.0.txt`) | https://openssl-library.org/source/ |
| Python | PSF License (`Python-LICENSE.txt`, which also covers the libraries Python brings along) | https://www.python.org/downloads/source/ |
| NumPy, with the libraries it bundles (OpenBLAS and others) | BSD-3-Clause and others (`NumPy-LICENSE.txt`) | https://github.com/numpy/numpy |
| PyInstaller bootloader, which starts the program | GPL-2.0 or later with an exception for programs it builds | https://github.com/pyinstaller/pyinstaller |

**Using a different Qt.** ClipShot uses Qt and the FFmpeg libraries unchanged, through Qt for
Python. To use a modified or different version of them:

- Run ClipShot from source with that version installed, or build the program again with
  `build.bat` or `build-mac.sh` after installing it. The scripts are part of ClipShot's source.
- In the Windows folder build (`build.bat` without `onefile`), the Qt libraries are separate
  files in `ClipShot\_internal\PySide6` that you can replace with compatible ones.
- In the Mac app, they are in `ClipShot.app/Contents/Frameworks`. After replacing them, sign
  the app again with `codesign --force --deep --sign - ClipShot.app` (this replaces the
  developer's signature with your own local one).

If one of the source links above stops working, ask through the project's GitHub page and you
will get the source of the version that came with your copy of ClipShot.

**ffmpeg program.** For recording and exporting videos, ClipShot can download the ffmpeg
program the first time it is needed (from gyan.dev on Windows, from BtbN's builds on GitHub on
Linux, from ffmpeg.martin-riedl.de on macOS). It is not part of ClipShot's download; it comes
from those publishers under its own licence (GPL-3.0), which is saved in the same folder.
