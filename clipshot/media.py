"""ffmpeg helpers: finding it, listing microphones, and building record/export commands."""
from __future__ import annotations

import glob
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QStandardPaths

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
NO_WINDOW = 0x08000000 if IS_WIN else 0      # CREATE_NO_WINDOW: no console flash
VIDEO_SUFFIXES = (".mp4", ".gif")      # GIFs open in the same player as recordings
INSTALL_HINT = ("ClipShot uses ffmpeg to record and export videos, but could not find it.\n\n"
                + ("Let ClipShot download it, or install it yourself with:\n"
                   "    winget install Gyan.FFmpeg\nand try again, or set its path in Settings."
                   if IS_WIN else
                   "Let ClipShot download it, or install it yourself with:\n"
                   "    brew install ffmpeg\nand try again, or set its path in Settings."
                   if IS_MAC else
                   "Someone with admin rights can install it with the package manager. On "
                   "Rocky Linux 9 it comes from RPM Fusion; run ./install-linux.sh to see the "
                   "commands."))


def is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_SUFFIXES


def find_ffmpeg(configured: str = "") -> str | None:
    """The ffmpeg to use: the one set in Settings, the one a shared copy of ClipShot keeps with
    the program, an installed one, or the copy ClipShot downloaded itself (see ffmpeg_setup)."""
    if configured and Path(configured).is_file():
        return configured
    return shared_ffmpeg() or _installed_ffmpeg() or managed_ffmpeg()


def _installed_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if not found and IS_MAC:
        # an app started from the Finder doesn't get the PATH of a Terminal
        for d in ("/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin"):
            if os.access(f"{d}/ffmpeg", os.X_OK):
                return f"{d}/ffmpeg"
    if found or not IS_WIN:
        return found
    # an installer's PATH change only reaches programs started after it, so look
    # where the PATH now points and where the usual installers put ffmpeg
    for d in _registry_path():
        exe = Path(d) / "ffmpeg.exe"
        if exe.is_file():
            return str(exe)
    for pattern in (r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\*FFmpeg*\*\bin\ffmpeg.exe",
                    r"%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe",
                    r"%USERPROFILE%\scoop\shims\ffmpeg.exe",
                    r"%ProgramData%\chocolatey\bin\ffmpeg.exe",
                    r"%ProgramFiles%\ffmpeg\bin\ffmpeg.exe",
                    r"C:\ffmpeg\bin\ffmpeg.exe"):
        hits = sorted(glob.glob(os.path.expandvars(pattern)))
        if hits:
            return hits[-1]
    return None


def shared_ffmpeg() -> str | None:
    exe = Path(__file__).resolve().parent.parent / "ffmpeg" / "ffmpeg"
    return str(exe) if exe.is_file() else None


def managed_dir() -> Path:
    """Where ClipShot keeps the ffmpeg it downloads when none is installed."""
    base = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
    return Path(base) / "ffmpeg"


def managed_ffmpeg() -> str | None:
    exe = managed_dir() / ("ffmpeg.exe" if IS_WIN else "ffmpeg")
    return str(exe) if exe.is_file() else None


