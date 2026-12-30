"""DownloadManager: queue, concurrency, persistence, browser IPC. Runs an asyncio loop on
its own thread so a synchronous GUI (or CLI) can drive it through thread-safe methods."""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Coroutine
from datetime import datetime
from pathlib import Path
from typing import Any

import aiohttp

from . import schedule as _schedule
from . import ytdlp_update
from .api import ApiServer
from .download import (
    DownloadTask,
    DuplicateError,
    Status,
    TaskRunner,
    hash_file,
    is_transient_error,
    parse_checksum,
)
from .extract import ExtractError, can_extract, extract_archive
from .ftp import FtpRunner, is_ftp, probe_ftp
from .grabber import GrabbedLink, decode_html, extract_links, same_site
from .history import HistoryStore, prune_completed
from .ipc import IpcServer, app_path_file
from .media import (
    MediaInfo,
    MediaRunner,
    PlaylistEntry,
    PlaylistInfo,
    extract_media,
    extract_playlist,
    find_ffmpeg,
    playlist_format,
)
from .mega import MegaClient, MegaFile, MegaRunner, b64encode, is_mega_link
from .probe import AuthRequiredError, ProbeResult, probe
from .secrets import CredentialStore, basic_auth_header, host_of
from .settings import MAIN_QUEUE, Settings, app_data_dir
from .torrent import (
    TorrentEngine,
    TorrentError,
    TorrentRunner,
    describe_torrent_file,
    is_magnet,
    looks_like_torrent_file,
    magnet_name,
    torrents_dir,
)

Runner = TaskRunner | MediaRunner | TorrentRunner

log = logging.getLogger("idm.engine")

EventCallback = Callable[[str, DownloadTask], None]
IpcCallback = Callable[[dict[str, Any]], dict[str, Any] | None]


