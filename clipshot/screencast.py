"""The screen's picture under Wayland, where apps can't read the screen themselves.

The desktop's ScreenCast portal (org.freedesktop.portal.ScreenCast) asks which screen to share and
then sends its picture as a PipeWire stream. ScreenCast gets both, in a thread of its own, and
keeps the newest frame of the chosen area; Feed hands the frames to ffmpeg at an even pace.

Both libraries are used directly: PySide's QtDBus can't send the unsigned numbers this portal
insists on, and Qt's own screen capture leaves the mouse pointer out of the picture and asks for
the screen every time. The desktop's portal needs both libraries itself, so they are there.
"""
from __future__ import annotations

import ctypes
import os
import struct
import threading
import time
from ctypes import POINTER, byref, c_char_p, c_int, c_int32, c_int64, c_uint32, c_uint64, c_void_p

import numpy as np
from PySide6.QtCore import QObject, QRect, Signal

PORTAL = "org.freedesktop.portal.Desktop"
DESKTOP = "/org/freedesktop/portal/desktop"
SCREENCAST = "org.freedesktop.portal.ScreenCast"
SESSION = "org.freedesktop.portal.Session"
REQUEST = "org.freedesktop.portal.Request"
MONITOR, CURSOR_IN_PICTURE, UNTIL_REVOKED = 1, 2, 2      # source type, cursor mode, persist mode
FIRST_FRAME_S = 10             # how long the first picture may take once the desktop shares


class CastError(Exception):
    pass


# ---------------------------------------------------------------- D-Bus
_Iter = c_uint64 * 16             # a DBusMessageIter, which is smaller


class _DBusError(ctypes.Structure):
    _fields_ = [("name", c_char_p), ("message", c_char_p), ("flags", c_uint32), ("pad", c_void_p)]


def _libdbus():
    d = ctypes.CDLL("libdbus-1.so.3")
    it, p, s = POINTER(_Iter), c_void_p, c_char_p
    for name, result, *args in (
            ("dbus_error_init", None, p), ("dbus_error_free", None, p),
            ("dbus_bus_get_private", p, c_int, p), ("dbus_bus_get_unique_name", s, p),
            ("dbus_bus_add_match", None, p, s, p),
            ("dbus_connection_set_exit_on_disconnect", None, p, c_uint32),
            ("dbus_connection_send_with_reply_and_block", p, p, p, c_int, p),
            ("dbus_connection_read_write", c_uint32, p, c_int),
            ("dbus_connection_pop_message", p, p),
            ("dbus_connection_close", None, p), ("dbus_connection_unref", None, p),
            ("dbus_message_new_method_call", p, s, s, s, s), ("dbus_message_unref", None, p),
            ("dbus_message_get_path", s, p), ("dbus_message_get_interface", s, p),
            ("dbus_message_get_member", s, p),
            ("dbus_message_iter_init", c_uint32, p, it),
            ("dbus_message_iter_init_append", None, p, it),
            ("dbus_message_iter_append_basic", c_uint32, it, c_int, p),
            ("dbus_message_iter_open_container", c_uint32, it, c_int, s, it),
            ("dbus_message_iter_close_container", c_uint32, it, it),
            ("dbus_message_iter_get_arg_type", c_int, it),
            ("dbus_message_iter_get_basic", None, it, p),
            ("dbus_message_iter_recurse", None, it, it), ("dbus_message_iter_next", c_uint32, it)):
        f = getattr(d, name)
        f.restype, f.argtypes = result, args
    return d


