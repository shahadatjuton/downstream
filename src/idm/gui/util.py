"""Small formatting helpers shared by the GUI and CLI."""

from __future__ import annotations

import re
from datetime import datetime

_URL_RE = re.compile(r"^(?:https?|ftp)://\S+$", re.IGNORECASE)
_MAGNET_RE = re.compile(r"^magnet:\?\S+$", re.IGNORECASE)


_HTTP_CODE = re.compile(r"(?:HTTP\s+|status[=:]\s*|\b)([1-5]\d\d)\b(?:,\s*message=|\b)")


def short_error(error: str | None) -> str:
    """'HTTP 403' / 'Forbidden' style summary of an engine error for a narrow column."""
    if not error:
        return ""
    name, _, rest = error.partition(":")
    text = (rest.strip() or name) if name.endswith("Error") else error
    m = re.search(r"\b([1-5]\d\d)\b", text)
    if m and ("HTTP" in text or "message=" in text or "status" in text.lower()):
        reason = re.search(r"message='([^']*)'", text)
        return f"HTTP {m.group(1)}" + (f" {reason.group(1)}" if reason and reason.group(1) else "")
    low = text.lower()
    if "timeout" in low or "timed out" in low:
        return "Timed out"
    if "cannot connect" in low or "connection refused" in low or "getaddrinfo" in low:
        return "Cannot connect"
    if "no space" in low or "errno 28" in low:
        return "Disk full"
    if "permission" in low or "errno 13" in low:
        return "Access denied"
    return text if len(text) <= 40 else text[:39] + "…"


_HTTP_ADVICE = {
    400: "The server did not understand the request (400). The link may be incomplete.",
    401: "The server wants a username and password (401). Add them under Properties or Settings › Sites.",
    403: "The server refused access (403). The link has probably expired: copy a fresh one from the page.",
    404: "The file is not on the server (404). It may have been moved or deleted.",
    405: "The server does not allow downloading this link directly (405).",
    408: "The server gave up waiting (408). Try again in a moment.",
    410: "The file has been removed from the server for good (410).",
    416: "The server cannot continue from where the download stopped (416). Restart it from the beginning.",
    429: "The server is limiting how fast you download (429). Wait a bit, or use fewer connections.",
    500: "The server ran into a problem (500). Try again later.",
    502: "The server is not responding properly (502). Try again later.",
    503: "The server is busy or under maintenance (503). Try again later.",
    504: "The server took too long to answer (504). Try again later.",
}


def friendly_error(error: str | None) -> str:
    """A plain sentence that says what went wrong and what to do about it, for the places that have
    room for one (the add dialog, the details panel, tooltips). Unknown errors come back cleaned up."""
    if not error:
        return ""
    name, _, rest = error.partition(":")
    text = (rest.strip() or name) if name.endswith(("Error", "Exception")) else error
    low = text.lower()
    m = re.search(r"\b([1-5]\d\d)\b", text)
    if m and ("http" in low or "message=" in low or "status" in low or name == "ClientResponseError"):
        code = int(m.group(1))
        if code in _HTTP_ADVICE:
            return _HTTP_ADVICE[code]
        if code >= 500:
            return f"The server ran into a problem ({code}). Try again later."
        return f"The server answered with error {code}."
    if "timeout" in low or "timed out" in low or name in ("TimeoutError", "ServerTimeoutError"):
        return "The server stopped answering. Check your connection and resume the download."
    if "getaddrinfo" in low or "name or service not known" in low or "nodename" in low:
        return "This website could not be found. Check the address, or your internet connection."
    if "certificate" in low or "sslerror" in low or "ssl handshake" in low:
        return "The website's security certificate could not be verified."
    if "cannot connect" in low or "connection refused" in low or "connection reset" in low:
        return "Could not connect to the server. Check your internet connection or proxy settings."
    if "no space" in low or "errno 28" in low:
        return "The disk is full. Free some space, then resume the download."
    if "permission" in low or "errno 13" in low:
        return "Windows did not allow writing the file. Pick another folder, or close the program using it."
    if "invalid url" in low or "no scheme" in low:
        return "This does not look like a valid link."
    return text[:1].upper() + text[1:] if text else error


