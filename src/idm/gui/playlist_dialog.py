"""Download a whole playlist, channel or album: tick the videos, pick one quality for all."""

from __future__ import annotations

import concurrent.futures

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..engine import DownloadManager
from ..engine.media import PLAYLIST_QUALITIES, PlaylistEntry, PlaylistInfo
from .theme import Theme
from .util import fmt_eta

EntryRole = Qt.ItemDataRole.UserRole


class PlaylistDialog(QDialog):
    def __init__(
        self,
        manager: DownloadManager,
        theme: Theme,
        playlist: PlaylistInfo,
        parent: QWidget | None = None,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self.playlist = playlist
        self.headers = dict(headers or {})
        self.start_now = True
        settings = manager.settings
        self.setWindowTitle("Download playlist")
        self.resize(760, 600)

        title = QLabel(playlist.title)
        title.setObjectName("title")
        title.setWordWrap(True)
        self.summary = QLabel()
        self.summary.setObjectName("muted")

        self.tree = QTreeWidget()
        self.tree.setObjectName("connections")
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setHeaderLabels(["#", "Title", "Length"])
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setStretchLastSection(False)
        self.tree.setColumnWidth(0, 78)
        self.tree.setColumnWidth(2, 90)
        for entry in playlist.entries:
            item = QTreeWidgetItem([str(entry.index), entry.title, fmt_eta(entry.duration) if entry.duration else ""])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked)
            item.setData(0, EntryRole, entry)
            item.setToolTip(1, entry.url)
            self.tree.addTopLevelItem(item)
        self.tree.itemChanged.connect(lambda *_: self._update())

        all_btn = QPushButton("Tick all")
        all_btn.setAutoDefault(False)
        all_btn.clicked.connect(lambda: self._set_all(Qt.CheckState.Checked))
        none_btn = QPushButton("Untick all")
        none_btn.setAutoDefault(False)
        none_btn.clicked.connect(lambda: self._set_all(Qt.CheckState.Unchecked))
        sel_btn = QPushButton("Tick only the selected rows")
        sel_btn.setAutoDefault(False)
        sel_btn.setToolTip("Select rows with Shift or Ctrl, then press this")
        sel_btn.clicked.connect(self._tick_selected)
        picks = QHBoxLayout()
        picks.setSpacing(6)
        picks.addWidget(all_btn)
        picks.addWidget(none_btn)
        picks.addWidget(sel_btn)
        picks.addStretch(1)
        picks.addWidget(self.summary)

        self.quality = QComboBox()
        self.quality.setMinimumWidth(190)
        self.quality.setAccessibleName("Quality")
        for label, value in PLAYLIST_QUALITIES:
            if value == "mp3" and not manager.ffmpeg:
                continue  # converting needs ffmpeg
            self.quality.addItem(label, value)
        wanted = str(settings.preferred_height) if settings.preferred_height else "best"
        self.quality.setCurrentIndex(max(0, self.quality.findData(wanted)))
        self.quality_note = QLabel()
        self.quality_note.setObjectName("muted")
        self.quality.currentIndexChanged.connect(lambda *_: self._update())
        quality_row = QHBoxLayout()
        quality_row.addWidget(QLabel("Quality for every video"))
        quality_row.addWidget(self.quality)
        quality_row.addWidget(self.quality_note, 1)

        self.folder_edit = QLineEdit(settings.resolve_dest_dir("x.mp4"))
        browse = QPushButton("Browse…")
        browse.setAutoDefault(False)
        browse.clicked.connect(self._browse)
        folder_row = QHBoxLayout()
        folder_row.setSpacing(6)
        folder_row.addWidget(QLabel("Save in"))
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(browse)

        self.subfolder = QCheckBox("Put them in a folder named after the playlist")
        self.subfolder.setChecked(True)
        self.numbering = QCheckBox("Number the files in playlist order (01 - Title.mp4)")
        self.numbering.setChecked(True)
        self.subs = QCheckBox("Download subtitles")
        self.subs_langs = QLineEdit(settings.subtitle_langs)
        self.subs_langs.setFixedWidth(120)
        self.subs_langs.setToolTip("Language codes separated by commas (en, de, es) or 'all'")
        self.subs_langs.setAccessibleName("Subtitle languages")
        self.subs_langs.setEnabled(False)
        self.subs.toggled.connect(self.subs_langs.setEnabled)
        subs_row = QHBoxLayout()
        subs_row.addWidget(self.subs)
        subs_row.addWidget(self.subs_langs)
        subs_row.addStretch(1)

        buttons = QDialogButtonBox()
        self.later_btn = buttons.addButton("Download later", QDialogButtonBox.ButtonRole.ActionRole)
        self.start_btn = buttons.addButton("Start download", QDialogButtonBox.ButtonRole.AcceptRole)
        self.start_btn.setObjectName("primary")
        self.start_btn.setDefault(True)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.later_btn.clicked.connect(self._later)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)
        root.addWidget(title)
        root.addWidget(self.tree, 1)
        root.addLayout(picks)
        root.addLayout(quality_row)
        root.addLayout(folder_row)
        root.addWidget(self.subfolder)
        root.addWidget(self.numbering)
        root.addLayout(subs_row)
        root.addWidget(buttons)
        self._update()

    # --------------------------------------------------------------- picks
    def _items(self) -> list[QTreeWidgetItem]:
        items = (self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount()))
        return [it for it in items if it is not None]

    def _set_all(self, state: Qt.CheckState) -> None:
        self.tree.blockSignals(True)
        for item in self._items():
            item.setCheckState(0, state)
        self.tree.blockSignals(False)
        self._update()

    def _tick_selected(self) -> None:
        chosen = set(map(id, self.tree.selectedItems()))
        if not chosen:
            return
        self.tree.blockSignals(True)
        for item in self._items():
            item.setCheckState(0, Qt.CheckState.Checked if id(item) in chosen else Qt.CheckState.Unchecked)
        self.tree.blockSignals(False)
        self._update()

    def entries(self) -> list[PlaylistEntry]:
        return [it.data(0, EntryRole) for it in self._items() if it.checkState(0) == Qt.CheckState.Checked]

    def _update(self) -> None:
        picked = self.entries()
        total = sum(e.duration or 0 for e in picked)
        text = f"{len(picked)} of {len(self.playlist.entries)} videos"
        if total:
            text += f"  ·  {fmt_eta(total)} in all"
        self.summary.setText(text)
        for b in (self.start_btn, self.later_btn):
            b.setEnabled(bool(picked))
        value = self.quality.currentData()
        if value in ("audio", "mp3"):
            note = ""
        elif self.manager.ffmpeg:
            note = "Videos that do not have this quality use their best one below it."
        else:
            note = "Without ffmpeg only combined files are available, usually up to 360p or 720p."
        self.quality_note.setText(note)

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose folder", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(folder)

    def _later(self) -> None:
        self.start_now = False
        self.accept()

    # -------------------------------------------------------------- result
    def subtitles(self) -> str:
        return self.subs_langs.text().strip() if self.subs.isChecked() else ""

    def submit(self) -> concurrent.futures.Future:
        """Queue the ticked videos. Returns Future[list[DownloadTask]]."""
        from dataclasses import replace

        mgr = self.manager
        quality = self.quality.currentData() or "best"
        changes: dict = {}
        if quality.isdigit():
            changes["preferred_height"] = int(quality)
        if self.subtitles():
            changes["subtitle_langs"] = self.subtitles()
        if changes:
            mgr.update_settings(replace(mgr.settings, **changes))
        return mgr.add_playlist(
            self.playlist,
            self.entries(),
            quality,
            dest_dir=self.folder_edit.text().strip() or None,
            subfolder=self.subfolder.isChecked(),
            numbering=self.numbering.isChecked(),
            subtitles=self.subtitles(),
            headers=self.headers,
            start=self.start_now,
        )
