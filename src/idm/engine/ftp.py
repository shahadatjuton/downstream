"""FTP downloads: ftp://[user:password@]host[:port]/path, with resume (REST) and several
connections at once, through the same segment machinery as HTTP downloads.

ftplib is blocking, so each segment is fetched on a worker thread while the asyncio side keeps
supervising. A login comes from the address itself, from the login typed in the add dialog, or
from the saved logins; without one the download is anonymous.
"""

from __future__ import annotations

import asyncio
import base64
import ftplib
import time
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

from .download import CHUNK_SIZE, UNKNOWN, DownloadError, Segment, TaskRunner
from .probe import AuthRequiredError, ProbeResult, filename_from_url

TIMEOUT = 30


@dataclass
class FtpTarget:
    host: str
    port: int
    user: str
    password: str
    path: str


def is_ftp(url: str) -> bool:
    return url.lower().startswith("ftp://")


def parse_ftp_url(url: str) -> FtpTarget:
    u = urlparse(url)
    if u.scheme.lower() != "ftp" or not u.hostname:
        raise DownloadError("not an ftp:// address")
    return FtpTarget(
        host=u.hostname,
        port=u.port or 21,
        user=unquote(u.username or ""),
        password=unquote(u.password or ""),
        path=unquote(u.path) or "/",
    )


def decode_basic(header: str | None) -> tuple[str, str] | None:
    """('user', 'password') from an HTTP 'Basic …' header: how the app carries a typed login."""
    if not header or not header.lower().startswith("basic "):
        return None
    try:
        user, _, password = base64.b64decode(header[6:].strip()).decode("utf-8").partition(":")
    except (ValueError, UnicodeDecodeError):
        return None
    return user, password


def _login(target: FtpTarget, auth_header: str | None, url: str) -> ftplib.FTP:
    user, password = target.user, target.password
    if not user:
        typed = decode_basic(auth_header)
        if typed:
            user, password = typed
    ftp = ftplib.FTP()  # noqa: S321 - FTP is what the user asked to download from
    ftp.connect(target.host, target.port, timeout=TIMEOUT)
    try:
        ftp.login(user or "anonymous", password or ("anonymous@" if not user else ""))
    except ftplib.error_perm as exc:
        ftp.close()
        if str(exc).startswith(("530", "331", "332")):
            raise AuthRequiredError(url, "FTP login") from exc
        raise
    ftp.voidcmd("TYPE I")
    return ftp


def probe_ftp(url: str, auth_header: str | None = None) -> ProbeResult:
    """Blocking: log in, ask for the file's size and whether the server can resume (REST)."""
    target = parse_ftp_url(url)
    ftp = _login(target, auth_header, url)
    try:
        try:
            size = ftp.size(target.path)
        except ftplib.error_perm as exc:
            raise DownloadError(f"FTP: {str(exc)[:120] or 'file not found'}") from exc
        resumable = False
        if size:
            try:
                ftp.sendcmd("REST 1")
                ftp.sendcmd("REST 0")
                resumable = True
            except ftplib.Error:
                resumable = False
    finally:
        try:
            ftp.quit()
        except (ftplib.Error, OSError, EOFError):
            ftp.close()
    return ProbeResult(
        url=url,
        final_url=url,
        size=size,
        resumable=resumable,
        filename=filename_from_url(url),
        content_type="application/octet-stream",
    )


class FtpRunner(TaskRunner):
    """TaskRunner whose segments come over FTP instead of HTTP."""

    async def _download_segment(self, seg: Segment, fh) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._fetch, seg, fh)
        if self._stop.is_set():
            return
        if seg.end == UNKNOWN:
            seg.end = seg.start + seg.downloaded - 1
            self.task.size = seg.end + 1
        elif not seg.done:
            raise DownloadError(f"connection closed early at byte {seg.position} (expected up to {seg.end})")

    def _fetch(self, seg: Segment, fh) -> None:
        task = self.task
        target = parse_ftp_url(task.url)
        ftp = _login(target, task.headers.get("Authorization") or self.auth_header, task.url)
        conn = None
        try:
            start = seg.position
            if start and not task.resumable:
                raise DownloadError("this FTP server cannot resume")
            conn = ftp.transfercmd(f"RETR {target.path}", rest=start or None)
            conn.settimeout(60)
            fh.seek(start)
            while not self._stop.is_set():
                want = CHUNK_SIZE
                if seg.end != UNKNOWN:
                    room = seg.end - seg.position + 1  # re-read every time: the segment may have been split
                    if room <= 0:
                        break
                    want = min(want, room)
                chunk = conn.recv(want)
                if not chunk:
                    break
                fh.write(chunk)
                seg.downloaded += len(chunk)
                self._record(len(chunk))
                if seg.done:
                    break
                self._throttle_blocking()
            fh.flush()
        finally:
            # The transfer is usually cut short on purpose (segment end, pause): just drop both sockets.
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass
            ftp.close()

    def _throttle_blocking(self) -> None:
        limit = self.effective_limit
        if limit != self._limit_seen:
            self._limit_seen = limit
            self._limit_t0 = time.monotonic()
            self._limit_bytes = 0
        if limit <= 0:
            return
        elapsed = time.monotonic() - self._limit_t0
        expected = self._limit_bytes / limit
        if expected > elapsed:
            time.sleep(min(expected - elapsed, 2.0))
