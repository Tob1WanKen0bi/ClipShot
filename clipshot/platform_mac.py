"""macOS helpers via ctypes: window list, global hotkeys, permissions, window levels and
synthetic scrolling. No PyObjC, so nothing is added to what the other systems install.

Every function is a safe no-op on other platforms.
"""
from __future__ import annotations

import ctypes
import faulthandler
import os
import platform
import subprocess
import sys
import time
from ctypes import (byref, c_bool, c_char_p, c_double, c_int, c_int32, c_long, c_uint8, c_uint16,
                    c_uint32, c_ulong, c_void_p, sizeof)

IS_MAC = sys.platform == "darwin"
_asked_accessibility = False
_log = None
PRIVACY_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_"

CMD, SHIFT, OPTION, CONTROL = 0x100, 0x200, 0x800, 0x1000      # Carbon's modifier flags

# Virtual key codes on an ANSI keyboard. They name positions, not letters: key_codes() reads
# what the current layout puts there, and these are what's left if that fails.
ANSI_KEYS = {
    0x00: "A", 0x01: "S", 0x02: "D", 0x03: "F", 0x04: "H", 0x05: "G", 0x06: "Z", 0x07: "X",
    0x08: "C", 0x09: "V", 0x0B: "B", 0x0C: "Q", 0x0D: "W", 0x0E: "E", 0x0F: "R", 0x10: "Y",
    0x11: "T", 0x12: "1", 0x13: "2", 0x14: "3", 0x15: "4", 0x16: "6", 0x17: "5", 0x18: "=",
    0x19: "9", 0x1A: "7", 0x1B: "-", 0x1C: "8", 0x1D: "0", 0x1E: "]", 0x1F: "O", 0x20: "U",
    0x21: "[", 0x22: "I", 0x23: "P", 0x25: "L", 0x26: "J", 0x27: "'", 0x28: "K", 0x29: ";",
    0x2A: "\\", 0x2B: ",", 0x2C: "/", 0x2D: "N", 0x2E: "M", 0x2F: ".", 0x32: "`", 0x0A: "§",
}
# Keys that aren't characters: the same on every layout. Names as in QKeySequence's text.
QT_KEYS = {
    "Return": 0x24, "Enter": 0x24, "Tab": 0x30, "Space": 0x31, "Backspace": 0x33, "Esc": 0x35,
    "Del": 0x75, "Delete": 0x75, "Home": 0x73, "End": 0x77, "PgUp": 0x74, "PgDown": 0x79,
    "Left": 0x7B, "Right": 0x7C, "Up": 0x7E, "Down": 0x7D, "Help": 0x72, "Ins": 0x72,
    "F1": 0x7A, "F2": 0x78, "F3": 0x63, "F4": 0x76, "F5": 0x60, "F6": 0x61, "F7": 0x62,
    "F8": 0x64, "F9": 0x65, "F10": 0x6D, "F11": 0x67, "F12": 0x6F, "F13": 0x69, "F14": 0x6B,
    "F15": 0x71, "F16": 0x6A, "F17": 0x40, "F18": 0x4F, "F19": 0x50, "F20": 0x5A,
}


def _framework(name: str):
    return ctypes.CDLL(f"/System/Library/Frameworks/{name}.framework/{name}")


class _Point(ctypes.Structure):
    _fields_ = [("x", c_double), ("y", c_double)]


class _Size(ctypes.Structure):
    _fields_ = [("width", c_double), ("height", c_double)]


class _Rect(ctypes.Structure):
    _fields_ = [("origin", _Point), ("size", _Size)]


class _HotKeyId(ctypes.Structure):
    _fields_ = [("signature", c_uint32), ("id", c_uint32)]


class _EventType(ctypes.Structure):
    _fields_ = [("eventClass", c_uint32), ("eventKind", c_uint32)]


_HANDLER = ctypes.CFUNCTYPE(c_int32, c_void_p, c_void_p, c_void_p)