def _registry_path() -> list[str]:
    import winreg
    dirs = []
    for root, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
                      (winreg.HKEY_LOCAL_MACHINE,
                       r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(root, key) as k:
                value, _t = winreg.QueryValueEx(k, "Path")
            dirs += [os.path.expandvars(d) for d in value.split(";") if d]
        except OSError:
            pass
    return dirs


def device_name(listed: str) -> str:
    """The name a Mac's device is chosen by, from the line ffmpeg lists it on. From FFmpeg 9.1
    on the list adds "  [uid:…]" after each name; given back with that, ffmpeg cuts the name
    at its ":" and finds no such device."""
    return listed.split("  [uid:")[0]


def list_microphones(ffmpeg: str | None) -> list[str]:
    """Audio input devices by the name ffmpeg expects."""
    if not ffmpeg:
        return []
    if IS_WIN:
        try:
            r = subprocess.run([ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow",
                                "-i", "dummy"], capture_output=True, text=True, timeout=10,
                               creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
        except (OSError, subprocess.SubprocessError):
            return []
        return re.findall(r'"([^"]+)"\s+\(audio\)', r.stderr)
    if IS_MAC:
        try:
            r = subprocess.run([ffmpeg, "-hide_banner", "-f", "avfoundation", "-list_devices", "true",
                                "-i", ""], capture_output=True, text=True, timeout=10,
                               encoding="utf-8", errors="replace")
        except (OSError, subprocess.SubprocessError):
            return []
        listed = re.findall(r"\] \[\d+\] (.+)", r.stderr.partition("audio devices:")[2])
        return [device_name(name) for name in listed]
    if shutil.which("pactl"):
        try:
            r = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True,
                               text=True, timeout=5)
            names = [line.split("\t")[1] for line in r.stdout.splitlines() if "\t" in line]
            return [n for n in names if not n.endswith(".monitor")] or ["default"]
        except (OSError, subprocess.SubprocessError, IndexError):
            pass
    return ["default"]


_takes_input_queue: dict[tuple[str, int, int], bool] = {}


def input_queue(ffmpeg: str, packets: int = 512) -> list[str]:
    """-thread_queue_size for the input that follows, if this ffmpeg takes it there. Before
    FFmpeg 7 it kept a slow moment of the encoder from making the screen grabber drop frames;
    since then every input reads in a thread of its own and it did nothing there, and from
    9.1 on it is for outputs only: given before an input, ffmpeg won't start at all."""
    try:
        st = os.stat(ffmpeg)
        key = (ffmpeg, st.st_mtime_ns, st.st_size)      # a downloaded update is asked again
    except OSError:
        key = (ffmpeg, 0, 0)
    if key not in _takes_input_queue:
        try:
            # it says so while reading the options, before it opens anything
            r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error",
                                "-thread_queue_size", "8", "-i", os.devnull],
                               capture_output=True, text=True, timeout=10,
                               creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
            _takes_input_queue[key] = "thread_queue_size" not in r.stderr
        except (OSError, subprocess.SubprocessError):
            _takes_input_queue[key] = True     # as before: starting ffmpeg will say what's wrong
    return ["-thread_queue_size", str(packets)] if _takes_input_queue[key] else []


# Lined up with the screen, the sound starts a moment after the picture: silence until then,
# so the file needn't rely on every player honouring a sound track that starts late
SOUND_FROM_ZERO = "aresample=first_pts=0"


