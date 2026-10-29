from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QHBoxLayout, QKeySequenceEdit, QLabel, QLineEdit,
                               QPushButton, QWidget)

from . import media, theme


def _row(*widgets) -> QWidget:
    w = QWidget()
    row = QHBoxLayout(w)
    row.setContentsMargins(0, 0, 0, 0)
    for x in widgets:
        row.addWidget(x)
    return w


class SettingsDialog(QDialog):
    def __init__(self, settings, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("ScreenSnap settings")
        self.setMinimumWidth(560)
        form = QFormLayout(self)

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
        self.pattern.setToolTip("strftime pattern, e.g. Snap_%Y-%m-%d_%H-%M-%S")
        form.addRow("File name pattern", self.pattern)

        self.hk_capture = QKeySequenceEdit(QKeySequence(settings.hotkey_capture))
        self.hk_scroll = QKeySequenceEdit(QKeySequence(settings.hotkey_scroll))
        self.hk_video = QKeySequenceEdit(QKeySequence(settings.hotkey_video))
        for e in (self.hk_capture, self.hk_scroll, self.hk_video):
            e.setMaximumSequenceLength(1)
            e.setClearButtonEnabled(True)
        form.addRow("Capture hotkey", self.hk_capture)
        form.addRow("Scrolling capture hotkey", self.hk_scroll)
        form.addRow("Record video hotkey", self.hk_video)
        hint = QLabel("Press the video hotkey again to stop a recording. To use Print Screen on "
                      "Windows 11, turn off <i>Settings › Accessibility › Keyboard › Use the "
                      "Print screen key to open screen capture</i>.")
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
        self.startup = QCheckBox("Start ScreenSnap when I sign in")
        self.startup.setChecked(settings.start_with_os)
        for cb in (self.clip, self.editor, self.autosave, self.autoscroll, self.startup):
            form.addRow("", cb)

        # --- video
        self.ffmpeg = QLineEdit(settings.ffmpeg_path)
        self.ffmpeg.setPlaceholderText("Found automatically")
        pick = QPushButton("Browse…")
        pick.clicked.connect(self._browse_ffmpeg)
        form.addRow("ffmpeg", _row(self.ffmpeg, pick))
        self.ffmpeg_status = QLabel()
        self.ffmpeg_status.setWordWrap(True)
        self.ffmpeg_status.setStyleSheet("color:gray;")
        form.addRow("", self.ffmpeg_status)
        self.mic = QComboBox()
        form.addRow("Microphone", self.mic)
        self.ffmpeg.editingFinished.connect(self._refresh_video)
        self._refresh_video()

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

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

    def _refresh_video(self) -> None:
        exe = media.find_ffmpeg(self.ffmpeg.text().strip())
        self.ffmpeg_status.setToolTip(exe or "")
        if exe:
            self.ffmpeg_status.setText("Found – video recording and export are ready "
                                       "(hover to see where)")
        else:
            self.ffmpeg_status.setText("ffmpeg not found – video recording is off. "
                                       + ("Install it with: winget install Gyan.FFmpeg"
                                          if media.IS_WIN else "Install the ffmpeg package."))
        current = self.mic.currentData() if self.mic.count() else self.settings.mic_device
        self.mic.clear()
        mics = media.list_microphones(exe)
        self.mic.addItem("First microphone found" if mics else "No microphone found", "")
        for m in mics:
            self.mic.addItem(m, m)
        self.mic.setCurrentIndex(max(0, self.mic.findData(current)))
        self.mic.setToolTip("Turn recording sound on or off with the Microphone box on the "
                            "recording bar")

    def accept(self) -> None:
        s = self.settings
        s.theme = self.theme.currentData()
        s.save_dir = Path(self.folder.text().strip() or str(s.save_dir))
        s.filename_pattern = self.pattern.text().strip() or "Snap_%Y-%m-%d_%H-%M-%S"
        s.hotkey_capture = self.hk_capture.keySequence().toString()
        s.hotkey_scroll = self.hk_scroll.keySequence().toString()
        s.hotkey_video = self.hk_video.keySequence().toString()
        s.copy_to_clipboard = self.clip.isChecked()
        s.open_editor = self.editor.isChecked()
        s.autosave_edits = self.autosave.isChecked()
        s.auto_scroll = self.autoscroll.isChecked()
        s.ffmpeg_path = self.ffmpeg.text().strip()
        s.mic_device = self.mic.currentData() or ""
        if self.startup.isChecked() != s.start_with_os:
            s.start_with_os = self.startup.isChecked()
        super().accept()
