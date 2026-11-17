"""Mouse buttons and keys pressed during a recording, for the editor to show on the video.

Nothing is burned in while recording. A thread polls what is held down, and the result goes in
a file next to the video, not inside it, so it can be shown, hidden or exported later and an
MP4 that gets shared never carries what was typed. Polling rather than a system-wide hook: a
hook in Python would make every mouse move on the computer wait whenever Python is busy.
"""
from __future__ import annotations

import bisect
import ctypes
import hashlib
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QFile, QRectF, QSize, QSizeF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter

from . import document, platform_mac

IS_WIN = sys.platform == "win32"
POLL_SECONDS = 1 / 60
MIN_SHOW_MS = 600        # a click lasts a tenth of a second: too short to read on a video
STOP_TAIL_MS = 500       # what stopped the recording (a click on Stop, a hotkey) isn't content
DRAG_PX = 5              # a button held outside the area has moved this far: a drag (Windows: 4)
LEFT, MIDDLE, RIGHT = "Left Mouse", "Middle Mouse", "Right Mouse"
MOUSE = (LEFT, MIDDLE, RIGHT)
MODIFIERS = ("Ctrl", "Alt", "AltGr", "Option", "Shift", "Win", "Meta", "Cmd")
BADGE_COLOR = "#1c1c1c"

if IS_WIN:
    from ctypes import wintypes

    from .platform_win import user32

    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    user32.MapVirtualKeyW.restype = wintypes.UINT

SM_SWAPBUTTON = 23
MAPVK_VK_TO_CHAR = 2
VK_NAMES = {
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x10: "Shift", 0x11: "Ctrl", 0x12: "Alt",
    0x13: "Pause", 0x14: "Caps Lock", 0x1B: "Esc", 0x20: "Space", 0x21: "PgUp", 0x22: "PgDn",
    0x23: "End", 0x24: "Home", 0x25: "←", 0x26: "↑", 0x27: "→", 0x28: "↓", 0x2C: "Print",
    0x2D: "Ins", 0x2E: "Del", 0x5B: "Win", 0x5C: "Win", 0x5D: "Menu", 0x6A: "Num *",
    0x6B: "Num +", 0x6D: "Num -", 0x6E: "Num .", 0x6F: "Num /", 0x90: "Num Lock",
    0x91: "Scroll Lock",
    **{0x60 + n: f"Num {n}" for n in range(10)},
    **{0x70 + n: f"F{n + 1}" for n in range(24)},
}
VK_CHARS = [*range(0x30, 0x3A), *range(0x41, 0x5B), *range(0xBA, 0xC1), *range(0xDB, 0xE0), 0xE2]
X11_NAMES = {
    "Control_L": "Ctrl", "Control_R": "Ctrl", "Shift_L": "Shift", "Shift_R": "Shift",
    "Alt_L": "Alt", "Alt_R": "Alt", "ISO_Level3_Shift": "AltGr", "Super_L": "Meta",
    "Super_R": "Meta", "Meta_L": "Meta", "Meta_R": "Meta", "Return": "Enter", "space": "Space",
    "BackSpace": "Backspace", "Escape": "Esc", "Delete": "Del", "Insert": "Ins", "Prior": "PgUp",
    "Next": "PgDn", "Left": "←", "Up": "↑", "Right": "→", "Down": "↓", "Caps_Lock": "Caps Lock",
    "Num_Lock": "Num Lock", "Scroll_Lock": "Scroll Lock",
}


