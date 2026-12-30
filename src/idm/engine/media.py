"""Video/audio downloads from web pages (YouTube and 1000+ sites) via yt-dlp."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .download import DownloadTask, Segment, Status
from .probe import sanitize_filename

log = logging.getLogger(__name__)


class MediaError(Exception):
    pass


@dataclass
class MediaFormat:
    selector: str  # yt-dlp format selector
    label: str
    ext: str = "mp4"
    filesize: int | None = None
    height: int | None = None
    audio_only: bool = False
    needs_ffmpeg: bool = False
    client: str = ""  # yt-dlp player client that exposes this format ("" = default)
    postprocess: str = ""  # "mp3": convert the audio with ffmpeg after download
    thumbnail: bool = False  # not a stream: save the page's thumbnail image instead


@dataclass
class MediaInfo:
    url: str
    title: str
    extractor: str
    duration: float | None = None
    thumbnail: str | None = None
    formats: list[MediaFormat] = field(default_factory=list)

    @property
    def filename_base(self) -> str:
        return sanitize_filename(self.title)[:120] or "video"

    @property
    def thumbnail_ext(self) -> str:
        return thumbnail_ext(self.thumbnail or "")


@dataclass
class PlaylistEntry:
    url: str
    title: str
    duration: float | None = None
    index: int = 0  # 1-based position in the playlist


@dataclass
class PlaylistInfo:
    url: str
    title: str
    extractor: str
    entries: list[PlaylistEntry] = field(default_factory=list)


PLAYLIST_QUALITIES = (
    ("Best available", "best"),
    ("2160p (4K)", "2160"),
    ("1440p", "1440"),
    ("1080p", "1080"),
    ("720p", "720"),
    ("480p", "480"),
    ("360p", "360"),
    ("Audio only", "audio"),
    ("Audio only, MP3", "mp3"),
)


def looks_like_playlist(url: str) -> bool:
    """Cheap guess from the address alone; extract_playlist gives the real answer."""
    low = url.lower()
    youtube = "youtube.com/" in low or "youtu.be/" in low
    if youtube and ("list=" in low or "/@" in low or "/channel/" in low or "/c/" in low):
        return True  # a playlist, or a channel page (its uploads)
    return any(mark in low for mark in ("/playlist", "/sets/", "/album/", "/showcase/", "/series/"))


def playlist_format(quality: str, ffmpeg: bool, extractor: str = "") -> MediaFormat:
    """The yt-dlp selector for one of PLAYLIST_QUALITIES. Unlike the single-video dialog nothing
    is known about each video yet, so the selectors degrade by themselves ('… / best')."""
    youtube = "youtube" in extractor.lower()
    # YouTube's default client has no combined video+audio file; the Android client still does.
    client = FALLBACK_CLIENTS[0] if youtube and not ffmpeg else ""
    if quality == "mp3":
        if ffmpeg:
            return MediaFormat("bestaudio/best", "MP3", "mp3", audio_only=True, needs_ffmpeg=True, postprocess="mp3")
        quality = "audio"
    if quality == "audio":
        return MediaFormat("bestaudio[ext=m4a]/bestaudio/best", "Audio", "m4a", audio_only=True)
    if quality.isdigit():
        h = int(quality)
        if ffmpeg:
            return MediaFormat(
                f"bestvideo*[height<={h}]+bestaudio/best[height<={h}]/best", f"{h}p", "mp4", height=h, needs_ffmpeg=True
            )
        return MediaFormat(f"best[height<={h}]/best", f"{h}p", "mp4", height=h, client=client)
    if ffmpeg:
        return MediaFormat("bestvideo*+bestaudio/best", "Best", "mp4", needs_ffmpeg=True)
    return MediaFormat("best", "Best", "mp4", client=client)


def extract_playlist(
    url: str, headers: dict[str, str] | None = None, proxy: str | None = None, limit: int = 1000
) -> PlaylistInfo:
    """Blocking: list the videos of a playlist / channel / album without analysing each one."""
    import yt_dlp

    opts = _ydl_opts(headers, proxy)
    opts.update({"noplaylist": False, "extract_flat": "in_playlist", "playlistend": limit, "ignoreerrors": True})
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:  # noqa: BLE001
        raise MediaError(_clean_error(str(exc))) from exc
    if not info or info.get("_type") != "playlist":
        raise MediaError("this page is a single video, not a playlist")
    result = PlaylistInfo(
        url=info.get("webpage_url") or url,
        title=info.get("title") or "Playlist",
        extractor=info.get("extractor_key") or info.get("extractor") or "generic",
    )
    for i, e in enumerate(info.get("entries") or [], start=1):
        if not e:
            continue
        link = e.get("url") or e.get("webpage_url") or ""
        if not link.lower().startswith(("http://", "https://")):
            link = e.get("webpage_url") or ""
        if not link.lower().startswith(("http://", "https://")):
            continue
        result.entries.append(PlaylistEntry(link, e.get("title") or f"Video {i}", e.get("duration"), i))
    if not result.entries:
        raise MediaError("playlist is empty")
    return result


def subtitle_langs(text: str) -> list[str]:
    """'en, de' -> ['en', 'de']; 'all' -> every language except the live chat replay."""
    langs = [x.strip().lower() for x in text.replace(";", ",").replace(" ", ",").split(",") if x.strip()]
    if "all" in langs:
        return ["all", "-live_chat"]
    return langs


def thumbnail_ext(url: str) -> str:
    path = url.split("?")[0].split("#")[0].lower()
    for ext in ("jpg", "jpeg", "png", "webp", "gif"):
        if path.endswith("." + ext):
            return "jpg" if ext == "jpeg" else ext
    return "jpg"


VIDEO_SITE_HOSTS = (
    "youtube.com/",
    "youtu.be/",
    "vimeo.com/",
    "twitch.tv/",
    "dailymotion.com/",
    "facebook.com/",
    "fb.watch/",
    "instagram.com/",
    "tiktok.com/",
    "twitter.com/",
    "x.com/",
    "reddit.com/",
    "soundcloud.com/",
    "bilibili.com/",
    "ok.ru/",
    "vk.com/",
)


def is_video_site(url: str) -> bool:
    lowered = url.lower()
    return any(h in lowered for h in VIDEO_SITE_HOSTS)


# gyan.dev release builds: unsigned, but used so widely that Windows Smart App Control knows and allows
# them. The BtbN "master-latest" builds change every day, never earn that reputation and get blocked.
FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"


def managed_ffmpeg_dir() -> Path:
    from .settings import app_data_dir

    return app_data_dir() / "ffmpeg"


def install_ffmpeg_from_zip(zip_path: Path) -> str:
    """Extract ffmpeg.exe/ffprobe.exe from a BtbN/gyan style zip into the app data folder. Returns ffmpeg.exe path."""
    import zipfile

    target = managed_ffmpeg_dir()
    target.mkdir(parents=True, exist_ok=True)
    wanted = {"ffmpeg.exe", "ffprobe.exe"}
    found: set[str] = set()
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.namelist():
            name = member.rsplit("/", 1)[-1].lower()
            if name in wanted and not member.endswith("/"):
                with zf.open(member) as src, open(target / name, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                found.add(name)
    if "ffmpeg.exe" not in found:
        raise MediaError("ffmpeg.exe not found inside the downloaded archive")
    exe = str(target / "ffmpeg.exe")
    if not ffmpeg_runs(exe):
        raise MediaError("Windows blocked the downloaded ffmpeg (Smart App Control); videos stay single-file")
    return exe


def _ffmpeg_candidates(hint: str = "") -> list[str]:
    candidates = [hint] if hint else []
    candidates += [str(managed_ffmpeg_dir() / "ffmpeg.exe"), shutil.which("ffmpeg") or ""]
    for base in (os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles", "")):
        if base:
            candidates += [str(Path(base) / "ffmpeg" / "bin" / "ffmpeg.exe")]
    # Next to a frozen exe, or in the project folder.
    import sys

    here = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[3]
    candidates += [str(here / "ffmpeg.exe"), str(here / "ffmpeg" / "bin" / "ffmpeg.exe")]
    return [c for c in candidates if c and Path(c).exists()]


_RUNS: dict[tuple[str, int, int], bool] = {}


def ffmpeg_runs(location: str) -> bool:
    """Can this ffmpeg really be started? A file on disk is not enough: Windows Smart App Control
    (and other application control policies) block unsigned builds, and yt-dlp then reports
    "ffmpeg is not installed" half-way through a download. Cached per file (path, size, mtime)."""
    exe = Path(location)
    if exe.is_dir():
        exe = exe / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    try:
        st = exe.stat()
    except OSError:
        return False
    key = (str(exe), st.st_size, st.st_mtime_ns)
    if key not in _RUNS:
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            done = subprocess.run(
                [str(exe), "-version"], capture_output=True, timeout=20, creationflags=flags, stdin=subprocess.DEVNULL
            )
            ok = done.returncode == 0
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("ffmpeg at %s cannot be started: %s", exe, exc)
            ok = False
        _RUNS[key] = ok
    return _RUNS[key]


def find_ffmpeg(hint: str = "") -> str | None:
    """Return a usable ffmpeg location (directory or exe) or None. Only copies that start count."""
    for c in _ffmpeg_candidates(hint):
        if ffmpeg_runs(c):
            return c
    return None


def blocked_ffmpeg(hint: str = "") -> str | None:
    """An ffmpeg that is on disk but cannot be started (blocked by Windows), if there is one."""
    for c in _ffmpeg_candidates(hint):
        if not ffmpeg_runs(c):
            return c
    return None


FFMPEG_BLOCKED_HINT = (
    "Windows blocks this ffmpeg (Smart App Control or another app-control policy), so videos are "
    "downloaded as single files without merging. Use \"Download ffmpeg automatically\" in "
    "Settings › Video to get a build Windows allows."
)

_NO_FFMPEG = re.compile(r"ffmpeg (is )?not (installed|found)|ffprobe and ffmpeg not found|ffmpeg[^\n]*not executable", re.I)


def is_missing_ffmpeg_error(message: str | None) -> bool:
    return bool(message) and _NO_FFMPEG.search(message or "") is not None


def single_file_opts(opts: dict, task: DownloadTask) -> dict:
    """The same download without anything that needs ffmpeg: one file that already holds both
    video and audio (or the audio stream as it is), no merging and no post-processing."""
    out = {k: v for k, v in opts.items() if k not in ("ffmpeg_location", "merge_output_format", "postprocessors")}
    out.pop("writethumbnail", None)
    if task.media_postprocess == "mp3" or (task.media_format or "").startswith("bestaudio"):
        out["format"] = "bestaudio/best"
    else:
        out["format"] = "best[vcodec!=none][acodec!=none]/best"
        if "youtu" in (task.url or "").lower():
            out.update(_client_args(FALLBACK_CLIENTS[0]))  # YouTube's default client has no combined streams
    return out


def looks_like_media_page(url: str, content_type: str) -> bool:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in ("text/html", "application/xhtml+xml"):
        return True
    return is_video_site(url)


def _client_args(client: str) -> dict:
    return {"extractor_args": {"youtube": {"player_client": [client]}}} if client else {}


# Clients that still expose YouTube's combined video+audio MP4 (format 18, 360p).
FALLBACK_CLIENTS = ("android", "android_vr")


def _ydl_opts(headers: dict[str, str] | None, proxy: str | None) -> dict:
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 30,
    }
    if headers:
        opts["http_headers"] = dict(headers)
    if proxy:
        opts["proxy"] = proxy
    return opts


def extract_media(
    url: str, headers: dict[str, str] | None = None, proxy: str | None = None, ffmpeg: str | None = None
) -> MediaInfo:
    """Blocking: ask yt-dlp what this page contains and build a friendly format list."""
    import yt_dlp

    try:
        with yt_dlp.YoutubeDL(_ydl_opts(headers, proxy)) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:  # noqa: BLE001
        raise MediaError(_clean_error(str(exc))) from exc
    if not info:
        raise MediaError("no media found on this page")
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise MediaError("playlist is empty")
        info = entries[0]
    media = MediaInfo(
        url=info.get("webpage_url") or url,
        title=info.get("title") or "video",
        extractor=info.get("extractor_key") or info.get("extractor") or "generic",
        duration=info.get("duration"),
        thumbnail=info.get("thumbnail"),
    )
    media.formats = build_format_choices(info.get("formats") or [], ffmpeg is not None)
    if ffmpeg is None and not any(not f.audio_only for f in media.formats) and "youtube" in media.extractor.lower():
        media.formats = _youtube_progressive_fallback(url, headers, proxy) + media.formats
    if not media.formats and info.get("url"):
        media.formats = [MediaFormat(selector="best", label="Default", ext=info.get("ext") or "mp4")]
    if not media.formats:
        raise MediaError("no downloadable formats found")
    if media.thumbnail:
        media.formats.append(
            MediaFormat(
                "__thumbnail__", f"Thumbnail image only · {media.thumbnail_ext}", media.thumbnail_ext, thumbnail=True
            )
        )
    return media


def _youtube_progressive_fallback(url: str, headers: dict[str, str] | None, proxy: str | None) -> list[MediaFormat]:
    """Without ffmpeg the default client offers no video. Ask the Android client for its combined MP4."""
    import yt_dlp

    for client in FALLBACK_CLIENTS:
        opts = _ydl_opts(headers, proxy)
        opts.update(_client_args(client))
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception:  # noqa: BLE001
            continue
        if not info:
            continue
        choices = [f for f in build_format_choices(info.get("formats") or [], False) if not f.audio_only]
        if choices:
            for f in choices:
                f.client = client
                f.label = f.label.replace("(no ffmpeg needed)", "(video+audio, no ffmpeg needed)")
            return choices
    return []


def _clean_error(msg: str) -> str:
    msg = msg.replace("ERROR: ", "").strip()
    return msg.split("\n")[0][:300]


_NAMED_QUALITY = {"hd": 2, "sd": 1}
_AUDIO_EXTS = {"m4a", "mp3", "aac", "opus", "ogg", "oga", "wav", "flac", "weba"}


def _is_progressive(f: dict) -> bool:
    """One file that already holds picture and sound. yt-dlp writes "none" for a stream that is
    absent and leaves the codec empty when it is unknown; sites such as Facebook offer their ready
    made SD/HD files with both codecs unknown, and those must not be thrown away."""
    if not f.get("url") or f.get("vcodec") == "none" or f.get("acodec") == "none":
        return False
    ext = (f.get("ext") or "").lower()
    if ext in ("mhtml", "html") or "storyboard" in str(f.get("format_note") or "").lower():
        return False
    if f.get("vcodec") is None and f.get("acodec") is None and ext in _AUDIO_EXTS:
        return False
    # An unlabelled DASH piece is part of a stream, not a whole file.
    unlabelled = f.get("vcodec") is None and f.get("acodec") is None
    return not (unlabelled and "dash" in str(f.get("protocol") or ""))


def build_format_choices(formats: list[dict], ffmpeg: bool) -> list[MediaFormat]:
    """Turn yt-dlp's raw format list into a short menu: merged qualities (ffmpeg), progressive, audio."""
    choices: list[MediaFormat] = []
    heights = sorted(
        {int(f["height"]) for f in formats if f.get("height") and f.get("vcodec") not in (None, "none")}, reverse=True
    )
    progressive = [f for f in formats if _is_progressive(f)]
    ext_rank = {"mp4": 0, "webm": 1, "3gp": 2, "flv": 3}
    progressive.sort(
        key=lambda f: (
            f.get("height") or 0,
            _NAMED_QUALITY.get(str(f.get("format_id") or "").lower(), 0),
            -ext_rank.get(f.get("ext") or "", 9),
            f.get("tbr") or 0,
        ),
        reverse=True,
    )

    if ffmpeg and heights:
        choices.append(
            MediaFormat(
                "bestvideo*+bestaudio/best",
                f"Best quality ({heights[0]}p, merged)",
                "mp4",
                height=heights[0],
                needs_ffmpeg=True,
            )
        )
        for h in heights[:6]:
            size = _size_for_height(formats, h)
            choices.append(
                MediaFormat(
                    f"bestvideo*[height<={h}]+bestaudio/best[height<={h}]",
                    f"{h}p" + (f" · ~{_fmt_size(size)}" if size else ""),
                    "mp4",
                    filesize=size,
                    height=h,
                    needs_ffmpeg=True,
                )
            )
    seen: set[tuple[int, str, str]] = set()
    for f in progressive:
        h = f.get("height") or 0
        # Without a height (Facebook's "hd" / "sd" files) the format id tells the qualities apart.
        key = (h, f.get("ext") or "mp4", "" if h else str(f.get("format_id") or ""))
        if key in seen:
            continue
        seen.add(key)
        size = f.get("filesize") or f.get("filesize_approx")
        fid = str(f.get("format_id") or "")
        named = fid.upper() if fid.lower() in _NAMED_QUALITY else ""
        parts = [f"{h}p" if h else (named or f.get("format_note") or fid or "video")]
        parts.append(f.get("ext") or "mp4")
        if size:
            parts.append(_fmt_size(size))
        label = " · ".join(parts) + ("" if ffmpeg else "  (no ffmpeg needed)")
        choices.append(MediaFormat(f["format_id"], label, f.get("ext") or "mp4", filesize=size, height=h))
    audio = [f for f in formats if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")]
    if audio:
        best_audio = max(audio, key=lambda f: f.get("abr") or f.get("tbr") or 0)
        size = best_audio.get("filesize") or best_audio.get("filesize_approx")
        ext = best_audio.get("ext") or "m4a"
        label = "Audio only" + (f" · {ext}" if ext else "") + (f" · {_fmt_size(size)}" if size else "")
        choices.append(MediaFormat(f"bestaudio[ext={ext}]/bestaudio", label, ext, filesize=size, audio_only=True))
        if ffmpeg and ext != "mp3":
            choices.append(
                MediaFormat(
                    "bestaudio/best",
                    "Audio only · mp3 (converted with ffmpeg)",
                    "mp3",
                    audio_only=True,
                    needs_ffmpeg=True,
                    postprocess="mp3",
                )
            )
    return choices


def _size_for_height(formats: list[dict], h: int) -> int | None:
    vids = [f for f in formats if f.get("height") == h and f.get("vcodec") not in (None, "none")]
    auds = [f for f in formats if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")]
    if not vids:
        return None
    v = max(vids, key=lambda f: f.get("tbr") or 0)
    vs = v.get("filesize") or v.get("filesize_approx")
    if not vs:
        return None
    a_size = 0
    if auds and v.get("acodec") in (None, "none"):
        a = max(auds, key=lambda f: f.get("abr") or f.get("tbr") or 0)
        a_size = a.get("filesize") or a.get("filesize_approx") or 0
    return int(vs + a_size)


def _fmt_size(n: int | float | None) -> str:
    if not n:
        return ""
    value = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit in ("B", "KB") else f"{value:.1f} {unit}"
        value /= 1024
    return f"{n} B"


class MediaRunner:
    """Drives a DownloadTask of kind 'media' with yt-dlp in a worker thread."""

    def __init__(
        self,
        task: DownloadTask,
        *,
        ffmpeg: str | None = None,
        proxy: str | None = None,
        max_retries: int = 5,
        embed_metadata: bool = False,
        embed_thumbnail: bool = False,
    ) -> None:
        self.task = task
        self.embed_metadata = embed_metadata
        self.embed_thumbnail = embed_thumbnail
        self.ffmpeg = ffmpeg
        self.proxy = proxy
        self.max_retries = max_retries
        self._stop = threading.Event()
        self._final_path: str | None = None
        self._samples: list[tuple[float, int]] = []

    def pause(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._run_blocking)

    # ------------------------------------------------------------- blocking
    def _run_blocking(self) -> None:
        import yt_dlp
        from yt_dlp.utils import DownloadCancelled

        task = self.task
        task.status = Status.DOWNLOADING
        task.error = None
        Path(task.dest_dir).mkdir(parents=True, exist_ok=True)
        base = Path(task.filename).stem if task.filename else "video"
        opts: dict = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "continuedl": True,
            "retries": self.max_retries,
            "fragment_retries": self.max_retries,
            "outtmpl": str(Path(task.dest_dir) / f"{base}.%(ext)s"),
            "format": task.media_format or "best",
            "progress_hooks": [self._hook],
            "postprocessor_hooks": [self._pp_hook],
            "socket_timeout": 30,
            "overwrites": False,
        }
        if task.headers:
            opts["http_headers"] = dict(task.headers)
        if self.proxy:
            opts["proxy"] = self.proxy
        opts.update(_client_args(task.media_client))
        langs = subtitle_langs(task.media_subs)
        if langs:
            # Saved beside the video as name.en.srt (name.en.vtt when ffmpeg cannot convert them).
            opts.update({"writesubtitles": True, "writeautomaticsub": True, "subtitleslangs": langs})
            opts["subtitlesformat"] = "srt/vtt/best"
        if self.ffmpeg:
            opts["ffmpeg_location"] = self.ffmpeg
            if langs:
                opts.setdefault("postprocessors", []).append({"key": "FFmpegSubtitlesConvertor", "format": "srt"})
            if task.media_postprocess == "mp3":
                opts.setdefault("postprocessors", []).insert(
                    0, {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "0"}
                )
            elif not task.media_format or "+" in task.media_format or task.media_format.startswith("best"):
                opts["merge_output_format"] = "mp4"
            if self.embed_metadata:
                # Title, uploader, date and chapters go into the file itself, so players show them.
                opts.setdefault("postprocessors", []).append({"key": "FFmpegMetadata", "add_metadata": True})
            if self.embed_thumbnail:
                opts["writethumbnail"] = True
                opts.setdefault("postprocessors", []).append({"key": "EmbedThumbnail", "already_have_thumbnail": False})
        for attempt in (1, 2):
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(task.url, download=True)
                if info:
                    reqs = info.get("requested_downloads") or []
                    if reqs and reqs[0].get("filepath"):
                        self._final_path = reqs[0]["filepath"]
                    elif info.get("filepath"):
                        self._final_path = info["filepath"]
                break
            except DownloadCancelled:
                task.status = Status.PAUSED
                task.speed = 0.0
                return
            except Exception as exc:  # noqa: BLE001
                if attempt == 1 and not self._stop.is_set() and is_missing_ffmpeg_error(str(exc)):
                    # ffmpeg vanished or Windows refused to start it: get a file that needs no merging.
                    log.warning("%s; retrying %r as a single file", _clean_error(str(exc)), task.filename)
                    opts = single_file_opts(opts, task)
                    continue
                if self._stop.is_set():
                    task.status = Status.PAUSED
                else:
                    task.status = Status.ERROR
                    task.error = _clean_error(str(exc))
                    if not self.ffmpeg and "youtu" in (task.url or "").lower() and "403" in task.error:
                        # YouTube no longer hands out combined video+audio files to any client.
                        task.error = "YouTube videos need ffmpeg: install it in Settings › Video, then resume"
                task.speed = 0.0
                return

        task.speed = 0.0
        if self._final_path and Path(self._final_path).exists():
            task.filename = Path(self._final_path).name
            task.dest_dir = str(Path(self._final_path).parent)
            size = Path(self._final_path).stat().st_size
            task.size = size
            task.segments = [Segment(0, size - 1, size)]
        task.status = Status.COMPLETED
        task.completed_at = time.time()

    def _hook(self, d: dict) -> None:
        from yt_dlp.utils import DownloadCancelled

        if self._stop.is_set():
            raise DownloadCancelled("paused by user")
        task = self.task
        status = d.get("status")
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            task.size = int(total) if total else None
            task.segments = [Segment(0, int(total) - 1 if total else -1, int(done))]
            task.speed = float(d.get("speed") or 0.0)
            name = d.get("filename")
            if name:
                task.filename = Path(name).name.removesuffix(".part")
        elif status == "finished":
            name = d.get("filename")
            if name:
                self._final_path = name
                task.filename = Path(name).name
            total = d.get("total_bytes") or d.get("downloaded_bytes") or 0
            if total:
                task.size = int(total)
                task.segments = [Segment(0, int(total) - 1, int(total))]

    def _pp_hook(self, d: dict) -> None:
        if d.get("status") == "finished":
            info = d.get("info_dict") or {}
            path = info.get("filepath") or info.get("_filename")
            if path:
                self._final_path = path
