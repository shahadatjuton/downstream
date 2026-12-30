"""User settings, persisted as JSON in the app data directory."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path


def install_root() -> Path:
    """Folder of the running exe, or the source checkout when running from source."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


def portable_root() -> Path | None:
    """The install root when a `portable.txt` marker sits next to the exe, else None."""
    root = install_root()
    return root if (root / "portable.txt").is_file() else None


def resolve_app_data_dir() -> Path:
    """Where settings, history, logs and tools live. Precedence: IDM_CLONE_DATA_DIR environment
    variable, then `<exe folder>/data` in portable mode, then %APPDATA%\\idm-clone."""
    override = os.environ.get("IDM_CLONE_DATA_DIR")
    if override:
        return Path(override)
    root = portable_root()
    if root is not None:
        return root / "data"
    base = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "idm-clone"


def app_data_dir() -> Path:
    path = resolve_app_data_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_download_dir() -> str:
    return str(Path.home() / "Downloads")


DEFAULT_CATEGORIES: dict[str, list[str]] = {
    "Compressed": ["zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso"],
    "Documents": ["pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "epub"],
    "Music": ["mp3", "flac", "wav", "aac", "ogg", "m4a"],
    "Programs": ["exe", "msi", "apk", "dmg", "deb", "rpm"],
    "Video": ["mp4", "mkv", "avi", "mov", "webm", "flv", "wmv"],
    "Images": ["jpg", "jpeg", "png", "gif", "webp", "bmp", "svg"],
}


DEFAULT_TRACKERS: list[str] = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.openbittorrent.com:6969/announce",
]

TORRENT_FOLDER = "Torrents"


MAIN_QUEUE = ""  # tasks whose `queue` is '' (or names a queue that no longer exists)


@dataclass
class QueueSpec:
    """One download queue: when it may run and how many of its files download at once. The
    attribute names match the scheduler fields of Settings, so engine/schedule.py takes either."""

    name: str = MAIN_QUEUE
    schedule_enabled: bool = False
    schedule_start: str = "23:00"
    schedule_stop: str = "07:00"
    schedule_days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])
    concurrent: int = 1
    sync_hours: int = 0  # > 0: check its finished files this often and fetch changed ones again

    @classmethod
    def from_dict(cls, d: dict) -> QueueSpec:
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        spec = cls(**known)
        spec.name = str(spec.name).strip()
        spec.concurrent = max(1, min(20, int(spec.concurrent)))
        return spec