class _WinReader:
    """GetAsyncKeyState answers for the whole desktop, whichever window has the focus."""

    def __init__(self) -> None:
        swapped = user32.GetSystemMetrics(SM_SWAPBUTTON)
        self.buttons = {0x01: RIGHT if swapped else LEFT, 0x04: MIDDLE,
                        0x02: LEFT if swapped else RIGHT}
        self.keys = dict(VK_NAMES)
        for vk in VK_CHARS:
            char = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_CHAR) & 0x7FFF   # top bit: a dead key
            if char:
                self.keys[vk] = chr(char).upper()

    @staticmethod
    def _down(vk: int) -> bool:
        # 0x8000 down now, 1 pressed since the last look: a tap between two looks still counts
        return bool(user32.GetAsyncKeyState(vk) & 0x8001)

    def read(self) -> tuple[set[str], set[str], tuple[int, int]]:
        pos = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pos))
        return ({name for vk, name in self.buttons.items() if self._down(vk)},
                {name for vk, name in self.keys.items() if self._down(vk)}, (pos.x, pos.y))

    def close(self) -> None:
        pass


class _X11Reader:
    """Recording already needs X11 on Linux, and libX11 can read the state without any rights."""
    BUTTON_MASKS = ((1 << 8, LEFT), (1 << 9, MIDDLE), (1 << 10, RIGHT))

    def __init__(self) -> None:
        x = ctypes.CDLL("libX11.so.6")
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x.XDefaultRootWindow.restype = ctypes.c_ulong
        x.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.c_char * 32]
        x.XkbKeycodeToKeysym.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_int,
                                         ctypes.c_int]
        x.XkbKeycodeToKeysym.restype = ctypes.c_ulong
        x.XKeysymToString.argtypes = [ctypes.c_ulong]
        x.XKeysymToString.restype = ctypes.c_char_p
        x.XQueryPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                    *[ctypes.POINTER(ctypes.c_ulong)] * 2,
                                    *[ctypes.POINTER(ctypes.c_int)] * 4,
                                    ctypes.POINTER(ctypes.c_uint)]
        self.x = x
        self.display = x.XOpenDisplay(None)
        if not self.display:
            raise OSError("cannot open the X display")
        self.root = x.XDefaultRootWindow(self.display)
        self.names: dict[int, str] = {}

    def _key_name(self, keycode: int) -> str:
        name = self.names.get(keycode)
        if name is None:
            sym = self.x.XkbKeycodeToKeysym(self.display, keycode, 0, 0)
            raw = (self.x.XKeysymToString(sym) or b"").decode("latin-1")
            if raw in X11_NAMES:
                name = X11_NAMES[raw]
            elif raw.startswith("KP_"):
                name = "Num " + raw[3:]
            elif 0xA0 <= sym <= 0xFF:       # Latin-1 keysyms are their characters: ü, ß, ...
                name = chr(sym).upper()
            else:
                name = (raw.upper() if len(raw) == 1 else raw.replace("_", " ")) or f"Key {keycode}"
            self.names[keycode] = name
        return name

    def read(self) -> tuple[set[str], set[str], tuple[int, int]]:
        ul, ints, mask = ctypes.c_ulong(), [ctypes.c_int() for _ in range(4)], ctypes.c_uint()
        self.x.XQueryPointer(self.display, self.root, ctypes.byref(ul), ctypes.byref(ul),
                             *[ctypes.byref(i) for i in ints], ctypes.byref(mask))
        keymap = (ctypes.c_char * 32)()
        self.x.XQueryKeymap(self.display, keymap)
        keys = set()
        for index, byte in enumerate(keymap.raw):
            for bit in range(8) if byte else ():
                if byte >> bit & 1:
                    keys.add(self._key_name(index * 8 + bit))
        return ({name for bit, name in self.BUTTON_MASKS if mask.value & bit}, keys,
                (ints[0].value, ints[1].value))

    def close(self) -> None:
        self.x.XCloseDisplay(self.display)


