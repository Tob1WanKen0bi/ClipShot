"""Recording what the computer plays (system sound), next to or instead of the microphone.

- Windows: ffmpeg can't hear the speakers by itself, so ClipShot reads them through WASAPI
  loopback (the same stream Windows sends to the default output) and hands the raw samples to
  ffmpeg over a connection on this computer (127.0.0.1). When nothing plays, Windows sends
  nothing, so silence is filled in to keep the sound in step with the picture. ffmpeg only
  connects once it has set up the screen grabber, about half a second after the first frame,
  and starts both at zero: so the sound begins with that much silence.
- Linux: ffmpeg records the default output's "monitor" source from PulseAudio or PipeWire.
- macOS doesn't let an app record the computer's sound without an extra audio driver, so it
  isn't offered there.
"""
from __future__ import annotations

import ctypes
import shutil
import socket
import struct
import subprocess
import threading
import time
import uuid

from . import media

if media.IS_WIN:
    from ctypes import POINTER, WINFUNCTYPE, byref, c_long, c_uint32, c_void_p

    _ole32 = ctypes.WinDLL("ole32")
    _ole32.CoInitializeEx.argtypes = [c_void_p, ctypes.c_uint]
    _ole32.CoCreateInstance.argtypes = [c_void_p, c_void_p, ctypes.c_uint, c_void_p, c_void_p]
    _ole32.CoTaskMemFree.argtypes = [c_void_p]


def available() -> bool:
    if media.IS_MAC:
        return False
    if media.IS_WIN:
        result = []
        t = threading.Thread(target=lambda: result.append(_win_default_output_ok()), daemon=True)
        t.start()
        t.join(3)
        return bool(result and result[0])
    return linux_monitor() is not None


def linux_monitor() -> str | None:
    """The monitor source of the default output, by the name ffmpeg's pulse input takes."""
    if not shutil.which("pactl"):
        return None
    try:
        sink = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True,
                              timeout=5).stdout.strip()
        sources = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True,
                                 text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    names = [line.split("\t")[1] for line in sources.splitlines() if line.count("\t") >= 1]
    if sink and f"{sink}.monitor" in names:
        return f"{sink}.monitor"
    monitors = [n for n in names if n.endswith(".monitor")]
    return monitors[0] if monitors else None


# ------------------------------------------------------------ Windows: WASAPI loopback
def _tcp_owner(local_port: int, remote_port: int) -> int | None:
    """The process id behind a connection on this computer, from Windows' table of them."""
    iphlpapi = ctypes.WinDLL("iphlpapi")
    size = ctypes.c_ulong(0)
    for _ in range(3):                          # the table may grow between the two calls
        buf = ctypes.create_string_buffer(size.value or 1)
        # AF_INET, TCP_TABLE_OWNER_PID_ALL
        if iphlpapi.GetExtendedTcpTable(buf, byref(size), False, 2, 5, 0) == 0:
            break
    else:
        return None
    count = int.from_bytes(buf.raw[:4], "little")
    for i in range(count):
        _state, _laddr, lport, _raddr, rport, pid = struct.unpack_from("<6I", buf.raw, 4 + i * 24)
        if socket.ntohs(lport & 0xFFFF) == local_port and socket.ntohs(rport & 0xFFFF) == remote_port:
            return pid
    return None


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", ctypes.c_uint32), ("cntUsage", ctypes.c_uint32),
                ("th32ProcessID", ctypes.c_uint32), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", ctypes.c_uint32), ("cntThreads", ctypes.c_uint32),
                ("th32ParentProcessID", ctypes.c_uint32), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", ctypes.c_uint32), ("szExeFile", ctypes.c_wchar * 260)]


