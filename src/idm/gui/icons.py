"""Vector icons drawn with QPainter so they match in both light and dark themes."""

from __future__ import annotations

import math
from collections.abc import Callable
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

Drawer = Callable[[QPainter, QRectF], None]


def _line(p: QPainter, r: QRectF, x1: float, y1: float, x2: float, y2: float) -> None:
    p.drawLine(
        QPointF(r.x() + r.width() * x1, r.y() + r.height() * y1),
        QPointF(r.x() + r.width() * x2, r.y() + r.height() * y2),
    )


def _pt(r: QRectF, x: float, y: float) -> QPointF:
    return QPointF(r.x() + r.width() * x, r.y() + r.height() * y)


def _sub(r: QRectF, x: float, y: float, w: float, h: float) -> QRectF:
    return QRectF(r.x() + r.width() * x, r.y() + r.height() * y, r.width() * w, r.height() * h)


def _fill(p: QPainter) -> None:
    p.setBrush(p.pen().color())


# ---------------------------------------------------------------- shapes
def _plus(p: QPainter, r: QRectF) -> None:
    _line(p, r, 0.5, 0.1, 0.5, 0.9)
    _line(p, r, 0.1, 0.5, 0.9, 0.5)


def _download(p: QPainter, r: QRectF) -> None:
    _line(p, r, 0.5, 0.05, 0.5, 0.62)
    _line(p, r, 0.25, 0.4, 0.5, 0.65)
    _line(p, r, 0.75, 0.4, 0.5, 0.65)
    _line(p, r, 0.12, 0.9, 0.88, 0.9)


def _play(p: QPainter, r: QRectF) -> None:
    _fill(p)
    p.drawPolygon(QPolygonF([_pt(r, 0.22, 0.1), _pt(r, 0.88, 0.5), _pt(r, 0.22, 0.9)]))


def _pause(p: QPainter, r: QRectF) -> None:
    _fill(p)
    p.drawRoundedRect(_sub(r, 0.2, 0.1, 0.2, 0.8), 1, 1)
    p.drawRoundedRect(_sub(r, 0.6, 0.1, 0.2, 0.8), 1, 1)


def _play_all(p: QPainter, r: QRectF) -> None:
    _fill(p)
    p.drawPolygon(QPolygonF([_pt(r, 0.08, 0.15), _pt(r, 0.5, 0.5), _pt(r, 0.08, 0.85)]))
    p.drawPolygon(QPolygonF([_pt(r, 0.52, 0.15), _pt(r, 0.94, 0.5), _pt(r, 0.52, 0.85)]))


def _pause_all(p: QPainter, r: QRectF) -> None:
    p.drawEllipse(_sub(r, 0.05, 0.05, 0.9, 0.9))
    _fill(p)
    p.drawRect(_sub(r, 0.33, 0.3, 0.12, 0.4))
    p.drawRect(_sub(r, 0.55, 0.3, 0.12, 0.4))


def _trash(p: QPainter, r: QRectF) -> None:
    _line(p, r, 0.12, 0.25, 0.88, 0.25)
    _line(p, r, 0.38, 0.12, 0.62, 0.12)
    _line(p, r, 0.38, 0.12, 0.38, 0.25)
    _line(p, r, 0.62, 0.12, 0.62, 0.25)
    path = QPainterPath()
    path.moveTo(_pt(r, 0.2, 0.25))
    path.lineTo(_pt(r, 0.25, 0.9))
    path.lineTo(_pt(r, 0.75, 0.9))
    path.lineTo(_pt(r, 0.8, 0.25))
    p.drawPath(path)
    _line(p, r, 0.42, 0.4, 0.43, 0.78)
    _line(p, r, 0.58, 0.4, 0.57, 0.78)


