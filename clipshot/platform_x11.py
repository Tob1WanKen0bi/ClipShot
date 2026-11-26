"""X11 (Linux, also through XWayland): the workspace a window is on, which Qt doesn't track.

The window manager marks a window on another workspace as iconic, and Qt then reports it as
minimised. These read what the window manager really has (EWMH properties), so the editor can be
put back where it was after a capture."""
from __future__ import annotations

import contextlib
import ctypes
from ctypes import POINTER, byref, c_char_p, c_int, c_long, c_ubyte, c_ulong, c_void_p

from PySide6.QtGui import QGuiApplication

ALL_WORKSPACES = 0xFFFFFFFF       # _NET_WM_DESKTOP of a window shown on every workspace
_XA_CARDINAL = 6
_lib = None
# a window gone by the time it is asked about: an X error, which Xlib's own handler would
# answer by ending the program
_IGNORE_ERRORS = ctypes.CFUNCTYPE(c_int, c_void_p, c_void_p)(lambda _d, _e: 0)


def active() -> bool:
    return QGuiApplication.platformName() == "xcb"


def _x():
    global _lib
    if _lib is None:
        try:
            x = ctypes.CDLL("libX11.so.6")
        except OSError:
            _lib = False
            return None
        x.XOpenDisplay.argtypes = [c_char_p]
        x.XOpenDisplay.restype = c_void_p
        x.XCloseDisplay.argtypes = [c_void_p]
        x.XSync.argtypes = [c_void_p, c_int]
        x.XDefaultRootWindow.argtypes = [c_void_p]
        x.XDefaultRootWindow.restype = c_ulong
        x.XSetErrorHandler.argtypes = [c_void_p]
        x.XSetErrorHandler.restype = c_void_p
        x.XInternAtom.argtypes = [c_void_p, c_char_p, c_int]
        x.XInternAtom.restype = c_ulong
        x.XFree.argtypes = [c_void_p]
        x.XGetWindowProperty.argtypes = [c_void_p, c_ulong, c_ulong, c_long, c_long, c_int,
                                         c_ulong, POINTER(c_ulong), POINTER(c_int),
                                         POINTER(c_ulong), POINTER(c_ulong),
                                         POINTER(POINTER(c_ubyte))]
        x.XChangeProperty.argtypes = [c_void_p, c_ulong, c_ulong, c_ulong, c_int, c_int,
                                      c_void_p, c_int]
        _lib = x
    return _lib or None


@contextlib.contextmanager
def _display():
    """A connection of its own: Qt's goes through xcb, which Xlib can't share from here."""
    x = _x()
    d = x.XOpenDisplay(None) if x else None
    if not d:
        yield None, None
        return
    old = x.XSetErrorHandler(ctypes.cast(_IGNORE_ERRORS, c_void_p))
    try:
        yield x, d
    finally:
        x.XSync(d, 0)
        x.XSetErrorHandler(old)
        x.XCloseDisplay(d)


def _longs(x, d, win: int, name: bytes) -> list[int]:
    typ, fmt, n, after = c_ulong(), c_int(), c_ulong(), c_ulong()
    data = POINTER(c_ubyte)()
    if x.XGetWindowProperty(d, win, x.XInternAtom(d, name, 0), 0, 64, 0, 0, byref(typ),
                            byref(fmt), byref(n), byref(after), byref(data)) != 0 or not data:
        return []
    try:
        # format 32 arrives as C longs, whatever their size
        return list(ctypes.cast(data, POINTER(c_ulong))[:n.value]) if fmt.value == 32 else []
    finally:
        x.XFree(data)


def workspace(win: int) -> tuple[int, bool] | None:
    """(the workspace the window is on, whether it is really minimised there), or None if the
    window manager doesn't say."""
    with _display() as (x, d):
        if d is None:
            return None
        desk = _longs(x, d, win, b"_NET_WM_DESKTOP")
        if not desk:
            return None
        hidden = x.XInternAtom(d, b"_NET_WM_STATE_HIDDEN", 0)
        return desk[0] & 0xFFFFFFFF, hidden in _longs(x, d, win, b"_NET_WM_STATE")


def current_workspace() -> int | None:
    with _display() as (x, d):
        if d is None:
            return None
        cur = _longs(x, d, x.XDefaultRootWindow(d), b"_NET_CURRENT_DESKTOP")
        return cur[0] & 0xFFFFFFFF if cur else None


def ask_for_workspace(win: int, desk: int) -> None:
    """For a window that isn't shown: the workspace the window manager puts it on when it is
    shown again (EWMH lets a window ask for one before it's mapped)."""
    with _display() as (x, d):
        if d is None:
            return
        value = (c_ulong * 1)(desk)
        x.XChangeProperty(d, win, x.XInternAtom(d, b"_NET_WM_DESKTOP", 0), _XA_CARDINAL, 32,
                          0, value, 1)            # 0: PropModeReplace
