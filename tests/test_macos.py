"""Runs ClipShot's Mac code on a real Mac: GitHub's, from .github/workflows/macos.yml. Pictures of
what it saw go to tests/out. It starts the real app and changes its settings, so it refuses to
run anywhere else, where those would be somebody's own."""
import json
import os
import plistlib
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

from PySide6.QtCore import QEventLoop, QRect, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QKeySequence  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

qapp = QApplication(sys.argv[:1])
qapp.setApplicationName("ClipShot")
qapp.setOrganizationName("ClipShot")
qapp.setQuitOnLastWindowClosed(False)

from clipshot import (capture, document, ffmpeg_setup, inputs, library, media,  # noqa: E402
                      platform_mac as mac, recorder, settings, theme)
from clipshot.editor import EditorWindow  # noqa: E402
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
    hot = mac.Hotkeys({7: "Ctrl+Alt+Shift+F13", 8: "Print"}, pressed.append)
    failed = hot.start_and_wait()
    ok(failed == ["Print"], f"a hotkey is registered, and one that can't be says so ({failed})")
    second = mac.Hotkeys({9: "Ctrl+Alt+Shift+F13"}, pressed.append)
    note(f"the same keys registered twice: failed={second.start_and_wait()}")
    second.stop()
    if mac.can_post_events():
        down = mac.cg.CGEventCreateKeyboardEvent
        down.argtypes = [mac.c_void_p, mac.c_uint16, mac.c_bool]
        down.restype = mac.c_void_p
        flags = mac.cg.CGEventSetFlags
        flags.argtypes = [mac.c_void_p, mac.ctypes.c_uint64]
        for is_down in (True, False):
            event = down(None, 0x69, is_down)
            flags(event, 0x100000 | 0x80000 | 0x20000)
            mac.cg.CGEventPost(0, event)
            mac.cf.CFRelease(event)
        wait_for(lambda: pressed, 3000)
        ok(pressed == [7], f"pressing it reaches the app ({pressed})")
    else:
        blocked.append("pressing a hotkey: this machine doesn't allow synthetic keys")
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
    seen = screenshot("overlay")
    if mac.has_screen_access() and not seen.isNull():
        top = seen.pixelColor(seen.width() // 2, 2)
        before = ov.shot.image.pixelColor(ov.shot.image.width() // 2, 2)
        note(f"top row now {top.name()}, before {before.name()}")
        ok(top.value() < before.value() or before.value() < 40, "the menu bar is under the dimming")
    r = QRect(40, 60, 200, 120)
    session.finish(ov, r)
    wait(200)
    pictures = [g for g in got if isinstance(g, QImage)]
    ok(pictures and pictures[0].width() == round(200 * ov_dpr()), "choosing an area gives its picture in device pixels")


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
    ffmpeg_path = dlg.result_path
    ok(media.managed_ffmpeg() == ffmpeg_path, "ClipShot finds it again")
    version = subprocess.run([ffmpeg_path, "-hide_banner", "-version"], capture_output=True, text=True).stdout
    note(version.splitlines()[0])
    encoders = subprocess.run([ffmpeg_path, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    ok("libx264" in encoders, "it has the H.264 encoder recordings use")
    devices = subprocess.run([ffmpeg_path, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                             capture_output=True, text=True).stderr
    note(devices.replace("\n", " | ")[:600])
    ok("Capture screen 0" in devices, "it can see the screen")
    note(f"microphones: {media.list_microphones(ffmpeg_path)}")


def probe(path):
    r = subprocess.run([ffmpeg_path, "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    return r.stderr


def test_recording():
    if not ffmpeg_path:
        blocked.append("recording: no ffmpeg")
        return
    shot = capture.grab_all()[0]
    session = recorder.RecordSession(shot, QRect(50, 40, 300, 200), settings_store, ffmpeg_path)
    done, failed = [], []
    session.finished.connect(done.append)
    session.failed.connect(failed.append)
    session.start()
    wait(500)
    screenshot("recording_ready")
    behaviour = mac._send(mac._ns_window(session.bar), b"collectionBehavior", restype=mac.c_ulong)
    ok(behaviour & 1, "the bar stays when switching Spaces")
    share = mac._send(mac._ns_window(session.frame), b"sharingType", restype=mac.c_ulong)
    ok(share == 0, "the frame is hidden from screen grabs")
    session.bar.mic.setChecked(False)
    session.toggle()
    ok(session.state == recorder.RECORDING, "recording starts")
    started = time.time()
    wait(4000)
    screenshot("recording_running")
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
    subprocess.run([ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y", "-ss", "1", "-i", str(video),
                    "-frames:v", "1", str(still)], check=False)
    ok(still.exists(), "a frame of it can be read")
    global recorded
    recorded = video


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
        ok("⌘S" in ed.act_save.toolTip(), f"the tips use Mac keys ({ed.act_save.toolTip()})")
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
    if page is not None and hasattr(page, "show_inputs"):
        ok(page.show_inputs.isVisibleTo(page), "the Show mouse & keys box is there")
        page.show_inputs.setChecked(True)
        wait(900)
    screenshot("player")
    ed.close()
    wait(300)
    gif = save_dir / "ClipShot_test.gif"
    subprocess.run([ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y", "-i", str(recorded), "-t", "2",
                    "-vf", "fps=10,scale=240:-1", str(gif)], check=False)
    ok(gif.exists(), "a GIF can be exported from it")
    ed = EditorWindow(settings_store)
    ed.resize(900, 600)
    ok(ed.open_path(gif), "a GIF opens in the player")
    ed.show()
    wait(1200)
    screenshot("player_gif")
    ed.close()
    wait(300)


def test_settings():
    dlg = SettingsDialog(settings_store)
    ok(dlg.hk_capture.isVisibleTo(dlg), "Settings shows the hotkeys")
    ok(dlg.tablet is None, "and no Windows tablet choice")
    dlg.show()
    wait(500)
    dlg.grab().save(str(OUT / "settings.png"))
    dlg.hk_capture.setKeySequence(QKeySequence("Ctrl+Alt+K"))
    dlg.accept()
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
    signed = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True, text=True)
    ok(signed.returncode == 0, f"its signature holds {signed.stderr[-300:]}")
    ok((app / "Contents" / "Resources" / "clipshot.icns").exists(), "it has its icon")
    dmgs = list((ROOT / "dist").glob("*.dmg"))
    ok(dmgs, f"and the disk image is there ({[d.name for d in dmgs]}, {[d.stat().st_size // 1000000 for d in dmgs]} MB)")

    # the real thing: started as a Mac starts apps, with a second start asking it to capture
    proc = subprocess.Popen(["open", "-W", "-n", str(app), "--args", "--background"])
    wait(9000)
    alive = subprocess.run(["pgrep", "-f", str(exe)], capture_output=True, text=True).stdout.split()
    ok(alive, f"the app keeps running ({alive})")
    screenshot("app_started")
    subprocess.run([str(exe)], timeout=30, check=False)        # asks the running one for the editor
    wait(4000)
    screenshot("app_editor")
    if mac.has_screen_access():
        subprocess.run([str(exe), "--capture"], timeout=30, check=False)
        wait(3000)
        screenshot("app_capture")
    crashes = list(Path.home().glob("Library/Logs/DiagnosticReports/ClipShot*"))
    ok(not crashes, f"no crash reports ({[c.name for c in crashes]})")
    for c in crashes:
        shutil.copy(c, OUT / c.name)
    still = subprocess.run(["pgrep", "-f", str(exe)], capture_output=True, text=True).stdout.split()
    ok(still, "and it's still running")
    subprocess.run(["pkill", "-f", str(exe)], check=False)
    proc.wait(timeout=20)


section("this Mac", test_system)
section("keys", test_keys)
section("hotkeys", test_hotkeys)
section("grabbing the screen", test_grab)
section("the capture overlay", test_overlay)
section("getting ffmpeg", test_ffmpeg)
section("recording", test_recording)
section("mouse and keys", test_tracker)
section("scrolling", test_scroll_event)
section("the editor", test_editor)
section("the player", test_player)
section("settings and starting at sign-in", test_settings)
section("the recent captures bar", test_library_keys)
section("the built app", test_built_app)

print(f"\n{sum(results)}/{len(results)} passed", flush=True)
for item in blocked:
    print("NOT TESTED " + item, flush=True)
os._exit(0 if all(results) else 1)