def _folder(p: QPainter, r: QRectF) -> None:
    path = QPainterPath()
    path.moveTo(_pt(r, 0.08, 0.3))
    path.lineTo(_pt(r, 0.08, 0.18))
    path.lineTo(_pt(r, 0.38, 0.18))
    path.lineTo(_pt(r, 0.48, 0.3))
    path.lineTo(_pt(r, 0.92, 0.3))
    path.lineTo(_pt(r, 0.92, 0.85))
    path.lineTo(_pt(r, 0.08, 0.85))
    path.closeSubpath()
    p.drawPath(path)


def _gear(p: QPainter, r: QRectF) -> None:
    c = _pt(r, 0.5, 0.5)
    rad = r.width() * 0.26
    p.drawEllipse(c, rad * 0.45, rad * 0.45)
    pen = p.pen()
    pen.setWidthF(pen.widthF() * 1.5)
    p.setPen(pen)
    for i in range(8):
        a = i * math.pi / 4
        p.drawLine(
            QPointF(c.x() + math.cos(a) * rad * 0.9, c.y() + math.sin(a) * rad * 0.9),
            QPointF(c.x() + math.cos(a) * rad * 1.55, c.y() + math.sin(a) * rad * 1.55),
        )
    p.drawEllipse(c, rad, rad)


def _details(p: QPainter, r: QRectF) -> None:
    p.drawRoundedRect(_sub(r, 0.1, 0.15, 0.8, 0.7), 2, 2)
    _line(p, r, 0.1, 0.58, 0.9, 0.58)


def _list(p: QPainter, r: QRectF) -> None:
    for y in (0.25, 0.5, 0.75):
        _line(p, r, 0.15, y, 0.85, y)


def _clock(p: QPainter, r: QRectF) -> None:
    p.drawEllipse(_sub(r, 0.1, 0.1, 0.8, 0.8))
    _line(p, r, 0.5, 0.5, 0.5, 0.27)
    _line(p, r, 0.5, 0.5, 0.66, 0.6)


def _check(p: QPainter, r: QRectF) -> None:
    path = QPainterPath()
    path.moveTo(_pt(r, 0.15, 0.52))
    path.lineTo(_pt(r, 0.4, 0.78))
    path.lineTo(_pt(r, 0.86, 0.26))
    p.drawPath(path)


def _archive(p: QPainter, r: QRectF) -> None:
    p.drawRoundedRect(_sub(r, 0.12, 0.12, 0.76, 0.76), 2, 2)
    pen = p.pen()
    pen.setStyle(Qt.PenStyle.DotLine)
    p.setPen(pen)
    _line(p, r, 0.5, 0.15, 0.5, 0.6)
    pen.setStyle(Qt.PenStyle.SolidLine)
    p.setPen(pen)
    p.drawRect(_sub(r, 0.42, 0.6, 0.16, 0.2))


def _document(p: QPainter, r: QRectF) -> None:
    path = QPainterPath()
    path.moveTo(_pt(r, 0.2, 0.08))
    path.lineTo(_pt(r, 0.62, 0.08))
    path.lineTo(_pt(r, 0.8, 0.26))
    path.lineTo(_pt(r, 0.8, 0.92))
    path.lineTo(_pt(r, 0.2, 0.92))
    path.closeSubpath()
    p.drawPath(path)
    _line(p, r, 0.62, 0.08, 0.62, 0.26)
    _line(p, r, 0.62, 0.26, 0.8, 0.26)
    _line(p, r, 0.33, 0.5, 0.67, 0.5)
    _line(p, r, 0.33, 0.66, 0.67, 0.66)


def _music(p: QPainter, r: QRectF) -> None:
    _line(p, r, 0.62, 0.12, 0.62, 0.7)
    _line(p, r, 0.62, 0.12, 0.85, 0.2)
    _fill(p)
    p.drawEllipse(_sub(r, 0.33, 0.6, 0.3, 0.26))


def _program(p: QPainter, r: QRectF) -> None:
    p.drawRoundedRect(_sub(r, 0.1, 0.15, 0.8, 0.7), 2, 2)
    _line(p, r, 0.1, 0.35, 0.9, 0.35)
    _fill(p)
    p.drawEllipse(_sub(r, 0.17, 0.21, 0.08, 0.08))
    p.drawEllipse(_sub(r, 0.3, 0.21, 0.08, 0.08))