if IS_MAC:
    cf = _framework("CoreFoundation")
    cg = _framework("ApplicationServices")     # CoreGraphics and the accessibility check
    carbon = _framework("Carbon")
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")

    cf.CFRelease.argtypes = [c_void_p]
    cf.CFArrayGetCount.argtypes = [c_void_p]
    cf.CFArrayGetCount.restype = c_long
    cf.CFArrayGetValueAtIndex.argtypes = [c_void_p, c_long]
    cf.CFArrayGetValueAtIndex.restype = c_void_p
    cf.CFDictionaryGetValue.argtypes = [c_void_p, c_void_p]
    cf.CFDictionaryGetValue.restype = c_void_p
    cf.CFNumberGetValue.argtypes = [c_void_p, c_long, c_void_p]
    cf.CFNumberGetValue.restype = c_bool
    cf.CFDataGetBytePtr.argtypes = [c_void_p]
    cf.CFDataGetBytePtr.restype = c_void_p
    cf.CFDictionaryCreate.argtypes = [c_void_p, c_void_p, c_void_p, c_long, c_void_p, c_void_p]
    cf.CFDictionaryCreate.restype = c_void_p

    cg.CGWindowListCopyWindowInfo.argtypes = [c_uint32, c_uint32]
    cg.CGWindowListCopyWindowInfo.restype = c_void_p
    cg.CGRectMakeWithDictionaryRepresentation.argtypes = [c_void_p, ctypes.POINTER(_Rect)]
    cg.CGRectMakeWithDictionaryRepresentation.restype = c_bool
    cg.CGGetActiveDisplayList.argtypes = [c_uint32, ctypes.POINTER(c_uint32),
                                          ctypes.POINTER(c_uint32)]
    cg.CGDisplayBounds.argtypes = [c_uint32]
    cg.CGDisplayBounds.restype = _Rect
    cg.CGPreflightScreenCaptureAccess.restype = c_bool
    cg.CGRequestScreenCaptureAccess.restype = c_bool
    cg.CGPreflightListenEventAccess.restype = c_bool
    cg.CGRequestListenEventAccess.restype = c_bool
    cg.AXIsProcessTrusted.restype = c_bool
    cg.AXIsProcessTrustedWithOptions.argtypes = [c_void_p]
    cg.AXIsProcessTrustedWithOptions.restype = c_bool
    cg.CGEventSourceButtonState.argtypes = [c_int, c_uint32]
    cg.CGEventSourceButtonState.restype = c_bool
    cg.CGEventSourceKeyState.argtypes = [c_int, c_uint16]
    cg.CGEventSourceKeyState.restype = c_bool
    cg.CGEventSourceSecondsSinceLastEventType.argtypes = [c_int, c_uint32]
    cg.CGEventSourceSecondsSinceLastEventType.restype = c_double
    cg.CGEventCreate.argtypes = [c_void_p]
    cg.CGEventCreate.restype = c_void_p
    cg.CGEventGetLocation.argtypes = [c_void_p]
    cg.CGEventGetLocation.restype = _Point
    # variadic after the first wheel, which is all this uses
    cg.CGEventCreateScrollWheelEvent.argtypes = [c_void_p, c_uint32, c_uint32, c_int32]
    cg.CGEventCreateScrollWheelEvent.restype = c_void_p
    cg.CGEventPost.argtypes = [c_uint32, c_void_p]
    cg.CGWarpMouseCursorPosition.argtypes = [_Point]

    carbon.GetApplicationEventTarget.restype = c_void_p
    carbon.InstallEventHandler.argtypes = [c_void_p, _HANDLER, c_ulong,
                                           ctypes.POINTER(_EventType), c_void_p,
                                           ctypes.POINTER(c_void_p)]
    carbon.RemoveEventHandler.argtypes = [c_void_p]
    carbon.RegisterEventHotKey.argtypes = [c_uint32, c_uint32, _HotKeyId, c_void_p, c_uint32,
                                           ctypes.POINTER(c_void_p)]
    carbon.RegisterEventHotKey.restype = c_int32
    carbon.UnregisterEventHotKey.argtypes = [c_void_p]
    carbon.GetEventParameter.argtypes = [c_void_p, c_uint32, c_uint32, c_void_p, c_ulong,
                                         c_void_p, c_void_p]
    carbon.GetEventParameter.restype = c_int32
    carbon.TISCopyCurrentKeyboardLayoutInputSource.restype = c_void_p
    carbon.TISGetInputSourceProperty.argtypes = [c_void_p, c_void_p]
    carbon.TISGetInputSourceProperty.restype = c_void_p
    carbon.LMGetKbdType.restype = c_uint8
    carbon.UCKeyTranslate.argtypes = [c_void_p, c_uint16, c_uint16, c_uint32, c_uint32, c_uint32,
                                      ctypes.POINTER(c_uint32), c_ulong, ctypes.POINTER(c_ulong),
                                      ctypes.POINTER(c_uint16)]
    carbon.UCKeyTranslate.restype = c_int32

    objc.objc_getClass.argtypes = [c_char_p]
    objc.objc_getClass.restype = c_void_p
    objc.sel_registerName.argtypes = [c_char_p]
    objc.sel_registerName.restype = c_void_p