def record_args(ffmpeg: str, x: int, y: int, w: int, h: int, out: Path,
                mic: str | None = None, fps: int = 30, screen: int = 0,
                system: list[str] | None = None, grab: list[str] | None = None) -> list[str]:
    """Screen area in physical desktop pixels -> ffmpeg command line. On macOS, in pixels of
    display number `screen`: its grabber takes one whole display, and the area is cut from it.
    `system`: ffmpeg's input options for the computer's own sound (see system_sound), mixed
    with the microphone when both are on. `grab`: ffmpeg's input options for the picture where
    it doesn't grab the screen itself (Wayland, see screencast); the area is already cut out.

    The recording is the high-quality master; exports re-encode it smaller.
    """
    # "info" tells when the first frame was grabbed: see first_frame_time
    args = [ffmpeg, "-hide_banner", "-loglevel", "level+info", "-nostats", "-y"]
    # Windows and X11: before it opens the sound, ffmpeg probes the screen grabber with 5 MB of
    # frames, 0.05 to 0.7 s of them, the more the smaller the area. Each input then starts at 0
    # on its own, so the sound came that much early. One frame is enough to probe a screen, and
    # -isync puts the sound where it belongs against the screen: both on the wall clock. (The
    # computer's sound on Windows lines itself up: see system_sound.)
    grabbed = not IS_MAC
    probe = ["-probesize", "32"]
    mic_from_zero = SOUND_FROM_ZERO
    if IS_WIN:
        args += [*input_queue(ffmpeg), *probe, "-f", "gdigrab", "-framerate", str(fps),
                 "-draw_mouse", "1", "-offset_x", str(x), "-offset_y", str(y),
                 "-video_size", f"{w}x{h}", "-i", "desktop"]
        if mic:
            # dshow stamps the sound with a clock of its own, so it is stamped with the wall
            # clock as it comes in, once a piece's 50 ms are full. Only the first piece's stamp
            # is kept, and the rest follow it by their length: ffmpeg reads the first the moment
            # it comes, but reads late while it starts up, and pieces read together would be
            # stamped together.
            args += [*input_queue(ffmpeg), "-use_wallclock_as_timestamps", "1",
                     "-itsoffset", "-0.05", "-isync", "0",
                     "-f", "dshow", "-audio_buffer_size", "50", "-i", f"audio={mic}"]
            mic_from_zero = f"asetpts=STARTPTS+N/SR/TB,{SOUND_FROM_ZERO}"
    elif IS_MAC:
        # the name is matched by its start, and a colon would end it: the rest doesn't matter
        audio = f":{mic.split(':')[0]}" if mic else ""
        args += [*input_queue(ffmpeg), "-f", "avfoundation", "-framerate", str(fps),
                 "-capture_cursor", "1", "-pixel_format", "uyvy422",
                 "-i", f"Capture screen {screen}{audio}", "-vf", f"crop={w}:{h}:{x}:{y}"]
    else:
        display = os.environ.get("DISPLAY", ":0")
        if grab:
            # Wayland: frames from the desktop through a pipe, stamped from 0 by their count
            # rather than with the wall clock, so the wall-clock lining up below would put the
            # sound decades late. It is left as it was before that lining up came in.
            args += grab
            grabbed = False
        else:
            args += [*input_queue(ffmpeg), *probe, "-f", "x11grab",
                     "-framerate", str(fps), "-draw_mouse", "1", "-video_size", f"{w}x{h}",
                     "-i", f"{display}+{x},{y}"]
        wall = ["-isync", "0"] if grabbed else []
        if mic:
            args += [*input_queue(ffmpeg), *wall, "-f", "pulse", "-i", mic]
        if system:
            system = [*wall, *system]               # also the wall clock
    if system and not IS_MAC:
        args += system
        if mic:                      # inputs: 0 the screen, 1 the microphone, 2 the computer
            mix = "amix=inputs=2:duration=longest:normalize=0[a]"
            # amix goes by sample count, not by time: each sound from 0 first, or the one that
            # opened later (on X11 the computer's, by some 60 ms) would come early by the difference
            mix = f"[1:a]{mic_from_zero}[m];[2:a]{SOUND_FROM_ZERO}[s];[m][s]{mix}" if grabbed \
                else f"[1:a][2:a]{mix}"
            args += ["-filter_complex", mix, "-map", "0:v", "-map", "[a]"]
    if grabbed:
        # each frame to its nearest place in the constant frame rate below; on its own, that
        # repeats a frame which comes late (one does while ffmpeg opens the sound) and then
        # stays a frame behind for the rest of the recording
        args += ["-vf", f"fps={fps}"]
        if bool(mic) != bool(system):
            args += ["-af", mic_from_zero if mic else SOUND_FROM_ZERO]
    # constant frame rate: a frame the grabber missed is repeated instead of leaving a gap,
    # so frame-by-frame stepping and GIF timing stay even
    args += ["-fps_mode", "cfr", "-r", str(fps),
             "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p"]
    if mic or system:
        args += ["-c:a", "aac", "-b:a", "160k", "-ac", "2"]
    return args + ["-movflags", "+faststart", str(out)]


def first_frame_time(log: bytes) -> float | None:
    """When the first frame was grabbed, from ffmpeg's log at "info": it prints the first
    frame's timestamp as "start:", which screen grabbers take from the wall clock."""
    found = re.search(rb"start: (\d+\.\d+),", log)
    return float(found.group(1)) if found else None


def _trim(start_ms: int, end_ms: int) -> list[str]:
    return ["-ss", f"{start_ms / 1000:.3f}", "-t", f"{max(1, end_ms - start_ms) / 1000:.3f}"]


def _overlay_input(overlay: tuple[Path, int] | None) -> list[str]:
    """overlay is what inputs.Log.write_overlay returns: the labels' list and bottom margin."""
    return ["-f", "concat", "-i", str(overlay[0])] if overlay else []


def _crop_filter(crop: tuple[int, int, int, int] | None) -> str:
    """crop is (x, y, width, height) in the video's pixels, the sizes even."""
    return f"crop={crop[2]}:{crop[3]}:{crop[0]}:{crop[1]}" if crop else ""


