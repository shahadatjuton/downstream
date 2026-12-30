"""Scheduler (IDM: Downloads › Scheduler): the list of queues on the left; on the right, when the
chosen queue may run and how many of its files download at the same time."""

from __future__ import annotations

from dataclasses import asdict, replace

from PySide6.QtCore import QTime
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from ..engine import Settings
from ..engine.settings import MAIN_QUEUE, QueueSpec

MAIN_LABEL = "Main download queue"
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def queue_label(name: str) -> str:
    return name or MAIN_LABEL


def valid_queue_name(name: str, existing: list[str]) -> str:
    """'' when `name` can be used for a new queue, else the reason it cannot."""
    name = name.strip()
    if not name:
        return "Give the queue a name."
    if len(name) > 40:
        return "That name is too long (40 characters at most)."
    taken = {n.lower() for n in existing} | {MAIN_LABEL.lower()}
    if name.lower() in taken:
        return f"There is already a queue called '{name}'."
    return ""


def _qtime(hhmm: str, fallback: str) -> QTime:
    t = QTime.fromString(hhmm, "HH:mm")
    return t if t.isValid() else QTime.fromString(fallback, "HH:mm")


class QueuesDialog(QDialog):
    def __init__(self, settings: Settings, parent: QWidget | None = None, select: str = MAIN_QUEUE) -> None:
        super().__init__(parent)
        self.setWindowTitle("Scheduler")
        self.setMinimumWidth(720)
        self._original = settings
        self.specs: list[QueueSpec] = [settings.queue_spec(MAIN_QUEUE)]
        self.specs += [settings.queue_spec(name) for name in settings.queue_names()]
        self._row = -1

        self.list = QListWidget()
        self.list.setObjectName("plain")
        self.list.setFixedWidth(220)
        self.list.setAccessibleName("Queues")
        new_btn = QPushButton("New queue…")
        new_btn.setAutoDefault(False)
        new_btn.clicked.connect(self._new_queue)
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setAutoDefault(False)
        self.delete_btn.clicked.connect(self._delete_queue)
        list_buttons = QHBoxLayout()
        list_buttons.addWidget(new_btn)
        list_buttons.addWidget(self.delete_btn)
        left = QVBoxLayout()
        left.addWidget(self.list, 1)
        left.addLayout(list_buttons)

        self.title = QLabel()
        self.title.setObjectName("title")
        self.enabled = QCheckBox("Only download this queue inside a time window")
        self.start = QTimeEdit()
        self.start.setDisplayFormat("HH:mm")
        self.start.setFixedWidth(100)
        self.stop = QTimeEdit()
        self.stop.setDisplayFormat("HH:mm")
        self.stop.setFixedWidth(100)
        self.days: list[QCheckBox] = []
        days_row = QHBoxLayout()
        days_row.setSpacing(14)
        for name in DAY_NAMES:
            cb = QCheckBox(name)
            self.days.append(cb)
            days_row.addWidget(cb)
        days_row.addStretch(1)
        self.concurrent = QSpinBox()
        self.concurrent.setRange(1, 20)
        self.concurrent.setFixedWidth(100)
        self.enabled.toggled.connect(self._sync_enabled)
        note = QLabel(
            "A stop time earlier than the start time runs past midnight (23:00 to 07:00). "
            "Files that are downloading when the window closes are paused and continue when it opens "
            "again. Stopped files wait for 'Start Queue'; the window never starts them by itself. "
            "Right-click downloads in the list and choose 'Move to queue' to fill a queue."
        )
        note.setObjectName("muted")
        note.setWordWrap(True)
        form = QFormLayout()
        form.setVerticalSpacing(10)
        form.addRow(self.title)
        form.addRow("Files at the same time", self.concurrent)
        self.sync_hours = QSpinBox()
        self.sync_hours.setRange(0, 24 * 60)
        self.sync_hours.setSpecialValueText("Never")
        self.sync_hours.setSuffix(" h")
        self.sync_hours.setFixedWidth(100)
        self.sync_hours.setToolTip(
            "A synchronisation queue: its finished files are compared with the server this often, and a file "
            "that changed there is downloaded again in place of the old copy."
        )
        self.sync_label = QLabel("Check for changed files every")
        form.addRow(self.sync_label, self.sync_hours)
        form.addRow("", self.enabled)
        form.addRow("Start downloading at", self.start)
        form.addRow("Stop downloading at", self.stop)
        form.addRow("On", days_row)
        form.addRow(note)

        body = QHBoxLayout()
        body.setSpacing(18)
        body.addLayout(left)
        body.addLayout(form, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("primary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(14)
        root.addLayout(body)
        root.addWidget(buttons)

        self._fill_list()
        self.list.currentRowChanged.connect(self._show_row)
        names = [s.name for s in self.specs]
        self.list.setCurrentRow(names.index(select) if select in names else 0)

    # ----------------------------------------------------------------- list
    def _fill_list(self) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        self.list.addItems([queue_label(s.name) for s in self.specs])
        self.list.blockSignals(False)

    def _new_queue(self) -> None:
        name, ok = QInputDialog.getText(self, "New queue", "Name of the new queue:")
        if not ok:
            return
        self.add_queue(name)

    def add_queue(self, name: str) -> bool:
        problem = valid_queue_name(name, [s.name for s in self.specs])
        if problem:
            QMessageBox.warning(self, "New queue", problem)
            return False
        self._store_row()
        self.specs.append(QueueSpec(name=name.strip()))
        self._fill_list()
        self._row = -1
        self.list.setCurrentRow(len(self.specs) - 1)
        return True

    def _delete_queue(self) -> None:
        row = self.list.currentRow()
        if row <= 0:
            return
        del self.specs[row]
        self._row = -1
        self._fill_list()
        self.list.setCurrentRow(row - 1)

    # ----------------------------------------------------------------- form
    def _sync_enabled(self, on: bool) -> None:
        for w in (self.start, self.stop, *self.days):
            w.setEnabled(on)

    def _store_row(self) -> None:
        if not 0 <= self._row < len(self.specs):
            return
        spec = self.specs[self._row]
        spec.schedule_enabled = self.enabled.isChecked()
        spec.schedule_start = self.start.time().toString("HH:mm")
        spec.schedule_stop = self.stop.time().toString("HH:mm")
        spec.schedule_days = [i for i, cb in enumerate(self.days) if cb.isChecked()]
        spec.concurrent = self.concurrent.value()
        spec.sync_hours = self.sync_hours.value() if self._row > 0 else 0

    def _show_row(self, row: int) -> None:
        self._store_row()
        self._row = row
        if not 0 <= row < len(self.specs):
            return
        spec = self.specs[row]
        self.title.setText(queue_label(spec.name))
        self.enabled.setChecked(spec.schedule_enabled)
        self.start.setTime(_qtime(spec.schedule_start, "23:00"))
        self.stop.setTime(_qtime(spec.schedule_stop, "07:00"))
        for i, cb in enumerate(self.days):
            cb.setChecked(i in spec.schedule_days)
        self.concurrent.setValue(spec.concurrent)
        self.sync_hours.setValue(spec.sync_hours)
        for w in (self.sync_hours, self.sync_label):
            w.setVisible(row > 0)  # the main queue holds everything; synchronising is for a queue of its own
        self._sync_enabled(spec.schedule_enabled)
        self.delete_btn.setEnabled(row > 0)
        self.delete_btn.setToolTip("" if row > 0 else "The main queue cannot be deleted")

    def result_settings(self) -> Settings:
        self._store_row()
        main = self.specs[0]
        return replace(
            self._original,
            schedule_enabled=main.schedule_enabled,
            schedule_start=main.schedule_start,
            schedule_stop=main.schedule_stop,
            schedule_days=list(main.schedule_days),
            max_concurrent_downloads=main.concurrent,
            queues=[asdict(s) for s in self.specs[1:]],
        )
