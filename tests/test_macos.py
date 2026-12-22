"""Runs ClipShot's Mac code on a real Mac: GitHub's, from .github/workflows/macos.yml. Pictures of
what it saw go to tests/out. It starts the real app and changes its settings, so it refuses to
run anywhere else, where those would be somebody's own."""
import json
import math
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

if sys.platform != "darwin" or os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("This test only runs on GitHub's Mac machines: it would change your real settings.")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "tests" / "out"
OUT.mkdir(exist_ok=True)

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, QRect, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QKeyEvent, QKeySequence, QMouseEvent, QPainter, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QWidget  # noqa: E402

qapp = QApplication(sys.argv[:1])
qapp.setApplicationName("ClipShot")
qapp.setOrganizationName("ClipShot")
qapp.setQuitOnLastWindowClosed(False)

from clipshot import (capture, document, ffmpeg_setup, inputs, library, media,  # noqa: E402
                      platform_mac as mac, recorder, scrolling, settings, theme)
from clipshot.editor import EditorWindow  # noqa: E402
from clipshot.editor.commands import AddCommand, MoveCommand  # noqa: E402
from clipshot.editor.items import StrokeItem  # noqa: E402
from clipshot.settings import Settings  # noqa: E402
from clipshot.settings_dialog import SettingsDialog  # noqa: E402

results = []
blocked = []


def ok(condition, message):
    results.append(bool(condition))
    print(("PASS " if condition else "FAIL ") + message, flush=True)


def note(message):
    print("     " + message, flush=True)


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_for(check, ms=8000):
    end = time.monotonic() + ms / 1000
    while time.monotonic() < end:
        if check():
            return True
        wait(50)
    return check()


def screenshot(name):
    """What is really on the screen, taken by macOS itself."""
    path = OUT / f"{name}.png"
    subprocess.run(["screencapture", "-x", str(path)], check=False, timeout=15)
    return QImage(str(path))


def changed(a, b):
    """How many pixels differ between two pictures of the screen (every other row)."""
    a, b = a.convertToFormat(QImage.Format_RGB32), b.convertToFormat(QImage.Format_RGB32)
    return sum(a.pixel(x, y) != b.pixel(x, y) for y in range(0, a.height(), 2) for x in range(a.width()))


def windows_of(pids):
    """Every window these processes have on the screen, floating ones too: (layer, x, y, w, h)."""
    listed = mac.cg.CGWindowListCopyWindowInfo(1 | 16, 0)
    pid_key, layer_key, bounds_key = (mac._symbol(mac.cg, k)
                                      for k in ("kCGWindowOwnerPID", "kCGWindowLayer", "kCGWindowBounds"))
    out = []
    for i in range(mac.cf.CFArrayGetCount(listed)):
        window = mac.cf.CFArrayGetValueAtIndex(listed, i)
        if mac._number(window, pid_key, 0) in pids:
            r = mac._Rect()
            mac.cg.CGRectMakeWithDictionaryRepresentation(mac.cf.CFDictionaryGetValue(window, bounds_key),
                                                          mac.byref(r))
            out.append((int(mac._number(window, layer_key, 0)), round(r.origin.x), round(r.origin.y),
                        round(r.size.width), round(r.size.height)))
    mac.cf.CFRelease(listed)
    return out


CMD_KEY, SHIFT_KEY, OPTION_KEY, CONTROL_KEY = 0x37, 0x38, 0x3A, 0x3B
FLAGS = {CMD_KEY: 0x100000, SHIFT_KEY: 0x20000, OPTION_KEY: 0x80000, CONTROL_KEY: 0x40000}
mac.cg.CGEventCreateKeyboardEvent.argtypes = [mac.c_void_p, mac.c_uint16, mac.c_bool]
mac.cg.CGEventCreateKeyboardEvent.restype = mac.c_void_p
mac.cg.CGEventSetFlags.argtypes = [mac.c_void_p, mac.ctypes.c_uint64]
mac.cg.CGEventCreateMouseEvent.argtypes = [mac.c_void_p, mac.c_uint32, mac._Point, mac.c_uint32]
mac.cg.CGEventCreateMouseEvent.restype = mac.c_void_p


def key_event(key, down, flags=0):
    event = mac.cg.CGEventCreateKeyboardEvent(None, key, down)
    # a keyboard marks its arrow keys as number pad and Fn keys, which Qt sees as a modifier
    mac.cg.CGEventSetFlags(event, flags | (0xA00000 if key in (0x7B, 0x7C, 0x7D, 0x7E) else 0))
    mac.cg.CGEventPost(0, event)
    mac.cf.CFRelease(event)


def press(code, *mods):
    """A key press as a keyboard sends it: modifiers first, each released afterwards."""
    flags = 0

    def post(key, down):
        key_event(key, down, flags)
        time.sleep(0.03)

    for m in mods:
        flags |= FLAGS[m]
        post(m, True)
    post(code, True)
    post(code, False)
    for m in reversed(mods):
        flags &= ~FLAGS[m]
        post(m, False)


def mouse(kind, x, y, flags=0):
    MOVED, DOWN, UP, DRAGGED = 5, 1, 2, 6
    code = {"move": MOVED, "down": DOWN, "up": UP, "drag": DRAGGED}[kind]
    event = mac.cg.CGEventCreateMouseEvent(None, code, mac._Point(x, y), 0)
    if flags:
        mac.cg.CGEventSetFlags(event, flags)
    mac.cg.CGEventPost(0, event)
    mac.cf.CFRelease(event)
    time.sleep(0.05)


def section(title, run):
    print(f"\n--- {title}", flush=True)
    try:
        run()
    except Exception:
        results.append(False)
        print("FAIL the section stopped:\n" + traceback.format_exc(), flush=True)


settings_store = Settings()
settings_store._s.clear()
save_dir = Path(tempfile.mkdtemp(prefix="clipshot-captures-"))
settings_store.save_dir = save_dir
ffmpeg_path = None


def test_system():
    screens = QGuiApplication.screens()
    ok(screens, f"Qt sees {len(screens)} screen(s)")
    for s in screens:
        note(f"{s.name()} {s.geometry()} dpr={s.devicePixelRatio()} index={mac.display_index(s.geometry())}")
    note(f"macOS {subprocess.run(['sw_vers', '-productVersion'], capture_output=True, text=True).stdout.strip()}")
    import PySide6
    note(f"PySide6 {PySide6.__version__}, Python {sys.version.split()[0]}")
    note(f"screen access: {mac.has_screen_access()}, accessibility: {mac.can_post_events()}")
    ok(theme.pt(9) == 12, "font sizes chosen on Windows come out the same size on a Mac")
    ok(mac.key_text("Save as… (Ctrl+Shift+S)") == "Save as… (⌘⇧S)", "tooltips write keys as a Mac does")


def test_keys():
    chars = mac.key_chars()
    ok(chars[0x00][0].lower() == "a", f"the layout says what's on the A key ({chars[0x00]})")
    note(f"Z={chars[0x06]} Y={chars[0x10]} 1={chars[0x12]}")
    for text, want in (("Ctrl+Shift+1", (mac.CMD | mac.SHIFT, 0x12)),
                       ("Ctrl+Shift+A", (mac.CMD | mac.SHIFT, 0x00)),
                       ("Alt+F5", (mac.OPTION, 0x60)),
                       ("Meta+Space", (mac.CONTROL, 0x31)),
                       ("Ctrl+Shift+!", (mac.CMD | mac.SHIFT, 0x12))):
        ok(mac.parse_hotkey(text, chars) == want, f"{text} -> {mac.parse_hotkey(text, chars)}")
    ok(mac.parse_hotkey("Print", chars) is None, "a Mac has no Print key")
    ok(mac.parse_hotkey("", chars) is None, "no hotkey set")
    for name in ("hotkey_capture", "hotkey_previous", "hotkey_scroll", "hotkey_video"):
        value = getattr(settings_store, name)
        ok(mac.parse_hotkey(value, chars) is not None, f"the default {name} works: {value}")
    ok(QKeySequence("Ctrl+Shift+1").toString() == "Ctrl+Shift+1", "what Settings saves reads back the same")


