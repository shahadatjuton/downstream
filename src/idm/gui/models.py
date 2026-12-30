"""Qt models over the manager's task list: the table model, a search/sort proxy, and the
progress/segment-map delegate."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import (
    QAbstractTableModel,
    QMimeData,
    QModelIndex,
    QRectF,
    QSize,
    QSortFilterProxyModel,
    Qt,
    QUrl,
)
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPalette
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem

from ..engine import DownloadManager, DownloadTask, Settings, Status
from .details import paint_segment_map
from .i18n import tr
from .icons import CATEGORY_ICONS, file_type_icon, icon
from .theme import Theme
from .util import fmt_bytes, fmt_eta, fmt_speed, fmt_time, fmt_when, friendly_error, short_error

# Same set and order as IDM's list: name, size, status, time left, transfer rate, date, description
# (plus a progress bar, which IDM only shows in its per-download window).
COLUMNS = ["File name", "Size", "Status", "Progress", "Time left", "Transfer rate", "Date added", "Description"]
COL_NAME, COL_SIZE, COL_STATUS, COL_PROGRESS, COL_ETA, COL_SPEED, COL_ADDED, COL_DESC = range(8)
ROW_HEIGHT = 30

TaskRole = Qt.ItemDataRole.UserRole + 1
SortRole = Qt.ItemDataRole.UserRole + 2

STATUS_LABEL = {
    Status.QUEUED: "Queued",
    Status.DOWNLOADING: "Downloading",
    Status.PAUSED: "Paused",
    Status.COMPLETED: "Complete",
    Status.ERROR: "Error",
}
STATUS_ORDER = {Status.DOWNLOADING: 0, Status.QUEUED: 1, Status.PAUSED: 2, Status.ERROR: 3, Status.COMPLETED: 4}


def status_text(task: DownloadTask) -> str:
    """Short, sortable status for the Status column: 'Downloading', 'Error · HTTP 403', ..."""
    label = tr(STATUS_LABEL[task.status])
    if task.status == Status.ERROR and task.error:
        retry = f" · {task.note}" if task.note.startswith("retry") else ""  # 'retry 1 of 3 in 30 s'
        return f"{label} · {short_error(task.error)}{retry}"
    if task.status == Status.DOWNLOADING and task.note:
        return f"{label} · {task.note}"
    return label


def progress_text(task: DownloadTask, schedule_note: str = "") -> str:
    """Top line of the Progress cell. Complements the Status column instead of repeating it:
    '55.6%  ·  3.1 GB of 5.5 GB' while downloading, 'Paused  ·  42.5%', 'Error · HTTP 403'."""
    if task.status == Status.ERROR:
        return f"Error · {short_error(task.error) or 'unknown'}"
    if task.status == Status.COMPLETED:
        return "Complete"
    pct = f"{task.progress * 100:.1f}%" if task.progress is not None else ""
    if task.status == Status.DOWNLOADING:
        if task.size:
            return f"{pct}  ·  {fmt_bytes(task.downloaded)} of {fmt_bytes(task.size)}"
        return f"{fmt_bytes(task.downloaded)} received"
    if task.status == Status.PAUSED:
        return f"Paused  ·  {pct}" if pct and task.downloaded else "Paused"
    if schedule_note.startswith("starts"):
        return f"Queued · scheduler {schedule_note}"
    return "Queued"


def description_text(task: DownloadTask) -> str:
    """Description column: what the user typed, else the page/video title, else the site."""
    if task.description:
        return task.description
    if task.title and task.title != task.filename:
        return task.title
    if task.kind == "torrent":
        return "Torrent"
    from urllib.parse import urlparse

    host = urlparse(task.origin or task.url).hostname or ""
    return host[4:] if host.startswith("www.") else host


class TaskFilter:
    """Which tasks the main list shows. `name` is a category name or one of the pseudo-filters."""

    ALL = "All downloads"
    ACTIVE = "Unfinished"
    DONE = "Finished"
    TORRENTS = "Torrents"
    QUEUES = "Queues"
    ANY_QUEUE = "*"
    PSEUDO = (ALL, ACTIVE, DONE)

    def __init__(self, name: str = ALL, state: str = ALL, queue: str | None = None) -> None:
        """`state` narrows a category to unfinished or finished downloads, like the category
        folders under IDM's Unfinished / Finished branches. `queue` shows what is waiting in one
        queue ('' = the main queue, ANY_QUEUE = every queue) instead."""
        self.name = name
        self.state = name if name in self.PSEUDO else state
        self.queue = queue

    def _key(self) -> tuple[str, str, str | None]:
        return (self.name, self.state, self.queue)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, TaskFilter) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def accepts(self, task: DownloadTask, settings: Settings) -> bool:
        if self.queue is not None:
            mine = settings.queue_of(task.queue)
            if task.status == Status.COMPLETED:
                # Finished files leave a queue's view, except in a synchronisation queue: there
                # they are what the queue is about.
                return self.queue == mine != "" and settings.queue_spec(mine).sync_hours > 0
            return self.queue == self.ANY_QUEUE or mine == self.queue
        if self.state == self.ACTIVE and task.status == Status.COMPLETED:
            return False
        if self.state == self.DONE and task.status != Status.COMPLETED:
            return False
        if self.name in self.PSEUDO:
            return True
        if self.name == self.TORRENTS:
            return task.kind == "torrent"
        if task.kind == "torrent":
            return False  # a torrent's folder name has no extension; keep it out of "Documents" etc.
        return settings.category_for(task.filename) == self.name


def icon_name_for(task: DownloadTask, settings: Settings) -> str:
    if task.kind == "media":
        return "video"
    if task.kind == "torrent":
        return "torrent"
    if task.kind == "mega":
        return "cloud"
    cat = settings.category_for(task.filename)
    return CATEGORY_ICONS.get(cat or "", "file")


class TaskTableModel(QAbstractTableModel):
    def __init__(self, manager: DownloadManager, theme: Theme, parent=None) -> None:
        super().__init__(parent)
        self.manager = manager
        self.theme = theme
        self.filter = TaskFilter()
        self._tasks: list[DownloadTask] = []
        self._shown: list[tuple] = []  # what each row displayed at the last refresh
        self._speed: dict[str, float] = {}  # smoothed speed per running task

    # ------------------------------------------------------------ refresh
    def smooth_speed(self, task: DownloadTask) -> float:
        """The speed shown for a task: an average over the last moments, so the number (and the
        time left that follows from it) reads steadily instead of jumping on every sample."""
        return self._speed.get(task.id, task.speed) if task.status == Status.DOWNLOADING else 0.0

    def smooth_eta(self, task: DownloadTask) -> float | None:
        speed = self.smooth_speed(task)
        if task.status != Status.DOWNLOADING or not task.size or speed <= 0:
            return None
        return max(0.0, (task.size - task.downloaded) / speed)

    def _row_state(self, t: DownloadTask) -> tuple:
        # Everything the text columns show. Byte counts are left out on purpose: they change
        # constantly and only the progress cell, repainted by refresh_progress, needs them.
        pct = int((t.progress or 0) * 1000)
        return (t.status, t.filename, t.size, t.error, t.note, t.description, int(self._speed.get(t.id, 0) / 8192), pct)

    def refresh(self) -> None:
        """Bring the rows in line with the manager. Only what changed is announced to the view:
        rows are inserted and removed one by one (the selection and the scroll position stay
        where they are) and unchanged rows are not repainted."""
        settings = self.manager.settings
        tasks = [t for t in self.manager.snapshot() if self.filter.accepts(t, settings)]
        running: dict[str, float] = {}
        for t in tasks:
            if t.status == Status.DOWNLOADING:
                old = self._speed.get(t.id)
                running[t.id] = t.speed if old is None else old * 0.7 + t.speed * 0.3
        self._speed = running
        if [t.id for t in tasks] != [t.id for t in self._tasks]:
            self._sync_rows(tasks)
        self._tasks = tasks
        shown = [self._row_state(t) for t in tasks]
        if len(shown) != len(self._shown):
            self._shown = shown
            if tasks:
                self.dataChanged.emit(self.index(0, COL_NAME), self.index(len(tasks) - 1, COL_DESC), [])
            return
        start = -1
        last = len(COLUMNS) - 1
        for row, state in enumerate(shown):
            if state != self._shown[row]:
                if start < 0:
                    start = row
            elif start >= 0:
                self.dataChanged.emit(self.index(start, 0), self.index(row - 1, last), [])
                start = -1
        if start >= 0:
            self.dataChanged.emit(self.index(start, 0), self.index(len(shown) - 1, last), [])
        self._shown = shown

    def refresh_progress(self) -> None:
        """Repaint just the progress cells of running downloads. Cheap enough to call many times
        a second, which is what makes the bars move smoothly."""
        for row, t in enumerate(self._tasks):
            if t.status == Status.DOWNLOADING:
                cell = self.index(row, COL_PROGRESS)
                self.dataChanged.emit(cell, cell, [Qt.ItemDataRole.DisplayRole])

    def _sync_rows(self, tasks: list[DownloadTask]) -> None:
        wanted = {t.id for t in tasks}
        for row in range(len(self._tasks) - 1, -1, -1):
            if self._tasks[row].id not in wanted:
                self.beginRemoveRows(QModelIndex(), row, row)
                del self._tasks[row]
                self.endRemoveRows()
        have = {t.id for t in self._tasks}
        for i, t in enumerate(tasks):
            if t.id not in have:
                at = min(i, len(self._tasks))
                self.beginInsertRows(QModelIndex(), at, at)
                self._tasks.insert(at, t)
                self.endInsertRows()
                have.add(t.id)
        if [t.id for t in self._tasks] != [t.id for t in tasks]:
            # Same downloads in another order (queue position changed): move the persistent
            # indexes along so the selection follows its rows.
            self.layoutAboutToBeChanged.emit()
            new_row = {t.id: i for i, t in enumerate(tasks)}
            before = self.persistentIndexList()
            after = [self.index(new_row[self._tasks[ix.row()].id], ix.column()) for ix in before]
            self._tasks = list(tasks)
            self.changePersistentIndexList(before, after)
            self.layoutChanged.emit()
        self._shown = []

    def set_filter(self, flt: TaskFilter) -> None:
        self.filter = flt
        self.beginResetModel()
        settings = self.manager.settings
        self._tasks = [t for t in self.manager.snapshot() if flt.accepts(t, settings)]
        self._shown = []
        self.endResetModel()

    def task_at(self, row: int) -> DownloadTask | None:
        return self._tasks[row] if 0 <= row < len(self._tasks) else None

    def row_of(self, task_id: str) -> int:
        for i, t in enumerate(self._tasks):
            if t.id == task_id:
                return i
        return -1

    # ------------------------------------------------------- Qt interface
    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._tasks)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return tr(COLUMNS[section])
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if section in (COL_SIZE, COL_SPEED, COL_ETA):
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return None

    # Finished files can be dragged out of the list, into Explorer or any other program.
    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        base = super().flags(index)
        task = self.task_at(index.row())
        if task is not None and task.status == Status.COMPLETED:
            return base | Qt.ItemFlag.ItemIsDragEnabled
        return base

    def mimeTypes(self) -> list[str]:  # noqa: N802
        return ["text/uri-list"]

    def supportedDragActions(self) -> Qt.DropAction:  # noqa: N802
        return Qt.DropAction.CopyAction

    def mimeData(self, indexes) -> QMimeData | None:  # noqa: N802
        paths: list[Path] = []
        for row in sorted({ix.row() for ix in indexes}):
            task = self.task_at(row)
            if task is not None and task.status == Status.COMPLETED and task.final_path.exists():
                paths.append(task.final_path)
        if not paths:
            return None
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
        return mime

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        task = self.task_at(index.row())
        if task is None:
            return None
        col = index.column()
        if role == TaskRole:
            return task
        if role == SortRole:
            if col == COL_NAME:
                return task.filename.lower()
            if col == COL_SIZE:
                return task.size or 0
            if col in (COL_STATUS, COL_PROGRESS):
                return STATUS_ORDER[task.status] * 1000 - int((task.progress or 0) * 999)
            if col == COL_DESC:
                return description_text(task).lower()
            if col == COL_SPEED:
                return self.smooth_speed(task)
            if col == COL_ETA:
                eta = self.smooth_eta(task)
                return eta if eta is not None else 1e12
            if col == COL_ADDED:
                return task.created_at
        if role == Qt.ItemDataRole.DisplayRole:
            if col == COL_NAME:
                return task.filename
            if col == COL_SIZE:
                return fmt_bytes(task.size) if task.size else "—"
            if col == COL_STATUS:
                return status_text(task)
            if col == COL_PROGRESS:
                return STATUS_LABEL[task.status]  # painted by ProgressDelegate; text for accessibility
            if col == COL_DESC:
                return description_text(task)
            if col == COL_SPEED:
                return fmt_speed(self.smooth_speed(task))
            if col == COL_ETA:
                return fmt_eta(self.smooth_eta(task))
            if col == COL_ADDED:
                return fmt_when(task.created_at)
        if role == Qt.ItemDataRole.DecorationRole and col == COL_NAME:
            if task.kind in ("file", "mega"):
                native = file_type_icon(task.filename)  # the icon Explorer shows for this file type
                if native is not None:
                    return native
            color = self.theme.danger if task.status == Status.ERROR else self.theme.muted
            return icon(icon_name_for(task, self.manager.settings), color, 20)
        if role == Qt.ItemDataRole.ToolTipRole:
            if col == COL_PROGRESS:
                return progress_text(
                    task, self.manager.schedule_note(task.queue) if task.status == Status.QUEUED else ""
                )
            if col == COL_ADDED:
                return fmt_time(task.created_at)
            lines = [task.filename, task.origin or task.url, f"Saved to: {task.dest_dir}"]
            if task.error:
                lines.append(f"Problem: {friendly_error(task.error)}")
                lines.append(f"Details: {task.error}")
            return "\n".join(lines)
        if role == Qt.ItemDataRole.TextAlignmentRole and col in (COL_SIZE, COL_SPEED, COL_ETA):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole:
            if task.status == Status.ERROR and col in (COL_NAME, COL_STATUS):
                return self.theme.danger  # name + status carry the signal; a whole red row shouts
            if col == COL_STATUS and task.status != Status.QUEUED:
                return self.theme.status_color(task.status)
            if col in (COL_SIZE, COL_SPEED, COL_ETA, COL_ADDED, COL_DESC):
                return self.theme.muted
        if role == Qt.ItemDataRole.SizeHintRole:
            return QSize(0, ROW_HEIGHT)
        return None


class TaskProxyModel(QSortFilterProxyModel):
    """Search-as-you-type over name and URL, plus column sorting via SortRole."""

    def __init__(self, source: TaskTableModel, parent=None) -> None:
        super().__init__(parent)
        self.setSourceModel(source)
        self.setSortRole(SortRole)
        self.setDynamicSortFilter(True)
        self._needle = ""

    def set_search(self, text: str) -> None:
        self._needle = text.strip().lower()
        self.invalidateRowsFilter()

    def filterAcceptsRow(self, source_row: int, parent: QModelIndex) -> bool:  # noqa: N802
        if not self._needle:
            return True
        source = self.sourceModel()
        assert isinstance(source, TaskTableModel)
        task = source.task_at(source_row)
        if task is None:
            return False
        hay = f"{task.filename} {task.url} {task.title}".lower()
        return all(word in hay for word in self._needle.split())

    def task_at(self, proxy_row: int) -> DownloadTask | None:
        idx = self.index(proxy_row, 0)
        return idx.data(TaskRole) if idx.isValid() else None

    def row_of(self, task_id: str) -> int:
        for r in range(self.rowCount()):
            t = self.task_at(r)
            if t is not None and t.id == task_id:
                return r
        return -1


class CellDelegate(QStyledItemDelegate):
    """Plain cells. A selected cell normally switches to the palette's highlight-text colour, which
    would turn the blue 'Downloading' / green 'Complete' / red 'Error' black; keep the cell's own colour."""

    def initStyleOption(self, option: QStyleOptionViewItem, index: QModelIndex) -> None:  # noqa: N802
        super().initStyleOption(option, index)
        fg = index.data(Qt.ItemDataRole.ForegroundRole)
        if fg is not None:
            for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
                option.palette.setColor(group, QPalette.ColorRole.HighlightedText, fg)