def _send(obj, selector: bytes, *args, restype=None, argtypes=()):
    """[obj selector:args]. objc_msgSend isn't variadic on Apple Silicon: every call needs the
    method's real signature, so it gets its own prototype."""
    proto = ctypes.CFUNCTYPE(restype, c_void_p, c_void_p, *argtypes)
    return proto(("objc_msgSend", objc))(obj, objc.sel_registerName(selector), *args)


def _symbol(lib, name: str) -> c_void_p:
    return c_void_p.in_dll(lib, name)


def _fourcc(text: bytes) -> int:
    return int.from_bytes(text, "big")


# --- windows ------------------------------------------------------------

def log_file():
    from pathlib import Path
    return Path.home() / "Library" / "Logs" / "ClipShot" / "ClipShot.log"


def start_log() -> None:
    """An app started from the Finder has no console. What it prints goes to a file the user can
    send: errors, and where it was if it crashed or stopped responding. Never what was typed."""
    global _log
    if not IS_MAC or os.getppid() != 1:       # from a terminal or a test, it prints there
        return
    path = log_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 1_000_000:
            path.unlink()
        _log = open(path, "a", buffering=1, encoding="utf-8", errors="replace")
    except OSError:
        return
    os.dup2(_log.fileno(), 1)                 # Qt and ffmpeg's messages too
    os.dup2(_log.fileno(), 2)
    sys.stdout = sys.stderr = _log
    faulthandler.enable(_log)
    print(f"--- started {time.strftime('%Y-%m-%d %H:%M:%S')}, macOS {platform.mac_ver()[0]}, "
          f"can read keys: {can_read_keys()}")


def keep_watch() -> None:
    """Once a second from the main loop: when five seconds pass without it, the log gets where
    the app is stuck."""
    if _log is not None:
        faulthandler.dump_traceback_later(5, file=_log)


def list_windows() -> list:
    """Visible app windows, topmost first, as platform_win.WinInfo with their rectangles in
    points: the units of Qt's screen geometry, not device pixels."""
    if not IS_MAC:
        return []
    from .platform_win import WinInfo
    ON_SCREEN_ONLY, EXCLUDE_DESKTOP = 1 << 0, 1 << 4
    listed = cg.CGWindowListCopyWindowInfo(ON_SCREEN_ONLY | EXCLUDE_DESKTOP, 0)
    if not listed:
        return []
    bounds_key = _symbol(cg, "kCGWindowBounds")
    layer_key = _symbol(cg, "kCGWindowLayer")
    alpha_key = _symbol(cg, "kCGWindowAlpha")
    out = []
    try:
        for i in range(cf.CFArrayGetCount(listed)):
            window = cf.CFArrayGetValueAtIndex(listed, i)
            if _number(window, layer_key, 0) != 0:      # menu bar, Dock, status items, ...
                continue
            if _number(window, alpha_key, 1.0) <= 0:
                continue
            r = _Rect()
            value = cf.CFDictionaryGetValue(window, bounds_key)
            if not value or not cg.CGRectMakeWithDictionaryRepresentation(value, byref(r)):
                continue
            if r.size.width < 8 or r.size.height < 8:
                continue
            x, y = round(r.origin.x), round(r.origin.y)
            out.append(WinInfo((x, y, x + round(r.size.width), y + round(r.size.height))))
    finally:
        cf.CFRelease(listed)
    return out