class Bus:
    """The desktop's portal, over a D-Bus connection of its own. Values to send come with their
    D-Bus type: ("u", 1). A portal session lives as long as the connection that made it."""

    def __init__(self) -> None:
        try:
            self._d = _libdbus()
        except OSError as err:
            raise CastError(str(err)) from None
        self._error = _DBusError()
        self._d.dbus_error_init(byref(self._error))
        self._conn = self._d.dbus_bus_get_private(0, byref(self._error))      # 0: the session bus
        if not self._conn:
            raise CastError(self._take_error())
        self._d.dbus_connection_set_exit_on_disconnect(self._conn, 0)
        self._sender = self._d.dbus_bus_get_unique_name(self._conn).decode()[1:].replace(".", "_")
        self._requests = 0
        self._d.dbus_bus_add_match(self._conn, f"type='signal',sender='{PORTAL}'".encode(),
                                   byref(self._error))

    def close(self) -> None:
        if self._conn:
            self._d.dbus_connection_close(self._conn)
            self._d.dbus_connection_unref(self._conn)
            self._conn = None

    def _take_error(self) -> str:
        text = (self._error.message or b"no session bus").decode(errors="replace")
        self._d.dbus_error_free(byref(self._error))
        return text

    # --- values
    def _append(self, it, kind: str, value) -> None:
        d, sub = self._d, _Iter()
        if kind == "a{sv}":
            d.dbus_message_iter_open_container(it, ord("a"), b"{sv}", sub)
            for key, (inner, item) in value.items():
                entry, variant = _Iter(), _Iter()
                d.dbus_message_iter_open_container(sub, ord("e"), None, entry)
                self._append(entry, "s", key)
                d.dbus_message_iter_open_container(entry, ord("v"), inner.encode(), variant)
                self._append(variant, inner, item)
                d.dbus_message_iter_close_container(entry, variant)
                d.dbus_message_iter_close_container(sub, entry)
            d.dbus_message_iter_close_container(it, sub)
        else:
            raw = c_char_p(value.encode()) if kind in "so" else c_uint32(int(value))     # u, b
            d.dbus_message_iter_append_basic(it, ord(kind), byref(raw))

    def _read(self, it) -> list:
        """What is left in a message, or in a container of one."""
        d, values = self._d, []
        while kind := d.dbus_message_iter_get_arg_type(it):
            k = chr(kind)
            if k in "arve":
                sub = _Iter()
                d.dbus_message_iter_recurse(it, sub)
                if k == "a" and chr(d.dbus_message_iter_get_arg_type(sub) or 32) == "e":
                    values.append(dict(self._read(sub)))
                else:
                    inner = self._read(sub)
                    values.append(inner[0] if k == "v" else tuple(inner) if k in "re" else inner)
            else:
                raw = (c_char_p if k in "sog" else c_int32 if k in "ih" else c_uint32 if k in "ub"
                       else c_uint64)()
                d.dbus_message_iter_get_basic(it, byref(raw))
                values.append(raw.value.decode(errors="replace") if k in "sog" else raw.value)
            d.dbus_message_iter_next(it)
        return values

    def _arguments(self, message) -> list:
        it = _Iter()
        return self._read(it) if self._d.dbus_message_iter_init(message, it) else []

    # --- messages
    def call(self, path: str, interface: str, method: str, *args) -> list:
        message = self._d.dbus_message_new_method_call(PORTAL.encode(), path.encode(),
                                                       interface.encode(), method.encode())
        it = _Iter()
        self._d.dbus_message_iter_init_append(message, it)
        for kind, value in args:
            self._append(it, kind, value)
        reply = self._d.dbus_connection_send_with_reply_and_block(self._conn, message, 25_000,
                                                                  byref(self._error))
        self._d.dbus_message_unref(message)
        if not reply:
            raise CastError(self._take_error())
        values = self._arguments(reply)
        self._d.dbus_message_unref(reply)
        return values

    def signals(self, wait_ms: int) -> list[tuple[str, str, str, list]]:
        """The portal's signals so far: (path, interface, name, arguments)."""
        if not self._d.dbus_connection_read_write(self._conn, wait_ms):
            raise CastError("The connection to the desktop was lost.")
        out = []
        while message := self._d.dbus_connection_pop_message(self._conn):
            where = [(get(message) or b"").decode() for get in
                     (self._d.dbus_message_get_path, self._d.dbus_message_get_interface,
                      self._d.dbus_message_get_member)]
            out.append((*where, self._arguments(message)))
            self._d.dbus_message_unref(message)
        return out

    def request(self, method: str, *args, cancelled: threading.Event, **options) -> dict | None:
        """A ScreenCast method the portal answers once it has asked the person. None if they said
        no, or `cancelled` was set meanwhile."""
        self._requests += 1
        token = f"clipshot{os.getpid()}_{self._requests}"
        path = f"{DESKTOP}/request/{self._sender}/{token}"
        self.call(DESKTOP, SCREENCAST, method, *args,
                  ("a{sv}", {"handle_token": ("s", token), **options}))
        while not cancelled.is_set():
            for where, interface, name, values in self.signals(100):
                if (where, interface, name) == (path, REQUEST, "Response"):
                    code, results = values
                    if code > 1:             # 1: cancelled by the person
                        raise CastError("The desktop ended the request to share the screen.")
                    return results if code == 0 else None
        try:
            self.call(path, REQUEST, "Close")         # takes the desktop's window away
        except CastError:
            pass
        return None


