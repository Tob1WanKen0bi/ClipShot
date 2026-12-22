"""Undo/redo commands. Commands keep references to removed items so they stay alive."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRect
from PySide6.QtGui import QImage, QUndoCommand


class AddCommand(QUndoCommand):
    def __init__(self, scene, items, text: str = "Add") -> None:
        super().__init__(text)
        self.scene, self.items = scene, list(items)

    def redo(self) -> None:
        for it in self.items:
            if it.scene() is None:
                self.scene.addItem(it)

    def undo(self) -> None:
        for it in self.items:
            if it.scene() is not None:
                self.scene.removeItem(it)


class RemoveCommand(QUndoCommand):
    def __init__(self, scene, items, text: str = "Delete") -> None:
        super().__init__(text)
        self.scene, self.items = scene, list(items)

    def redo(self) -> None:
        for it in self.items:
            if it.scene() is not None:
                self.scene.removeItem(it)

    def undo(self) -> None:
        for it in self.items:
            if it.scene() is None:
                self.scene.addItem(it)


class EraseCommand(QUndoCommand):
    """One sweep of the eraser: annotations it removed, and pen strokes it cut parts out of."""

    def __init__(self, scene, removed, cut, old: list, new: list) -> None:
        super().__init__("Erase")
        self.scene, self.removed, self.cut, self.old, self.new = scene, list(removed), list(cut), old, new

    def redo(self) -> None:
        for it in self.removed:
            if it.scene() is not None:
                self.scene.removeItem(it)
        for it, cuts in zip(self.cut, self.new):
            it.set_cuts(cuts)

    def undo(self) -> None:
        for it in self.removed:
            if it.scene() is None:
                self.scene.addItem(it)
        for it, cuts in zip(self.cut, self.old):
            it.set_cuts(cuts)


class MoveCommand(QUndoCommand):
    def __init__(self, items, old: list[QPointF], new: list[QPointF]) -> None:
        super().__init__("Move")
        self.items, self.old, self.new = list(items), old, new

    def redo(self) -> None:
        for it, p in zip(self.items, self.new):
            it.setPos(p)

    def undo(self) -> None:
        for it, p in zip(self.items, self.old):
            it.setPos(p)


class StateCommand(QUndoCommand):
    """Generic before/after snapshot of one or more annotations."""

    def __init__(self, items, old: list[dict], new: list[dict], text: str = "Edit") -> None:
        super().__init__(text)
        self.items, self.old, self.new = list(items), old, new

    def redo(self) -> None:
        for it, st in zip(self.items, self.new):
            it.set_state(st)

    def undo(self) -> None:
        for it, st in zip(self.items, self.old):
            it.set_state(st)


class CropCommand(QUndoCommand):
    """Another canvas. home is the part of the new one that stays when it shrinks by itself."""

    def __init__(self, editor, old_image: QImage, new_image: QImage, offset: QPointF,
                 home: QRect, text: str = "Crop") -> None:
        super().__init__(text)
        self.editor, self.old_image, self.new_image, self.offset = editor, old_image, new_image, offset
        self.old_home, self.home = QRect(editor.home), QRect(home)

    def redo(self) -> None:
        self.editor.set_base_image(self.new_image)
        self.editor.home = QRect(self.home)
        self.editor.shift_annotations(-self.offset)

    def undo(self) -> None:
        self.editor.set_base_image(self.old_image)
        self.editor.home = QRect(self.old_home)
        self.editor.shift_annotations(self.offset)
