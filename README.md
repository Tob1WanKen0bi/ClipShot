# ClipShot

A free screenshot and screen-recording tool with a simple editor for marking up your captures.
Screenshots are saved as PNG and recordings as MP4, which you can export as MP4 or GIF. Built with
Python and Qt (PySide6). It runs on Windows 11 (first priority; see
[Windows](#windows)), on macOS 14.4 or newer (see
[macOS](#macos)) and on Linux (Ubuntu, Arch Linux, Rocky Linux 9 and most others; see
[Linux](#linux)). ClipShot is free software under the GPL; see [License](#license).

**Website:** [clipshot.mucho-bueno.com](https://clipshot.mucho-bueno.com/), with
guides and shortcuts. **Download:** the newest
[release](https://github.com/Tob1WanKen0bi/ClipShot/releases/latest) has `ClipShot-Setup.exe`
(or the portable `ClipShot.exe`) for Windows, `ClipShot-macOS-arm64.dmg` for Macs with Apple
Silicon, and `ClipShot-linux.tar.gz` for Linux (one archive for every distribution).

## Run

```bat
run.bat             :: Windows, from source (creates .venv on first start)
build.bat           :: builds a standalone dist\ClipShot\ClipShot.exe
build.bat onefile   :: builds dist\ClipShot.exe, a single file to copy to another PC
build.bat installer :: builds dist\ClipShot.exe and the installer dist\ClipShot-Setup.exe
```
```sh
bash install-linux.sh   # Linux: sets it up, adds a menu entry
./run.sh                # Linux, from source
bash build-mac.sh       # macOS, on a Mac: builds dist/ClipShot.app and a .dmg
```

ClipShot starts minimised to the system tray, with a short notice, so the hotkeys work right
away and no window is in your way. Starting it again opens the editor with your newest capture;
to have the editor open at every start, turn off **Start minimised to the tray** in Settings.
It keeps running in the tray when you close the editor. Left-click the tray icon to capture;
middle- or double-click it to open the editor.

Video recording and export use **ffmpeg**. If it isn't installed, ClipShot offers to download
it the first time you record or export a video: on Windows about 115 MB from gyan.dev, on Linux
about 150 MB of BtbN's static build from GitHub (both linked from ffmpeg.org), on macOS about
30 MB of Martin Riedl's signed build from ffmpeg.martin-riedl.de. It checks the download's
SHA-256 (on macOS also the signature) and keeps ffmpeg in its own folder,
`%LOCALAPPDATA%\ClipShot\ClipShot\ffmpeg` (`~/.local/share/ClipShot/ClipShot/ffmpeg` on Linux,
`~/Library/Application Support/ClipShot/ClipShot/ffmpeg` on macOS), so no admin rights are
needed. An ffmpeg you installed yourself (for example with `winget install Gyan.FFmpeg` or
`brew install ffmpeg`) is used instead, and Settings can point to a specific one.

## Capturing

| Hotkey (default) | What happens |
|---|---|
| `Print` | Freezes the screen. **Drag** to select a region, or **click** to capture the highlighted window. Use the **mouse wheel** to switch between the window and smaller UI elements inside it. A magnifier shows pixel coordinates and colours. Press `Esc` or right-click to cancel. |
| `Ctrl+Shift+Print` | Captures exactly the same area as the last screenshot, without selecting again (the screenshot delay applies). Also in the menu of the arrow beside **Capture** and in the tray menu. Before the first screenshot, you pick the area as usual. |
| `Ctrl+Print` | Scrolling capture: select the scrollable area (or click a window). ClipShot scrolls it automatically and stitches the frames into one tall PNG. Turn off **Auto-scroll** to scroll yourself. Click **Done** to finish. |
| `Shift+Print` | Record a video: drag an area, click a window, or press `Enter` for the whole screen. Drag the frame's corners to change the area before you start. Tick **Microphone** to record your voice and **System sound** to record what the computer plays (both are mixed into one track; not on macOS), then click **Record**. Recordings run at 30 frames per second; if one stutters, choose 25 or 24 under **Recording frame rate** in Settings. Press **Stop** (or the hotkey again) to finish, or **Discard** to throw it away. The frame and the bar are not recorded. |

The same three buttons sit at the top of the editor. The editor hides itself while you capture.

> **Windows 11 note:** Windows uses the Print key for its own screenshot tool by default. To use it
> for ClipShot, turn off *Settings › Accessibility › Keyboard › Use the Print screen key to open
> screen capture*. You can also choose different hotkeys under **Settings › Shortcuts**.

Each capture is saved immediately to `Pictures\ClipShot` (you can change this in Settings),
copied to the clipboard, and opened in the editor.

## Editor

There is one editor window:

- **Top bar:** capture, scrolling capture and record video; undo and redo; copy; the captures
  folder, settings, **Always on top** (keeps the editor above other windows; off until you press
  it), and the light/dark theme switch. There's no save button: every capture is saved as you take
  it, and edits when you switch to another capture or close the editor (see **Save edits
  automatically** in Settings). `Ctrl+S` saves straight away, and `Ctrl+Shift+S` saves a copy
  somewhere else.
- **Left bar:** the drawing tools, like Photoshop. The chip at the bottom shows the current
  tool's colour and size; click it, or click the active tool again, to change them.
- **Recent captures tray** along the bottom: every screenshot, recording and GIF in your save
  folder, newest first by when it was made, so editing one doesn't move it. Drag captures
  within the tray to put them in your own order; right-click and **Sort by date again** undoes it.
  Click one to switch to it; your edits to the current capture are saved first. Right-click to
  copy, rename or delete it, or to insert it into the open capture. After a click in the tray,
  `Del` moves the selected captures to the recycle bin and `Ctrl+←` / `Ctrl+→` open the newer or
  older capture. Click the capture to give the keys back to it.

Every capture stays editable: arrows, text, strokes and the rest come back as separate objects
you can move, restyle or delete.

| Tool | Key | Notes |
|---|---|---|
| Select | V | Drag a rectangle from an empty spot to select everything it touches, then drag anywhere inside the dashed frame to move it all together. With `Shift`, dragging or clicking adds to the selection; with `Ctrl` it removes. Move, resize (drag the handles), delete with `Del`, nudge with the arrow keys |
| Ballpoint pen | B | Smoothed freehand ink. With a pen or tablet, pressure sets the line width, like Windows Ink. The pen's eraser end erases. The cursor is a circle the size of the brush. |
| Highlighter | H | Translucent; always drawn under the ink |
| Eraser | E | Rubs out the part of a pen or highlighter stroke you go over; the rest stays one stroke you can move and restyle. Shapes and other marks go as a whole. Click the tool again for its size. |
| Arrow / Line | A / L | `Shift` snaps to 45° |
| Rectangle / Ellipse | R / O | `Shift` gives a square or circle |
| Text | T | Click and type; double-click existing text to edit it |
| Step | N | Numbered circles that count up automatically |
| Pixelate | P | Hides sensitive areas |
| Crop | C | Drag the edges inward to crop, or **outward to enlarge the canvas** (the new area is transparent). `Enter` applies, `Esc` cancels |

Other controls:

- **Pen pressure:** the pen's style popup sets how wide the line is at the lightest touch
  (**Pressure start**) and at full pressure (**Pressure end**), in % of the thickness. A small
  preview shows the result, and selected pen strokes follow.
- **Smoothing:** the pen's and highlighter's style popups have a **Smoothing** slider (Off to
  10, gentle by default) that evens out shaky lines while you draw.
- **Your own shortcuts:** **Settings › Shortcuts** lists every key you can change, for capturing,
  the editor, the drawing tools and videos. Click a field and press the new key; `×` leaves it
  without one, and `↺` brings the default back. If two shortcuts would clash, it says which. The
  keys in this README are the defaults.
- **Size and colour:** `[` and `]` make the current tool smaller or larger: brushes, the eraser, lines,
  text, steps and pixelation (on a German keyboard, `AltGr+8` and `AltGr+9`). Hold `Alt` and
  click to pick a colour from the capture. Each tool's style popup also has an **Outline** row
  that draws a second colour around strokes, shapes and text, so they stand out on any
  background. Every tool remembers its settings, and the editor starts with the tool you used
  last.
- **Pen tablets:** **Settings › Pen tablet** starts on **Wintab**: ClipShot reads the pressure
  (and the eraser end) from the tablet driver directly, with Windows Ink on or off. Settings shows
  whether a Wintab driver was found; without one, pressure comes through Windows Ink.
- **The canvas grows and shrinks:** an element that reaches past the edge makes the canvas larger
  (transparent) so it stays visible. Move it back inside, delete it or erase that part, and the
  canvas shrinks again, never below the original image. A manual crop is kept until you change the cut element.
- **Editing:** `Ctrl+Z` / `Ctrl+Y` undo and redo. `Ctrl+C` copies the image with all its
  annotations, and `Ctrl+S` saves it.
- **Combining images:** drag a capture from the tray (or an image file from Explorer) onto the
  canvas, or paste one with `Ctrl+V`. It becomes an object you can move and resize. The corners
  keep the aspect ratio; hold `Shift` to stretch.
- **Zoom and pan:** `Ctrl+wheel` zooms. Hold `Ctrl+Space` and drag up or down, with the pen or the
  mouse, to zoom in or out around that spot. Hold `Space` and drag, or drag with the middle mouse
  button, to pan.
- **Drag out:** the ✥ button lets you drag the capture straight into chat, email or Explorer.
- **Auto-save:** edits are written back to the PNG automatically when you close the editor or
  switch to another capture. You can turn this off in Settings.
- **Theme:** the half-filled circle in the top bar switches between light, dark, and following
  Windows.

### Videos

Opening a recording shows a player instead of the drawing tools. Drag the bars at the ends of
the timeline to trim, or press `I` to start and `O` to end the export at the frame shown (`P`
resets both), and click **Crop…** to keep only part of the picture: drag the corners of
the box on a still of the frame shown, or drag inside it to move it. Then **Export MP4…** or
**Export GIF…**. For GIFs, pick the frame rate, the width and the quality next to the buttons;
GIFs get large quickly, so 800 px or less is a good start. **Good quality**, **Small file** and
**Smallest file** use fewer colours and make much smaller GIFs (about 25, 50 and 60 % smaller);
text in screenshots of apps stays sharp even with the smallest. Beside them, ClipShot shows how
big the GIF will be, worked out in the background: exact for up to 12 seconds, when **Export
GIF…** then saves that GIF straight away, and estimated from three short pieces for longer
parts. The recording itself stays untouched, so you can export it again with different settings.
`Ctrl+C` copies the video file, ready to paste into a chat, an email or Explorer.

GIFs in your save folder open in the same player: play, drag along the timeline, step frame by
frame, trim, crop and export. You can't draw on them.

While recording, ClipShot notes which mouse buttons and keys you press, such as
`Alt + Left Mouse`. Tick **Show mouse & keys** beside the trim buttons to show them on the video
and include them in exports; untick it to leave them out. The recording itself never changes.
Typed text counts too, so don't type passwords while recording. The notes are a small file next
to the video, with the same name ending in `.keys.json`. They aren't inside the MP4, so sharing
the video doesn't share them. Renaming or deleting a recording from the tray takes its notes
along; in Explorer, rename or move both files. Mouse buttons only count inside the recorded area.
Under Wayland on Linux there are no notes: Wayland keeps the keys and clicks meant for other apps
from ClipShot.

### How captures stay editable

Every file is a normal, flattened PNG, so it is safe to share: nothing that was pixelated or
covered can be recovered from it. The editable layers are kept privately in
`%LOCALAPPDATA%\ClipShot\ClipShot\edits` (`~/.local/share/ClipShot/ClipShot/edits` on
Linux). They are matched to the PNG by its contents, so renaming or moving the file keeps it
editable. If another program changes the PNG, it opens as a flat image.

## Windows

Run `ClipShot-Setup.exe`. It installs ClipShot for you alone, into
`%LOCALAPPDATA%\Programs\ClipShot`, so it needs no admin rights, and adds it to the Start menu.
It can also add a desktop shortcut and start ClipShot when you sign in, and it offers to start
ClipShot when it's done. It shows ClipShot's licence, the GPL, and installs it with the program.
ClipShot isn't signed, so Windows may warn you first: choose **More info**, then **Run anyway**.

- **Upgrading:** run a newer `ClipShot-Setup.exe`. It closes a running ClipShot first, and keeps
  your settings and whether ClipShot starts when you sign in. If an older copy somewhere else
  (on the Desktop, say) was the one starting at sign-in, the installed one now starts instead.
- **Uninstalling:** **Settings › Apps › Installed apps › ClipShot › Uninstall**. It closes
  ClipShot and removes the program, its shortcuts and its entry for starting at sign-in. Your
  captures, your edits to them and your settings stay, and so does ffmpeg if ClipShot downloaded
  it (in `%LOCALAPPDATA%\ClipShot`).
- **Portable:** `ClipShot.exe` on its own is the whole program in one file. Put it anywhere, for
  example on a USB stick, and double-click it; it needs no installing.
- **Building:** `build.bat installer` builds `dist\ClipShot.exe`, then `dist\ClipShot-Setup.exe`
  from [installer/clipshot.iss](installer/clipshot.iss). It needs
  [Inno Setup 7](https://jrsoftware.org/isinfo.php): `winget install JRSoftware.InnoSetup.7`, or
  its installer from the website (installing it for yourself only is enough).

## macOS

Open `ClipShot-macOS-arm64.dmg` and drag ClipShot to Applications. The disk image comes from the
[macOS workflow](.github/workflows/macos.yml) on GitHub, or from `bash build-mac.sh` on a Mac
with Python 3.10 or newer. A build only runs on the kind of processor it was made on.

- **First start:** ClipShot is signed with an Apple Developer ID and notarized by Apple, so macOS
  only asks once whether to open an app from the internet. Versions before 0.1.3 weren't signed:
  after updating from one, macOS asks for the permissions below once more.
- **Screen recording permission:** the first capture makes macOS ask. Turn ClipShot on under
  **Privacy & Security › Screen & System Audio Recording**, then quit and reopen it. Without
  this a capture would show only the wallpaper, so ClipShot asks instead of capturing.
- **Microphone permission:** macOS asks the first time you record with **Microphone** ticked.
- **No system sound:** macOS doesn't let an app record what the computer plays without an extra
  audio driver, so **System sound** is greyed out on a Mac.
- **Input Monitoring permission:** your first recording makes macOS ask. Without it, macOS keeps
  the keys you press from ClipShot, so **Show mouse & keys** shows only mouse buttons and modifier
  keys such as `⌘`, and the recording bar says **Mouse on, keys off**. Use **Allow keys…** on the
  bar, or turn ClipShot on under **Privacy & Security › Input Monitoring**, then quit and reopen it.
- **Accessibility permission:** only automatic scrolling needs it, under **Privacy & Security ›
  Accessibility**. Without it, **Auto-scroll** stays off and you scroll by hand.
- **After updating:** a self-signed build counts as a new app, so macOS may ask for its
  permissions again. If a capture still shows only the wallpaper, remove the old ClipShot entry
  from the list with `–` and allow the new one.

| Default keys | |
|---|---|
| `⌘⇧1` | Capture a region or window |
| `⌘⇧2` | Capture the same area as the last screenshot |
| `⌘⇧7` | Scrolling capture |
| `⌘⇧8` | Record a video; press again to stop |

They need no permission and can be changed under **Settings › Shortcuts**. `⌘⇧3`, `4` and `5` stay macOS's own unless
you turn them off under **System Settings › Keyboard › Keyboard Shortcuts › Screenshots**.

`⌘Space` opens Spotlight, so to zoom by dragging, hold `⌥Space` instead (`⌃Space`, or `Space` and
then `⌘`, work too).

Everywhere else in this README, read `Ctrl` as `⌘` Command and `Alt` as `⌥` Option; the `delete`
key also deletes. The tray is the icon in the menu bar: clicking it opens its menu, and clicking
ClipShot in the Dock opens the editor. Hovering highlights whole windows, not the parts inside
them, and a recording stays on one display. Settings live in
`~/Library/Preferences/com.clipshot.ClipShot.plist`, and editable annotations in
`~/Library/Application Support/ClipShot/ClipShot/edits`.

## Linux

One download for every distribution: unpack `ClipShot-linux.tar.gz` from the newest
[release](https://github.com/Tob1WanKen0bi/ClipShot/releases/latest) in your home folder (or
copy or clone the folder), then run once:

```sh
tar -xzf ClipShot-linux.tar.gz -C ~
cd ~/ClipShot
bash install-linux.sh
```

Tested on Ubuntu 24.04 and 26.04, Arch Linux and Rocky Linux 9 (with KDE Plasma).

It needs **no admin rights**. It uses the newest Python 3.9 or later already installed (Rocky 9's
own `python3` 3.9 is fine) and never downloads Python itself. Qt for Python and NumPy go into
`.venv-linux`, unless Python can already use them in the versions ClipShot needs, however they were
installed. The system's own Qt can't stand in for them: ClipShot needs Qt for Python 6.7 or later,
which brings the Qt it was built for. So the computer needs internet once, for about 160 MB.
Ubuntu and Debian leave pip's installer out of Python (it is in `python3-venv`); then the setup
downloads pip from PyPI too. Then it adds **ClipShot** to the application menu. It also lists any
system packages that are missing, with the `apt`, `pacman` or `dnf` commands for someone with
admin rights; it never runs `sudo` itself, and ClipShot works without them:

- **Qt libraries**, e.g. `xcb-util-cursor` (`libxcb-cursor0` on Ubuntu), which ClipShot's Qt 6
  needs on X11 and many desktops lack. The setup asks Qt's own plugins which libraries they can't
  find. Without admin rights, it copies a missing one out of its package (`apt-get download` on
  Ubuntu, `dnf download` on Rocky, from the repositories the computer already uses) into
  `.venv-linux/lib-extra`, and `run.sh` uses it from there; nothing is installed. On Arch that
  isn't possible without admin rights, so it gives the `pacman` command instead.
- **ffmpeg** for recording and exporting videos. Without admin rights, let ClipShot download
  it (see [Run](#run)). With them, install your distribution's: `sudo apt install ffmpeg`,
  `sudo pacman -S ffmpeg`, or on Rocky RPM Fusion's `ffmpeg` (EPEL's `ffmpeg-free` lacks the
  H.264 encoder ClipShot uses).
- **xdotool** (optional) so scrolling capture can scroll by itself. Without it you scroll yourself.

Run it again after moving the folder or updating ClipShot.

**What works where.** Wayland, the default session on current desktops, doesn't let apps read
the screen themselves, and GNOME 49 and Plasma 6.8 dropped their X11 sessions altogether:

| Session | Screenshots | Recording | Scrolling capture |
|---|---|---|---|
| X11: Ubuntu 24.04 "Ubuntu on Xorg", Rocky 9 "Plasma (X11)", Xfce, Cinnamon, MATE, i3 and other X11 desktops | yes | yes | yes |
| Wayland: Ubuntu 24.04 and later (from 25.10 GNOME only runs on Wayland), Arch with GNOME or Plasma 6.8 and later, any desktop's Wayland session | yes | yes, the desktop asks once | no |

- **Screenshots under Wayland** come from Spectacle on KDE, `grim` or `gnome-screenshot` if
  installed, and otherwise from the desktop's screenshot portal, which GNOME uses. GNOME asks once
  whether ClipShot may take screenshots, and only while a ClipShot window is in front, so the
  first capture opens a small ClipShot window: click **Ask**, then choose **Allow** (GNOME says
  "apps" instead of ClipShot when ClipShot was started from a terminal). After **Deny**, the same
  window comes up at the next capture, and **Ask** asks again.
- **Recording** uses `ffmpeg`, with sound via PulseAudio or PipeWire. On X11 ffmpeg grabs the
  screen itself (x11grab). Under Wayland ClipShot asks the desktop to share the screen, the way
  video calls do: the first time you click **Record**, the desktop asks which screen to share.
  On GNOME choose it and click **Share**; with **Remember this selection** ticked it doesn't ask
  again. On KDE Plasma click the screen; with **Allow the application to do this without asking
  next time** ticked, as it is at first, it doesn't ask again. While ClipShot records, the desktop
  shows that the screen is being shared. Stopping the sharing there (in GNOME's top bar, or
  **End** under the red dot in Plasma's system tray) stops the recording and keeps it. This needs
  PipeWire and the desktop's portal (`xdg-desktop-portal` with the GNOME, KDE or wlroots backend),
  which these desktops have anyway. Under Wayland a recording has no notes of the mouse buttons
  and keys pressed (see [Videos](#videos)). The frame around the area and the bar with **Stop**
  are X11 windows, shown through XWayland, because Wayland lets no app place its windows; without
  XWayland the frame is left out and the bar is an ordinary window.
- **Scrolling capture** needs an X11 session and says so under Wayland. Window detection (click
  to capture a window) isn't available on Linux; drag a region instead.
- **Keyboard shortcuts:** Linux has no global hotkey API, so the menu entry has actions instead:
  Capture, Capture previous area, Scrolling capture and Record video. A running ClipShot picks
  the action up; pressing the video shortcut again stops a recording. The actions are also in the
  menu entry's right-click menu, and `run.sh --capture | --previous | --scroll | --video` works
  from any launcher. The setup's last lines say how for your desktop:
  - **GNOME** (Ubuntu): **Settings › Keyboard › View and Customize Shortcuts › Custom Shortcuts**,
    one shortcut per command, e.g. `~/ClipShot/run.sh --capture` (with the full path the setup
    prints). `Print` belongs to GNOME's screenshot tool; give that another key under
    **Screenshots** first.
  - **KDE**: **System Settings › Keyboard › Shortcuts › Add New › Application** (Plasma 5:
    **System Settings › Shortcuts › Shortcuts › Add Application…**), pick ClipShot and give the
    actions keys. `Print` belongs to Spectacle by default, so free it there first.
  - Other desktops: a custom shortcut per `run.sh` command, in the desktop's keyboard settings.
- **Tray:** ClipShot waits in the system tray. Ubuntu's GNOME shows tray icons; GNOME elsewhere
  (e.g. on Arch) needs the AppIndicator extension for that, and without a tray ClipShot opens its
  editor at start instead.
- **Pen tablets:** pressure works through Qt's normal tablet support; the Wintab setting is
  Windows-only.

### Sharing one copy from a server

The program can live in one folder on a server while each workstation runs it from there. It has
to run on the workstation, not on the server (for example over `ssh -X`), because it records that
computer's screen and microphone.

1. Put the folder on a network share, at the same path on every workstation, for example
   `/mnt/apps/ClipShot`. All workstations need the same `/usr/bin/python3`.
2. On one workstation, someone who can write to the folder runs:

   ```sh
   bash install-linux.sh --shared
   ```

   It sets the folder up with that Python and its own copy of the Python packages, downloads
   ffmpeg once into the folder unless that workstation already has one that can record, and makes
   the folder read-only for everyone else. A workstation without ffmpeg is then offered its own
   download when it first needs it.
3. Everyone starts `/mnt/apps/ClipShot/run.sh` once, which adds ClipShot to their own menu.

Each person's settings (`~/.config/ClipShot`), annotations (`~/.local/share/ClipShot`) and
captures (`~/Pictures/ClipShot`) stay in their home folder. To update everyone, unpack the new
version over the folder and run `install-linux.sh` again. Quit ClipShot on the workstations first.

## Network and privacy

ClipShot has no account, no telemetry and no ads, and it never sends your captures, recordings
or settings anywhere. It only goes online for these:

- **ffmpeg**, only after you agree to the download (see [Run](#run)): from gyan.dev on Windows,
  from GitHub on Linux, from ffmpeg.martin-riedl.de on macOS.
- **Updates**: a few seconds after it starts, if **Check for updates when ClipShot starts** is on
  in Settings, and whenever you click **Check now** there, ClipShot asks GitHub
  (`api.github.com`) for the newest release. Nothing is sent but the request itself, so GitHub
  sees your IP address, as with any website. An update is only downloaded when you click
  **Install**.

Those sites see your IP address and handle it under their own privacy policies. Everything else
stays on your computer:

- **Editable layers** (`edits`, see [How captures stay editable](#how-captures-stay-editable))
  keep the original capture, including what you pixelated or covered, so you can change it later.
  The PNG you share never contains it. Deleting a capture from the tray deletes its layers too;
  deleting it in Explorer or the Finder leaves them in that folder.
- **Mouse and key notes** of recordings (`.keys.json`, see [Videos](#videos)).
- **The Mac log**, `~/Library/Logs/ClipShot/ClipShot.log`, which an app started from the Finder
  writes for troubleshooting: errors, Qt's and ffmpeg's messages, and where ClipShot was if it
  stopped responding. It can contain file names and folder paths, never what you typed. It
  starts over once it reaches 1 MB. Have a look before you send it to anyone.

Screen recordings and the microphone only run while the recording bar shows, and only after you
start them. If you record other people, for example in a call, ask them first: in many countries
recording someone's voice without consent is against the law.

## Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by
[SignPath Foundation](https://signpath.org).

The Windows files (`ClipShot.exe` and `ClipShot-Setup.exe`) are built from this repository by
GitHub Actions ([windows.yml](.github/workflows/windows.yml)) and signed only after an approver
has checked the release. The Mac app is built by the [macOS workflow](.github/workflows/macos.yml),
signed with the developer's Apple Developer ID and notarized by Apple.

- Committers and reviewers: [Tob1WanKen0bi](https://github.com/Tob1WanKen0bi)
- Approvers: [Tob1WanKen0bi](https://github.com/Tob1WanKen0bi)

Privacy: ClipShot goes online only for what [Network and privacy](#network-and-privacy) lists,
and the [privacy policy](https://clipshot.mucho-bueno.com/legal.html#privacy) covers the website.

## License

Copyright © 2026 Tob1WanKen0bi

ClipShot is free software: you can redistribute it and/or modify it under the terms of the GNU
General Public License as published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version. It is distributed in the hope that it will be
useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
FITNESS FOR A PARTICULAR PURPOSE. See [LICENSE](LICENSE) for the full text. The source code of
every release is at https://github.com/Tob1WanKen0bi/ClipShot.

The Windows program from `build.bat` and the Mac app from `build-mac.sh` also contain Qt and Qt
for Python (LGPL-3.0), the FFmpeg libraries inside Qt Multimedia (LGPL-2.1 or later), OpenSSL,
Python and NumPy. [licenses/THIRD-PARTY-NOTICES.md](licenses/THIRD-PARTY-NOTICES.md) lists them
with their licences and sources, and says how to use ClipShot with a different Qt. The licence
texts are inside the program (**About ClipShot › Licences…**), and the build scripts also put
them next to the `.exe` or into the disk image, so share them with it. The installer carries them
too and installs them next to `ClipShot.exe`.

Windows is a trademark of Microsoft Corporation; Mac and macOS are trademarks of Apple Inc.; Qt
is a trademark of The Qt Company Ltd. Other product names in this README belong to their owners.
ClipShot is not affiliated with or endorsed by any of them.
