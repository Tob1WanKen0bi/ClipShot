# Third-party software in ClipShot

ClipShot itself is free software under the GNU General Public License, version 3 or later
(see `LICENSE`). The Windows `.exe` built with `build.bat` also contains the software below,
each under its own licence. The source version (`run.bat`, `install-linux.sh`) contains none
of it: pip installs these packages from PyPI, together with their licences.

| Software | Licence | Where its source is |
|---|---|---|
| Qt 6 and Qt for Python (PySide6, Shiboken6) © The Qt Company Ltd. | LGPL-3.0 (`LGPL-3.0.txt`, which adds to the GPL-3.0 in `LICENSE`) | https://download.qt.io/official_releases/qt/ and https://code.qt.io/cgit/pyside/pyside-setup.git/ |
| FFmpeg libraries used by Qt Multimedia (avcodec, avformat, avutil, swresample, swscale) | LGPL-2.1 or later | https://ffmpeg.org/download.html |
| Python | PSF License (`Python-LICENSE.txt`) | https://www.python.org/downloads/source/ |
| NumPy, with the libraries it bundles | BSD-3-Clause and others (`NumPy-LICENSE.txt`) | https://github.com/numpy/numpy |
| PyInstaller bootloader, which starts the `.exe` | GPL-2.0 or later with an exception for programs it builds | https://github.com/pyinstaller/pyinstaller |

ClipShot uses Qt and FFmpeg unchanged, through Qt for Python. To use a different version of
them, run ClipShot from source with that version installed, or build the `.exe` again with
`build.bat` after installing it into `.venv`. ClipShot's own source is at the project's
GitHub page.

**ffmpeg program.** For recording and exporting videos, ClipShot can download the ffmpeg
program the first time it is needed (from gyan.dev on Windows, from BtbN's builds on GitHub on
Linux, from ffmpeg.martin-riedl.de on macOS). It is not part of ClipShot's download; it comes from those publishers under its own
licence (GPL-3.0), which is saved in the same folder.