def _number(dictionary, key, default):
    FLOAT64 = 6
    value = cf.CFDictionaryGetValue(dictionary, key)
    number = c_double(default)
    if value:
        cf.CFNumberGetValue(value, FLOAT64, byref(number))
    return number.value


def _displays() -> list[int]:
    ids = (c_uint32 * 32)()
    count = c_uint32(0)
    cg.CGGetActiveDisplayList(32, ids, byref(count))
    return list(ids[:count.value])


def display_index(geometry) -> int:
    """The position of a QScreen's display in CoreGraphics' list, by its geometry: "Capture
    screen N" in ffmpeg, and N + 1 for `screencapture -D`."""
    if IS_MAC:
        for index, display in enumerate(_displays()):
            r = cg.CGDisplayBounds(display)
            if (round(r.origin.x), round(r.origin.y)) == (geometry.x(), geometry.y()):
                return index
    return 0


def float_above_all(widget) -> None:
    """Above the menu bar and the Dock. Also in every Space, or showing the window would slide
    away from an app that is in full screen."""
    SCREEN_SAVER_LEVEL = 1000
    if IS_MAC:
        keep_in_every_space(widget)
        _send(_ns_window(widget), b"setLevel:", SCREEN_SAVER_LEVEL, argtypes=[c_long])


def keep_in_every_space(widget) -> None:
    """A recording's frame and bar stay when you switch Spaces, or to an app in full screen."""
    JOIN_ALL_SPACES, FULL_SCREEN_AUXILIARY = 1 << 0, 1 << 8
    if IS_MAC:
        _send(_ns_window(widget), b"setCollectionBehavior:", JOIN_ALL_SPACES | FULL_SCREEN_AUXILIARY,
              argtypes=[c_ulong])


def exclude_from_capture(widget) -> None:
    """Hide a helper window (scroll toolbar, frame) from screen grabs."""
    SHARING_NONE = 0
    if IS_MAC:
        _send(_ns_window(widget), b"setSharingType:", SHARING_NONE, argtypes=[c_ulong])


def give_back_focus() -> None:
    """Hide this app, as ⌘H does: the app you were in before gets the focus back."""
    if IS_MAC:
        app = _send(objc.objc_getClass(b"NSApplication"), b"sharedApplication", restype=c_void_p)
        _send(app, b"hide:", None, argtypes=[c_void_p])


def _ns_window(widget):
    """On macOS a window id is the NSView. A message to nothing does nothing, so a window of Qt's
    test platform, which has no NSView, is simply left alone."""
    from PySide6.QtGui import QGuiApplication
    if QGuiApplication.platformName() != "cocoa":
        return None
    return _send(int(widget.winId()), b"window", restype=c_void_p)


# --- permissions --------------------------------------------------------

def has_screen_access() -> bool:
    """Without it a screen grab still works, but shows only the wallpaper and the menu bar."""
    return bool(cg.CGPreflightScreenCaptureAccess()) if IS_MAC else True


def request_screen_access() -> None:
    """Puts ClipShot in the list in System Settings, and asks the first time."""
    if IS_MAC:
        cg.CGRequestScreenCaptureAccess()


def can_read_keys() -> bool:
    """Without Input Monitoring an app sees the mouse buttons and the modifier keys, and every
    other key just reads as up."""
    return bool(cg.CGPreflightListenEventAccess()) if IS_MAC else True


