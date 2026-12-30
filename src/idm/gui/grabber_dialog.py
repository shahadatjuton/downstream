"""Site grabber (IDM: Tasks › Run site grabber): read a web page, list every file, image and
media source it links to, and download the ones that are ticked."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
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

from ..engine import DownloadManager, Settings
from ..engine.grabber import GrabbedLink
from .add_dialog import _FutureBridge
from .theme import Theme

FILES, PAGES, EVERYTHING = "Files (no web pages)", "Web pages", "Everything"
TAG_CATEGORY = {"img": "Images", "video": "Video", "audio": "Music"}
LinkRole = Qt.ItemDataRole.UserRole


def link_type(link: GrabbedLink, settings: Settings) -> str:
    """The category a link falls into: one of the user's categories, 'Web page' or 'Other'."""
    category = settings.category_for(link.name) if link.name else None
    if category:
        return category
    if link.tag in TAG_CATEGORY:
        return TAG_CATEGORY[link.tag]
    return "Web page" if link.is_page else "Other"


class SiteGrabberDialog(QDialog):
    def __init__(
        self,
        manager: DownloadManager,
        theme: Theme,
        url: str = "",
        parent: QWidget | None = None,
        links: list[GrabbedLink] | None = None,
    ) -> None:
        """With `links` the list is shown as given (collected by the browser extension, which
        sees pages the way the logged-in user does) instead of fetching `url`."""
        super().__init__(parent)
        self.manager = manager
        self.theme = theme
        self.links: list[GrabbedLink] = []
        self._seq = 0
        self._bridge = _FutureBridge(self)
        self._bridge.finished.connect(self._on_links)
        self.setWindowTitle("Site grabber")
        self.resize(900, 600)

        self.url_edit = QLineEdit(url)
        self.url_edit.setPlaceholderText("Address of the page to look through, e.g. https://example.com/gallery")
        self.url_edit.setClearButtonEnabled(True)
        self.url_edit.returnPressed.connect(self.fetch)
        self.deep = QCheckBox("Also read the pages it links to on the same site")
        self.deep.setToolTip("One level deep, at most 25 pages. Slower, finds more.")
        self.fetch_btn = QPushButton("Explore")
        self.fetch_btn.setObjectName("primary")
        self.fetch_btn.setAutoDefault(False)
        self.fetch_btn.clicked.connect(self.fetch)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(self.url_edit, 1)
        top.addWidget(self.fetch_btn)

        # Saved projects: a page you grab from again and again, with its filter.
        self.projects = QComboBox()
        self.projects.setMinimumWidth(220)
        self.projects.setAccessibleName("Saved projects")
        self.projects.activated.connect(self._load_project)
        save_project = QPushButton("Save as project…")
        save_project.setAutoDefault(False)
        save_project.clicked.connect(self._ask_save_project)
        self.delete_project_btn = QPushButton("Delete project")
        self.delete_project_btn.setAutoDefault(False)
        self.delete_project_btn.clicked.connect(self.delete_project)
        self.project_row = QHBoxLayout()
        self.project_row.setSpacing(6)
        self.project_row.addWidget(QLabel("Project"))
        self.project_row.addWidget(self.projects)
        self.project_row.addWidget(save_project)
        self.project_row.addWidget(self.delete_project_btn)
        self.project_row.addStretch(1)

        self.kind = QComboBox()
        self.kind.setMinimumWidth(190)
        self.kind.setAccessibleName("Show")
        for name in (FILES, *manager.settings.categories.keys(), "Other", PAGES, EVERYTHING):
            self.kind.addItem(name, name)  # the data stays English when the text is translated
        self.kind.currentIndexChanged.connect(self._apply_filter)
        self.needle = QLineEdit()
        self.needle.setPlaceholderText("Filter by name or address…  (several words: all must match)")
        self.needle.setClearButtonEnabled(True)
        self.needle.textChanged.connect(self._apply_filter)
        filters = QHBoxLayout()
        filters.setSpacing(6)
        filters.addWidget(QLabel("Show"))
        filters.addWidget(self.kind)
        filters.addWidget(self.needle, 1)

        self.tree = QTreeWidget()
        self.tree.setObjectName("connections")
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setHeaderLabels(["File name", "Type", "Found as", "Address"])
        self.tree.setSortingEnabled(True)
        header = self.tree.header()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        self.tree.setColumnWidth(0, 260)
        self.tree.setColumnWidth(1, 110)
        self.tree.setColumnWidth(2, 180)
        self.tree.itemChanged.connect(lambda *_: self._update_count())

        self.status = QLabel("Enter the address of a page and press Explore.")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        check_all = QPushButton("Tick all shown")
        check_all.setAutoDefault(False)
        check_all.clicked.connect(lambda: self._set_shown(Qt.CheckState.Checked))
        check_none = QPushButton("Untick all")
        check_none.setAutoDefault(False)
        check_none.clicked.connect(lambda: self._set_shown(Qt.CheckState.Unchecked, everything=True))
        self.download_btn = QPushButton("Download ticked")
        self.download_btn.setObjectName("primary")
        self.download_btn.setAutoDefault(False)
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self.accept)
        close = QPushButton("Close")
        close.setAutoDefault(False)
        close.clicked.connect(self.reject)
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        bottom.addWidget(check_all)
        bottom.addWidget(check_none)
        bottom.addStretch(1)
        bottom.addWidget(self.download_btn)
        bottom.addWidget(close)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)
        root.addLayout(top)
        root.addLayout(self.project_row)
        root.addWidget(self.deep)
        root.addLayout(filters)
        root.addWidget(self.tree, 1)
        root.addWidget(self.status)
        root.addLayout(bottom)
        self._fill_projects()
        if links is not None:
            self._seq = 1
            self.set_links(links)
        elif url:
            self.fetch()
        else:
            self.url_edit.setFocus()

    # ------------------------------------------------------------- projects
    def _fill_projects(self, select: str = "") -> None:
        self.projects.blockSignals(True)
        self.projects.clear()
        self.projects.addItem("Saved projects", None)
        for project in self.manager.settings.grabber_projects:
            self.projects.addItem(str(project.get("name", "")), project)
        self.projects.setCurrentIndex(max(0, self.projects.findText(select)) if select else 0)
        self.projects.blockSignals(False)
        self.delete_project_btn.setEnabled(self.projects.currentIndex() > 0)

    def _load_project(self, index: int) -> None:
        project = self.projects.itemData(index)
        self.delete_project_btn.setEnabled(bool(project))
        if not project:
            return
        self.url_edit.setText(str(project.get("url", "")))
        self.deep.setChecked(bool(project.get("deep")))
        self.kind.setCurrentIndex(max(0, self.kind.findData(project.get("kind") or FILES)))
        self.needle.setText(str(project.get("filter", "")))
        self.fetch()

    def _ask_save_project(self) -> None:
        from urllib.parse import urlparse

        from PySide6.QtWidgets import QInputDialog

        suggestion = self.projects.currentText() if self.projects.currentIndex() > 0 else ""
        suggestion = suggestion or (urlparse(self.url_edit.text().strip()).hostname or "")
        name, ok = QInputDialog.getText(self, "Save project", "Name of the project:", text=suggestion)
        if ok:
            self.save_project(name)

    def save_project(self, name: str) -> bool:
        """Remember the page, the options and the filter under `name` (replacing a project of that name)."""
        from dataclasses import replace

        name = name.strip()
        url = self.url_edit.text().strip()
        if not name or not url.lower().startswith(("http://", "https://")):
            self.status.setText("A project needs a name and the address of a page.")
            return False
        project = {
            "name": name,
            "url": url,
            "deep": self.deep.isChecked(),
            "kind": self.kind.currentData() or FILES,
            "filter": self.needle.text().strip(),
        }
        settings = self.manager.settings
        others = [p for p in settings.grabber_projects if str(p.get("name", "")).lower() != name.lower()]
        self.manager.update_settings(replace(settings, grabber_projects=[*others, project])).result(5)
        self._fill_projects(select=name)
        return True

    def delete_project(self) -> None:
        from dataclasses import replace

        name = self.projects.currentText() if self.projects.currentIndex() > 0 else ""
        if not name:
            return
        settings = self.manager.settings
        rest = [p for p in settings.grabber_projects if str(p.get("name", "")) != name]
        self.manager.update_settings(replace(settings, grabber_projects=rest)).result(5)
        self._fill_projects()

    # ------------------------------------------------------------- fetching
    def fetch(self) -> None:
        url = self.url_edit.text().strip()
        if not url.lower().startswith(("http://", "https://")):
            self.status.setText("That is not a web address: it has to start with http:// or https://")
            return
        self._seq += 1
        self.fetch_btn.setEnabled(False)
        self.status.setText(
            "Reading the page…" + ("  and the pages it links to; this takes a while." if self.deep.isChecked() else "")
        )
        self._bridge.attach(self._seq, self.manager.grab_links(url, deep=self.deep.isChecked()))

    def _on_links(self, seq: int, links: list[GrabbedLink] | None, error: str | None) -> None:
        if seq != self._seq:
            return
        self.fetch_btn.setEnabled(True)
        if error or links is None:
            self.status.setText(f"Could not read that page: {error or 'unknown error'}")
            return
        self.set_links(links)

    def set_links(self, links: list[GrabbedLink]) -> None:
        self.links = links
        settings = self.manager.settings
        self.tree.blockSignals(True)
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        for link in links:
            item = QTreeWidgetItem([link.name or "(page)", link_type(link, settings), link.text, link.url])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked)
            item.setData(0, LinkRole, link)
            item.setToolTip(3, link.url)
            self.tree.addTopLevelItem(item)
        self.tree.setSortingEnabled(True)
        self.tree.blockSignals(False)
        self._apply_filter()

    # -------------------------------------------------------------- filter
    def _items(self) -> list[QTreeWidgetItem]:
        items = (self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount()))
        return [it for it in items if it is not None]

    def _matches(self, item: QTreeWidgetItem) -> bool:
        link: GrabbedLink = item.data(0, LinkRole)
        kind = self.kind.currentData() or self.kind.currentText()
        category = item.text(1)
        if kind == FILES and category == "Web page":
            return False
        if kind == PAGES and category != "Web page":
            return False
        if kind not in (FILES, PAGES, EVERYTHING) and category != kind:
            return False
        hay = f"{link.url} {link.text}".lower()
        return all(word in hay for word in self.needle.text().lower().split())

    def _apply_filter(self, *_args: object) -> None:
        for item in self._items():
            item.setHidden(not self._matches(item))
        self._update_count()

    def _set_shown(self, state: Qt.CheckState, everything: bool = False) -> None:
        self.tree.blockSignals(True)
        for item in self._items():
            if everything or not item.isHidden():
                item.setCheckState(0, state)
        self.tree.blockSignals(False)
        self._update_count()

    def _update_count(self) -> None:
        items = self._items()
        shown = sum(1 for it in items if not it.isHidden())
        ticked = len(self.urls())
        if items:
            self.status.setText(f"{len(items)} links found  ·  {shown} shown  ·  {ticked} ticked")
        elif self.links == [] and self._seq:
            self.status.setText("No links were found on that page.")
        self.download_btn.setEnabled(ticked > 0)
        self.download_btn.setText(f"Download ticked ({ticked})" if ticked else "Download ticked")

    def urls(self) -> list[str]:
        return [it.text(3) for it in self._items() if it.checkState(0) == Qt.CheckState.Checked]
