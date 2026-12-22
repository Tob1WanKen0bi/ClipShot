"""Persistent user settings (registry on Windows, plist on macOS, ini file on Linux)."""
from __future__ import annotations

import plistlib
import shlex
import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QRect, QSettings, QStandardPaths

from .shortcuts import SHORTCUTS

RUN_KEY = r"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run"
MAC_AGENT = "io.github.tob1wanken0bi.clipshot"
DEFAULT_PATTERN = "ClipShot_%Y-%m-%d_%H-%M-%S"
OLD_DEFAULT_PATTERN = "Snap_%Y-%m-%d_%H-%M-%S"
# what works in every program: the default on Windows, and on a Mac
HOTKEYS = {"hotkey_capture": ("Print", "Ctrl+Shift+1"),
           "hotkey_previous": ("Ctrl+Shift+Print", "Ctrl+Shift+2"),
           "hotkey_scroll": ("Ctrl+Print", "Ctrl+Shift+7"),
           "hotkey_video": ("Shift+Print", "Ctrl+Shift+8")}
RECORD_FPS = (30, 25, 24)        # frames per second a recording can have; the first is the default


def _default_save_dir() -> Path:
    pictures = QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
    base = Path(pictures) if pictures else Path.home() / "Pictures"
    return base / "ClipShot"