def _parents() -> dict[int, int]:
    """Every running process's parent, by process id."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.Process32FirstW.argtypes = kernel32.Process32NextW.argtypes = [ctypes.c_void_p, c_void_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)              # TH32CS_SNAPPROCESS
    if not snap or snap == ctypes.c_void_p(-1).value:
        return {}
    out = {}
    entry = _ProcessEntry()
    entry.dwSize = ctypes.sizeof(_ProcessEntry)
    try:
        more = kernel32.Process32FirstW(snap, byref(entry))
        while more:
            out[entry.th32ProcessID] = entry.th32ParentProcessID
            more = kernel32.Process32NextW(snap, byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return out


def _started_by(pid: int, ancestor: int) -> bool:
    """pid is ancestor, or a child or grandchild of it: an ffmpeg started through a launcher
    (the "shims" of Scoop or Chocolatey) runs as a child of what ClipShot started."""
    if pid == ancestor:
        return True
    parents = _parents()
    for _ in range(3):
        pid = parents.get(pid, 0)
        if pid == ancestor:
            return True
        if not pid:
            break
    return False


def _guid(text: str):
    return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


CLSID_MMDeviceEnumerator = "BCDE0395-E52F-467C-8E3D-C4579291692E"
IID_IMMDeviceEnumerator = "A95664D2-9614-4F35-A746-DE8DB63617E6"
IID_IAudioClient = "1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"
IID_IAudioCaptureClient = "C8ADBD64-E71E-48A0-A4DE-185C395CD317"
CLSCTX_ALL = 23
E_RENDER, E_CONSOLE = 0, 0
SHARED, LOOPBACK = 0, 0x00020000
SILENT = 0x2                     # AUDCLNT_BUFFERFLAGS_SILENT


class _Com:
    """Calls by vtable slot on a COM interface pointer."""

    def __init__(self, ptr: int) -> None:
        self.ptr = ptr

    def call(self, index: int, *args, types=()) -> int:
        vtbl = ctypes.cast(c_void_p(self.ptr), POINTER(POINTER(c_void_p)))[0]
        fn = WINFUNCTYPE(c_long, c_void_p, *types)(vtbl[index])
        return fn(self.ptr, *args)

    def release(self) -> None:
        if self.ptr:
            self.call(2)
            self.ptr = 0


def _check(hr: int, what: str) -> None:
    if hr < 0:
        raise OSError(f"{what} failed (0x{hr & 0xFFFFFFFF:08X})")


def _default_output() -> _Com:
    enum_ptr = c_void_p()
    _check(_ole32.CoCreateInstance(byref(_guid(CLSID_MMDeviceEnumerator)), None, CLSCTX_ALL,
                                   byref(_guid(IID_IMMDeviceEnumerator)), byref(enum_ptr)),
           "Opening the audio devices")
    enum = _Com(enum_ptr.value)
    try:
        dev = c_void_p()
        _check(enum.call(4, E_RENDER, E_CONSOLE, byref(dev),
                         types=(ctypes.c_int, ctypes.c_int, c_void_p)), "Finding the speakers")
        return _Com(dev.value)
    finally:
        enum.release()


def _win_default_output_ok() -> bool:
    _ole32.CoInitializeEx(None, 0)
    try:
        _default_output().release()
        return True
    except OSError:
        return False


def _sample_format(fmt: int) -> tuple[str, int, int, int]:
    """WAVEFORMATEX(-TENSIBLE) -> (ffmpeg format, rate, channels, bytes per frame)."""
    raw = ctypes.string_at(fmt, 40)
    tag = int.from_bytes(raw[0:2], "little")
    channels = int.from_bytes(raw[2:4], "little")
    rate = int.from_bytes(raw[4:8], "little")
    block = int.from_bytes(raw[12:14], "little")
    bits = int.from_bytes(raw[14:16], "little")
    if tag == 0xFFFE:                                       # extensible: the subformat says
        tag = int.from_bytes(raw[24:28], "little")
    if tag == 3 and bits == 32:
        name = "f32le"
    elif tag == 1 and bits in (16, 24, 32):
        name = {16: "s16le", 24: "s24le", 32: "s32le"}[bits]
    else:
        raise OSError(f"Windows mixes sound in a format ClipShot can't read ({tag}, {bits} bits)")
    return name, rate, channels, block


class Loopback:
    """Windows' default output, sent to ffmpeg as raw samples over 127.0.0.1:`port`.
    video_start() gives the wall-clock time of the recording's first frame once ffmpeg has
    told it (RecordSession reads it from ffmpeg's log). Any program can connect to a port on
    127.0.0.1, so with ffmpeg_pid the sound only goes to that process: others are turned away."""

    def __init__(self, video_start=None, ffmpeg_pid=None) -> None:
        self.video_start = video_start
        self.ffmpeg_pid = ffmpeg_pid     # () -> the process id of the ffmpeg that may connect
        self.lead = 0.0                  # seconds of silence before the first sound
        self.error: str | None = None
        self.format: tuple[str, int, int, int] | None = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(1)
        self._server.settimeout(15)
        self.port = self._server.getsockname()[1]
        self._thread = threading.Thread(target=self._run, name="system sound", daemon=True)

    def start(self) -> bool:
        """Opens the speakers' stream; True once ffmpeg can be told the format."""
        self._thread.start()
        self._ready.wait(5)
        return self.format is not None

    def ffmpeg_input(self, ffmpeg: str) -> list[str]:
        name, rate, channels, _block = self.format
        return [*media.input_queue(ffmpeg, 1024), "-f", name, "-ar", str(rate),
                "-ac", str(channels), "-i", f"tcp://127.0.0.1:{self.port}"]

    def stop(self) -> None:
        self._stop.set()
        try:
            self._server.close()
        except OSError:
            pass

    def _run(self) -> None:
        _ole32.CoInitializeEx(None, 0)
        device = client = capture = None
        conn = None
        try:
            device = _default_output()
            ptr = c_void_p()
            _check(device.call(3, byref(_guid(IID_IAudioClient)), CLSCTX_ALL, None, byref(ptr),
                               types=(c_void_p, ctypes.c_uint, c_void_p, c_void_p)),
                   "Opening the speakers")
            client = _Com(ptr.value)
            fmt = c_void_p()
            _check(client.call(8, byref(fmt), types=(c_void_p,)), "Reading the sound format")
            try:
                fmt_info = _sample_format(fmt.value)
                _check(client.call(3, SHARED, LOOPBACK, ctypes.c_int64(10_000_000), ctypes.c_int64(0),
                                   fmt, None,
                                   types=(ctypes.c_int, ctypes.c_uint, ctypes.c_int64, ctypes.c_int64,
                                          c_void_p, c_void_p)),
                       "Listening to the speakers")
            finally:
                _ole32.CoTaskMemFree(fmt)
            ptr = c_void_p()
            _check(client.call(14, byref(_guid(IID_IAudioCaptureClient)), byref(ptr),
                               types=(c_void_p, c_void_p)), "Opening the sound stream")
            capture = _Com(ptr.value)
            self.format = fmt_info
            self._ready.set()
            conn = self._accept_ffmpeg()             # once it opens this input
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            _check(client.call(10), "Starting the sound stream")
            began, began_perf = time.time(), time.perf_counter()
            self.lead = self._lead(began)
            self._pump(capture, conn, fmt_info, self.lead, began_perf)
        except (OSError, socket.timeout) as err:
            self.error = str(err)
        finally:
            self._ready.set()
            if client is not None and client.ptr:
                client.call(11)
            for com in (capture, client, device):
                if com is not None:
                    com.release()
            if conn is not None:
                conn.close()
            self.stop()

    def _accept_ffmpeg(self) -> socket.socket:
        deadline = time.time() + 15
        while True:
            self._server.settimeout(max(0.1, deadline - time.time()))
            conn, addr = self._server.accept()          # socket.timeout once it's too late
            if self.ffmpeg_pid is None:
                return conn
            wanted = None
            while not wanted and time.time() < deadline and not self._stop.is_set():
                wanted = self.ffmpeg_pid()                # known once ffmpeg has started
                if not wanted:
                    time.sleep(0.01)
            owner = _tcp_owner(addr[1], self.port)
            if wanted and owner and _started_by(owner, wanted):
                return conn
            conn.close()                                  # someone else: they get nothing
            if self._stop.is_set():
                raise OSError("stopped")

    def _lead(self, began: float) -> float:
        """How long after the first frame the sound began. Windows keeps a second of sound
        while this waits for ffmpeg's log."""
        if self.video_start is None:
            return 0.0
        deadline = time.time() + 0.8
        while time.time() < deadline and not self._stop.is_set():
            first = self.video_start()
            if first is not None:
                lead = began - first
                return lead if 0 < lead < 5 else 0.0
            time.sleep(0.01)
        return 0.0

    def _pump(self, capture: _Com, conn: socket.socket, fmt_info, lead: float,
              began: float) -> None:
        _name, rate, _channels, block = fmt_info
        written = int(lead * rate)
        conn.sendall(bytes(written * block))
        start = began - lead             # where the sound's time 0 is, on the perf_counter clock
        last_packet = time.perf_counter()
        n, data, frames, flags = c_uint32(), c_void_p(), c_uint32(), c_uint32()
        while not self._stop.is_set():
            _check(capture.call(5, byref(n), types=(c_void_p,)), "Reading sound")
            while n.value:
                _check(capture.call(3, byref(data), byref(frames), byref(flags), None, None,
                                    types=(c_void_p, c_void_p, c_void_p, c_void_p, c_void_p)),
                       "Reading sound")
                size = frames.value * block
                chunk = bytes(size) if flags.value & SILENT or not data.value \
                    else ctypes.string_at(data.value, size)
                capture.call(4, frames.value, types=(c_uint32,))
                conn.sendall(chunk)
                written += frames.value
                last_packet = time.perf_counter()
                _check(capture.call(5, byref(n), types=(c_void_p,)), "Reading sound")
            now = time.perf_counter()
            # nothing playing: Windows sends nothing, so the gap is filled with silence
            if now - last_packet > 0.1:
                behind = int((now - start - 0.02) * rate) - written
                if behind > 0:
                    conn.sendall(bytes(behind * block))
                    written += behind
            time.sleep(0.01)
