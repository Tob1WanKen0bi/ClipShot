"""Application core: tray icon, global hotkeys, single instance, capture workflow."""
from __future__ import annotations

import argparse
import getpass
import os
import sys
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QImage
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QDialog, QMenu, QMenuBar, QMessageBox,
                               QSystemTrayIcon)

from . import (about, document, ffmpeg_setup, icons, media, migrate, platform_mac, platform_win,
               platform_x11, theme, updates)
from .capture import CaptureSession, Countdown, ScreenshotPermission, capture_area, is_wayland
from .editor import EditorWindow
from .recorder import RecordSession
from .scrolling import ScrollCapture
from .settings import Settings
from .settings_dialog import SettingsDialog

OLD_SERVER_NAME = f"clipshot-{getpass.getuser()}"


def _server_name() -> str:
    """The socket (a named pipe on Windows) that keeps ClipShot to one copy. On Linux it goes
    in the user's own runtime folder, which only they can open: in the /tmp everyone shares,
    another user could take the name first and receive what a second start sends."""
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if sys.platform.startswith("linux") and runtime and os.path.isdir(runtime) \
            and os.access(runtime, os.W_OK):
        return os.path.join(runtime, "clipshot")
    return OLD_SERVER_NAME


SERVER_NAME = _server_name()


