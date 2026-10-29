"""Writes assets/screensnap.ico (used for the .exe) from the built-in app icon."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtGui import QGuiApplication  # noqa: E402

app = QGuiApplication(sys.argv)
from screensnap.icons import app_icon_image  # noqa: E402

out = ROOT / "assets" / "screensnap.ico"
out.parent.mkdir(exist_ok=True)
app_icon_image(256).save(str(out), "ICO")
app_icon_image(256).save(str(out.with_suffix(".png")), "PNG")
print(out)