def unavailable() -> str | None:
    """Why this desktop can't be recorded under Wayland, or None if it can."""
    try:
        _libpipewire()
    except OSError:
        return "PipeWire (libpipewire-0.3) isn't installed."
    try:
        bus = Bus()
    except CastError as err:
        return str(err)
    try:
        types, = bus.call(DESKTOP, "org.freedesktop.DBus.Properties", "Get", ("s", SCREENCAST),
                          ("s", "AvailableSourceTypes"))
        return None if types & MONITOR else "The desktop's portal can't share a screen."
    except CastError:
        return "This desktop has no portal for sharing the screen (xdg-desktop-portal)."
    finally:
        bus.close()


# ---------------------------------------------------------------- PipeWire
class _Chunk(ctypes.Structure):
    _fields_ = [("offset", c_uint32), ("size", c_uint32), ("stride", c_int32), ("flags", c_int32)]


class _Data(ctypes.Structure):
    _fields_ = [("type", c_uint32), ("flags", c_uint32), ("fd", c_int64), ("mapoffset", c_uint32),
                ("maxsize", c_uint32), ("data", c_void_p), ("chunk", POINTER(_Chunk))]


class _SpaBuffer(ctypes.Structure):
    _fields_ = [("n_metas", c_uint32), ("n_datas", c_uint32), ("metas", c_void_p),
                ("datas", POINTER(_Data))]


class _Buffer(ctypes.Structure):
    _fields_ = [("buffer", POINTER(_SpaBuffer)), ("user_data", c_void_p), ("size", c_uint64)]


_STATE_CHANGED = ctypes.CFUNCTYPE(None, c_void_p, c_int, c_int, c_char_p)
_PARAM_CHANGED = ctypes.CFUNCTYPE(None, c_void_p, c_uint32, c_void_p)
_PROCESS = ctypes.CFUNCTYPE(None, c_void_p)


class _Events(ctypes.Structure):
    _fields_ = [("version", c_uint32), ("destroy", c_void_p), ("state_changed", _STATE_CHANGED),
                ("control_info", c_void_p), ("io_changed", c_void_p),
                ("param_changed", _PARAM_CHANGED), ("add_buffer", c_void_p),
                ("remove_buffer", c_void_p), ("process", _PROCESS), ("drained", c_void_p),
                ("command", c_void_p), ("trigger_done", c_void_p)]


def _libpipewire():
    pw = ctypes.CDLL("libpipewire-0.3.so.0")
    p, s = c_void_p, c_char_p
    for name, result, *args in (
            ("pw_init", None, p, p), ("pw_thread_loop_new", p, s, p),
            ("pw_thread_loop_get_loop", p, p), ("pw_thread_loop_start", c_int, p),
            ("pw_thread_loop_stop", None, p), ("pw_thread_loop_destroy", None, p),
            ("pw_thread_loop_lock", None, p), ("pw_thread_loop_unlock", None, p),
            ("pw_context_new", p, p, p, ctypes.c_size_t), ("pw_context_destroy", None, p),
            ("pw_context_connect_fd", p, p, c_int, p, ctypes.c_size_t),
            ("pw_core_disconnect", c_int, p), ("pw_properties_new_string", p, s),
            ("pw_stream_new", p, p, s, p), ("pw_stream_destroy", None, p),
            ("pw_stream_add_listener", None, p, p, p, p),
            ("pw_stream_connect", c_int, p, c_int, c_uint32, c_int, p, c_uint32),
            ("pw_stream_update_params", c_int, p, p, c_uint32),
            ("pw_stream_dequeue_buffer", POINTER(_Buffer), p),
            ("pw_stream_queue_buffer", c_int, p, POINTER(_Buffer))):
        f = getattr(pw, name)
        f.restype, f.argtypes = result, args
    return pw


# What a stream can look like is described in "pods": a size, a type and the value, each padded
# to 8 bytes. The numbers are SPA's (spa/utils/type.h, spa/param/format.h, spa/param/video/raw.h).
ID, INT, RECTANGLE, FRACTION, OBJECT, CHOICE = 3, 4, 10, 11, 15, 19
RANGE, ENUM, FLAGS = 1, 3, 4
PARAM_ENUM_FORMAT, PARAM_FORMAT, PARAM_BUFFERS = 3, 4, 5
OBJECT_FORMAT, OBJECT_BUFFERS = 0x40003, 0x40004
MEDIA_TYPE, MEDIA_SUBTYPE, VIDEO_FORMAT, VIDEO_SIZE, VIDEO_RATE = 1, 2, 0x20001, 0x20003, 0x20004
BUFFERS_DATA_TYPE = 6
PIXELS = {8: "bgr0", 7: "rgb0", 12: "bgr0", 11: "rgb0"}     # BGRx, RGBx, BGRA, RGBA as ffmpeg names them
CORRUPTED = 1                                               # a chunk's flag


