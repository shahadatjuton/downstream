"""Settings dialog."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from ..engine import Settings, find_ffmpeg

DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
SOUND_EVENTS = (
    ("complete", "A download has finished"),
    ("error", "A download has failed"),
    ("all_done", "All downloads have finished"),
)


def _qtime(hhmm: str, fallback: str) -> QTime:
    t = QTime.fromString(hhmm, "HH:mm")
    return t if t.isValid() else QTime.fromString(fallback, "HH:mm")


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent: QWidget | None = None, manager=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(900)  # ten tabs have to fit without scrolling
        self.resize(940, 640)
        self._original = settings
        self._manager = manager

        tabs = QTabWidget()
        self.tabs = tabs

        # --- General
        general = QWidget()
        form = QFormLayout(general)
        self.dir_edit = QLineEdit(settings.download_dir)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.dir_edit)
        row.addWidget(browse)
        form.addRow("Download folder:", row)

        self.use_categories = QCheckBox("Sort downloads into category sub-folders")
        self.use_categories.setChecked(settings.use_categories)
        form.addRow("", self.use_categories)

        self.watch_clipboard = QCheckBox("Offer to download URLs copied to the clipboard")
        self.watch_clipboard.setChecked(settings.watch_clipboard)
        form.addRow("", self.watch_clipboard)

        self.watch_sites = QCheckBox("…including video pages, magnet and MEGA links")
        self.watch_sites.setChecked(settings.watch_clipboard_sites)
        self.watch_sites.setStyleSheet("margin-left: 26px")
        self.watch_sites.setEnabled(settings.watch_clipboard)
        self.watch_clipboard.toggled.connect(self.watch_sites.setEnabled)
        form.addRow("", self.watch_sites)

        self.show_complete = QCheckBox("Show a 'Download complete' popup with Open / Open folder buttons")
        self.show_complete.setChecked(settings.show_complete_dialog)
        form.addRow("", self.show_complete)

        self.prefetch = QCheckBox("Start downloading at once, while the download dialog is still open")
        self.prefetch.setChecked(settings.prefetch_while_asking)
        self.prefetch.setToolTip(
            "By the time you have chosen the folder, part of the file is already there. "
            "Cancel in the dialog throws that part away."
        )
        form.addRow("", self.prefetch)

        self.show_progress = QCheckBox("Open a progress window when a download starts")
        self.show_progress.setChecked(settings.show_progress_dialog)
        self.show_progress.setToolTip(
            "Status, transfer rate, time left and the progress of every connection. "
            "Double-click an unfinished download to open it at any time."
        )
        form.addRow("", self.show_progress)

        self.silent_add = QCheckBox("Start files caught in the browser at once, without the download dialog")
        self.silent_add.setChecked(settings.browser_silent_add)
        self.silent_add.setToolTip(
            "They go to the folder of their category. Video pages still ask, because the quality has to be chosen."
        )
        form.addRow("", self.silent_add)

        self.auto_extract = QCheckBox("Unpack finished archives (zip, tar, 7z, rar) into a folder beside them")
        self.auto_extract.setChecked(settings.auto_extract)
        self.auto_extract.setToolTip(
            "7z and rar need 7-Zip or WinRAR to be installed. Right-click › Extract here does it by hand."
        )
        form.addRow("", self.auto_extract)
        self.auto_extract_delete = QCheckBox("…and delete the archive afterwards")
        self.auto_extract_delete.setChecked(settings.auto_extract_delete)
        self.auto_extract_delete.setStyleSheet("margin-left: 26px")
        self.auto_extract_delete.setEnabled(settings.auto_extract)
        self.auto_extract.toggled.connect(self.auto_extract_delete.setEnabled)
        form.addRow("", self.auto_extract_delete)

        self.auto_resume = QCheckBox("Resume downloads that were interrupted by a crash or shutdown")
        self.auto_resume.setChecked(settings.auto_resume)
        form.addRow("", self.auto_resume)

        self.history_limit = QSpinBox()
        self.history_limit.setRange(0, 100_000)
        self.history_limit.setSpecialValueText("Keep all")
        self.history_limit.setSuffix(" most recent")
        self.history_limit.setValue(settings.history_limit)
        self.history_limit.setFixedWidth(160)
        self.history_limit.setToolTip("Older finished downloads leave the list automatically; the files stay")
        form.addRow("Finished downloads kept:", self.history_limit)

        from ..engine.settings import app_data_dir, portable_root

        data_note = QLabel(
            f"Data folder:\n{app_data_dir()}"  # own line: a path must not wrap right after 'C:'
            + ("  ·  portable mode (portable.txt found next to the app)" if portable_root() else "")
        )
        data_note.setObjectName("muted")
        data_note.setWordWrap(True)
        data_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("", data_note)

        from . import winstartup

        self.start_with_windows = QCheckBox("Start IDM Clone when I sign in to Windows")
        self.start_with_windows.setChecked(winstartup.is_enabled() or settings.start_with_windows)
        form.addRow("", self.start_with_windows)
        self.start_minimized = QCheckBox("Start minimised to the tray")
        self.start_minimized.setChecked(settings.start_minimized)
        form.addRow("", self.start_minimized)
        self.check_updates = QCheckBox("Check for a newer version at startup")
        self.check_updates.setChecked(settings.check_updates)
        form.addRow("", self.check_updates)

        self.theme_box = QComboBox()
        for label, value in (("Follow Windows", "auto"), ("Light", "light"), ("Dark", "dark")):
            self.theme_box.addItem(label, value)
        self.theme_box.setCurrentIndex(max(0, self.theme_box.findData(settings.theme)))
        self.theme_box.setFixedWidth(200)
        form.addRow("Appearance:", self.theme_box)
        self.on_complete = QLineEdit(settings.on_complete_command)
        self.on_complete.setPlaceholderText(
            r'e.g. "%ProgramFiles%\Windows Defender\MpCmdRun.exe" -Scan -ScanType 3 -File "{file}"'
        )
        self.on_complete.setToolTip(
            "A program started for every finished file, for example a virus scanner. {file} is replaced "
            "by the path of the file (it is added at the end if you leave it out). Leave empty for none."
        )
        form.addRow("Run after each download:", self.on_complete)
        tabs.addTab(general, "General")

        # --- Connection
        conn = QWidget()
        form = QFormLayout(conn)
        self.connections = QSpinBox()
        self.connections.setRange(1, 32)
        self.connections.setValue(settings.connections_per_download)
        self.connections.setFixedWidth(160)
        form.addRow("Connections per download:", self.connections)

        self.concurrent = QSpinBox()
        self.concurrent.setRange(1, 20)
        self.concurrent.setValue(settings.max_concurrent_downloads)
        self.concurrent.setFixedWidth(160)
        form.addRow("Simultaneous downloads:", self.concurrent)

        self.retries = QSpinBox()
        self.retries.setRange(0, 50)
        self.retries.setValue(settings.max_retries)
        self.retries.setFixedWidth(160)
        form.addRow("Retries per segment:", self.retries)

        self.auto_retry = QSpinBox()
        self.auto_retry.setRange(0, 100)
        self.auto_retry.setSpecialValueText("Never")
        self.auto_retry.setSuffix(" times")
        self.auto_retry.setValue(settings.auto_retry_count)
        self.auto_retry.setFixedWidth(160)
        self.auto_retry.setToolTip(
            "A download that fails on a network or server error is started again by itself. "
            "Missing files, refused logins and full disks are not retried."
        )
        self.auto_retry_delay = QSpinBox()
        self.auto_retry_delay.setRange(1, 3600)
        self.auto_retry_delay.setSuffix(" s apart")
        self.auto_retry_delay.setValue(int(settings.auto_retry_delay))
        self.auto_retry_delay.setFixedWidth(120)
        retry_row = QHBoxLayout()
        retry_row.addWidget(self.auto_retry)
        retry_row.addWidget(self.auto_retry_delay)
        retry_row.addStretch(1)
        form.addRow("Retry failed downloads:", retry_row)

        self.speed_limit = QSpinBox()
        self.speed_limit.setRange(0, 1_000_000)
        self.speed_limit.setSuffix(" KB/s")
        self.speed_limit.setSpecialValueText("Unlimited")
        self.speed_limit.setValue(settings.speed_limit_bytes // 1024)
        self.speed_limit.setFixedWidth(160)
        form.addRow("Speed limit per download:", self.speed_limit)

        self.quota_enabled = QCheckBox("Download at most")
        self.quota_enabled.setChecked(settings.quota_enabled)
        self.quota_enabled.setToolTip(
            "For connections with a traffic allowance (fair access policy). When the amount is used up, "
            "downloads wait and continue by themselves as soon as the time window has moved on."
        )
        self.quota_mb = QSpinBox()
        self.quota_mb.setRange(1, 10_000_000)
        self.quota_mb.setSuffix(" MB")
        self.quota_mb.setValue(settings.quota_mb)
        self.quota_mb.setFixedWidth(130)
        self.quota_hours = QSpinBox()
        self.quota_hours.setRange(1, 24 * 31)
        self.quota_hours.setPrefix("every ")
        self.quota_hours.setSuffix(" h")
        self.quota_hours.setValue(settings.quota_hours)
        self.quota_hours.setFixedWidth(130)
        for spin in (self.quota_mb, self.quota_hours):
            spin.setEnabled(settings.quota_enabled)
            self.quota_enabled.toggled.connect(spin.setEnabled)
        quota_row = QHBoxLayout()
        quota_row.addWidget(self.quota_enabled)
        quota_row.addWidget(self.quota_mb)
        quota_row.addWidget(self.quota_hours)
        quota_row.addStretch(1)
        form.addRow("Download limits:", quota_row)

        self.proxy = QLineEdit(settings.proxy)
        self.proxy.setPlaceholderText("http://host:port  or  socks5://user:password@host:1080  (blank = system proxy)")
        self.proxy.setToolTip(
            "An HTTP proxy, or a SOCKS proxy (socks5://, socks5h://, socks4://). "
            "A SOCKS proxy carries every connection; FTP downloads always connect directly."
        )
        form.addRow("Proxy:", self.proxy)
        self.proxy_https = QLineEdit(settings.proxy_https)
        self.proxy_https.setPlaceholderText("another HTTP proxy for https:// links (blank = the one above)")
        form.addRow("Proxy for https:", self.proxy_https)

        from . import dialup

        self.dialup = QComboBox()
        self.dialup.addItem("None", "")
        entries = dialup.list_entries()
        if settings.dialup_entry and settings.dialup_entry not in entries:
            entries.append(settings.dialup_entry)
        for entry in entries:
            self.dialup.addItem(entry, entry)
        self.dialup.setCurrentIndex(max(0, self.dialup.findData(settings.dialup_entry)))
        self.dialup.setMinimumWidth(200)
        self.dialup.setToolTip(
            "A dial-up or VPN connection set up in Windows. It is opened with its saved login when a download starts."
        )
        self.dialup_hangup = QCheckBox("Disconnect when all downloads have finished")
        self.dialup_hangup.setChecked(settings.dialup_hangup)
        dial_row = QHBoxLayout()
        dial_row.addWidget(self.dialup)
        dial_row.addWidget(self.dialup_hangup)
        dial_row.addStretch(1)
        form.addRow("Dial-up / VPN:", dial_row)

        self.user_agent = QLineEdit(settings.user_agent)
        form.addRow("User-Agent:", self.user_agent)

        self.logins = QListWidget()
        self.logins.setObjectName("plain")
        self.logins.setFixedHeight(84)
        self.logins.setToolTip("Sites you logged in to from the Add dialog; passwords are stored encrypted")
        if manager is not None:
            self.logins.addItems(manager.credentials.hosts())
        forget = QPushButton("Forget selected")
        forget.setAutoDefault(False)
        forget.clicked.connect(self._forget_login)
        add_login = QPushButton("Add…")
        add_login.setAutoDefault(False)
        add_login.setEnabled(manager is not None)
        add_login.setToolTip("Store a user name and password for a site (HTTP or FTP) before you need it")
        add_login.clicked.connect(self._add_login)
        login_buttons = QVBoxLayout()
        login_buttons.addWidget(add_login)
        login_buttons.addWidget(forget)
        login_buttons.addStretch(1)
        logins_row = QHBoxLayout()
        logins_row.addWidget(self.logins, 1)
        logins_row.addLayout(login_buttons)
        form.addRow("Saved logins:", logins_row)
        tabs.addTab(conn, "Connection")

        # --- Scheduler
        sched = QWidget()
        form = QFormLayout(sched)
        self.schedule_enabled = QCheckBox("Only run queued downloads inside this time window")
        self.schedule_enabled.setChecked(settings.schedule_enabled)
        form.addRow("", self.schedule_enabled)
        self.schedule_start = QTimeEdit(_qtime(settings.schedule_start, "23:00"))
        self.schedule_start.setDisplayFormat("HH:mm")
        self.schedule_start.setFixedWidth(100)
        form.addRow("Start downloading at:", self.schedule_start)
        self.schedule_stop = QTimeEdit(_qtime(settings.schedule_stop, "07:00"))
        self.schedule_stop.setDisplayFormat("HH:mm")
        self.schedule_stop.setFixedWidth(100)
        form.addRow("Stop downloading at:", self.schedule_stop)
        days_row = QHBoxLayout()
        self.schedule_days: list[QCheckBox] = []
        for i, name in enumerate(DAY_NAMES):
            cb = QCheckBox(name)
            cb.setChecked(i in settings.schedule_days)
            self.schedule_days.append(cb)
            days_row.addWidget(cb)
        days_row.addStretch(1)
        form.addRow("On:", days_row)
        sched_note = QLabel(
            "A stop time earlier than the start time runs past midnight (23:00 to 07:00). "
            "Downloads running when the window closes are paused and continue automatically when it "
            "opens again; paused downloads are never started by the scheduler. Combine with "
            "'When done' in the status bar to shut down afterwards."
        )
        sched_note.setObjectName("muted")
        sched_note.setWordWrap(True)
        form.addRow("", sched_note)
        for w in (self.schedule_start, self.schedule_stop, *self.schedule_days):
            w.setEnabled(settings.schedule_enabled)
            self.schedule_enabled.toggled.connect(w.setEnabled)
        tabs.addTab(sched, "Scheduler")

        # --- Video
        video = QWidget()
        form = QFormLayout(video)
        self.ffmpeg = QLineEdit(settings.ffmpeg_path)
        self.ffmpeg.setPlaceholderText("auto-detect (PATH, %LOCALAPPDATA%\\ffmpeg\\bin, next to the app)")
        ff_browse = QPushButton("Browse…")
        ff_browse.setAutoDefault(False)
        ff_browse.clicked.connect(self._browse_ffmpeg)
        ff_row = QHBoxLayout()
        ff_row.addWidget(self.ffmpeg)
        ff_row.addWidget(ff_browse)
        form.addRow("ffmpeg:", ff_row)
        found = find_ffmpeg(settings.ffmpeg_path)
        from ..engine.media import FFMPEG_BLOCKED_HINT, blocked_ffmpeg

        blocked = None if found else blocked_ffmpeg(settings.ffmpeg_path)
        status = QLabel(
            f"Found: {found}"
            if found
            else f"Blocked: {blocked}\n{FFMPEG_BLOCKED_HINT}"
            if blocked
            else "Not found. Without ffmpeg only progressive formats (usually up to 720p) and audio-only "
            "are offered. Get a build from https://www.gyan.dev/ffmpeg/builds/ and point this field at ffmpeg.exe."
        )
        status.setObjectName("muted")
        status.setWordWrap(True)
        form.addRow("", status)
        if not found:
            get_btn = QPushButton("Download ffmpeg automatically (~90 MB)")
            get_btn.setAutoDefault(False)
            get_btn.setToolTip(
                "Fetches the gyan.dev release build (one Windows allows under Smart App Control) into the app data folder"
            )
            get_btn.clicked.connect(self._download_ffmpeg)
            form.addRow("", get_btn)

        from ..engine.ytdlp_update import current_version

        ver, managed = current_version()
        self.ytdlp_label = QLabel(
            f"yt-dlp {ver or 'unknown'} ({'downloaded update' if managed else 'bundled with the app'})"
        )
        self.ytdlp_label.setObjectName("muted")
        form.addRow("Site support:", self.ytdlp_label)
        self.ytdlp_auto = QCheckBox("Keep yt-dlp up to date automatically (checked once at startup)")
        self.ytdlp_auto.setChecked(settings.ytdlp_auto_update)
        self.ytdlp_auto.setToolTip(
            "Video sites change often; yt-dlp fixes follow within days. The newest release is fetched "
            "into the app data folder and used instead of the copy built into the app."
        )
        form.addRow("", self.ytdlp_auto)
        self.ytdlp_btn = QPushButton("Update yt-dlp now")
        self.ytdlp_btn.setAutoDefault(False)
        self.ytdlp_btn.setEnabled(manager is not None)
        self.ytdlp_btn.clicked.connect(self._update_ytdlp)
        form.addRow("", self.ytdlp_btn)
        self.embed_metadata = QCheckBox("Write the title, uploader and date into downloaded videos")
        self.embed_metadata.setChecked(settings.embed_metadata)
        self.embed_thumbnail = QCheckBox("Embed the thumbnail as cover art")
        self.embed_thumbnail.setChecked(settings.embed_thumbnail)
        for box in (self.embed_metadata, self.embed_thumbnail):
            box.setToolTip("Needs ffmpeg. Applies to videos and audio fetched from web pages.")
            form.addRow("", box)
        tabs.addTab(video, "Video")

        # --- Torrents
        torrents = QWidget()
        form = QFormLayout(torrents)
        self.torrent_port = QSpinBox()
        self.torrent_port.setRange(0, 65535)
        self.torrent_port.setSpecialValueText("Random")
        self.torrent_port.setValue(settings.torrent_port)
        self.torrent_port.setFixedWidth(160)
        self.torrent_port.setToolTip("Port for incoming peer connections; UPnP / NAT-PMP mapping is attempted")
        form.addRow("Listening port:", self.torrent_port)

        self.torrent_seed = QCheckBox("Keep seeding finished torrents while IDM Clone is running")
        self.torrent_seed.setChecked(settings.torrent_seed)
        form.addRow("", self.torrent_seed)

        self.torrent_upload = QSpinBox()
        self.torrent_upload.setRange(0, 1_000_000)
        self.torrent_upload.setSuffix(" KB/s")
        self.torrent_upload.setSpecialValueText("Unlimited")
        self.torrent_upload.setValue(settings.torrent_upload_limit_kb)
        self.torrent_upload.setFixedWidth(160)
        form.addRow("Upload limit:", self.torrent_upload)

        self.torrent_conns = QSpinBox()
        self.torrent_conns.setRange(10, 2000)
        self.torrent_conns.setValue(settings.torrent_max_connections)
        self.torrent_conns.setFixedWidth(160)
        form.addRow("Max peer connections:", self.torrent_conns)

        self.trackers = QPlainTextEdit()
        self.trackers.setPlaceholderText("udp://tracker.example.org:1337/announce")
        self.trackers.setPlainText("\n".join(settings.torrent_trackers))
        self.trackers.setFixedHeight(96)
        self.trackers.setToolTip("Added to every magnet link so bare magnets find peers faster (DHT is always on)")
        form.addRow("Extra trackers:", self.trackers)

        from . import protocols

        self.handle_magnets = QCheckBox(
            "Open magnet links and .torrent files from the browser and Explorer with IDM Clone"
        )
        self.handle_magnets.setChecked(protocols.is_registered() or settings.handle_magnet_links)
        form.addRow("", self.handle_magnets)
        note = QLabel(
            "Torrents are saved into the 'Torrents' sub-folder when category sorting is on. "
            "The download speed limit on the Connection tab applies per torrent too."
        )
        note.setObjectName("muted")
        note.setWordWrap(True)
        form.addRow("", note)
        tabs.addTab(torrents, "Torrents")

        # --- Browser
        browser = QWidget()
        lay = QVBoxLayout(browser)
        self.browser_integration = QCheckBox("Accept downloads from the browser extension (takes effect after restart)")
        self.browser_integration.setChecked(settings.browser_integration)
        lay.addWidget(self.browser_integration)
        import sys

        base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[3]
        ext_dir = base / "extension"
        steps = QLabel(
            "<b>Set up once</b><br>"
            "1. The installer registers the native host for Chrome, Edge and Brave (or run <code>scripts/register-browser.ps1</code> from source).<br>"
            "2. Open <code>chrome://extensions</code>, enable Developer mode, click <i>Load unpacked</i> and pick:<br>"
            f"&nbsp;&nbsp;&nbsp;<code>{ext_dir}</code><br>"
            "3. Click the extension icon on any page to grab its videos, or download a file as usual: it is caught here.<br>"
            "<b>Firefox</b>: <code>about:debugging</code> → <i>This Firefox</i> → <i>Load Temporary Add-on</i> → "
            "<code>manifest.json</code> in that folder; then allow <i>Access your data for all websites</i>."
        )
        steps.setWordWrap(True)
        steps.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(steps)
        lay.addStretch(1)
        tabs.addTab(browser, "Browser")

        # --- Categories
        cats = QWidget()
        lay = QVBoxLayout(cats)
        self.categories = QPlainTextEdit()
        self.categories.setPlaceholderText("Video: mp4 mkv avi\nMusic: mp3 flac => D:\\Music")
        self.categories.setPlainText(
            "\n".join(
                f"{name}: {' '.join(exts)}"
                + (f" => {settings.category_dirs[name]}" if settings.category_dirs.get(name) else "")
                for name, exts in settings.categories.items()
            )
        )
        cat_note = QLabel(
            "One category per line: name, colon, file extensions. Add  => folder  to save that category in a "
            "folder of its own; without it the files go to a sub-folder of the download folder."
        )
        cat_note.setObjectName("muted")
        cat_note.setWordWrap(True)
        lay.addWidget(self.categories)
        lay.addWidget(cat_note)
        tabs.addTab(cats, "Categories")

        # --- Sites: per-site connection count, speed limit and User-Agent
        sites = QWidget()
        lay = QVBoxLayout(sites)
        sites_note = QLabel(
            "Rules for single sites. A rule for example.com also covers cdn.example.com. Leave a cell empty "
            "(or 0) to use the general setting. Some servers refuse many connections or unknown programs: "
            "fewer connections or a browser's User-Agent help there."
        )
        sites_note.setObjectName("muted")
        sites_note.setWordWrap(True)
        lay.addWidget(sites_note)
        self.sites = QTableWidget(0, 4)
        self.sites.setHorizontalHeaderLabels(["Site", "Connections", "Speed limit (KB/s)", "User-Agent"])
        self.sites.verticalHeader().setVisible(False)
        self.sites.horizontalHeader().setStretchLastSection(True)
        self.sites.setColumnWidth(0, 190)
        self.sites.setColumnWidth(1, 100)
        self.sites.setColumnWidth(2, 140)
        for rule in settings.site_rules:
            self._add_site_row(rule)
        lay.addWidget(self.sites, 1)
        add_site = QPushButton("Add site")
        add_site.setAutoDefault(False)
        add_site.clicked.connect(lambda: self._add_site_row({}, edit=True))
        del_site = QPushButton("Remove selected")
        del_site.setAutoDefault(False)
        del_site.clicked.connect(self._remove_site_rows)
        site_buttons = QHBoxLayout()
        site_buttons.addWidget(add_site)
        site_buttons.addWidget(del_site)
        site_buttons.addStretch(1)
        lay.addLayout(site_buttons)
        tabs.addTab(sites, "Sites")

        # --- Remote control: the local HTTP API
        remote = QWidget()
        form = QFormLayout(remote)
        self.api_enabled = QCheckBox("Let other programs on this computer control IDM Clone")
        self.api_enabled.setChecked(settings.api_enabled)
        form.addRow("", self.api_enabled)
        self.api_port = QSpinBox()
        self.api_port.setRange(1024, 65535)
        self.api_port.setValue(settings.api_port)
        self.api_port.setFixedWidth(120)
        form.addRow("Port:", self.api_port)
        self.api_token = QLineEdit(settings.api_token)
        self.api_token.setReadOnly(True)
        self.api_token.setPlaceholderText("created when you switch this on")
        copy_token = QPushButton("Copy")
        copy_token.setAutoDefault(False)
        copy_token.clicked.connect(self._copy_token)
        new_token_btn = QPushButton("New token")
        new_token_btn.setAutoDefault(False)
        new_token_btn.setToolTip("The old token stops working when you press OK")
        new_token_btn.clicked.connect(self._new_token)
        token_row = QHBoxLayout()
        token_row.addWidget(self.api_token, 1)
        token_row.addWidget(copy_token)
        token_row.addWidget(new_token_btn)
        form.addRow("Token:", token_row)
        self.api_enabled.toggled.connect(lambda on: self._new_token() if on and not self.api_token.text() else None)
        self.api_example = QLabel()
        self.api_example.setObjectName("muted")
        self.api_example.setWordWrap(True)
        self.api_example.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("", self.api_example)
        self.api_port.valueChanged.connect(lambda _v: self._update_api_example())
        self._update_api_example()
        tabs.addTab(remote, "Remote control")

        # --- Sounds: one per event, a Windows sound or a .wav file of your own
        sounds = QWidget()
        form = QFormLayout(sounds)
        self.sound_rows: dict[str, tuple[QCheckBox, QLineEdit]] = {}
        for event, label in SOUND_EVENTS:
            value = settings.sound_for(event)
            box = QCheckBox(label)
            box.setChecked(bool(value))
            path = QLineEdit("" if value in ("", "default") else value)
            path.setPlaceholderText("Windows sound (or choose a .wav file)")
            path.setEnabled(bool(value))
            box.toggled.connect(path.setEnabled)
            pick = QPushButton("Browse…")
            pick.setAutoDefault(False)
            pick.clicked.connect(lambda _checked=False, edit=path, tick=box: self._browse_sound(edit, tick))
            row = QHBoxLayout()
            row.addWidget(path, 1)
            row.addWidget(pick)
            form.addRow(box, row)
            self.sound_rows[event] = (box, path)
        tabs.addTab(sounds, "Sounds")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("primary")

        root = QVBoxLayout(self)
        root.addWidget(tabs)
        root.addWidget(buttons)

    def show_tab(self, title: str) -> None:
        """Open on a given page, e.g. 'Scheduler' from the toolbar button."""
        for i in range(self.tabs.count()):
            if self.tabs.tabText(i) == title:
                self.tabs.setCurrentIndex(i)
                return

    # ----------------------------------------------------------------- sites
    def _add_site_row(self, rule: dict, edit: bool = False) -> None:
        row = self.sites.rowCount()
        self.sites.insertRow(row)
        values = (
            str(rule.get("host", "")),
            str(rule.get("connections") or ""),
            str(rule.get("speed_kb") or ""),
            str(rule.get("user_agent", "")),
        )
        for col, value in enumerate(values):
            self.sites.setItem(row, col, QTableWidgetItem(value))
        if edit:
            self.sites.setCurrentCell(row, 0)
            first = self.sites.item(row, 0)
            if first is not None:
                self.sites.editItem(first)

    def _remove_site_rows(self) -> None:
        for row in sorted({i.row() for i in self.sites.selectedIndexes()}, reverse=True):
            self.sites.removeRow(row)

    def site_rules(self) -> list[dict]:
        """The table as rules; rows without a site name are dropped, numbers are clamped."""

        def cell(row: int, col: int) -> str:
            item = self.sites.item(row, col)
            return item.text().strip() if item is not None else ""

        def number(text: str, top: int) -> int:
            try:
                return max(0, min(top, int(float(text))))
            except ValueError:
                return 0

        rules: list[dict] = []
        for row in range(self.sites.rowCount()):
            host = cell(row, 0).lower()
            host = host.split("://", 1)[-1].split("/", 1)[0].lstrip(".")  # a pasted URL is fine too
            if not host:
                continue
            rules.append(
                {
                    "host": host,
                    "connections": number(cell(row, 1), 32),
                    "speed_kb": number(cell(row, 2), 10_000_000),
                    "user_agent": cell(row, 3),
                }
            )
        return rules

    # ------------------------------------------------------- remote control
    def _new_token(self) -> None:
        from ..engine.api import new_token

        self.api_token.setText(new_token())
        self.api_token.setCursorPosition(0)

    def _copy_token(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(self.api_token.text())

    def _update_api_example(self) -> None:
        port = self.api_port.value()
        self.api_example.setText(
            "Only this computer can connect (127.0.0.1), and every request needs the token.\n\n"
            f'curl -H "X-API-Key: TOKEN" http://127.0.0.1:{port}/api/v1/downloads\n'
            f'curl -H "X-API-Key: TOKEN" -d "{{\\"url\\": \\"https://example.com/file.zip\\"}}" '
            f"http://127.0.0.1:{port}/api/v1/downloads\n\n"
            "Also: /api/v1/status, POST …/downloads/ID/pause and /resume, DELETE …/downloads/ID"
        )

    def _browse_sound(self, edit: QLineEdit, tick: QCheckBox) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose a sound", "", "Wave sounds (*.wav)")
        if path:
            tick.setChecked(True)
            edit.setText(path)

    def sounds(self) -> dict[str, str]:
        """event -> '' | 'default' | wav path, as chosen on the Sounds page."""
        return {
            event: (path.text().strip() or "default") if box.isChecked() else ""
            for event, (box, path) in self.sound_rows.items()
        }

    def _add_login(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Add site login")
        dlg.setMinimumWidth(420)
        host = QLineEdit()
        host.setPlaceholderText("example.com")
        user = QLineEdit()
        password = QLineEdit()
        password.setEchoMode(QLineEdit.EchoMode.Password)
        form = QFormLayout()
        form.addRow("Site:", host)
        form.addRow("User name:", user)
        form.addRow("Password:", password)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay = QVBoxLayout(dlg)
        lay.addLayout(form)
        lay.addWidget(buttons)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.store_login(host.text(), user.text(), password.text())

    def store_login(self, host: str, username: str, password: str) -> bool:
        """Save a login for a site; a pasted address is reduced to its host name."""
        host = host.strip().lower().split("://", 1)[-1].split("/", 1)[0].split("@")[-1]
        if not host or not username.strip() or self._manager is None:
            return False
        self._manager.save_credential(host, username.strip(), password)
        if not self.logins.findItems(host, Qt.MatchFlag.MatchExactly):
            self.logins.addItem(host)
        return True

    def _forget_login(self) -> None:
        for item in self.logins.selectedItems():
            if self._manager is not None:
                self._manager.forget_credential(item.text())
            self.logins.takeItem(self.logins.row(item))

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Download folder", self.dir_edit.text())
        if folder:
            self.dir_edit.setText(folder)

    def _download_ffmpeg(self) -> None:
        if self._manager is None:
            return
        self._manager.install_ffmpeg()
        self.accept()

    def _update_ytdlp(self) -> None:
        if self._manager is None:
            return
        self.ytdlp_btn.setEnabled(False)
        self.ytdlp_label.setText("Downloading the newest yt-dlp… the result appears in the status bar.")
        self._manager.update_ytdlp(force=True)

    def _browse_ffmpeg(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Locate ffmpeg.exe", "", "ffmpeg (ffmpeg.exe ffmpeg);;All files (*)"
        )
        if path:
            self.ffmpeg.setText(path)

    def _parse_categories(self) -> dict[str, list[str]]:
        return self._parse_category_lines()[0]

    def _parse_category_lines(self) -> tuple[dict[str, list[str]], dict[str, str]]:
        """('Video: mp4 mkv => D:\\Movies') -> ({'Video': ['mp4', 'mkv']}, {'Video': 'D:\\Movies'})."""
        result: dict[str, list[str]] = {}
        folders: dict[str, str] = {}
        for line in self.categories.toPlainText().splitlines():
            if ":" not in line:
                continue
            name, _, rest = line.partition(":")
            exts, _, folder = rest.partition("=>")
            name = name.strip()
            ext_list = [e.strip().lower().lstrip(".") for e in exts.replace(",", " ").split()]
            if name and ext_list:
                result[name] = ext_list
                if folder.strip():
                    folders[name] = folder.strip().strip('"')
        return result, folders

    def result_settings(self) -> Settings:
        return replace(
            self._original,
            download_dir=self.dir_edit.text().strip() or self._original.download_dir,
            use_categories=self.use_categories.isChecked(),
            watch_clipboard=self.watch_clipboard.isChecked(),
            watch_clipboard_sites=self.watch_sites.isChecked(),
            torrent_port=self.torrent_port.value(),
            torrent_seed=self.torrent_seed.isChecked(),
            torrent_upload_limit_kb=self.torrent_upload.value(),
            torrent_max_connections=self.torrent_conns.value(),
            torrent_trackers=[ln.strip() for ln in self.trackers.toPlainText().splitlines() if ln.strip()],
            handle_magnet_links=self.handle_magnets.isChecked(),
            connections_per_download=self.connections.value(),
            max_concurrent_downloads=self.concurrent.value(),
            max_retries=self.retries.value(),
            speed_limit_bytes=self.speed_limit.value() * 1024,
            quota_enabled=self.quota_enabled.isChecked(),
            quota_mb=self.quota_mb.value(),
            quota_hours=self.quota_hours.value(),
            proxy=self.proxy.text().strip(),
            proxy_https=self.proxy_https.text().strip(),
            dialup_entry=self.dialup.currentData() or "",
            dialup_hangup=self.dialup_hangup.isChecked(),
            prefetch_while_asking=self.prefetch.isChecked(),
            sounds=self.sounds(),
            user_agent=self.user_agent.text().strip() or self._original.user_agent,
            categories=self._parse_categories() or self._original.categories,
            ffmpeg_path=self.ffmpeg.text().strip(),
            ytdlp_auto_update=self.ytdlp_auto.isChecked(),
            browser_integration=self.browser_integration.isChecked(),
            show_complete_dialog=self.show_complete.isChecked(),
            show_progress_dialog=self.show_progress.isChecked(),
            browser_silent_add=self.silent_add.isChecked(),
            on_complete_command=self.on_complete.text().strip(),
            auto_retry_count=self.auto_retry.value(),
            auto_retry_delay=float(self.auto_retry_delay.value()),
            category_dirs=self._parse_category_lines()[1] if self._parse_categories() else self._original.category_dirs,
            auto_resume=self.auto_resume.isChecked(),
            history_limit=self.history_limit.value(),
            theme=self.theme_box.currentData() or "auto",
            sound_on_complete=False,  # replaced by the Sounds page
            embed_metadata=self.embed_metadata.isChecked(),
            embed_thumbnail=self.embed_thumbnail.isChecked(),
            auto_extract=self.auto_extract.isChecked(),
            auto_extract_delete=self.auto_extract_delete.isChecked(),
            site_rules=self.site_rules(),
            api_enabled=self.api_enabled.isChecked() and bool(self.api_token.text()),
            api_port=self.api_port.value(),
            api_token=self.api_token.text(),
            start_with_windows=self.start_with_windows.isChecked(),
            start_minimized=self.start_minimized.isChecked(),
            check_updates=self.check_updates.isChecked(),
            schedule_enabled=self.schedule_enabled.isChecked(),
            schedule_start=self.schedule_start.time().toString("HH:mm"),
            schedule_stop=self.schedule_stop.time().toString("HH:mm"),
            schedule_days=[i for i, cb in enumerate(self.schedule_days) if cb.isChecked()],
        )