def _overlay_filter(overlay: tuple[Path, int], crop: tuple[int, int, int, int] | None = None) -> str:
    """The labels go over the cropped picture, at its bottom."""
    video = f"[0:v]{_crop_filter(crop)}[c];[c]" if crop else "[0:v]"
    return f"{video}[1:v]overlay=(W-w)/2:H-h-{overlay[1]}"


def _overlay_end(start_ms: int, end_ms: int, overlay: tuple[Path, int] | None) -> list[str]:
    """The labels' list runs on past the chosen part, and the overlay filter holds the video's
    last frame until it ends: without this an export runs about a second too long."""
    return ["-t", f"{max(1, end_ms - start_ms) / 1000:.3f}"] if overlay else []


def export_mp4_args(ffmpeg: str, src: Path, out: Path, start_ms: int, end_ms: int,
                    width: int = 0, overlay: tuple[Path, int] | None = None,
                    crop: tuple[int, int, int, int] | None = None) -> list[str]:
    scale = f"scale={width}:-2:flags=lanczos" if width else ""
    if not scale and not crop and src.suffix.lower() == ".gif":
        scale = "crop=trunc(iw/2)*2:trunc(ih/2)*2"      # H.264 needs even sizes; GIFs may not be
    if overlay:
        chain = ",".join(filter(None, [_overlay_filter(overlay, crop), scale]))
        vf = ["-filter_complex", chain + "[v]", "-map", "[v]", "-map", "0:a?"]
    else:
        chain = ",".join(filter(None, [_crop_filter(crop), scale]))
        vf = ["-vf", chain] if chain else []
    return ([ffmpeg, "-hide_banner", "-loglevel", "error", "-y"] + _trim(start_ms, end_ms)
            + ["-i", str(src)] + _overlay_input(overlay) + vf + _overlay_end(start_ms, end_ms, overlay)
            + ["-c:v", "libx264", "-preset", "medium", "-crf", "23", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
               "-progress", "pipe:1", "-nostats", str(out)])


# GIF quality: (colours, dithering). Fewer colours make much smaller files, and dithering's
# fine dot pattern costs size too. Screenshots of apps keep sharp text even at 32 colours;
# only gentle shades run together. Measured on a scrolling 8 s clip, 800 px, 15 fps:
# best 8.9 MB, good 6.8, small 4.3, smallest 3.6.
GIF_QUALITY = {"best": (256, "bayer:bayer_scale=5"), "good": (128, "none"),
               "small": (64, "none"), "smallest": (32, "none")}


def export_gif_args(ffmpeg: str, src: Path, out: Path, start_ms: int, end_ms: int,
                    fps: int = 15, width: int = 0,
                    overlay: tuple[Path, int] | None = None,
                    crop: tuple[int, int, int, int] | None = None,
                    quality: str = "best") -> list[str]:
    scale = f",scale={width}:-1:flags=lanczos" if width else ""
    colours, dither = GIF_QUALITY.get(quality, GIF_QUALITY["best"])
    graph = (f"fps={fps}{scale},split[a][b];[a]palettegen=max_colors={colours}:stats_mode=diff[p];"
             f"[b][p]paletteuse=dither={dither}:diff_mode=rectangle")
    if overlay:
        filters = ["-filter_complex", f"{_overlay_filter(overlay, crop)},{graph}"]
    else:
        filters = ["-vf", f"{_crop_filter(crop)},{graph}" if crop else graph]
    return ([ffmpeg, "-hide_banner", "-loglevel", "error", "-y"] + _trim(start_ms, end_ms)
            + ["-i", str(src)] + _overlay_input(overlay) + filters
            + _overlay_end(start_ms, end_ms, overlay) + ["-loop", "0",
               "-progress", "pipe:1", "-nostats", str(out)])


def thumb_path(video: Path) -> Path:
    """Cached poster frame for a video, keyed by path and modification time."""
    st = video.stat()
    key = hashlib.sha1(f"{video.resolve()}|{st.st_mtime_ns}|{st.st_size}".encode()).hexdigest()
    base = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
    d = Path(base) / "thumbs"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{key}.png"


def thumb_args(ffmpeg: str, video: Path, out: Path, width: int = 240) -> list[str]:
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video),
            "-frames:v", "1", "-vf", f"scale={width}:-2", str(out)]