def ask_to_read_keys() -> None:
    """Puts ClipShot in the list in System Settings, and asks the first time."""
    if IS_MAC:
        cg.CGRequestListenEventAccess()


def can_post_events() -> bool:
    """Scrolling another app counts as controlling it: System Settings' Accessibility list."""
    return bool(cg.AXIsProcessTrusted()) if IS_MAC else False


def ask_for_accessibility() -> None:
    """macOS's own question, which also puts ClipShot in that list. Once per run."""
    global _asked_accessibility
    if not IS_MAC or _asked_accessibility:
        return
    _asked_accessibility = True
    key, value = _symbol(cg, "kAXTrustedCheckOptionPrompt"), _symbol(cf, "kCFBooleanTrue")
    options = cf.CFDictionaryCreate(None, byref(key), byref(value), 1,
                                    byref(_symbol(cf, "kCFTypeDictionaryKeyCallBacks")),
                                    byref(_symbol(cf, "kCFTypeDictionaryValueCallBacks")))
    cg.AXIsProcessTrustedWithOptions(options)
    cf.CFRelease(options)


def open_privacy_settings(pane: str) -> None:
    """pane: "ScreenCapture", "Accessibility" or "ListenEvent"."""
    if IS_MAC:
        subprocess.Popen(["open", PRIVACY_PANE + pane])


# --- scrolling ----------------------------------------------------------

def scroll_wheel_at(x: int, y: int, notches: int) -> None:
    """Move the cursor to (x, y) in points and scroll; negative notches scroll down."""
    LINE_UNITS, ONE_WHEEL, HID_TAP = 1, 1, 0
    LINES_PER_NOTCH = 3
    if IS_MAC:
        cg.CGWarpMouseCursorPosition(_Point(x, y))
        event = cg.CGEventCreateScrollWheelEvent(None, LINE_UNITS, ONE_WHEEL,
                                                 notches * LINES_PER_NOTCH)
        if event:
            cg.CGEventPost(HID_TAP, event)
            cf.CFRelease(event)


# --- keyboard -----------------------------------------------------------

def key_chars() -> dict[int, tuple[str, str]]:
    """Key code -> what the current layout types there, without and with Shift. Only from the
    main thread: macOS ends a program that asks for the layout on another one."""
    NO_DEAD_KEYS, DISPLAY = 1, 3
    SHIFT_FOR_TRANSLATE = SHIFT >> 8
    out = {code: (name.lower(), "") for code, name in ANSI_KEYS.items()}
    if not IS_MAC:
        return out
    source = carbon.TISCopyCurrentKeyboardLayoutInputSource()
    if not source:
        return out
    try:
        data = carbon.TISGetInputSourceProperty(source, _symbol(carbon, "kTISPropertyUnicodeKeyLayoutData"))
        layout = cf.CFDataGetBytePtr(data) if data else None
        if not layout:          # some input methods (Chinese, ...) have no layout of their own
            return out
        kind = carbon.LMGetKbdType()
        chars = (c_uint16 * 4)()
        for code in ANSI_KEYS:
            typed = []
            for mods in (0, SHIFT_FOR_TRANSLATE):
                dead, length = c_uint32(0), c_ulong(0)
                failed = carbon.UCKeyTranslate(layout, code, DISPLAY, mods, kind, NO_DEAD_KEYS,
                                               byref(dead), 4, byref(length), chars)
                typed.append("" if failed else "".join(map(chr, chars[:length.value])))
            if typed[0].strip():
                out[code] = (typed[0], typed[1])
    finally:
        cf.CFRelease(source)
    return out