def test_hotkeys():
    pressed = []
    hot = mac.Hotkeys({7: "Ctrl+Alt+Shift+K", 8: "Print"}, pressed.append)
    failed = hot.start_and_wait()
    ok(failed == ["Print"], f"a hotkey is registered, and one that can't be says so ({failed})")
    second = mac.Hotkeys({9: "Ctrl+Alt+Shift+K"}, pressed.append)
    note(f"the same keys registered twice: failed={second.start_and_wait()}")
    second.stop()
    press(0x28, CMD_KEY, OPTION_KEY, SHIFT_KEY)
    wait_for(lambda: pressed, 2500)
    how = "a key event"
    if not pressed:
        how = "System Events"
        r = subprocess.run(["osascript", "-e", 'tell application "System Events" to key code 40 using '
                            "{command down, option down, shift down}"], capture_output=True, text=True, timeout=30)
        note(f"osascript: {r.returncode} {r.stderr.strip()[:200]}")
        wait_for(lambda: pressed, 2500)
    if pressed:
        ok(pressed == [7], f"pressing it reaches the app, through {how} ({pressed})")
    else:
        blocked.append("a hotkey reaching the app: synthetic keys don't trigger it on this machine")
    hot.stop()
    ok(not hot._refs, "and it can be stopped")


def test_grab():
    shots = capture.grab_all()
    ok(shots, "the screens can be grabbed")
    for shot in shots:
        ok(not shot.image.isNull(), f"{shot.name}: {shot.image.width()}x{shot.image.height()}, dpr {shot.dpr}")
        ok(shot.image.width() == round(shot.geo.width() * shot.dpr), "the picture is in device pixels")
        shot.image.save(str(OUT / "qt_grab.png"))
    via = capture._mac_grab(QGuiApplication.primaryScreen())
    ok(via is not None and via.size() == shots[0].image.size(),
       f"the screencapture fallback gives the same size ({via.size() if via else None})")
    windows = mac.list_windows()
    note(f"windows on screen: {[w.rect for w in windows][:6]}")
    ok(isinstance(windows, list), "the window list reads")
    ed = EditorWindow(settings_store)
    ed.resize(900, 600)
    ed.move(120, 120)
    ed.show()
    wait(800)
    listed = [w.rect for w in mac.list_windows()]
    g = ed.frameGeometry()
    ok(any(abs(r[0] - g.x()) < 4 and abs(r[1] - g.y()) < 4 and abs(r[2] - r[0] - g.width()) < 4 for r in listed),
       f"a window shows up in the list, in Qt's units ({g} in {listed[:5]})")
    ed.close()
    wait(300)


