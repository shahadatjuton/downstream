"""The 'Download complete' popup shown when a file finishes (like IDM's)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..engine import DownloadTask, Settings
from .icons import CATEGORY_ICONS, file_type_icon, icon
from .theme import Theme
from .util import fmt_bytes


class DownloadCompleteDialog(QDialog):
    def __init__(
        self,
        task: DownloadTask,
        theme: Theme,
        settings: Settings,
        *,
        on_open: Callable[[DownloadTask], None],
        on_open_folder: Callable[[DownloadTask], None],
        on_dont_show: Callable[[], None],
        on_open_with: Callable[[DownloadTask], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.task = task
        self._on_dont_show = on_dont_show
        self.setWindowTitle("Download complete")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setModal(False)
        self.setMinimumWidth(540)

        if task.kind == "media":
            icon_name = "video"
        else:
            icon_name = CATEGORY_ICONS.get(settings.category_for(task.filename) or "", "file")
        pic = QLabel()
        native = file_type_icon(task.filename) if task.kind in ("file", "mega") else None
        pic.setPixmap((native or icon(icon_name, theme.success, 44)).pixmap(44, 44))
        pic.setFixedSize(44, 44)

        title = QLabel(task.filename)
        title.setObjectName("title")
        title.setWordWrap(True)
        title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        sub = QLabel("  ·  ".join(x for x in (fmt_bytes(task.size) if task.size else "", task.title) if x))
        sub.setObjectName("muted")
        sub.setWordWrap(True)
        done = QLabel("Download complete")
        done.setObjectName("ok")

        texts = QVBoxLayout()
        texts.setSpacing(3)
        texts.addWidget(done)
        texts.addWidget(title)
        texts.addWidget(sub)

        def field(text: str) -> QLineEdit:
            e = QLineEdit(text)
            e.setReadOnly(True)
            e.setCursorPosition(0)
            return e

        fields = QFormLayout()
        fields.setVerticalSpacing(8)
        fields.addRow("Address", field(task.origin or task.url))
        fields.addRow("Saved as", field(str(task.final_path)))
        top = QHBoxLayout()
        top.setSpacing(14)
        top.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        top.addLayout(texts, 1)

        self.dont_show = QCheckBox("Don't show this dialog again")
        open_btn = QPushButton("Open")
        open_btn.setObjectName("primary")
        open_btn.setDefault(True)
        open_btn.clicked.connect(lambda: (on_open(task), self.close()))
        folder_btn = QPushButton("Open folder")
        folder_btn.setAutoDefault(False)
        folder_btn.clicked.connect(lambda: (on_open_folder(task), self.close()))
        with_btn = QPushButton("Open with…")
        with_btn.setAutoDefault(False)
        with_btn.setVisible(on_open_with is not None and task.kind != "torrent")
        if on_open_with is not None:
            with_btn.clicked.connect(lambda: (on_open_with(task), self.close()))
        close_btn = QPushButton("Close")
        close_btn.setAutoDefault(False)
        close_btn.clicked.connect(self.close)
        buttons = QHBoxLayout()
        buttons.addWidget(self.dont_show)
        buttons.addStretch(1)
        buttons.addWidget(open_btn)
        buttons.addWidget(with_btn)
        buttons.addWidget(folder_btn)
        buttons.addWidget(close_btn)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(16)
        root.addLayout(top)
        root.addLayout(fields)
        root.addLayout(buttons)
        open_btn.setFocus()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.dont_show.isChecked():
            self._on_dont_show()
        super().closeEvent(event)