def _video(p: QPainter, r: QRectF) -> None:
    p.drawRoundedRect(_sub(r, 0.08, 0.2, 0.6, 0.6), 2, 2)
    _fill(p)
    p.drawPolygon(QPolygonF([_pt(r, 0.7, 0.4), _pt(r, 0.92, 0.26), _pt(r, 0.92, 0.74), _pt(r, 0.7, 0.6)]))


def _image(p: QPainter, r: QRectF) -> None:
    p.drawRoundedRect(_sub(r, 0.1, 0.15, 0.8, 0.7), 2, 2)
    path = QPainterPath()
    path.moveTo(_pt(r, 0.15, 0.8))
    path.lineTo(_pt(r, 0.4, 0.5))
    path.lineTo(_pt(r, 0.58, 0.68))
    path.lineTo(_pt(r, 0.7, 0.58))
    path.lineTo(_pt(r, 0.85, 0.8))
    p.drawPath(path)
    _fill(p)
    p.drawEllipse(_sub(r, 0.62, 0.27, 0.14, 0.14))


def _file(p: QPainter, r: QRectF) -> None:
    path = QPainterPath()
    path.moveTo(_pt(r, 0.22, 0.08))
    path.lineTo(_pt(r, 0.62, 0.08))
    path.lineTo(_pt(r, 0.78, 0.24))
    path.lineTo(_pt(r, 0.78, 0.92))
    path.lineTo(_pt(r, 0.22, 0.92))
    path.closeSubpath()
    p.drawPath(path)


def _paste(p: QPainter, r: QRectF) -> None:
    p.drawRoundedRect(_sub(r, 0.18, 0.15, 0.64, 0.75), 2, 2)
    _fill(p)
    p.drawRoundedRect(_sub(r, 0.36, 0.08, 0.28, 0.14), 1, 1)


def _torrent(p: QPainter, r: QRectF) -> None:
    # A horseshoe magnet.
    path = QPainterPath()
    path.moveTo(_pt(r, 0.22, 0.12))
    path.lineTo(_pt(r, 0.22, 0.52))
    path.arcTo(QRectF(_pt(r, 0.22, 0.24).x(), _pt(r, 0.22, 0.24).y(), r.width() * 0.56, r.height() * 0.56), 180, 180)
    path.lineTo(_pt(r, 0.78, 0.12))
    p.drawPath(path)
    _line(p, r, 0.22, 0.12, 0.4, 0.12)
    _line(p, r, 0.6, 0.12, 0.78, 0.12)
    _line(p, r, 0.22, 0.3, 0.4, 0.3)
    _line(p, r, 0.6, 0.3, 0.78, 0.3)
    _line(p, r, 0.4, 0.12, 0.4, 0.3)
    _line(p, r, 0.6, 0.12, 0.6, 0.3)


def _cloud(p: QPainter, r: QRectF) -> None:
    path = QPainterPath()
    path.moveTo(_pt(r, 0.3, 0.78))
    path.arcTo(QRectF(_pt(r, 0.1, 0.5).x(), _pt(r, 0.1, 0.5).y(), r.width() * 0.34, r.height() * 0.3), 250, -180)
    path.arcTo(QRectF(_pt(r, 0.28, 0.26).x(), _pt(r, 0.28, 0.26).y(), r.width() * 0.44, r.height() * 0.44), 170, -180)
    path.arcTo(QRectF(_pt(r, 0.56, 0.44).x(), _pt(r, 0.56, 0.44).y(), r.width() * 0.34, r.height() * 0.34), 100, -190)
    path.closeSubpath()
    p.drawPath(path)
    _line(p, r, 0.5, 0.5, 0.5, 0.72)
    _line(p, r, 0.42, 0.64, 0.5, 0.72)
    _line(p, r, 0.58, 0.64, 0.5, 0.72)