class Settings:
    def __init__(self) -> None:
        self._s = QSettings("ClipShot", "ClipShot")

    # --- generic helpers -------------------------------------------------
    def _get(self, key: str, default, typ=str):
        return self._s.value(key, default, type=typ)

    def _hotkey(self, key: str) -> str:
        # Linux has no global hotkey API: shortcuts are set in the desktop (KDE System
        # Settings › Shortcuts) for the menu entry's actions, so none are shown here.
        # A Mac has no Print key. In Qt there, "Ctrl" means Command: these are ⌘⇧1, 2, 7 and 8,
        # around the 3 to 6 macOS uses for its own screenshots.
        windows, mac = HOTKEYS[key]
        if sys.platform == "darwin":
            return self._get(key, mac)
        return self._get(key, windows) if sys.platform == "win32" else ""

    def shortcut(self, name: str) -> list[str]:
        """The keys of one of the editor's shortcuts; none if it was cleared."""
        if not self._s.contains(f"shortcut_{name}"):
            return list(SHORTCUTS[name].defaults)
        key = self._get(f"shortcut_{name}", "")
        return [key] if key else []

    def set_shortcut(self, name: str, key: str) -> None:
        # only what differs is stored, so the others follow a later version's defaults
        if key != SHORTCUTS[name].defaults[0]:
            self._set(f"shortcut_{name}", key)
        elif self._s.contains(f"shortcut_{name}"):
            self._s.remove(f"shortcut_{name}")
            self._s.sync()

    def _set(self, key: str, value) -> None:
        self._s.setValue(key, value)
        self._s.sync()

    # --- properties ------------------------------------------------------
    @property
    def save_dir(self) -> Path:
        return Path(self._get("save_dir", str(_default_save_dir())))

    @save_dir.setter
    def save_dir(self, value: Path) -> None:
        self._set("save_dir", str(value))

    @property
    def filename_pattern(self) -> str:
        value = self._get("filename_pattern", DEFAULT_PATTERN)
        # the Settings dialog saves this field on OK, so the old default is stored for many
        # people without them having chosen it
        return DEFAULT_PATTERN if value == OLD_DEFAULT_PATTERN else value

    @filename_pattern.setter
    def filename_pattern(self, value: str) -> None:
        self._set("filename_pattern", value)

    @property
    def copy_to_clipboard(self) -> bool:
        return self._get("copy_to_clipboard", True, bool)

    @copy_to_clipboard.setter
    def copy_to_clipboard(self, value: bool) -> None:
        self._set("copy_to_clipboard", value)

    @property
    def open_editor(self) -> bool:
        return self._get("open_editor", True, bool)

    @open_editor.setter
    def open_editor(self, value: bool) -> None:
        self._set("open_editor", value)

    @property
    def start_minimized(self) -> bool:
        return self._get("start_minimized", True, bool)

    @start_minimized.setter
    def start_minimized(self, value: bool) -> None:
        self._set("start_minimized", value)

    @property
    def check_updates(self) -> bool:
        return self._get("check_updates", True, bool)

    @check_updates.setter
    def check_updates(self, value: bool) -> None:
        self._set("check_updates", value)

    @property
    def skipped_update(self) -> str:
        """The release tag "Skip this version" was clicked for."""
        return self._get("skipped_update", "")

    @skipped_update.setter
    def skipped_update(self, value: str) -> None:
        self._set("skipped_update", value)

    @property
    def autosave_edits(self) -> bool:
        return self._get("autosave_edits", True, bool)

    @autosave_edits.setter
    def autosave_edits(self, value: bool) -> None:
        self._set("autosave_edits", value)

    @property
    def always_on_top(self) -> bool:
        return self._get("always_on_top", False, bool)

    @always_on_top.setter
    def always_on_top(self, value: bool) -> None:
        self._set("always_on_top", value)

    @property
    def theme(self) -> str:
        return self._get("theme", "system")

    @theme.setter
    def theme(self, value: str) -> None:
        self._set("theme", value)

    @property
    def capture_delay(self) -> int:
        """Seconds to wait before a screenshot, 0-5 (lets you open a menu first)."""
        return max(0, min(5, self._get("capture_delay", 0, int)))

    @capture_delay.setter
    def capture_delay(self, value: int) -> None:
        self._set("capture_delay", int(value))

    @property
    def hotkey_video(self) -> str:
        return self._hotkey("hotkey_video")

    @hotkey_video.setter
    def hotkey_video(self, value: str) -> None:
        self._set("hotkey_video", value)

    @property
    def record_mic(self) -> bool:
        return self._get("record_mic", False, bool)

    @record_mic.setter
    def record_mic(self, value: bool) -> None:
        self._set("record_mic", value)

    @property
    def record_system_sound(self) -> bool:
        return self._get("record_system_sound", False, bool)

    @record_system_sound.setter
    def record_system_sound(self, value: bool) -> None:
        self._set("record_system_sound", value)

    @property
    def record_fps(self) -> int:
        value = self._get("record_fps", 30, int)
        return value if value in RECORD_FPS else 30

    @record_fps.setter
    def record_fps(self, value: int) -> None:
        self._set("record_fps", int(value))

    def screen_permission(self, screen: str) -> str:
        """Wayland: what the desktop gave to share this screen again without asking."""
        return self._get(f"screen_permission/{screen}", "")

    def set_screen_permission(self, screen: str, token: str) -> None:
        self._set(f"screen_permission/{screen}", token)

    @property
    def mic_device(self) -> str:
        """Microphone name as ffmpeg lists it; empty means the first one found."""
        return self._get("mic_device", "")

    @mic_device.setter
    def mic_device(self, value: str) -> None:
        self._set("mic_device", value)

    @property
    def ffmpeg_path(self) -> str:
        """Explicit ffmpeg executable; empty means search PATH and common install places."""
        return self._get("ffmpeg_path", "")

    @ffmpeg_path.setter
    def ffmpeg_path(self, value: str) -> None:
        self._set("ffmpeg_path", value)

    @property
    def tablet_input(self) -> str:
        """How pen tablets are read: "wintab" (also read pressure through the driver's Wintab
        interface, which works with Windows Ink on or off; see wintab.py) or "ink" (Windows Ink
        alone). Wintab is the default on Windows; without a Wintab driver it changes nothing."""
        default = "wintab" if sys.platform == "win32" else "ink"
        value = self._get("tablet_input", default)
        return value if value in ("ink", "wintab") else default

    @tablet_input.setter
    def tablet_input(self, value: str) -> None:
        self._set("tablet_input", value)

    @property
    def show_tray(self) -> bool:
        return self._get("show_tray", True, bool)

    @show_tray.setter
    def show_tray(self, value: bool) -> None:
        self._set("show_tray", value)

    @property
    def hotkey_capture(self) -> str:
        return self._hotkey("hotkey_capture")

    @hotkey_capture.setter
    def hotkey_capture(self, value: str) -> None:
        self._set("hotkey_capture", value)

    @property
    def hotkey_scroll(self) -> str:
        return self._hotkey("hotkey_scroll")

    @hotkey_scroll.setter
    def hotkey_scroll(self, value: str) -> None:
        self._set("hotkey_scroll", value)

    @property
    def hotkey_previous(self) -> str:
        return self._hotkey("hotkey_previous")

    @hotkey_previous.setter
    def hotkey_previous(self, value: str) -> None:
        self._set("hotkey_previous", value)

    @property
    def last_area(self) -> QRect | None:
        """The last screenshot's area in desktop coordinates, for 'Capture previous area'."""
        try:
            x, y, w, h = (int(v) for v in self._get("last_area", "").split(","))
        except ValueError:
            return None
        return QRect(x, y, w, h) if w > 1 and h > 1 else None

    @last_area.setter
    def last_area(self, rect: QRect) -> None:
        self._set("last_area", f"{rect.x()},{rect.y()},{rect.width()},{rect.height()}")

    @property
    def auto_scroll(self) -> bool:
        return self._get("auto_scroll", True, bool)

    @auto_scroll.setter
    def auto_scroll(self, value: bool) -> None:
        self._set("auto_scroll", value)

    # --- per-tool editor styles -----------------------------------------
    def tool_style(self, tool: str, default_color: str, default_size: int) -> tuple[str, int]:
        color = self._get(f"tools/{tool}/color", default_color)
        size = self._get(f"tools/{tool}/size", default_size, int)
        return color, size

    def set_tool_style(self, tool: str, color: str, size: int) -> None:
        self._s.setValue(f"tools/{tool}/color", color)
        self._set(f"tools/{tool}/size", size)

    def tool_outline(self, tool: str) -> str:
        """Second colour drawn around the tool's strokes; empty for none."""
        return self._get(f"tools/{tool}/outline", "")

    def set_tool_outline(self, tool: str, color: str) -> None:
        self._set(f"tools/{tool}/outline", color)

    def tool_smoothing(self, tool: str, default: int) -> int:
        """How much the pen/highlighter evens out shaky input, 0 (off) to 10."""
        return max(0, min(10, self._get(f"tools/{tool}/smoothing", default, int)))

    def set_tool_smoothing(self, tool: str, level: int) -> None:
        self._set(f"tools/{tool}/smoothing", int(level))

    def pen_pressure(self, default: tuple[int, int]) -> tuple[int, int]:
        """The pen's line width at the lightest touch and at full pressure, in % of its size."""
        return (max(0, min(100, self._get("tools/pen/pressure_start", default[0], int))),
                max(100, min(200, self._get("tools/pen/pressure_end", default[1], int))))

    def set_pen_pressure(self, start: int, end: int) -> None:
        self._set("tools/pen/pressure_start", int(start))
        self._set("tools/pen/pressure_end", int(end))

    @property
    def last_tool(self) -> str:
        """The editor tool in use when it was last closed; it starts with that one again."""
        return self._get("tools/last", "pen")

    @last_tool.setter
    def last_tool(self, value: str) -> None:
        self._set("tools/last", value)

    @property
    def gif_fps(self) -> int:
        return self._get("video/gif_fps", 15, int)

    @gif_fps.setter
    def gif_fps(self, value: int) -> None:
        self._set("video/gif_fps", int(value))

    @property
    def gif_width(self) -> int:
        """Width of exported GIFs in pixels; 0 keeps the recording's size."""
        return self._get("video/gif_width", 800, int)

    @gif_width.setter
    def gif_width(self, value: int) -> None:
        self._set("video/gif_width", int(value))

    @property
    def gif_quality(self) -> str:
        return self._get("video/gif_quality", "best")

    @gif_quality.setter
    def gif_quality(self, value: str) -> None:
        self._set("video/gif_quality", value)

    @property
    def show_inputs(self) -> bool:
        """Show the mouse buttons and keys on a video that has them, and in its exports."""
        return self._get("video/show_inputs", False, bool)

    @show_inputs.setter
    def show_inputs(self, value: bool) -> None:
        self._set("video/show_inputs", value)

    # --- helpers ---------------------------------------------------------
    def new_capture_path(self, suffix: str = ".png") -> Path:
        folder = self.save_dir
        folder.mkdir(parents=True, exist_ok=True)
        try:
            stem = datetime.now().strftime(self.filename_pattern)
        except ValueError:
            stem = datetime.now().strftime(DEFAULT_PATTERN)
        path = folder / f"{stem}{suffix}"
        n = 2
        while path.exists():
            path = folder / f"{stem}_{n}{suffix}"
            n += 1
        return path

    @property
    def asked_screen_access(self) -> bool:
        return self._get("asked_screen_access", False, bool)

    @asked_screen_access.setter
    def asked_screen_access(self, value: bool) -> None:
        self._set("asked_screen_access", value)

    @property
    def asked_key_access(self) -> bool:
        return self._get("asked_key_access", False, bool)

    @asked_key_access.setter
    def asked_key_access(self, value: bool) -> None:
        self._set("asked_key_access", value)

    # --- start with OS ---------------------------------------------------
    @property
    def start_with_os(self) -> bool:
        if sys.platform == "win32":
            return QSettings(RUN_KEY, QSettings.NativeFormat).contains("ClipShot")
        if sys.platform == "darwin":
            return _mac_autostart_file().exists()
        return _linux_autostart_file().exists()

    @start_with_os.setter
    def start_with_os(self, enabled: bool) -> None:
        cmd = _launch_command()
        if sys.platform == "win32":
            run = QSettings(RUN_KEY, QSettings.NativeFormat)
            if enabled:
                run.setValue("ClipShot", cmd + " --background")
            else:
                run.remove("ClipShot")
            run.sync()
        elif sys.platform == "darwin":
            f = _mac_autostart_file()
            if enabled:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(plistlib.dumps({
                    "Label": MAC_AGENT, "RunAtLoad": True, "ProcessType": "Interactive",
                    "ProgramArguments": shlex.split(cmd) + ["--background"]}))
            elif f.exists():
                f.unlink()
        else:
            f = _linux_autostart_file()
            if enabled:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("[Desktop Entry]\nType=Application\nName=ClipShot\n"
                             f"Exec={cmd} --background\nX-GNOME-Autostart-enabled=true\n")
            elif f.exists():
                f.unlink()


def _mac_autostart_file() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{MAC_AGENT}.plist"


def _linux_autostart_file() -> Path:
    return Path.home() / ".config" / "autostart" / "clipshot.desktop"


def _launch_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    run_sh = Path(__file__).resolve().parent.parent / "run.sh"
    if sys.platform not in ("win32", "darwin") and run_sh.exists():
        return f'"{run_sh}"'         # it also finds the libraries install-linux.sh copied privately
    exe = Path(sys.executable)
    if sys.platform == "win32" and exe.with_name("pythonw.exe").exists():
        exe = exe.with_name("pythonw.exe")
    launcher = Path(__file__).resolve().parent.parent / "clipshot.pyw"
    return f'"{exe}" "{launcher}"'
