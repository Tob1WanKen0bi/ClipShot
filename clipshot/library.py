"""The editor's recent-captures tray: every PNG, recording and GIF in the save folder."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (QFile, QFileInfo, QFileSystemWatcher, QItemSelectionModel, QMimeData,
                            QPointF, QProcess, QSize, QStandardPaths, Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import (QColor, QDesktopServices, QIcon, QImage, QImageReader, QPainter,
                           QPixmap, QPolygonF)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QInputDialog, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox)

from . import document, icons, inputs, media, shortcuts
from .settings import DEFAULT_PATTERN, OLD_DEFAULT_PATTERN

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


def _created(path: Path, st: os.stat_result, patterns: set[str]) -> float:
    born = QFileInfo(str(path)).birthTime()      # Linux has one too, on most file systems
    made = born.toMSecsSinceEpoch() / 1000 if born.isValid() else st.st_mtime
    # a capture edited before ClipShot first saw it got a new creation date by being saved;
    # its name, as Settings made it, still says when it was taken ("_2": the second that second)
    for pattern in patterns:
        if "%S" not in pattern:
            continue                             # too rough to place it among the others
        for stem in (path.stem, re.sub(r"_\d+$", "", path.stem)):
            try:
                named = datetime.strptime(stem, pattern).timestamp()
            except ValueError:
                continue
            return named if named < made - 2 else made
    return made


class _Arrangement:
    """When each capture in a folder was made, and the order dragged into, if any. Kept in
    ClipShot's own data, not read from the files each time: saving an edit replaces the file,
    which gives it a new creation date (always on Linux, sometimes on Windows)."""

    def __init__(self) -> None:
        base = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
        self.file = Path(base) / "captures.json"
        try:
            self.data = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def of(self, folder: Path) -> dict:
        """{"made": {name: time}, "order": [names, first to last]}"""
        entry = self.data.setdefault(str(folder), {})
        entry.setdefault("made", {})
        entry.setdefault("order", [])
        return entry

    def save(self) -> None:
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data), encoding="utf-8")
            os.replace(tmp, self.file)
        except OSError:
            pass          # the strip still works; it just forgets after a restart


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
    """Thumbnails of the captures in the save folder, newest first by when they were made, or in
    an order of your own: drag them around in the strip. Drag them out as files."""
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
        self.setDragDropMode(QAbstractItemView.DragDrop)    # drops from the strip itself only
        self.viewport().setAcceptDrops(True)    # drags arrive there; the view alone ignores them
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
        self._arrangement = _Arrangement()
        self.before_drag = None      # called with the paths about to be dragged, before they are read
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

    def startDrag(self, actions) -> None:
        if self.before_drag is not None:
            self.before_drag([Path(i.data(PATH_ROLE)) for i in self.selectedItems()])
        super().startDrag(actions)

    def supportedDragActions(self):
        return Qt.CopyAction

    # ------------------------------------------------------------ data
    def refresh(self) -> None:
        folder = self.folder()
        if str(folder) not in self.watcher.directories():
            for d in self.watcher.directories():
                self.watcher.removePath(d)
            self.watcher.addPath(str(folder))
        arranged = self._arrangement.of(folder)
        made, known = arranged["made"], dict(arranged["made"])
        patterns = {DEFAULT_PATTERN, OLD_DEFAULT_PATTERN,
                    getattr(self.settings, "filename_pattern", DEFAULT_PATTERN)}
        files = []
        for p in folder.iterdir():
            if p.suffix.lower() not in (".png",) + media.VIDEO_SUFFIXES:
                continue
            try:
                st = p.stat()
            except OSError:
                continue      # deleted while we were listing
            if p.name not in made:
                made[p.name] = _created(p, st, patterns)
            files.append((st.st_mtime, p))
        for name in set(made) - {p.name for _m, p in files}:
            del made[name]
        # made in the same millisecond (a burst of captures): the one changed last is newer
        files.sort(key=lambda t: (made[t[1].name], t[0], t[1].name), reverse=True)
        files = files[:TRAY_LIMIT]        # older ones stay in the folder (Open folder button)
        # captures dragged into place keep it; any others come first, newest first
        placed = {name: i for i, name in enumerate(arranged["order"])}
        files.sort(key=lambda t: (t[1].name in placed, placed.get(t[1].name, 0)))
        arranged["order"] = [p.name for _m, p in files if p.name in placed]
        if made != known:
            self._arrangement.save()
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
                self._thumb_queue.append(item)
            when = datetime.fromtimestamp(made[p.name]).strftime("%d.%m.%Y %H:%M")
            item.setToolTip(f"{p.name}\n{when}")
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

    # ------------------------------------------------------------ your own order
    def dragEnterEvent(self, e) -> None:
        if e.source() is self:
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e) -> None:
        self.dragEnterEvent(e)

    def dropEvent(self, e) -> None:
        if e.source() is not self:
            e.ignore()
            return
        pos = e.position().toPoint()
        target = self.itemAt(pos)
        row = self.count() if target is None else self.row(target)
        if target is not None and pos.x() > self.visualItemRect(target).center().x():
            row += 1                       # dropped on the right half: after it
        self.move_selected(row)
        # a copy as far as the drag knows, so it doesn't remove the captures it moved
        e.setDropAction(Qt.CopyAction)
        e.accept()

    def move_selected(self, row: int) -> None:
        """Put the selected captures before the one now at row (count(): at the end), and
        remember the order."""
        moving = [self.item(i) for i in range(self.count()) if self.item(i).isSelected()]
        if not moving:
            return
        row -= sum(1 for i in range(row) if self.item(i).isSelected())
        current = self.currentItem()
        for item in moving:
            self.takeItem(self.row(item))
        for offset, item in enumerate(moving):
            self.insertItem(row + offset, item)
            item.setSelected(True)
        if current is not None and self.row(current) >= 0:
            self.setCurrentItem(current, QItemSelectionModel.NoUpdate)
        self._arrangement.of(self.folder())["order"] = [p.name for p in self.paths()]
        self._arrangement.save()

    def sort_by_date(self) -> None:
        self._arrangement.of(self.folder())["order"] = []
        self._arrangement.save()
        self.refresh()

    def has_own_order(self) -> bool:
        return bool(self._arrangement.of(self.folder())["order"])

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
        """With the focus here, Del and the newer/older keys act on the captures. Other keys (tools,
        nudging) pass on up to the editor, which hands them to the open capture."""
        mods = e.modifiers() & ~Qt.KeypadModifier
        delete = e.key() == Qt.Key_Delete or (media.IS_MAC and e.key() == Qt.Key_Backspace)
        if delete and not mods:
            if not e.isAutoRepeat():             # holding Del shouldn't empty the folder
                self._delete(self._selected_paths())
            return
        names, keys = shortcuts.pressed(e), shortcuts.active(self.settings)
        for name, step in (("newer", -1), ("older", 1)):
            if any(k in names for k in keys[name]):
                self._flip(step)
                return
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
        if self.has_own_order():
            menu.addSeparator()
            menu.addAction("Sort by date again", self.sort_by_date)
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
            arranged = self._arrangement.of(path.parent)     # same date and place as before
            if path.name in arranged["made"]:
                arranged["made"][target.name] = arranged["made"].pop(path.name)
            arranged["order"] = [target.name if n == path.name else n for n in arranged["order"]]
            self._arrangement.save()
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