def _warning(p: QPainter, r: QRectF) -> None:
    p.drawPolygon(QPolygonF([_pt(r, 0.5, 0.1), _pt(r, 0.92, 0.88), _pt(r, 0.08, 0.88)]))
    _line(p, r, 0.5, 0.38, 0.5, 0.62)
    _fill(p)
    p.drawEllipse(_sub(r, 0.46, 0.7, 0.08, 0.08))


def _stop(p: QPainter, r: QRectF) -> None:
    _fill(p)
    p.drawRoundedRect(_sub(r, 0.16, 0.16, 0.68, 0.68), 2, 2)


def _stop_all(p: QPainter, r: QRectF) -> None:
    p.drawRoundedRect(_sub(r, 0.06, 0.06, 0.56, 0.56), 2, 2)
    _fill(p)
    p.drawRoundedRect(_sub(r, 0.38, 0.38, 0.56, 0.56), 2, 2)


def _queue_lines(p: QPainter, r: QRectF) -> None:
    for y in (0.2, 0.5, 0.8):
        _line(p, r, 0.04, y, 0.4, y)


def _queue_start(p: QPainter, r: QRectF) -> None:
    _queue_lines(p, r)
    _fill(p)
    p.drawPolygon(QPolygonF([_pt(r, 0.56, 0.2), _pt(r, 0.98, 0.5), _pt(r, 0.56, 0.8)]))


def _queue_stop(p: QPainter, r: QRectF) -> None:
    _queue_lines(p, r)
    _fill(p)
    p.drawRoundedRect(_sub(r, 0.56, 0.27, 0.42, 0.46), 1, 1)


def _trash_done(p: QPainter, r: QRectF) -> None:
    _line(p, r, 0.12, 0.25, 0.88, 0.25)
    _line(p, r, 0.38, 0.12, 0.62, 0.12)
    path = QPainterPath()
    path.moveTo(_pt(r, 0.2, 0.25))
    path.lineTo(_pt(r, 0.25, 0.9))
    path.lineTo(_pt(r, 0.75, 0.9))
    path.lineTo(_pt(r, 0.8, 0.25))
    p.drawPath(path)
    tick = QPainterPath()
    tick.moveTo(_pt(r, 0.35, 0.56))
    tick.lineTo(_pt(r, 0.46, 0.7))
    tick.lineTo(_pt(r, 0.66, 0.44))
    p.drawPath(tick)


def _refresh(p: QPainter, r: QRectF) -> None:
    box = _sub(r, 0.14, 0.14, 0.72, 0.72)
    p.drawArc(box, 40 * 16, 280 * 16)
    tip = _pt(r, 0.8, 0.28)
    p.drawLine(tip, _pt(r, 0.8, 0.06))
    p.drawLine(tip, _pt(r, 0.58, 0.28))


def _info(p: QPainter, r: QRectF) -> None:
    p.drawEllipse(_sub(r, 0.08, 0.08, 0.84, 0.84))
    _line(p, r, 0.5, 0.46, 0.5, 0.72)
    _fill(p)
    p.drawEllipse(_sub(r, 0.45, 0.24, 0.1, 0.1))


def _gauge(p: QPainter, r: QRectF) -> None:
    p.drawArc(_sub(r, 0.08, 0.2, 0.84, 0.84), 0, 180 * 16)
    _line(p, r, 0.5, 0.62, 0.72, 0.36)
    _fill(p)
    p.drawEllipse(_sub(r, 0.44, 0.56, 0.12, 0.12))


def _search(p: QPainter, r: QRectF) -> None:
    p.drawEllipse(_sub(r, 0.1, 0.1, 0.56, 0.56))
    _line(p, r, 0.6, 0.6, 0.9, 0.9)


