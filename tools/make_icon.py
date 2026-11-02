"""Writes assets/clipshot.ico (used for the .exe), .png and, on a Mac, .icns (used for the .app)
from the built-in app icon."""
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QLinearGradient, QPainter  # noqa: E402

app = QGuiApplication(sys.argv)
from clipshot.icons import APP_ICON_SIZES, app_icon_image  # noqa: E402


def png_bytes(size: int) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    app_icon_image(size).save(buf, "PNG")
    return buf.data().data()


def write_ico(path: Path) -> None:
    """Every size as its own PNG entry, so Windows uses the pixel-tuned small icons instead
    of shrinking the 256 px one (Qt's ICO writer stores a single image)."""
    images = [png_bytes(size) for size in APP_ICON_SIZES]
    offset = 6 + 16 * len(images)
    entries = b""
    for size, data in zip(APP_ICON_SIZES, images):
        # width, height (0 = 256), colours, reserved, planes, bits, data size, data offset
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(struct.pack("<HHH", 0, 1, len(images)) + entries + b"".join(images))


def mac_icon_image(size: int) -> QImage:
    """macOS 26 shrinks an icon that doesn't fill Apple's rounded square and puts it on a gray
    plate, so the Mac's icon brings a plate of its own, on Apple's grid of 824 in 1024. While
    the app runs, the Dock shows the plain icon from setWindowIcon: there, macOS adds nothing."""
    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    s = size / 1024
    p = QPainter(img)
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    grad = QLinearGradient(0, 100 * s, 0, 924 * s)
    grad.setColorAt(0, QColor("#2e3340"))
    grad.setColorAt(1, QColor("#14161c"))
    p.setPen(Qt.NoPen)
    p.setBrush(grad)
    p.drawRoundedRect(QRectF(100 * s, 100 * s, 824 * s, 824 * s), 185 * s, 185 * s)
    logo = 600 * s
    p.drawImage(QRectF((size - logo) / 2, (size - logo) / 2, logo, logo), app_icon_image(1024))
    p.end()
    return img


def write_icns(path: Path) -> None:
    folder = path.with_suffix(".iconset")
    folder.mkdir(exist_ok=True)
    for size in (16, 32, 128, 256, 512):
        mac_icon_image(size).save(str(folder / f"icon_{size}x{size}.png"), "PNG")
        mac_icon_image(size * 2).save(str(folder / f"icon_{size}x{size}@2x.png"), "PNG")
    subprocess.run(["iconutil", "-c", "icns", "-o", str(path), str(folder)], check=True)
    shutil.rmtree(folder)


out = ROOT / "assets" / "clipshot.ico"
out.parent.mkdir(exist_ok=True)
write_ico(out)
app_icon_image(256).save(str(out.with_suffix(".png")), "PNG")
if sys.platform == "darwin":
    write_icns(out.with_suffix(".icns"))
print(out)