class ProgressDelegate(QStyledItemDelegate):
    """Progress column: the percentage, then the segment map, on one compact line."""

    def __init__(self, theme: Theme, parent=None, manager: DownloadManager | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.manager = manager

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802
        return QSize(150, ROW_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        task: DownloadTask | None = index.data(TaskRole)
        if task is None:
            super().paint(painter, option, index)
            return
        t = self.theme
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect, t.accent_soft)
        elif index.row() % 2 == 1:
            painter.fillRect(option.rect, t.alt)

        rect = QRectF(option.rect).adjusted(8, 0, -10, 0)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont(option.font)
        painter.setFont(font)
        fm = QFontMetrics(font)
        pct = task.progress
        label = f"{pct * 100:.0f}%" if pct is not None and (task.downloaded or pct >= 1.0) else ""
        label_w = fm.horizontalAdvance("100%") + 8
        show_label = rect.width() >= label_w + 40
        if show_label:
            painter.setPen(t.status_color(task.status) if task.status != Status.QUEUED else t.muted)
            painter.drawText(
                QRectF(rect.x(), rect.y(), label_w - 8, rect.height()),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
        bar_x = rect.x() + (label_w if show_label else 0)
        bar_h = 8.0
        bar = QRectF(bar_x, rect.center().y() - bar_h / 2 + 0.5, max(8.0, rect.right() - bar_x), bar_h)
        paint_segment_map(painter, bar, task, t, radius=4.0)
        painter.restore()