@dataclass
class Settings:
    download_dir: str = field(default_factory=default_download_dir)
    connections_per_download: int = 8
    max_concurrent_downloads: int = 3
    use_categories: bool = True
    categories: dict[str, list[str]] = field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_CATEGORIES.items()}
    )
    user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) idm-clone/0.1"
    max_retries: int = 5
    speed_limit_bytes: int = 0  # 0 = unlimited
    watch_clipboard: bool = True
    proxy: str = ""  # e.g. http://127.0.0.1:8080
    ffmpeg_path: str = ""  # optional; enables merged high-quality video formats
    ytdlp_auto_update: bool = True  # fetch the newest yt-dlp release into app data at startup
    browser_integration: bool = True  # listen for the browser extension
    show_complete_dialog: bool = True  # IDM-style popup when a download finishes
    show_progress_dialog: bool = True  # IDM-style progress window when a download starts
    auto_retry_count: int = 3  # failed downloads are tried again this many times by themselves (0 = never)
    auto_retry_delay: float = 30.0  # seconds to wait before each automatic retry
    browser_silent_add: bool = False  # files caught in the browser start at once, without the dialog
    category_dirs: dict[str, str] = field(default_factory=dict)  # category -> remembered folder
    recent_dirs: list[str] = field(default_factory=list)  # folders picked in the add dialog, newest first
    on_complete_command: str = ""  # program run on every finished file, e.g. a virus scan; {file} = its path
    subtitle_langs: str = "en"  # last subtitle languages asked for with a video
    embed_metadata: bool = True  # write title, uploader and date into videos (needs ffmpeg)
    embed_thumbnail: bool = False  # embed the thumbnail as cover art (needs ffmpeg)
    auto_extract: bool = False  # unpack finished zip/tar/7z/rar archives into a folder beside them
    auto_extract_delete: bool = False  # ...and delete the archive once that worked
    # per-site rules: [{"host": "example.com", "connections": 4, "speed_kb": 500, "user_agent": ""}]
    site_rules: list[dict] = field(default_factory=list)
    api_enabled: bool = False  # local remote-control API on 127.0.0.1 (see engine/api.py)
    api_port: int = 6850
    api_token: str = ""  # required with every API request
    language: str = "en"  # interface language (en | bn | auto); not offered in Settings
    # download limits ('fair access'): at most quota_mb megabytes in any quota_hours hours
    quota_enabled: bool = False
    quota_mb: int = 2000
    quota_hours: int = 4
    proxy_https: str = ""  # a different HTTP proxy for https:// links ('' = use `proxy`)
    prefetch_while_asking: bool = True  # start downloading while the 'Download file info' dialog is open
    # event -> '' (silent) | 'default' (a Windows sound) | path of a .wav file
    sounds: dict[str, str] = field(default_factory=dict)
    dialup_entry: str = ""  # Windows dial-up / VPN connection to open when a download starts
    dialup_hangup: bool = False  # ...and to close again when everything has finished
    # saved site-grabber set-ups: [{"name", "url", "deep", "kind", "filter"}]
    grabber_projects: list[dict] = field(default_factory=list)
    sound_on_complete: bool = False  # play the Windows notification sound when a download finishes
    speed_limiter_kb: int = 512  # the rate the "Speed limiter" switch turns on (speed_limit_bytes is the live value)
    auto_resume: bool = True  # continue downloads that were interrupted by a crash/shutdown
    history_limit: int = 500  # finished downloads kept in the list (oldest dropped first); 0 = all
    theme: str = "auto"  # auto | light | dark
    preferred_height: int = 0  # last chosen video quality (0 = best offered)
    start_with_windows: bool = False  # HKCU Run key (set by the app or the installer)
    start_minimized: bool = False  # start in the tray
    check_updates: bool = True  # ask GitHub for a newer release once per start
    first_run_done: bool = False  # the welcome / browser-setup window has been shown
    extension_seen: bool = False  # the browser extension has talked to this app at least once
    watch_clipboard_sites: bool = True  # clipboard watcher also reacts to video pages, magnets and MEGA links
    # --- torrents
    torrent_port: int = 6881  # incoming peer connections (UPnP/NAT-PMP mapping is attempted)
    torrent_seed: bool = False  # keep sharing finished torrents while the app runs
    torrent_upload_limit_kb: int = 0  # 0 = unlimited
    torrent_max_connections: int = 200
    torrent_trackers: list[str] = field(default_factory=lambda: list(DEFAULT_TRACKERS))
    handle_magnet_links: bool = False  # register as the Windows handler for magnet: links
    # --- scheduler: queued downloads only run inside this daily window (see engine/schedule.py)
    schedule_enabled: bool = False
    schedule_start: str = "23:00"  # HH:MM, local time
    schedule_stop: str = "07:00"  # HH:MM; <= start means the window runs past midnight
    schedule_days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])  # Monday = 0
    # --- extra queues beside the main one, each a QueueSpec as a dict (the four fields above and
    # max_concurrent_downloads are the main queue's)
    queues: list[dict] = field(default_factory=list)

    def queue_names(self) -> list[str]:
        return [str(q.get("name", "")).strip() for q in self.queues if str(q.get("name", "")).strip()]

    def queue_of(self, name: str) -> str:
        """The queue a task really belongs to: its own if that still exists, else the main one."""
        return name if name and name in self.queue_names() else MAIN_QUEUE

    def queue_spec(self, name: str = MAIN_QUEUE) -> QueueSpec:
        for q in self.queues:
            if name and str(q.get("name", "")).strip() == name:
                return QueueSpec.from_dict(q)
        return QueueSpec(
            name=MAIN_QUEUE,
            schedule_enabled=self.schedule_enabled,
            schedule_start=self.schedule_start,
            schedule_stop=self.schedule_stop,
            schedule_days=list(self.schedule_days),
            concurrent=max(1, self.max_concurrent_downloads),
        )

    @classmethod
    def path(cls) -> Path:
        return app_data_dir() / "settings.json"

    @classmethod
    def load(cls) -> Settings:
        try:
            data = json.loads(cls.path().read_text("utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def save(self) -> None:
        self.path().write_text(json.dumps(asdict(self), indent=2), "utf-8")

    def category_for(self, filename: str) -> str | None:
        dot = filename.rfind(".")  # called for every row on every refresh: no pathlib here
        if dot <= 0 or dot == len(filename) - 1:
            return None
        ext = filename[dot + 1 :].lower()
        for name, exts in self.categories.items():
            if ext in exts:
                return name
        return None

    def resolve_dest_dir(self, filename: str, override: str | None = None) -> str:
        if override:
            return override
        if self.use_categories:
            cat = self.category_for(filename)
            if cat:
                # "Remember this folder for Video files" wins over the default sub-folder.
                return self.category_dirs.get(cat) or str(Path(self.download_dir) / cat)
        return self.download_dir

    def is_socks_proxy(self) -> bool:
        return self.proxy.strip().lower().startswith(("socks5://", "socks5h://", "socks4://", "socks4a://"))

    def proxy_for(self, url: str) -> str | None:
        """The HTTP proxy to name in a request for `url`. A SOCKS proxy is not named per request:
        it is built into the connection pool (see DownloadManager._make_session)."""
        if self.is_socks_proxy():
            return None
        if url.lower().startswith("https://") and self.proxy_https.strip():
            return self.proxy_https.strip()
        return self.proxy.strip() or None

    def sound_for(self, event: str) -> str:
        """'' | 'default' | a .wav path for 'complete', 'error' or 'all_done'."""
        value = self.sounds.get(event, "")
        if not value and event == "complete" and self.sound_on_complete and "complete" not in self.sounds:
            return "default"  # the single switch of earlier versions
        return value

    def site_rule(self, url: str) -> dict | None:
        """The per-site rule for this address: an exact host match, or a rule for a parent
        domain ('example.com' also covers 'cdn.example.com'). The most specific rule wins."""
        from urllib.parse import urlparse

        host = (urlparse(url).hostname or "").lower()
        if not host:
            return None
        best: dict | None = None
        for rule in self.site_rules:
            name = str(rule.get("host", "")).strip().lower().lstrip(".")
            if name and (host == name or host.endswith("." + name)):
                if best is None or len(name) > len(str(best.get("host", ""))):
                    best = rule
        return best

    def remember_dir(self, folder: str) -> None:
        """Keep the eight most recently used save folders, newest first."""
        folder = folder.strip()
        if not folder:
            return
        same = str(Path(folder)).lower()
        self.recent_dirs = [folder, *[d for d in self.recent_dirs if str(Path(d)).lower() != same]][:8]

    def torrent_dest_dir(self, override: str | None = None) -> str:
        if override:
            return override
        if self.use_categories:
            return str(Path(self.download_dir) / TORRENT_FOLDER)
        return self.download_dir