class _MacReader:
    """CoreGraphics answers for the whole desktop. Mouse buttons and modifier keys need no
    permission, but other keys need Input Monitoring: without it they just read as up, which
    the recording bar says. A password field hides its keys from this, as it should."""
    BUTTONS = ((0, LEFT), (2, MIDDLE), (1, RIGHT))
    NAMES = {
        0x24: "Enter", 0x30: "Tab", 0x31: "Space", 0x33: "Backspace", 0x35: "Esc", 0x36: "Cmd",
        0x37: "Cmd", 0x38: "Shift", 0x39: "Caps Lock", 0x3A: "Option", 0x3B: "Ctrl", 0x3C: "Shift",
        0x3D: "Option", 0x3E: "Ctrl", 0x3F: "Fn", 0x41: "Num .", 0x43: "Num *", 0x45: "Num +",
        0x4B: "Num /", 0x4C: "Num Enter", 0x4E: "Num -", 0x51: "Num =", 0x52: "Num 0", 0x53: "Num 1",
        0x54: "Num 2", 0x55: "Num 3", 0x56: "Num 4", 0x57: "Num 5", 0x58: "Num 6", 0x59: "Num 7",
        0x5B: "Num 8", 0x5C: "Num 9", 0x72: "Help", 0x73: "Home", 0x74: "PgUp", 0x75: "Del",
        0x77: "End", 0x79: "PgDn", 0x7B: "←", 0x7C: "→", 0x7D: "↓", 0x7E: "↑",
        **{code: name for name, code in platform_mac.QT_KEYS.items() if name[0] == "F" and name[1:].isdigit()},
    }
    layout: dict[int, tuple[str, str]] = {}      # read on the main thread: see Tracker

    def __init__(self) -> None:
        self.keys = {code: chars[0].upper() for code, chars in self.layout.items()}
        self.keys.update(self.NAMES)
        self.held: set[str] = set()
        self.scanned = 0.0

    def read(self) -> tuple[set[str], set[str], tuple[int, int]]:
        # asking for every key costs a call to the window server each: only when something happened
        now = time.monotonic()
        if platform_mac.seconds_since_input() <= now - self.scanned + 0.05:
            self.scanned = now
            self.held = {name for code, name in self.keys.items() if platform_mac.key_down(code)}
        return ({name for button, name in self.BUTTONS if platform_mac.button_down(button)},
                set(self.held), platform_mac.cursor_position())

    def close(self) -> None:
        pass


def _reader() -> _WinReader | _MacReader | _X11Reader:
    if platform_mac.IS_MAC:
        return _MacReader()
    return _WinReader() if IS_WIN else _X11Reader()


class Tracker(threading.Thread):
    """Notes every change in what is held, stamped with the wall clock (as ffmpeg stamps the
    frames). A click outside the recorded area doesn't count, since nothing on the video would
    explain it (the Stop button, another window). A button pressed outside starts to count once
    it drags or the pointer comes into the area: grabbing a window by its title bar above the
    area and moving it moves what's recorded."""

    def __init__(self, area: tuple[int, int, int, int]) -> None:
        super().__init__(daemon=True, name="inputs")
        self.area = area        # x, y, width, height in physical desktop pixels (macOS: points)
        self.events: list[tuple[float, list[str]]] = []
        self._done = threading.Event()
        if platform_mac.IS_MAC:
            _MacReader.layout = platform_mac.key_chars()

    def finish(self) -> None:
        self._done.set()
        if self.is_alive():
            self.join(1.0)

    def run(self) -> None:
        try:
            reader = _reader()
        except OSError:
            return
        reader.read()           # clears the "pressed since the last look" from before recording
        x, y, w, h = self.area
        held: list[str] = []
        down: set[str] = set()
        outside: dict[str, tuple[int, int]] = {}    # pressed outside the area, and where
        while not self._done.is_set():
            buttons, keys, (cx, cy) = reader.read()
            inside = x <= cx < x + w and y <= cy < y + h
            for b, (px, py) in list(outside.items()):
                if b not in buttons or inside or max(abs(cx - px), abs(cy - py)) > DRAG_PX:
                    del outside[b]      # let go, or a drag: from now on it counts while held
            for b in buttons - down:
                if not inside:
                    outside[b] = (cx, cy)
            down = buttons
            now = keys | (buttons - set(outside))
            if now != set(held):
                held = [k for k in held if k in now] + sorted(now.difference(held))
                self.events.append((time.time(), held))
            self._done.wait(POLL_SECONDS)
        reader.close()


