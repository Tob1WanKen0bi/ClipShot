from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QHBoxLayout, QKeySequenceEdit, QLabel, QLineEdit,
                               QPushButton, QWidget)

from . import ffmpeg_setup, media, theme, updates, wintab
from .settings import DEFAULT_PATTERN, RECORD_FPS


def _row(*widgets) -> QWidget:
    w = QWidget()
    row = QHBoxLayout(w)
    row.setContentsMargins(0, 0, 0, 0)
    for x in widgets:
        row.addWidget(x)
    return w


class SettingsDialog(QDialog):
    update_found = Signal(dict)      # Check now found a newer release: the app offers it

    def __init__(self, settings, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self._checker = None
        self.setWindowTitle("ClipShot settings")
        self.setMinimumWidth(560)
        form = QFormLayout(self)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)

        self.theme = QComboBox()
        for key, label in theme.THEMES.items():
            self.theme.addItem(label, key)
        self.theme.setCurrentIndex(max(0, self.theme.findData(settings.theme)))
        form.addRow("Theme", self.theme)

        self.folder = QLineEdit(str(settings.save_dir))
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        form.addRow("Save captures to", _row(self.folder, browse))

        self.pattern = QLineEdit(settings.filename_pattern)
        self.pattern.setToolTip(f"strftime pattern, e.g. {DEFAULT_PATTERN}")
        form.addRow("File name pattern", self.pattern)

        self.hk_capture = QKeySequenceEdit(QKeySequence(settings.hotkey_capture))
        self.hk_scroll = QKeySequenceEdit(QKeySequence(settings.hotkey_scroll))
        self.hk_video = QKeySequenceEdit(QKeySequence(settings.hotkey_video))
        self.hk_previous = QKeySequenceEdit(QKeySequence(settings.hotkey_previous))
        for e in (self.hk_capture, self.hk_scroll, self.hk_video, self.hk_previous):
            e.setMaximumSequenceLength(1)
            e.setClearButtonEnabled(True)
        form.addRow("Capture hotkey", self.hk_capture)
        self.hk_previous.setToolTip("Captures exactly the same area as the last screenshot")
        form.addRow("Previous area hotkey", self.hk_previous)
        self.delay = QComboBox()
        for n in range(6):
            self.delay.addItem("No delay" if n == 0 else f"{n} seconds", n)
        self.delay.setCurrentIndex(settings.capture_delay)
        self.delay.setToolTip("Wait before a screenshot, e.g. to open a menu first")
        form.addRow("Screenshot delay", self.delay)
        form.addRow("Scrolling capture hotkey", self.hk_scroll)
        form.addRow("Record video hotkey", self.hk_video)
        hint = QLabel("Press the video hotkey again to stop a recording. To use Print Screen on "
                      "Windows 11, turn off <i>Settings › Accessibility › Keyboard › Use the "
                      "Print screen key to open screen capture</i>.")
        if media.IS_MAC:
            hint.setText("Press the video hotkey again to stop a recording. ⌘⇧3, 4 and 5 are macOS's "
                         "own; to use them here, turn them off in <i>System Settings › Keyboard › "
                         "Keyboard Shortcuts › Screenshots</i>.")
        elif not media.IS_WIN:
            # no global hotkey API on Linux: the desktop runs the menu entry's actions instead
            for e in (self.hk_capture, self.hk_previous, self.hk_scroll, self.hk_video):
                form.setRowVisible(e, False)
            where = ("<i>System Settings › Shortcuts › Shortcuts</i>, choose <i>Add "
                     "Application…</i>" if os.environ.get("KDE_SESSION_VERSION") == "5" else
                     "<i>System Settings › Keyboard › Shortcuts</i>, choose <i>Add New › "
                     "Application</i>")
            hint.setText(f"Keyboard shortcuts: in KDE, open {where}, pick ClipShot and "
                         "give its actions (Capture, Capture previous area, Scrolling capture, "
                         "Record video) the keys you like. Press the video shortcut again to stop "
                         "a recording.")
        hint.setWordWrap(True)
        hint.setMinimumWidth(380)     # QFormLayout otherwise reserves height for a narrow wrap
        hint.setStyleSheet("color:gray;")
        form.addRow("", hint)

        self.clip = QCheckBox("Copy every capture to the clipboard")
        self.clip.setChecked(settings.copy_to_clipboard)
        self.editor = QCheckBox("Open the editor after capturing")
        self.editor.setChecked(settings.open_editor)
        self.autosave = QCheckBox("Save edits automatically when switching or closing")
        self.autosave.setChecked(settings.autosave_edits)
        self.autoscroll = QCheckBox("Scroll automatically during scrolling capture")
        self.autoscroll.setChecked(settings.auto_scroll)
        self.minimized = QCheckBox(f"Start minimised to the {'menu bar' if media.IS_MAC else 'tray'}")
        self.minimized.setChecked(settings.start_minimized)
        self.minimized.setToolTip("Turn off to open the editor every time you start ClipShot")
        self.startup = QCheckBox("Start ClipShot when I sign in")
        self.startup.setChecked(settings.start_with_os)
        for cb in (self.clip, self.editor, self.autosave, self.autoscroll, self.minimized,
                   self.startup):
            form.addRow("", cb)
        self.updates = self.check_now = self.update_status = None
        if updates.RELEASES and updates.how():
            self.updates = QCheckBox("Check for updates when ClipShot starts")
            self.updates.setChecked(settings.check_updates)
            self.check_now = QPushButton("Check now")
            self.check_now.setToolTip("Ask GitHub now whether there is a newer ClipShot")
            self.check_now.setAutoDefault(False)
            self.check_now.clicked.connect(self._check_now)
            self.update_status = QLabel(f"This is ClipShot {updates.__version__}.")
            self.update_status.setWordWrap(True)
            self.update_status.setStyleSheet("color:gray;")
            form.addRow("", self.updates)
            row = QWidget()
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.addWidget(self.update_status, 1)
            lay.addWidget(self.check_now)
            form.addRow("", row)

        # --- pen tablet (Windows reads tablets either through Windows Ink or the driver)
        self.tablet = None
        if media.IS_WIN:
            self.tablet = QComboBox()
            self.tablet.addItem("Wintab (default)", "wintab")
            self.tablet.addItem("Windows Ink", "ink")
            self.tablet.setCurrentIndex(max(0, self.tablet.findData(settings.tablet_input)))
            form.addRow("Pen tablet", self.tablet)
            self.tablet_note = QLabel()
            self.tablet_note.setWordWrap(True)
            self.tablet_note.setMinimumWidth(380)
            self.tablet_note.setStyleSheet("color:gray;")
            form.addRow("", self.tablet_note)
            self.tablet.currentIndexChanged.connect(self._refresh_tablet)
            self._refresh_tablet()

        # --- video
        self.ffmpeg = QLineEdit(settings.ffmpeg_path)
        self.ffmpeg.setPlaceholderText("Found automatically")
        pick = QPushButton("Browse…")
        pick.clicked.connect(self._browse_ffmpeg)
        form.addRow("ffmpeg", _row(self.ffmpeg, pick))
        self.ffmpeg_status = QLabel()
        self.ffmpeg_status.setWordWrap(True)
        self.ffmpeg_status.setStyleSheet("color:gray;")
        self.get_ffmpeg = QPushButton("Download ffmpeg…")
        self.get_ffmpeg.setToolTip(f"Downloads ffmpeg from {ffmpeg_setup.SOURCE} "
                                   f"({ffmpeg_setup.SIZE_HINT}) into ClipShot's own folder")
        self.get_ffmpeg.clicked.connect(self._download_ffmpeg)
        form.addRow("", _row(self.ffmpeg_status, self.get_ffmpeg))
        self.mic = QComboBox()
        form.addRow("Microphone", self.mic)
        self.fps = QComboBox()
        for n in RECORD_FPS:
            self.fps.addItem(f"{n} frames per second" + (" (default)" if n == RECORD_FPS[0] else ""), n)
        self.fps.setCurrentIndex(max(0, self.fps.findData(getattr(settings, "record_fps", RECORD_FPS[0]))))
        self.fps.setToolTip("Fewer frames a second are lighter on the computer: try 25 or 24 if a "
                            "recording stutters")
        form.addRow("Recording frame rate", self.fps)
        self.ffmpeg.editingFinished.connect(self._refresh_video)
        self._refresh_video()

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if media.IS_MAC:
            # the window's height was worked out before the fields had grown, which leaves too
            # little for the notes that wrap
            self.layout().activate()
            for note in self.findChildren(QLabel):
                if note.wordWrap():
                    note.setMinimumHeight(note.heightForWidth(note.width()))
            self.resize(self.width(), max(self.height(), self.layout().totalMinimumSize().height()))

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Save captures to", self.folder.text())
        if d:
            self.folder.setText(d)

    def _browse_ffmpeg(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Find ffmpeg", self.ffmpeg.text(),
                                           "ffmpeg (ffmpeg.exe ffmpeg);;All files (*)")
        if f:
            self.ffmpeg.setText(f)
            self._refresh_video()

    def _refresh_tablet(self) -> None:
        if self.tablet.currentData() != "wintab":
            self.tablet_note.setText("Choose Wintab if pen pressure is missing because Windows "
                                     "Ink is turned off in the tablet driver.")
            return
        name = wintab.device_name()
        self.tablet_note.setText(
            f"Wintab driver found: {name}. Pressure works with Windows Ink on or off."
            if name else "No Wintab driver found, so pressure comes through Windows Ink. "
            "Wintab comes with the tablet's driver (e.g. Wacom).")

    def _download_ffmpeg(self) -> None:
        ffmpeg_setup.install(self)
        self._refresh_video()

    def _refresh_video(self) -> None:
        exe = media.find_ffmpeg(self.ffmpeg.text().strip())
        self.ffmpeg_status.setToolTip(exe or "")
        if exe and exe == media.managed_ffmpeg():
            self.ffmpeg_status.setText("Downloaded by ClipShot – video recording and export "
                                       "are ready")
        elif exe:
            self.ffmpeg_status.setText("Found – video recording and export are ready "
                                       "(hover to see where)")
        elif ffmpeg_setup.can_download():
            self.ffmpeg_status.setText("Not installed yet. ClipShot offers to download it "
                                       "the first time you record or export a video.")
        else:
            self.ffmpeg_status.setText("ffmpeg not found – video recording is off. On Rocky "
                                       "Linux 9 it comes from RPM Fusion; install-linux.sh shows "
                                       "the commands.")
        self.get_ffmpeg.setVisible(exe is None and ffmpeg_setup.can_download())
        current = self.mic.currentData() if self.mic.count() else self.settings.mic_device
        self.mic.clear()
        mics = media.list_microphones(exe)
        self.mic.addItem("First microphone found" if mics else "No microphone found", "")
        for m in mics:
            self.mic.addItem(m, m)
        self.mic.setCurrentIndex(max(0, self.mic.findData(current)))
        self.mic.setToolTip("Turn recording sound on or off with the Microphone box on the "
                            "recording bar")

    def _check_now(self) -> None:
        self.check_now.setEnabled(False)
        self.update_status.setText("Asking GitHub for the newest version …")
        self._checker = updates.Checker(self)
        self._checker.found.connect(self._update_found)
        self._checker.nothing.connect(self._no_update)
        self._checker.start()

    def _update_found(self, release: dict) -> None:
        self.check_now.setEnabled(True)
        version = str(release.get("tag_name", "")).lstrip("vV")
        self.update_status.setText(f"ClipShot {version} is available. You have {updates.__version__}.")
        self.update_found.emit(release)      # asked for: shown even if it was skipped before

    def _no_update(self, problem: str) -> None:
        self.check_now.setEnabled(True)
        self.update_status.setText(problem or f"ClipShot {updates.__version__} is the newest "
                                               "version.")

    def accept(self) -> None:
        s = self.settings
        s.theme = self.theme.currentData()
        s.save_dir = Path(self.folder.text().strip() or str(s.save_dir))
        s.filename_pattern = self.pattern.text().strip() or DEFAULT_PATTERN
        if media.IS_WIN or media.IS_MAC:
            s.hotkey_capture = self.hk_capture.keySequence().toString()
            s.hotkey_previous = self.hk_previous.keySequence().toString()
            s.hotkey_scroll = self.hk_scroll.keySequence().toString()
            s.hotkey_video = self.hk_video.keySequence().toString()
        s.capture_delay = self.delay.currentData()
        s.copy_to_clipboard = self.clip.isChecked()
        s.open_editor = self.editor.isChecked()
        s.autosave_edits = self.autosave.isChecked()
        s.auto_scroll = self.autoscroll.isChecked()
        s.start_minimized = self.minimized.isChecked()
        s.ffmpeg_path = self.ffmpeg.text().strip()
        s.mic_device = self.mic.currentData() or ""
        s.record_fps = self.fps.currentData()
        if self.startup.isChecked() != s.start_with_os:
            s.start_with_os = self.startup.isChecked()
        if self.updates is not None:
            s.check_updates = self.updates.isChecked()
        if self.tablet is not None:
            s.tablet_input = self.tablet.currentData()      # applied right away by the app
        super().accept()
