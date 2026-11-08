"""Windows-specific helpers via ctypes: window enumeration, global hotkeys,
synthetic mouse wheel and excluding our own helper windows from captures.

Every function is a safe no-op on other platforms.
"""
from __future__ import annotations

import sys
import threading
from dataclasses import dataclass, field

IS_WIN = sys.platform == "win32"

if IS_WIN:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi")
    kernel32 = ctypes.WinDLL("kernel32")

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                         ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD),
                    ("szDevice", wintypes.WCHAR * 32)]

    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]
    user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.c_void_p, MONITORENUMPROC,
                                           wintypes.LPARAM]
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFOEXW)]
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                   wintypes.UINT, wintypes.UINT]
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM,
                                          wintypes.LPARAM]
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.mouse_event.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.DWORD, ctypes.c_void_p]
    dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p,
                                             wintypes.DWORD]

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
WDA_EXCLUDEFROMCAPTURE = 0x11
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
MOUSEEVENTF_WHEEL = 0x0800


@dataclass
class WinInfo:
    """A window rectangle in physical (device) pixels, virtual-desktop coordinates."""
    rect: tuple[int, int, int, int]  # left, top, right, bottom
    title: str = ""
    children: list[tuple[int, int, int, int]] = field(default_factory=list)


def _rect_tuple(r) -> tuple[int, int, int, int]:
    return (r.left, r.top, r.right, r.bottom)


def _window_rect(hwnd) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r),
                                    ctypes.sizeof(r)) != 0:
        user32.GetWindowRect(hwnd, ctypes.byref(r))
    return _rect_tuple(r)


def _is_cloaked(hwnd) -> bool:
    cloaked = wintypes.DWORD(0)
    dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked),
                                 ctypes.sizeof(cloaked))
    return cloaked.value != 0


def list_windows(max_children: int = 400) -> list[WinInfo]:
    """Visible top-level windows in z-order (topmost first), with child controls."""
    if not IS_WIN:
        return []
    result: list[WinInfo] = []

    def on_child(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd) and len(children) < max_children:
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            if r.right - r.left > 4 and r.bottom - r.top > 4:
                children.append(_rect_tuple(r))
        return True

    def on_window(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd) or _is_cloaked(hwnd):
            return True
        ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if ex & WS_EX_TRANSPARENT:
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        if not title and ex & (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE):
            return True
        rect = _window_rect(hwnd)
        if rect[2] - rect[0] < 8 or rect[3] - rect[1] < 8:
            return True
        children.clear()
        user32.EnumChildWindows(hwnd, child_cb, 0)
        result.append(WinInfo(rect, title, list(children)))
        return True

    children: list[tuple[int, int, int, int]] = []
    child_cb = WNDENUMPROC(on_child)
    user32.EnumWindows(WNDENUMPROC(on_window), 0)
    return result


def monitor_origins() -> dict[str, tuple[int, int]]:
    """Map monitor device name (e.g. \\\\.\\DISPLAY1) to its physical top-left corner."""
    if not IS_WIN:
        return {}
    out: dict[str, tuple[int, int]] = {}

    def cb(hmon, _hdc, _rect, _lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            out[info.szDevice] = (info.rcMonitor.left, info.rcMonitor.top)
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    return out


def exclude_from_capture(widget) -> None:
    """Hide a helper window (scroll toolbar, frame) from screen grabs (Win10 2004+)."""
    if IS_WIN:
        user32.SetWindowDisplayAffinity(int(widget.winId()), WDA_EXCLUDEFROMCAPTURE)


def scroll_wheel_at(x: int, y: int, notches: int) -> None:
    """Move the cursor to physical (x, y) and scroll; negative notches scroll down."""
    if IS_WIN:
        user32.SetCursorPos(x, y)
        user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, ctypes.c_uint32(notches * 120).value, None)


RUNNING_MUTEX = "ClipShotRunning"   # installer\clipshot.iss looks for it
_running_mutex = None


def mark_running() -> None:
    """A named mutex that lives as long as this process, so the installer and uninstaller can
    tell that ClipShot is running (in this Windows session) and wait until it has quit."""
    global _running_mutex
    if IS_WIN and _running_mutex is None:
        _running_mutex = kernel32.CreateMutexW(None, False, RUNNING_MUTEX)


# --- global hotkeys -----------------------------------------------------

_QT_TO_VK = {
    "Print": 0x2C, "Pause": 0x13, "Insert": 0x2D, "Del": 0x2E, "Delete": 0x2E,
    "Home": 0x24, "End": 0x23, "PgUp": 0x21, "PgDown": 0x22, "Space": 0x20,
    "Esc": 0x1B, "Tab": 0x09, "Ins": 0x2D, "ScrollLock": 0x91,
}


def parse_hotkey(text: str) -> tuple[int, int] | None:
    """'Ctrl+Shift+S' -> (modifiers, virtual key). None if unsupported."""
    if not text:
        return None
    parts = [p.strip() for p in text.split("+") if p.strip()]
    mods, vk = 0, None
    for p in parts:
        low = p.lower()
        if low in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif low == "shift":
            mods |= MOD_SHIFT
        elif low == "alt":
            mods |= MOD_ALT
        elif low in ("meta", "win"):
            mods |= MOD_WIN
        elif p in _QT_TO_VK:
            vk = _QT_TO_VK[p]
        elif len(p) == 1 and p.isalnum():
            vk = ord(p.upper())
        elif low.startswith("f") and low[1:].isdigit() and 1 <= int(low[1:]) <= 24:
            vk = 0x70 + int(low[1:]) - 1
        else:
            return None
    return (mods, vk) if vk is not None else None


class HotkeyThread(threading.Thread):
    """Owns a Win32 message loop that receives WM_HOTKEY for registered combos."""

    def __init__(self, bindings: dict[int, str], callback) -> None:
        super().__init__(daemon=True, name="hotkeys")
        self.bindings = bindings
        self.callback = callback
        self.failed: list[str] = []
        self._ready = threading.Event()
        self._tid = 0

    def start_and_wait(self) -> list[str]:
        self.start()
        self._ready.wait(2.0)
        return self.failed

    def run(self) -> None:
        self._tid = kernel32.GetCurrentThreadId()
        registered = []
        for hid, text in self.bindings.items():
            parsed = parse_hotkey(text)
            if parsed and user32.RegisterHotKey(None, hid, parsed[0] | MOD_NOREPEAT, parsed[1]):
                registered.append(hid)
            elif text:
                self.failed.append(text)
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                self.callback(int(msg.wParam))
        for hid in registered:
            user32.UnregisterHotKey(None, hid)

    def stop(self) -> None:
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self.join(1.0)