def fmt_bytes(n: int | None) -> str:
    if n is None:
        return "?"
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{n} B"


def fmt_speed(bps: float) -> str:
    if bps <= 0:
        return ""
    return fmt_bytes(int(bps)) + "/s"


def fmt_eta(seconds: float | None) -> str:
    if seconds is None:
        return ""
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m}m {s:02d}s"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h}h {m:02d}m"
    return f"{h // 24}d {h % 24}h"


def fmt_time(ts: float | None) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def fmt_when(ts: float | None, now: float | None = None) -> str:
    """Compact, human date for list columns: 'Today 13:46', 'Yesterday 09:12', 'Mon 18:30' (this
    week), '21 Dec' (this year), '21 Dec 2024'. The exact time stays available via fmt_time."""
    if not ts:
        return ""
    when = datetime.fromtimestamp(ts)
    today = datetime.fromtimestamp(now) if now else datetime.now()
    days = (today.date() - when.date()).days
    hm = when.strftime("%H:%M")
    if days == 0:
        return f"Today {hm}"
    if days == 1:
        return f"Yesterday {hm}"
    if 1 < days < 7:
        return f"{when.strftime('%a')} {hm}"
    if when.year == today.year:
        return f"{when.day} {when.strftime('%b')}"
    return f"{when.day} {when.strftime('%b %Y')}"


def looks_like_url(text: str) -> bool:
    """True for http(s) links and magnet links (anything the add dialog can take as one line)."""
    text = text.strip()
    if not text or "\n" in text:
        return False
    return _URL_RE.match(text) is not None or _MAGNET_RE.match(text) is not None


def is_torrent_path(text: str) -> bool:
    """A local .torrent file (typed, dropped, or passed on the command line)."""
    from pathlib import Path

    text = text.strip().strip('"')
    if not text.lower().endswith(".torrent") or "://" in text:
        return False
    try:
        return Path(text).is_file()
    except OSError:
        return False


def link_kind(text: str) -> str:
    """'magnet' | 'mega' | 'torrent' (a .torrent URL or local file) | 'video' (known video site) |
    'url' | '' (not a link)."""
    from ..engine import is_magnet, is_mega_link, is_video_site, looks_like_torrent_file

    text = text.strip()
    if is_torrent_path(text):
        return "torrent"
    if not looks_like_url(text):
        return ""
    if is_magnet(text):
        return "magnet"
    if is_mega_link(text):
        return "mega"
    if looks_like_torrent_file(text):
        return "torrent"
    if is_video_site(text):
        return "video"
    return "url"


def source_label(text: str) -> str:
    """Short human name of what a link is, for status messages."""
    return {"magnet": "magnet link", "mega": "MEGA link", "torrent": "torrent", "video": "video page"}.get(
        link_kind(text), "link"
    )


# ------------------------------------------------- IDM export files (.ef2)
def parse_ef2(text: str) -> list[str]:
    """The links in an Internet Download Manager export file. Each download is a block
    '<', the address, optional 'referer:' / 'cookie:' lines, '>'."""
    links: list[str] = []
    inside = False
    for raw in text.splitlines():
        line = raw.strip()
        if line == "<":
            inside = True
        elif line == ">":
            inside = False
        elif inside and re.match(r"^(?:https?|ftp)://", line, re.IGNORECASE):
            links.append(line)
            inside = False  # the rest of the block is headers
    return links


def looks_like_ef2(text: str) -> bool:
    return text.lstrip().startswith("<") and ">" in text


def to_ef2(downloads: list[tuple[str, str]]) -> str:
    """An IDM export file for (address, referrer) pairs, in IDM's own CRLF layout."""
    blocks = []
    for url, referrer in downloads:
        lines = ["<", url]
        if referrer:
            lines.append(f"referer: {referrer}")
        lines.append(">")
        blocks.append("\r\n".join(lines))
    return "\r\n".join(blocks) + "\r\n"
