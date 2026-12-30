"""ffmpeg that is on disk but cannot run (Windows Smart App Control blocks unsigned builds).

Seen in the wild: the app found %APPDATA%\\idm-clone\\ffmpeg\\ffmpeg.exe, offered merged qualities,
and every video then failed with "ffmpeg is not installed".
"""

from __future__ import annotations

import pytest

from idm.engine import media as media_mod
from idm.engine.download import DownloadTask, Status
from idm.engine.media import MediaRunner, is_missing_ffmpeg_error, single_file_opts

MERGE_ERROR = (
    "ERROR: You have requested merging of multiple formats but ffmpeg is not installed. "
    "Aborting due to --abort-on-error"
)


@pytest.fixture
def isolated_ffmpeg(tmp_path, monkeypatch):
    """Only the managed folder is searched, and nothing found on the real machine leaks in."""
    monkeypatch.setattr(media_mod, "managed_ffmpeg_dir", lambda: tmp_path / "ffmpeg")
    monkeypatch.setattr(media_mod.shutil, "which", lambda _name: None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "nolocal"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "nopf"))
    monkeypatch.setattr(media_mod, "_RUNS", {})
    (tmp_path / "ffmpeg").mkdir()
    return tmp_path / "ffmpeg" / "ffmpeg.exe"


def test_an_ffmpeg_that_cannot_start_is_not_used(isolated_ffmpeg):
    isolated_ffmpeg.write_bytes(b"MZ not really a program")  # exists, but Windows refuses to run it
    assert media_mod.ffmpeg_runs(str(isolated_ffmpeg)) is False
    assert media_mod.find_ffmpeg() is None
    assert media_mod.blocked_ffmpeg() == str(isolated_ffmpeg)


def test_an_ffmpeg_that_runs_is_found_and_the_check_is_cached(isolated_ffmpeg, monkeypatch):
    isolated_ffmpeg.write_bytes(b"MZ")
    calls = []

    class Done:
        returncode = 0

    def fake_run(cmd, **_kw):
        calls.append(cmd)
        return Done()

    monkeypatch.setattr(media_mod.subprocess, "run", fake_run)
    assert media_mod.find_ffmpeg() == str(isolated_ffmpeg)
    assert media_mod.find_ffmpeg() == str(isolated_ffmpeg)
    assert media_mod.blocked_ffmpeg() is None
    assert len(calls) == 1 and calls[0][1] == "-version", "probed once, then cached"


def test_blocked_ffmpeg_errors_are_recognised():
    assert is_missing_ffmpeg_error(MERGE_ERROR)
    assert is_missing_ffmpeg_error("ERROR: Postprocessing: ffprobe and ffmpeg not found. Please install or provide the path")
    assert not is_missing_ffmpeg_error("HTTP Error 403: Forbidden")
    assert not is_missing_ffmpeg_error(None)


def test_single_file_options_drop_everything_that_needs_ffmpeg():
    opts = {
        "format": "bestvideo*+bestaudio/best",
        "ffmpeg_location": "C:/ffmpeg.exe",
        "merge_output_format": "mp4",
        "postprocessors": [{"key": "FFmpegMetadata"}],
        "writethumbnail": True,
        "outtmpl": "x.%(ext)s",
    }
    video = DownloadTask(url="https://www.facebook.com/watch/?v=1", filename="a.mp4", dest_dir=".", kind="media")
    out = single_file_opts(opts, video)
    assert out["format"] == "best[vcodec!=none][acodec!=none]/best"
    assert not {"ffmpeg_location", "merge_output_format", "postprocessors", "writethumbnail"} & out.keys()
    assert out["outtmpl"] == "x.%(ext)s" and opts["merge_output_format"] == "mp4", "the original is untouched"
    mp3 = DownloadTask(url="https://x/1", filename="a.mp3", dest_dir=".", kind="media", media_postprocess="mp3")
    assert single_file_opts(opts, mp3)["format"] == "bestaudio/best"
    yt = DownloadTask(url="https://www.youtube.com/watch?v=x", filename="a.mp4", dest_dir=".", kind="media")
    assert "extractor_args" in single_file_opts(opts, yt), "YouTube needs the client that has combined streams"


class _MergeNeedsFfmpegYDL:
    """Fails like yt-dlp does when a '+' format must be merged without ffmpeg."""

    seen: list[dict] = []

    def __init__(self, opts):
        self.opts = opts
        _MergeNeedsFfmpegYDL.seen.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=True):
        if "+" in self.opts["format"]:
            raise Exception(MERGE_ERROR)  # noqa: TRY002 - yt-dlp raises its DownloadError, a plain Exception subclass
        return {"title": "clip"}


