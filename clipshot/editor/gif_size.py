"""How big a GIF export will be, worked out before exporting. GIF sizes depend on how much
moves in the picture, so there's no formula: ffmpeg makes the GIF in the background with the
export's own command line. Up to EXACT_MS the whole part is made, so the size is exact and
the export can simply copy that file. A longer part is estimated from SAMPLES pieces spread
over it. Each piece starts with a whole picture, where the export has only one and stores
just what changes after it, so each piece's first picture is measured too and counted once."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QProcess, QTimer, Signal

EXACT_MS = 12_000
SAMPLE_MS = 2_000
SAMPLES = 3
FIRST_MS = 50          # long enough for one frame: the piece's first picture alone


def size_text(size: int) -> str:
    return f"{size / 1e3:.0f} KB" if size < 1e6 else f"{size / 1e6:.1f} MB"


class GifSizer(QObject):
    """request() after every change; sized(bytes or None, exact) once known. None: it failed."""
    sized = Signal(object, bool)

    def __init__(self, make_args, parent=None) -> None:
        super().__init__(parent)
        self.make_args = make_args          # (out, start_ms, end_ms, folder) -> command line
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(600)         # settle first: trimming fires many changes
        self._timer.timeout.connect(self._begin)
        self._proc: QProcess | None = None
        self._jobs: list[tuple[int, int]] = []
        self._folder: Path | None = None
        self._want = None                    # (key, start, end)
        self._part: Path | None = None
        self._got = self._sampled = self._total = self._first = 0
        self._exact = False
        self._done_key = None
        self._done_size: int | None = None
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.cancel)

    # ------------------------------------------------------------ asking
    def request(self, key, start_ms: int, end_ms: int) -> None:
        if key == self._done_key and self._done_size is not None:
            self.sized.emit(self._done_size, self._exact)     # nothing changed
            return
        if self._want is not None and self._want[0] == key and self.busy():
            return                                            # already on it
        self.cancel()
        self._want = (key, start_ms, end_ms)
        self._timer.start()

    def busy(self) -> bool:
        return self._timer.isActive() or self._proc is not None

    def file_for(self, key) -> Path | None:
        """The finished GIF for exactly these settings, if it was made whole."""
        if key == self._done_key and self._exact and self._part is not None and self._part.exists():
            return self._part
        return None

    def cancel(self) -> None:
        self._timer.stop()
        proc, self._proc = self._proc, None
        if proc is not None:
            proc.finished.disconnect(self._part_done)
            proc.kill()
            proc.waitForFinished(3000)
            proc.deleteLater()
        self._jobs = []
        self._done_key = self._done_size = None
        self._part = None
        if self._folder is not None:
            shutil.rmtree(self._folder, ignore_errors=True)
            self._folder = None

    # ------------------------------------------------------------ working
    def _begin(self) -> None:
        key, start, end = self._want
        self._folder = Path(tempfile.mkdtemp(prefix="clipshot-gifsize-"))
        self._total = max(1, end - start)
        self._exact = self._total <= EXACT_MS
        if self._exact:
            self._jobs = [(start, end, False)]
        else:                       # pieces from the start, the middle and the end of the part
            self._jobs = []
            for i in range(SAMPLES):
                middle = start + self._total * (2 * i + 1) // (2 * SAMPLES)
                a = max(start, min(middle - SAMPLE_MS // 2, end - SAMPLE_MS))
                self._jobs += [(a, a + SAMPLE_MS, False), (a, a + FIRST_MS, True)]
        self._sampled = sum(b - a for a, b, first in self._jobs if not first)
        self._got = self._first = 0
        self._next()

    def _next(self) -> None:
        if not self._jobs:
            key = self._want[0]
            if self._exact:
                size = self._got
            else:                   # one first picture, and the changes after it for the whole part
                size = round(self._first / SAMPLES
                             + (self._got - self._first) * self._total / self._sampled)
            self._done_key, self._done_size = key, size
            self.sized.emit(size, self._exact)
            return
        a, b, self._measuring_first = self._jobs.pop(0)
        self._part = self._folder / f"part{len(self._jobs)}.gif"
        try:
            args = self.make_args(self._part, a, b, self._folder)
        except (OSError, ValueError):
            self._fail()
            return
        proc = QProcess(self)
        proc.setStandardOutputFile(QProcess.nullDevice())
        proc.setStandardErrorFile(QProcess.nullDevice())
        proc.finished.connect(self._part_done)
        self._proc = proc
        proc.start(args[0], args[1:])

    # a bound method, not a lambda: see ffmpeg_setup on lambdas kept alive by a process
    def _part_done(self, code: int, _status) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        proc.deleteLater()
        if code != 0 or self._part is None or not self._part.exists():
            self._fail()
            return
        if self._measuring_first:
            self._first += self._part.stat().st_size
        else:
            self._got += self._part.stat().st_size
        self._next()

    def _fail(self) -> None:
        self.cancel()
        self.sized.emit(None, False)