def _pod(kind: int, body: bytes) -> bytes:
    return struct.pack("<II", len(body), kind) + body + b"\0" * (-len(body) % 8)


def _choice(choice: int, kind: int, *values: bytes) -> bytes:
    """One of several values; the first is the preferred one."""
    return _pod(CHOICE, struct.pack("<IIII", choice, 0, len(values[0]), kind) + b"".join(values))


def _object(kind: int, param: int, properties: dict[int, bytes]) -> bytes:
    return _pod(OBJECT, struct.pack("<II", kind, param)
                + b"".join(struct.pack("<II", key, 0) + value for key, value in properties.items()))


def _u32(*numbers: int) -> bytes:
    return struct.pack(f"<{len(numbers)}I", *numbers)


def _formats() -> bytes:
    return _object(OBJECT_FORMAT, PARAM_ENUM_FORMAT, {
        MEDIA_TYPE: _pod(ID, _u32(2)), MEDIA_SUBTYPE: _pod(ID, _u32(1)),             # video, raw
        VIDEO_FORMAT: _choice(ENUM, ID, _u32(next(iter(PIXELS))), *map(_u32, PIXELS)),
        VIDEO_SIZE: _choice(RANGE, RECTANGLE, _u32(1920, 1080), _u32(1, 1), _u32(16384, 16384)),
        # 0: frames come when something on the screen changes
        VIDEO_RATE: _choice(RANGE, FRACTION, _u32(60, 1), _u32(0, 1), _u32(360, 1))})


def _plain_memory() -> bytes:
    """Frames in memory this program can read, not on the graphics card."""
    return _object(OBJECT_BUFFERS, PARAM_BUFFERS, {
        BUFFERS_DATA_TYPE: _choice(FLAGS, INT, _u32(1 << 1 | 1 << 2))})              # MemPtr, MemFd


