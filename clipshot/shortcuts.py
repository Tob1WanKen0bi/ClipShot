"""Every keyboard shortcut that Settings › Shortcuts can change, and how a key press is compared
with one. The four capture hotkeys work in every program and are kept apart (see settings.py)."""
from __future__ import annotations

import sys
from typing import NamedTuple

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence

IS_MAC = sys.platform == "darwin"


class Shortcut(NamedTuple):
    id: str
    label: str
    defaults: tuple[str, ...]      # the first is the one Settings shows


# When a group's keys work. "editor" ones always do, so they mustn't share a key with any other;
# a drawing key and a video key may be the same, as only one of the two is ever open.
GROUPS: dict[str, tuple[str, list[Shortcut]]] = {
    "editor": ("Editor", [
        Shortcut("undo", "Undo", ("Ctrl+Z",)),
        Shortcut("redo", "Redo", ("Ctrl+Y", "Ctrl+Shift+Z")),
        Shortcut("copy", "Copy", ("Ctrl+C",)),
        Shortcut("paste", "Paste an image", ("Ctrl+V",)),
        Shortcut("select_all", "Select all marks", ("Ctrl+A",)),
        Shortcut("save", "Save", ("Ctrl+S",)),
        Shortcut("save_as", "Save as…", ("Ctrl+Shift+S",)),
        Shortcut("zoom_in", "Zoom in", ("Ctrl+=", "Ctrl++")),
        Shortcut("zoom_out", "Zoom out", ("Ctrl+-",)),
        Shortcut("fit", "Fit to window", ("Ctrl+0",)),
        Shortcut("actual_size", "Actual size", ("Ctrl+1",)),
        Shortcut("newer", "Newer capture (after a click in the tray)", ("Ctrl+Left",)),
        Shortcut("older", "Older capture (after a click in the tray)", ("Ctrl+Right",)),
        Shortcut("close", "Close the editor", ("Ctrl+W",)),
    ]),
    "image": ("Drawing", [
        Shortcut("thinner", "Smaller: brush, eraser, lines, text", ("[",)),
        Shortcut("thicker", "Larger: brush, eraser, lines, text", ("]",)),
        Shortcut("tool_select", "Select and move", ("V",)),
        Shortcut("tool_pen", "Ballpoint pen", ("B",)),
        Shortcut("tool_highlighter", "Highlighter", ("H",)),
        Shortcut("tool_eraser", "Eraser", ("E",)),
        Shortcut("tool_arrow", "Arrow", ("A",)),
        Shortcut("tool_line", "Line", ("L",)),
        Shortcut("tool_rect", "Rectangle", ("R",)),
        Shortcut("tool_ellipse", "Ellipse", ("O",)),
        Shortcut("tool_text", "Text", ("T",)),
        Shortcut("tool_step", "Step number", ("N",)),
        Shortcut("tool_blur", "Pixelate", ("P",)),
        Shortcut("tool_crop", "Crop", ("C",)),
    ]),
    "video": ("Videos and GIFs", [
        Shortcut("trim_in", "Start here", ("I",)),
        Shortcut("trim_out", "End here", ("O",)),
        Shortcut("trim_reset", "Reset trim", ("P",)),
        Shortcut("play", "Play / pause", ("Space",)),
        Shortcut("frame_back", "One frame back", ("Left",)),
        Shortcut("frame_forward", "One frame forward", ("Right",)),
        Shortcut("second_back", "One second back", ("Shift+Left",)),
        Shortcut("second_forward", "One second forward", ("Shift+Right",)),
    ]),
}
SHORTCUTS = {s.id: s for _title, group in GROUPS.values() for s in group}
SCOPE = {s.id: scope for scope, (_title, group) in GROUPS.items() for s in group}

# keys with a fixed job
_ALWAYS = {"Esc", "Return", "Enter", "Del", "Backspace"} | ({"Ctrl+,", "Ctrl+Q"} if IS_MAC else set())
_DRAWING = {"Space", "Ctrl+Space", "Left", "Right", "Up", "Down",
            "Shift+Left", "Shift+Right", "Shift+Up", "Shift+Down"}     # pan, zoom, nudge


def native(key: str) -> str:
    """As this system writes it: ⌘C on a Mac, Ctrl+C elsewhere."""
    return QKeySequence(key).toString(QKeySequence.NativeText) if key else ""


def active(settings) -> dict[str, list[str]]:
    """The keys of every shortcut. A second default (Ctrl+Shift+Z for Redo) gives way when
    someone has chosen that key for something else."""
    keys = {name: settings.shortcut(name) for name in SHORTCUTS}
    chosen = {k[0] for k in keys.values() if k}
    return {name: k[:1] + [x for x in k[1:] if x not in chosen] for name, k in keys.items()}


def problem(hotkeys: dict[str, str], keys: dict[str, str]) -> str:
    """Why these can't be used together, or "". hotkeys: label -> key, for the ones that work in
    every program; keys: shortcut id -> key."""
    used: dict[str, list[tuple[str, str]]] = {}
    for label, key in hotkeys.items():
        if key:
            used.setdefault(key, []).append(("editor", label))
    for name, key in keys.items():
        if not key:
            continue
        label, scope = SHORTCUTS[name].label, SCOPE[name]
        if key in _ALWAYS or (key in _DRAWING and scope != "video"):
            return f"{native(key)} has a fixed job in the editor. Choose another key for “{label}”."
        used.setdefault(key, []).append((scope, label))
    for key, users in used.items():
        for i, (scope, label) in enumerate(users):
            for other_scope, other in users[i + 1:]:
                if scope == other_scope or "editor" in (scope, other_scope):
                    return f"{native(key)} is used twice: “{label}” and “{other}”."
    return ""


def typed_character(e) -> str:
    """The sign a key press types ("[", "?", "7"), or "" for letters, Space and combinations with
    Ctrl or Alt. On a German keyboard [ is AltGr+8, which arrives as Ctrl+Alt (on a Mac: ⌥5)."""
    text = e.text()
    if len(text) != 1 or not "!" <= text <= "~" or text.isalpha():
        return ""
    ctrl, alt = (bool(e.modifiers() & m) for m in (Qt.ControlModifier, Qt.AltModifier))
    return text if ctrl == alt or (IS_MAC and alt) else ""


def pressed(e) -> list[str]:
    """What a key press may be called in a shortcut, the best match first."""
    mods = e.modifiers() & ~(Qt.KeypadModifier | Qt.GroupSwitchModifier)
    names = [QKeySequence(mods.value | int(e.key())).toString()]
    char = typed_character(e)
    if char:
        names.append(QKeySequence(char).toString())
    if mods == Qt.ShiftModifier and Qt.Key_A <= e.key() <= Qt.Key_Z:
        names.append(QKeySequence(e.key()).toString())     # Shift held while picking a tool
    return names
