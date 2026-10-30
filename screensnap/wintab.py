"""Pen pressure through Wintab, for tablets whose driver has Windows Ink turned off.

Qt 6 reads pens only through Windows Ink. With Windows Ink off, a Wacom driver moves the
mouse pointer itself and reports pressure only through Wintab (wintab32.dll, installed with
the driver), the interface Photoshop and Krita use. ScreenSnap opens a Wintab context and
pairs the newest pen sample's pressure with each mouse event while drawing.
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass

LCNAMELEN = 40
WTI_DEFSYSCTX = 4
WTI_DEVICES = 100
DVC_NAME = 1
DVC_NPRESSURE = 15
CXO_SYSTEM = 0x0001
PK_STATUS, PK_TIME, PK_CURSOR, PK_BUTTONS = 0x0002, 0x0004, 0x0020, 0x0040
PK_X, PK_Y, PK_NORMAL_PRESSURE = 0x0080, 0x0100, 0x0400
PACKETDATA = PK_STATUS | PK_TIME | PK_CURSOR | PK_BUTTONS | PK_X | PK_Y | PK_NORMAL_PRESSURE
TPS_PROXIMITY = 0x0001        # the pen has left the tablet's range
TPS_INVERT = 0x0010           # the eraser end is in use
FRESH_MS = 250                # a sample older than this doesn't belong to the current event


class LOGCONTEXTW(ctypes.Structure):
    _fields_ = [("lcName", wintypes.WCHAR * LCNAMELEN), ("lcOptions", wintypes.UINT),
                ("lcStatus", wintypes.UINT), ("lcLocks", wintypes.UINT),
                ("lcMsgBase", wintypes.UINT), ("lcDevice", wintypes.UINT),
                ("lcPktRate", wintypes.UINT), ("lcPktData", wintypes.DWORD),
                ("lcPktMode", wintypes.DWORD), ("lcMoveMask", wintypes.DWORD),
                ("lcBtnDnMask", wintypes.DWORD), ("lcBtnUpMask", wintypes.DWORD),
                ("lcInOrgX", wintypes.LONG), ("lcInOrgY", wintypes.LONG),
                ("lcInOrgZ", wintypes.LONG), ("lcInExtX", wintypes.LONG),
                ("lcInExtY", wintypes.LONG), ("lcInExtZ", wintypes.LONG),
                ("lcOutOrgX", wintypes.LONG), ("lcOutOrgY", wintypes.LONG),
                ("lcOutOrgZ", wintypes.LONG), ("lcOutExtX", wintypes.LONG),
                ("lcOutExtY", wintypes.LONG), ("lcOutExtZ", wintypes.LONG),
                ("lcSensX", wintypes.DWORD), ("lcSensY", wintypes.DWORD),
                ("lcSensZ", wintypes.DWORD), ("lcSysMode", wintypes.BOOL),
                ("lcSysOrgX", ctypes.c_int), ("lcSysOrgY", ctypes.c_int),
                ("lcSysExtX", ctypes.c_int), ("lcSysExtY", ctypes.c_int),
                ("lcSysSensX", wintypes.DWORD), ("lcSysSensY", wintypes.DWORD)]


class AXIS(ctypes.Structure):
    _fields_ = [("axMin", wintypes.LONG), ("axMax", wintypes.LONG),
                ("axUnits", wintypes.UINT), ("axResolution", wintypes.DWORD)]


class PACKET(ctypes.Structure):
    # fields in the order of their PK_ bits, as Wintab lays packets out
    _fields_ = [("pkStatus", wintypes.UINT), ("pkTime", wintypes.DWORD),
                ("pkCursor", wintypes.UINT), ("pkButtons", wintypes.DWORD),
                ("pkX", wintypes.LONG), ("pkY", wintypes.LONG),
                ("pkNormalPressure", wintypes.UINT)]


@dataclass
class Sample:
    pressure: float       # 0..1
    time: int             # ms, the driver's own clock
    touching: bool
    eraser: bool
    in_range: bool


def _load():
    if sys.platform != "win32":
        return None
    try:
        dll = ctypes.WinDLL("wintab32.dll")
    except OSError:
        return None
    dll.WTInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
    dll.WTInfoW.restype = wintypes.UINT
    dll.WTOpenW.argtypes = [wintypes.HWND, ctypes.POINTER(LOGCONTEXTW), wintypes.BOOL]
    dll.WTOpenW.restype = ctypes.c_void_p
    dll.WTClose.argtypes = [ctypes.c_void_p]
    dll.WTClose.restype = wintypes.BOOL
    dll.WTPacketsGet.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    dll.WTPacketsGet.restype = ctypes.c_int
    dll.WTOverlap.argtypes = [ctypes.c_void_p, wintypes.BOOL]
    dll.WTOverlap.restype = wintypes.BOOL
    dll.WTQueueSizeSet.argtypes = [ctypes.c_void_p, ctypes.c_int]
    dll.WTQueueSizeSet.restype = wintypes.BOOL
    return dll


_dll = None
_loaded = False


def dll():
    global _dll, _loaded
    if not _loaded:
        _dll, _loaded = _load(), True
    return _dll


def device_name() -> str | None:
    """The tablet the Wintab driver reports, or None without a Wintab driver."""
    lib = dll()
    if lib is None:
        return None
    try:
        size = lib.WTInfoW(WTI_DEVICES, DVC_NAME, None)
        if not size:
            return "Wintab tablet"
        buf = ctypes.create_string_buffer(size + 2)
        lib.WTInfoW(WTI_DEVICES, DVC_NAME, buf)
        return ctypes.wstring_at(buf).strip() or "Wintab tablet"
    except OSError:
        return None


class Reader:
    """An open Wintab context on one window. poll() often (every mouse event) so the
    driver's small packet queue never fills up and drops the newest samples."""

    def __init__(self, lib, ctx, p_min: int, p_max: int) -> None:
        self._lib, self._ctx = lib, ctx
        self._p_min, self._p_span = p_min, max(1, p_max - p_min)
        self._buf = (PACKET * 64)()
        self.last: Sample | None = None
        self._last_new = 0.0          # when a packet last arrived, on our own clock

    @classmethod
    def open(cls, hwnd: int) -> "Reader | None":
        lib = dll()
        if lib is None:
            return None
        try:
            lc = LOGCONTEXTW()
            if not lib.WTInfoW(WTI_DEFSYSCTX, 0, ctypes.byref(lc)):
                return None
            lc.lcName = "ScreenSnap"
            lc.lcOptions |= CXO_SYSTEM            # the driver keeps moving the pointer
            lc.lcPktData = PACKETDATA
            lc.lcPktMode = 0                      # absolute values
            lc.lcMoveMask = PACKETDATA
            lc.lcBtnUpMask = lc.lcBtnDnMask
            ctx = lib.WTOpenW(hwnd, ctypes.byref(lc), True)
            if not ctx:
                return None
            for size in (256, 128, 64, 32):
                if lib.WTQueueSizeSet(ctx, size):
                    break
            axis = AXIS()
            p_min, p_max = 0, 1023
            if lib.WTInfoW(WTI_DEVICES + lc.lcDevice, DVC_NPRESSURE, ctypes.byref(axis)) \
                    and axis.axMax > axis.axMin:
                p_min, p_max = axis.axMin, axis.axMax
            return cls(lib, ctx, p_min, p_max)
        except OSError:
            return None

    def close(self) -> None:
        if self._ctx:
            try:
                self._lib.WTClose(self._ctx)
            except OSError:
                pass
            self._ctx = None

    def to_front(self) -> None:
        """Put our context on top, so it gets the packets while our window is active."""
        if self._ctx:
            try:
                self._lib.WTOverlap(self._ctx, True)
            except OSError:
                pass

    def poll(self) -> Sample | None:
        """Read everything queued; the newest sample (or the previous one if none came)."""
        if not self._ctx:
            return None
        newest = None
        try:
            while True:
                n = self._lib.WTPacketsGet(self._ctx, len(self._buf), self._buf)
                if n <= 0:
                    break
                newest = self._buf[n - 1]
                if n < len(self._buf):
                    break
        except OSError:
            return self.last
        if newest is not None:
            p = min(1.0, max(0.0, (newest.pkNormalPressure - self._p_min) / self._p_span))
            self.last = Sample(pressure=p, time=newest.pkTime,
                               touching=p > 0 or bool(newest.pkButtons & 1),
                               eraser=bool(newest.pkStatus & TPS_INVERT),
                               in_range=not newest.pkStatus & TPS_PROXIMITY)
            self._last_new = time.monotonic()
        return self.last

    def pen_down(self) -> Sample | None:
        """The current sample if the pen (or its eraser) touches the tablet right now; None
        for a real mouse. Judged by our own clock: drivers differ in what pkTime counts."""
        s = self.poll()
        if s is None or not s.touching or not s.in_range:
            return None
        return s if time.monotonic() - self._last_new < FRESH_MS / 1000 else None
