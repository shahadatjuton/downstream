"""Site grabber: find everything a web page links to, so a selection can be downloaded at once.

`extract_links` is a pure function over HTML text (easy to test); the manager fetches the page
(and, optionally, the pages it links to on the same site) and feeds them through it.
"""

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import unquote, urldefrag, urljoin, urlparse

PAGE_EXTS = {"", "html", "htm", "php", "asp", "aspx", "jsp", "cgi", "shtml", "xhtml"}
MEDIA_TAGS = {"img": "Image", "video": "Video", "audio": "Audio", "source": "Media", "embed": "Media"}


@dataclass(frozen=True)
class GrabbedLink:
    url: str
    name: str  # file name taken from the URL path ('' for a bare directory)
    ext: str  # lower-case extension without the dot
    text: str  # the link text, or the alt/title of an image
    tag: str  # 'a', 'img', 'video', 'audio', 'source', 'embed'
    page: str = ""  # the page it was found on

    @property
    def is_page(self) -> bool:
        """A link to another web page rather than to a file."""
        return self.tag == "a" and self.ext in PAGE_EXTS


def _name_and_ext(url: str) -> tuple[str, str]:
    path = PurePosixPath(unquote(urlparse(url).path))
    name = path.name
    ext = path.suffix.lower().lstrip(".")
    if len(ext) > 8 or not ext.isalnum():
        ext = ""
    return name, ext


class _LinkParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base_url
        self.found: list[tuple[str, str, str]] = []  # (url, text, tag)
        self._open_a: int | None = None  # index in `found` of the <a> whose text is being collected
        self._text: list[str] = []

    def _add(self, raw: str | None, text: str, tag: str) -> int | None:
        if not raw:
            return None
        raw = raw.strip()
        if not raw or raw.startswith(("#", "javascript:", "mailto:", "tel:", "data:", "blob:")):
            return None
        url = urldefrag(urljoin(self.base, raw)).url
        if not url.lower().startswith(("http://", "https://")):
            return None
        self.found.append((url, " ".join(text.split()), tag))
        return len(self.found) - 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "base" and a.get("href"):
            self.base = urljoin(self.base, a["href"] or "")
        elif tag == "a":
            self._open_a = self._add(a.get("href"), a.get("title") or "", "a")
            self._text = []
        elif tag in MEDIA_TAGS:
            label = a.get("alt") or a.get("title") or ""
            self._add(a.get("src") or a.get("data-src"), label, tag)
            srcset = a.get("srcset")
            if tag in ("img", "source") and srcset:
                # "a.jpg 1x, b.jpg 2x": the last candidate is the largest.
                best = srcset.split(",")[-1].strip().split(" ")[0]
                self._add(best, label, tag)

    def handle_data(self, data: str) -> None:
        if self._open_a is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._open_a is not None:
            text = " ".join("".join(self._text).split())
            if text:
                url, _, kind = self.found[self._open_a]
                self.found[self._open_a] = (url, text[:200], kind)
            self._open_a = None


def extract_links(html: str, base_url: str) -> list[GrabbedLink]:
    """Every distinct http(s) link, image and media source in `html`, in page order."""
    parser = _LinkParser(base_url)
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 - broken markup: keep what was found before it
        pass
    seen: dict[str, GrabbedLink] = {}
    for url, text, tag in parser.found:
        if url in seen:
            if text and not seen[url].text:
                old = seen[url]
                seen[url] = GrabbedLink(old.url, old.name, old.ext, text, old.tag, old.page)
            continue
        name, ext = _name_and_ext(url)
        seen[url] = GrabbedLink(url, name, ext, text, tag, base_url)
    return list(seen.values())


def same_site(a: str, b: str) -> bool:
    ha, hb = (urlparse(a).hostname or "").lower(), (urlparse(b).hostname or "").lower()
    return bool(ha) and ha.removeprefix("www.") == hb.removeprefix("www.")


def decode_html(data: bytes) -> str:
    for encoding in ("utf-8", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def link_from(url: str, text: str = "", tag: str = "a", page: str = "") -> GrabbedLink | None:
    """A GrabbedLink for an address collected elsewhere (the browser extension), or None if it
    is not an http(s)/ftp link."""
    url = urldefrag(url.strip()).url
    if not url.lower().startswith(("http://", "https://", "ftp://")):
        return None
    name, ext = _name_and_ext(url)
    return GrabbedLink(
        url, name, ext, " ".join(text.split())[:200], tag if tag in MEDIA_TAGS or tag == "a" else "a", page
    )
