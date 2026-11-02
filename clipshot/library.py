"""The editor's recent-captures tray: every PNG, recording and GIF in the save folder."""
from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (QFile, QFileSystemWatcher, QMimeData, QPointF, QProcess, QSize, Qt,
                            QTimer, QUrl, Signal)
from PySide6.QtGui import (QColor, QDesktopServices, QIcon, QImage, QImageReader, QPainter,
                           QPixmap, QPolygonF)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QInputDialog, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox)

from . import document, icons, inputs, media

THUMB = QSize(120, 76)
TRAY_LIMIT = 20
TRASH = "Trash" if media.IS_MAC else "recycle bin"
PATH_ROLE = Qt.UserRole + 1
MTIME_ROLE = Qt.UserRole + 2


def show_in_folder(path: Path) -> None:
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", str(path)])
    elif media.IS_MAC:
        subprocess.Popen(["open", "-R", str(path)])
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))


def copy_file_to_clipboard(path: Path) -> None:
    """Put the file itself on the clipboard, so it pastes into Explorer, chats and mail."""
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path))])
    QApplication.clipboard().setMimeData(mime)


def _video_badge(img: QImage | None, size: QSize) -> QPixmap:
    has_frame = img is not None and not img.isNull()
    pm = QPixmap(size)
    pm.fill(Qt.transparent if has_frame else QColor(40, 40, 40))   # before painting starts
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    if has_frame:
        scaled = img.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        x, y = (size.width() - scaled.width()) // 2, (size.height() - scaled.height()) // 2
        p.drawImage(x, y, scaled)
    c = QPointF(size.width() / 2, size.height() / 2)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(0, 0, 0, 150))
    p.drawEllipse(c, 16, 16)
    p.setBrush(QColor("white"))
    p.drawPolygon(QPolygonF([c + QPointF(-5, -8), c + QPointF(-5, 8), c + QPointF(9, 0)]))
    p.end()
    return pm