def test_overlay():
    other = QWidget()
    other.setGeometry(300, 200, 320, 240)
    other.show()
    wait(500)
    session = capture.CaptureSession("image")
    got = []
    session.captured.connect(got.append)
    session.area_chosen.connect(lambda r: got.append(r))
    session.start()
    wait(900)
    ov = session.overlays[0]
    ok(ov.isVisible(), "the overlay shows")
    ok(ov.geometry() == ov.shot.geo, f"it covers the whole screen ({ov.geometry()})")
    level = mac._send(mac._ns_window(ov), b"level", restype=mac.c_long)
    ok(level == 1000, f"above the menu bar and Dock (window level {level})")
    behaviour = mac._send(mac._ns_window(ov), b"collectionBehavior", restype=mac.c_ulong)
    ok(behaviour & 1 and behaviour & 256, f"in every Space, also next to a full-screen app ({behaviour})")
    g = other.frameGeometry()
    hover = [w for w, _kids in ov.windows]
    ok(any(abs(w.x() - g.x()) < 4 and abs(w.y() - g.y()) < 4 and abs(w.width() - g.width()) < 4 for w in hover),
       f"it knows where the windows are ({g} in {hover})")
    ov.selection, ov.dragging = QRect(500, 300, 200, 150), True
    session.repaint_all()
    wait(400)
    seen = screenshot("overlay")
    ov.dragging = False
    top = seen.pixelColor(seen.width() // 2, 2)
    before = ov.shot.image.pixelColor(ov.shot.image.width() // 2, 2)
    note(f"top row now {top.name()}, before {before.name()}")
    ok(top.value() < before.value(), "the menu bar is under the dimming")
    r = QRect(40, 60, 200, 120)
    session.finish(ov, r)
    wait(200)
    pictures = [g for g in got if isinstance(g, QImage)]
    ok(pictures and pictures[0].width() == round(200 * ov_dpr()), "choosing an area gives its picture in device pixels")
    other.close()
    area = capture.capture_area(QRect(10, 40, 120, 90))
    ok(area is not None and area.width() == round(120 * ov_dpr()), "the previous area can be captured again")


def ov_dpr():
    return QGuiApplication.primaryScreen().devicePixelRatio()


def test_ffmpeg():
    global ffmpeg_path
    page = subprocess.run(["curl", "-sSL", "--max-time", "30", ffmpeg_setup.MAC_SITE + "/"],
                          capture_output=True, text=True).stdout
    url = ffmpeg_setup.mac_release(page)
    ok(url and "_N-" not in url, f"the newest release is found on the site ({url})")
    ok(ffmpeg_setup.can_download(), "the download is offered")
    media.managed_dir().mkdir(parents=True, exist_ok=True)
    dlg = ffmpeg_setup.DownloadDialog()
    dlg.exec()
    ok(dlg.error is None and dlg.result_path, f"downloaded, checked and unpacked ({dlg.result_path or dlg.error})")
    if not dlg.result_path:
        # the refused file is gone by now: ask codesign about a copy of our own
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run(["curl", "-sSL", "--max-time", "120", "-o", f"{folder}/f.zip", url])
            subprocess.run(["unzip", "-q", f"{folder}/f.zip", "-d", folder])
            for args in (["-dvv"], ["--verify", "--strict", "-v"]):
                says = subprocess.run(["codesign", *args, f"{folder}/ffmpeg"], capture_output=True, text=True)
                note(f"codesign {args}: {says.returncode} {says.stderr[:400]!r}")
    ffmpeg_path = dlg.result_path
    ok(media.managed_ffmpeg() == ffmpeg_path, "ClipShot finds it again")
    ok(ffmpeg_setup.mac_signature_ok(ffmpeg_path), "its signature names the publisher")
    ok(not ffmpeg_setup.mac_signature_ok("/bin/ls"), "and somebody else's wouldn't do")
    version = subprocess.run([ffmpeg_path, "-hide_banner", "-version"], capture_output=True, text=True).stdout
    note(version.splitlines()[0])
    encoders = subprocess.run([ffmpeg_path, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    ok("libx264" in encoders, "it has the H.264 encoder recordings use")
    devices = subprocess.run([ffmpeg_path, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                             capture_output=True, text=True).stderr
    note(devices.replace("\n", " | ")[:600])
    ok("Capture screen 0" in devices, "it can see the screen")
    mics = media.list_microphones(ffmpeg_path)
    note(f"microphones: {mics}")
    ok(not any("uid:" in m for m in mics) and media.device_name("USB Mic  [uid:AppleUSB:1] [serial:42]") == "USB Mic",
       "microphones go by their names, which ffmpeg chooses them by")
    note(f"before its input it gets: {media.input_queue(ffmpeg_path) or 'no -thread_queue_size'}")
    with tempfile.TemporaryDirectory() as folder:
        newer = Path(folder) / "ffmpeg"           # what FFmpeg 9.1 says, and it won't start
        newer.write_text("#!/bin/sh\necho 'Option thread_queue_size (set the maximum number of queued packets"
                         " per stream on the muxer) cannot be applied to input url /dev/null' >&2\nexit 234\n")
        newer.chmod(0o755)
        args = media.record_args(str(newer), 0, 0, 100, 100, Path("o.mp4"))
        ok("-thread_queue_size" not in args and "avfoundation" in args,
           "an ffmpeg that takes no -thread_queue_size before an input isn't given one")


def probe(path):
    r = subprocess.run([ffmpeg_path, "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    return r.stderr


def test_recording():
    if not ffmpeg_path:
        blocked.append("recording: no ffmpeg")
        return
    panel = ColorPanel()
    panel.setGeometry(50, 100, 300, 200)
    panel.show()
    wait(600)
    shot = capture.grab_all()[0]
    area = QRect(20, 70, 400, 300)      # the panel is 30 px in from its corner
    session = recorder.RecordSession(shot, area, settings_store, ffmpeg_path)
    done, failed = [], []
    session.finished.connect(done.append)
    session.failed.connect(failed.append)
    session.start()
    wait(500)
    behaviour = mac._send(mac._ns_window(session.bar), b"collectionBehavior", restype=mac.c_ulong)
    ok(behaviour & 1, "the bar stays when switching Spaces")
    ok(mac.can_read_keys() and session.bar.allow_keys.isHidden(), "with Input Monitoring, no button to ask for it")
    share = mac._send(mac._ns_window(session.frame), b"sharingType", restype=mac.c_ulong)
    ok(share == 0, "the frame is hidden from screen grabs")
    session.bar.mic.setChecked(False)
    session.toggle()
    ok(session.state == recorder.RECORDING, "recording starts")
    started = time.time()
    wait(2500)
    panel.left = QColor("#00c000")
    panel.repaint()
    changed = time.time()
    wait(1500)
    for w in (session.bar, session.frame):        # they hide from screenshots: this is to see them
        mac._send(mac._ns_window(w), b"setSharingType:", 1, argtypes=[mac.c_ulong])
    wait(200)
    screenshot("recording_running")
    for w in (session.bar, session.frame):
        mac._send(mac._ns_window(w), b"setSharingType:", 0, argtypes=[mac.c_ulong])
    session.toggle()
    ok(wait_for(lambda: done or failed, 12000), "it stops by itself after Stop")
    ok(not failed, f"nothing went wrong ({failed})")
    if not done:
        return
    video = done[0]
    shutil.copy(video, OUT / "recording.mp4")
    info = probe(video)
    note(next((l.strip() for l in info.splitlines() if "Video:" in l), "no video stream"))
    want = f"{session.w}x{session.h}"
    ok(want in info, f"the video is the chosen area in device pixels ({want})")
    ok("h264" in info and "yuv420p" in info, "H.264, in a format every player reads")
    ok(inputs.log_file(video).exists(), "the mouse and key notes are next to it")
    first = session._first_frame
    note(f"first frame {first - started if first else None} s after the start was asked for; launched {session._launched - started}")
    ok(first and 0 <= first - session._launched < 5, "the first frame's time is usable, on the wall clock")
    frames = subprocess.run([ffmpeg_path, "-hide_banner", "-i", str(video), "-map", "0:v", "-c", "copy", "-f", "null", "-"],
                            capture_output=True, text=True).stderr
    note(frames.strip().splitlines()[-2] if len(frames.strip().splitlines()) > 1 else frames)
    still = OUT / "recording_frame.png"
    # a frame from before the panel changes: ffmpeg can take 2 s to start, and the change comes
    # 2.5 s after recording was asked for, so a fixed second in could already be after it
    at = max(0.1, (changed - first) / 2) if first else 1
    subprocess.run([ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at:.2f}", "-i", str(video),
                    "-frames:v", "1", str(still)], check=False)
    frame = QImage(str(still))
    ok(not frame.isNull() and frame.width() == 400, "a frame of it can be read")
    left, right, outside = frame.pixelColor(100, 100), frame.pixelColor(250, 100), frame.pixelColor(10, 10)
    note(f"left of the panel {left.name()}, right {right.name()}, outside {outside.name()}")
    ok(left.red() > 150 and left.green() < 90, "the video shows the screen, not just black")
    ok(right.blue() > 150 and right.red() < 90, "and the right part of it")
    ok(outside.red() < 90 and outside.blue() < 90, "cut out at the right place")
    raw = subprocess.run([ffmpeg_path, "-hide_banner", "-loglevel", "error", "-i", str(video), "-vf",
                          "crop=20:20:90:90,scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True).stdout
    frames = [raw[i:i + 3] for i in range(0, len(raw), 3)]
    index = next((i for i, c in enumerate(frames) if c[1] > 110 and c[0] < 90), None)
    ok(index is not None, f"the moment the panel changes is in the video (frame {index} of {len(frames)})")
    if index is not None and first:
        shown = index * 1000 / 30
        expected = (changed - first) * 1000
        note(f"it shows at {shown:.0f} ms, the labels would say {expected:.0f} ms: {shown - expected:+.0f} ms")
        ok(abs(shown - expected) < 100, "labels and video line up")
    panel.close()
    global recorded
    recorded = video

    # with the microphone: nobody has tried that yet
    session = recorder.RecordSession(shot, QRect(20, 70, 200, 120), settings_store, ffmpeg_path)
    done, failed = [], []
    session.finished.connect(done.append)
    session.failed.connect(failed.append)
    session.start()
    wait(300)
    note(f"microphones offered: {session.mics}")
    session.bar.mic.setEnabled(True)
    session.bar.mic.setChecked(True)
    session.toggle()
    wait(3000)
    session.toggle()
    ok(wait_for(lambda: done or failed, 12000) and not failed, f"recording with the microphone works ({failed})")
    if done:
        info = probe(done[0])
        note(next((l.strip() for l in info.splitlines() if "Audio:" in l), "no audio stream"))
        ok("Audio: aac" in info, "the video has sound")
        ok("Video: h264" in info and "200x120" in info, "and the picture")


class ColorPanel(QWidget):
    """Something to see in a recording: this Mac's desktop is plain black."""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.left = QColor("#e00000")

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(0, 0, self.width() // 2, self.height(), self.left)
        p.fillRect(self.width() // 2, 0, self.width() // 2, self.height(), QColor("#0000e0"))


def test_retina():
    """This Mac has no Retina screen. The sums, at least, can be checked."""
    if not ffmpeg_path:
        return
    real = capture.grab_all()[0]
    pm = QPixmap(real.geo.width() * 2, real.geo.height() * 2)
    img = pm.toImage()
    shot = capture.ScreenShot(real.screen, img, pm, 2.0, QPoint(real.geo.x(), real.geo.y()), QRect(real.geo), real.name)
    session = recorder.RecordSession(shot, QRect(10, 20, 101, 50), settings_store, ffmpeg_path)
    ok((session.screen_x, session.screen_y, session.w, session.h) == (20, 40, 202, 100),
       f"a Retina area is cut out in device pixels ({session.screen_x}, {session.screen_y}, {session.w}, {session.h})")
    args = media.record_args("ffmpeg", session.screen_x, session.screen_y, session.w, session.h, Path("o.mp4"), screen=1)
    ok("crop=202:100:20:40" in args and "Capture screen 1" in args, f"and that is what ffmpeg is told ({args})")
    ok(capture.CaptureSession._phys_to_local((110, 120, 310, 220), shot, shot.geo) == QRect(110, 120, 200, 100),
       "window rectangles stay in points")
    session.discard()


def test_scrolling():
    if not mac.can_post_events():
        blocked.append("automatic scrolling: this machine doesn't allow synthetic scrolling")
        return
    import random
    random.seed(7)
    page = QImage(300, 3000, QImage.Format_RGB32)
    p = QPainter(page)
    for y in range(0, 3000, 4):
        p.fillRect(0, y, 300, 4, QColor(random.randrange(256), random.randrange(256), random.randrange(256)))
    p.end()
    label = QLabel()
    label.setPixmap(QPixmap.fromImage(page))
    view = QScrollArea()
    view.setWidget(label)
    view.setGeometry(100, 80, 330, 420)
    view.show()
    view.raise_()
    wait(800)
    shot = capture.grab_all()[0]
    corner = view.viewport().mapToGlobal(QPoint(0, 0))
    grab = scrolling.ScrollCapture(shot, QRect(corner.x() + 5, corner.y() + 5, 280, 300), True)
    ok(grab.can_auto_scroll, "it can scroll by itself here")
    done = []
    grab.finished.connect(done.append)
    grab.cancelled.connect(lambda: done.append(None))
    grab.start()
    finished = wait_for(lambda: done, 45000)
    note(f"scrolled the page to {view.verticalScrollBar().value()} of {view.verticalScrollBar().maximum()}")
    ok(view.verticalScrollBar().value() > 0, "the page really scrolled, in the right direction")
    if not finished:
        grab.finish()
    ok(done and done[0] is not None, "a picture came out")
    if done and done[0] is not None:
        done[0].save(str(OUT / "scrolled.png"))
        note(f"{done[0].width()}x{done[0].height()}")
        ok(done[0].height() > 1000, "much taller than the area")
    view.close()
    wait(200)


recorded = None


def test_tracker():
    inputs._MacReader.layout = mac.key_chars()
    r = inputs._MacReader()
    buttons, keys, pos = r.read()
    ok(isinstance(buttons, set) and isinstance(keys, set) and len(pos) == 2, f"the state reads ({buttons}, {keys}, {pos})")
    ok(not buttons and not keys, "nothing is held")
    ok("A" in r.keys.values() and "Cmd" in r.keys.values() and "F5" in r.keys.values(), "keys have names")
    start = time.perf_counter()
    for _ in range(200):
        r.read()
    idle_ms = (time.perf_counter() - start) / 200 * 1000
    start = time.perf_counter()
    for _ in range(50):
        {name for code, name in r.keys.items() if mac.key_down(code)}
    scan_ms = (time.perf_counter() - start) / 50 * 1000
    note(f"one look: {idle_ms:.2f} ms when nothing happens, {scan_ms:.2f} ms when it scans every key")
    ok(scan_ms < 8, "looking stays well within the 16 ms between looks")
    t = inputs.Tracker((0, 0, 400, 400))
    t.start()
    if mac.can_post_events():
        create = mac.cg.CGEventCreateMouseEvent
        create.argtypes = [mac.c_void_p, mac.c_uint32, mac._Point, mac.c_uint32]
        create.restype = mac.c_void_p
        for kind in (1, 2):
            e = create(None, kind, mac._Point(200, 200), 0)
            mac.cg.CGEventPost(0, e)
            mac.cf.CFRelease(e)
            wait(150)
        key = mac.cg.CGEventCreateKeyboardEvent
        key.argtypes = [mac.c_void_p, mac.c_uint16, mac.c_bool]
        key.restype = mac.c_void_p
        for down in (True, False):
            e = key(None, 0x00, down)
            mac.cg.CGEventPost(0, e)
            mac.cf.CFRelease(e)
            wait(150)
    wait(300)
    t.finish()
    note(f"events: {t.events}")
    if mac.can_post_events():
        ok(any("Left Mouse" in held for _t, held in t.events), "a click is noticed")
        ok(any(chars for _t, chars in t.events if any(c == mac.key_chars()[0][0].upper() for c in chars)), "a key is noticed")
    else:
        blocked.append("noticing real clicks and keys: this machine doesn't allow synthetic ones")
    ok(inputs.label(["Left Mouse", "Cmd", "Shift"]) == "Shift + Cmd + Left Mouse", "labels read as on the other systems")


def test_scroll_event():
    event = mac.cg.CGEventCreateScrollWheelEvent(None, 1, 1, mac.c_int32(-6))
    ok(event, "a scroll event can be made")
    field = mac.cg.CGEventGetIntegerValueField
    field.argtypes = [mac.c_void_p, mac.c_uint32]
    field.restype = mac.ctypes.c_int64
    AXIS1 = 11
    ok(field(event, AXIS1) == -6, f"with the amount it was given, on Apple Silicon too ({field(event, AXIS1)})")
    mac.cf.CFRelease(event)
    mac.scroll_wheel_at(100, 100, -1)
    ok(True, "scrolling at a place doesn't crash")


PROBE = """
import ctypes, json, sys, time
sys.path.insert(0, sys.argv[1])
from clipshot import platform_mac as mac
mac.cg.CGPreflightListenEventAccess.restype = ctypes.c_bool
with open(sys.argv[2], "w", buffering=1) as out:
    out.write(json.dumps({"listen": mac.cg.CGPreflightListenEventAccess(), "screen": mac.has_screen_access(),
                          "accessibility": mac.can_post_events()}) + chr(10))
    end = time.time() + float(sys.argv[3])
    while time.time() < end:
        out.write(json.dumps({"t": time.time(), "key": bool(mac.key_down(0)), "shift": bool(mac.key_down(0x38)),
                              "button": bool(mac.button_down(0)), "since": mac.seconds_since_input()}) + chr(10))
        time.sleep(0.02)
"""


def test_keys_without_permission():
    """A background job has no permissions of its own, which is closest to an app freshly installed
    on a real Mac. It watches while this test presses a key, a modifier and a mouse button."""
    mac.cg.CGPreflightListenEventAccess.restype = mac.c_bool
    # without it: the bar says so and offers the way there, and macOS's question comes only once
    real = mac.can_read_keys, mac.ask_to_read_keys, mac.open_privacy_settings
    asked, opened = [], []
    mac.can_read_keys = lambda: False
    mac.ask_to_read_keys = lambda: asked.append(1)
    mac.open_privacy_settings = opened.append
    settings_store.asked_key_access = False
    try:
        shot = capture.grab_all()[0]
        for _ in range(2):
            session = recorder.RecordSession(shot, QRect(300, 200, 300, 200), settings_store, ffmpeg_path or "ffmpeg")
            session.start()
            wait(300)
            bar = session.bar
            ok(not bar.allow_keys.isHidden() and bar.allow_keys.isVisible(), "without it, the bar offers Allow keys…")
            ok(bar.width() >= bar.sizeHint().width(), "and has room for it")
            shown = len(asked)
            session.discard()
            wait(200)
        ok(shown == 1, f"macOS's own question comes only once ({shown})")
        bar_session = recorder.RecordSession(shot, QRect(300, 200, 300, 200), settings_store, ffmpeg_path or "ffmpeg")
        bar_session.start()
        wait(200)
        bar_session.bar.allow_keys.click()
        ok(opened == ["ListenEvent"] and len(asked) == 2, f"the button goes to the right place ({opened})")
        bar_session.bar.set_recording()
        ok(bar_session.bar.inputs_on.text() == "Mouse on, keys off" and bar_session.bar.allow_keys.isHidden(),
           "and while recording, the bar says keys are off")
        bar_session.discard()
        wait(200)
    finally:
        mac.can_read_keys, mac.ask_to_read_keys, mac.open_privacy_settings = real
        settings_store.asked_key_access = False

    note(f"this test's own process: listen {mac.cg.CGPreflightListenEventAccess()}, "
         f"accessibility {mac.can_post_events()}, screen {mac.has_screen_access()}")
    folder = Path(tempfile.mkdtemp())
    script, out = folder / "probe.py", folder / "probe.jsonl"
    script.write_text(PROBE)
    label = "io.github.tob1wanken0bi.clipshot.probe"
    subprocess.run(["launchctl", "remove", label], capture_output=True)
    started = subprocess.run(["launchctl", "submit", "-l", label, "-o", str(folder / "o.txt"), "-e", str(folder / "e.txt"),
                              "--", sys.executable, str(script), str(ROOT), str(out), "25"],
                             capture_output=True, text=True)
    note(f"background job: {started.returncode} {started.stderr[:200]}")
    began = time.time()
    watching = wait_for(lambda: out.exists() and out.read_text().count(chr(10)) > 5, 20000)
    note(f"it was watching after {time.time() - began:.1f} s: {watching}")
    wait(500)
    marks = {}

    def hold(name, down, up):
        marks[name] = time.time()
        down()
        wait(500)
        up()
        wait(600)
        marks[name + " end"] = time.time()

    mouse("move", 500, 500)
    own = []
    hold("key", lambda: key_event(0x00, True), lambda: (own.append(bool(mac.key_down(0))), key_event(0x00, False)))
    hold("shift", lambda: key_event(0x38, True, 0x20000), lambda: key_event(0x38, False))
    hold("button", lambda: mouse("down", 500, 500), lambda: mouse("up", 500, 500))
    note(f"this test's own process saw the key: {own}")
    wait(3000)
    subprocess.run(["launchctl", "remove", label], capture_output=True)
    note(f"its errors: {(folder / 'e.txt').read_text()[-400:] if (folder / 'e.txt').exists() else 'none'}")
    if not out.exists():
        note("no output from the background job")
        return
    lines = [json.loads(line) for line in out.read_text().splitlines() if line.strip()]
    note(f"background job's permissions: {lines[0]}")
    rows = lines[1:]
    for name, field in (("key", "key"), ("shift", "shift"), ("button", "button")):
        during = [r for r in rows if marks[name] <= r["t"] <= marks[name] + 0.5]
        note(f"while {name} was held: {sum(r[field] for r in during)} of {len(during)} looks saw it; "
             f"seconds since input fell to {min((r['since'] for r in during), default=None)}")
    quiet = [r["since"] for r in rows if marks["button end"] + 1.5 < r["t"] < marks["button end"] + 3]
    note(f"with nothing happening, seconds since input climbed to {max(quiet, default=None)}")


def test_scrubby_zoom():
    img = QImage(1800, 1400, QImage.Format_RGB32)
    img.fill(QColor("#4477aa"))
    ed = EditorWindow(settings_store)
    ed.resize(1100, 720)
    ok(ed.open_doc(document.from_image(img)), "a capture opens for zooming")
    ed.show()
    wait(600)
    view, vp = ed.view, ed.view.viewport()
    ed.select_tool("select")
    ed.raise_()
    ed.activateWindow()
    at = QPoint(300, 300)
    hot = vp.mapToGlobal(at)
    mouse("move", hot.x(), hot.y())
    mouse("down", hot.x(), hot.y())           # a real click makes this the active app
    mouse("up", hot.x(), hot.y())
    wait(800)
    view.setFocus()
    ok(ed.isActiveWindow(), "the editor has the keyboard")
    ed.select_tool("pen")
    # real keys and a real button, as they reach an app: macOS and Qt change what they mean
    for name, first, second in (("Space, then ⌘", 0x31, CMD_KEY), ("⌥ Space", OPTION_KEY, 0x31),
                                ("Space, then ⌥", 0x31, OPTION_KEY), ("⌃ Space", CONTROL_KEY, 0x31)):
        view.set_zoom(1.0)
        wait(300)                             # the scrollbars come up, which moves the picture
        anchor = view.mapToScene(at)
        held = 0
        for code in (first, second):
            held |= FLAGS.get(code, 0)
            key_event(code, True, held)
            wait(80)
        ok(view._space, f"{name}: Space is noticed")
        ok(vp.cursor().shape() == Qt.SizeVerCursor, f"the cursor shows up and down ({vp.cursor().shape()})")
        mouse("move", hot.x(), hot.y(), held)
        mouse("down", hot.x(), hot.y(), held)
        wait(80)
        for y in range(4, 121, 4):
            mouse("drag", hot.x(), hot.y() - y, held)
            wait(8)
        wait(200)
        ok(abs(view.zoom() - 2.0) < 0.05, f"dragged up: zooms in ({view.zoom():.2f})")
        drift = view.mapFromScene(anchor) - at
        ok(drift.manhattanLength() <= 2, f"around the spot pressed ({drift.x()}, {drift.y()})")
        for y in range(116, -121, -4):
            mouse("drag", hot.x(), hot.y() - y, held)
            wait(8)
        wait(200)
        ok(abs(view.zoom() - 0.5) < 0.05, f"dragged down: zooms out ({view.zoom():.2f})")
        mouse("up", hot.x(), hot.y() + 120, held)
        for code in (second, first):
            held &= ~FLAGS.get(code, 0)
            key_event(code, False, held)
            wait(80)
        wait(200)
        ok(view._scrub is None and not view._space, "letting go ends it")
        mouse("move", hot.x(), hot.y())
    ok(not [i for i in view.scene().items() if getattr(i, "is_annotation", False)], "and nothing gets drawn")
    view.set_zoom(1.0)
    wait(300)
    mouse("down", hot.x(), hot.y())
    for y in range(4, 61, 8):
        mouse("drag", hot.x(), hot.y() - y)
    mouse("up", hot.x(), hot.y() - 60)
    wait(300)
    ok(view.zoom() == 1.0 and [i for i in view.scene().items() if getattr(i, "is_annotation", False)],
       "afterwards, the pen draws again")
    ed.undo.clear()
    ed.close()
    wait(300)


def test_editor():
    img = QImage(900, 560, QImage.Format_RGB32)
    img.fill(QColor("#4477aa"))
    path = save_dir / "ClipShot_test.png"
    img.save(str(path))
    for name in ("light", "dark"):
        theme.apply(name)
        ed = EditorWindow(settings_store)
        ed.resize(1200, 800)
        ed.move(60, 60)
        doc = document.load(path) or document.from_image(img)
        ok(ed.open_doc(doc), f"a capture opens in the editor ({name})")
        ed.show()
        ed.raise_()
        wait(900)
        screenshot(f"editor_{name}")
        ed.grab().save(str(OUT / f"editor_{name}_widget.png"))
        ok("⌘C" in ed.act_copy.toolTip(), f"the tips use Mac keys ({ed.act_copy.toolTip()})")
        line = StrokeItem(QColor("red"), 10)
        for x in range(100, 501, 20):
            line.add_point(QPointF(x, 100))
        ed.push(AddCommand(ed.scene, [line]))
        ed.select_tool("eraser")
        at = ed.view.mapFromScene
        ed.view._begin_erase(QPointF(at(QPointF(300, 60))))
        ed.view._erase(QPointF(at(QPointF(300, 140))))
        ed.view._end_erase()
        red = [ed.render_image().pixelColor(x, 100).green() < 60 for x in (200, 300, 400)]
        ok(red == [True, False, True], f"the eraser only takes the part of a pen line it goes over ({red})")
        ed.do_undo()
        ok(ed.render_image().pixelColor(300, 100).green() < 60, "and undo brings that part back")
        marker = StrokeItem(QColor("#FFE100"), 20, highlighter=True)
        for x in range(100, 501, 20):
            marker.add_point(QPointF(x, 300))
        plain, _ = ed.render_image().pixelColor(200, 300), ed.push(AddCommand(ed.scene, [marker]))
        ed.view._begin_erase(QPointF(at(QPointF(300, 260))))
        ed.view._erase(QPointF(at(QPointF(300, 340))))
        ed.view._end_erase()
        marked = [ed.render_image().pixelColor(x, 300) != plain for x in (200, 300, 400)]
        ok(marked == [True, False, True], f"and only that part of a highlighter line ({marked})")
        ed.do_undo()
        ed.do_undo()
        ed.select_tool("select")
        for kind, x, mods, chosen in ((QEvent.MouseButtonPress, 60, Qt.NoModifier, False),
                                      (QEvent.MouseMove, 150, Qt.NoModifier, True),
                                      (QEvent.MouseButtonRelease, 150, Qt.NoModifier, True),
                                      (QEvent.MouseButtonPress, 60, Qt.ControlModifier, True),   # ⌘
                                      (QEvent.MouseMove, 150, Qt.ControlModifier, False),
                                      (QEvent.MouseButtonRelease, 150, Qt.ControlModifier, False)):
            where = QPointF(at(QPointF(x, 60 if x == 60 else 140)))
            held = Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton
            qapp.sendEvent(ed.view.viewport(), QMouseEvent(
                kind, where, ed.view.viewport().mapToGlobal(where),
                Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton, held, mods))
            if line.isSelected() != chosen:
                break
        else:
            chosen = None
        ok(chosen is None, "dragging a rectangle selects, and with ⌘ it deselects")
        ink = StrokeItem(QColor("#000000"), 6, pressure=True)
        for i in range(400):
            ink.add_point(QPointF(10 + i, 60 + 40 * math.sin(i / 25)), 0.5 + 0.3 * math.sin(i / 40))
        live = ink.path().elementCount()
        ink._rebuild()
        ok(live == ink.path().elementCount() and live < 5000,
           f"a pressure stroke is one clean outline ({live} elements)")
        soft = QImage(200, 40, QImage.Format_Grayscale8)
        soft.fill(0)
        ink = StrokeItem(QColor("#FFFFFF"), 6, pressure=True)
        for i in range(60):
            ink.add_point(QPointF(10 + i * 3, 10 + i * 0.3), 0.6)
        painter = QPainter(soft)
        ink._paint_ink(painter)
        painter.end()
        shades = {soft.pixelColor(100, y).red() for y in range(40)} | \
                 {soft.pixelColor(103, y).red() for y in range(40)} | \
                 {soft.pixelColor(106, y).red() for y in range(40)}
        ok(len(shades - {0, 255}) >= 3, f"its edges are antialiased ({len(shades)} shades)")
        size, was = ed.base_rect().size(), QPointF(line.pos())
        for x in (-300, 0):
            before = QPointF(line.pos())
            line.setPos(was + QPointF(x, 0))
            ed.push(MoveCommand([line], [before], [QPointF(line.pos())]))
            if x:
                ok(ed.base_rect().width() > size.width(), f"the canvas grows ({ed.base_rect().width()})")
                was += QPointF(ed.base_rect().width() - size.width(), 0)     # everything moved along
        ok(ed.base_rect().size() == size, f"and shrinks again ({ed.base_rect().width()})")
        ed.undo.clear()
        ed.select_tool("pen")
        size = ed.current_style()[1]
        for text, mods, code in (("]", Qt.NoModifier, Qt.Key_BracketRight),
                                 ("]", Qt.AltModifier, Qt.Key_BracketRight)):     # German: ⌥6
            qapp.sendEvent(ed.view, QKeyEvent(QEvent.KeyPress, code, mods, text))
        ok(ed.current_style()[1] >= size + 2, f"] makes the tool larger ({size} -> {ed.current_style()[1]})")
        ed.close()
        wait(300)
    theme.apply("system")


def test_player():
    if not recorded:
        blocked.append("the player: no recording")
        return
    log = inputs.log_file(recorded)
    data = json.loads(log.read_text())
    data["events"] = [[300, ["Cmd", "Left Mouse"]], [2500, []]]
    log.write_text(json.dumps(data))
    ed = EditorWindow(settings_store)
    ed.resize(1100, 720)
    ed.move(80, 60)
    ok(ed.open_path(recorded), "the recording opens in the player")
    ed.show()
    ed.raise_()
    wait(1500)
    page = ed.video if hasattr(ed, "video") else None
    note(f"player page: {type(page).__name__ if page else 'not found by that name'}")
    ok(page.show_inputs.isVisibleTo(page), "the Show mouse & keys box is there")
    page.show_inputs.setChecked(True)
    page.player.setPosition(1000)
    wait(1200)
    ok(page.badge.isVisible(), "the label shows on the video")
    screenshot("player")
    page.player.play()
    wait(1000)
    page.player.pause()
    ok(page.player.position() > 1000, f"it plays ({page.player.position()} ms)")
    page.player.setPosition(0)
    wait(400)
    shown = []
    page.screen.videoSink().videoFrameChanged.connect(
        lambda f: shown.append(f.startTime() // 1000) if f.isValid() else None)
    fd = page.frame_ms()
    for name, step, start in (("→", {"frames": 1}, fd), ("→", {"frames": 1}, 2 * fd), ("←", {"frames": -1}, fd),
                              ("⇧→", {"ms": 1000}, fd + 1000), ("⇧←", {"ms": -1000}, fd)):
        shown.clear()
        page.step(**step)
        wait_for(lambda: shown, 1500)
        wait(150)
        at = shown[-1] if shown else None
        ok(at is not None and abs(at - start) <= fd / 2 + 1, f"{name} lands on the frame at {start:.0f} ms ({at})")

    # what the Export buttons run
    overlay = page.inputs_log.write_overlay(Path(tempfile.mkdtemp()), 500, 2000)
    ok(overlay, "the mouse and key labels can be drawn for an export")
    cut = save_dir / "ClipShot_test_export.mp4"
    done = subprocess.run(media.export_mp4_args(ffmpeg_path, recorded, cut, 500, 2000, overlay=overlay),
                          capture_output=True, text=True)
    frames = re.findall(r"frame=\s*(\d+)", done.stdout)
    ok(done.returncode == 0 and frames and abs(int(frames[-1]) - 45) <= 1,
       f"an MP4 export keeps the chosen part, labels burned in ({frames[-1:]} frames) {done.stderr[-300:]}")
    plain = save_dir / "ClipShot_test_plain.mp4"
    subprocess.run(media.export_mp4_args(ffmpeg_path, recorded, plain, 500, 2000), capture_output=True, text=True)
    pictures = []
    for video in (cut, plain):
        png = video.with_suffix(".png")
        subprocess.run([ffmpeg_path, "-loglevel", "error", "-y", "-i", str(video), "-frames:v", "1", str(png)], check=False)
        pictures.append(QImage(str(png)))
        png.unlink(missing_ok=True)
    ok(changed(*pictures) > 50, f"and the labels are in the picture ({changed(*pictures)} pixels)")
    plain.unlink(missing_ok=True)
    gif = save_dir / "ClipShot_test.gif"
    done = subprocess.run(media.export_gif_args(ffmpeg_path, recorded, gif, 0, 2000, 10, 240, overlay=overlay),
                          capture_output=True, text=True)
    ok(done.returncode == 0 and QImage(str(gif)).width() == 240, f"a GIF can be exported from it {done.stderr[-300:]}")
    ed.close()
    wait(300)
    ed = EditorWindow(settings_store)
    ed.resize(900, 600)
    ok(ed.open_path(gif), "a GIF opens in the player")
    ed.show()
    wait(1200)
    ok(ed.video.player.duration() > 1000, f"and knows how long it is ({ed.video.player.duration()} ms)")
    screenshot("player_gif")
    ed.close()
    wait(300)


def test_settings():
    dlg = SettingsDialog(settings_store)
    ok(list(dlg.hotkeys) == list(settings.HOTKEYS) and dlg.ok_button.isEnabled(), "Settings shows the hotkeys, and no two keys clash")
    ok(dlg.tablet is None, "and no Windows tablet choice")
    ok(dlg.check_now is not None and dlg.check_now.isVisibleTo(dlg), "and a button to check for updates now")
    dlg.show()
    wait(500)
    dlg.grab().save(str(OUT / "settings.png"))
    notes = [n for n in dlg.findChildren(QLabel) if n.wordWrap() and n.isVisible()]
    cut = [n.text()[:30] for n in notes if n.height() < n.heightForWidth(n.width())]
    ok(notes and not cut, f"no note is cut off ({len(notes)} notes, cut: {cut})")
    dlg.tabs.setCurrentIndex(1)
    wait(300)
    dlg.grab().save(str(OUT / "settings_shortcuts.png"))
    dlg.hotkeys["hotkey_capture"].setKeySequence(QKeySequence("Ctrl+Alt+K"))
    pen = dlg.keys["tool_pen"]
    pen.setKeySequence(QKeySequence("A"))
    ok(not dlg.ok_button.isEnabled(), f"a key can't be used twice ({dlg.problem.text()})")
    pen.setKeySequence(QKeySequence("X"))
    dlg.accept()
    ok(settings_store.shortcut("tool_pen") == ["X"], "a new key for a tool is saved")
    settings_store.set_shortcut("tool_pen", "B")
    ok(not settings_store._s.contains("shortcut_tool_pen"), "and gone when set back to the default")
    ok(settings_store.hotkey_capture == "Ctrl+Alt+K", f"a new hotkey is saved ({settings_store.hotkey_capture})")
    settings_store._s.remove("hotkey_capture")
    home = Path(tempfile.mkdtemp())
    real_home = Path.home
    Path.home = staticmethod(lambda: home)
    try:
        s = Settings()
        ok(not s.start_with_os, "starting at sign-in is off at first")
        s.start_with_os = True
        ok(s.start_with_os, "it can be turned on")
        data = plistlib.loads(settings._mac_autostart_file().read_bytes())
        note(str(data))
        ok(data["RunAtLoad"] and data["ProgramArguments"][-1] == "--background", "it starts ClipShot in the background")
        ok(Path(data["ProgramArguments"][0]).exists(), "with a program that exists")
        s.start_with_os = False
        ok(not s.start_with_os, "and off again")
    finally:
        Path.home = real_home


def test_library_keys():
    ok(library.TRASH == "Trash", "the Mac's word for the recycle bin")


def test_built_app():
    app = ROOT / "dist" / "ClipShot.app"
    exe = app / "Contents" / "MacOS" / "ClipShot"
    ok(exe.exists(), f"the app was built ({exe})")
    r = subprocess.run([str(exe), "--help"], capture_output=True, text=True, timeout=60)
    ok(r.returncode == 0 and "--capture" in r.stdout, f"it starts ({r.returncode}) {r.stderr[-300:]}")
    plist = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    ok(plist.get("NSMicrophoneUsageDescription"), "it says why it wants the microphone")
    ok(plist.get("CFBundleIdentifier") == "io.github.tob1wanken0bi.clipshot", plist.get("CFBundleIdentifier"))
    from clipshot import __version__
    shown = (plist.get("CFBundleShortVersionString"), plist.get("CFBundleVersion"))
    ok(shown == (__version__, __version__), f"Finder shows its version {shown}, not 0.0.0")
    parts = [f for name in ("QtCore", "QtGui", "QtWidgets", "QtMultimedia")
             for f in (app / "Contents" / "Frameworks").rglob(f"{name}.framework/Versions/A/{name}")]
    needs = {}
    for part in parts + ([Path(ffmpeg_path)] if ffmpeg_path else []):
        built = subprocess.run(["vtool", "-show-build", str(part)], capture_output=True, text=True).stdout
        needs[part.name] = max(((int(a), int(b)) for a, b in re.findall(r"minos (\d+)\.(\d+)", built)), default=None)
    promised = tuple(int(n) for n in plist.get("LSMinimumSystemVersion", "0.0").split(".")[:2])
    ok(len(needs) >= 4 and None not in needs.values() and promised >= max(needs.values()),
       f"it asks for a macOS its parts can run on ({promised}; they need {needs})")
    signed = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True, text=True)
    ok(signed.returncode == 0, f"its signature holds {signed.stderr[-300:]}")
    ok((app / "Contents" / "Resources" / "clipshot.icns").exists(), "it has its icon")
    dmgs = list((ROOT / "dist").glob("*.dmg"))
    ok(dmgs, f"and the disk image is there ({[d.name for d in dmgs]}, {[d.stat().st_size // 1000000 for d in dmgs]} MB)")

    def running():
        return subprocess.run(["pgrep", "-f", str(exe)], capture_output=True, text=True).stdout.split()

    def ask(*args):
        p = subprocess.Popen([str(exe), *args])
        try:
            p.wait(30)
        except subprocess.TimeoutExpired:
            ok(False, f"a second start with {list(args)} hands over and ends")
            stack = subprocess.run(["sample", str(p.pid), "2"], capture_output=True, text=True).stdout
            note("where it hangs:\n" + "\n".join(line for line in stack.splitlines()
                                                    if "Thread" in line or "Py" in line or "Qt" in line)[:4000])
            note("ClipShot's log:\n" + mac.log_file().read_text()[-2500:])
            note(subprocess.run(["pgrep", "-fl", "ClipShot"], capture_output=True, text=True).stdout)
            p.kill()

    def captures(pattern):
        return len(list(save_dir.glob(pattern)))

    # started as a Mac starts apps: macOS treats it as an app of its own, with no permissions yet
    settings_store.asked_screen_access = False
    subprocess.Popen(["open", "-n", str(app), "--args", "--background"])
    wait(9000)
    ok(running(), "started like any app, it keeps running")
    log = mac.log_file()
    ok(log.exists() and "--- started" in log.read_text(), f"and keeps a log ({log})")
    ok("can read keys: False" in log.read_text(), "an app of its own has no Input Monitoring yet, and knows it")
    screenshot("app_started")
    ask()                          # a second start asks the running one for the editor
    wait(3000)
    ok(mac.list_windows(), "a second start opens the editor")
    screenshot("app_editor")
    ask("--capture")
    wait(2500)
    screenshot("app_first_prompt")
    ok(settings_store.asked_screen_access or Settings().asked_screen_access, "without permission, macOS asks")
    subprocess.run(["pkill", "-f", str(exe)], check=False)
    wait(1500)

    # started from here it shares this process's permission, so the whole flow can run
    with open(OUT / "app_stderr.txt", "w") as err:
        proc = subprocess.Popen([str(exe), "--background"], stdout=err, stderr=err)
        wait(7000)
        ok(proc.poll() is None, "with permission, it keeps running too")

        press(0x12, CMD_KEY, SHIFT_KEY)       # ⌘⇧1, the capture hotkey
        wait(2000)
        screenshot("app_hotkey")
        press(0x35)                           # Esc
        wait(1000)

        before = captures("*.png")
        ask("--capture")
        wait(1800)
        screenshot("app_overlay")
        mouse("move", 200, 200)
        mouse("down", 200, 200)
        for step in range(1, 9):
            mouse("drag", 200 + step * 40, 200 + step * 25)
        mouse("up", 520, 400)
        wait(2500)
        ok(captures("*.png") == before + 1, f"dragging an area saves a screenshot ({before} -> {captures('*.png')})")
        ok(mac.list_windows(), "and opens it in the editor")
        screenshot("app_captured")

        before = captures("*.mp4")
        ask("--video")
        wait(2000)
        press(0x24)                           # Enter: the whole screen
        wait(1500)
        screenshot("app_record_ready")
        room = QGuiApplication.primaryScreen().availableGeometry()
        shown = windows_of({int(p) for p in running()})
        bar = next((w for w in shown if w[3] < 900), None)
        ok(bar and room.top() <= bar[2] and bar[2] + bar[4] <= room.bottom() + 1,
           f"for the whole screen, the bar is clear of the Dock and menu bar ({bar}, room {room.getRect()})")
        press(0x24)                           # Enter on the bar: start
        wait(3500)
        ask("--video")                        # the video hotkey's job: stop
        ok(wait_for(lambda: captures("*.mp4") == before + 1, 10000), f"a recording through the real app is saved")
        wait(3000)
        screenshot("app_recorded")
        newest = max(save_dir.glob("*.mp4"), key=lambda f: f.stat().st_mtime)
        if ffmpeg_path:
            note(next((l.strip() for l in probe(newest).splitlines() if "Video:" in l), "no video stream"))
        ok(inputs.log_file(newest).exists(), "with its notes")
        note(f"notes: {inputs.log_file(newest).read_text()[:300] if inputs.log_file(newest).exists() else None}")

        # the video keys, pressed for real, on the video the app has just opened
        picture = screenshot("app_recorded")
        wait(800)
        still = changed(picture, screenshot("app_recorded"))
        for name, code, mods in (("→", 0x7C, ()), ("←", 0x7B, ()), ("⇧→", 0x7C, (SHIFT_KEY,)),
                                 ("⇧←", 0x7B, (SHIFT_KEY,)), ("Space", 0x31, ())):
            press(code, *mods)
            wait(800)
            now = screenshot("app_stepped")
            moved = changed(picture, now)
            ok(moved > still, f"{name} moves the video ({moved} pixels change, {still} without a key)")
            picture = now
        press(0x31)
        wait(500)

        # (macOS's own question from earlier is still on the screen, and counts as a window)
        with_editor = len(mac.list_windows())
        press(0x0D, CMD_KEY)                  # ⌘W closes the editor; the app stays
        wait(1500)
        ok(len(mac.list_windows()) == with_editor - 1, f"⌘W closes the editor ({with_editor} -> {len(mac.list_windows())} windows)")
        ok(proc.poll() is None, "and the app keeps running")
        screenshot("app_closed")
        subprocess.run(["open", str(app)], check=False)      # what clicking the Dock icon does
        wait(3000)
        ok(len(mac.list_windows()) == with_editor, "and the Dock icon opens it again")
        screenshot("app_reopened")

        press(0x0C, CMD_KEY)                  # ⌘Q
        ended = wait_for(lambda: proc.poll() is not None, 8000)
        ok(ended, "⌘Q quits it")
        if not ended:
            screenshot("app_not_quit")
            proc.kill()

    # what people do first: a fresh start with nothing open, an area dragged out for a video, the
    # Record button clicked, and the hotkey to stop
    with open(OUT / "app_stderr_fresh.txt", "w") as err:
        proc = subprocess.Popen([str(exe), "--background"], stdout=err, stderr=err)
        wait(7000)
        before = captures("*.mp4")
        press(0x1C, CMD_KEY, SHIFT_KEY)       # ⌘⇧8
        wait(2000)
        screenshot("app_video_overlay")
        mouse("move", 200, 200)
        mouse("down", 200, 200)
        for step in range(1, 9):
            mouse("drag", 200 + step * 40, 200 + step * 25)
        mouse("up", 520, 400)
        wait(3000)
        screenshot("app_video_dragged")
        shown = windows_of({int(p) for p in running()})
        note(f"after letting go: {shown}")
        bar = next((w for w in shown if w[2] >= 400 and w[3] < 900), None)
        ok(bar, "letting go of a dragged area brings up the recording bar")
        ok(any(w[1] < 200 and w[2] < 200 for w in shown), "and the frame around the area")
        if bar:
            x, y = bar[1] + bar[3] - 135, bar[2] + bar[4] // 2
            mouse("move", x, y)
            wait(300)
            mouse("down", x, y)
            mouse("up", x, y)
            wait(3500)
            screenshot("app_video_recording")
            note(subprocess.run(["pgrep", "-fl", "ffmpeg"], capture_output=True, text=True).stdout[:400])
            press(0x1C, CMD_KEY, SHIFT_KEY)
            ok(wait_for(lambda: captures("*.mp4") == before + 1, 10000), "clicking Record, then ⌘⇧8 saves it")
            wait(3000)
            newest = max(save_dir.glob("*.mp4"), key=lambda f: f.stat().st_mtime)
            if ffmpeg_path:
                stream = next((l.strip() for l in probe(newest).splitlines() if "Video:" in l), "")
                ok(re.search(r"\b320x200\b", stream), f"and it shows the dragged area ({stream})")

            # an area down to the Dock: the bar goes elsewhere, and the hotkey starts it too
            press(0x0D, CMD_KEY)              # ⌘W: the editor that opened
            wait(1000)
            before = captures("*.mp4")
            press(0x1C, CMD_KEY, SHIFT_KEY)
            wait(2000)
            mouse("move", 60, 60)
            mouse("down", 60, 60)
            for step in range(1, 9):
                mouse("drag", 60 + step * 110, 60 + step * 80)
            mouse("up", 950, 700)
            wait(3000)
            room = QGuiApplication.primaryScreen().availableGeometry()
            shown = windows_of({int(p) for p in running()})
            note(f"down to the Dock: {shown}, room {room.getRect()}")
            bar = next((w for w in shown if w[4] < 100), None)
            ok(bar and room.top() <= bar[2] and bar[2] + bar[4] <= room.bottom() + 1,
               "an area reaching the Dock leaves the bar in view")
            press(0x1C, CMD_KEY, SHIFT_KEY)   # starts it, with the bar nowhere to click
            wait(3000)
            press(0x1C, CMD_KEY, SHIFT_KEY)   # and stops it
            ok(wait_for(lambda: captures("*.mp4") == before + 1, 10000), "⌘⇧8 alone starts and stops a recording")
            wait(2000)
        else:
            subprocess.run(["sample", str(proc.pid), "2", "-file", str(OUT / "app_stuck.txt")],
                           capture_output=True, check=False)
            press(0x35)
        press(0x0C, CMD_KEY)
        if not wait_for(lambda: proc.poll() is not None, 8000):
            screenshot("app_fresh_not_quit")
            proc.kill()
    note("what it printed: " + (OUT / "app_stderr_fresh.txt").read_text()[-1500:])

    subprocess.run(["open", "-R", str(app)], check=False)
    wait(3000)
    screenshot("app_in_finder")

    crashes = list(Path.home().glob("Library/Logs/DiagnosticReports/ClipShot*"))
    ok(not crashes, f"no crash reports ({[c.name for c in crashes]})")
    for c in crashes:
        shutil.copy(c, OUT / c.name)
    note("what the app printed: " + (OUT / "app_stderr.txt").read_text()[-1500:])


def test_update_install():
    from clipshot import updates
    dmg = ROOT / "dist" / updates.mac_asset()
    ok(dmg.exists(), f"the disk image has the name updates look for ({dmg.name})")
    apps = Path(tempfile.mkdtemp(prefix="clipshot-apps-"))
    app = apps / "ClipShot.app"
    subprocess.run(["ditto", str(ROOT / "dist" / "ClipShot.app"), str(app)], check=True)
    (app / "Contents" / "old-version").write_text("the copy before the update")
    updates.install_mac(dmg, app)
    ok(not (app / "Contents" / "old-version").exists() and (app / "Contents" / "MacOS" / "ClipShot").exists(),
       "the app from the disk image replaced the old one")
    signed = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True, text=True)
    ok(signed.returncode == 0, f"and its signature holds {signed.stderr[-300:]}")
    r = subprocess.run([str(app / "Contents" / "MacOS" / "ClipShot"), "--help"], capture_output=True, text=True, timeout=60)
    ok(r.returncode == 0, "and it starts")
    mounted = subprocess.run(["hdiutil", "info"], capture_output=True, text=True).stdout
    ok(str(dmg) not in mounted, "the disk image isn't left mounted")
    old = apps / ".ClipShot-old.app"
    ok(old.exists(), "the old one waits for the next start")
    real_how, real_target = updates.how, updates.target
    updates.how, updates.target = (lambda: "mac"), (lambda kind: app)
    try:
        updates.clean_up()
    finally:
        updates.how, updates.target = real_how, real_target
    ok(not old.exists(), "which removes it")
    from clipshot.app import relaunch_environment
    leaked = {"_PYI_APPLICATION_HOME_DIR": "/gone", "_PYI_ARCHIVE_FILE": str(app), "_PYI_PARENT_PROCESS_LEVEL": "1"}
    real_env = dict(os.environ)
    os.environ.update(leaked)
    try:
        env = relaunch_environment()
    finally:
        os.environ.clear()
        os.environ.update(real_env)
    ok(not any(k in env for k in leaked) and env.get("PYINSTALLER_RESET_ENVIRONMENT") == "1"
       and env.get("PATH") == os.environ.get("PATH"),
       "the new copy starts without the old copy's PyInstaller variables")
    r = subprocess.run([str(app / "Contents" / "MacOS" / "ClipShot"), "--help"], env=env,
                       capture_output=True, text=True, timeout=60)
    ok(r.returncode == 0, "and starts with what is left")
    shutil.rmtree(apps, ignore_errors=True)


section("this Mac", test_system)
section("keys", test_keys)
section("hotkeys", test_hotkeys)
section("grabbing the screen", test_grab)
section("the capture overlay", test_overlay)
section("getting ffmpeg", test_ffmpeg)
section("recording", test_recording)
section("Retina sums", test_retina)
section("mouse and keys", test_tracker)
section("scroll events", test_scroll_event)
section("scrolling capture", test_scrolling)
section("the editor", test_editor)
section("scrubby zoom", test_scrubby_zoom)
section("keys without a permission", test_keys_without_permission)
section("the player", test_player)
section("settings and starting at sign-in", test_settings)
section("the recent captures bar", test_library_keys)
section("the built app", test_built_app)
section("installing an update", test_update_install)

print(f"\n{sum(results)}/{len(results)} passed", flush=True)
for item in blocked:
    print("NOT TESTED " + item, flush=True)
os._exit(0 if all(results) else 1)