class DownloadManager:
    def __init__(
        self, settings: Settings | None = None, state_path: Path | None = None, enable_ipc: bool = False
    ) -> None:
        self.settings = settings or Settings.load()
        self.state_path = state_path or (app_data_dir() / "downloads.json")
        self.history = HistoryStore(self.state_path)
        self.tasks: dict[str, DownloadTask] = {}
        self.on_event: EventCallback | None = None  # called on the loop thread
        self.on_ipc: IpcCallback | None = None  # called on the loop thread; GUI decides what to do
        self.enable_ipc = enable_ipc
        self.credentials = CredentialStore()  # per-host logins, password DPAPI-protected on disk
        self.clock: Callable[[], float] = time.time  # injectable for scheduler tests
        self.schedule_poll = 15.0  # seconds between scheduler window checks
        self.quota_poll = 1.0  # seconds between download-limit checks
        self._quota_log: deque[tuple[float, int]] = deque()  # (time, bytes) received lately
        self._quota_last: dict[str, int] = {}  # task id -> bytes it had at the last check
        self._quota_timer: asyncio.TimerHandle | None = None
        self._quota_blocked = False
        self.sync_poll = 60.0  # seconds between looks at which sync queues are due
        self._sync_last: dict[str, float] = {}  # queue -> when its files were last compared
        self._sync_timer: asyncio.TimerHandle | None = None
        self._prefetch_names: dict[str, str] = {}  # pending task id -> the server's file name
        self.ytdlp_check_delay: float | None = 10.0  # seconds after start; None disables the check

        self._retries: dict[str, int] = {}  # automatic retries used up per task since its last manual start
        self._held: set[str] = set()  # runners paused by the scheduler; go back to QUEUED when they stop
        self._sched_timer: asyncio.TimerHandle | None = None
        self._window_was_open: dict[str, bool] | None = None  # per queue; None = not looked yet

        self._runners: dict[str, Runner] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._session: aiohttp.ClientSession | None = None
        self._mega: MegaClient | None = None
        self._torrents: TorrentEngine | None = None
        self._ready = threading.Event()
        self._save_timer: asyncio.TimerHandle | None = None
        self._ipc: IpcServer | None = None
        self._api: ApiServer | None = None

    # ----------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._thread:
            return
        ytdlp_update.activate_managed()  # prefer a downloaded yt-dlp over the bundled one
        self._load()
        import shutil

        shutil.rmtree(self.prefetch_dir(), ignore_errors=True)  # leftovers of dialogs that never got an answer
        self._thread = threading.Thread(target=self._thread_main, name="idm-loop", daemon=True)
        self._thread.start()
        self._ready.wait()

    def stop(self, timeout: float = 10.0) -> None:
        if not self._loop:
            return
        fut = self._call(self._shutdown())
        try:
            fut.result(timeout)
        except Exception:  # noqa: BLE001
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread:
            self._thread.join(timeout)
        self._thread = None
        self._loop = None

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        loop.run_until_complete(self._startup())
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    async def _startup(self) -> None:
        log.info("engine starting: %d task(s) restored, downloads -> %s", len(self.tasks), self.settings.download_dir)
        self._session = self._make_session()
        self._mega = MegaClient(self._session, self.settings.proxy_for("https://mega.nz"))
        if self.enable_ipc:
            self._ipc = IpcServer(self._handle_ipc)
            try:
                await self._ipc.start()
                log.info("browser IPC listening on port %s", self._ipc.port)
            except OSError as exc:
                log.warning("browser IPC could not start: %s", exc)
                self._ipc = None
        await self._restart_api()
        self._quota_tick()
        self._sync_tick()
        asyncio.get_running_loop().call_soon(self._schedule_soon)
        asyncio.get_running_loop().call_soon(self._schedule_check)
        if self.settings.ytdlp_auto_update and self.ytdlp_check_delay is not None:
            asyncio.get_running_loop().call_later(
                self.ytdlp_check_delay, lambda: asyncio.ensure_future(self._update_ytdlp(False, True, quiet=True))
            )

    def _make_session(self) -> aiohttp.ClientSession:
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=60)
        connector: aiohttp.BaseConnector = aiohttp.TCPConnector(limit=0, limit_per_host=0)
        if self.settings.is_socks_proxy():
            # aiohttp speaks HTTP proxies only; a SOCKS proxy becomes part of the connection pool.
            try:
                from aiohttp_socks import ProxyConnector

                connector = ProxyConnector.from_url(self.settings.proxy.strip(), limit=0, limit_per_host=0)
            except ImportError:
                log.warning("SOCKS proxy set but the aiohttp-socks package is missing: connecting directly")
            except ValueError as exc:
                log.warning("SOCKS proxy address not understood (%s): connecting directly", exc)
        return aiohttp.ClientSession(
            timeout=timeout,
            connector=connector,
            headers={"User-Agent": self.settings.user_agent},
            trust_env=True,
        )

    async def _shutdown(self) -> None:
        log.info("engine stopping (%d active)", len(self._runners))
        for runner in list(self._runners.values()):
            runner.pause()
        for _ in range(50):
            if not self._runners:
                break
            await asyncio.sleep(0.1)
        self._save()
        if self._api:
            await self._api.stop()
            self._api = None
        if self._ipc:
            await self._ipc.stop()
            self._ipc = None
        if self._torrents:
            await self._torrents.close()
            self._torrents = None
        if self._session:
            await self._session.close()
            self._session = None
        current = asyncio.current_task()
        pending = [t for t in asyncio.all_tasks() if t is not current]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    @staticmethod
    def record_app_path() -> None:
        """Remember how to launch this app so the browser host can start it on demand."""
        if getattr(sys, "frozen", False):
            cmd = f'"{sys.executable}"'
        else:
            cmd = f'"{sys.executable}" -m idm'
        try:
            app_path_file().write_text(cmd, "utf-8")
        except OSError:
            pass

    # ------------------------------------------------------- thread bridge
    def _call(self, coro: Coroutine[Any, Any, Any]) -> concurrent.futures.Future:
        assert self._loop is not None, "manager not started"
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    # ------------------------------------------------------------ public API
    @property
    def ffmpeg(self) -> str | None:
        return find_ffmpeg(self.settings.ffmpeg_path)

    @property
    def ffmpeg_blocked(self) -> str | None:
        """An ffmpeg that is installed but that Windows refuses to start (Smart App Control)."""
        from .media import blocked_ffmpeg

        return None if self.ffmpeg else blocked_ffmpeg(self.settings.ffmpeg_path)

    def probe(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        *,
        username: str = "",
        password: str = "",
    ) -> concurrent.futures.Future:
        """Returns a Future[ProbeResult]. Raises AuthRequiredError (401) when the site wants a login
        and none is known; pass username/password to retry with explicit credentials."""
        return self._call(self._probe(url, self._with_auth(url, headers, username, password)))

    # ------------------------------------------------------------- logins
    @staticmethod
    def _with_auth(
        url: str, headers: dict[str, str] | None, username: str = "", password: str = ""
    ) -> dict[str, str] | None:
        """Explicit credentials become an Authorization header; otherwise headers pass through."""
        if not username:
            return headers
        out = dict(headers or {})
        out["Authorization"] = basic_auth_header(username, password)
        return out

    def auth_header_for(self, url: str) -> str | None:
        cred = self.credentials.get(url)
        return basic_auth_header(cred.username, cred.password) if cred else None

    def save_credential(self, url_or_host: str, username: str, password: str) -> None:
        self.credentials.set(url_or_host, username, password)

    def forget_credential(self, host: str) -> None:
        self.credentials.remove(host)

    def extract_media(self, url: str, headers: dict[str, str] | None = None) -> concurrent.futures.Future:
        """Returns a Future[MediaInfo] (yt-dlp analysis of a page)."""
        return self._call(self._extract_media(url, headers))

    def add(
        self,
        url: str,
        *,
        dest_dir: str | None = None,
        filename: str | None = None,
        connections: int | None = None,
        headers: dict[str, str] | None = None,
        start: bool = True,
        probe_result: ProbeResult | None = None,
        referrer: str = "",
        username: str = "",
        password: str = "",
        remember_login: bool = True,
        allow_duplicate: bool = True,
        checksum: str = "",
    ) -> concurrent.futures.Future:
        """Returns a Future[DownloadTask]. With username/password the download authenticates (HTTP
        Basic); remember_login stores them for the host so later downloads from it need nothing.
        With allow_duplicate=False a link that is already listed raises DuplicateError instead."""
        if username and remember_login:
            self.credentials.set(url, username, password)
            headers = dict(headers or {})
            headers.pop("Authorization", None)  # fetched from the store at request time instead
        elif username:
            headers = self._with_auth(url, headers, username, password)
        parsed = parse_checksum(checksum)  # raises ValueError early, on the caller's thread
        checksum = f"{parsed[0]}:{parsed[1]}" if parsed else ""
        return self._call(
            self._add(
                url, dest_dir, filename, connections, headers, start, probe_result, referrer, allow_duplicate, checksum
            )
        )

    def verify_task(self, task_id: str, checksum: str) -> concurrent.futures.Future:
        """Hash a finished download against `checksum` (any supported digest). Returns Future[bool],
        records the result on the task and emits 'verified'. ValueError for a malformed checksum."""
        parsed = parse_checksum(checksum)
        if parsed is None:
            raise ValueError("no checksum given")
        return self._call(self._verify_task(task_id, *parsed))

    async def _verify_task(self, task_id: str, algo: str, expected: str) -> bool:
        task = self.tasks.get(task_id)
        if task is None:
            raise KeyError(task_id)
        if task.status != Status.COMPLETED or not task.final_path.is_file():
            raise ValueError("the download is not finished")
        loop = asyncio.get_running_loop()
        got = await loop.run_in_executor(None, hash_file, task.final_path, algo)
        task.checksum = f"{algo}:{expected}"
        task.checksum_result = "ok" if got == expected else "mismatch"
        task.note = "checksum verified" if got == expected else f"checksum mismatch ({algo} {got[:16]}…)"
        log.info("verify %r: %s", task.filename, task.note)
        self._save()
        self._emit("verified", task)
        return got == expected

    def find_duplicate(self, url: str) -> DownloadTask | None:
        """The listed task with this link (original or resolved), if any. Thread-safe."""
        needle = url.strip()
        if not needle:
            return None
        for task in list(self.tasks.values()):
            if needle in (task.url, task.origin) and not task.pending:
                return task
        return None

    def add_media(
        self,
        info: MediaInfo,
        format_selector: str,
        *,
        dest_dir: str | None = None,
        filename: str | None = None,
        headers: dict[str, str] | None = None,
        start: bool = True,
        ext: str = "mp4",
        client: str = "",
        postprocess: str = "",
        thumbnail: str = "",
        subtitles: str = "",
    ) -> concurrent.futures.Future:
        """Returns a Future[DownloadTask] for a page video/audio download. `subtitles` names the
        languages to save beside it ('en', 'en,de', 'all')."""
        return self._call(
            self._add_media(
                info,
                format_selector,
                dest_dir,
                filename,
                headers,
                start,
                ext,
                client,
                postprocess,
                thumbnail,
                subtitles,
            )
        )

    def extract_playlist(self, url: str, headers: dict[str, str] | None = None) -> concurrent.futures.Future:
        """Future[PlaylistInfo]: the videos of a playlist, channel or album (fast: titles only)."""
        loop_call = self._extract_playlist(url, headers)
        return self._call(loop_call)

    def add_playlist(
        self,
        playlist: PlaylistInfo,
        entries: list[PlaylistEntry],
        quality: str = "best",
        *,
        dest_dir: str | None = None,
        subfolder: bool = True,
        numbering: bool = True,
        subtitles: str = "",
        headers: dict[str, str] | None = None,
        start: bool = True,
    ) -> concurrent.futures.Future:
        """Queue the chosen videos of a playlist at one quality. Future[list[DownloadTask]].
        `subfolder` saves them in a folder named after the playlist; `numbering` prefixes each
        file with its position ('07 - Title.mp4') so they sort in playlist order."""
        return self._call(
            self._add_playlist(
                playlist, list(entries), quality, dest_dir, subfolder, numbering, subtitles, headers, start
            )
        )

    def add_smart(
        self,
        url: str,
        *,
        dest_dir: str | None = None,
        filename: str | None = None,
        headers: dict[str, str] | None = None,
        referrer: str = "",
        kind: str = "auto",
        start: bool = True,
    ) -> concurrent.futures.Future:
        """Headless add that never saves a web page as a file: magnets and .torrent files become
        torrents, MEGA links are decrypted, HTML pages go through yt-dlp (best available quality),
        everything else is a normal segmented download. Returns Future[DownloadTask]."""
        return self._call(self._add_smart(url, dest_dir, filename, headers, referrer, kind, start))

    async def _add_smart(self, url, dest_dir, filename, headers, referrer, kind, start: bool = True) -> DownloadTask:
        from .media import looks_like_media_page

        if kind == "torrent" or is_magnet(url) or looks_like_torrent_file(url) and kind != "media":
            return await self._add_torrent(url, dest_dir, start, headers)
        if kind == "mega" or is_mega_link(url):
            return (await self._add_mega(url, dest_dir, filename, start, None))[0]
        pr: ProbeResult | None = None
        is_page = kind == "media"
        if not is_page:
            try:
                pr = await self._probe(url, headers)
                if looks_like_torrent_file(pr.filename, pr.content_type) and kind != "media":
                    return await self._add_torrent(url, dest_dir, start, headers)
                is_page = kind not in ("file", "download") and looks_like_media_page(pr.final_url, pr.content_type)
            except Exception:
                if kind in ("file", "download") or not looks_like_media_page(url, ""):
                    raise
                is_page = True
        if not is_page:
            return await self._add(url, dest_dir, filename, None, headers, start, pr, referrer)
        info = await self._extract_media(url, headers)
        fmt = info.formats[0]
        return await self._add_media(
            info, fmt.selector, dest_dir, filename, headers, start, fmt.ext, fmt.client, thumbnail=info.thumbnail or ""
        )

    # ------------------------------------------------------------ MEGA
    def resolve_mega(self, link: str) -> concurrent.futures.Future:
        """Returns Future[list[MegaFile]]: one entry for a file link, every file for a folder link."""
        assert self._mega
        return self._call(self._mega.resolve(link))

    def add_mega(
        self,
        link: str,
        *,
        dest_dir: str | None = None,
        filename: str | None = None,
        start: bool = True,
        files: list[MegaFile] | None = None,
    ) -> concurrent.futures.Future:
        """Returns Future[list[DownloadTask]]. Pass `files` from resolve_mega to skip a second lookup."""
        return self._call(self._add_mega(link, dest_dir, filename, start, files))

    async def _add_mega(
        self, link: str, dest_dir: str | None, filename: str | None, start: bool, files: list[MegaFile] | None
    ) -> list[DownloadTask]:
        assert self._mega
        if files is None:
            files = await self._mega.resolve(link)
        tasks: list[DownloadTask] = []
        for f in files:
            name = filename if (filename and len(files) == 1) else f.name
            base = self.settings.resolve_dest_dir(name, dest_dir)
            if f.path:
                base = str(Path(base) / f.path)
            task = DownloadTask(
                url=f.url,
                filename=name,
                dest_dir=base,
                size=f.size,
                resumable=True,
                connections=self.settings.connections_per_download,
                status=Status.QUEUED if start else Status.PAUSED,
                kind="mega",
                origin=f.link,
                crypto_key=b64encode(f.key),
                title=f.name,
            )
            tasks.append(self._register(task))
        return tasks

    # --------------------------------------------------------- torrents
    def describe_torrent(self, source: str | bytes, headers: dict[str, str] | None = None) -> concurrent.futures.Future:
        """Returns Future[dict] with name/size/files for a magnet, a .torrent URL, path or bytes."""
        return self._call(self._describe_torrent(source, headers))

    def add_torrent(
        self,
        source: str | bytes,
        *,
        dest_dir: str | None = None,
        start: bool = True,
        headers: dict[str, str] | None = None,
    ) -> concurrent.futures.Future:
        """Returns Future[DownloadTask]. `source` is a magnet link, a .torrent URL or local path, or its bytes."""
        return self._call(self._add_torrent(source, dest_dir, start, headers))

    async def _torrent_bytes(self, source: str | bytes, headers: dict[str, str] | None) -> bytes:
        if isinstance(source, bytes):
            return source
        if source.lower().startswith(("http://", "https://", "ftp://")):
            return await self._fetch_bytes(source, 20_000_000, headers)
        path = Path(source.removeprefix("file:///").removeprefix("file://"))
        if not path.is_file():
            raise TorrentError(f"no such .torrent file: {source}")
        return path.read_bytes()

    async def _describe_torrent(self, source: str | bytes, headers: dict[str, str] | None) -> dict[str, Any]:
        if isinstance(source, str) and is_magnet(source):
            return {"name": magnet_name(source), "size": None, "files": [], "magnet": True}
        data = await self._torrent_bytes(source, headers)
        loop = asyncio.get_running_loop()
        desc = await loop.run_in_executor(None, describe_torrent_file, data)
        desc["magnet"] = False
        return desc

    async def _add_torrent(
        self, source: str | bytes, dest_dir: str | None, start: bool, headers: dict[str, str] | None
    ) -> DownloadTask:
        dest = self.settings.torrent_dest_dir(dest_dir)
        if isinstance(source, str) and is_magnet(source):
            task = DownloadTask(
                url=source,
                filename=magnet_name(source),
                dest_dir=dest,
                size=None,
                resumable=True,
                connections=0,
                status=Status.QUEUED if start else Status.PAUSED,
                kind="torrent",
                origin=source,
            )
            return self._register(task)
        data = await self._torrent_bytes(source, headers)
        loop = asyncio.get_running_loop()
        desc = await loop.run_in_executor(None, describe_torrent_file, data)
        task = DownloadTask(
            url=source if isinstance(source, str) else "",
            filename=desc["name"],
            dest_dir=dest,
            size=desc["size"],
            resumable=True,
            connections=0,
            status=Status.QUEUED if start else Status.PAUSED,
            kind="torrent",
            origin=source if isinstance(source, str) else "",
            title=desc["name"],
        )
        (torrents_dir() / f"{task.id}.torrent").write_bytes(data)
        return self._register(task)

    def _torrent_engine(self) -> TorrentEngine:
        if self._torrents is None:
            self._torrents = TorrentEngine(self.settings)
        return self._torrents

    def torrent_seeding(self, task_id: str) -> bool:
        return bool(self._torrents and self._torrents.is_seeding(task_id))

    def move_task(self, task_id: str, where: str) -> concurrent.futures.Future:
        """Reorder the queue: where is 'top', 'up', 'down' or 'bottom'."""
        return self._call(self._move_task(task_id, where))

    def remove_completed(self) -> concurrent.futures.Future:
        """Drop finished entries from the list (files are kept). Returns Future[int]."""
        return self._call(self._remove_completed())

    def fetch_bytes(self, url: str, limit: int = 2_000_000) -> concurrent.futures.Future:
        """Small helper for thumbnails. Returns Future[bytes]."""
        return self._call(self._fetch_bytes(url, limit))

    async def _move_task(self, task_id: str, where: str) -> None:
        ids = list(self.tasks.keys())
        if task_id not in ids:
            return
        i = ids.index(task_id)
        ids.pop(i)
        if where == "top":
            ids.insert(0, task_id)
        elif where == "bottom":
            ids.append(task_id)
        elif where == "up":
            ids.insert(max(0, i - 1), task_id)
        elif where == "down":
            ids.insert(min(len(ids), i + 1), task_id)
        else:
            ids.insert(i, task_id)
        self.tasks = {k: self.tasks[k] for k in ids}
        self._save()
        self._schedule_soon()

    async def _remove_completed(self) -> int:
        done = [t.id for t in self.tasks.values() if t.status == Status.COMPLETED and not t.pending]
        for tid in done:
            task = self.tasks.pop(tid)
            self._emit("removed", task)
        if done:
            self._save()
        return len(done)

    async def _fetch_bytes(self, url: str, limit: int, headers: dict[str, str] | None = None) -> bytes:
        """Read a whole (small) response body, stopping at `limit` bytes."""
        assert self._session
        async with self._session.get(url, headers=headers or {}, proxy=self.settings.proxy_for(url)) as resp:
            resp.raise_for_status()
            if resp.content_length and resp.content_length > limit:
                raise ValueError(f"response too large ({resp.content_length} bytes, limit {limit})")
            chunks: list[bytes] = []
            got = 0
            async for chunk in resp.content.iter_chunked(64 * 1024):
                chunks.append(chunk)
                got += len(chunk)
                if got >= limit:
                    break
            return b"".join(chunks)[:limit]

    # ------------------------------------------- background start (prefetch)
    @staticmethod
    def prefetch_dir() -> Path:
        return app_data_dir() / "prefetch"

    def prefetch(
        self, url: str, probe_result: ProbeResult, headers: dict[str, str] | None = None, referrer: str = ""
    ) -> concurrent.futures.Future:
        """Start fetching a file while the user still looks at the 'Download file info' dialog.
        The task is `pending`: invisible and unsaved. Follow up with adopt_prefetch (the user
        said yes; the data moves to the chosen place) or discard_prefetch. Future[DownloadTask]."""
        return self._call(self._prefetch(url, probe_result, headers, referrer))

    def adopt_prefetch(
        self,
        task_id: str,
        *,
        dest_dir: str | None = None,
        filename: str | None = None,
        connections: int | None = None,
        start: bool = True,
        checksum: str = "",
    ) -> concurrent.futures.Future:
        """Turn a background start into a normal download under the name and folder the user
        chose, keeping what has arrived so far. Future[DownloadTask]."""
        parsed = parse_checksum(checksum)
        checksum = f"{parsed[0]}:{parsed[1]}" if parsed else ""
        return self._call(self._adopt_prefetch(task_id, dest_dir, filename, connections, start, checksum))

    def discard_prefetch(self, task_id: str) -> concurrent.futures.Future:
        return self._call(self._discard_prefetch(task_id))

    async def _prefetch(self, url: str, pr: ProbeResult, headers: dict[str, str] | None, referrer: str) -> DownloadTask:
        import uuid

        headers = _strip_cookies_for_other_host(url, pr.final_url, headers)
        rule = self.settings.site_rule(pr.final_url) or self.settings.site_rule(url) or {}
        if rule.get("user_agent"):
            headers = {**(headers or {}), "User-Agent": str(rule["user_agent"])}
        task = DownloadTask(
            url=pr.final_url,
            filename=f"{uuid.uuid4().hex[:10]}-{pr.filename}",
            dest_dir=str(self.prefetch_dir()),
            size=pr.size,
            resumable=pr.resumable,
            connections=int(rule.get("connections") or 0) or self.settings.connections_per_download,
            headers=dict(headers or {}),
            etag=pr.etag,
            last_modified=pr.last_modified,
            status=Status.QUEUED,
            referrer=referrer,
            origin=url if url != pr.final_url else "",
            speed_limit=max(0, int(rule.get("speed_kb") or 0)) * 1024,
        )
        task.pending = True
        self._prefetch_names[task.id] = pr.filename
        self.tasks[task.id] = task
        self._schedule_soon()
        return task

    async def _stop_runner(self, task_id: str) -> None:
        runner = self._runners.get(task_id)
        if runner:
            runner.pause()
            for _ in range(100):
                if task_id not in self._runners:
                    break
                await asyncio.sleep(0.05)

    async def _adopt_prefetch(
        self,
        task_id: str,
        dest_dir: str | None,
        filename: str | None,
        connections: int | None,
        start: bool,
        checksum: str,
    ) -> DownloadTask:
        import shutil

        task = self.tasks.get(task_id)
        if task is None or not task.pending:
            raise KeyError(task_id)
        await self._stop_runner(task_id)  # its file is about to move
        name = filename or self._prefetch_names.pop(task_id, "") or task.filename
        self._prefetch_names.pop(task_id, None)
        folder = Path(self.settings.resolve_dest_dir(name, dest_dir))
        done = task.status == Status.COMPLETED
        target = folder / name
        n = 1
        while target.exists() or Path(str(target) + ".part").exists():  # never on top of another download
            target = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
            n += 1
        source = task.final_path if done else task.part_path
        destination = target if done else Path(str(target) + ".part")
        loop = asyncio.get_running_loop()

        def move() -> None:
            folder.mkdir(parents=True, exist_ok=True)
            if source.exists():
                shutil.move(str(source), str(destination))

        await loop.run_in_executor(None, move)
        task.dest_dir = str(folder)
        task.filename = target.name
        if connections:
            task.connections = max(1, min(32, int(connections)))
        task.checksum = checksum
        task.pending = False
        task.created_at = time.time()
        if not done:
            task.status = Status.QUEUED if start else Status.PAUSED
            task.error = None
        self.tasks[task.id] = self.tasks.pop(task.id)  # newest at the end of the list, like any added download
        self._emit("added", task)
        if done:
            self._emit(Status.COMPLETED.value, task)
            self._run_completion_command(task)
        self._prune()
        self._save()
        self._schedule_soon()
        return task

    async def _discard_prefetch(self, task_id: str) -> None:
        task = self.tasks.get(task_id)
        if task is None or not task.pending:
            return
        self._prefetch_names.pop(task_id, None)
        await self._remove_task(task_id, True)

    # ------------------------------------------------------ synchronisation
    def sync_queue(self, queue: str) -> concurrent.futures.Future:
        """Compare the finished files of a queue with the server now and fetch the changed ones
        again, replacing the old copies. Future[int] with how many were out of date."""
        return self._call(self._sync_queue(queue))

    async def _sync_queue(self, queue: str) -> int:
        changed = 0
        self._sync_last[queue] = self.clock()
        for task in list(self.tasks.values()):
            if task.status != Status.COMPLETED or task.kind != "file" or task.pending or is_ftp(task.url):
                continue
            if self.settings.queue_of(task.queue) != queue:
                continue
            try:
                pr = await self._probe(task.origin or task.url, task.headers or None)
            except Exception as exc:  # noqa: BLE001 - one unreachable file must not stop the others
                log.info("sync: could not check %r: %s", task.filename, exc)
                continue
            differs = bool(
                (pr.etag and task.etag and pr.etag != task.etag)
                or (pr.last_modified and task.last_modified and pr.last_modified != task.last_modified)
                or (pr.size and task.size and pr.size != task.size)
            )
            if not differs:
                continue
            log.info("sync: %r changed on the server, fetching it again", task.filename)
            try:
                task.final_path.unlink(missing_ok=True)  # the new copy takes the old one's place and name
            except OSError:
                pass
            task.url = pr.final_url
            task.size, task.resumable, task.etag, task.last_modified = pr.size, pr.resumable, pr.etag, pr.last_modified
            await self._redownload(task.id)
            changed += 1
        self._emit("synced", DownloadTask(url="", filename=queue, dest_dir="", note=str(changed)))
        return changed

    def _sync_tick(self) -> None:
        """Loop thread: start a comparison for every sync queue whose interval has passed."""
        if self._sync_timer is not None:
            self._sync_timer.cancel()
            self._sync_timer = None
        specs = [self.settings.queue_spec(name) for name in self.settings.queue_names()]
        due = [s for s in specs if s.sync_hours > 0]
        if not due or not self._loop:
            return
        now = self.clock()
        for spec in due:
            last = self._sync_last.get(spec.name)
            if last is None:
                self._sync_last[spec.name] = now  # the first comparison comes one interval after start
            elif now - last >= spec.sync_hours * 3600:
                asyncio.ensure_future(self._sync_queue(spec.name))
        self._sync_timer = self._loop.call_later(self.sync_poll, self._sync_tick)

    def restore_tasks(self, tasks: list[DownloadTask], positions: list[int] | None = None) -> concurrent.futures.Future:
        """Undo 'remove from list': put the entries back where they were. Finished ones return
        as they were; an unfinished one whose partial file is gone starts over when resumed."""
        return self._call(self._restore_tasks(list(tasks), list(positions or [])))

    async def _restore_tasks(self, tasks: list[DownloadTask], positions: list[int]) -> int:
        restored = 0
        order = list(self.tasks.values())
        for i, task in sorted(
            enumerate(tasks), key=lambda pair: positions[pair[0]] if pair[0] < len(positions) else 10**9
        ):
            if task.id in self.tasks or task.kind == "torrent":
                continue
            if task.status != Status.COMPLETED:
                if not task.part_path.exists():
                    task.segments = []
                task.status = Status.PAUSED
                task.error = None
            where = positions[i] if i < len(positions) else len(order)
            order.insert(max(0, min(where, len(order))), task)
            self.tasks = {t.id: t for t in order}
            restored += 1
        if restored:
            self._save()
        return restored

    def start_task(self, task_id: str) -> concurrent.futures.Future:
        return self._call(self._start_task(task_id))

    def pause_task(self, task_id: str) -> concurrent.futures.Future:
        return self._call(self._pause_task(task_id))

    def remove_task(self, task_id: str, delete_file: bool = False) -> concurrent.futures.Future:
        return self._call(self._remove_task(task_id, delete_file))

    def start_all(self, queue: str | None = None) -> concurrent.futures.Future:
        """Start everything that is stopped; with `queue`, only the files of that queue."""
        return self._call(self._start_all(queue))

    def pause_all(self, queue: str | None = None) -> concurrent.futures.Future:
        return self._call(self._pause_all(queue))

    def set_task_queue(self, task_ids: list[str], queue: str) -> concurrent.futures.Future:
        """Move downloads into a queue ('' = the main one). Its schedule and limit apply from now on."""
        return self._call(self._set_task_queue(list(task_ids), queue))

    def relocate_task(self, task_id: str, new_path: str) -> concurrent.futures.Future:
        """Move / rename: the finished file (or the partial data of a stopped download) goes to
        `new_path` and the list entry follows it. Raises if the target exists."""
        return self._call(self._relocate_task(task_id, new_path))

    def grab_links(
        self, url: str, headers: dict[str, str] | None = None, deep: bool = False, max_pages: int = 25
    ) -> concurrent.futures.Future:
        """Site grabber: Future[list[GrabbedLink]] with everything the page links to. With `deep`
        the pages it links to on the same site are read as well (at most `max_pages` of them)."""
        return self._call(self._grab_links(url, headers, deep, max_pages))

    def set_task_limit(self, task_id: str, bytes_per_sec: int) -> concurrent.futures.Future:
        """Per-download speed cap (0 = follow the global setting); applies immediately."""
        return self._call(self._set_task_field(task_id, "speed_limit", max(0, int(bytes_per_sec))))

    def set_task_connections(self, task_id: str, n: int) -> concurrent.futures.Future:
        """Change the connection count; a running download adds or retires workers on the fly."""
        return self._call(self._set_task_field(task_id, "connections", max(1, min(32, int(n)))))

    def set_task_description(self, task_id: str, text: str) -> concurrent.futures.Future:
        return self._call(self._set_task_field(task_id, "description", text.strip()))

    def set_task_url(self, task_id: str, url: str, headers: dict[str, str] | None = None) -> concurrent.futures.Future:
        """'Refresh download address': point an unfinished download at a new link (an expired
        one-time URL, another mirror). The bytes already on disk are kept; a running download
        picks the new address up the next time it is resumed. `headers` (fresh cookies from the
        browser) replace the stored ones of the same name."""
        return self._call(self._set_task_url(task_id, url.strip(), headers))

    def redownload(self, task_id: str) -> concurrent.futures.Future:
        """Fetch a plain file download again from the first byte (an existing finished file is kept)."""
        return self._call(self._redownload(task_id))

    def pause_queued(self, queue: str | None = None) -> concurrent.futures.Future:
        """'Stop queue': nothing new starts; downloads that are already running finish."""
        return self._call(self._pause_queued(queue))

    async def _set_task_field(self, task_id: str, name: str, value: Any) -> None:
        task = self.tasks.get(task_id)
        if task is None:
            return
        setattr(task, name, value)
        self._save()

    async def _set_task_url(self, task_id: str, url: str, headers: dict[str, str] | None = None) -> None:
        task = self.tasks.get(task_id)
        if task is None or task.kind != "file" or task.status == Status.COMPLETED:
            return
        if not url.lower().startswith(("http://", "https://", "ftp://")):
            raise ValueError("the new address must be an http://, https:// or ftp:// link")
        task.url = url
        task.origin = ""
        if headers:
            task.headers.update({k: v for k, v in headers.items() if isinstance(k, str) and isinstance(v, str)})
        self._retries.pop(task_id, None)
        if task.status == Status.ERROR:
            task.status = Status.PAUSED
            task.error = None
        self._save()

    async def _redownload(self, task_id: str) -> None:
        task = self.tasks.get(task_id)
        if task is None or task.kind not in ("file", "mega"):
            return
        runner = self._runners.get(task_id)
        if runner:
            runner.pause()
            for _ in range(100):
                if task_id not in self._runners:
                    break
                await asyncio.sleep(0.1)
        try:
            if task.part_path.exists():
                task.part_path.unlink()
        except OSError:
            pass
        task.segments = []
        task.completed_at = None
        task.error = None
        task.checksum_result = ""
        task.status = Status.QUEUED
        self._save()
        self._schedule_soon()

    def _in_queue(self, task: DownloadTask, queue: str | None) -> bool:
        return queue is None or self.settings.queue_of(task.queue) == queue

    async def _pause_queued(self, queue: str | None = None) -> None:
        for task in self.tasks.values():
            if task.status == Status.QUEUED and task.id not in self._runners and self._in_queue(task, queue):
                task.status = Status.PAUSED
        self._save()

    async def _set_task_queue(self, task_ids: list[str], queue: str) -> None:
        queue = self.settings.queue_of(queue)
        for tid in task_ids:
            task = self.tasks.get(tid)
            if task is not None:
                task.queue = queue
        self._save()
        self._window_was_open = None
        self._schedule_check()
        self._schedule_soon()

    async def _relocate_task(self, task_id: str, new_path: str) -> None:
        import shutil

        task = self.tasks.get(task_id)
        if task is None:
            return
        if task.kind == "torrent":
            raise ValueError("torrents cannot be moved from here")
        if task_id in self._runners or task.status in (Status.DOWNLOADING, Status.QUEUED):
            raise ValueError("stop the download before moving it")
        done = task.status == Status.COMPLETED
        if not done and task.kind == "media":
            raise ValueError("a video can be moved once it has finished")
        target = Path(new_path)
        if not target.name or target == task.final_path:
            return
        if target.exists() or (not done and Path(str(target) + ".part").exists()):
            raise FileExistsError(f"{target} already exists")
        source = task.final_path if done else task.part_path
        destination = target if done else Path(str(target) + ".part")
        loop = asyncio.get_running_loop()

        def move() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.exists():
                shutil.move(str(source), str(destination))

        await loop.run_in_executor(None, move)
        task.dest_dir = str(target.parent)
        task.filename = target.name
        self._save()

    async def _grab_links(
        self, url: str, headers: dict[str, str] | None, deep: bool, max_pages: int
    ) -> list[GrabbedLink]:
        first = decode_html(await self._fetch_bytes(url, 4_000_000, headers))
        links = {link.url: link for link in extract_links(first, url)}
        if deep:
            found = list(links.values())
            pages = [x.url for x in found if x.is_page and same_site(x.url, url) and x.url != url]
            for page in pages[: max(0, max_pages)]:
                try:
                    body = decode_html(await self._fetch_bytes(page, 4_000_000, headers))
                except Exception:  # noqa: BLE001 - one dead page must not lose the rest
                    continue
                for link in extract_links(body, page):
                    links.setdefault(link.url, link)
        return list(links.values())

    def update_settings(self, settings: Settings) -> concurrent.futures.Future:
        return self._call(self._update_settings(settings))

    def snapshot(self) -> list[DownloadTask]:
        """The downloads of the list (background starts that still wait for their dialog are left out)."""
        return [t for t in self.tasks.values() if not t.pending]

    def wait(self, task_id: str, timeout: float | None = None) -> DownloadTask:
        return self._call(self._wait(task_id)).result(timeout)

    @property
    def ipc_port(self) -> int | None:
        return self._ipc.port if self._ipc else None

    @property
    def api_port(self) -> int | None:
        """The port the local API really listens on, or None while it is off."""
        return self._api.port if self._api else None

    async def _restart_api(self) -> None:
        if self._api:
            await self._api.stop()
            self._api = None
        s = self.settings
        if not s.api_enabled or not s.api_token:
            return
        api = ApiServer(self, s.api_port, s.api_token)
        try:
            await api.start()
        except OSError as exc:
            log.warning("local API could not start on port %s: %s", s.api_port, exc)
            return
        self._api = api
        log.info("local API listening on 127.0.0.1:%s", api.port)

    def extract_task(self, task_id: str) -> concurrent.futures.Future:
        """Unpack a finished archive into a folder beside it. Future[str] with that folder."""
        return self._call(self._extract_task(task_id))

    async def _extract_task(self, task_id: str, delete_archive: bool = False) -> str:
        task = self.tasks.get(task_id)
        if task is None or task.status != Status.COMPLETED:
            raise ExtractError("only finished downloads can be unpacked")
        archive = task.final_path
        loop = asyncio.get_running_loop()
        try:
            target = await loop.run_in_executor(None, extract_archive, archive)
        except ExtractError as exc:
            log.warning("unpacking %r failed: %s", task.filename, exc)
            self._emit(
                "extract-failed", DownloadTask(url=task.url, filename=task.filename, dest_dir="", error=str(exc))
            )
            raise
        log.info("unpacked %r -> %s", task.filename, target)
        if delete_archive:
            try:
                archive.unlink()
            except OSError:
                pass
        self._emit("extracted", DownloadTask(url=task.url, filename=task.filename, dest_dir=str(target)))
        return str(target)

    async def _auto_extract(self, task: DownloadTask) -> None:
        try:
            await self._extract_task(task.id, self.settings.auto_extract_delete)
        except ExtractError:
            pass  # reported through the 'extract-failed' event

    # ------------------------------------------------------------ yt-dlp
    @staticmethod
    def ytdlp_version() -> tuple[str, bool]:
        """(version, from_downloaded_copy) of the yt-dlp currently in use."""
        return ytdlp_update.current_version()

    def update_ytdlp(self, force: bool = False, activate: bool = True) -> concurrent.futures.Future:
        """Check GitHub for a newer yt-dlp and download it into app data. Returns Future[str | None]:
        the new version, or None when already current. Emits 'ytdlp-updated' / 'ytdlp-current' /
        'ytdlp-failed' (version or error in task.filename / task.error)."""
        return self._call(self._update_ytdlp(force, activate))

    async def _update_ytdlp(self, force: bool, activate: bool, quiet: bool = False) -> str | None:
        assert self._session
        proxy = self.settings.proxy_for(ytdlp_update.DOWNLOAD_URL)
        stub = DownloadTask(url=ytdlp_update.DOWNLOAD_URL, filename="", dest_dir="")
        try:
            current, _managed = ytdlp_update.current_version()
            latest = await ytdlp_update.fetch_latest_version(self._session, proxy)
            if not force and not ytdlp_update.is_newer(latest, current):
                stub.filename = current
                self._emit("ytdlp-current", stub)
                return None
            version = await ytdlp_update.download_latest(self._session, proxy)
            if activate:
                loop = asyncio.get_running_loop()
                activated = await loop.run_in_executor(None, ytdlp_update.activate_managed)
                if activated is None:
                    raise ValueError(f"downloaded yt-dlp {version} could not be loaded; keeping the bundled copy")
            stub.filename = version
            log.info("yt-dlp updated %s -> %s", current, version)
            self._emit("ytdlp-updated", stub)
            return version
        except Exception as exc:  # noqa: BLE001
            log.warning("yt-dlp update failed: %s", exc)
            stub.error = f"{type(exc).__name__}: {exc}"
            self._emit("ytdlp-failed", stub)
            if quiet:
                return None
            raise

    def install_ffmpeg(self) -> concurrent.futures.Future:
        """Download a static ffmpeg build through the normal queue and unpack it into app data.
        Emits 'ffmpeg-ready' or 'ffmpeg-failed' on the event callback. Returns Future[DownloadTask]."""
        return self._call(self._install_ffmpeg())

    async def _install_ffmpeg(self) -> DownloadTask:
        from .media import FFMPEG_URL, managed_ffmpeg_dir

        target = managed_ffmpeg_dir() / "download"
        task = await self._add(FFMPEG_URL, str(target), "ffmpeg-win64.zip", None, None, True, None, "")
        task.title = "ffmpeg (video merging tool)"
        self._ffmpeg_task_id = task.id
        return task

    async def _after_ffmpeg_download(self, task: DownloadTask) -> None:
        from .media import install_ffmpeg_from_zip

        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, install_ffmpeg_from_zip, task.final_path)
            self.settings.ffmpeg_path = ""  # auto-detect now finds the managed copy
            self.settings.save()
            self._emit("ffmpeg-ready", task)
        except Exception as exc:  # noqa: BLE001
            task.status = Status.ERROR
            task.error = f"could not unpack ffmpeg: {exc}"
            self._emit("ffmpeg-failed", task)
        finally:
            try:
                task.final_path.unlink()
                self.tasks.pop(task.id, None)
                self._emit("removed", task)
            except OSError:
                pass
            self._save()

    # -------------------------------------------------------- loop-side impl
    async def _probe(self, url: str, headers: dict[str, str] | None) -> ProbeResult:
        assert self._session
        hdrs = dict(headers or {})
        saved = None if "Authorization" in hdrs else self.auth_header_for(url)
        if saved:
            hdrs["Authorization"] = saved
        try:
            if is_ftp(url):
                loop = asyncio.get_running_loop()
                return await loop.run_in_executor(None, probe_ftp, url, hdrs.get("Authorization"))
            return await probe(self._session, url, hdrs, proxy=self.settings.proxy_for(url))
        except AuthRequiredError:
            if saved:
                self.credentials.remove(host_of(url))  # the stored login no longer works
            raise

    async def _extract_media(self, url: str, headers: dict[str, str] | None) -> MediaInfo:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, lambda: extract_media(url, headers, self.settings.proxy or None, self.ffmpeg)
        )

    async def _add(
        self,
        url: str,
        dest_dir: str | None,
        filename: str | None,
        connections: int | None,
        headers: dict[str, str] | None,
        start: bool,
        pr: ProbeResult | None,
        referrer: str,
        allow_duplicate: bool = True,
        checksum: str = "",
    ) -> DownloadTask:
        if not allow_duplicate:
            existing = self.find_duplicate(url)
            if existing is not None:
                raise DuplicateError(existing)
        if pr is None:
            pr = await self._probe(url, headers)
        if not allow_duplicate and pr.final_url != url:
            existing = self.find_duplicate(pr.final_url)
            if existing is not None:
                raise DuplicateError(existing)
        headers = _strip_cookies_for_other_host(url, pr.final_url, headers)
        rule = self.settings.site_rule(pr.final_url) or self.settings.site_rule(url) or {}
        if rule.get("user_agent"):
            headers = {**(headers or {}), "User-Agent": str(rule["user_agent"])}
        if not connections and rule.get("connections"):
            connections = max(1, min(32, int(rule["connections"])))
        name = filename or pr.filename
        task = DownloadTask(
            url=pr.final_url,
            filename=name,
            dest_dir=self.settings.resolve_dest_dir(name, dest_dir),
            size=pr.size,
            resumable=pr.resumable,
            connections=connections or self.settings.connections_per_download,
            headers=dict(headers or {}),
            etag=pr.etag,
            last_modified=pr.last_modified,
            status=Status.QUEUED if start else Status.PAUSED,
            referrer=referrer,
            origin=url if url != pr.final_url else "",
            checksum=checksum,
            speed_limit=max(0, int(rule.get("speed_kb") or 0)) * 1024,
        )
        return self._register(task)

    async def _add_media(
        self,
        info: MediaInfo,
        selector: str,
        dest_dir: str | None,
        filename: str | None,
        headers: dict[str, str] | None,
        start: bool,
        ext: str,
        client: str = "",
        postprocess: str = "",
        thumbnail: str = "",
        subtitles: str = "",
    ) -> DownloadTask:
        name = filename or f"{info.filename_base}.{ext}"
        task = DownloadTask(
            url=info.url,
            filename=name,
            dest_dir=self.settings.resolve_dest_dir(name, dest_dir),
            size=None,
            resumable=True,
            connections=1,
            headers=dict(headers or {}),
            status=Status.QUEUED if start else Status.PAUSED,
            kind="media",
            media_format=selector,
            media_client=client,
            media_postprocess=postprocess,
            title=info.title,
            thumbnail=thumbnail or (info.thumbnail or ""),
            media_subs=subtitles,
        )
        return self._register(task)

    async def _extract_playlist(self, url: str, headers: dict[str, str] | None) -> PlaylistInfo:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: extract_playlist(url, headers, self.settings.proxy or None))

    async def _add_playlist(
        self,
        playlist: PlaylistInfo,
        entries: list[PlaylistEntry],
        quality: str,
        dest_dir: str | None,
        subfolder: bool,
        numbering: bool,
        subtitles: str,
        headers: dict[str, str] | None,
        start: bool,
    ) -> list[DownloadTask]:
        from .probe import sanitize_filename

        fmt = playlist_format(quality, self.ffmpeg is not None, playlist.extractor)
        folder = self.settings.resolve_dest_dir(f"x.{fmt.ext}", dest_dir)
        if subfolder:
            folder = str(Path(folder) / (sanitize_filename(playlist.title)[:80].strip(" .") or "Playlist"))
        width = max(2, len(str(max((e.index for e in entries), default=1))))
        tasks: list[DownloadTask] = []
        for entry in entries:
            base = sanitize_filename(entry.title)[:110] or f"video {entry.index}"
            if numbering:
                base = f"{str(entry.index).zfill(width)} - {base}"
            info = MediaInfo(url=entry.url, title=entry.title, extractor=playlist.extractor, duration=entry.duration)
            tasks.append(
                await self._add_media(
                    info,
                    fmt.selector,
                    folder,
                    f"{base}.{fmt.ext}",
                    headers,
                    start,
                    fmt.ext,
                    fmt.client,
                    fmt.postprocess,
                    "",
                    subtitles,
                )  # fmt: skip
            )
        return tasks

    def _register(self, task: DownloadTask) -> DownloadTask:
        log.info(
            "added %s %r (%s) from %s",
            task.kind,
            task.filename,
            f"{task.size} bytes" if task.size else "size unknown",
            task.origin or task.url,
        )
        self.tasks[task.id] = task
        self._emit("added", task)
        self._prune()
        self._save()
        self._schedule_soon()
        return task

    async def _start_task(self, task_id: str) -> None:
        task = self.tasks.get(task_id)
        if not task or task.status in (Status.DOWNLOADING, Status.COMPLETED, Status.QUEUED):
            return
        task.status = Status.QUEUED
        task.error = None
        task.note = ""
        self._retries.pop(task_id, None)  # a manual start gets the full set of automatic retries again
        self._save()
        self._schedule_soon()

    async def _pause_task(self, task_id: str) -> None:
        task = self.tasks.get(task_id)
        if not task:
            return
        runner = self._runners.get(task_id)
        if runner:
            runner.pause()
        elif task.status == Status.QUEUED:
            task.status = Status.PAUSED
            self._save()

    async def _remove_task(self, task_id: str, delete_file: bool) -> None:
        task = self.tasks.get(task_id)
        if not task:
            return
        runner = self._runners.get(task_id)
        if runner:
            runner.pause()
            for _ in range(100):
                if task_id not in self._runners:
                    break
                await asyncio.sleep(0.1)
        self.tasks.pop(task_id, None)
        try:
            if task.kind == "torrent":
                if self._torrents:
                    self._torrents.forget(task, delete_file)
                if delete_file and task.final_path.exists():
                    import shutil

                    if task.final_path.is_dir():
                        shutil.rmtree(task.final_path, ignore_errors=True)
                    else:
                        task.final_path.unlink()
            if task.part_path.exists():
                task.part_path.unlink()
            if task.kind == "media":
                for leftover in Path(task.dest_dir).glob(f"{Path(task.filename).stem}*.part*"):
                    leftover.unlink()
            if delete_file and task.status == Status.COMPLETED and task.final_path.exists() and task.kind != "torrent":
                task.final_path.unlink()
        except OSError:
            pass
        self._emit("removed", task)
        self._save()
        self._schedule_soon()

    async def _start_all(self, queue: str | None = None) -> None:
        for task in self.tasks.values():
            if task.status in (Status.PAUSED, Status.ERROR) and self._in_queue(task, queue):
                task.status = Status.QUEUED
                task.error = None
        self._save()
        self._schedule_soon()

    async def _pause_all(self, queue: str | None = None) -> None:
        for task in self.tasks.values():
            if task.status == Status.QUEUED and self._in_queue(task, queue):
                task.status = Status.PAUSED
        for runner in self._runners.values():
            if self._in_queue(runner.task, queue):
                runner.pause()
        self._save()

    async def _update_settings(self, settings: Settings) -> None:
        old_ua = self.settings.user_agent
        old_proxy = self.settings.proxy
        old_api = (self.settings.api_enabled, self.settings.api_port, self.settings.api_token)
        self.settings = settings
        settings.save()
        if (settings.api_enabled, settings.api_port, settings.api_token) != old_api:
            await self._restart_api()
        if (settings.user_agent, settings.proxy) != (old_ua, old_proxy) and self._session:
            await self._session.close()
            self._session = self._make_session()
        if self._session:
            self._mega = MegaClient(self._session, settings.proxy_for("https://mega.nz"))
        if self._torrents:
            self._torrents.apply_settings(settings)
        for runner in self._runners.values():  # the speed limiter switch acts on running downloads too
            if hasattr(runner, "speed_limit"):
                runner.speed_limit = settings.speed_limit_bytes
        self._window_was_open = None  # re-evaluate the scheduler window with the new settings
        self._quota_tick()
        self._sync_tick()
        self._schedule_check()
        self._schedule_soon()

    async def _wait(self, task_id: str) -> DownloadTask:
        while True:
            task = self.tasks.get(task_id)
            if not task:
                raise KeyError(task_id)
            if task.status not in (Status.QUEUED, Status.DOWNLOADING):
                return task
            await asyncio.sleep(0.1)

    # ------------------------------------------------------------------ IPC
    async def _handle_ipc(self, msg: dict[str, Any]) -> dict[str, Any]:
        cmd = msg.get("cmd")
        if cmd == "ping":
            return {"ok": True, "pid": __import__("os").getpid()}
        if cmd == "hello":
            # The browser extension announces itself (on install and on browser start).
            if not self.settings.extension_seen:
                self.settings.extension_seen = True
                self.settings.save()
            self._emit("extension-connected", DownloadTask(url="", filename=str(msg.get("version", "")), dest_dir=""))
            return {"ok": True}
        if cmd in ("add", "show", "grab"):
            if self.on_ipc:
                loop = asyncio.get_running_loop()
                resp = await loop.run_in_executor(None, self.on_ipc, msg)
                if resp is not None:
                    return resp
            if cmd == "add":
                # Headless fallback (no GUI attached): pages go to yt-dlp, files to the segment engine.
                url = str(msg.get("url", ""))
                headers = {k: v for k, v in (msg.get("headers") or {}).items() if isinstance(v, str)}
                try:
                    task = await self._add_smart(
                        url,
                        None,
                        msg.get("filename") or None,
                        headers,
                        str(msg.get("referrer", "")),
                        str(msg.get("kind") or "auto"),
                    )
                except Exception as exc:  # noqa: BLE001
                    return {"ok": False, "error": str(exc)}
                return {"ok": True, "id": task.id}
            return {"ok": True}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    # ----------------------------------------------------------- scheduling
    def _schedule_soon(self) -> None:
        if self._loop:
            self._loop.call_soon(self._schedule)

    def _schedule(self) -> None:
        if not self._quota_open():
            return  # the download limit is used up; _quota_tick starts things again when there is room
        # Every queue has its own time window and its own number of simultaneous downloads.
        settings = self.settings
        active: dict[str, int] = {}
        for running in self._runners.values():
            q = settings.queue_of(running.task.queue)
            active[q] = active.get(q, 0) + 1
        open_now: dict[str, bool] = {}
        limit: dict[str, int] = {}
        for task in self.tasks.values():
            if task.status == Status.QUEUED and task.id not in self._runners:
                queue = settings.queue_of(task.queue)
                if queue not in open_now:
                    open_now[queue] = self._window_open(queue)  # closed: _schedule_check re-dispatches later
                    limit[queue] = settings.queue_spec(queue).concurrent
                if not open_now[queue] or active.get(queue, 0) >= limit[queue]:
                    continue
                runner: Runner
                if task.kind == "media":
                    runner = MediaRunner(
                        task,
                        ffmpeg=self.ffmpeg,
                        proxy=self.settings.proxy or None,
                        max_retries=self.settings.max_retries,
                        embed_metadata=self.settings.embed_metadata,
                        embed_thumbnail=self.settings.embed_thumbnail,
                    )
                elif task.kind == "torrent":
                    runner = TorrentRunner(
                        task,
                        self._torrent_engine(),
                        speed_limit=self.settings.speed_limit_bytes,
                        seed=self.settings.torrent_seed,
                        trackers=self.settings.torrent_trackers,
                    )
                elif task.kind == "mega":
                    assert self._session and self._mega
                    runner = MegaRunner(
                        task,
                        self._session,
                        client=self._mega,
                        max_retries=self.settings.max_retries,
                        speed_limit=self.settings.speed_limit_bytes,
                        proxy=self.settings.proxy_for(task.url),
                    )
                elif is_ftp(task.url):
                    assert self._session
                    runner = FtpRunner(
                        task,
                        self._session,
                        max_retries=self.settings.max_retries,
                        speed_limit=self.settings.speed_limit_bytes,
                        auth_header=self.auth_header_for(task.url),
                    )
                else:
                    assert self._session
                    runner = TaskRunner(
                        task,
                        self._session,
                        max_retries=self.settings.max_retries,
                        speed_limit=self.settings.speed_limit_bytes,
                        proxy=self.settings.proxy_for(task.url),
                        auth_header=self.auth_header_for(task.url),
                    )
                self._runners[task.id] = runner
                asyncio.ensure_future(self._run(runner))
                active[queue] = active.get(queue, 0) + 1
        self._arm_save_timer()

    async def _run(self, runner: Runner) -> None:
        task = runner.task
        self._emit("started", task)
        log.info("start %r: %s, %d connection(s)", task.filename, task.kind, task.connections)
        t0 = time.monotonic()
        try:
            await runner.run()
        finally:
            took = time.monotonic() - t0
            if task.status == Status.ERROR:
                log.warning("failed %r after %.1fs at %d bytes: %s", task.filename, took, task.downloaded, task.error)
            elif task.status == Status.COMPLETED:
                log.info("completed %r: %s bytes in %.1fs -> %s", task.filename, task.size, took, task.final_path)
            else:
                log.info("%s %r at %d bytes", task.status.value, task.filename, task.downloaded)
            self._runners.pop(task.id, None)
            if task.id in self._held:
                self._held.discard(task.id)
                if task.status == Status.PAUSED:
                    task.status = Status.QUEUED  # stopped by the scheduler, not the user: run again later
            if task.status == Status.ERROR:
                self._plan_retry(task)
            self._emit(task.status.value, task)
            if task.status == Status.COMPLETED:
                self._retries.pop(task.id, None)
                if task.id != getattr(self, "_ffmpeg_task_id", None) and not task.pending:
                    self._run_completion_command(task)
                    if self.settings.auto_extract and task.kind in ("file", "mega") and can_extract(task.final_path):
                        asyncio.ensure_future(self._auto_extract(task))
                self._prune()
            self._save()
            self._schedule_soon()
        if task.status == Status.COMPLETED and task.id == getattr(self, "_ffmpeg_task_id", None):
            await self._after_ffmpeg_download(task)

    # ------------------------------------------------------ download limits
    def quota_used(self) -> int:
        """Bytes received inside the current limit window (thread-safe)."""
        return sum(n for _t, n in list(self._quota_log))

    def _quota_open(self) -> bool:
        s = self.settings
        return not s.quota_enabled or s.quota_mb <= 0 or self.quota_used() < s.quota_mb * 1024 * 1024

    def quota_note(self) -> str:
        """'' while downloads may run, else when the limit lets them continue (thread-safe)."""
        s = self.settings
        if self._quota_open():
            return ""
        limit = s.quota_mb * 1024 * 1024
        window = max(1, s.quota_hours) * 3600
        used = self.quota_used()
        resume_at = self.clock() + window
        for when, n in list(self._quota_log):
            used -= n
            if used < limit:
                resume_at = when + window
                break
        return (
            f"download limit reached ({s.quota_mb} MB in {s.quota_hours} h), "
            f"continues at {datetime.fromtimestamp(resume_at).strftime('%H:%M')}"
        )

    def _quota_tick(self) -> None:
        """Loop thread, about once a second while the limit is on: count what arrived, hold the
        downloads when the allowance is used up and release them when the window has moved on."""
        if self._quota_timer is not None:
            self._quota_timer.cancel()
            self._quota_timer = None
        s = self.settings
        if not s.quota_enabled:
            self._quota_log.clear()
            self._quota_last = {}
            if self._quota_blocked:
                self._quota_blocked = False
                self._schedule_soon()
            return
        now = self.clock()
        seen: dict[str, int] = {}
        for tid, runner in self._runners.items():
            got = runner.task.downloaded
            before = self._quota_last.get(tid, got)  # bytes a resumed download already had do not count
            if got > before:
                self._quota_log.append((now, got - before))
            seen[tid] = got
        self._quota_last = seen
        horizon = now - max(1, s.quota_hours) * 3600
        while self._quota_log and self._quota_log[0][0] < horizon:
            self._quota_log.popleft()
        if not self._quota_open():
            if not self._quota_blocked:
                log.info("download limit reached: %d MB in %d h; holding downloads", s.quota_mb, s.quota_hours)
            self._quota_blocked = True
            for tid, runner in list(self._runners.items()):
                self._held.add(tid)
                runner.pause()
        elif self._quota_blocked:
            self._quota_blocked = False
            log.info("download limit: room again, continuing")
            self._schedule_soon()
        if self._loop:
            self._quota_timer = self._loop.call_later(self.quota_poll, self._quota_tick)

    # ---------------------------------------------------------- zip preview
    def zip_contents(self, url: str, size: int, headers: dict[str, str] | None = None) -> concurrent.futures.Future:
        """Future[list[ZipEntry]]: the files inside a zip on a server, read without downloading it."""
        return self._call(self._zip_contents(url, size, headers))

    async def _zip_contents(self, url: str, size: int, headers: dict[str, str] | None):
        from .zipview import list_remote_zip

        assert self._session
        hdrs = dict(headers or {})
        saved = None if "Authorization" in hdrs else self.auth_header_for(url)
        if saved:
            hdrs["Authorization"] = saved
        return await list_remote_zip(self._session, url, size, hdrs, self.settings.proxy_for(url))

    def download_zip_entries(
        self, url: str, entries: list, dest_dir: str, headers: dict[str, str] | None = None
    ) -> concurrent.futures.Future:
        """Fetch only the chosen files out of a zip on a server into `dest_dir` (their folders
        inside the archive are kept). Future[list[str]] with the paths written."""
        return self._call(self._download_zip_entries(url, list(entries), dest_dir, headers))

    async def _download_zip_entries(self, url: str, entries: list, dest_dir: str, headers) -> list[str]:
        from .extract import _inside
        from .zipview import ZipPreviewError, fetch_entry

        assert self._session
        hdrs = dict(headers or {})
        saved = None if "Authorization" in hdrs else self.auth_header_for(url)
        if saved:
            hdrs["Authorization"] = saved
        root = Path(dest_dir)
        written: list[str] = []
        for entry in entries:
            if not _inside(root, entry.name):
                raise ZipPreviewError(f"refused: '{entry.name}' would be written outside the target folder")
            target = root / entry.name
            await fetch_entry(self._session, url, entry, target, hdrs, self.settings.proxy_for(url))
            if not entry.is_dir:
                written.append(str(target))
        log.info("fetched %d file(s) out of %s", len(written), url)
        return written

    # ------------------------------------------------- retry and completion
    def _plan_retry(self, task: DownloadTask) -> None:
        """A download that failed on a network or server hiccup tries again by itself after a pause."""
        s = self.settings
        used = self._retries.get(task.id, 0)
        if not self._loop or s.auto_retry_count <= 0 or used >= s.auto_retry_count:
            return
        if not is_transient_error(task.error):
            return
        self._retries[task.id] = used + 1
        delay = max(1.0, float(s.auto_retry_delay))
        task.note = f"retry {used + 1} of {s.auto_retry_count} in {int(delay)} s"
        log.info(
            "will retry %r in %.0fs (%d of %d): %s", task.filename, delay, used + 1, s.auto_retry_count, task.error
        )
        self._loop.call_later(delay, self._retry_now, task.id)

    def _retry_now(self, task_id: str) -> None:
        task = self.tasks.get(task_id)
        if task is None or task.status != Status.ERROR:
            return  # removed, or the user already resumed or redownloaded it
        task.status = Status.QUEUED
        task.error = None
        task.note = ""
        self._save()
        self._schedule_soon()

    def _run_completion_command(self, task: DownloadTask) -> None:
        """Settings › 'Run after each download' (a virus scanner, a script). Never blocks the engine."""
        import subprocess

        args = completion_command(self.settings.on_complete_command, task.final_path)
        if not args:
            return
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(args, close_fds=True, creationflags=flags)  # noqa: S603 - the user's own command
            log.info("ran completion command for %r: %s", task.filename, args[0])
        except OSError as exc:
            log.warning("completion command failed for %r: %s", task.filename, exc)

    # ------------------------------------------------------------ scheduler
    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.clock())

    def _window_open(self, queue: str = MAIN_QUEUE) -> bool:
        return _schedule.is_open(self.settings.queue_spec(queue), self._now())

    def schedule_note(self, queue: str = MAIN_QUEUE) -> str:
        """'' when the queue runs freely, else 'starts at 23:00' / 'stops at 07:00' (thread-safe)."""
        return _schedule.describe(self.settings.queue_spec(self.settings.queue_of(queue)), self._now())

    def _schedule_check(self) -> None:
        """Periodic (loop thread): notice a queue's window opening or closing and act on it."""
        if self._sched_timer is not None:
            self._sched_timer.cancel()  # also called directly; never leave two poll chains running
            self._sched_timer = None
        settings = self.settings
        queues = [MAIN_QUEUE, *settings.queue_names()]
        state = {q: self._window_open(q) for q in queues}
        if self._window_was_open is None:
            self._window_was_open = state
        else:
            before, self._window_was_open = self._window_was_open, state
            for queue, open_now in state.items():
                if open_now == before.get(queue, open_now):
                    continue
                label = queue or "main queue"
                log.info("scheduler: %s %s", label, "opened" if open_now else "closed: pausing its downloads")
                if open_now:
                    self._schedule_soon()
                else:
                    for tid, runner in list(self._runners.items()):
                        if settings.queue_of(runner.task.queue) == queue:
                            self._held.add(tid)
                            runner.pause()
        if self._loop and any(settings.queue_spec(q).schedule_enabled for q in queues):
            self._sched_timer = self._loop.call_later(self.schedule_poll, self._schedule_check)

    def _arm_save_timer(self) -> None:
        if self._save_timer or not self._runners or not self._loop:
            return

        def tick() -> None:
            self._save_timer = None
            if self._runners:
                self._save()
                self._arm_save_timer()

        self._save_timer = self._loop.call_later(2.0, tick)

    # ---------------------------------------------------------- persistence
    def _emit(self, event: str, task: DownloadTask) -> None:
        if task.pending:
            return  # a background start is nobody's business until it is adopted
        if self.on_event:
            try:
                self.on_event(event, task)
            except Exception:  # noqa: BLE001
                pass

    def _load(self) -> None:
        tasks, self._interrupted = self.history.load()
        for task in tasks:
            self.tasks[task.id] = task
        self._prune()
        if self.settings.auto_resume:
            for tid in self._interrupted:
                t = self.tasks.get(tid)
                if t and t.status == Status.PAUSED:
                    t.status = Status.QUEUED

    def _save(self) -> None:
        self.history.save([t for t in self.tasks.values() if not t.pending])

    def _prune(self) -> None:
        """Keep at most settings.history_limit finished entries (oldest go first; files stay)."""
        removed = prune_completed(self.tasks, self.settings.history_limit)
        for t in removed:
            self._emit("removed", t)
        if removed:
            log.info("history: dropped %d old finished entries (limit %d)", len(removed), self.settings.history_limit)


def completion_command(template: str, path: Path) -> list[str] | None:
    """Turn the 'run after each download' setting into an argument list. {file} stands for the
    finished file (it is appended when the template does not mention it); %VARS% are expanded.
    The command is never passed through a shell."""
    import os
    import shlex

    template = os.path.expandvars(template.strip())
    if not template:
        return None
    try:
        parts = shlex.split(template, posix=False)
    except ValueError:
        return None
    if not parts:
        return None
    args = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] == '"' else p for p in parts]
    if not any("{file}" in a for a in args):
        args.append("{file}")
    return [a.replace("{file}", str(path)) for a in args]


def _strip_cookies_for_other_host(url: str, final_url: str, headers: dict[str, str] | None) -> dict[str, str] | None:
    """Browser cookies belong to the page's site. When the link redirects to another host (a CDN,
    a mirror), sending them there would leak the session, so they are dropped."""
    if not headers or host_of(url) == host_of(final_url):
        return headers
    kept = {k: v for k, v in headers.items() if k.lower() != "cookie"}
    if len(kept) != len(headers):
        log.info("dropping cookies: %s redirected to %s", host_of(url), host_of(final_url))
    return kept