SHAPES: dict[str, Drawer] = {
    "stop": _stop,
    "stop-all": _stop_all,
    "queue-start": _queue_start,
    "queue-stop": _queue_stop,
    "trash-done": _trash_done,
    "refresh": _refresh,
    "info": _info,
    "gauge": _gauge,
    "search": _search,
    "plus": _plus,
    "download": _download,
    "play": _play,
    "pause": _pause,
    "play-all": _play_all,
    "pause-all": _pause_all,
    "trash": _trash,
    "folder": _folder,
    "gear": _gear,
    "details": _details,
    "list": _list,
    "clock": _clock,
    "check": _check,
    "archive": _archive,
    "document": _document,
    "music": _music,
    "program": _program,
    "video": _video,
    "image": _image,
    "file": _file,
    "paste": _paste,
    "warning": _warning,
    "torrent": _torrent,
    "cloud": _cloud,
}

CATEGORY_ICONS = {
    "Compressed": "archive",
    "Documents": "document",
    "Music": "music",
    "Programs": "program",
    "Video": "video",
    "Images": "image",
    "Torrents": "torrent",
}


def pixmap(name: str, color: QColor, size: int = 24, stroke: float = 0.085) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(color, size * stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    SHAPES.get(name, _file)(p, QRectF(0, 0, size, size))
    p.end()
    return pm


@lru_cache(maxsize=256)
def _icon_cached(name: str, rgba: int, size: int) -> QIcon:
    color = QColor.fromRgba(rgba)
    icon = QIcon()
    for s in (size, size * 2):
        icon.addPixmap(pixmap(name, color, s), QIcon.Mode.Normal)
        faded = QColor(color)
        faded.setAlpha(90)
        icon.addPixmap(pixmap(name, faded, s), QIcon.Mode.Disabled)
    return icon


def icon(name: str, color: QColor, size: int = 24) -> QIcon:
    return _icon_cached(name, color.rgba(), size)


# ------------------------------------------------------------ toolbar badges
def badge_pixmap(name: str, color: QColor, size: int = 32) -> QPixmap:
    """A filled, rounded tile in `color` with the glyph in white: the colourful toolbar buttons."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.26, size * 0.26)
    inset = size * 0.25
    glyph = QRectF(inset, inset, size - 2 * inset, size - 2 * inset)
    white = QColor(255, 255, 255, color.alpha())
    p.setPen(QPen(white, size * 0.062, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    SHAPES.get(name, _file)(p, glyph)
    p.end()
    return pm


@lru_cache(maxsize=128)
def _badge_cached(name: str, rgba: int, size: int) -> QIcon:
    color = QColor.fromRgba(rgba)
    grey = QColor(140, 146, 156, 110)
    result = QIcon()
    for s in (size, size * 2):
        result.addPixmap(badge_pixmap(name, color, s), QIcon.Mode.Normal)
        result.addPixmap(badge_pixmap(name, grey, s), QIcon.Mode.Disabled)
    return result


def badge_icon(name: str, color: QColor, size: int = 32) -> QIcon:
    return _badge_cached(name, color.rgba(), size)


# -------------------------------------------------------- real file-type icons
_FILE_ICONS: dict[str, QIcon | None] = {}


def file_type_icon(filename: str) -> QIcon | None:
    """The icon Windows shows for this kind of file (looked up by extension, so the file need not
    exist yet). None when the platform has nothing better than a blank page: callers fall back to
    the drawn category icons."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if not ext or len(ext) > 8:
        return None
    if ext not in _FILE_ICONS:
        found: QIcon | None = None
        try:
            from PySide6.QtCore import QFileInfo
            from PySide6.QtGui import QGuiApplication
            from PySide6.QtWidgets import QFileIconProvider

            if QGuiApplication.platformName() == "windows":
                provider = QFileIconProvider()
                candidate = provider.icon(QFileInfo(f"file.{ext}"))
                # Types no program is registered for get Windows' blank page, which says nothing
                # (and nearly vanishes on a white row): the drawn category icon is better there.
                blank = provider.icon(QFileInfo("file.idmclone-unknown-type")).pixmap(20, 20).toImage()
                if not candidate.isNull() and candidate.pixmap(20, 20).toImage() != blank:
                    found = candidate
        except Exception:  # noqa: BLE001 - an icon is never worth a crash
            found = None
        _FILE_ICONS[ext] = found
    return _FILE_ICONS[ext]