def relaunch_environment() -> dict[str, str]:
    """The environment for the copy started after an update. A one-file build passes its own
    PyInstaller variables on, and a new ClipShot.exe at the same path would take itself for a
    part of the old one: it would look for its Python in the old copy's temporary folder, which
    holds another version or is already gone ("Failed to load Python DLL")."""
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("_PYI_", "_MEIPASS"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def relaunch(program: str, args: list[str]) -> bool:
    proc = QProcess()
    proc.setProgram(program)
    proc.setArguments(args)
    env = QProcessEnvironment()
    for key, value in relaunch_environment().items():
        env.insert(key, value)
    proc.setProcessEnvironment(env)
    return bool(proc.startDetached())


HOTKEY_CAPTURE, HOTKEY_SCROLL, HOTKEY_VIDEO, HOTKEY_PREVIOUS = 1, 2, 3, 4


class ClipShot(QObject):
    hotkey_pressed = Signal(int)

    def __init__(self, qapp: QApplication) -> None:
        super().__init__()
        self.qapp = qapp
        self.settings = Settings()
        theme.apply(self.settings.theme)
        self.editor: EditorWindow | None = None
        self._session = None
        self._scroller = None
        self._recorder: RecordSession | None = None
        self._countdown: Countdown | None = None
        self._hotkeys = None
        self._editor_hidden = False
        self._editor_place = None     # X11: (workspace, really minimised) of the hidden editor
        self._update_checker = None

        self._build_tray()
        if platform_mac.IS_MAC:
            self._starting = True
            QTimer.singleShot(2000, lambda: setattr(self, "_starting", False))
            qapp.applicationStateChanged.connect(self._on_app_state)
            QTimer(self, interval=1000, timeout=platform_mac.keep_watch).start()
        self.hotkey_pressed.connect(self._on_hotkey)
        self.register_hotkeys()

        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)   # this user's programs only
        QLocalServer.removeServer(SERVER_NAME)
        self.server.listen(SERVER_NAME)
        self.server.newConnection.connect(self._on_ipc)

    # ------------------------------------------------------------ tray
    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(icons.app_icon(), self)
        self.tray.setToolTip("ClipShot")
        menu = QMenu()
        self._act_capture = QAction(icons.icon("capture"), "Capture", self)
        self._act_capture.triggered.connect(lambda: self.start_capture("image"))
        self._act_previous = QAction(icons.icon("capture"), "Capture previous area", self)
        self._act_previous.triggered.connect(lambda: self.start_capture("previous"))
        self._act_scroll = QAction(icons.icon("scroll"), "Scrolling capture", self)
        self._act_scroll.triggered.connect(lambda: self.start_capture("scroll"))
        self._act_video = QAction(icons.icon("record"), "Record video", self)
        self._act_video.triggered.connect(lambda: self.start_capture("video"))
        menu.addAction(self._act_capture)
        menu.addAction(self._act_previous)
        menu.addAction(self._act_scroll)
        menu.addAction(self._act_video)
        menu.addSeparator()
        menu.addAction("Open editor", self.show_editor)
        menu.addAction(icons.icon("settings"), "Settings…", self.show_settings)
        menu.addAction("About ClipShot", self.show_about)
        menu.addSeparator()
        menu.addAction("Quit ClipShot", self.quit)
        menu.aboutToShow.connect(self._update_tray_labels)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        self._tray_menu = menu
        self._update_tray_labels()
        self.tray.show()
        if platform_mac.IS_MAC:
            self._build_menu_bar()

    def _build_menu_bar(self) -> None:
        """Every Mac app has one, also with no window open. Qt moves the two with a role into
        the ClipShot menu, and this is what ⌘Q and ⌘, then do."""
        self._menu_bar = QMenuBar()
        file = self._menu_bar.addMenu("File")
        for act in (self._act_capture, self._act_previous, self._act_scroll, self._act_video):
            file.addAction(act)
        file.addSeparator()
        file.addAction("Open editor", self.show_editor)
        settings = file.addAction("Settings…", self.show_settings)
        settings.setMenuRole(QAction.PreferencesRole)
        settings.setShortcut("Ctrl+,")
        about = file.addAction("About ClipShot", self.show_about)
        about.setMenuRole(QAction.AboutRole)
        quit_app = file.addAction("Quit ClipShot", self.quit)
        quit_app.setMenuRole(QAction.QuitRole)

    def _on_app_state(self, state) -> None:
        """Clicking the Dock icon when no window is open: Qt reports it as the app becoming
        active, even if it already was."""
        if state != Qt.ApplicationActive or self._starting or self._busy():
            return
        if not any(w.isVisible() for w in QApplication.topLevelWidgets()):
            self.show_editor()

    def _give_back_focus(self) -> None:
        """A capture overlay had to take the focus from the app you were in. Nothing's left of
        ClipShot to look at, so it goes back there."""
        if not any(w.isVisible() for w in QApplication.topLevelWidgets()):
            platform_mac.give_back_focus()

    def _update_tray_labels(self) -> None:
        s = self.settings
        video = ("Record video" if self._recorder is None else
                 "Start recording" if self._recorder.state == "ready" else "Stop recording")
        capture = f"Capture ({s.capture_delay} s delay)" if s.capture_delay else "Capture"
        for act, label, key in ((self._act_capture, capture, s.hotkey_capture),
                                (self._act_previous, "Capture previous area", s.hotkey_previous),
                                (self._act_scroll, "Scrolling capture", s.hotkey_scroll),
                                (self._act_video, video, s.hotkey_video)):
            act.setText(f"{label}\t{key}" if key else label)

    def _tray_activated(self, reason) -> None:
        if platform_mac.IS_MAC:
            return                 # a click opens the menu there, whatever else it does
        if reason == QSystemTrayIcon.Trigger:
            if self._recorder is not None:
                self._recorder.stop()
            else:
                self.start_capture("image")
        elif reason in (QSystemTrayIcon.MiddleClick, QSystemTrayIcon.DoubleClick):
            self.show_editor()

    # ------------------------------------------------------------ hotkeys
    def register_hotkeys(self) -> None:
        if self._hotkeys is not None:
            self._hotkeys.stop()
            self._hotkeys = None
        if not platform_win.IS_WIN and not platform_mac.IS_MAC:
            return      # Linux: bind a desktop shortcut to `clipshot --capture`
        bindings = {HOTKEY_CAPTURE: self.settings.hotkey_capture,
                    HOTKEY_SCROLL: self.settings.hotkey_scroll,
                    HOTKEY_VIDEO: self.settings.hotkey_video,
                    HOTKEY_PREVIOUS: self.settings.hotkey_previous}
        listen = platform_mac.Hotkeys if platform_mac.IS_MAC else platform_win.HotkeyThread
        self._hotkeys = listen(bindings, self.hotkey_pressed.emit)
        failed = self._hotkeys.start_and_wait()
        if failed:
            msg = (f"Could not register hotkey {', '.join(failed)} – another program is using it.")
            if any("Print" in f for f in failed):
                msg += ("\nTurn off Windows Settings › Accessibility › Keyboard › "
                        "'Use the Print screen key to open screen capture', then restart ClipShot, "
                        "or pick another hotkey in Settings.")
            QTimer.singleShot(1500, lambda: self.tray.showMessage(
                "ClipShot", msg, QSystemTrayIcon.Warning, 12000))

    def _on_hotkey(self, hid: int) -> None:
        self.start_capture({HOTKEY_SCROLL: "scroll", HOTKEY_VIDEO: "video",
                            HOTKEY_PREVIOUS: "previous"}.get(hid, "image"))

    # ------------------------------------------------------------ IPC
    def _on_ipc(self) -> None:
        sock = self.server.nextPendingConnection()
        sock.waitForReadyRead(1000)
        cmd = bytes(sock.readAll()).decode(errors="ignore").strip()
        sock.disconnectFromServer()
        self.handle_command(cmd)

    def handle_command(self, cmd: str) -> None:
        if cmd == "capture":
            self.start_capture("image")
        elif cmd == "scroll":
            self.start_capture("scroll")
        elif cmd == "video":
            self.start_capture("video")
        elif cmd == "previous":
            self.start_capture("previous")
        elif cmd.startswith("open:"):
            self.open_file(Path(cmd[5:]))
        elif cmd in ("editor", "library"):
            self.show_editor()
        elif cmd == "start":
            self._start_up()
        elif cmd == "quit":            # sent by the Windows installer and uninstaller
            self.quit()

    def _start_up(self) -> None:
        """A plain start: wait in the tray if Settings says so. Without a tray there would be
        nothing to see, so the editor opens anyway."""
        if not (self.settings.start_minimized and QSystemTrayIcon.isSystemTrayAvailable()):
            self.show_editor()
            return
        key = self.settings.hotkey_capture
        how = (f"Press {key} to capture; double-click the icon to open the editor." if key else
               "Click the icon to capture; double-click it to open the editor.")
        where = "tray"
        if platform_mac.IS_MAC:
            where = "menu bar"
            how = (f"Press {platform_mac.key_text(key)} to capture, or " if key else "") + "click the icon."
        # sooner than a hotkey warning, which then replaces this notice
        QTimer.singleShot(500, lambda: self.tray.showMessage(
            "ClipShot", f"Running in the {where}. {how}", QSystemTrayIcon.Information, 5000))

    # ------------------------------------------------------------ windows
    def _get_editor(self) -> tuple[EditorWindow, bool]:
        """The single editor window, created on demand. Returns (editor, newly_created)."""
        ed = self.editor
        if ed is not None and (ed.isVisible() or self._editor_hidden):
            return ed, False                  # (hidden by us during a capture)
        ed = EditorWindow(self.settings)
        ed.capture_requested.connect(self.start_capture)
        ed.settings_requested.connect(self.show_settings)
        ed.delay_changed.connect(self._update_tray_labels)
        ed.destroyed.connect(
            lambda _=None, e=ed: setattr(self, "editor", None) if self.editor is e else None)
        self.editor = ed
        return ed, True

    def _present(self, ed: EditorWindow) -> None:
        place, self._editor_place = self._editor_place, None
        self._editor_hidden = False
        if place is not None and place[0] == platform_x11.ALL_WORKSPACES:
            platform_x11.ask_for_workspace(int(ed.winId()), place[0])
        # else it comes to the workspace the capture was made on
        if ed.isMinimized() and (place is None or place[1]):
            ed.showNormal()      # (on X11 Qt says minimised for another workspace too)
        ed.show()
        ed.raise_()
        ed.activateWindow()
        ed.focus_capture()

    def show_editor(self) -> None:
        ed, new = self._get_editor()
        if new:
            ed.open_latest()
        self._present(ed)

    def _visible_editor(self):
        """The parent for dialogs: with the editor always on top, one without a parent could
        open behind it."""
        return self.editor if self.editor is not None and self.editor.isVisible() else None

    # ------------------------------------------------------------ updates
    def check_for_updates(self) -> None:
        if not self.settings.check_updates or not updates.RELEASES or not updates.how():
            return
        self._update_checker = updates.Checker(self)
        self._update_checker.found.connect(self._offer_update)
        self._update_checker.start()

    def _offer_update(self, release: dict) -> None:
        if str(release.get("tag_name", "")) == self.settings.skipped_update:
            return
        if self._recorder is not None or self._session is not None or self._scroller is not None \
                or self._countdown is not None:
            QTimer.singleShot(60_000, lambda: self._offer_update(release))   # not mid-capture
            return
        self._show_update(release, self._visible_editor())

    def _show_update(self, release: dict, parent) -> None:
        """Also from Check now in Settings (parent): installing quits ClipShot, Settings too."""
        dlg = updates.UpdateDialog(release, parent)
        dlg.exec()
        if dlg.choice == "skip":
            self.settings.skipped_update = str(release.get("tag_name", ""))
        elif dlg.choice == "restart" and dlg.relaunch is not None:
            program, args = dlg.relaunch
            start_new = lambda: relaunch(program, args)    # noqa: E731
            self.qapp.aboutToQuit.connect(start_new)
            if not self.quit():           # an unsaved capture kept the editor open
                self.qapp.aboutToQuit.disconnect(start_new)
                self.tray.showMessage("ClipShot", f"ClipShot {dlg.version} is installed. It's "
                                      "used from the next start.", QSystemTrayIcon.Information, 5000)

    def show_about(self) -> None:
        about.AboutDialog(self._visible_editor()).exec()

    def show_settings(self) -> None:
        dlg = SettingsDialog(self.settings, self._visible_editor())
        dlg.update_found.connect(lambda release: self._show_update(release, dlg))
        if dlg.exec():
            theme.apply(self.settings.theme)
            self.register_hotkeys()
            self._update_tray_labels()
            if self.editor is not None:
                self.editor.update_hotkey_tips()
                self.editor.apply_shortcuts()
                self.editor.apply_tablet_input()
                self.editor.tray.refresh()
                if self.settings.theme in self.editor.theme_actions:
                    self.editor.theme_actions[self.settings.theme].setChecked(True)

    def open_file(self, path: Path) -> None:
        if media.is_video(path):
            ed, _new = self._get_editor()
            if ed.open_path(path):
                self._present(ed)
            else:
                self._restore_editor()
            return
        doc = document.load(path)
        if doc is None:
            QMessageBox.warning(self._visible_editor(), "ClipShot", f"Could not open {path}")
            return
        self._open_editor(doc)

    def _open_editor(self, doc: document.Doc) -> None:
        """Show the capture in the editor: one window for all captures."""
        ed, _new = self._get_editor()
        if ed.open_doc(doc):
            self._present(ed)
        else:
            self._restore_editor()

    # ------------------------------------------------------------ capture flow
    def _busy(self) -> bool:
        return any(x is not None for x in (self._session, self._scroller, self._recorder,
                                           self._countdown))

    def start_capture(self, mode: str) -> None:
        if self._recorder is not None:
            if mode == "video":
                self._recorder.toggle()    # the video hotkey starts and stops recording
            return
        if self._countdown is not None:
            if mode in ("image", "previous"):
                self._countdown.skip()     # pressed again during the delay: capture now
            return
        if self._busy():
            return
        if not platform_mac.has_screen_access():
            self._ask_for_screen_access()
            return
        if mode == "video" and not self._can_record():
            return
        if mode == "scroll" and is_wayland():
            # every frame would go through Spectacle and co., far too slow to follow scrolling
            QMessageBox.information(self._visible_editor(), "ClipShot", "Scrolling capture needs an X11 "
                                    "session; under Wayland, screenshots and recording work. On KDE, "
                                    "choose \"Plasma (X11)\" on the login screen.")
            return
        ed = self.editor
        # On X11 the window manager puts an app's capture windows on the workspace of its main
        # window, so the editor goes out of the way even if Qt says it's minimised: it says so
        # for an editor on another workspace, too.
        x11 = platform_x11.active()
        self._editor_hidden = ed is not None and ed.isVisible() and (x11 or not ed.isMinimized())
        if self._editor_hidden:
            self._editor_place = platform_x11.workspace(int(ed.winId())) if x11 else None
            ed.hide()
        # give the window manager a moment to remove our window from the screen
        QTimer.singleShot(250 if self._editor_hidden else 30, lambda: self._begin(mode))

    def _ask_for_screen_access(self) -> None:
        if not self.settings.asked_screen_access:
            # the first time, macOS asks by itself and has a button to the right place
            self.settings.asked_screen_access = True
            platform_mac.request_screen_access()
            return
        box = QMessageBox(self._visible_editor())
        box.setWindowTitle("ClipShot")
        box.setIcon(QMessageBox.Information)
        box.setText("ClipShot needs your permission to see the screen.")
        box.setInformativeText("In System Settings, turn on ClipShot under Privacy & Security › "
                               "Screen & System Audio Recording, then quit and reopen ClipShot.")
        open_settings = box.addButton("Open System Settings", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(open_settings)
        box.exec()
        if box.clickedButton() is open_settings:
            platform_mac.request_screen_access()      # a new build isn't on the list yet
            platform_mac.open_privacy_settings("ScreenCapture")

    def _can_record(self) -> bool:
        if is_wayland():
            from . import screencast
            reason = screencast.unavailable()
            if reason:
                QMessageBox.information(self._visible_editor(), "ClipShot",
                                        f"Screen recording isn't possible in this session. {reason}")
                return False
        # no ffmpeg yet: offer to download it, then go on recording
        return ffmpeg_setup.ensure_ffmpeg(self.settings, self._visible_editor(),
                                          "record videos") is not None

    def _begin(self, mode: str, delayed: bool = False) -> None:
        delay = self.settings.capture_delay if mode in ("image", "previous") else 0
        if delay and not delayed:
            self._countdown = Countdown(delay)
            self._countdown.finished.connect(lambda: self._after_countdown(mode))
            self._countdown.cancelled.connect(self._on_cancel)
            self._countdown.start()
            return
        if mode == "previous":
            area = self.settings.last_area
            img = capture_area(area) if area is not None else None
            if img is not None:
                self._on_captured(img)
                return
            mode = "image"     # nothing to repeat yet, or that screen is gone: pick an area
        self._session = CaptureSession(mode, self)
        self._session.captured.connect(self._on_captured)
        self._session.area_chosen.connect(self._remember_area)
        self._session.region_selected.connect(
            self._on_video_region if mode == "video" else self._on_scroll_region)
        self._session.cancelled.connect(self._on_cancel)
        self._session.failed.connect(lambda: self._on_grab_failed(mode))
        self._session.start()

    def _on_grab_failed(self, mode: str) -> None:
        """Wayland: the desktop gave no screenshot, usually because it hasn't asked yet whether
        ClipShot may take them. Ask with a ClipShot window in front, then capture again. Until
        then the capture counts as running: the shortcut does nothing, the editor stays hidden."""
        if ScreenshotPermission().exec() == QDialog.Accepted:
            QTimer.singleShot(500, lambda: self._begin(mode, delayed=True))   # once it's gone
        else:
            self._on_cancel()

    def _remember_area(self, area) -> None:
        self.settings.last_area = area       # for "Capture previous area"
        if self.editor is not None:
            self.editor.update_hotkey_tips()

    def _after_countdown(self, mode: str) -> None:
        self._countdown = None
        self._begin(mode, delayed=True)

    def _restore_editor(self) -> None:
        """The editor back as it was, after a capture that doesn't open in it."""
        place, self._editor_place = self._editor_place, None
        if self._editor_hidden and self.editor is not None:
            self._editor_hidden = False
            ed = self.editor
            if place is None:
                ed.show()
            else:                                  # X11: on its own workspace again
                desk, minimized = place
                platform_x11.ask_for_workspace(int(ed.winId()), desk)
                # Asking for the focus over there, it would take you along (KWin does). Qt
                # reads this when showing; WA_ShowWithoutActivating only sets it once.
                elsewhere = desk not in (platform_x11.ALL_WORKSPACES, platform_x11.current_workspace())
                ed.windowHandle().setProperty("_q_showWithoutActivating", elsewhere)
                if minimized:
                    ed.showMinimized()
                else:
                    ed.show()
                ed.windowHandle().setProperty("_q_showWithoutActivating", False)
        self._editor_hidden = False

    def _on_cancel(self) -> None:
        self._reset()
        self._give_back_focus()

    def _reset(self) -> None:
        self._session = None
        self._scroller = None
        self._recorder = None
        self._countdown = None
        self._update_tray_labels()
        self._restore_editor()

    def _on_scroll_region(self, shot, rect) -> None:
        self._session = None
        try:
            self._scroller = ScrollCapture(shot, rect, self.settings.auto_scroll, self)
            self._scroller.finished.connect(self._on_captured)
            self._scroller.cancelled.connect(self._on_cancel)
            self._scroller.start()
        except Exception as err:          # never leave the editor hidden behind an error
            self._start_failed("Scrolling capture", err)

    def _on_video_region(self, shot, rect) -> None:
        self._session = None
        try:
            ffmpeg = media.find_ffmpeg(self.settings.ffmpeg_path)
            record = RecordSession
            if is_wayland():
                from .wayland_recorder import Recorder as record
            self._recorder = record(shot, rect, self.settings, ffmpeg, self)
            self._recorder.finished.connect(self._on_recorded)
            self._recorder.cancelled.connect(self._on_cancel)
            self._recorder.failed.connect(self._on_record_failed)
            self._recorder.start()
        except Exception as err:
            self._start_failed("Recording", err)
            return
        self._update_tray_labels()

    def _start_failed(self, what: str, err: Exception) -> None:
        traceback.print_exc()
        self._reset()
        # first the message: on a Mac, an app that has hidden itself would show it to nobody
        QMessageBox.warning(self._visible_editor(), "ClipShot", f"{what} could not start:\n\n{err}")
        self._give_back_focus()

    def _on_recorded(self, path: Path) -> None:
        self._recorder = None
        self._update_tray_labels()
        self.open_file(path)

    def _on_record_failed(self, message: str) -> None:
        self._recorder = None
        self._update_tray_labels()
        self._restore_editor()
        QMessageBox.warning(self._visible_editor(), "ClipShot", f"Recording failed.\n\n{message[-1500:]}")

    def _on_captured(self, img: QImage) -> None:
        self._session = None
        self._scroller = None
        path = self.settings.new_capture_path()
        if not img.save(str(path), "PNG"):
            QMessageBox.warning(self._visible_editor(), "ClipShot", f"Could not save capture to\n{path}")
            path = None
        if self.settings.copy_to_clipboard:
            QApplication.clipboard().setImage(img)
        if self.settings.open_editor:
            doc = document.load(path) if path is not None else None
            self._open_editor(doc or document.from_image(img))
        else:
            self._restore_editor()
            self._give_back_focus()
            if self.editor is not None:
                self.editor.tray.refresh()
            if path is not None:
                self.tray.showMessage("ClipShot", f"Saved {path.name}",
                                      QSystemTrayIcon.Information, 2500)

    def quit(self) -> bool:
        if self._recorder is not None:
            self._recorder.stop_blocking()     # keep what was recorded so far
        if self.editor is not None and not self.editor.close():
            return False  # user cancelled closing an unsaved capture
        if self._hotkeys is not None:
            self._hotkeys.stop()
        self.tray.hide()
        self.qapp.quit()
        return True


def _send_to_running(cmd: str) -> bool:
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    if not sock.waitForConnected(300):
        return False
    sock.write(cmd.encode())
    sock.waitForBytesWritten(1000)
    sock.disconnectFromServer()
    return True


def _keep_none_alive() -> None:
    """PySide6 6.12 loses a reference to None on every call that returns nothing. Python
    3.12+ never frees None; older ones abort after a few thousand calls ("Fatal Python error:
    none_dealloc")."""
    import PySide6
    if sys.version_info < (3, 12) and PySide6.__version_info__ >= (6, 12):
        import ctypes
        # what Python 3.12 does: a count too high to ever reach zero (ob_refcnt comes first)
        ctypes.c_ssize_t.from_address(id(None)).value += 1 << 40


def main(argv: list[str] | None = None) -> int:
    _keep_none_alive()
    parser = argparse.ArgumentParser(prog="clipshot")
    g = parser.add_mutually_exclusive_group()
    g.add_argument("--capture", action="store_true", help="start a region/window capture")
    g.add_argument("--previous", action="store_true",
                   help="capture the same area as the last screenshot")
    g.add_argument("--scroll", action="store_true", help="start a scrolling capture")
    g.add_argument("--video", action="store_true", help="start or stop a screen recording")
    g.add_argument("--background", action="store_true", help="start minimised to the tray")
    parser.add_argument("file", nargs="?", help="open a PNG or MP4 in the editor")
    parser.add_argument(updates.AFTER, action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ClipShot.ClipShot")

    qapp = QApplication(sys.argv[:1])
    qapp.setApplicationName("ClipShot")
    qapp.setOrganizationName("ClipShot")
    qapp.setQuitOnLastWindowClosed(False)
    qapp.setWindowIcon(icons.app_icon())
    qapp.setDesktopFileName("clipshot")   # Linux: ties windows to the menu entry (name, icon)

    cmd = ("capture" if args.capture else "previous" if args.previous else
           "scroll" if args.scroll else "video" if args.video else
           f"open:{Path(args.file).resolve()}" if args.file else "" if args.background
           else "editor")
    if args.after_update:
        cmd = ""                       # to the tray, as at sign-in
        for _ in range(100):           # the copy that installed this one may still be closing
            if not _send_to_running("noop"):
                break
            time.sleep(0.2)
    if _send_to_running(cmd or "noop"):
        return 0
    platform_mac.start_log()
    platform_win.mark_running()

    migrate.from_screensnap()          # the first start after the rename from ScreenSnap
    migrate.captures_folder_to_clipshot()
    migrate.refresh_autostart()
    migrate.tick_folder_out_of_the_way(OLD_SERVER_NAME)
    updates.clean_up()
    app = ClipShot(qapp)
    if args.after_update:
        QTimer.singleShot(1500, lambda: app.tray.showMessage(
            "ClipShot", f"ClipShot is updated to {updates.__version__}.",
            QSystemTrayIcon.Information, 5000))
    QTimer.singleShot(8000, app.check_for_updates)
    if cmd:
        # "editor" is what a second start asks of the running one; a first start follows Settings
        first = "start" if cmd == "editor" else cmd
        QTimer.singleShot(0, lambda: app.handle_command(first))
    return qapp.exec()
