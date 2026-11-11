"""One-time move from the app's old name, ScreenSnap: settings, the data folder (editable
annotations, video thumbnails, the downloaded ffmpeg), the captures folder and autostart."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths

from .settings import RUN_KEY, Settings, _default_save_dir

OLD = "ScreenSnap"


def from_screensnap() -> None:
    """Call once QApplication has ClipShot's names and before anything reads the settings."""
    new = QSettings("ClipShot", "ClipShot")
    if new.allKeys():
        return                                    # already set up, or moved before
    old = QSettings(OLD, OLD)
    keys = old.allKeys()
    data = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
    old_data = data.parent.parent / OLD / OLD     # <base>/<organisation>/<application>
    autostart = _drop_old_autostart()
    if not keys and not old_data.is_dir() and not autostart:
        return                                    # a new user: nothing to bring along

    for k in keys:
        new.setValue(k, old.value(k))
    captures = _old_captures_dir()
    if "save_dir" not in keys and captures.is_dir():
        new.setValue("save_dir", str(captures))   # keep the captures where they are
    if old_data.is_dir() and not data.exists():
        data.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(old_data), str(data))
        except OSError:                           # e.g. a file still open: copy instead
            shutil.copytree(old_data, data, dirs_exist_ok=True)
        try:
            old_data.parent.rmdir()               # the empty ScreenSnap folder above it
        except OSError:
            pass
    ffmpeg = new.value("ffmpeg_path", "")
    if ffmpeg and Path(ffmpeg).is_relative_to(old_data):
        new.setValue("ffmpeg_path", str(data / Path(ffmpeg).relative_to(old_data)))
    new.setValue("renamed_from", OLD)
    new.sync()
    if autostart:
        _enable_autostart()


def captures_folder_to_clipshot() -> None:
    """Once, for anyone coming from ScreenSnap: Pictures/ScreenSnap becomes Pictures/ClipShot.
    A folder chosen in Settings stays as it is. Annotations find their captures by content and
    recordings have their notes beside them, so neither notices the move. If something holds a
    file open, the next start tries again."""
    new = QSettings("ClipShot", "ClipShot")
    if new.value("renamed_from") != OLD or new.value("captures_renamed", False, type=bool):
        return
    settings = Settings()
    if settings.save_dir == _old_captures_dir():
        try:
            _move_captures(_old_captures_dir(), _default_save_dir())
        except OSError:
            return
        settings.save_dir = _default_save_dir()
    new.setValue("captures_renamed", True)
    new.sync()


def _move_captures(old: Path, new: Path) -> None:
    if not old.is_dir():
        return
    if not new.exists():
        old.rename(new)
        return
    for f in old.iterdir():            # ClipShot's folder is there already: move in, overwrite nothing
        if not (new / f.name).exists():
            f.rename(new / f.name)
    if not any(old.iterdir()):
        old.rmdir()


def _old_captures_dir() -> Path:
    return _default_save_dir().with_name(OLD)


def _drop_old_autostart() -> bool:
    """Remove ScreenSnap's start-at-sign-in entry; True if there was one."""
    if sys.platform == "win32":
        run = QSettings(RUN_KEY, QSettings.NativeFormat)
        if not run.contains(OLD):
            return False
        run.remove(OLD)
        run.sync()
        return True
    f = Path.home() / ".config" / "autostart" / "screensnap.desktop"
    if not f.exists():
        return False
    f.unlink()
    return True


def refresh_autostart() -> None:
    """An entry that still names where ClipShot was before it was moved or copied, or (on Linux)
    from before it went through run.sh. Running from source on Windows leaves the entry alone."""
    if sys.platform == "darwin" or (sys.platform == "win32" and not getattr(sys, "frozen", False)):
        return
    if Settings().start_with_os:
        _enable_autostart()


def _enable_autostart() -> None:
    Settings().start_with_os = True              # ClipShot's own entry, with today's path


def tick_folder_out_of_the_way(server_name: str) -> None:
    """Builds of 11 November 2026 kept the recording bar's tick pictures in a temp folder
    named like the socket that keeps ClipShot to one copy on macOS and Linux. With the folder
    there, the socket couldn't be made, and every start opened another ClipShot. Removed only
    if it holds nothing but those pictures."""
    if sys.platform == "win32":                      # a named pipe there, not a file
        return
    from PySide6.QtCore import QDir
    folder = Path(QDir.tempPath()) / server_name
    try:
        if folder.is_dir() and not folder.is_symlink() and                 all(p.name in ("check.png", "check@2x.png") for p in folder.iterdir()):
            shutil.rmtree(folder)
    except OSError:
        pass