def test_a_download_that_needs_merging_falls_back_to_one_file(tmp_path, monkeypatch):
    import yt_dlp

    monkeypatch.setattr(yt_dlp, "YoutubeDL", _MergeNeedsFfmpegYDL)
    _MergeNeedsFfmpegYDL.seen = []
    task = DownloadTask(url="https://m.facebook.com/watch/?v=1", filename="clip.mp4", dest_dir=str(tmp_path), kind="media")
    task.media_format = "bestvideo*[height<=288]+bestaudio/best[height<=288]"
    MediaRunner(task, ffmpeg=None)._run_blocking()
    assert task.status == Status.COMPLETED, task.error
    assert [o["format"] for o in _MergeNeedsFfmpegYDL.seen] == [
        task.media_format,
        "best[vcodec!=none][acodec!=none]/best",
    ]


def test_other_errors_are_not_retried(tmp_path, monkeypatch):
    import yt_dlp

    class Forbidden(_MergeNeedsFfmpegYDL):
        def extract_info(self, url, download=True):
            raise Exception("ERROR: HTTP Error 403: Forbidden")  # noqa: TRY002

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Forbidden)
    _MergeNeedsFfmpegYDL.seen = []
    task = DownloadTask(url="https://v.example/x", filename="clip.mp4", dest_dir=str(tmp_path), kind="media")
    MediaRunner(task, ffmpeg=None)._run_blocking()
    assert task.status == Status.ERROR and "403" in (task.error or "")
    assert len(_MergeNeedsFfmpegYDL.seen) == 1


def test_manager_reports_the_block(isolated_ffmpeg):
    from types import SimpleNamespace

    from idm.engine import DownloadManager

    isolated_ffmpeg.write_bytes(b"MZ not really a program")
    fake = SimpleNamespace(ffmpeg=None, settings=SimpleNamespace(ffmpeg_path=""))
    assert DownloadManager.ffmpeg_blocked.fget(fake) == str(isolated_ffmpeg)
    fake.ffmpeg = "C:/working/ffmpeg.exe"
    assert DownloadManager.ffmpeg_blocked.fget(fake) is None, "a working copy wins"


def test_facebook_ready_made_files_with_unknown_codecs_are_offered_without_ffmpeg():
    """Facebook lists its SD/HD files with vcodec/acodec unknown (None); DASH pieces say "none"."""
    from idm.engine.media import build_format_choices

    formats = [
        {"format_id": "9393a", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.5", "url": "u", "protocol": "https"},
        {"format_id": "sd", "ext": "mp4", "vcodec": None, "acodec": None, "url": "u", "protocol": "https"},
        {"format_id": "hd", "ext": "mp4", "vcodec": None, "acodec": None, "url": "u", "protocol": "https"},
        {"format_id": "9393v", "ext": "mp4", "height": 1080, "vcodec": "av01", "acodec": "none", "url": "u"},
        {"format_id": "sb0", "ext": "mhtml", "vcodec": None, "acodec": None, "url": "u", "format_note": "storyboard"},
        {"format_id": "a2", "ext": "m4a", "vcodec": None, "acodec": None, "url": "u", "protocol": "https"},
        {"format_id": "p1", "ext": "mp4", "vcodec": None, "acodec": None, "url": "u", "protocol": "http_dash_segments"},
    ]
    plain = build_format_choices(formats, ffmpeg=False)
    assert [(f.selector, f.audio_only) for f in plain] == [
        ("hd", False),
        ("sd", False),
        ("bestaudio[ext=m4a]/bestaudio", True),
    ], "HD first, then SD, then audio; storyboards, audio files and DASH pieces are not videos"
    assert plain[0].label.startswith("HD") and plain[1].label.startswith("SD")
    merged = build_format_choices(formats, ffmpeg=True)
    assert merged[0].selector == "bestvideo*+bestaudio/best" and {"hd", "sd"} <= {f.selector for f in merged}


def test_cli_survives_titles_the_console_cannot_show(tmp_path):
    """A cp1252 console crashed the command-line download on a Bengali video title."""
    import os
    import subprocess
    import sys

    # The CLI reconfigures stdout before it loads settings; stop it there and print a Bengali title.
    probe = (
        "import io, sys; sys.stdout = io.TextIOWrapper(io.BytesIO(), encoding='cp1252'); "
        "import idm.__main__ as m, argparse\n"
        "class Stop(Exception): pass\n"
        "def boom(): raise Stop\n"
        "m.Settings.load = staticmethod(boom)\n"
        "try:\n    m._cli_download([], argparse.Namespace(dir=None, connections=None, output=None))\n"
        "except Stop:\n    pass\n"
        "print('\u0986\u09b8\u09b2\u09c7\u0987 \U0001f641')\n"
        "sys.stdout.flush(); sys.__stdout__.write(sys.stdout.buffer.getvalue().decode('cp1252') + '|ok')\n"
    )
    env = dict(os.environ, PYTHONPATH=str(__import__("pathlib").Path(__file__).resolve().parents[1] / "src"))
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, env=env, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.endswith("|ok") and "?" in out.stdout


def test_video_site_throttling_is_retried_by_itself():
    from idm.engine.download import is_transient_error

    assert is_transient_error(
        "[facebook] 4796344084023077: No video found. Check if this post is accessible in your browser"
    )
    assert is_transient_error("[youtube] abc: The page needs to be reloaded.")
    assert not is_transient_error("HTTP Error 403: Forbidden")
