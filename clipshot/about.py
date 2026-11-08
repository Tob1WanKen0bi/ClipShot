"""About ClipShot: version, copyright, the GPL's notice, where the source is, and every licence
that comes with this copy."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6 import __version__ as PYSIDE_VERSION
from PySide6.QtCore import Qt, qVersion
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
                               QPushButton, QTextBrowser, QVBoxLayout)

from . import __version__, icons

SOURCE_URL = "https://github.com/Tob1WanKen0bi/ClipShot"
COPYRIGHT = "Copyright © 2026 Tob1WanKen0bi"
ROOT = Path(__file__).resolve().parent.parent

# file name -> what the list calls it; files not named here are listed by their own name
TITLES = {
    "LICENSE.txt": "ClipShot (GPL-3.0)",
    "LICENSE": "ClipShot (GPL-3.0)",
    "THIRD-PARTY-NOTICES.md": "Third-party software",
    "LGPL-3.0.txt": "Qt and Qt for Python (LGPL-3.0)",
    "Apache-2.0.txt": "OpenSSL (Apache-2.0)",
    "Python-LICENSE.txt": "Python",
    "NumPy-LICENSE.txt": "NumPy",
}


def license_files() -> list[Path]:
    """ClipShot's own licence first, then the notices, then the rest. A built program carries
    them inside (see tools/copy_licenses.py); a copy run from source has them in its folder."""
    if getattr(sys, "frozen", False):
        files = [p for p in (Path(getattr(sys, "_MEIPASS", "")) / "licenses").glob("*")
                 if p.is_file()]
    else:
        files = [ROOT / "LICENSE"] + [p for p in (ROOT / "licenses").glob("*") if p.is_file()]
    order = list(TITLES)
    return sorted((p for p in files if p.exists()),
                  key=lambda p: (order.index(p.name) if p.name in order else len(order), p.name))


class LicensesDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ClipShot licences")
        self.resize(720, 560)
        lay = QVBoxLayout(self)
        self.pick = QComboBox()
        self.files = license_files()
        for p in self.files:
            self.pick.addItem(TITLES.get(p.name, p.name))
        lay.addWidget(self.pick)
        self.text = QTextBrowser()
        self.text.setOpenExternalLinks(True)
        lay.addWidget(self.text, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.pick.currentIndexChanged.connect(self._show)
        if self.files:
            self._show(0)
        else:
            self.text.setPlainText("The licence files are missing from this copy. "
                                   f"You find them at {SOURCE_URL}")

    def _show(self, index: int) -> None:
        try:
            text = self.files[index].read_text(encoding="utf-8", errors="replace")
        except (IndexError, OSError) as err:
            self.text.setPlainText(str(err))
            return
        if self.files[index].suffix == ".md":
            self.text.setMarkdown(text)
        else:
            self.text.setPlainText(text)


class AboutDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("About ClipShot")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)

        head = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(QPixmap.fromImage(icons.app_icon_image(64)))
        head.addWidget(logo, 0, Qt.AlignTop)
        title = QLabel(f"<h2 style='margin:0'>ClipShot {__version__}</h2>"
                       "<p>Screenshots and screen recordings, with an editor for marking them up."
                       f"</p><p>{COPYRIGHT}</p>")
        title.setWordWrap(True)
        head.addWidget(title, 1)
        lay.addLayout(head)

        notice = QLabel(
            "<p>ClipShot is free software: you can redistribute it and/or modify it under the "
            "terms of the GNU General Public License as published by the Free Software "
            "Foundation, either version 3 of the License, or (at your option) any later "
            "version. It comes with ABSOLUTELY NO WARRANTY.</p>"
            f"<p>Source code: <a href='{SOURCE_URL}'>{SOURCE_URL}</a></p>"
            f"<p>Uses Qt {qVersion()} and Qt for Python {PYSIDE_VERSION} under the GNU LGPL, "
            "version 3, among the other software listed under <b>Licences</b>. "
            "Qt is a trademark of The Qt Company Ltd.</p>")
        notice.setWordWrap(True)
        notice.setOpenExternalLinks(True)
        notice.setTextInteractionFlags(Qt.TextBrowserInteraction)
        lay.addWidget(notice)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.licenses = QPushButton("Licences…")
        self.licenses.setAutoDefault(False)
        buttons.addButton(self.licenses, QDialogButtonBox.ActionRole)
        self.licenses.clicked.connect(self._show_licenses)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _show_licenses(self) -> None:
        LicensesDialog(self).exec()
