"""'File properties' for one download (IDM: right-click › Properties).

Shows where the file came from and where it went, and lets the user edit the two things that can
change after a download was added: its description and, while it is unfinished, its address
("refresh download address" for links that expire).
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..engine import DownloadManager, DownloadTask, Status
from .icons import file_type_icon, icon
from .models import icon_name_for, status_text
from .theme import Theme
from .util import fmt_bytes, fmt_time, friendly_error

KIND_LABEL = {"file": "File download", "media": "Video / audio (yt-dlp)", "torrent": "Torrent", "mega": "MEGA file"}


def can_refresh_address(task: DownloadTask) -> bool:
    """Only plain HTTP downloads that are not finished and not running have an address worth replacing."""
    return task.kind == "file" and task.status in (Status.PAUSED, Status.ERROR, Status.QUEUED)


class PropertiesDialog(QDialog):
    def __init__(
        self,
        task: DownloadTask,
        manager: DownloadManager,
        theme: Theme,
        *,
        on_open: Callable[[DownloadTask], None] | None = None,
        on_open_folder: Callable[[DownloadTask], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.task = task
        self.manager = manager
        self.setWindowTitle("File properties")
        self.setMinimumWidth(600)

        pic = QLabel()
        native = file_type_icon(task.filename) if task.kind in ("file", "mega") else None
        pm = (native or icon(icon_name_for(task, manager.settings), theme.accent, 40)).pixmap(40, 40)
        pic.setPixmap(pm)
        pic.setFixedSize(44, 44)
        name = QLabel(task.filename)
        name.setObjectName("title")
        name.setWordWrap(True)
        name.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        head.addWidget(name, 1)

        def ro(text: str) -> QLineEdit:
            e = QLineEdit(text)
            e.setReadOnly(True)
            e.setCursorPosition(0)
            return e

        size = fmt_bytes(task.size) if task.size else "Unknown"
        if task.status != Status.COMPLETED and task.size:
            size += f"  ({fmt_bytes(task.downloaded)} downloaded)"
        self.address = QLineEdit(task.origin or task.url)
        self.address.setCursorPosition(0)
        self._address_editable = can_refresh_address(task)
        self.address.setReadOnly(not self._address_editable)
        if self._address_editable:
            self.address.setToolTip(
                "Paste a fresh link here if the old one expired. What is already downloaded is kept."
            )
        self.description = QLineEdit(task.description)
        self.description.setPlaceholderText(task.title or "Your own note about this download")

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setVerticalSpacing(9)
        form.addRow("Type", QLabel(KIND_LABEL.get(task.kind, task.kind)))
        form.addRow("Status", QLabel(status_text(task)))
        form.addRow("Size", QLabel(size))
        form.addRow("Save to", ro(str(task.final_path)))
        form.addRow("Address", self.address)
        if task.referrer:
            form.addRow("Referer", ro(task.referrer))
        form.addRow("Description", self.description)
        if task.status != Status.COMPLETED:
            form.addRow("Queue", QLabel(manager.settings.queue_of(task.queue) or "Main download queue"))
        form.addRow("Added", QLabel(fmt_time(task.created_at)))
        if task.completed_at:
            form.addRow("Completed", QLabel(fmt_time(task.completed_at)))
        if task.checksum:
            verdict = {"ok": "verified", "mismatch": "does not match"}.get(task.checksum_result, "not checked yet")
            form.addRow("Checksum", ro(f"{task.checksum}  ({verdict})"))
        if task.error:
            err = QLabel(f"{friendly_error(task.error)}\n\n{task.error}")
            err.setObjectName("error")
            err.setWordWrap(True)
            err.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow("Last error", err)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("primary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        if on_open is not None and task.status == Status.COMPLETED:
            open_btn = QPushButton("Open")
            open_btn.setAutoDefault(False)
            open_btn.clicked.connect(lambda: on_open(task))
            buttons.addButton(open_btn, QDialogButtonBox.ButtonRole.ActionRole)
        if on_open_folder is not None:
            folder_btn = QPushButton("Open folder")
            folder_btn.setAutoDefault(False)
            folder_btn.clicked.connect(lambda: on_open_folder(task))
            buttons.addButton(folder_btn, QDialogButtonBox.ButtonRole.ActionRole)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(14)
        root.addLayout(head)
        root.addLayout(form)
        root.addWidget(buttons)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setFocus()

    def accept(self) -> None:
        task = self.task
        new_url = self.address.text().strip()
        if self._address_editable and new_url and new_url != (task.origin or task.url):
            if not new_url.lower().startswith(("http://", "https://", "ftp://")):
                QMessageBox.warning(self, "File properties", "The address must be an http:// or https:// link.")
                return
            self.manager.set_task_url(task.id, new_url)
        if self.description.text().strip() != task.description:
            self.manager.set_task_description(task.id, self.description.text())
        super().accept()


class RefreshAddressDialog(QDialog):
    """'Refresh download address': paste a fresh link, or let the browser hand it over. After
    exec(), `from_browser` says the user chose to catch the next browser download instead."""

    def __init__(self, task: DownloadTask, suggestion: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.task = task
        self.from_browser = False
        self.setWindowTitle("Refresh download address")
        self.setMinimumWidth(620)
        page = task.referrer or task.headers.get("Referer", "")
        text = QLabel(
            f"<b>{task.filename}</b> needs a new link (the old one expired or was refused). "
            "What is already downloaded is kept.<br><br>"
            "<b>Easiest:</b> press <i>Catch it from the browser</i>"
            + (", the download page opens, " if page else " and open the download page yourself, ")
            + "then start the download there as usual. IDM Clone takes the new link and continues this download "
            "instead of starting another one.<br><br><b>Or</b> paste the new address here:"
        )
        text.setWordWrap(True)
        self.address = QLineEdit(suggestion or task.url)
        self.address.setCursorPosition(0)
        self.address.selectAll()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Use this address")
        self.browser_btn = QPushButton("Catch it from the browser")
        self.browser_btn.setObjectName("primary")
        self.browser_btn.setAutoDefault(False)
        self.browser_btn.clicked.connect(self._use_browser)
        buttons.addButton(self.browser_btn, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)
        root.addWidget(text)
        root.addWidget(self.address)
        root.addWidget(buttons)

    def _use_browser(self) -> None:
        self.from_browser = True
        self.accept()

    def url(self) -> str:
        return self.address.text().strip()