class CaptureList(QListWidget):
    """Thumbnails of the captures in the save folder, newest first. Drag them out as files."""
    open_requested = Signal(Path)
    insert_requested = Signal(Path)      # place this capture on the open one
    renamed = Signal(Path, Path)
    deleted = Signal(list)
    count_changed = Signal(int)

    def __init__(self, settings) -> None:
        super().__init__()
        self.settings = settings
        self.setViewMode(QListWidget.IconMode)
        self.setIconSize(THUMB)
        self.setMovement(QListWidget.Static)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragOnly)
        self.setFlow(QListWidget.LeftToRight)
        self.setWrapping(False)
        self.setGridSize(QSize(THUMB.width() + 14, THUMB.height() + 14))
        self.setFixedHeight(THUMB.height() + 34)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.ClickFocus)  # see keyPressEvent
        self.apply_style()
        self.itemClicked.connect(self._clicked)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)

        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(lambda _p: self._refresh_timer.start())
        self._refresh_timer = QTimer(self, singleShot=True, interval=300)
        self._refresh_timer.timeout.connect(self.refresh)
        self._thumb_queue: list[QListWidgetItem] = []
        self._thumb_timer = QTimer(self, interval=0)
        self._thumb_timer.timeout.connect(self._load_some_thumbs)
        self._video_queue: list[QListWidgetItem] = []
        self._video_proc: QProcess | None = None
        pm = QPixmap(THUMB)
        pm.fill(Qt.transparent)
        self._placeholder = QIcon(pm)
        self.refresh()

    def apply_style(self) -> None:
        """(Re)apply the stylesheet; stylesheets keep the palette from when they were set,
        so the editor calls this again after a theme change."""
        self.setStyleSheet("")
        self.setStyleSheet(
            "QListWidget{border:none;border-top:1px solid palette(mid);"
            "background:palette(base);outline:0;}"
            # Del means something else here than on the capture, so show where the keys go
            "QListWidget:focus{border-top:1px solid palette(highlight);}"
            "QListWidget::item{border:2px solid transparent;border-radius:4px;padding:2px;}"
            "QListWidget::item:hover{border-color:palette(mid);}"
            "QListWidget::item:selected{border-color:palette(highlight);"
            "background:transparent;}"
            "QListWidget::item:selected:focus{background:palette(highlight);}")

    def folder(self) -> Path:
        f = self.settings.save_dir
        f.mkdir(parents=True, exist_ok=True)
        return f

    def paths(self) -> list[Path]:
        return [Path(self.item(i).data(PATH_ROLE)) for i in range(self.count())]

    def mimeData(self, items):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(i.data(PATH_ROLE)) for i in items])
        if len(items) == 1 and not media.is_video(Path(items[0].data(PATH_ROLE))):
            mime.setImageData(QImage(items[0].data(PATH_ROLE)))
        return mime

    def supportedDragActions(self):
        return Qt.CopyAction

    # ------------------------------------------------------------ data
    def refresh(self) -> None:
        folder = self.folder()
        if str(folder) not in self.watcher.directories():
            for d in self.watcher.directories():
                self.watcher.removePath(d)
            self.watcher.addPath(str(folder))
        files = []
        for p in folder.iterdir():
            if p.suffix.lower() not in (".png",) + media.VIDEO_SUFFIXES:
                continue
            try:
                files.append((p.stat().st_mtime, p))
            except OSError:
                pass      # deleted while we were listing
        files.sort(key=lambda t: t[0], reverse=True)
        files = files[:TRAY_LIMIT]        # older ones stay in the folder (Open folder button)
        existing = {self.item(i).data(PATH_ROLE): self.item(i) for i in range(self.count())}
        wanted = {str(p) for _m, p in files}
        for path, item in list(existing.items()):
            if path not in wanted:
                self.takeItem(self.row(item))
        for row, (mtime, p) in enumerate(files):
            key = str(p)
            item = existing.get(key)
            if item is None:
                item = QListWidgetItem(self._placeholder, "")
                item.setData(PATH_ROLE, key)
                item.setFlags(item.flags() | Qt.ItemIsDragEnabled)
                self.insertItem(row, item)
            elif self.row(item) != row:
                selected = item.isSelected()
                self.takeItem(self.row(item))
                self.insertItem(row, item)
                item.setSelected(selected)
            if item.data(MTIME_ROLE) != mtime:
                item.setData(MTIME_ROLE, mtime)
                when = datetime.fromtimestamp(mtime).strftime("%d.%m.%Y %H:%M")
                item.setToolTip(f"{p.name}\n{when}")
                self._thumb_queue.append(item)
        if self._thumb_queue:
            self._thumb_timer.start()
        self.count_changed.emit(len(files))

    def _load_some_thumbs(self) -> None:
        for _ in range(6):
            if not self._thumb_queue:
                self._thumb_timer.stop()
                return
            item = self._thumb_queue.pop(0)
            if self.row(item) < 0:
                continue
            path = Path(item.data(PATH_ROLE))
            if media.is_video(path):
                self._video_thumb(item)
                continue
            reader = QImageReader(str(path))
            size = reader.size()
            if size.isValid():
                size.scale(THUMB, Qt.KeepAspectRatio)
                reader.setScaledSize(size)
            img = reader.read()
            if not img.isNull():
                item.setIcon(QIcon(QPixmap.fromImage(img)))

    # video poster frames come from ffmpeg, one at a time in the background
    def _video_thumb(self, item: QListWidgetItem) -> None:
        path = Path(item.data(PATH_ROLE))
        try:
            cached = media.thumb_path(path)
        except OSError:
            return
        if cached.exists():
            item.setIcon(QIcon(_video_badge(QImage(str(cached)), THUMB)))
            return
        item.setIcon(QIcon(_video_badge(None, THUMB)))
        self._video_queue.append(item)
        self._next_video_thumb()

    def _next_video_thumb(self) -> None:
        if self._video_proc is not None or not self._video_queue:
            return
        ffmpeg = media.find_ffmpeg(self.settings.ffmpeg_path)
        if not ffmpeg:
            self._video_queue.clear()
            return
        item = self._video_queue.pop(0)
        if self.row(item) < 0:
            self._next_video_thumb()
            return
        path = Path(item.data(PATH_ROLE))
        try:
            out = media.thumb_path(path)
        except OSError:
            self._next_video_thumb()
            return
        proc = QProcess(self)
        args = media.thumb_args(ffmpeg, path, out)
        proc.finished.connect(lambda *_a: self._video_thumb_done(item, out))
        self._video_proc = proc
        proc.start(args[0], args[1:])

    def _video_thumb_done(self, item: QListWidgetItem, out: Path) -> None:
        try:
            self._video_proc.deleteLater()
            self._video_proc = None
            if self.row(item) >= 0 and out.exists():
                item.setIcon(QIcon(_video_badge(QImage(str(out)), THUMB)))
        except RuntimeError:
            return        # the tray closed while ffmpeg was still running
        self._next_video_thumb()

    def select_path(self, path: Path | None) -> None:
        self.clearSelection()
        key = str(path) if path is not None else None
        for i in range(self.count()):
            item = self.item(i)
            if item.data(PATH_ROLE) == key:
                item.setSelected(True)
                self.setCurrentItem(item)
                self.scrollToItem(item)
                return

    # ------------------------------------------------------------ actions
    def keyPressEvent(self, e) -> None:
        """With the focus here, Del and Ctrl+arrows act on the captures. Other keys (tools,
        nudging) pass on up to the editor, which hands them to the open capture."""
        mods = e.modifiers() & ~Qt.KeypadModifier
        delete = e.key() == Qt.Key_Delete or (media.IS_MAC and e.key() == Qt.Key_Backspace)
        if delete and not mods:
            if not e.isAutoRepeat():             # holding Del shouldn't empty the folder
                self._delete(self._selected_paths())
        elif e.key() in (Qt.Key_Left, Qt.Key_Right) and mods == Qt.ControlModifier:
            self._flip(1 if e.key() == Qt.Key_Right else -1)
        else:
            e.ignore()

    def _flip(self, step: int) -> None:
        row = self.currentRow() + step
        if 0 <= row < self.count():
            self.open_requested.emit(Path(self.item(row).data(PATH_ROLE)))

    def _clicked(self, item: QListWidgetItem) -> None:
        if not QApplication.keyboardModifiers() & (Qt.ControlModifier | Qt.ShiftModifier):
            self.open_requested.emit(Path(item.data(PATH_ROLE)))

    def _selected_paths(self) -> list[Path]:
        return [Path(i.data(PATH_ROLE)) for i in self.selectedItems()]

    def _context_menu(self, pos) -> None:
        item = self.itemAt(pos)
        if item is None:
            return
        if not item.isSelected():
            self.clearSelection()
            item.setSelected(True)
        paths = self._selected_paths()
        menu = QMenu(self)
        if len(paths) == 1:
            p = paths[0]
            menu.addAction("Open", lambda: self.open_requested.emit(p))
            if media.is_video(p):
                menu.addAction(icons.icon("copy"), "Copy file", lambda: copy_file_to_clipboard(p))
            else:
                menu.addAction("Insert into current image", lambda: self.insert_requested.emit(p))
                menu.addAction(icons.icon("copy"), "Copy image",
                               lambda: QApplication.clipboard().setImage(QImage(str(p))))
            menu.addAction("Copy file path", lambda: QApplication.clipboard().setText(str(p)))
            menu.addAction("Show in folder", lambda: show_in_folder(p))
            menu.addAction("Rename…", lambda: self._rename(p))
            menu.addSeparator()
        menu.addAction(icons.icon("trash"), f"Move to {TRASH}", lambda: self._delete(paths))
        menu.exec(self.viewport().mapToGlobal(pos))

    def _rename(self, path: Path) -> None:
        name, ok = QInputDialog.getText(self, "Rename", "New name:", text=path.stem)
        if ok and name.strip():
            target = path.with_name(name.strip() + path.suffix)
            if target.exists():
                QMessageBox.warning(self, "Rename", f"{target.name} already exists.")
                return
            self.renamed.emit(path, target)      # lets the editor release the file first
            try:
                path.rename(target)
            except OSError as err:
                QMessageBox.warning(self, "Rename", f"Could not rename {path.name}:\n{err}")
                self.renamed.emit(target, path)
                return
            if media.is_video(path):
                inputs.rename(path, target)
            self.refresh()

    def _delete(self, paths: list[Path]) -> None:
        self.deleted.emit(paths)                 # lets the editor release the file first
        failed = []
        for p in paths:
            if not media.is_video(p):
                document.forget_file(p)
            if not QFile.moveToTrash(str(p)):
                failed.append(p.name)
            elif media.is_video(p):
                inputs.trash(p)
        self.refresh()
        if failed:
            QMessageBox.warning(self, "ClipShot", f"Could not move to the {TRASH}:\n"
                                + "\n".join(failed))