def _properties(address: int) -> dict[int, tuple[int, ...]]:
    """An object pod's properties as plain numbers: {key: numbers}."""
    size, kind = struct.unpack("<II", ctypes.string_at(address, 8))
    if kind != OBJECT:
        return {}
    raw, at, found = ctypes.string_at(address + 8, size), 8, {}
    while at + 16 <= len(raw):
        key, _flags, length, kind = struct.unpack_from("<IIII", raw, at)
        body = raw[at + 16:at + 16 + length]
        if kind == CHOICE:                 # settled on one value, which comes first
            body = body[16:16 + struct.unpack_from("<I", body, 8)[0]]
        found[key] = struct.unpack(f"<{len(body) // 4}I", body[:len(body) // 4 * 4])
        at += 16 + length + (-length % 8)
    return found


def _pointers(pods: list[bytes]):
    """Pods as C wants them (an array of pointers), and what must stay alive for it."""
    memory = [(c_uint64 * (len(pod) // 8)).from_buffer_copy(pod) for pod in pods]
    return (c_void_p * len(memory))(*[ctypes.addressof(m) for m in memory]), memory


class Stream:
    """A PipeWire video stream's newest frame, cut to an area. The callbacks run in PipeWire's
    own thread."""

    def __init__(self, fd: int, node: int, area: tuple[float, float, float, float], on_first,
                 on_end) -> None:
        self.area = area                    # left, top, right, bottom, each from 0 to 1
        self.frame: np.ndarray | None = None
        self.pixels = ""
        self.size = (0, 0)                  # the whole screen's
        self._format = 0
        self._on_first, self._on_end = on_first, on_end
        self._pw = pw = _libpipewire()
        pw.pw_init(None, None)
        self._loop = pw.pw_thread_loop_new(b"clipshot", None)
        self._context = pw.pw_context_new(pw.pw_thread_loop_get_loop(self._loop), None, 0)
        self._core = self._stream = None
        self._events = _Events(version=2, state_changed=_STATE_CHANGED(self._state_changed),
                               param_changed=_PARAM_CHANGED(self._param_changed),
                               process=_PROCESS(self._process))
        self._hook = (c_uint64 * 8)()                    # a spa_hook, filled in by PipeWire
        pw.pw_thread_loop_start(self._loop)
        pw.pw_thread_loop_lock(self._loop)
        try:
            self._core = pw.pw_context_connect_fd(self._context, fd, None, 0)
            if not self._core:
                raise CastError("Could not connect to PipeWire.")
            about = pw.pw_properties_new_string(
                b"media.type=Video media.category=Capture media.role=Screen")
            self._stream = pw.pw_stream_new(self._core, b"ClipShot recording", about)
            pw.pw_stream_add_listener(self._stream, self._hook, byref(self._events), None)
            params, _memory = _pointers([_formats()])
            # 0: we receive.  1 | 4: connect to that node, and map its buffers into memory
            if pw.pw_stream_connect(self._stream, 0, node, 1 | 4, params, 1) < 0:
                raise CastError("Could not open the screen's PipeWire stream.")
        except CastError:
            pw.pw_thread_loop_unlock(self._loop)
            self.close()
            raise
        pw.pw_thread_loop_unlock(self._loop)

    def close(self) -> None:
        if self._loop is None:
            return
        pw = self._pw
        pw.pw_thread_loop_stop(self._loop)        # no callbacks from here on
        if self._stream:
            pw.pw_stream_destroy(self._stream)
        if self._core:
            pw.pw_core_disconnect(self._core)
        pw.pw_context_destroy(self._context)
        pw.pw_thread_loop_destroy(self._loop)
        self._loop = None

    def _state_changed(self, _data, _old, state, error) -> None:
        if state == -1:
            self._on_end((error or b"").decode(errors="replace"))

    def _param_changed(self, _data, param, pod) -> None:
        if param != PARAM_FORMAT or not pod:
            return
        found = _properties(pod)
        size = found.get(VIDEO_SIZE, (0, 0))
        if self.frame is not None and size != self.size:
            self._on_end("The screen's size changed.")
            return
        self._format, self.size = found.get(VIDEO_FORMAT, (0,))[0], size
        self.pixels = PIXELS.get(self._format, "")
        params, _memory = _pointers([_plain_memory()])
        self._pw.pw_stream_update_params(self._stream, params, 1)

    def _process(self, _data) -> None:
        pw, newest = self._pw, None
        while buffer := pw.pw_stream_dequeue_buffer(self._stream):
            if newest:
                pw.pw_stream_queue_buffer(self._stream, newest)
            newest = buffer
        if not newest:
            return
        first = self.frame is None
        try:
            self._copy(newest.contents.buffer.contents.datas[0])
        finally:
            pw.pw_stream_queue_buffer(self._stream, newest)
        if first and self.frame is not None:
            self._on_first()

    def _copy(self, data: _Data) -> None:
        chunk = data.chunk.contents
        width, height = self.size
        if not data.data or not chunk.size or chunk.flags & CORRUPTED or not self.pixels:
            return                              # only the pointer moved, say
        stride = chunk.stride or width * 4
        screen = np.ctypeslib.as_array(
            (ctypes.c_uint8 * (stride * height)).from_address(data.data + chunk.offset))
        x, y, w, h = self.crop()
        self.frame = screen.reshape(height, stride)[y:y + h, x * 4:(x + w) * 4].copy()

    def crop(self) -> tuple[int, int, int, int]:
        """The area in the screen's own pixels: x, y, width, height, the last two even for H.264."""
        width, height = self.size
        left, top, right, bottom = (round(part * side) for part, side in
                                    zip(self.area, (width, height, width, height)))
        return left, top, max(2, (right - left) // 2 * 2), max(2, (bottom - top) // 2 * 2)


# ---------------------------------------------------------------- the two together
class ScreenCast(QObject):
    """Asks the desktop for a screen's picture and keeps the newest frame of an area in it."""
    started = Signal()         # the first frame is there: see stream
    refused = Signal(str)      # the person said no ("") or chose the wrong screen (what to do)
    failed = Signal(str)       # there can be no picture
    ended = Signal(str)        # no more pictures, e.g. after "Stop sharing" in the desktop's panel

    def __init__(self, area: tuple[float, float, float, float], screen: QRect, others: list[QRect],
                 token: str = "", window: str = "", parent=None) -> None:
        """area: in parts of the screen (0 to 1). screen, others: where it and the other screens
        are on the desktop. token: from the last time, so the desktop needn't ask again.
        window: the portal's name for the window its question belongs to."""
        super().__init__(parent)
        self.area, self.screen, self.others = area, screen, others
        self.token, self.window = token, window
        self.stream: Stream | None = None
        self.asked = False                  # whether the person had to answer a question
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="screencast")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(3)

    def _run(self) -> None:
        bus = None
        try:
            bus = Bus()
            session = self._open(bus)
            shared = time.monotonic()
            while session and not self._stop.is_set():
                if any((path, name) == (session, "Closed") for path, _i, name, _a in bus.signals(100)):
                    self._finish("")
                    break
                # without PipeWire's session manager, say, the stream never gets going
                if self.stream.frame is None and time.monotonic() - shared > FIRST_FRAME_S:
                    self._finish("The desktop shares the screen, but no picture arrives.")
                    break
        except (CastError, OSError) as err:
            self._finish(str(err) or type(err).__name__)
        finally:
            if self.stream is not None:
                self.stream.close()
            if bus is not None:
                bus.close()                 # ends the portal's session too

    def _finish(self, reason: str) -> None:
        if self._stop.is_set():
            return
        if self.stream is not None and self.stream.frame is not None:
            self.ended.emit(reason)
        else:
            self.failed.emit(reason or "The desktop stopped sharing the screen.")

    def _open(self, bus: Bus) -> str:
        """The portal's session, or "" if there is none."""
        ask = dict(cancelled=self._stop)
        session = bus.request("CreateSession", session_handle_token=("s", f"clipshot{os.getpid()}"),
                              **ask)
        if session is None:
            return ""
        handle = ("o", session["session_handle"])
        options = {"types": ("u", MONITOR), "multiple": ("b", False),
                   "persist_mode": ("u", UNTIL_REVOKED)}
        try:
            modes, = bus.call(DESKTOP, "org.freedesktop.DBus.Properties", "Get",
                              ("s", SCREENCAST), ("s", "AvailableCursorModes"))
        except CastError:
            modes = 0
        if modes & CURSOR_IN_PICTURE:       # else the desktop's default, which may leave it out
            options["cursor_mode"] = ("u", CURSOR_IN_PICTURE)
        if self.token:
            options["restore_token"] = ("s", self.token)
        if bus.request("SelectSources", handle, **options, **ask) is None:
            return ""
        asked = time.monotonic()
        answer = bus.request("Start", handle, ("s", self.window), **ask)
        self.asked = time.monotonic() - asked > 1
        if answer is None or not answer.get("streams"):
            if not self._stop.is_set():
                self.refused.emit("")
            return ""
        self.token = answer.get("restore_token", "")
        node, about = answer["streams"][0]
        place = about.get("position")
        if place and any(tuple(place) == (r.x(), r.y()) for r in self.others) \
                and tuple(place) != (self.screen.x(), self.screen.y()):
            self.token = ""
            self.refused.emit("That was another screen. Choose the one with the area you selected.")
            return ""
        fd, = bus.call(DESKTOP, SCREENCAST, "OpenPipeWireRemote", handle, ("a{sv}", {}))
        self.stream = Stream(fd, node, self.area, self.started.emit, self._finish)
        return handle[1]


class Feed(threading.Thread):
    """Writes the newest frame to a pipe, `fps` times a second: PipeWire sends frames only when
    something on the screen changes, and a video needs one for every moment."""

    def __init__(self, stream: Stream, fps: int) -> None:
        super().__init__(daemon=True, name="frames")
        self.stream, self.fps = stream, fps
        self.read_end, self._write_end = os.pipe()
        os.set_inheritable(self.read_end, True)          # for ffmpeg; every other file stays ours

    def ffmpeg_input(self) -> list[str]:
        # (named "pipe:...", ffmpeg would no longer listen for the "q" that ends a recording)
        _x, _y, w, h = self.stream.crop()
        return ["-f", "rawvideo", "-pixel_format", self.stream.pixels, "-video_size", f"{w}x{h}",
                "-framerate", str(self.fps), "-i", f"/dev/fd/{self.read_end}"]

    def run(self) -> None:
        began, count = time.monotonic(), 0
        try:
            while True:
                data = memoryview(self.stream.frame).cast("B")
                while data:
                    data = data[os.write(self._write_end, data):]
                count += 1
                time.sleep(max(0.0, began + count / self.fps - time.monotonic()))
        except OSError:                                  # ffmpeg has finished
            pass
        finally:
            os.close(self._write_end)

    def go(self, reading: bool) -> None:
        """Once ffmpeg runs (or failed to start). It has its own end of the pipe, so ours has to go:
        when ffmpeg's is closed too, writing fails and this thread ends."""
        os.close(self.read_end)
        if reading:
            self.start()
        else:
            os.close(self._write_end)
