"""The per-download progress window (IDM's "download status" dialog).

One window per download: address, status, sizes, transfer rate, time left, resume capability, an
overall bar, and under "Show details" the start positions and progress of every connection.
Two more tabs hold the speed limiter for this download and what happens when it completes.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..engine import DownloadManager, DownloadTask, Status
from .details import ElidedLabel, SegmentMap, SpeedGraph
from .i18n import tr
from .theme import Theme
from .util import fmt_bytes, fmt_eta, fmt_speed, short_error

MAX_CONNECTION_ROWS = 64


def live_status(task: DownloadTask, schedule_note: str = "") -> str:
    """The 'Status' line: what the download is doing right now, in words."""
    if task.status == Status.DOWNLOADING:
        return task.note.capitalize() if task.note else tr("Receiving data…")
    if task.status == Status.QUEUED:
        return (
            f"Waiting · scheduler {schedule_note}"
            if schedule_note.startswith("starts")
            else tr("Waiting in the queue…")
        )
    if task.status == Status.PAUSED:
        return tr("Paused")
    if task.status == Status.COMPLETED:
        return tr("Download complete")
    return f"Error: {short_error(task.error) or 'unknown'}"


def downloaded_text(task: DownloadTask) -> str:
    """'3.2 GB (55.04 %)', or just the byte count while the total is unknown."""
    done = task.size if task.status == Status.COMPLETED and task.size else task.downloaded
    if task.progress is None:
        return fmt_bytes(done)
    return f"{fmt_bytes(done)} ({task.progress * 100:.2f} %)"


class OverallBar(QWidget):
    """A plain, thick progress bar with the percentage centred on it."""

    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.task: DownloadTask | None = None
        self.setFixedHeight(22)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        task = self.task
        if task is None:
            return
        t = self.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0, 1, 0, -1)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(t.track)
        p.drawRoundedRect(r, 5, 5)
        frac = task.progress
        if frac is None and task.status == Status.DOWNLOADING:
            frac = (task.downloaded % (64 * 1024 * 1024)) / (64 * 1024 * 1024)
        if frac:
            p.setBrush(t.status_color(task.status))
            p.setClipRect(QRectF(r.x(), r.y(), r.width() * frac, r.height()))
            p.drawRoundedRect(r, 5, 5)
            p.setClipping(False)
        if task.progress is not None:
            # The label straddles the fill edge: white over the filled part, normal text over the track.
            text = f"{task.progress * 100:.1f}%"
            edge = r.x() + r.width() * task.progress
            p.setClipRect(QRectF(edge, r.y(), r.right() - edge + 1, r.height()))
            p.setPen(t.text)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
            p.setClipRect(QRectF(r.x(), r.y(), edge - r.x(), r.height()))
            p.setPen(QColor("white"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
        p.end()


class DownloadProgressDialog(QDialog):
    def __init__(
        self,
        task: DownloadTask,
        manager: DownloadManager,
        theme: Theme,
        *,
        when_done: QComboBox | None = None,
        on_complete_dialog_toggled: Callable[[bool], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.task = task
        self.manager = manager
        self.theme = theme
        self._main_when_done = when_done
        self._on_complete_toggled = on_complete_dialog_toggled
        self._seen: dict[int, int] = {}  # connection row -> bytes at the previous refresh
        self.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint, True)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        # ---------------------------------------------------------- status tab
        self.url = ElidedLabel(task.origin or task.url)
        self.url.setToolTip(task.origin or task.url)
        self.status = QLabel()
        self.file_size = QLabel()
        self.downloaded = QLabel()
        self.rate = QLabel()
        self.time_left = QLabel()
        self.resume = QLabel()
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setHorizontalSpacing(24)
        form.setVerticalSpacing(5)
        for name, widget in (
            ("Status", self.status),
            ("File size", self.file_size),
            ("Downloaded", self.downloaded),
            ("Transfer rate", self.rate),
            ("Time left", self.time_left),
            ("Resume capability", self.resume),
        ):
            key = QLabel(name)
            key.setObjectName("muted")
            form.addRow(key, widget)
        status_tab = QWidget()
        st = QVBoxLayout(status_tab)
        st.setContentsMargins(14, 12, 14, 12)
        st.setSpacing(10)
        st.addWidget(self.url)
        st.addLayout(form)

        # --------------------------------------------------- speed limiter tab
        self.limit_on = QCheckBox("Use speed limiter for this download")
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(1, 10_000_000)
        self.limit_spin.setSuffix(" KB/s")
        self.limit_spin.setFixedWidth(150)
        self.limit_spin.setAccessibleName("Maximum download speed")
        self.limit_on.setChecked(task.speed_limit > 0)
        self.limit_spin.setValue(task.speed_limit // 1024 if task.speed_limit else manager.settings.speed_limiter_kb)
        self.limit_spin.setEnabled(task.speed_limit > 0)
        self.limit_on.toggled.connect(self._apply_limit)
        self.limit_spin.valueChanged.connect(self._apply_limit)
        limit_row = QHBoxLayout()
        limit_row.addWidget(QLabel("Maximum download speed"))
        limit_row.addWidget(self.limit_spin)
        limit_row.addStretch(1)
        limit_note = QLabel(
            "Applies to this download only and takes effect immediately. "
            "The limiter for all downloads is in Downloads › Speed limiter."
        )
        limit_note.setObjectName("muted")
        limit_note.setWordWrap(True)
        limit_tab = QWidget()
        lt = QVBoxLayout(limit_tab)
        lt.setContentsMargins(14, 12, 14, 12)
        lt.setSpacing(10)
        lt.addWidget(self.limit_on)
        lt.addLayout(limit_row)
        lt.addWidget(limit_note)
        lt.addStretch(1)

        # ------------------------------------------------- on-completion tab
        self.show_complete = QCheckBox("Show the 'Download complete' dialog")
        self.show_complete.setChecked(manager.settings.show_complete_dialog)
        self.show_complete.toggled.connect(self._toggle_complete_dialog)
        self.show_complete.setEnabled(on_complete_dialog_toggled is not None)
        self.when_done = QComboBox()
        self.when_done.setFixedWidth(220)
        self.when_done.setAccessibleName("When all downloads have finished")
        if when_done is not None:
            for i in range(when_done.count()):
                self.when_done.addItem(when_done.itemText(i).replace("When done: ", ""), when_done.itemData(i))
            self.when_done.setCurrentIndex(when_done.currentIndex())
            self.when_done.currentIndexChanged.connect(when_done.setCurrentIndex)
        done_row = QHBoxLayout()
        done_row.addWidget(QLabel("When all downloads have finished"))
        done_row.addWidget(self.when_done)
        done_row.addStretch(1)
        done_tab = QWidget()
        dt = QVBoxLayout(done_tab)
        dt.setContentsMargins(14, 12, 14, 12)
        dt.setSpacing(10)
        self.open_when_done = QCheckBox("Open the file when this download finishes")
        dt.addWidget(self.open_when_done)
        dt.addWidget(self.show_complete)
        if when_done is not None:
            dt.addLayout(done_row)
        dt.addStretch(1)

        self.tabs = QTabWidget()
        self.tabs.addTab(status_tab, "Download status")
        self.tabs.addTab(limit_tab, "Speed limiter")
        self.tabs.addTab(done_tab, "Options on completion")
        self.tabs.setMinimumWidth(540)  # the window sizes itself to its content (details shown or hidden)

        # --------------------------------------------------- bar and buttons
        self.bar = OverallBar(theme)
        self.bar.task = task
        self.details_btn = QPushButton()
        self.details_btn.setAutoDefault(False)
        self.details_btn.clicked.connect(self._toggle_details)
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setAutoDefault(False)
        self.pause_btn.setMinimumWidth(96)
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setAutoDefault(False)
        self.cancel_btn.setMinimumWidth(96)
        self.cancel_btn.setToolTip("Stop this download and close the window; it stays in the list and can be resumed")
        self.cancel_btn.clicked.connect(self._cancel)
        buttons = QHBoxLayout()
        buttons.addWidget(self.details_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.pause_btn)
        buttons.addWidget(self.cancel_btn)

        # ------------------------------------------------------------ details
        self.details = QWidget()
        self.segments_caption = QLabel("Start positions and download progress by connections")
        self.segments_caption.setObjectName("muted")
        self.segments = SegmentMap(theme)
        self.segments.setFixedHeight(20)
        self.segments.set_task(task)
        self.graph = SpeedGraph(theme)
        self.connections = QTreeWidget()
        self.connections.setObjectName("connections")
        self.connections.setRootIsDecorated(False)
        self.connections.setUniformRowHeights(True)
        self.connections.setAlternatingRowColors(True)
        self.connections.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.connections.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.connections.setHeaderLabels(["N.", "Downloaded", "Info"])
        header = self.connections.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setStretchLastSection(True)
        self.connections.setColumnWidth(0, 52)
        self.connections.setColumnWidth(1, 120)
        self.connections.setFixedHeight(168)
        dl = QVBoxLayout(self.details)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(6)
        dl.addWidget(self.segments_caption)
        dl.addWidget(self.segments)
        dl.addWidget(self.connections)
        dl.addWidget(self.graph)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)
        root.addWidget(self.tabs)
        root.addWidget(self.bar)
        root.addLayout(buttons)
        root.addWidget(self.details)
        root.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)
        self.set_details_visible(True)
        self.refresh()

    # --------------------------------------------------------------- actions
    def _toggle_details(self) -> None:
        self.set_details_visible(self.details.isHidden())

    def set_details_visible(self, shown: bool) -> None:
        self.details.setVisible(shown)
        self.details_btn.setText(tr("<< Hide details") if shown else tr("Show details >>"))
        if shown:
            self._refresh_connections()

    def _apply_limit(self, *_args: object) -> None:
        on = self.limit_on.isChecked()
        self.limit_spin.setEnabled(on)
        self.manager.set_task_limit(self.task.id, self.limit_spin.value() * 1024 if on else 0)

    def _toggle_complete_dialog(self, shown: bool) -> None:
        if self._on_complete_toggled is not None:
            self._on_complete_toggled(shown)

    def _toggle_pause(self) -> None:
        if self.task.status in (Status.DOWNLOADING, Status.QUEUED):
            self.manager.pause_task(self.task.id)
        elif self.task.status in (Status.PAUSED, Status.ERROR):
            self.manager.start_task(self.task.id)

    def _cancel(self) -> None:
        if self.task.status in (Status.DOWNLOADING, Status.QUEUED):
            self.manager.pause_task(self.task.id)
        self.close()

    # --------------------------------------------------------------- refresh
    def refresh(self) -> None:
        """Called by the main window's timer while the window is open."""
        t = self.task
        if t.id not in self.manager.tasks:
            self.close()  # removed from the list
            return
        pct = f"{t.progress * 100:.0f}% " if t.progress is not None else ""
        title = f"{pct}{t.filename}"
        if self.windowTitle() != title:
            self.setWindowTitle(title)
        sched = self.manager.schedule_note(t.queue) if t.status == Status.QUEUED else ""
        self.status.setText(live_status(t, sched))
        wanted = "error" if t.status == Status.ERROR else ""
        if self.status.objectName() != wanted:
            self.status.setObjectName(wanted)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)
        self.status.setToolTip(t.error or "")
        self.file_size.setText(fmt_bytes(t.size) if t.size else tr("Unknown"))
        self.downloaded.setText(downloaded_text(t))
        self.rate.setText(fmt_speed(t.speed) if t.status == Status.DOWNLOADING and t.speed else "—")
        self.time_left.setText(fmt_eta(t.eta) if t.eta is not None else "—")
        if t.kind == "torrent":
            self.resume.setText(tr("Yes"))
        else:
            self.resume.setText(tr("Yes" if t.resumable else "No (starts over if it is paused)"))
        running = t.status in (Status.DOWNLOADING, Status.QUEUED)
        self.pause_btn.setText(tr("Pause" if running else ("Retry" if t.status == Status.ERROR else "Resume")))
        self.pause_btn.setEnabled(t.status != Status.COMPLETED)
        self.cancel_btn.setText(tr("Cancel" if running else "Close"))
        if self._main_when_done is not None and self.when_done.currentIndex() != self._main_when_done.currentIndex():
            self.when_done.blockSignals(True)
            self.when_done.setCurrentIndex(self._main_when_done.currentIndex())
            self.when_done.blockSignals(False)
        self.bar.update()
        if not self.details.isHidden():
            self._refresh_connections()
            self.segments.update()
            if t.status == Status.DOWNLOADING:
                self.graph.add_sample(t.speed)

    def _refresh_connections(self) -> None:
        t = self.task
        if t.kind == "torrent":
            caption = "Pieces received so far"
        elif t.kind == "media":
            caption = "Fetched through yt-dlp: one stream at a time"
        else:
            caption = "Start positions and download progress by connections"
        if self.segments_caption.text() != caption:
            self.segments_caption.setText(caption)
        segs = t.segments[:MAX_CONNECTION_ROWS] if t.kind in ("file", "mega") else []
        tree = self.connections
        while tree.topLevelItemCount() > len(segs):
            tree.takeTopLevelItem(tree.topLevelItemCount() - 1)
        while tree.topLevelItemCount() < len(segs):
            item = QTreeWidgetItem([str(tree.topLevelItemCount() + 1), "", ""])
            item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            tree.addTopLevelItem(item)
        for i, seg in enumerate(segs):
            row = tree.topLevelItem(i)
            if row is None:
                continue
            before = self._seen.get(i)
            self._seen[i] = seg.downloaded
            if seg.done or t.status == Status.COMPLETED:
                info = "Complete"
            elif t.status != Status.DOWNLOADING:
                info = (
                    "Paused" if t.status == Status.PAUSED else ("Waiting…" if t.status == Status.QUEUED else "Stopped")
                )
            elif before is not None and seg.downloaded > before:
                info = tr("Receiving data…")
            elif seg.downloaded:
                info = "Waiting for data…"
            else:
                info = "Connecting…"
            text = fmt_bytes(seg.downloaded)
            if row.text(1) != text:
                row.setText(1, text)
            if row.text(2) != info:
                row.setText(2, info)
