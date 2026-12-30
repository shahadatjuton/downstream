"""The drop target (IDM: View › Drop target): a small always-on-top tile. Drag a link from the
browser onto it and the download dialog opens, even while the main window is in the tray."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QPaintEvent,
)
from PySide6.QtWidgets import QMenu, QWidget

from .icons import badge_pixmap

SIZE = 56


class DropTarget(QWidget):
    dropped = Signal(list)  # the links that were dropped
    activated = Signal()  # double-click: show the main window
    add_requested = Signal()
    hide_requested = Signal()

    def __init__(self, urls_from_mime: Callable[[object], list[str]], color: QColor) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint,
        )
        self._urls_from_mime = urls_from_mime
        self.color = color
        self._hot = False
        self._grab: QPoint | None = None
        self._moved = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAcceptDrops(True)
        self.setFixedSize(SIZE, SIZE)
        self.setWindowTitle("IDM Clone drop target")
        self.setToolTip("Drop a link here to download it.\nDrag to move · double-click for the main window")
        self.move_to_default()

    def move_to_default(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.move(area.right() - SIZE - 40, area.bottom() - SIZE - 120)

    def place(self, pos: QPoint) -> None:
        """Restore a saved position, unless that spot is no longer on any screen."""
        for screen in QGuiApplication.screens():
            if screen.availableGeometry().contains(pos + QPoint(SIZE // 2, SIZE // 2)):
                self.move(pos)
                return
        self.move_to_default()

    # ---------------------------------------------------------------- paint
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        color = self.color.lighter(125) if self._hot else self.color
        ratio = self.devicePixelRatioF()
        pm = badge_pixmap("download", color, int((SIZE - 4) * ratio))
        p.setOpacity(1.0 if self._hot else 0.92)
        p.drawPixmap(QRectF(2, 2, SIZE - 4, SIZE - 4), pm, QRectF(pm.rect()))
        p.end()

    # ------------------------------------------------------------ drag/drop
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if self._urls_from_mime(event.mimeData()):
            event.acceptProposedAction()
            self._hot = True
            self.update()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:  # noqa: N802
        self._hot = False
        self.update()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        urls = self._urls_from_mime(event.mimeData())
        self._hot = False
        self.update()
        if urls:
            event.acceptProposedAction()
            self.dropped.emit(urls)

    # ---------------------------------------------------------------- mouse
    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._grab = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._moved = False

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._grab is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._grab)
            self._moved = True

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._grab = None

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit()

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # noqa: N802
        menu = QMenu(self)
        menu.addAction("Add URL…", self.add_requested.emit)
        menu.addAction("Show IDM Clone", self.activated.emit)
        menu.addSeparator()
        menu.addAction("Hide drop target", self.hide_requested.emit)
        menu.exec(event.globalPos())
