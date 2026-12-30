"""Main window, laid out like IDM: Tasks / File / Downloads / View / Help menus, a toolbar of
Add URL · Resume · Stop · Stop All · Delete · Delete Completed · Options · Scheduler · Start/Stop
Queue, a category tree on the left and the download list on the right. Each download has its own
progress window; the optional details pane, tray, clipboard watcher, drag-and-drop and 'when
done' actions sit around that."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import webbrowser
from dataclasses import replace
from functools import partial
from pathlib import Path

from PySide6.QtCore import QEvent, QModelIndex, QObject, QPoint, QRectF, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QSystemTrayIcon,
    QTableView,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..engine import DownloadManager, DownloadTask, Status
from ..engine.extract import can_extract
from .add_dialog import AddDownloadDialog
from .batch_dialog import BatchDownloadDialog
from .complete_dialog import DownloadCompleteDialog
from .details import DetailsPane
from .dialogs import ISSUES_URL, REPO_URL, AboutDialog, BrowserSetupDialog, UpdateChecker, installer_command
from .drop_target import DropTarget
from .grabber_dialog import SiteGrabberDialog
from .i18n import tr
from .icons import CATEGORY_ICONS, badge_icon, icon
from .models import (
    COL_ADDED,
    COL_DESC,
    COL_ETA,
    COL_NAME,
    COL_PROGRESS,
    COL_SIZE,
    COL_SPEED,
    COL_STATUS,
    COLUMNS,
    ROW_HEIGHT,
    CellDelegate,
    ProgressDelegate,
    TaskFilter,
    TaskProxyModel,
    TaskRole,
    TaskTableModel,
)
from .playlist_dialog import PlaylistDialog
from .progress_dialog import DownloadProgressDialog
from .properties_dialog import PropertiesDialog, RefreshAddressDialog, can_refresh_address
from .queues_dialog import QueuesDialog, queue_label, valid_queue_name
from .settings_dialog import SettingsDialog
from .theme import Theme, apply_theme
from .util import (
    fmt_speed,
    friendly_error,
    is_torrent_path,
    link_kind,
    looks_like_ef2,
    looks_like_url,
    parse_ef2,
    source_label,
    to_ef2,
)
from .winchrome import TBPF_ERROR, TBPF_NORMAL, TBPF_PAUSED, TaskbarProgress

DOWNLOADABLE_HINT_EXTS = {
    "zip",
    "rar",
    "7z",
    "tar",
    "gz",
    "bz2",
    "xz",
    "iso",
    "exe",
    "msi",
    "apk",
    "dmg",
    "deb",
    "rpm",
    "mp4",
    "mkv",
    "avi",
    "mov",
    "webm",
    "mp3",
    "flac",
    "wav",
    "pdf",
    "epub",
    "jpg",
    "png",
    "gif",
    "torrent",
    "3gp",
    "m4a",
    "aac",
    "ogg",
}

SIDEBAR_ICONS = {TaskFilter.ALL: "folder", TaskFilter.ACTIVE: "clock", TaskFilter.DONE: "check", **CATEGORY_ICONS}
# Default widths; "File name" stretches to take whatever is left (at least NAME_MIN_WIDTH).
COLUMN_WIDTHS = {
    COL_SIZE: 78,
    COL_STATUS: 112,
    COL_PROGRESS: 132,
    COL_ETA: 76,
    COL_SPEED: 96,
    COL_ADDED: 122,
    COL_DESC: 140,
}
NAME_MIN_WIDTH = 200
IconRole = Qt.ItemDataRole.UserRole
CountRole = Qt.ItemDataRole.UserRole + 1
FilterRole = Qt.ItemDataRole.UserRole + 2

# Toolbar tile colours (the same in the light and the dark theme, like IDM's own coloured buttons).
BLUE, GREEN, AMBER, RED = "#2f80ed", "#27a35a", "#e08e0b", "#dc4c4c"
TEAL, SLATE, PURPLE, PINK = "#159a8c", "#5f6f86", "#7b61c9", "#c9549a"
MAX_AUTO_PROGRESS = 3  # progress windows opened automatically at the same time; more only on request

WHEN_DONE = [("Do nothing", "nothing"), ("Exit IDM Clone", "exit"), ("Sleep", "sleep"), ("Shut down", "shutdown")]


def make_app_icon(active: bool = False) -> QIcon:
    """Blue circle with a white down-arrow (also used for the tray and the exe). `active` adds a
    green dot: the tray shows at a glance that something is downloading."""
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#2d7dd2"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(2, 2, 60, 60)
    pen = QPen(QColor("white"), 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.drawLine(32, 14, 32, 44)
    p.drawLine(18, 32, 32, 46)
    p.drawLine(46, 32, 32, 46)
    if active:
        p.setPen(QPen(QColor("white"), 4))
        p.setBrush(QColor("#27a35a"))
        p.drawEllipse(38, 38, 24, 24)
    p.end()
    return QIcon(pm)


def host_registered() -> bool:
    """Is the browser native-messaging host registered for at least one browser (Windows registry)?"""
    if sys.platform != "win32":
        return False
    import winreg

    for base in ("Google\\Chrome", "Microsoft\\Edge", "Chromium", "BraveSoftware\\Brave-Browser", "Mozilla"):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"Software\\{base}\\NativeMessagingHosts\\com.idmclone.host"):
                return True
        except OSError:
            continue
    return False


log = logging.getLogger("idm.gui")


class _EventBridge(QObject):
    engine_event = Signal(str, object)
    ipc = Signal(object)


class SidebarDelegate(QStyledItemDelegate):
    """Icon + name + right-aligned count, with rounded selection."""

    def __init__(self, theme: Theme, parent=None) -> None:
        super().__init__(parent)
        self.theme = theme

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802
        return QSize(150, 30)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        t = self.theme
        r = QRectF(option.rect).adjusted(2, 1, -2, -1)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        view = self.parent()
        selected = bool(option.state & QStyle.StateFlag.State_Selected) or (
            isinstance(view, QAbstractItemView) and view.currentIndex() == index
        )
        if selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(t.accent_soft)
            painter.drawRoundedRect(r, 6, 6)
        elif option.state & QStyle.StateFlag.State_MouseOver:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(t.hover)
            painter.drawRoundedRect(r, 6, 6)
        name = tr(index.data(Qt.ItemDataRole.DisplayRole) or "")
        count = index.data(CountRole) or 0
        if index.parent().isValid():
            r.setLeft(r.left() - 4)  # category rows sit a little tighter under their branch
        icon_name = index.data(IconRole) or "file"
        color = t.accent if selected else t.muted
        pm = icon(icon_name, color, 18).pixmap(18, 18)
        painter.drawPixmap(int(r.x() + 8), int(r.center().y() - 9), pm)
        painter.setPen(t.text)
        text_rect = QRectF(r.x() + 34, r.y(), r.width() - 34 - 30, r.height())
        elided = painter.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, int(text_rect.width()))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
        if count:
            painter.setPen(t.accent if selected else t.muted)
            painter.drawText(
                QRectF(r.right() - 40, r.y(), 32, r.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                str(count),
            )
        painter.restore()


class CategoryTree(QTreeWidget):
    """The category tree. Rows are painted by SidebarDelegate and this draws the expand arrows.
    Nothing is ever 'selected' in Qt's sense (the current item is the chosen filter), so the
    native style adds no selection stripe of its own beside the rounded highlight."""

    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)

    def drawBranches(self, painter: QPainter, rect, index: QModelIndex) -> None:  # noqa: N802
        if index.parent().isValid() or not self.model().hasChildren(index):
            return
        cx, cy = rect.right() - 6.0, rect.center().y() + 0.5
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(
            QPen(self.theme.muted, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        )
        if self.isExpanded(index):
            painter.drawPolyline(
                [QPoint(int(cx - 4), int(cy - 2)), QPoint(int(cx), int(cy + 2)), QPoint(int(cx + 4), int(cy - 2))]
            )
        else:
            painter.drawPolyline(
                [QPoint(int(cx - 2), int(cy - 4)), QPoint(int(cx + 2), int(cy)), QPoint(int(cx - 2), int(cy + 4))]
            )
        painter.restore()


class WhenDoneDialog(QDialog):
    """Cancellable countdown before exiting / sleeping / shutting down."""

    def __init__(self, action_label: str, seconds: int = 60, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("All downloads finished")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.remaining = seconds
        self.action_label = action_label
        self.label = QLabel()
        self.label.setObjectName("title")
        cancel = QPushButton("Cancel")
        cancel.setObjectName("primary")
        cancel.clicked.connect(self.reject)
        now = QPushButton(f"{action_label} now")
        now.setAutoDefault(False)
        now.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(now)
        row.addWidget(cancel)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 16)
        lay.setSpacing(16)
        lay.addWidget(self.label)
        lay.addLayout(row)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._tick(first=True)

    def _tick(self, first: bool = False) -> None:
        if not first:
            self.remaining -= 1
        if self.remaining <= 0:
            self.accept()
            return
        self.label.setText(f"{self.action_label} in {self.remaining} seconds…")


class MainWindow(QMainWindow):
    def __init__(self, manager: DownloadManager, theme: Theme, initial_url: str = "") -> None:
        super().__init__()
        self.manager = manager
        self.theme = theme
        self.setWindowTitle("IDM Clone")
        self.setWindowIcon(make_app_icon())
        self.resize(1280, 780)
        self.setMinimumSize(860, 540)
        self.setAcceptDrops(True)

        self._bridge = _EventBridge(self)
        self._bridge.engine_event.connect(self._on_engine_event)
        self._bridge.ipc.connect(self._on_ipc)
        manager.on_event = lambda name, task: self._bridge.engine_event.emit(name, task)
        manager.on_ipc = self._ipc_from_engine

        self._complete_dialogs: list[DownloadCompleteDialog] = []
        self._last_completed: DownloadTask | None = None
        self._completed_since_idle = False
        self._was_busy = False
        self._reopen_after_ffmpeg = ""
        self._themed_actions: list[tuple[QAction, str]] = []
        self._progress_dialogs: dict[str, DownloadProgressDialog] = {}
        self.drop_target: DropTarget | None = None
        self._refresh_wait: tuple[str, float] | None = None  # (task id, deadline): catching a new link
        self._undo: tuple[list[DownloadTask], list[int], float] | None = None  # removed entries, places, deadline
        self._category_cache: dict[str, str | None] = {}  # file name -> category, for the tree counts
        self._taskbar = TaskbarProgress()
        self._tray_active = False
        self._dialup_checked = 0.0  # when the dial-up connection was last looked at
        self._toolbar_hidden: set[str] = set()
        self._toolbar_small = False
        self._toolbar_labels = True
        self._updates = UpdateChecker(manager, self)
        self._updates.result.connect(self._on_update_result)
        self._silent_update_check = False
        self._build_actions()
        self._build_toolbar()
        self._build_central()
        self._build_menubar()
        self._build_statusbar()
        self._build_tray()
        self._build_shortcuts()
        self._restore_ui_state()
        self._last_clip = ""
        QApplication.clipboard().dataChanged.connect(self._on_clipboard)

        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        # Progress bars are repainted more often than the text changes: bars glide, numbers stay readable.
        self._fast_timer = QTimer(self)
        self._fast_timer.setInterval(80)
        self._fast_timer.timeout.connect(self._fast_tick)
        self._fast_timer.start()
        self._tick()
        if initial_url:
            QTimer.singleShot(0, lambda: self.add_url(initial_url))
        if manager.settings.check_updates:
            QTimer.singleShot(4000, lambda: self.check_for_updates(silent=True))
        if not manager.settings.first_run_done:
            QTimer.singleShot(700, self.show_welcome)

    # ------------------------------------------------------------- building
    def _icon(self, name: str) -> QIcon:
        return icon(name, self.theme.text, 22)

    def _build_actions(self) -> None:
        """Every command exists once and is shared by the menus, the toolbar and the context menu,
        so a shortcut is never claimed twice (two actions with one shortcut cancel each other)."""

        def act(
            text: str,
            slot,
            shortcut: str | None = None,
            tip: str = "",
            icon_name: str = "",
            color: str = "",
            short: str = "",
        ) -> QAction:
            a = QAction(text, self)
            if icon_name:
                a.setIcon(badge_icon(icon_name, QColor(color), 30))
            if short:
                a.setIconText(short)  # the label under the toolbar button
            a.triggered.connect(lambda _checked=False: slot())
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            plain = (tip or text.replace("&", "").rstrip("…")) + (f"  ({shortcut})" if shortcut else "")
            a.setToolTip(plain)
            a.setStatusTip(tip)
            return a

        # Tasks
        self.act_add = act(
            "&Add new download…", self.add_url, "Ctrl+N", "Add one link, or many at once", "download", BLUE, "Add URL"
        )
        self.act_batch = act("Add &batch download…", self.add_batch, None, "A run of numbered links: file*.zip")
        self.act_batch_clip = act(
            "Add batch download from &clipboard", self._paste_url, "Ctrl+Shift+V", "Add every link on the clipboard"
        )
        self.act_torrent = act("Add &torrent file…", self.add_torrent_file, "Ctrl+T")
        self.act_export = act("&Export links to a text file…", self.export_links)
        self.act_import = act("&Import links from a text file…", self.import_links)
        self.act_grabber = act(
            "Run site &grabber…", self.run_grabber, "Ctrl+G",
            "List every file, image and video a web page links to and download a selection",
            "search", PINK, "Grabber",
        )  # fmt: skip
        # File (acts on the selection)
        self.act_open = act("&Open\tEnter", self.open_file_selected, None, "Open the downloaded file")
        self.act_open_with = act("Open &with…", self.open_with_selected, None, "Choose the program to open the file")
        self.act_open_folder = act("Open &folder", self.open_folder_selected, "Ctrl+Enter", "Show the file in Explorer")
        self.act_resume = act(
            "&Resume download", self.resume_selected, None, "Resume the selected downloads", "play", GREEN, "Resume"
        )
        self.act_pause = act(
            "&Stop download", self.pause_selected, None, "Stop the selected downloads; they can be resumed",
            "stop", AMBER, "Stop",
        )  # fmt: skip
        self.act_redownload = act(
            "Re&download", self.redownload_selected, None, "Download the file again from the start"
        )
        self.act_refresh = act(
            "Refresh download &address…", self.refresh_address_selected, None,
            "Give an unfinished download a new link when the old one has expired",
        )  # fmt: skip
        self.act_progress = act("Show &progress window", self.show_progress_selected, "Ctrl+P")
        self.act_remove = act(
            "Re&move",
            self.remove_selected,
            "Delete",
            "Remove the selected downloads from the list",
            "trash",
            RED,
            "Delete",
        )
        self.act_remove_files = act(
            "Remove and delete &file", lambda: self.remove_selected(True), "Shift+Delete",
            "Remove from the list and delete the file from the disk",
        )  # fmt: skip
        self.act_properties = act("P&roperties", self.properties_selected, "Alt+Return", "Address, folder, description")
        self.act_move = act(
            "&Move / rename…", self.relocate_selected, "F2",
            "Move the file to another folder or give it another name; the list entry follows it",
        )  # fmt: skip
        # Downloads
        self.act_resume_all = act(
            "Resume &all", lambda: self.manager.start_all(), None, "Resume every stopped download"
        )
        self.act_stop_all = act(
            "Stop a&ll", lambda: self.manager.pause_all(), None, "Stop every download", "stop-all", RED, "Stop All"
        )
        self.act_clear = act(
            "&Delete all completed", self.clear_completed, None,
            "Remove finished downloads from the list (the files are kept)", "trash-done", TEAL, "Delete Completed",
        )  # fmt: skip
        self.act_options = act("&Options…", self.open_settings, "Ctrl+,", "Settings", "gear", SLATE, "Options")
        self.act_scheduler = act(
            "S&cheduler…", self.open_queues, None,
            "Queues: the hours in which each one may download and how many files it runs at once",
            "clock", PURPLE, "Scheduler",
        )  # fmt: skip
        self.act_start_queue = act(
            "Start &queue", self.start_queue, None,
            "Start everything that is waiting ('Download later' items, stopped and failed downloads). "
            "With a queue chosen in the Categories tree: that queue only",
            "queue-start", GREEN, "Start Queue",
        )  # fmt: skip
        self.act_stop_queue = act(
            "Sto&p queue", self.stop_queue, None,
            "Nothing new starts; downloads that are already running finish. "
            "With a queue chosen in the Categories tree: that queue only", "queue-stop", RED, "Stop Queue",
        )  # fmt: skip
        self.act_find = act("&Find…", self.focus_search, "Ctrl+F", "Search the list by name, address or title")
        self.act_sync = act(
            "S&ynchronise queue now", self.sync_now, None,
            "Compare the finished files of a synchronisation queue with the server and fetch the changed ones again",
        )  # fmt: skip
        self.act_limiter = QAction("Turn &on", self)
        self.act_limiter.setCheckable(True)
        self.act_limiter.setChecked(self.manager.settings.speed_limit_bytes > 0)
        self.act_limiter.toggled.connect(self.set_speed_limiter)
        self.act_limiter_settings = act("&Settings…", self.speed_limiter_settings)
        # View
        self.act_categories = QAction("&Categories panel", self)
        self.act_categories.setCheckable(True)
        self.act_categories.setChecked(True)
        self.act_categories.setShortcut(QKeySequence("Ctrl+B"))
        self.act_categories.toggled.connect(lambda shown: self.left.setVisible(shown))
        self.act_details = QAction("&Details pane", self)
        self.act_details.setCheckable(True)
        self.act_details.setChecked(False)
        self.act_details.setShortcut(QKeySequence("Ctrl+D"))
        self.act_details.setToolTip("Show or hide the details pane under the list  (Ctrl+D)")
        self.act_details.toggled.connect(self._toggle_details)
        self.act_drop_target = QAction("Drop &target", self)
        self.act_drop_target.setCheckable(True)
        self.act_drop_target.setToolTip("A small always-on-top tile: drag links from the browser onto it")
        self.act_drop_target.toggled.connect(self.set_drop_target_visible)

    def _build_menubar(self) -> None:
        mb = self.menuBar()

        tasks = mb.addMenu("&Tasks")
        tasks.addActions([self.act_add, self.act_batch, self.act_batch_clip, self.act_torrent])
        tasks.addSeparator()
        tasks.addAction(self.act_grabber)
        tasks.addSeparator()
        tasks.addActions([self.act_export, self.act_import])
        tasks.addSeparator()
        tasks.addAction("Minimise to &tray", self.hide)
        tasks.addAction("E&xit", self._quit, QKeySequence("Ctrl+Q"))

        file_menu = mb.addMenu("&File")
        file_menu.addActions([self.act_open, self.act_open_with, self.act_open_folder])
        file_menu.addSeparator()
        file_menu.addActions(
            [self.act_resume, self.act_pause, self.act_redownload, self.act_refresh, self.act_progress]
        )
        file_menu.addSeparator()
        file_menu.addActions([self.act_move, self.act_remove, self.act_remove_files])
        file_menu.addSeparator()
        file_menu.addAction("Select &all", self.table.selectAll, QKeySequence("Ctrl+A"))
        file_menu.addAction(self.act_properties)

        dl = mb.addMenu("&Downloads")
        dl.addActions([self.act_resume_all, self.act_stop_all])
        dl.addSeparator()
        dl.addActions([self.act_start_queue, self.act_stop_queue, self.act_scheduler, self.act_sync])
        dl.addSeparator()
        dl.addAction(self.act_clear)
        dl.addAction(self.act_find)
        dl.addSeparator()
        limiter = dl.addMenu("Speed &limiter")
        limiter.addActions([self.act_limiter, self.act_limiter_settings])
        dl.addSeparator()
        dl.addAction(self.act_options)

        view = mb.addMenu("&View")
        view.addActions([self.act_categories, self.act_details, self.act_drop_target])
        toolbar_menu = view.addMenu("&Toolbar")
        toolbar_menu.aboutToShow.connect(lambda: self._fill_toolbar_menu(toolbar_menu))
        columns = view.addMenu("C&olumns")
        columns.aboutToShow.connect(lambda: self._fill_columns_menu(columns))
        view.addSeparator()
        appearance = view.addMenu("&Appearance")
        self._theme_group = QActionGroup(self)
        for label, value in (("Follow Windows", "auto"), ("Light", "light"), ("Dark", "dark")):
            a = appearance.addAction(label)
            a.setCheckable(True)
            a.setChecked(self.manager.settings.theme == value)
            a.setData(value)
            self._theme_group.addAction(a)
        self._theme_group.triggered.connect(lambda a: self._choose_theme(a.data()))
        view.addSeparator()
        view.addAction("Open &downloads folder", lambda: _open_path(Path(self.manager.settings.download_dir)))

        help_menu = mb.addMenu("&Help")
        help_menu.addAction("&Browser integration…", self.open_browser_setup)
        help_menu.addAction("Install &ffmpeg (HD video)…", self._install_ffmpeg_plain)
        help_menu.addSeparator()
        help_menu.addAction("&Check for updates…", lambda: self.check_for_updates(silent=False))
        help_menu.addAction("&Project page on GitHub", lambda: webbrowser.open(REPO_URL))
        help_menu.addAction("&Report a problem…", lambda: webbrowser.open(ISSUES_URL))
        help_menu.addAction("Open &log folder", self._open_logs)
        help_menu.addSeparator()
        help_menu.addAction("&About IDM Clone", self.show_about)

    def _choose_theme(self, mode: str) -> None:
        self.manager.update_settings(replace(self.manager.settings, theme=mode))
        self.set_theme_mode(mode)

    # ------------------------------------------------------------- help/tools
    def show_about(self) -> None:
        AboutDialog(self.theme, self).exec()

    def open_browser_setup(self) -> None:
        BrowserSetupDialog(self.theme, self.manager, host_registered(), self).exec()
        self._refresh_setup_card()

    def show_welcome(self) -> None:
        """First run after install: guide the user through loading the browser extension."""
        self._show_from_tray()
        s = self.manager.settings
        if s.extension_seen and host_registered():
            self.manager.update_settings(replace(s, first_run_done=True))
            return
        dlg = BrowserSetupDialog(self.theme, self.manager, host_registered(), self, welcome=True)
        dlg.exec()
        if dlg.dont_show_again() or self.manager.settings.extension_seen:
            self.manager.update_settings(replace(self.manager.settings, first_run_done=True))
        self._refresh_setup_card()

    def check_for_updates(self, silent: bool = False) -> None:
        self._silent_update_check = silent
        self._updates.check()

    def _on_update_result(self, latest, error, installer_url=None) -> None:
        UpdateChecker.show_result(
            self, latest, error, silent_if_current=self._silent_update_check, installer_url=installer_url
        )

    def begin_app_update(self, installer_url: str, version: str) -> None:
        """Download the setup exe through the normal queue; _on_download_complete runs it and quits."""
        from ..engine.settings import app_data_dir

        dest = app_data_dir() / "updates"
        fut = self.manager.add(
            installer_url, dest_dir=str(dest), filename=f"IDM-Clone-Setup-{version}.exe", allow_duplicate=True
        )

        def done(f) -> None:
            try:
                self._update_task_id = f.result().id
            except Exception as exc:  # noqa: BLE001
                self._bridge.engine_event.emit(
                    "add-failed", DownloadTask(url=installer_url, filename="", dest_dir="", error=str(exc))
                )

        fut.add_done_callback(done)
        self.statusBar().showMessage(f"Downloading IDM Clone {version}… it installs itself when finished.", 10000)

    def _launch_update(self, task: DownloadTask) -> None:
        cmd = installer_command(task.final_path)
        log.info("starting installer: %s", cmd)
        try:
            subprocess.Popen(cmd, close_fds=True)
        except OSError as exc:
            QMessageBox.warning(self, "Update", f"Could not start the installer:\n{exc}\n\n{task.final_path}")
            return
        self._quit()

    def _open_logs(self) -> None:
        from ..engine.settings import app_data_dir

        _open_path(app_data_dir() / "logs")

    def _build_toolbar(self) -> None:
        tb = QToolBar("Main")
        tb.setObjectName("mainToolbar")
        tb.setMovable(False)
        tb.setIconSize(QSize(30, 30))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        tb.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.addToolBar(tb)
        self.toolbar = tb
        self._toolbar_groups: tuple[tuple[QAction, ...], ...] = (
            (self.act_add,),
            (self.act_resume, self.act_pause, self.act_stop_all),
            (self.act_remove, self.act_clear),
            (self.act_options, self.act_scheduler),
            (self.act_start_queue, self.act_stop_queue),
            (self.act_grabber,),
        )
        self._toolbar_seps: list[QAction] = []
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._toolbar_spacer = tb.addWidget(spacer)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("Search  (Ctrl+F)")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search", self.theme.muted, 16), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self._on_search)
        tb.addWidget(self.search)
        self._layout_toolbar()

    def _layout_toolbar(self) -> None:
        """(Re)place the buttons the user wants, in their groups, at the chosen size."""
        tb = self.toolbar
        for group in self._toolbar_groups:
            for a in group:
                tb.removeAction(a)
        for sep in self._toolbar_seps:
            tb.removeAction(sep)
            sep.deleteLater()
        self._toolbar_seps = []
        placed = False
        for group in self._toolbar_groups:
            shown = [a for a in group if a.iconText() not in self._toolbar_hidden]
            if not shown:
                continue
            if placed:
                self._toolbar_seps.append(tb.insertSeparator(self._toolbar_spacer))
            tb.insertActions(self._toolbar_spacer, shown)
            placed = True
        size = 22 if self._toolbar_small else 30
        tb.setIconSize(QSize(size, size))
        tb.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextUnderIcon
            if self._toolbar_labels
            else Qt.ToolButtonStyle.ToolButtonIconOnly
        )

    def _fill_toolbar_menu(self, menu: QMenu) -> None:
        """View › Toolbar: button size, labels, and which buttons are shown."""
        menu.clear()
        small = menu.addAction("&Small buttons")
        small.setCheckable(True)
        small.setChecked(self._toolbar_small)
        small.toggled.connect(lambda on: self.customize_toolbar(small=on))
        labels = menu.addAction("&Text labels")
        labels.setCheckable(True)
        labels.setChecked(self._toolbar_labels)
        labels.toggled.connect(lambda on: self.customize_toolbar(labels=on))
        menu.addSeparator()
        for group in self._toolbar_groups:
            for a in group:
                name = a.iconText()
                item = menu.addAction(name)
                item.setCheckable(True)
                item.setChecked(name not in self._toolbar_hidden)
                item.toggled.connect(partial(self._set_toolbar_button, name))
        menu.addSeparator()
        menu.addAction("Reset toolbar", lambda: self.customize_toolbar(small=False, labels=True, hidden=set()))

    def _set_toolbar_button(self, name: str, shown: bool) -> None:
        hidden = set(self._toolbar_hidden)
        hidden.discard(name) if shown else hidden.add(name)
        self.customize_toolbar(hidden=hidden)

    def customize_toolbar(
        self, *, small: bool | None = None, labels: bool | None = None, hidden: set[str] | None = None
    ) -> None:
        if small is not None:
            self._toolbar_small = small
        if labels is not None:
            self._toolbar_labels = labels
        if hidden is not None:
            self._toolbar_hidden = set(hidden)
        self._layout_toolbar()

    def focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    def _build_central(self) -> None:
        self.sidebar = CategoryTree(self.theme)
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setHeaderHidden(True)
        self.sidebar.setIndentation(18)
        self.sidebar.setUniformRowHeights(True)
        self.sidebar.setExpandsOnDoubleClick(True)
        self.sidebar.setAccessibleName("Categories")
        self.sidebar_delegate = SidebarDelegate(self.theme, self.sidebar)
        self.sidebar.setItemDelegate(self.sidebar_delegate)
        self.sidebar.setMouseTracking(True)
        self.sidebar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._rebuild_sidebar()
        self.sidebar.currentItemChanged.connect(lambda item, _prev: self._on_filter_changed(item))

        self.model = TaskTableModel(self.manager, self.theme, self)
        self.proxy = TaskProxyModel(self.model, self)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.cell_delegate = CellDelegate(self.table)
        self.table.setItemDelegate(self.cell_delegate)
        self.progress_delegate = ProgressDelegate(self.theme, self.table, manager=self.manager)
        self.table.setItemDelegateForColumn(COL_PROGRESS, self.progress_delegate)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)  # one line per cell; long names elide instead of wrapping
        # Scroll by pixels, not by whole rows: the list glides under the wheel and the touchpad.
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalScrollBar().setSingleStep(ROW_HEIGHT // 2)
        self.sidebar.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setIconSize(QSize(20, 20))
        self.table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.table.setDragEnabled(True)  # finished files can be dragged out to Explorer
        self.table.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(50)
        header.setStretchLastSection(False)
        header.setHighlightSections(False)
        header.setSectionsClickable(True)
        header.setSectionsMovable(True)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._header_menu)
        self._reset_columns(keep_sort=True)
        self.table.setSortingEnabled(True)
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)  # insertion (queue) order until the user sorts
        header.setToolTip(
            "Click a column to sort; click the empty header area to restore queue order. Right-click to choose columns."
        )
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.doubleClicked.connect(lambda _i: self.activate_selected())
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._on_selection_changed())
        self.table.viewport().installEventFilter(self)

        self._build_empty_state()

        self.details = DetailsPane(self.theme)
        self.details.open_file.connect(self.open_file_selected)
        self.details.open_folder.connect(self.open_folder_selected)
        self.details.copy_link.connect(self.copy_link_selected)
        self.details.toggle_pause.connect(self._toggle_selected)
        self.details.remove.connect(self.remove_selected)
        self.details.setVisible(False)  # View › Details pane; a download's own progress window shows more

        right = QWidget()
        right.setObjectName("central")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(self.table, 1)
        rl.addWidget(self.details)

        left = QWidget()
        left.setObjectName("sidebarColumn")
        self.left = left
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(0)
        caption = QLabel("Categories")
        caption.setObjectName("sidebarCaption")
        ll.addWidget(caption)
        ll.addWidget(self.sidebar, 1)
        self.folder_btn = QPushButton(icon("folder", self.theme.accent, 18), "Downloads folder")
        self.folder_btn.setObjectName("sidebarButton")
        self.folder_btn.setToolTip("Open the folder where files are saved")
        self.folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.folder_btn.clicked.connect(lambda: _open_path(Path(self.manager.settings.download_dir)))
        ll.addWidget(self.folder_btn)
        left.setMaximumWidth(340)
        left.setMinimumWidth(215)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([252, 1028])  # wide enough for 'Main download queue' next to its count
        splitter.setHandleWidth(1)
        splitter.setChildrenCollapsible(False)
        self.splitter = splitter
        self.setCentralWidget(splitter)
        self.details.set_task(None)

    # ------------------------------------------------------------- columns
    def _header_menu(self, pos: QPoint) -> None:
        """Right-click on the header: show or hide columns, reset the layout."""
        menu = QMenu(self)
        self._fill_columns_menu(menu)
        menu.exec(self.table.horizontalHeader().mapToGlobal(pos))

    def _fill_columns_menu(self, menu: QMenu) -> None:
        menu.clear()
        for col, name in enumerate(COLUMNS):
            if col == COL_NAME:
                continue
            a = menu.addAction(name)
            a.setCheckable(True)
            a.setChecked(not self.table.isColumnHidden(col))
            a.toggled.connect(partial(self._set_column_visible, col))
        menu.addSeparator()
        menu.addAction("Reset columns", self._reset_columns)

    def _set_column_visible(self, col: int, visible: bool) -> None:
        self.table.setColumnHidden(col, not visible)

    def _reset_columns(self, keep_sort: bool = False) -> None:
        header = self.table.horizontalHeader()
        for col in range(len(COLUMNS)):
            self.table.setColumnHidden(col, False)
            if header.visualIndex(col) != col:
                header.moveSection(header.visualIndex(col), col)
        for col, width in COLUMN_WIDTHS.items():
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        if not keep_sort:
            header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)

    # ------------------------------------------------------------- UI state
    @staticmethod
    def _ui_settings() -> QSettings:
        """Window layout lives in ui.ini inside the data folder (so portable mode carries it along)."""
        from ..engine.settings import app_data_dir

        return QSettings(str(app_data_dir() / "ui.ini"), QSettings.Format.IniFormat)

    def _restore_ui_state(self) -> None:
        try:
            s = self._ui_settings()
            geo = s.value("window/geometry")
            if geo is not None:
                self.restoreGeometry(geo)
            sizes = s.value("window/splitter")
            if sizes:
                self.splitter.setSizes([int(x) for x in sizes])
            header = s.value("table/columns")
            if header is not None and self.table.horizontalHeader().restoreState(header):
                self.table.horizontalHeader().setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
                self.table.horizontalHeader().setSectionsMovable(True)
            for key, action in (("window/detailsPane", self.act_details), ("window/categories", self.act_categories)):
                value = s.value(key)
                if value is not None:
                    action.setChecked(str(value).lower() in ("true", "1"))
            hidden = s.value("toolbar/hidden") or []
            self.customize_toolbar(
                small=str(s.value("toolbar/small", "false")).lower() in ("true", "1"),
                labels=str(s.value("toolbar/labels", "true")).lower() in ("true", "1"),
                hidden={hidden} if isinstance(hidden, str) else {str(x) for x in hidden},
            )
            if str(s.value("dropTarget/shown", "false")).lower() in ("true", "1"):
                self.act_drop_target.setChecked(True)
                pos = s.value("dropTarget/pos")
                if self.drop_target is not None and isinstance(pos, QPoint):
                    self.drop_target.place(pos)
        except Exception:  # noqa: BLE001 - a corrupt ini must never stop the app from opening
            log.exception("could not restore the window layout")

    def _save_ui_state(self) -> None:
        try:
            s = self._ui_settings()
            s.setValue("window/geometry", self.saveGeometry())
            s.setValue("window/splitter", self.splitter.sizes())
            s.setValue("table/columns", self.table.horizontalHeader().saveState())
            s.setValue("window/detailsPane", self.act_details.isChecked())
            s.setValue("window/categories", self.act_categories.isChecked())
            s.setValue("toolbar/hidden", sorted(self._toolbar_hidden))
            s.setValue("toolbar/small", self._toolbar_small)
            s.setValue("toolbar/labels", self._toolbar_labels)
            s.setValue("dropTarget/shown", self.act_drop_target.isChecked())
            if self.drop_target is not None:
                s.setValue("dropTarget/pos", self.drop_target.pos())
            s.sync()
        except Exception:  # noqa: BLE001
            log.exception("could not save the window layout")

    def _build_empty_state(self) -> None:
        """Overlay on the table viewport: a welcome + setup card when the list is empty."""
        self.empty = QWidget(self.table.viewport())
        lay = QVBoxLayout(self.empty)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.setSpacing(10)
        self.empty_pic = QLabel()
        self.empty_pic.setPixmap(icon("download", self.theme.track, 64).pixmap(64, 64))
        self.empty_pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_title = QLabel("No downloads here")
        self.empty_title.setObjectName("emptyTitle")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint = QLabel("Press Ctrl+N, paste a link with Ctrl+V, or drop a URL anywhere in this window.")
        hint.setObjectName("emptyHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        btns = QHBoxLayout()
        btns.setAlignment(Qt.AlignmentFlag.AlignCenter)
        add_btn = QPushButton("Add link")
        add_btn.setObjectName("primary")
        add_btn.clicked.connect(lambda: self.add_url())
        paste_btn = QPushButton("Paste from clipboard")
        paste_btn.clicked.connect(self._paste_url)
        btns.addWidget(add_btn)
        btns.addWidget(paste_btn)

        self.setup_card = QFrame()
        self.setup_card.setObjectName("setupCard")
        self.setup_card.setFixedWidth(560)
        card = QVBoxLayout(self.setup_card)
        card.setContentsMargins(16, 12, 16, 12)
        card.setSpacing(8)
        head = QLabel("Finish setting up")
        head.setObjectName("title")
        card.addWidget(head)
        self.setup_browser = QLabel()
        self.setup_ext = QLabel()
        self.setup_ffmpeg = QLabel()
        setup_btns = QHBoxLayout()
        self.setup_browser_btn = QPushButton("Browser setup…")
        self.setup_browser_btn.clicked.connect(self.open_browser_setup)
        self.setup_ffmpeg_btn = QPushButton("Install ffmpeg")
        self.setup_ffmpeg_btn.clicked.connect(self._install_ffmpeg_plain)
        setup_btns.addWidget(self.setup_browser_btn)
        setup_btns.addWidget(self.setup_ffmpeg_btn)
        setup_btns.addStretch(1)
        card.addWidget(self.setup_browser)
        card.addWidget(self.setup_ext)
        card.addWidget(self.setup_ffmpeg)
        card.addLayout(setup_btns)

        lay.addWidget(self.empty_pic)
        lay.addWidget(self.empty_title)
        lay.addWidget(hint)
        lay.addLayout(btns)
        lay.addSpacing(10)
        lay.addWidget(self.setup_card, 0, Qt.AlignmentFlag.AlignHCenter)
        self.empty.hide()
        self._refresh_setup_card()

    def _refresh_setup_card(self) -> None:
        browser_ok = host_registered()
        ext_ok = self.manager.settings.extension_seen
        ffmpeg_ok = self.manager.ffmpeg is not None
        self.setup_ext.setText(
            "✓  Browser extension connected"
            if ext_ok
            else "•  Browser extension not loaded yet (Download button on videos, caught downloads)"
        )
        self.setup_ext.setObjectName("ok" if ext_ok else "warn")
        self.setup_browser.setText(
            "✓  Browser extension host is registered"
            if browser_ok
            else "•  Browser extension not set up: catch downloads and page videos from Chrome/Edge"
        )
        self.setup_browser.setObjectName("ok" if browser_ok else "warn")
        self.setup_ffmpeg.setText(
            "✓  ffmpeg installed: HD video formats available"
            if ffmpeg_ok
            else "•  ffmpeg is blocked by Windows Smart App Control: click Install to get a build it allows"
            if self.manager.ffmpeg_blocked
            else "•  ffmpeg missing: YouTube limited to 360p (one-click install, 90 MB)"
        )
        self.setup_ffmpeg.setObjectName("ok" if ffmpeg_ok else "warn")
        self.setup_browser_btn.setVisible(not (browser_ok and ext_ok))
        self.setup_ffmpeg_btn.setVisible(not ffmpeg_ok)
        self.setup_card.setVisible(not (browser_ok and ext_ok and ffmpeg_ok))
        for w in (self.setup_browser, self.setup_ext, self.setup_ffmpeg):
            w.style().unpolish(w)
            w.style().polish(w)

    def _build_statusbar(self) -> None:
        self.when_done = QComboBox()
        self.when_done.setObjectName("whenDone")
        for label, value in WHEN_DONE:
            self.when_done.addItem(f"When done: {label}", value)
        self.when_done.setToolTip("What to do once every download has finished")
        self.limiter_label = QLabel()
        self.limiter_label.setObjectName("muted")
        self.limiter_label.setToolTip("Downloads › Speed limiter")
        self.undo_label = QLabel()
        self.undo_label.setObjectName("link")
        self.undo_label.linkActivated.connect(lambda _href: self.undo_remove())
        self.undo_label.hide()
        self.statusBar().addPermanentWidget(self.undo_label)
        self.refresh_label = QLabel()
        self.refresh_label.setObjectName("link")
        self.refresh_label.linkActivated.connect(lambda _href: self.cancel_address_wait())
        self.refresh_label.hide()
        self.statusBar().addPermanentWidget(self.refresh_label)
        self.statusBar().addPermanentWidget(self.limiter_label)
        self.statusBar().addPermanentWidget(self.when_done)
        self._sync_limiter()
        self.statusBar().showMessage("Ready")

    def _sidebar_tops(self) -> list[QTreeWidgetItem]:
        tops = (self.sidebar.topLevelItem(i) for i in range(self.sidebar.topLevelItemCount()))
        return [t for t in tops if t is not None]

    def _sidebar_items(self) -> list[QTreeWidgetItem]:
        items: list[QTreeWidgetItem] = []
        for top in self._sidebar_tops():
            items.append(top)
            children = (top.child(j) for j in range(top.childCount()))
            items.extend(c for c in children if c is not None)
        return items

    def _rebuild_sidebar(self) -> None:
        self._category_cache = {}  # the categories may have changed
        """IDM's category tree: All downloads / Unfinished / Finished, each with the categories."""
        old = self.sidebar.currentItem()
        current = old.data(0, FilterRole) if old is not None else TaskFilter()
        expanded = {top.text(0) for top in self._sidebar_tops() if top.isExpanded()} or {
            TaskFilter.ALL,
            TaskFilter.QUEUES,
        }
        self.sidebar.blockSignals(True)
        self.sidebar.clear()
        categories = [*self.manager.settings.categories.keys(), TaskFilter.TORRENTS]
        for state in TaskFilter.PSEUDO:
            top = QTreeWidgetItem([state])
            top.setData(0, IconRole, SIDEBAR_ICONS[state])
            top.setData(0, CountRole, 0)
            top.setData(0, FilterRole, TaskFilter(state))
            self.sidebar.addTopLevelItem(top)
            for name in categories:
                child = QTreeWidgetItem([name])
                child.setData(0, IconRole, SIDEBAR_ICONS.get(name, "folder"))
                child.setData(0, CountRole, 0)
                child.setData(0, FilterRole, TaskFilter(name, state))
                top.addChild(child)
            top.setExpanded(state in expanded)
        queues = QTreeWidgetItem([TaskFilter.QUEUES])
        queues.setData(0, IconRole, "list")
        queues.setData(0, CountRole, 0)
        queues.setData(0, FilterRole, TaskFilter(TaskFilter.QUEUES, queue=TaskFilter.ANY_QUEUE))
        self.sidebar.addTopLevelItem(queues)
        for name in ("", *self.manager.settings.queue_names()):
            child = QTreeWidgetItem([queue_label(name)])
            child.setToolTip(0, f"{queue_label(name)}: the downloads waiting in this queue")
            child.setData(0, IconRole, "clock" if self.manager.settings.queue_spec(name).schedule_enabled else "list")
            child.setData(0, CountRole, 0)
            child.setData(0, FilterRole, TaskFilter(TaskFilter.QUEUES, queue=name))
            queues.addChild(child)
        queues.setExpanded(TaskFilter.QUEUES in expanded)
        items = self._sidebar_items()
        self.sidebar.setCurrentItem(next((it for it in items if it.data(0, FilterRole) == current), items[0]))
        self.sidebar.blockSignals(False)

    def _update_sidebar_counts(self, tasks: list[DownloadTask]) -> None:
        settings = self.manager.settings
        counts: dict[tuple[str, str], int] = {}
        waiting: dict[str, int] = {}  # unfinished downloads per queue
        for t in tasks:
            state = TaskFilter.DONE if t.status == Status.COMPLETED else TaskFilter.ACTIVE
            if state == TaskFilter.ACTIVE:
                for q in (settings.queue_of(t.queue), TaskFilter.ANY_QUEUE):
                    waiting[q] = waiting.get(q, 0) + 1
            category: str | None
            if t.kind == "torrent":
                category = TaskFilter.TORRENTS
            else:
                if t.filename not in self._category_cache:
                    self._category_cache[t.filename] = settings.category_for(t.filename)
                category = self._category_cache[t.filename]
            for st in (TaskFilter.ALL, state):
                counts[(st, st)] = counts.get((st, st), 0) + 1
                if category:
                    counts[(category, st)] = counts.get((category, st), 0) + 1
        for item in self._sidebar_items():
            flt: TaskFilter = item.data(0, FilterRole)
            n = waiting.get(flt.queue, 0) if flt.queue is not None else counts.get((flt.name, flt.state), 0)
            if item.data(0, CountRole) != n:
                item.setData(0, CountRole, n)

    def filter_counts(self) -> dict[str, int]:
        """Count shown beside each entry of the tree: the three branches, and the categories under
        'All downloads'."""
        return {
            item.text(0): item.data(0, CountRole)
            for item in self._sidebar_items()
            if item.data(0, FilterRole).queue is None
            and (item.data(0, FilterRole).state == TaskFilter.ALL or item.parent() is None)
        }

    def select_filter(self, name: str, state: str = TaskFilter.ALL) -> None:
        """Show one branch or category, as if it had been clicked in the tree."""
        wanted = TaskFilter(name, state)
        for item in self._sidebar_items():
            if item.data(0, FilterRole) == wanted:
                branch = item.parent()
                if branch is not None:
                    branch.setExpanded(True)
                self.sidebar.setCurrentItem(item)
                return
        raise KeyError(name)

    def select_queue(self, name: str) -> None:
        """Show what is waiting in one queue ('' = the main download queue)."""
        wanted = TaskFilter(TaskFilter.QUEUES, queue=name)
        for item in self._sidebar_items():
            if item.data(0, FilterRole) == wanted:
                branch = item.parent()
                if branch is not None:
                    branch.setExpanded(True)
                self.sidebar.setCurrentItem(item)
                return
        raise KeyError(name)

    def current_queue(self) -> str | None:
        """The queue chosen in the tree, or None when the tree shows a category instead."""
        item = self.sidebar.currentItem()
        flt = item.data(0, FilterRole) if item is not None else None
        if flt is None or flt.queue in (None, TaskFilter.ANY_QUEUE):
            return None
        return flt.queue

    def _build_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        menu = QMenu()
        menu.addAction("Show", self._show_from_tray)
        menu.addAction("Add URL…", lambda: (self._show_from_tray(), self.add_url()))
        menu.addAction("Start queue", lambda: self.manager.start_all())
        menu.addAction("Stop all", lambda: self.manager.pause_all())
        menu.addSeparator()
        menu.addAction("About", self.show_about)
        menu.addAction("Exit", self._quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self._show_from_tray() if reason == QSystemTrayIcon.ActivationReason.Trigger else None
        )
        self.tray.setToolTip("IDM Clone")
        self.tray.messageClicked.connect(self._on_tray_message_clicked)
        self.tray.show()

    def _build_shortcuts(self) -> None:
        QShortcut(QKeySequence.StandardKey.Paste, self.table, activated=self._paste_url)
        QShortcut(QKeySequence("Return"), self.table, activated=self.activate_selected)
        QShortcut(QKeySequence("Enter"), self.table, activated=self.activate_selected)
        QShortcut(QKeySequence("Escape"), self.table, activated=self.table.clearSelection)
        QShortcut(QKeySequence("Space"), self.table, activated=self._toggle_selected)
        QShortcut(QKeySequence("Escape"), self.search, activated=lambda: (self.search.clear(), self.table.setFocus()))
        QShortcut(QKeySequence("Ctrl+C"), self.table, activated=self.copy_link_selected)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self.undo_remove)

    # ------------------------------------------------------------- theming
    def set_theme_mode(self, mode: str) -> None:
        """Re-skin everything live (Settings › Appearance)."""
        inst = QApplication.instance()
        assert isinstance(inst, QApplication)
        self.theme = apply_theme(inst, mode)
        self.model.theme = self.theme
        self.progress_delegate.theme = self.theme
        self.sidebar_delegate.theme = self.theme
        self.sidebar.theme = self.theme
        self.details.set_theme(self.theme)
        for a, name in self._themed_actions:
            a.setIcon(self._icon(name))
        for dlg in self._progress_dialogs.values():
            dlg.theme = dlg.bar.theme = dlg.segments.theme = dlg.graph.theme = self.theme
        self.folder_btn.setIcon(icon("folder", self.theme.accent, 18))
        self.empty_pic.setPixmap(icon("download", self.theme.track, 64).pixmap(64, 64))
        self.table.viewport().update()
        self.sidebar.viewport().update()

    # --------------------------------------------------------------- slots
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.table.viewport():
            if event.type() == QEvent.Type.Resize:
                self.empty.setGeometry(self.table.viewport().rect())
            elif (
                event.type() == QEvent.Type.MouseButtonDblClick
                and not self.table.indexAt(event.position().toPoint()).isValid()
            ):
                self.add_url()
                return True
        return super().eventFilter(obj, event)

    def _fast_tick(self) -> None:
        """Many times a second: only what should look fluid (bars, segment maps)."""
        if not self._timer.isActive() or not self.isVisible() and not self._progress_dialogs:
            return
        if self.isVisible() and not self.isMinimized():
            self.model.refresh_progress()
        for dlg in self._progress_dialogs.values():
            if dlg.isVisible():
                dlg.bar.update()
                dlg.segments.update()

    def _update_taskbar(self, tasks: list[DownloadTask]) -> None:
        """Overall progress of the running downloads on the taskbar button."""
        active = [t for t in tasks if t.status == Status.DOWNLOADING and t.size]
        if active:
            total = sum(t.size or 0 for t in active)
            self._taskbar.set(self, sum(t.downloaded for t in active) / total if total else 0.0, TBPF_NORMAL)
        elif any(t.status == Status.ERROR and t.note.startswith("retry") for t in tasks):
            self._taskbar.set(self, 1.0, TBPF_ERROR)
        elif any(t.status == Status.QUEUED for t in tasks):
            self._taskbar.set(self, 0.0, TBPF_PAUSED)
        else:
            self._taskbar.set(self, None)

    def _tick(self) -> None:
        self.model.refresh()
        tasks = self.manager.snapshot()
        self._update_sidebar_counts(tasks)
        show_empty = self.proxy.rowCount() == 0
        if show_empty != self.empty.isVisible():
            if show_empty:
                searching = bool(self.search.text().strip())
                self.empty_title.setText(
                    tr("No matches" if searching else ("No downloads here" if tasks else "No downloads yet"))
                )
                self.setup_card.setVisible(not searching and not tasks and self.setup_card.isVisibleTo(self.empty))
                self._refresh_setup_card()
            self.empty.setVisible(show_empty)
            self.empty.setGeometry(self.table.viewport().rect())

        active = [t for t in tasks if t.status == Status.DOWNLOADING]
        total_speed = sum(t.speed for t in active)
        queued = sum(1 for t in tasks if t.status == Status.QUEUED)
        parts = []
        if active:
            parts.append(f"{len(active)} {tr('downloading')}")
        if queued:
            parts.append(f"{queued} {tr('queued')}")
        if total_speed:
            parts.append(fmt_speed(total_speed))
        sched = self.manager.schedule_note()
        if sched:
            parts.append(f"Scheduler {sched}")
        limit_note = self.manager.quota_note()
        if limit_note:
            parts.append(limit_note[0].upper() + limit_note[1:])
        if self.tray and bool(active) != self._tray_active:
            self._tray_active = bool(active)
            self.tray.setIcon(make_app_icon(self._tray_active))
        status = "  ·  ".join(parts) if parts else tr("Idle")
        idle_texts = ("Ready", "Idle", tr("Ready"), tr("Idle"))
        if not self.statusBar().currentMessage() or self.statusBar().currentMessage() in idle_texts or parts:
            self.statusBar().showMessage(status)

        title = "IDM Clone"
        sized = [t for t in active if t.size]
        if sized:
            done = sum(t.downloaded for t in sized)
            total = sum(t.size or 0 for t in sized)
            if total:
                title = f"{done / total * 100:.0f}% · {fmt_speed(total_speed)} · IDM Clone"
        if self.windowTitle() != title:
            self.setWindowTitle(title)
        if self.tray:
            self.tray.setToolTip(f"IDM Clone — {status}")
        if self.details.isVisible():
            self.details.refresh()
        self._update_taskbar(tasks)
        if self._undo is not None:
            import time as _time

            if _time.monotonic() > self._undo[2]:
                self.forget_undo()
        if self._refresh_wait is not None:
            import time

            if time.monotonic() > self._refresh_wait[1] or self._refresh_wait[0] not in self.manager.tasks:
                self.cancel_address_wait()
        self._progress_dialogs = {tid: d for tid, d in self._progress_dialogs.items() if d.isVisible()}
        for dlg in list(self._progress_dialogs.values()):
            dlg.refresh()
        self._update_actions()

        busy = bool(active or queued)
        if self._completed_since_idle and not busy:
            self._completed_since_idle = False
            play_sound(self.manager.settings.sound_for("all_done"), "all_done")
            self._hang_up()
            self._run_when_done()

    def _update_actions(self) -> None:
        sel = self.selected_tasks()
        tasks = self.manager.snapshot()
        first = sel[0] if sel else None
        done = first is not None and first.status == Status.COMPLETED
        self.act_resume.setEnabled(any(t.status in (Status.PAUSED, Status.ERROR) for t in sel))
        self.act_pause.setEnabled(any(t.status in (Status.DOWNLOADING, Status.QUEUED) for t in sel))
        self.act_remove.setEnabled(bool(sel))
        self.act_remove_files.setEnabled(bool(sel))
        self.act_open.setEnabled(done)
        self.act_open_with.setEnabled(done and first is not None and first.kind != "torrent")
        self.act_open_folder.setEnabled(bool(sel))
        self.act_properties.setEnabled(bool(sel))
        self.act_progress.setEnabled(first is not None and not done)
        self.act_redownload.setEnabled(any(t.kind in ("file", "mega") for t in sel))
        self.act_refresh.setEnabled(first is not None and can_refresh_address(first))
        self.act_clear.setEnabled(any(t.status == Status.COMPLETED for t in tasks))
        movable = (
            first is not None
            and first.kind != "torrent"
            and first.status
            in ((Status.COMPLETED, Status.PAUSED, Status.ERROR) if first.kind != "media" else (Status.COMPLETED,))
        )
        self.act_move.setEnabled(movable)
        waiting = any(t.status in (Status.PAUSED, Status.ERROR) for t in tasks)
        running = any(t.status in (Status.DOWNLOADING, Status.QUEUED) for t in tasks)
        queue = self.current_queue()
        settings = self.manager.settings
        mine = tasks if queue is None else [t for t in tasks if settings.queue_of(t.queue) == queue]
        self.act_start_queue.setEnabled(any(t.status in (Status.PAUSED, Status.ERROR) for t in mine))
        self.act_resume_all.setEnabled(waiting)
        self.act_stop_all.setEnabled(running)
        self.act_stop_queue.setEnabled(any(t.status == Status.QUEUED for t in mine))

    def _on_selection_changed(self) -> None:
        sel = self.selected_tasks()
        self.details.set_task(sel[0] if sel else None)
        self._update_actions()

    def _on_filter_changed(self, item: QTreeWidgetItem | None) -> None:
        if item is None:
            return
        self.model.set_filter(item.data(0, FilterRole))
        self._on_selection_changed()

    def _on_search(self, text: str) -> None:
        self.proxy.set_search(text)
        self._on_selection_changed()

    def _toggle_details(self, checked: bool) -> None:
        self.details.setVisible(checked)
        if checked:
            self.details.refresh()

    def _on_engine_event(self, name: str, task: DownloadTask) -> None:
        if name == "restored":
            self._select_task(task.id)
            self.statusBar().showMessage("Put back in the list", 4000)
            return
        if name == "moved":
            self.statusBar().showMessage(f"Now at {task.final_path}", 6000)
            return
        if name == "move-failed":
            QMessageBox.warning(self, "Move / rename", f"{task.filename} was not moved.\n\n{task.error}")
            return
        if name == "extracted":
            self.statusBar().showMessage(f"{task.filename} unpacked to {task.dest_dir}", 10000)
            if self.tray and self.tray.supportsMessages() and not self.isActiveWindow():
                self.tray.showMessage("Archive unpacked", f"{task.filename}\n{task.dest_dir}")
            return
        if name == "extract-failed":
            self.statusBar().showMessage(f"Could not unpack {task.filename}: {task.error}", 12000)
            return
        if name == "verified":
            if task.checksum_result == "ok":
                QMessageBox.information(self, "Verify checksum", f"{task.filename}\n\nChecksum matches.")
            else:
                QMessageBox.warning(self, "Verify checksum", f"{task.filename}\n\n{task.note}")
            return
        if name == "ytdlp-updated":
            self.statusBar().showMessage(f"yt-dlp updated to {task.filename}: newest site support is active", 10000)
            return
        if name == "ytdlp-current":
            self.statusBar().showMessage(f"yt-dlp {task.filename} is up to date", 6000)
            return
        if name == "ytdlp-failed":
            self.statusBar().showMessage(f"yt-dlp update failed: {task.error}", 10000)
            return
        if name == "add-failed":
            QMessageBox.warning(self, "Could not add download", f"{task.url}\n\n{friendly_error(task.error)}")
            return
        if name == "added":
            self._select_task(task.id)
            return
        if name == "synced":
            label = queue_label(task.filename)
            changed = int(task.note or 0)
            self.statusBar().showMessage(
                f"{label}: {changed} file(s) had changed and are downloading again"
                if changed
                else f"{label}: everything is up to date",
                8000,
            )
            return
        if name == "dialup-failed":
            self.statusBar().showMessage(f"Could not open the connection '{task.filename}': {task.error}", 10000)
            return
        if name == "started":
            self._dial_up()
            if self._wants_progress_window(task):
                self.show_progress(task, activate=False)
            return
        if name == "ffmpeg-ready":
            self._refresh_setup_card()
            pending = self._reopen_after_ffmpeg
            self._reopen_after_ffmpeg = ""
            if pending:
                self._show_from_tray()
                self.add_url(pending, kind="media")
            else:
                QMessageBox.information(
                    self, "ffmpeg installed", "ffmpeg is ready. HD video formats are now available."
                )
            return
        if name == "extension-connected":
            self._refresh_setup_card()
            self.statusBar().showMessage(f"Browser extension connected (v{task.filename})", 6000)
            return
        if name == "ffmpeg-failed":
            QMessageBox.warning(self, "ffmpeg", task.error or "could not install ffmpeg")
            return
        if name == Status.COMPLETED.value:
            dlg = self._progress_dialogs.pop(task.id, None)
            open_file = dlg is not None and dlg.open_when_done.isChecked()
            if dlg is not None:
                dlg.close()  # IDM closes the progress window and shows 'Download complete' instead
            self._on_download_complete(task, open_file=open_file)
            return
        if name == Status.ERROR.value and not task.note.startswith("retry"):
            play_sound(self.manager.settings.sound_for("error"), "error")
        if name == Status.ERROR.value and self.tray and self.tray.supportsMessages():
            self.tray.showMessage(
                "Download failed", f"{task.filename}\n{friendly_error(task.error)}", QSystemTrayIcon.MessageIcon.Warning, 6000
            )

    # ------------------------------------------------------------ browser IPC
    def _ipc_from_engine(self, msg: dict) -> dict:
        """Runs on a worker thread: hand the message to the GUI thread and answer right away."""
        self._bridge.ipc.emit(msg)
        return {"ok": True}

    def _on_ipc(self, msg: dict) -> None:
        cmd = msg.get("cmd")
        if cmd == "show":
            self._show_from_tray()
            return
        if cmd == "grab":
            self.show_grabbed_links(str(msg.get("page_url") or ""), msg.get("links") or [])
            return
        if cmd != "add":
            return
        url = str(msg.get("url", "")).strip().strip('"')
        if not link_kind(url):
            return
        headers = {k: v for k, v in (msg.get("headers") or {}).items() if isinstance(k, str) and isinstance(v, str)}
        kind = str(msg.get("kind") or "auto")
        filename = str(msg.get("filename") or "")
        referrer = str(msg.get("referrer") or "")
        if self.capture_new_address(url, headers, filename):
            return
        if self.manager.settings.browser_silent_add and kind in ("download", "file"):
            self.add_silently(url, headers=headers, kind=kind, filename=filename, referrer=referrer)
            return
        self._show_from_tray()
        self.add_url(url, headers=headers, kind=kind, filename=filename, referrer=referrer)

    def add_silently(
        self, url: str, *, headers: dict[str, str] | None = None, kind: str = "download", filename: str = "",
        referrer: str = "",
    ) -> None:  # fmt: skip
        """Settings › 'start files caught in the browser at once': no dialog, default folder."""
        fut = self.manager.add_smart(url, filename=filename or None, headers=headers, referrer=referrer, kind=kind)

        def done(f) -> None:
            try:
                f.result()
            except Exception as exc:  # noqa: BLE001
                self._bridge.engine_event.emit(
                    "add-failed", DownloadTask(url=url, filename="", dest_dir="", error=str(exc))
                )

        fut.add_done_callback(done)
        name = filename or url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        self.statusBar().showMessage(f"Download started from the browser: {name}", 6000)
        if self.tray and self.tray.supportsMessages() and not self.isVisible():
            self.tray.showMessage("Download started", name, QSystemTrayIcon.MessageIcon.Information, 4000)

    # ------------------------------------------------ catching a new address
    def wait_for_new_address(self, task: DownloadTask, open_page: bool = True) -> None:
        """The next file the browser hands over replaces `task`'s expired link (IDM's way of
        refreshing an address) instead of becoming a new download."""
        import time

        page = task.referrer or task.headers.get("Referer", "")
        self._refresh_wait = (task.id, time.monotonic() + 600)
        self.refresh_label.setText(
            f'Waiting for the new link of {task.filename}: start it in your browser · <a href="cancel">cancel</a>'
        )
        self.refresh_label.show()
        if open_page and page.lower().startswith(("http://", "https://")):
            webbrowser.open(page)

    def cancel_address_wait(self) -> None:
        self._refresh_wait = None
        self.refresh_label.hide()

    def capture_new_address(self, url: str, headers: dict[str, str] | None, filename: str = "") -> bool:
        """True when `url` was used as the fresh link of the download that is waiting for one."""
        import time

        if self._refresh_wait is None:
            return False
        task_id, deadline = self._refresh_wait
        task = self.manager.tasks.get(task_id)
        if task is None or time.monotonic() > deadline or not can_refresh_address(task):
            self.cancel_address_wait()
            return False
        if not url.lower().startswith(("http://", "https://")):
            return False
        if filename and Path(filename).suffix.lower() != Path(task.filename).suffix.lower():
            return False  # a different kind of file: an ordinary download, not the one we wait for
        try:
            self.manager.set_task_url(task_id, url, headers).result(5)
        except ValueError:
            return False
        self.manager.start_task(task_id)
        self.cancel_address_wait()
        self._show_from_tray()
        self._select_task(task_id)
        self.statusBar().showMessage(f"New link received: {task.filename} continues where it stopped", 8000)
        return True

    # --------------------------------------------------------- completion
    def _on_download_complete(self, task: DownloadTask, open_file: bool = False) -> None:
        if task.id == getattr(self.manager, "_ffmpeg_task_id", None):
            return  # internal helper download, handled by the ffmpeg flow
        if task.id == getattr(self, "_update_task_id", None):
            self._launch_update(task)
            return
        self._last_completed = task
        self._completed_since_idle = True
        if self.tray and self.tray.supportsMessages():
            self.tray.showMessage(
                "Download complete",
                f"{task.filename}\nClick to open the folder.",
                QSystemTrayIcon.MessageIcon.Information,
                5000,
            )
        play_sound(self.manager.settings.sound_for("complete"), "complete")
        if open_file:
            self._open_task_file(task)  # asked for in the progress window; no dialog on top of it
            return
        if not self.manager.settings.show_complete_dialog:
            return
        dlg = DownloadCompleteDialog(
            task,
            self.theme,
            self.manager.settings,
            on_open=self._open_task_file,
            on_open_folder=self._reveal_task,
            on_dont_show=self._disable_complete_dialog,
            on_open_with=lambda t: _open_with(t.final_path),
            parent=None,
        )
        dlg.setWindowIcon(self.windowIcon())
        self._complete_dialogs = [d for d in self._complete_dialogs if d.isVisible()]
        self._complete_dialogs.append(dlg)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _run_when_done(self) -> None:
        action = self.when_done.currentData()
        if action in (None, "nothing"):
            return
        label = {"exit": "Exit IDM Clone", "sleep": "Sleep", "shutdown": "Shut down"}[action]
        self._show_from_tray()
        dlg = WhenDoneDialog(label, 60, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            self.when_done.setCurrentIndex(0)
            return
        self.when_done.setCurrentIndex(0)
        self.execute_when_done(action)

    def execute_when_done(self, action: str) -> None:
        if action == "exit":
            self._quit()
        elif action == "sleep":
            _system_sleep()
        elif action == "shutdown":
            _system_shutdown()

    def _install_ffmpeg_then_reopen(self, url: str) -> None:
        self._reopen_after_ffmpeg = url
        self.manager.install_ffmpeg()
        self.statusBar().showMessage(
            "Downloading ffmpeg… the video link will reopen with all qualities when it is ready.", 8000
        )

    def _install_ffmpeg_plain(self) -> None:
        self.manager.install_ffmpeg()
        self.statusBar().showMessage(
            "Downloading ffmpeg… it appears in the list and installs itself when finished.", 8000
        )

    def _disable_complete_dialog(self) -> None:
        self.manager.update_settings(replace(self.manager.settings, show_complete_dialog=False))

    def _on_tray_message_clicked(self) -> None:
        if self._last_completed is not None:
            self._reveal_task(self._last_completed)
            self._show_from_tray()

    @staticmethod
    def _open_task_file(task: DownloadTask) -> None:
        if task.final_path.exists():
            _open_path(task.final_path)
        else:
            _open_path(Path(task.dest_dir))

    @staticmethod
    def _reveal_task(task: DownloadTask) -> None:
        if task.final_path.exists():
            _reveal_in_explorer(task.final_path)
        else:
            _open_path(Path(task.dest_dir))

    def _on_clipboard(self) -> None:
        settings = self.manager.settings
        if not settings.watch_clipboard:
            return
        text = QApplication.clipboard().text().strip()
        if text == self._last_clip or not looks_like_url(text):
            return
        self._last_clip = text
        kind = link_kind(text)
        ext = Path(text.split("?")[0].split("#")[0]).suffix.lower().lstrip(".")
        special = kind in ("magnet", "mega", "torrent", "video")
        if ext in DOWNLOADABLE_HINT_EXTS or (special and settings.watch_clipboard_sites):
            self._show_from_tray()
            self.statusBar().showMessage(f"Found a {source_label(text)} on the clipboard", 4000)
            self.add_url(text)

    def _paste_url(self) -> None:
        text = QApplication.clipboard().text().strip()
        lines = [ln.strip() for ln in text.splitlines() if looks_like_url(ln.strip())]
        if len(lines) > 1:
            self.add_url("\n".join(lines))
        elif lines:
            self.add_url(lines[0])
        else:
            self.statusBar().showMessage("Clipboard does not contain a link", 3000)

    # ---------------------------------------------------------- drag & drop
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if self._urls_from_mime(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        urls = self._urls_from_mime(event.mimeData())
        if not urls:
            return
        event.acceptProposedAction()
        if len(urls) == 1:
            self.add_url(urls[0])
        else:
            self.add_url("\n".join(urls))

    @staticmethod
    def _urls_from_mime(mime) -> list[str]:
        found: list[str] = []
        if mime.hasUrls():
            for u in mime.urls():
                if u.scheme() in ("http", "https", "ftp", "magnet"):
                    found.append(u.toString())
                elif u.isLocalFile() and is_torrent_path(u.toLocalFile()):
                    found.append(u.toLocalFile())
        if not found and mime.hasText():
            found = [line.strip() for line in mime.text().splitlines() if link_kind(line.strip())]
        return found

    # ------------------------------------------------------------- actions
    def selected_tasks(self) -> list[DownloadTask]:
        rows = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        tasks = [self.proxy.index(r, 0).data(TaskRole) for r in rows]
        return [t for t in tasks if t is not None]

    def add_url(
        self,
        url: str = "",
        *,
        headers: dict[str, str] | None = None,
        kind: str = "auto",
        filename: str = "",
        referrer: str = "",
    ) -> None:
        if not url:
            clip = QApplication.clipboard().text().strip()
            if looks_like_url(clip):
                url = clip
        dlg = AddDownloadDialog(
            self.manager, self.theme, url, self, headers=headers, kind=kind, filename=filename, referrer=referrer
        )
        dlg.install_ffmpeg_requested.connect(self._install_ffmpeg_then_reopen)
        if dlg.exec() != AddDownloadDialog.DialogCode.Accepted:
            if dlg.chosen_playlist is not None:
                self.open_playlist(dlg.chosen_playlist, headers)
            return
        futures = dlg.submit()
        if len(futures) > 1:
            self.statusBar().showMessage(f"Adding {len(futures)} downloads…", 4000)

        def done(f) -> None:
            try:
                f.result()  # selection happens via the "added" engine event on the GUI thread
            except Exception as exc:  # noqa: BLE001
                self._bridge.engine_event.emit(
                    "add-failed", DownloadTask(url=dlg.url(), filename="", dest_dir="", error=str(exc))
                )

        for fut in futures:
            fut.add_done_callback(done)

    def open_playlist(self, playlist, headers: dict[str, str] | None = None) -> None:
        """Pick videos of a playlist and queue them at one quality."""
        dlg = PlaylistDialog(self.manager, self.theme, playlist, self, headers=headers)
        if dlg.exec() != PlaylistDialog.DialogCode.Accepted:
            return
        count = len(dlg.entries())
        fut = dlg.submit()

        def done(f) -> None:
            try:
                f.result()
            except Exception as exc:  # noqa: BLE001
                self._bridge.engine_event.emit(
                    "add-failed", DownloadTask(url=playlist.url, filename="", dest_dir="", error=str(exc))
                )

        fut.add_done_callback(done)
        self.statusBar().showMessage(f"Adding {count} videos from '{playlist.title}'…", 6000)

    def add_torrent_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Add torrent file", "", "Torrent files (*.torrent)")
        if path:
            self.add_url(path, kind="torrent")

    def save_thumbnail_selected(self) -> None:
        """Download the thumbnail image of the selected video next to it."""
        for t in self.selected_tasks():
            if t.kind != "media" or not t.thumbnail:
                continue
            from ..engine.media import thumbnail_ext

            name = f"{Path(t.filename).stem}.{thumbnail_ext(t.thumbnail)}"
            self.manager.add(t.thumbnail, dest_dir=t.dest_dir, filename=name, connections=1, referrer=t.url)
            self.statusBar().showMessage(f"Saving thumbnail as {name}", 4000)

    def _select_task(self, task_id: str) -> None:
        self.model.refresh()
        row = self.proxy.row_of(task_id)
        if row >= 0:
            self.table.selectRow(row)
            self.table.scrollTo(self.proxy.index(row, 0))

    def resume_selected(self) -> None:
        for t in self.selected_tasks():
            self.manager.start_task(t.id)

    def pause_selected(self) -> None:
        for t in self.selected_tasks():
            self.manager.pause_task(t.id)

    def _toggle_selected(self) -> None:
        for t in self.selected_tasks():
            if t.status in (Status.DOWNLOADING, Status.QUEUED):
                self.manager.pause_task(t.id)
            elif t.status in (Status.PAUSED, Status.ERROR):
                self.manager.start_task(t.id)

    def remove_selected(self, delete_files: bool = False) -> None:
        sel = self.selected_tasks()
        if not sel:
            return
        if delete_files:
            answer = QMessageBox.question(
                self, "Delete files", f"Remove {len(sel)} download(s) from the list AND delete the files?"
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        elif any(t.status == Status.DOWNLOADING for t in sel):
            answer = QMessageBox.question(self, "Remove", f"Stop and remove {len(sel)} download(s) from the list?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        order = [t.id for t in self.manager.snapshot()]
        places = [order.index(t.id) if t.id in order else len(order) for t in sel]
        row = min((self.proxy.row_of(t.id) for t in sel), default=-1)
        for t in sel:
            self.manager.remove_task(t.id, delete_file=delete_files)
        if delete_files:
            self.forget_undo()
        else:
            self._offer_undo(sel, places)
        # Keep the keyboard flowing: the row that slides into the gap becomes the selection.
        QTimer.singleShot(350, lambda: self._select_row_near(row))

    def _select_row_near(self, row: int) -> None:
        if row < 0 or self.selected_tasks() or not self.proxy.rowCount():
            return
        self.table.selectRow(min(row, self.proxy.rowCount() - 1))

    # ------------------------------------------------------------------ undo
    def _offer_undo(self, removed: list[DownloadTask], places: list[int]) -> None:
        import time

        keep = [(t, p) for t, p in zip(removed, places, strict=False) if t.kind != "torrent"]
        if not keep:
            self.forget_undo()
            return
        self._undo = ([t for t, _ in keep], [p for _, p in keep], time.monotonic() + 12)
        what = keep[0][0].filename if len(keep) == 1 else f"{len(keep)} downloads"
        self.undo_label.setText(f'Removed {what} from the list · <a href="undo">Undo</a>')
        self.undo_label.setToolTip("Ctrl+Z. The files on disk were not touched.")
        self.undo_label.show()

    def forget_undo(self) -> None:
        self._undo = None
        self.undo_label.hide()

    def undo_remove(self) -> None:
        """Put the entries removed a moment ago back in the list, where they were."""
        if self._undo is None:
            return
        tasks, places, _deadline = self._undo
        self.forget_undo()
        fut = self.manager.restore_tasks(tasks, places)

        def done(f) -> None:
            if not f.cancelled() and f.exception() is None and f.result():
                self._bridge.engine_event.emit("restored", tasks[0])

        fut.add_done_callback(done)

    def clear_completed(self) -> None:
        fut = self.manager.remove_completed()
        fut.add_done_callback(lambda f: None)
        self.statusBar().showMessage("Finished downloads removed from the list (files kept)", 4000)

    def move_selected(self, where: str) -> None:
        sel = self.selected_tasks()
        order = sel if where in ("top", "up") else list(reversed(sel))
        for t in order:
            self.manager.move_task(t.id, where)

    def copy_link_selected(self) -> None:
        sel = self.selected_tasks()
        if sel:
            QApplication.clipboard().setText("\n".join(t.origin or t.url for t in sel))
            self._last_clip = QApplication.clipboard().text().strip()  # don't re-offer our own copy
            self.statusBar().showMessage("Link copied", 2000)

    def open_file_selected(self) -> None:
        for t in self.selected_tasks()[:1]:
            if t.status == Status.COMPLETED and t.final_path.exists():
                _open_path(t.final_path)
            else:
                _open_path(Path(t.dest_dir))

    def open_folder_selected(self) -> None:
        sel = self.selected_tasks()
        if sel:
            t = sel[0]
            if t.status == Status.COMPLETED and t.final_path.exists():
                _reveal_in_explorer(t.final_path)
            else:
                _open_path(Path(t.dest_dir))
        else:
            _open_path(Path(self.manager.settings.download_dir))

    def open_settings(self, tab: str = "") -> None:
        dlg = SettingsDialog(self.manager.settings, self, manager=self.manager)
        if tab:
            dlg.show_tab(tab)
        if dlg.exec() == SettingsDialog.DialogCode.Accepted:
            new = dlg.result_settings()
            old_theme = self.manager.settings.theme
            from . import winstartup

            if new.start_with_windows != winstartup.is_enabled():
                winstartup.set_enabled(new.start_with_windows)
            from . import protocols

            if new.handle_magnet_links != protocols.is_registered():
                if not protocols.set_registered(new.handle_magnet_links):
                    QMessageBox.warning(self, "Magnet links", "Could not change the magnet link handler.")
            if new.speed_limit_bytes:
                new = replace(new, speed_limiter_kb=max(1, new.speed_limit_bytes // 1024))
            self.manager.update_settings(new).result(5)
            self._rebuild_sidebar()
            self._on_filter_changed(self.sidebar.currentItem())
            if new.theme != old_theme:
                self.set_theme_mode(new.theme)
                for a in self._theme_group.actions():
                    a.setChecked(a.data() == new.theme)
            self._refresh_setup_card()
            self._sync_limiter()

    # ------------------------------------------------------- speed limiter
    def _sync_limiter(self) -> None:
        limit = self.manager.settings.speed_limit_bytes
        self.act_limiter.blockSignals(True)
        self.act_limiter.setChecked(limit > 0)
        self.act_limiter.blockSignals(False)
        self.limiter_label.setText(f"Speed limiter: {fmt_speed(limit)} per download" if limit else "")
        self.limiter_label.setVisible(limit > 0)

    def set_speed_limiter(self, on: bool) -> None:
        """Downloads › Speed limiter › Turn on: caps every download, running ones included."""
        s = self.manager.settings
        limit = max(1, s.speed_limiter_kb) * 1024 if on else 0
        self.manager.update_settings(replace(s, speed_limit_bytes=limit)).result(5)
        self._sync_limiter()
        self.statusBar().showMessage(
            f"Speed limiter on: {fmt_speed(limit)} per download" if on else "Speed limiter off", 4000
        )

    def speed_limiter_settings(self) -> None:
        s = self.manager.settings
        kb, ok = QInputDialog.getInt(
            self, "Speed limiter", "Maximum speed of one download, in KB/s:", s.speed_limiter_kb, 1, 10_000_000
        )
        if not ok:
            return
        limit = kb * 1024 if s.speed_limit_bytes else 0
        self.manager.update_settings(replace(s, speed_limiter_kb=kb, speed_limit_bytes=limit)).result(5)
        self._sync_limiter()

    def _context_menu(self, pos: QPoint) -> None:
        """Right-click on the list, in IDM's order: open, transfer control, remove, properties."""
        sel = self.selected_tasks()
        self._update_actions()
        menu = QMenu(self)
        if sel:
            t = sel[0]
            done = t.status == Status.COMPLETED
            menu.addActions([self.act_open, self.act_open_with, self.act_open_folder])
            menu.addSeparator()
            menu.addActions([self.act_resume, self.act_pause, self.act_redownload, self.act_refresh])
            if not done:
                menu.addAction(self.act_progress)
                self._add_limit_menus(menu, sel)
                to_queue = menu.addMenu("Move to queue")
                current = self.manager.settings.queue_of(t.queue)
                for name in ("", *self.manager.settings.queue_names()):
                    a = to_queue.addAction(queue_label(name), partial(self.set_queue_selected, name))
                    a.setCheckable(True)
                    a.setChecked(name == current)
                to_queue.addSeparator()
                to_queue.addAction("New queue…", self.new_queue_for_selected)
                to_queue.addAction("Edit queues…", self.open_queues)
                queue = menu.addMenu("Position in queue")
                queue.addAction("Move to top", lambda: self.move_selected("top"))
                queue.addAction("Move up", lambda: self.move_selected("up"))
                queue.addAction("Move down", lambda: self.move_selected("down"))
                queue.addAction("Move to bottom", lambda: self.move_selected("bottom"))
            menu.addSeparator()
            menu.addAction("Copy link", self.copy_link_selected)
            if t.kind == "media" and t.thumbnail:
                menu.addAction("Save thumbnail image", self.save_thumbnail_selected)
            if done and t.kind in ("file", "mega"):
                menu.addAction("Verify checksum…", self.verify_checksum_selected)
            if done and t.kind in ("file", "mega") and can_extract(t.final_path):
                menu.addAction("Extract here", self.extract_selected)
            menu.addSeparator()
            menu.addActions([self.act_move, self.act_remove, self.act_remove_files])
            menu.addSeparator()
            menu.addAction(self.act_properties)
        else:
            menu.addActions([self.act_add, self.act_batch, self.act_torrent, self.act_batch_clip, self.act_grabber])
            menu.addSeparator()
            menu.addActions([self.act_start_queue, self.act_stop_all, self.act_clear])
        menu.exec(self.table.viewport().mapToGlobal(pos))

    SPEED_PRESETS = (("Unlimited", 0), ("64 KB/s", 64), ("256 KB/s", 256), ("1 MB/s", 1024), ("5 MB/s", 5120))
    CONNECTION_PRESETS = (1, 2, 4, 8, 16, 32)

    def _add_limit_menus(self, menu: QMenu, sel: list[DownloadTask]) -> None:
        """'Speed limit' and 'Connections' submenus acting on the selection, applied live."""
        t = sel[0]
        speed = menu.addMenu("Speed limit")
        current_kb = t.speed_limit // 1024
        for label, kb in self.SPEED_PRESETS:
            a = speed.addAction(label, partial(self.set_limit_selected, kb * 1024))
            a.setCheckable(True)
            a.setChecked(current_kb == kb)
        speed.addAction("Custom…", self._custom_limit_selected)
        if t.kind in ("file", "mega"):
            conns = menu.addMenu("Connections")
            for n in self.CONNECTION_PRESETS:
                a = conns.addAction(str(n), partial(self.set_connections_selected, n))
                a.setCheckable(True)
                a.setChecked(t.connections == n)

    def verify_checksum_selected(self) -> None:
        from PySide6.QtWidgets import QInputDialog

        sel = [t for t in self.selected_tasks() if t.status == Status.COMPLETED]
        if not sel:
            return
        t = sel[0]
        text, ok = QInputDialog.getText(
            self, "Verify checksum", f"Expected MD5 / SHA-1 / SHA-256 for {t.filename}:", text=t.checksum.split(":")[-1]
        )
        if not ok or not text.strip():
            return
        try:
            self.manager.verify_task(t.id, text)
        except ValueError as exc:
            QMessageBox.warning(self, "Verify checksum", str(exc))
            return
        self.statusBar().showMessage(f"Hashing {t.filename}…", 5000)

    def set_limit_selected(self, bytes_per_sec: int) -> None:
        for t in self.selected_tasks():
            self.manager.set_task_limit(t.id, bytes_per_sec)
        label = "unlimited" if bytes_per_sec <= 0 else fmt_speed(bytes_per_sec)
        self.statusBar().showMessage(f"Speed limit for the selection: {label}", 3000)

    def _custom_limit_selected(self) -> None:
        from PySide6.QtWidgets import QInputDialog

        sel = self.selected_tasks()
        if not sel:
            return
        kb, ok = QInputDialog.getInt(
            self,
            "Speed limit",
            "KB/s for the selected download(s), 0 = unlimited:",
            sel[0].speed_limit // 1024,
            0,
            10_000_000,
        )
        if ok:
            self.set_limit_selected(kb * 1024)

    def set_connections_selected(self, n: int) -> None:
        for t in self.selected_tasks():
            if t.kind in ("file", "mega"):
                self.manager.set_task_connections(t.id, n)
        self.statusBar().showMessage(f"Connections for the selection: {n}", 3000)

    # ------------------------------------------------------ progress windows
    def _wants_progress_window(self, task: DownloadTask) -> bool:
        """Open one automatically when a download starts, unless that would be a nuisance."""
        if not self.manager.settings.show_progress_dialog or not self.isVisible() or self.isMinimized():
            return False
        if task.id in (getattr(self.manager, "_ffmpeg_task_id", None), getattr(self, "_update_task_id", None)):
            return False
        shown = sum(1 for d in self._progress_dialogs.values() if d.isVisible())
        return shown < MAX_AUTO_PROGRESS

    def show_progress(self, task: DownloadTask, activate: bool = True) -> DownloadProgressDialog:
        dlg = self._progress_dialogs.get(task.id)
        if dlg is None or not dlg.isVisible():
            others = sum(1 for d in self._progress_dialogs.values() if d.isVisible())
            dlg = DownloadProgressDialog(
                task,
                self.manager,
                self.theme,
                when_done=self.when_done,
                on_complete_dialog_toggled=self._set_complete_dialog,
            )
            dlg.setWindowIcon(self.windowIcon())
            self._progress_dialogs[task.id] = dlg
            dlg.show()
            if others:
                dlg.move(dlg.pos() + QPoint(28 * others, 28 * others))  # cascade instead of stacking exactly
        if activate:
            dlg.showNormal()
            dlg.raise_()
            dlg.activateWindow()
        return dlg

    def show_progress_selected(self) -> None:
        for t in self.selected_tasks()[:MAX_AUTO_PROGRESS]:
            if t.status != Status.COMPLETED:
                self.show_progress(t)

    def activate_selected(self) -> None:
        """Double-click / Enter: a finished download opens its file, an unfinished one its progress window."""
        sel = self.selected_tasks()
        if not sel:
            return
        if sel[0].status == Status.COMPLETED:
            self.open_file_selected()
        else:
            self.show_progress(sel[0])

    def _set_complete_dialog(self, shown: bool) -> None:
        self.manager.update_settings(replace(self.manager.settings, show_complete_dialog=shown))

    # ------------------------------------------------------------ IDM extras
    def properties_selected(self) -> None:
        sel = self.selected_tasks()
        if sel:
            PropertiesDialog(
                sel[0],
                self.manager,
                self.theme,
                on_open=self._open_task_file,
                on_open_folder=self._reveal_task,
                parent=self,
            ).exec()

    def open_with_selected(self) -> None:
        for t in self.selected_tasks()[:1]:
            if t.status == Status.COMPLETED and t.final_path.exists():
                _open_with(t.final_path)

    def redownload_selected(self) -> None:
        sel = [t for t in self.selected_tasks() if t.kind in ("file", "mega")]
        if not sel:
            return
        names = sel[0].filename if len(sel) == 1 else f"{len(sel)} downloads"
        partial_data = any(t.downloaded and t.status != Status.COMPLETED for t in sel)
        text = f"Download {names} again from the beginning?"
        if partial_data:
            text += "\n\nWhat has been downloaded so far is discarded."
        if QMessageBox.question(self, "Redownload", text) != QMessageBox.StandardButton.Yes:
            return
        for t in sel:
            self.manager.redownload(t.id)

    def refresh_address_selected(self) -> None:
        sel = [t for t in self.selected_tasks() if can_refresh_address(t)]
        if not sel:
            return
        t = sel[0]
        clip = QApplication.clipboard().text().strip()
        suggestion = clip if looks_like_url(clip) and not clip.lower().startswith("magnet:") else t.url
        dlg = RefreshAddressDialog(t, suggestion, self)
        if dlg.exec() != RefreshAddressDialog.DialogCode.Accepted:
            return
        if dlg.from_browser:
            self.wait_for_new_address(t)
            return
        url = dlg.url()
        if not url or url == t.url:
            return
        try:
            self.manager.set_task_url(t.id, url).result(5)
        except ValueError as exc:
            QMessageBox.warning(self, "Refresh download address", str(exc))
            return
        self.statusBar().showMessage("Address updated. Press Resume to continue the download.", 6000)

    # ------------------------------------------------------------ dial-up
    def _dial_up(self) -> None:
        """Open the chosen dial-up / VPN connection when a download starts (off the GUI thread:
        `rasdial` can take a while)."""
        import threading
        import time

        entry = self.manager.settings.dialup_entry
        if not entry or time.monotonic() - self._dialup_checked < 60:
            return
        self._dialup_checked = time.monotonic()

        def work() -> None:
            from . import dialup

            ok, message = dialup.connect(entry)
            if not ok:
                self._bridge.engine_event.emit(
                    "dialup-failed", DownloadTask(url="", filename=entry, dest_dir="", error=message)
                )

        threading.Thread(target=work, name="idm-dialup", daemon=True).start()

    def _hang_up(self) -> None:
        import threading

        settings = self.manager.settings
        if not settings.dialup_entry or not settings.dialup_hangup:
            return

        def work() -> None:
            from . import dialup

            dialup.disconnect(settings.dialup_entry)

        self._dialup_checked = 0.0
        threading.Thread(target=work, name="idm-hangup", daemon=True).start()

    # ---------------------------------------------------------------- queues
    def sync_now(self) -> None:
        settings = self.manager.settings
        current = self.current_queue()
        syncing = [n for n in settings.queue_names() if settings.queue_spec(n).sync_hours > 0]
        chosen = [current] if current else syncing
        if not chosen:
            self.statusBar().showMessage(
                "No synchronisation queue yet: in the Scheduler, give a queue a 'check for changed files' interval",
                9000,
            )
            return
        for name in chosen:
            self.manager.sync_queue(name)
        self.statusBar().showMessage("Comparing with the server…", 4000)

    def _apply_settings(self, new) -> None:
        self.manager.update_settings(new).result(5)
        self._rebuild_sidebar()
        self._on_filter_changed(self.sidebar.currentItem())

    def open_queues(self) -> None:
        """The Scheduler: every queue with its time window and number of simultaneous files."""
        dlg = QueuesDialog(self.manager.settings, self, select=self.current_queue() or "")
        if dlg.exec() == QueuesDialog.DialogCode.Accepted:
            self._apply_settings(dlg.result_settings())

    def start_queue(self) -> None:
        queue = self.current_queue()
        self.manager.start_all(queue)
        note = self.manager.schedule_note(queue or "")
        label = queue_label(queue) if queue is not None else "Queue"
        waits = f": waiting for the scheduler, {note}" if note.startswith("starts") else ""
        self.statusBar().showMessage(f"{label} started{waits}", 5000)

    def stop_queue(self) -> None:
        queue = self.current_queue()
        self.manager.pause_queued(queue)
        label = queue_label(queue) if queue is not None else "Queue"
        self.statusBar().showMessage(f"{label} stopped: running downloads finish, nothing new starts", 5000)

    def set_queue_selected(self, name: str) -> None:
        sel = [t for t in self.selected_tasks() if t.status != Status.COMPLETED]
        if sel:
            self.manager.set_task_queue([t.id for t in sel], name).result(5)
            self.statusBar().showMessage(f"{len(sel)} download(s) moved to {queue_label(name)}", 4000)

    def new_queue_for_selected(self) -> None:
        name, ok = QInputDialog.getText(self, "New queue", "Name of the new queue:")
        if not ok:
            return
        self.create_queue(name, move_selection=True)

    def create_queue(self, name: str, move_selection: bool = False) -> bool:
        settings = self.manager.settings
        name = name.strip()
        problem = valid_queue_name(name, settings.queue_names())
        if problem:
            QMessageBox.warning(self, "New queue", problem)
            return False
        ids = [t.id for t in self.selected_tasks() if t.status != Status.COMPLETED] if move_selection else []
        self._apply_settings(replace(settings, queues=[*settings.queues, {"name": name}]))
        if ids:
            self.manager.set_task_queue(ids, name).result(5)
        self.statusBar().showMessage(f"Queue '{name}' created. Set its hours with the Scheduler button.", 6000)
        return True

    def extract_selected(self) -> None:
        """Unpack the selected finished archives into folders beside them."""
        done = [t for t in self.selected_tasks() if t.status == Status.COMPLETED and can_extract(t.final_path)]
        for t in done:
            self.manager.extract_task(t.id).add_done_callback(lambda f: f.exception())  # reported by an event
        if done:
            self.statusBar().showMessage(f"Unpacking {done[0].filename}…", 5000)

    # ---------------------------------------------------------- move / rename
    def relocate_selected(self) -> None:
        sel = self.selected_tasks()
        if not sel:
            return
        t = sel[0]
        path, _ = QFileDialog.getSaveFileName(self, "Move / rename", str(t.final_path), "All files (*)")
        if path:
            self.relocate_task(t, path)

    def relocate_task(self, task: DownloadTask, path: str) -> None:
        """Move in the background: a large file going to another drive takes a while, and the
        window must stay usable meanwhile. The outcome arrives as a 'moved' / 'move-failed' event."""
        name = task.filename
        self.statusBar().showMessage(f"Moving {name}…", 0)
        fut = self.manager.relocate_task(task.id, path)

        def done(f) -> None:
            exc = None if f.cancelled() else f.exception()
            if exc is None:
                self._bridge.engine_event.emit("moved", task)
            else:
                self._bridge.engine_event.emit(
                    "move-failed", DownloadTask(url=task.url, filename=name, dest_dir=task.dest_dir, error=str(exc))
                )

        fut.add_done_callback(done)

    # ------------------------------------------------------------ site grabber
    def run_grabber(self, url: str = "") -> None:
        if not url:
            clip = QApplication.clipboard().text().strip()
            if looks_like_url(clip) and link_kind(clip) == "url":
                url = clip
        self._run_grabber_dialog(SiteGrabberDialog(self.manager, self.theme, url, self))

    def _run_grabber_dialog(self, dlg: SiteGrabberDialog) -> None:
        if dlg.exec() != SiteGrabberDialog.DialogCode.Accepted:
            return
        urls = dlg.urls()
        if urls:
            self.add_url("\n".join(urls) + ("\n" if len(urls) == 1 else ""))

    def show_grabbed_links(self, page_url: str, raw_links: list) -> None:
        """'Download all links with IDM Clone' in the browser: the extension collected the links
        of the page (or of the selection); offer them in the grabber list."""
        from ..engine.grabber import link_from

        links = []
        seen: set[str] = set()
        for raw in raw_links[:5000]:
            if not isinstance(raw, dict):
                continue
            link = link_from(
                str(raw.get("url") or ""), str(raw.get("text") or ""), str(raw.get("tag") or "a"), page_url
            )
            if link is not None and link.url not in seen:
                seen.add(link.url)
                links.append(link)
        self._show_from_tray()
        if not links:
            self.statusBar().showMessage("The browser found no links to download on that page", 6000)
            return
        self._run_grabber_dialog(SiteGrabberDialog(self.manager, self.theme, page_url, self, links=links))

    # ------------------------------------------------------------ drop target
    def set_drop_target_visible(self, shown: bool) -> None:
        if shown and self.drop_target is None:
            target = DropTarget(self._urls_from_mime, QColor(BLUE))
            target.dropped.connect(self._on_target_drop)
            target.activated.connect(self._show_from_tray)
            target.add_requested.connect(lambda: (self._show_from_tray(), self.add_url()))
            target.hide_requested.connect(lambda: self.act_drop_target.setChecked(False))
            self.drop_target = target
        if self.drop_target is not None:
            self.drop_target.setVisible(shown)

    def _on_target_drop(self, urls: list) -> None:
        self._show_from_tray()
        links = [str(u) for u in urls]
        self.add_url(links[0] if len(links) == 1 else "\n".join(links))

    def add_batch(self) -> None:
        clip = QApplication.clipboard().text().strip()
        dlg = BatchDownloadDialog(clip if looks_like_url(clip) and "*" in clip else "", self)
        if dlg.exec() != BatchDownloadDialog.DialogCode.Accepted:
            return
        urls = dlg.urls()
        if urls:
            self.add_url("\n".join(urls) + ("\n" if len(urls) == 1 else ""))

    def export_links(self) -> None:
        shown = (self.proxy.task_at(r) for r in range(self.proxy.rowCount()))
        tasks = self.selected_tasks() or [t for t in shown if t is not None]
        links = [t.origin or t.url for t in tasks]
        referrers = {t.origin or t.url: t.referrer for t in tasks}
        if not links:
            self.statusBar().showMessage("Nothing to export", 3000)
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export links", "downloads.txt", "Text files (*.txt);;IDM export files (*.ef2)"
        )
        if not path:
            return
        try:
            if path.lower().endswith(".ef2"):  # readable by Internet Download Manager itself
                Path(path).write_bytes(to_ef2([(u, referrers.get(u, "")) for u in links]).encode("utf-8"))
            else:
                Path(path).write_text("\n".join(links) + "\n", "utf-8")
        except OSError as exc:
            QMessageBox.warning(self, "Export links", f"Could not write the file:\n{exc}")
            return
        self.statusBar().showMessage(f"{len(links)} link(s) written to {path}", 6000)

    def import_links(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import links", "", "Link lists (*.txt *.ef2);;IDM export files (*.ef2);;All files (*)"
        )
        if not path:
            return
        try:
            text = Path(path).read_text("utf-8", errors="replace")
        except OSError as exc:
            QMessageBox.warning(self, "Import links", f"Could not read the file:\n{exc}")
            return
        if looks_like_ef2(text):
            links = parse_ef2(text)
        else:
            links = [ln.strip() for ln in text.splitlines() if link_kind(ln.strip())]
        if not links:
            QMessageBox.information(self, "Import links", "No download links were found in that file.")
            return
        self.add_url("\n".join(links) + ("\n" if len(links) == 1 else ""))

    # ----------------------------------------------------------- lifecycle
    def _show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _quit(self) -> None:
        self._really_quit = True
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        really = getattr(self, "_really_quit", False)
        self._save_ui_state()
        if self.tray and not really and any(t.status == Status.DOWNLOADING for t in self.manager.snapshot()):
            self.hide()
            self.tray.showMessage(
                "Still downloading", "IDM Clone keeps running in the tray. Right-click the icon to quit."
            )
            event.ignore()
            return
        self._timer.stop()
        self._fast_timer.stop()
        self._taskbar.set(self, None)
        for d in (*self._complete_dialogs, *self._progress_dialogs.values()):
            d.close()
        if self.drop_target is not None:
            self.drop_target.close()
        self.manager.on_event = None
        self.manager.stop()
        if self.tray:
            self.tray.hide()
        event.accept()
        QApplication.quit()


def _open_path(path: Path) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except OSError:
        pass


def play_sound(value: str, event: str = "complete") -> None:
    """value: '' (silent), 'default' (a Windows sound that fits the event) or a .wav path."""
    if not value:
        return
    try:
        if sys.platform != "win32":
            QApplication.beep()
            return
        import winsound

        if value == "default":
            kind = {"error": winsound.MB_ICONHAND, "all_done": winsound.MB_ICONEXCLAMATION}.get(
                event, winsound.MB_ICONASTERISK
            )
            winsound.MessageBeep(kind)
        else:
            winsound.PlaySound(value, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception:  # noqa: BLE001 - a sound is never worth an error
        pass


def _open_with(path: Path) -> None:
    """Windows' 'How do you want to open this file?' chooser."""
    if sys.platform == "win32":
        try:
            subprocess.Popen(["rundll32.exe", "shell32.dll,OpenAs_RunDLL", str(path)])
        except OSError:
            pass
    else:
        _open_path(path)


def _reveal_in_explorer(path: Path) -> None:
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", str(path)])
    else:
        _open_path(path.parent)


def _system_sleep() -> None:
    try:
        if sys.platform == "win32":
            subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
        elif sys.platform == "darwin":
            subprocess.Popen(["pmset", "sleepnow"])
        else:
            subprocess.Popen(["systemctl", "suspend"])
    except OSError:
        pass


def _system_shutdown() -> None:
    try:
        if sys.platform == "win32":
            subprocess.Popen(["shutdown", "/s", "/t", "10"])
        elif sys.platform == "darwin":
            subprocess.Popen(["osascript", "-e", 'tell app "System Events" to shut down'])
        else:
            subprocess.Popen(["systemctl", "poweroff"])
    except OSError:
        pass