def to_video_time(events: list[tuple[float, list[str]]], first_frame: float,
                  stopped: float) -> list[tuple[int, list[str]]]:
    """Wall-clock changes -> milliseconds from the video's first frame."""
    end = stopped - STOP_TAIL_MS / 1000
    out: list[tuple[int, list[str]]] = []
    held: list[str] = []
    for t, now in events:
        if t > end:
            break
        if t > first_frame:
            if held and not out:
                out.append((0, held))       # already down on the first frame
            out.append((round((t - first_frame) * 1000), now))
        held = now
    if held and not out:
        out.append((0, held))
    if out and out[-1][1]:
        out.append((max(out[-1][0], round((end - first_frame) * 1000)), []))
    return out


def label(held: list[str]) -> str:
    """["Left Mouse", "Alt"] -> "Alt + Left Mouse"."""
    return " + ".join([m for m in MODIFIERS if m in held]
                      + [k for k in held if k not in MODIFIERS and k not in MOUSE]
                      + [b for b in MOUSE if b in held])


def segments(events: list[tuple[int, list[str]]]) -> list[tuple[int, int, str]]:
    """(start, end, text) of what the video shows. A press shows at once. A release leaves the
    text up until it has been readable for MIN_SHOW_MS, so Alt + a quick click stays
    "Alt + Left Mouse" instead of falling back to "Alt" straight away."""
    out: list[list] = []
    before: list[str] = []
    for i, (t, held) in enumerate(events):
        if set(held).difference(before):
            if out:
                out[-1][1] = min(out[-1][1], t)
            out.append([t, sys.maxsize, label(held)])
        elif out:
            keep = max(t, out[-1][0] + MIN_SHOW_MS)
            if not held:
                out[-1][1] = keep
            elif i + 1 < len(events) and keep < events[i + 1][0]:
                out[-1][1] = keep
                out.append([keep, sys.maxsize, label(held)])
        before = held
    return [(a, b, text) for a, b, text in out if a < b]


# ------------------------------------------------------------------ what it looks like
def badge_layout(text: str, video: QSize) -> tuple[QFont, QSizeF, float]:
    """Font, size and bottom margin of the label on a video of this size, in the video's own
    pixels, so the preview and the export match."""
    px = max(12, min(56, round(video.height() * 0.04)))
    font = QFont()
    font.setPixelSize(px)
    font.setWeight(QFont.DemiBold)
    width = QFontMetricsF(font).horizontalAdvance(text) + 1.4 * px
    if width > video.width() * 0.96:     # a narrow video: smaller, not cut off
        px = max(6, int(px * video.width() * 0.96 / width))
        font.setPixelSize(px)
        width = QFontMetricsF(font).horizontalAdvance(text) + 1.4 * px
    return font, QSizeF(width, 1.8 * px), video.height() * 0.04


def paint_badge(p: QPainter, rect: QRectF, text: str, font: QFont) -> None:
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(BADGE_COLOR))
    radius = rect.height() * 0.3
    p.drawRoundedRect(rect, radius, radius)
    p.setPen(QColor("white"))
    p.setFont(font)
    p.drawText(rect, Qt.AlignCenter, text)


