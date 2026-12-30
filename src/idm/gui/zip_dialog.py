"""ZIP preview (IDM: 'zip preview'): what is inside a zip on the server, before downloading it,
and the option to fetch only some of its files."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..engine import DownloadManager
from ..engine.zipview import ZipEntry
from .add_dialog import _FutureBridge
from .util import fmt_bytes

EntryRole = Qt.ItemDataRole.UserRole


def summary(entries: list[ZipEntry]) -> str:
    files = [e for e in entries if not e.is_dir]
    text = f"{len(files)} file{'s' if len(files) != 1 else ''}, {fmt_bytes(sum(e.size for e in files))} unpacked"
    if any(e.encrypted for e in files):
        text += "  ·  password protected"
    return text


class ZipPreviewDialog(QDialog):
    def __init__(
        self,
        manager: DownloadManager,
        url: str,
        size: int,
        name: str = "",
        headers: dict[str, str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self.url = url
        self.headers = dict(headers or {})
        self.archive_name = name or "archive.zip"
        self.entries: list[ZipEntry] = []
        self.saved: list[str] = []
        self.setWindowTitle(f"Contents of {name}" if name else "ZIP preview")
        self.resize(680, 500)
        self.status = QLabel("Reading the list of files from the server…")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        self.tree = QTreeWidget()
        self.tree.setObjectName("connections")
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setHeaderLabels(["Name", "Size", "Packed"])
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setStretchLastSection(False)
        self.tree.setColumnWidth(1, 100)
        self.tree.setColumnWidth(2, 100)
        self.tree.itemChanged.connect(lambda *_: self._update_button())

        self.fetch_btn = QPushButton("Download ticked files only")
        self.fetch_btn.setObjectName("primary")
        self.fetch_btn.setAutoDefault(False)
        self.fetch_btn.setEnabled(False)
        self.fetch_btn.setToolTip("Fetches just these files out of the archive; the rest is never downloaded")
        self.fetch_btn.clicked.connect(self.fetch_ticked)
        close = QPushButton("Close")
        close.setAutoDefault(False)
        close.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.fetch_btn)
        buttons.addWidget(close)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)
        root.addWidget(self.status)
        root.addWidget(self.tree, 1)
        root.addLayout(buttons)
        self._bridge = _FutureBridge(self)
        self._bridge.finished.connect(self._on_done)
        self._fetch_bridge = _FutureBridge(self)
        self._fetch_bridge.finished.connect(self._on_fetched)
        self._bridge.attach(1, manager.zip_contents(url, size, headers))

    def _on_done(self, _seq: int, entries: list[ZipEntry] | None, error: str | None) -> None:
        if error or entries is None:
            self.status.setText(f"Could not read the contents: {(error or 'unknown error').split(': ', 1)[-1]}")
            return
        self.set_entries(entries)

    def set_entries(self, entries: list[ZipEntry]) -> None:
        self.entries = entries
        self.tree.blockSignals(True)
        self.tree.clear()
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        for e in entries:
            if e.is_dir:
                continue
            item = QTreeWidgetItem([e.name, fmt_bytes(e.size), fmt_bytes(e.compressed)])
            item.setTextAlignment(1, right)
            item.setTextAlignment(2, right)
            item.setToolTip(0, e.name)
            item.setData(0, EntryRole, e)
            if not e.encrypted and e.method in (0, 8):
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(0, Qt.CheckState.Unchecked)
            self.tree.addTopLevelItem(item)
        self.tree.blockSignals(False)
        self.status.setText(summary(entries) if entries else "The archive is empty.")
        self._update_button()

    # ------------------------------------------------------- single files
    def ticked(self) -> list[ZipEntry]:
        items = (self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount()))
        return [it.data(0, EntryRole) for it in items if it is not None and it.checkState(0) == Qt.CheckState.Checked]

    def _update_button(self) -> None:
        picked = self.ticked()
        self.fetch_btn.setEnabled(bool(picked))
        if picked:
            self.fetch_btn.setText(f"Download {len(picked)} ticked file{'s' if len(picked) != 1 else ''} only")
        else:
            self.fetch_btn.setText("Download ticked files only")

    def target_dir(self) -> Path:
        """<download folder for archives>/<archive name without .zip>."""
        base = Path(self.manager.settings.resolve_dest_dir(self.archive_name))
        return base / (Path(self.archive_name).stem or "archive")

    def fetch_ticked(self) -> None:
        picked = self.ticked()
        if not picked:
            return
        self.fetch_btn.setEnabled(False)
        total = sum(e.compressed for e in picked)
        self.status.setText(f"Downloading {len(picked)} file(s), {fmt_bytes(total)}…")
        fut = self.manager.download_zip_entries(self.url, picked, str(self.target_dir()), self.headers or None)
        self._fetch_bridge.attach(1, fut)

    def _on_fetched(self, _seq: int, paths: list[str] | None, error: str | None) -> None:
        if error or paths is None:
            self.status.setText(f"Could not download: {(error or 'unknown error').split(': ', 1)[-1]}")
        else:
            self.saved = paths
            self.status.setText(f"{len(paths)} file(s) saved to {self.target_dir()}")
        self._update_button()
