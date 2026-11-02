"""Light, dark, or follow-the-system colour theme."""
from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

THEMES = {"system": "Same as Windows" if sys.platform == "win32" else "Same as system",
          "light": "Light", "dark": "Dark"}
IS_MAC = sys.platform == "darwin"
UI_FONT = "Helvetica Neue" if IS_MAC else "Segoe UI"


def pt(size: int) -> int:
    """A font size chosen on Windows. A point is 1/72 inch on a Mac but 1/96 on Windows, so the
    same number would come out a quarter smaller."""
    return round(size * 96 / 72) if IS_MAC else size


def is_dark() -> bool:
    return QGuiApplication.palette().color(QPalette.Window).lightness() < 128


def apply(theme: str) -> None:
    """Switch the whole app. Qt repaints every window; widgets refresh their icons on
    their PaletteChange event."""
    scheme = {"light": Qt.ColorScheme.Light,
              "dark": Qt.ColorScheme.Dark}.get(theme, Qt.ColorScheme.Unknown)
    QGuiApplication.styleHints().setColorScheme(scheme)
    if theme in ("light", "dark") and is_dark() != (theme == "dark"):
        # the platform ignored the request (some Linux desktops): fall back to Fusion
        app = QApplication.instance()
        app.setStyle("Fusion")
        app.setPalette(_palette(theme == "dark"))


def _palette(dark: bool) -> QPalette:
    p = QPalette()
    if dark:
        base, window, text, mid = "#1e1e1e", "#2b2b2b", "#f0f0f0", "#3c3c3c"
    else:
        base, window, text, mid = "#ffffff", "#f3f3f3", "#1a1a1a", "#d0d0d0"
    for role, color in ((QPalette.Window, window), (QPalette.Base, base),
                        (QPalette.AlternateBase, mid), (QPalette.Button, window),
                        (QPalette.WindowText, text), (QPalette.Text, text),
                        (QPalette.ButtonText, text), (QPalette.ToolTipBase, window),
                        (QPalette.ToolTipText, text), (QPalette.Mid, mid),
                        (QPalette.Highlight, "#0078d4"), (QPalette.HighlightedText, "#ffffff")):
        p.setColor(role, QColor(color))
    return p