# ------------------------------------------------------------------ one recording's log
class Log:
    def __init__(self, size: tuple[int, int], events: list) -> None:
        self.video = QSize(*size)
        self.segments = segments(events)
        self._starts = [s[0] for s in self.segments]

    def text_at(self, ms: float) -> str:
        i = bisect.bisect_right(self._starts, ms) - 1
        return self.segments[i][2] if i >= 0 and ms < self.segments[i][1] else ""

    def write_overlay(self, folder: Path, start_ms: int, end_ms: int,
                      video: QSize | None = None) -> tuple[Path, int] | None:
        """Pictures of the labels and a list saying when each shows, for ffmpeg to lay over
        an export of this part of the video: (list file, bottom margin), or None if nothing
        was pressed in that part. A list file has no length limit, unlike a command line.
        video: the exported picture's size when it is cropped, which the labels are sized for."""
        parts = [(max(a, start_ms) - start_ms, min(b, end_ms) - start_ms, text)
                 for a, b, text in self.segments if a < end_ms and b > start_ms]
        if not parts:
            return None
        layouts = {text: badge_layout(text, video or self.video) for _a, _b, text in parts}
        margin = next(iter(layouts.values()))[2]
        # one canvas size for all: ffmpeg would otherwise scale the pictures to the first one's
        canvas = QSize(round(max(lay[1].width() for lay in layouts.values())) + 2,
                       round(max(lay[1].height() for lay in layouts.values())) + 2)

        def picture(text: str, name: str) -> str:
            img = QImage(canvas, QImage.Format_ARGB32_Premultiplied)
            img.fill(Qt.transparent)
            if text:
                font, size, _margin = layouts[text]
                p = QPainter(img)
                rect = QRectF((canvas.width() - size.width()) / 2,
                              (canvas.height() - size.height()) / 2, size.width(), size.height())
                paint_badge(p, rect, text, font)
                p.end()
            img.save(str(folder / name), "PNG")
            return name

        blank = picture("", "blank.png")
        names = {text: picture(text, f"label{i}.png") for i, text in enumerate(layouts)}
        lines = ["ffconcat version 1.0"]
        t = 0
        for a, b, text in parts:
            if a > t:
                lines += [f"file {blank}", f"duration {(a - t) / 1000:.3f}"]
            lines += [f"file {names[text]}", f"duration {(b - a) / 1000:.3f}"]
            t = b
        # ffmpeg ignores the last entry's duration; it holds the last frame to the end
        lines += [f"file {blank}", "duration 1", f"file {blank}"]
        listing = folder / "labels.ffconcat"
        listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return listing, round(margin)


def _has_notes(video: Path) -> bool:
    """False for GIFs. One exported from a recording usually shares its name, but the notes are
    the recording's: renaming or deleting the GIF has to leave them alone."""
    return video.suffix.lower() != ".gif"


def log_file(video: Path) -> Path:
    """Next to the video, with the same name: Clip.mp4 has Clip.keys.json."""
    return video.with_name(video.stem + ".keys.json")


def _old_log_file(video: Path) -> Path:
    """Where the first version kept it: the data folder, named after the video's bytes."""
    digest = hashlib.sha1(str(video.stat().st_size).encode())
    with open(video, "rb") as f:
        digest.update(f.read(1 << 20))
        f.seek(max(0, video.stat().st_size - (1 << 20)))
        digest.update(f.read())
    return document.edits_dir() / f"{digest.hexdigest()}.inputs.json"


def save(video: Path, size: tuple[int, int], events: list) -> None:
    target = log_file(video)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "size": size, "events": events}), encoding="utf-8")
    os.replace(tmp, target)


def load(video: Path) -> Log | None:
    if not _has_notes(video):
        return None
    target = log_file(video)
    try:
        if not target.exists() and _old_log_file(video).exists():
            shutil.move(_old_log_file(video), target)
        data = json.loads(target.read_text(encoding="utf-8"))
        return Log(tuple(data["size"]), data["events"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def rename(video: Path, new_video: Path) -> None:
    if not _has_notes(video):
        return
    try:
        os.replace(log_file(video), log_file(new_video))
    except OSError:
        pass                       # most often: there is none


def trash(video: Path) -> None:
    """Into the recycle bin with its video, so restoring the video can bring it back too."""
    if _has_notes(video) and log_file(video).exists():
        QFile.moveToTrash(str(log_file(video)))
