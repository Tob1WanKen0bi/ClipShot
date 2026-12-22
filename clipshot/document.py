"""Loading and saving captures while keeping their annotations editable.

The PNG on disk is always the plain, flattened image, so it is safe to share: nothing that
was pixelated or covered can be recovered from it. The editable layers (the original
screenshot plus every annotation) go into a private store in the app data folder, keyed by
the SHA-1 of the PNG's bytes. The link therefore survives renames and moves, and a PNG
changed by another program simply opens as a flat image.
"""
from __future__ import annotations

import hashlib
import json
import os
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QStandardPaths
from PySide6.QtGui import QImage

FORMAT_VERSION = 1


@dataclass
class Doc:
    base: QImage                                  # screenshot without annotations
    path: Path | None = None
    items: list[dict] = field(default_factory=list)   # annotation states, each with "kind"
    images: dict[str, QImage] = field(default_factory=dict)  # pictures of image items
    home: list[int] | None = None                 # x, y, w, h of the canvas before it grew by itself
    digest: str | None = None                     # hash of the PNG this doc was loaded from


def edits_dir() -> Path:
    base = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
    d = Path(base) / "edits"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _sidecar(digest: str) -> Path:
    return edits_dir() / f"{digest}.ssedit"


def png_bytes(img: QImage) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def _image(data: bytes) -> QImage:
    return QImage.fromData(QByteArray(data), "PNG")


def from_image(img: QImage, path: Path | None = None) -> Doc:
    return Doc(base=img, path=path)


def load(path: Path) -> Doc | None:
    """Read a PNG; restore its editable layers if we saved them."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    flat = _image(data)
    if flat.isNull():
        flat = QImage(str(path))       # other formats the user may open
        return Doc(base=flat, path=path) if not flat.isNull() else None
    digest = hashlib.sha1(data).hexdigest()
    doc = _read_sidecar(digest, flat)
    if doc is None:
        return Doc(base=flat, path=path, digest=digest)
    doc.path, doc.digest = path, digest
    return doc


def _read_sidecar(digest: str, flat: QImage) -> Doc | None:
    f = _sidecar(digest)
    if not f.exists():
        return None
    try:
        with zipfile.ZipFile(f) as z:
            meta = json.loads(z.read("doc.json"))
            if meta.get("version", 0) > FORMAT_VERSION:
                return None
            base = _image(z.read("base.png"))
            if base.isNull() or base.size() != flat.size():
                return None
            images = {}
            for st in meta["items"]:
                if st.get("image"):
                    images[st["image"]] = _image(z.read(st["image"]))
            return Doc(base=base, items=meta["items"], images=images, home=meta.get("home"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None


def save(path: Path, flat: QImage, doc: Doc) -> str:
    """Write the flattened PNG and, if there are annotations, its editable layers.

    Returns the digest of the written PNG. Raises OSError on failure.
    """
    data = png_bytes(flat)
    digest = hashlib.sha1(data).hexdigest()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    try:
        os.replace(tmp, path)
    except OSError:
        # e.g. a viewer holds the file open on Windows; overwrite in place instead
        tmp.unlink(missing_ok=True)
        path.write_bytes(data)
    if doc.items:
        _write_sidecar(digest, doc)
    else:
        _sidecar(digest).unlink(missing_ok=True)
    return digest


def _write_sidecar(digest: str, doc: Doc) -> None:
    target = _sidecar(digest)
    tmp = target.with_suffix(".tmp")
    meta = {"version": FORMAT_VERSION,
            "size": [doc.base.width(), doc.base.height()],
            "items": doc.items}
    if doc.home:
        meta["home"] = doc.home
    with zipfile.ZipFile(tmp, "w") as z:
        z.writestr("doc.json", json.dumps(meta), compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("base.png", png_bytes(doc.base))
        for name, img in doc.images.items():
            z.writestr(name, png_bytes(img))
    os.replace(tmp, target)


def forget(digest: str | None) -> None:
    """Drop the editable layers stored for a PNG with this digest."""
    if digest:
        _sidecar(digest).unlink(missing_ok=True)


def forget_file(path: Path) -> None:
    try:
        forget(hashlib.sha1(path.read_bytes()).hexdigest())
    except OSError:
        pass