def parse_hotkey(text: str, chars: dict[int, tuple[str, str]] | None = None) -> tuple[int, int] | None:
    """'Ctrl+Shift+S' -> (Carbon modifiers, key code). None if unsupported. As everywhere in Qt
    on macOS, "Ctrl" is the Command key and "Meta" is Control."""
    if not text:
        return None
    if chars is None:
        chars = key_chars()
    mods, code = 0, None
    # a plain split would lose the key in "Ctrl++"
    parts = [p.strip() for p in text.replace("++", "+Plus").split("+") if p.strip()]
    for p in parts:
        low = p.lower()
        if low in ("ctrl", "cmd", "command"):
            mods |= CMD
        elif low == "shift":
            mods |= SHIFT
        elif low in ("alt", "option"):
            mods |= OPTION
        elif low in ("meta", "control"):
            mods |= CONTROL
        elif p in QT_KEYS:
            code = QT_KEYS[p]
        else:
            code = _code_of("+" if p == "Plus" else p, chars)
            if code is None:
                return None
    return (mods, code) if code is not None else None


def _code_of(char: str, chars: dict[int, tuple[str, str]]) -> int | None:
    for code, (plain, _shifted) in chars.items():
        if plain.lower() == char.lower():
            return code
    for code, (_plain, shifted) in chars.items():
        if shifted and shifted.lower() == char.lower():      # Qt may call Shift+1 "Shift+!"
            return code
    return None


class Hotkeys:
    """Carbon's hotkeys need no permission, unlike watching the keyboard. They arrive through
    the main thread's event loop, which is Qt's, so there is no thread of their own here."""
    PRESSED = 5

    def __init__(self, bindings: dict[int, str], callback) -> None:
        self.bindings = bindings
        self.callback = callback
        self.failed: list[str] = []
        self._refs: list[c_void_p] = []
        self._handler_ref = c_void_p()
        self._on_event = _HANDLER(self._event)     # kept: Carbon holds on to this function

    def start_and_wait(self) -> list[str]:
        target = carbon.GetApplicationEventTarget()
        spec = _EventType(_fourcc(b"keyb"), self.PRESSED)
        carbon.InstallEventHandler(target, self._on_event, 1, byref(spec), None,
                                   byref(self._handler_ref))
        chars = key_chars()
        signature = _fourcc(b"ClSh")
        for hid, text in self.bindings.items():
            parsed = parse_hotkey(text, chars)
            ref = c_void_p()
            if parsed and carbon.RegisterEventHotKey(parsed[1], parsed[0], _HotKeyId(signature, hid),
                                                     target, 0, byref(ref)) == 0:
                self._refs.append(ref)
            elif text:
                self.failed.append(text)
        return self.failed

    def _event(self, _call, event, _data) -> int:
        hot = _HotKeyId()
        found = carbon.GetEventParameter(event, _fourcc(b"----"), _fourcc(b"hkid"), None,
                                         sizeof(hot), None, byref(hot))
        if found == 0:
            self.callback(int(hot.id))
        return 0

    def stop(self) -> None:
        for ref in self._refs:
            carbon.UnregisterEventHotKey(ref)
        self._refs.clear()
        if self._handler_ref:
            carbon.RemoveEventHandler(self._handler_ref)
            self._handler_ref = c_void_p()


def key_text(text: str) -> str:
    """Key names in tooltips the way a Mac writes them: 'Save (Ctrl+S)' -> 'Save (⌘S)'."""
    if not IS_MAC:
        return text
    for name, symbol in (("Ctrl+", "⌘"), ("Meta+", "⌃"), ("Alt+", "⌥"), ("Shift+", "⇧")):
        text = text.replace(name, symbol)
    return text.replace("Ctrl", "⌘")


# for inputs.py: state of the whole desktop, whichever app has the focus
def button_down(button: int) -> bool:
    return cg.CGEventSourceButtonState(_COMBINED, button)


def key_down(code: int) -> bool:
    return cg.CGEventSourceKeyState(_COMBINED, code)


def seconds_since_input() -> float:
    ANY_INPUT = 0xFFFFFFFF
    return cg.CGEventSourceSecondsSinceLastEventType(_COMBINED, ANY_INPUT)


def cursor_position() -> tuple[int, int]:
    event = cg.CGEventCreate(None)
    p = cg.CGEventGetLocation(event)
    cf.CFRelease(event)
    return round(p.x), round(p.y)


_COMBINED = 0       # kCGEventSourceStateCombinedSessionState
