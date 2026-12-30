"""Features taken from other open-source download managers: playlists and subtitles (FireDM),
automatic retry and a command after each download (XDM, Persepolis, Motrix), remembered folders
(AB Download Manager), and IDM's own silent browser downloads and 'catch the new link' refresh."""

from __future__ import annotations

import os
import sys
import time
from dataclasses import replace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog

from idm.engine import DownloadManager, DownloadTask, Settings, Status
from idm.engine.download import free_space_error, is_transient_error
from idm.engine.manager import completion_command
from idm.engine.media import (
    MediaRunner,
    PlaylistEntry,
    PlaylistInfo,
    extract_playlist,
    looks_like_playlist,
    playlist_format,
    subtitle_langs,
)
from idm.gui.add_dialog import AddDownloadDialog
from idm.gui.main_window import MainWindow
from idm.gui.models import status_text
from idm.gui.playlist_dialog import PlaylistDialog
from idm.gui.properties_dialog import RefreshAddressDialog
from idm.gui.settings_dialog import SettingsDialog
from idm.gui.theme import apply_theme

from .test_engine import FILE_SIZE, LocalServer
from .test_gui import pump, wait_until


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def server():
    s = LocalServer().start()
    yield s
    s.stop()


def _settings(tmp_path: Path, **kw) -> Settings:
    base = dict(
        download_dir=str(tmp_path / "dl"),
        connections_per_download=2,
        use_categories=True,
        first_run_done=True,
        check_updates=False,
        show_complete_dialog=False,
        show_progress_dialog=False,
    )
    base.update(kw)
    return Settings(**base)


@pytest.fixture
def manager(tmp_path: Path):
    m = DownloadManager(_settings(tmp_path), state_path=tmp_path / "state.json")
    m.start()
    yield m
    m.stop()


@pytest.fixture
def window(app, tmp_path: Path):
    mgr = DownloadManager(_settings(tmp_path), state_path=tmp_path / "state.json")
    mgr.start()
    win = MainWindow(mgr, apply_theme(app))
    win.show()
    yield win
    win._timer.stop()
    mgr.on_event = None
    mgr.stop()
    win.close()


def _wait(cond, timeout: float = 20.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


# --------------------------------------------------------------- automatic retry
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("TimeoutError: ", True),
        ("ClientConnectorError: Cannot connect to host x:443 ssl:default", True),
        ("ServerDisconnectedError: Server disconnected", True),
        ("ClientResponseError: 503, message='Service Unavailable', url='https://x/y'", True),
        ("ClientResponseError: 429, message='Too Many Requests'", True),
        ("download ended before all segments completed", True),
        ("ClientResponseError: 404, message='Not Found', url='https://x/y'", False),
        ("ClientResponseError: 403, message='Forbidden'", False),
        ("checksum mismatch: expected sha256 abc…, file has def…", False),
        ("DownloadError: not enough free space on D:\\: the file needs 5.8 GB, 1.2 GB is free", False),
        ("PermissionError: [Errno 13] Permission denied: 'C:/x'", False),
        ("SomethingOdd: no idea", False),
        (None, False),
    ],
)
def test_which_errors_are_worth_retrying(error, expected):
    assert is_transient_error(error) is expected


def test_failed_download_retries_by_itself(server, tmp_path):
    m = DownloadManager(_settings(tmp_path, auto_retry_count=2, auto_retry_delay=1.0), state_path=tmp_path / "s.json")
    m.start()
    try:
        task = m.add(server.url("/norange"), filename="flaky.bin", start=False).result(10)

        def fail(error: str) -> None:
            task.status = Status.ERROR
            task.error = error
            m._plan_retry(task)

        # A missing file is final: nothing is planned.
        m._loop.call_soon_threadsafe(fail, "ClientResponseError: 404, message='Not Found'")
        time.sleep(0.3)
        assert task.status == Status.ERROR and task.note == "" and m._retries == {}

        # A timeout is not: it is announced, then the download runs again and completes.
        m._loop.call_soon_threadsafe(fail, "TimeoutError: ")
        assert _wait(lambda: task.note.startswith("retry 1 of 2"), 5)
        assert status_text(task) == "Error · Timed out · retry 1 of 2 in 1 s"
        assert m.wait(task.id, 5).status == Status.ERROR  # still waiting for its turn
        assert _wait(lambda: task.status == Status.COMPLETED, 30), task.error
        assert task.note == "" and task.id not in m._retries
    finally:
        m.stop()


def test_retries_stop_at_the_limit_and_reset_on_manual_start(server, tmp_path):
    m = DownloadManager(_settings(tmp_path, auto_retry_count=1, auto_retry_delay=600), state_path=tmp_path / "s.json")
    m.start()
    try:
        task = m.add(server.url("/norange"), filename="x.bin", start=False).result(10)

        def fail() -> None:
            task.status = Status.ERROR
            task.error = "TimeoutError: "
            task.note = ""
            m._plan_retry(task)

        m._loop.call_soon_threadsafe(fail)
        assert _wait(lambda: m._retries.get(task.id) == 1, 5) and task.note.startswith("retry 1 of 1")
        m._loop.call_soon_threadsafe(fail)
        time.sleep(0.3)
        assert m._retries[task.id] == 1 and task.note == "", "the limit is reached: no second plan"
        m.start_task(task.id).result(5)
        assert task.id not in m._retries
        assert m.wait(task.id, 30).status == Status.COMPLETED
    finally:
        m.stop()


def test_auto_retry_can_be_switched_off(server, tmp_path):
    m = DownloadManager(_settings(tmp_path, auto_retry_count=0), state_path=tmp_path / "s.json")
    m.start()
    try:
        task = m.add(server.url("/norange"), start=False).result(10)
        task.status, task.error = Status.ERROR, "TimeoutError: "
        m._loop.call_soon_threadsafe(m._plan_retry, task)
        time.sleep(0.3)
        assert m._retries == {} and task.note == ""
    finally:
        m.stop()


# -------------------------------------------------------------------- free space
def test_free_space_is_checked_before_the_file_is_created(server, tmp_path, monkeypatch):
    import shutil
    from collections import namedtuple

    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: usage(10**12, 10**12 - 1024, 1024))
    assert "not enough free space" in (free_space_error(tmp_path / "deep" / "er", FILE_SIZE) or "")
    assert free_space_error(tmp_path, 512) is None

    m = DownloadManager(_settings(tmp_path), state_path=tmp_path / "s.json")
    m.start()
    try:
        task = m.add(server.url("/file"), filename="big.bin").result(10)
        done = m.wait(task.id, 30)
        assert done.status == Status.ERROR and "not enough free space" in (done.error or "")
        assert not done.part_path.exists(), "no half-allocated .part is left behind"
        time.sleep(0.2)
        assert task.note == "" and m._retries == {}, "a full disk is not retried"
    finally:
        m.stop()


# ------------------------------------------------------------ completion command
def test_completion_command_parsing(tmp_path, monkeypatch):
    f = tmp_path / "my file.zip"
    assert completion_command("", f) is None and completion_command("   ", f) is None
    assert completion_command('scan.exe -File "{file}"', f) == ["scan.exe", "-File", str(f)]
    assert completion_command('"C:\\Program Files\\AV\\scan.exe" /quick', f) == [
        "C:\\Program Files\\AV\\scan.exe",
        "/quick",
        str(f),
    ]
    monkeypatch.setenv("IDM_TEST_TOOLS", "D:\\tools")
    assert completion_command("%IDM_TEST_TOOLS%\\x.exe {file}", f)[0] == "D:\\tools\\x.exe"
    assert completion_command('broken "quote', f) is None


def test_completion_command_runs_on_every_finished_file(server, tmp_path):
    script = tmp_path / "mark.py"
    script.write_text("import sys, pathlib\npathlib.Path(sys.argv[1] + '.scanned').write_text('ok')\n", "utf-8")
    command = f'"{sys.executable}" "{script}" "{{file}}"'
    m = DownloadManager(_settings(tmp_path, on_complete_command=command), state_path=tmp_path / "s.json")
    m.start()
    try:
        task = m.add(server.url("/norange"), filename="report.pdf").result(10)
        assert m.wait(task.id, 60).status == Status.COMPLETED
        marker = Path(str(task.final_path) + ".scanned")
        assert _wait(marker.exists, 20), "the command was started with the file's path"
    finally:
        m.stop()


# --------------------------------------------------------- playlists and subtitles
def test_playlist_guess_formats_and_subtitle_languages():
    assert looks_like_playlist("https://www.youtube.com/watch?v=abc&list=PL123")
    assert looks_like_playlist("https://www.youtube.com/playlist?list=PL123")
    assert looks_like_playlist("https://soundcloud.com/artist/sets/best-of")
    assert looks_like_playlist("https://www.youtube.com/@BlenderOfficial/videos")
    assert not looks_like_playlist("https://www.youtube.com/watch?v=abc")
    assert not looks_like_playlist("https://example.com/list=1")

    best = playlist_format("best", ffmpeg=True)
    assert best.selector == "bestvideo*+bestaudio/best" and best.ext == "mp4" and best.needs_ffmpeg
    hd = playlist_format("720", ffmpeg=True)
    assert hd.selector == "bestvideo*[height<=720]+bestaudio/best[height<=720]/best" and hd.height == 720
    plain = playlist_format("720", ffmpeg=False, extractor="Youtube")
    assert plain.selector == "best[height<=720]/best" and plain.client == "android" and not plain.needs_ffmpeg
    assert playlist_format("best", ffmpeg=False, extractor="Vimeo").client == ""
    mp3 = playlist_format("mp3", ffmpeg=True)
    assert (mp3.ext, mp3.postprocess, mp3.audio_only) == ("mp3", "mp3", True)
    assert playlist_format("mp3", ffmpeg=False).ext == "m4a", "no ffmpeg: the audio stays as it is"

    assert subtitle_langs("en, de;es") == ["en", "de", "es"]
    assert subtitle_langs("ALL") == ["all", "-live_chat"]
    assert subtitle_langs("  ") == []


class _FakeYDL:
    seen: list[dict] = []
    reply: dict | None = None

    def __init__(self, opts: dict) -> None:
        _FakeYDL.seen.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *a) -> None:
        return None

    def extract_info(self, url: str, download: bool = False):
        return _FakeYDL.reply


def test_extract_playlist_lists_entries_without_analysing_each(monkeypatch):
    import yt_dlp

    from idm.engine.media import MediaError

    monkeypatch.setattr(yt_dlp, "YoutubeDL", _FakeYDL)
    _FakeYDL.seen = []
    _FakeYDL.reply = {
        "_type": "playlist",
        "title": "Blender shorts",
        "extractor_key": "YoutubeTab",
        "webpage_url": "https://www.youtube.com/playlist?list=PL1",
        "entries": [
            {"url": "https://www.youtube.com/watch?v=a", "title": "Big Buck Bunny", "duration": 634},
            None,
            {"url": "not-a-link", "title": "broken"},
            {"webpage_url": "https://www.youtube.com/watch?v=c", "duration": 90},
        ],
    }
    info = extract_playlist("https://www.youtube.com/playlist?list=PL1")
    assert (info.title, info.extractor) == ("Blender shorts", "YoutubeTab")
    assert [(e.index, e.title, e.url[-1]) for e in info.entries] == [(1, "Big Buck Bunny", "a"), (4, "Video 4", "c")]
    opts = _FakeYDL.seen[-1]
    assert opts["noplaylist"] is False and opts["extract_flat"] == "in_playlist" and opts["skip_download"] is True

    _FakeYDL.reply = {"_type": "video", "title": "one"}
    with pytest.raises(MediaError, match="single video"):
        extract_playlist("https://www.youtube.com/watch?v=a")
    _FakeYDL.reply = {"_type": "playlist", "entries": []}
    with pytest.raises(MediaError, match="empty"):
        extract_playlist("https://www.youtube.com/playlist?list=PL2")


def _playlist() -> PlaylistInfo:
    return PlaylistInfo(
        url="https://www.youtube.com/playlist?list=PL1",
        title="Blender: shorts?",
        extractor="Youtube",
        entries=[
            PlaylistEntry("https://www.youtube.com/watch?v=a", "Big Buck Bunny", 634, 1),
            PlaylistEntry("https://www.youtube.com/watch?v=b", "Sintel / the film", 888, 2),
            PlaylistEntry("https://www.youtube.com/watch?v=c", "Tears of Steel", None, 3),
        ],
    )


def test_add_playlist_queues_numbered_videos_in_a_folder(manager, tmp_path):
    pl = _playlist()
    tasks = manager.add_playlist(pl, [pl.entries[0], pl.entries[2]], "720", subtitles="en", start=False).result(10)
    assert [t.filename for t in tasks] == ["01 - Big Buck Bunny.mp4", "03 - Tears of Steel.mp4"]
    assert all(t.kind == "media" and t.status == Status.PAUSED and t.media_subs == "en" for t in tasks)
    folder = Path(tasks[0].dest_dir)
    assert folder.parent == tmp_path / "dl" / "Video" and folder.name.startswith("Blender") and "?" not in folder.name
    assert tasks[0].url.endswith("v=a") and tasks[0].title == "Big Buck Bunny"
    assert tasks[0].media_format in (
        "best[height<=720]/best",
        "bestvideo*[height<=720]+bestaudio/best[height<=720]/best",
    )

    flat = manager.add_playlist(
        pl, [pl.entries[1]], "audio", dest_dir=str(tmp_path / "music"), subfolder=False, numbering=False, start=False
    ).result(10)
    assert Path(flat[0].dest_dir) == tmp_path / "music" and flat[0].filename.endswith(".m4a")
    assert not flat[0].filename.startswith("02") and flat[0].media_subs == ""
    assert DownloadTask.from_dict(tasks[0].to_dict()).media_subs == "en"


def test_media_runner_asks_ytdlp_for_subtitles(monkeypatch, tmp_path):
    import yt_dlp

    monkeypatch.setattr(yt_dlp, "YoutubeDL", _FakeYDL)
    _FakeYDL.reply = None

    def opts_for(subs: str, ffmpeg: str | None) -> dict:
        _FakeYDL.seen = []
        task = DownloadTask(url="https://v.example/x", filename="clip.mp4", dest_dir=str(tmp_path), kind="media")
        task.media_subs = subs
        MediaRunner(task, ffmpeg=ffmpeg)._run_blocking()
        return _FakeYDL.seen[-1]

    plain = opts_for("", None)
    assert "writesubtitles" not in plain and "postprocessors" not in plain
    with_subs = opts_for("en,de", None)
    assert (
        with_subs["writesubtitles"] and with_subs["writeautomaticsub"] and with_subs["subtitleslangs"] == ["en", "de"]
    )
    assert "postprocessors" not in with_subs, "without ffmpeg the subtitles stay in the site's format"
    converted = opts_for("all", "C:/ffmpeg/ffmpeg.exe")
    assert converted["subtitleslangs"] == ["all", "-live_chat"]
    assert {"key": "FFmpegSubtitlesConvertor", "format": "srt"} in converted["postprocessors"]


def test_playlist_dialog_picks_and_submits(app, manager, monkeypatch):
    dlg = PlaylistDialog(manager, apply_theme(app), _playlist())
    assert len(dlg.entries()) == 3 and dlg.start_btn.isEnabled()
    assert dlg.summary.text().startswith("3 of 3 videos")
    dlg._set_all(Qt.CheckState.Unchecked)
    assert dlg.entries() == [] and not dlg.start_btn.isEnabled() and not dlg.later_btn.isEnabled()
    dlg.tree.topLevelItem(1).setSelected(True)
    dlg._tick_selected()
    assert [e.index for e in dlg.entries()] == [2]
    assert dlg.quality.findData("mp3") == -1 or manager.ffmpeg, "MP3 is offered only with ffmpeg"
    dlg.quality.setCurrentIndex(dlg.quality.findData("1080"))
    dlg.subs.setChecked(True)
    dlg.subs_langs.setText("de")
    dlg.numbering.setChecked(False)

    seen: dict = {}

    def fake_add(playlist, entries, quality, **kw):
        seen.update(kw, quality=quality, entries=[e.index for e in entries])
        import concurrent.futures

        fut: concurrent.futures.Future = concurrent.futures.Future()
        fut.set_result([])
        return fut

    monkeypatch.setattr(manager, "add_playlist", fake_add)
    dlg._later()
    dlg.submit().result(5)
    assert seen["quality"] == "1080" and seen["entries"] == [2] and seen["subtitles"] == "de"
    assert seen["numbering"] is False and seen["subfolder"] is True and seen["start"] is False
    assert _wait(lambda: manager.settings.preferred_height == 1080 and manager.settings.subtitle_langs == "de", 5)


def test_add_dialog_offers_the_whole_playlist(app, window, monkeypatch):
    import concurrent.futures

    from idm.engine import MediaFormat, MediaInfo

    def done(value) -> concurrent.futures.Future:
        fut: concurrent.futures.Future = concurrent.futures.Future()
        fut.set_result(value)
        return fut

    info = MediaInfo(url="https://www.youtube.com/watch?v=a", title="Big Buck Bunny", extractor="Youtube")
    info.formats = [MediaFormat("best", "720p · mp4", "mp4", height=720)]
    mgr = window.manager
    monkeypatch.setattr(mgr, "extract_media", lambda url, headers=None: done(info))
    monkeypatch.setattr(mgr, "extract_playlist", lambda url, headers=None: done(_playlist()))

    single = AddDownloadDialog(mgr, window.theme, "https://www.youtube.com/watch?v=a", window)
    wait_until(app, lambda: single.media_info is not None, 10, "analysis")
    pump(app, 0.2)
    assert single.playlist_btn.isHidden(), "a plain video link is not a playlist"
    assert not single.subs_row.isHidden(), "subtitles are offered with a video"
    single.subs_check.setChecked(True)
    single.subs_edit.setText("es")
    assert single.subtitles() == "es"
    single.close()

    dlg = AddDownloadDialog(mgr, window.theme, "https://www.youtube.com/watch?v=a&list=PL1", window)
    wait_until(app, lambda: dlg.playlist is not None, 10, "playlist")
    assert not dlg.playlist_btn.isHidden() and dlg.playlist_btn.text() == "Whole playlist: 3 videos…"
    dlg.playlist_btn.click()
    assert dlg.chosen_playlist is dlg.playlist and dlg.result() == QDialog.DialogCode.Rejected

    # The main window follows up with the playlist dialog.
    opened: list[str] = []
    monkeypatch.setattr(
        AddDownloadDialog,
        "exec",
        lambda d: (wait_until(app, lambda: d.playlist is not None, 10, "pl"), d.playlist_btn.click(), d.result())[2],
    )
    monkeypatch.setattr(
        PlaylistDialog, "exec", lambda d: (opened.append(d.playlist.title), QDialog.DialogCode.Rejected)[1]
    )
    window.add_url("https://www.youtube.com/watch?v=a&list=PL1")
    assert opened == ["Blender: shorts?"]


# ------------------------------------------------------------ remembered folders
def test_settings_remember_recent_folders():
    s = Settings()
    for name in ("a", "b", "c", "A"):
        s.remember_dir(f"D:\\dl\\{name}")
    assert s.recent_dirs == ["D:\\dl\\A", "D:\\dl\\c", "D:\\dl\\b"], "newest first, the same folder once"
    for i in range(12):
        s.remember_dir(f"D:\\x{i}")
    assert len(s.recent_dirs) == 8
    s2 = Settings(download_dir="D:\\dl", category_dirs={"Video": "E:\\Movies"})
    assert s2.resolve_dest_dir("clip.mp4") == "E:\\Movies"
    assert Path(s2.resolve_dest_dir("a.zip")) == Path("D:\\dl") / "Compressed"
    assert s2.resolve_dest_dir("clip.mp4", "F:\\once") == "F:\\once"


def test_add_dialog_remembers_folder_for_a_category(app, window, server, tmp_path):
    mgr = window.manager
    dlg = AddDownloadDialog(mgr, window.theme, server.url("/norange"), window)
    wait_until(app, lambda: dlg.start_btn.isEnabled(), 10, "probe")
    dlg.name_edit.setText("report.pdf")
    assert dlg.remember_dir.isHidden(), "nothing to remember while the default folder is used"
    assert dlg.recent_btn.isHidden()
    custom = str(tmp_path / "papers")
    dlg._use_folder(custom)
    assert not dlg.remember_dir.isHidden() and dlg.remember_dir.text() == "Remember this folder for Documents files"
    dlg.remember_dir.setChecked(True)
    dlg._download_later()
    task = dlg.submit()[0].result(10)
    assert Path(task.dest_dir) == Path(custom)
    wait_until(app, lambda: mgr.settings.category_dirs.get("Documents") == custom, 5, "category folder stored")
    assert mgr.settings.recent_dirs == [custom]

    # The next document goes there by itself, and the dialog says so and offers the recent folder.
    nxt = AddDownloadDialog(mgr, window.theme, server.url("/norange"), window)
    wait_until(app, lambda: nxt.start_btn.isEnabled(), 10, "probe 2")
    nxt.name_edit.setText("second.pdf")
    assert not nxt.recent_btn.isHidden() and [a.text() for a in nxt.recent_btn.menu().actions()] == [custom]
    assert "remembered for Documents" in nxt._category_text("Documents")
    nxt._download_later()
    assert Path(nxt.submit()[0].result(10).dest_dir) == Path(custom)


def test_settings_dialog_new_options_and_category_folders(app, tmp_path):
    settings = _settings(tmp_path, category_dirs={"Music": "E:\\Music"})
    dlg = SettingsDialog(settings)
    assert "Music: " in dlg.categories.toPlainText() and "=> E:\\Music" in dlg.categories.toPlainText()
    text = dlg.categories.toPlainText().replace("=> E:\\Music", "").replace("Video:", "Video: ts")
    dlg.categories.setPlainText(text + "\nBooks: epub mobi => D:\\Library")
    dlg.silent_add.setChecked(True)
    dlg.auto_retry.setValue(7)
    dlg.auto_retry_delay.setValue(45)
    dlg.on_complete.setText('scan.exe "{file}"')
    out = dlg.result_settings()
    assert out.browser_silent_add and out.auto_retry_count == 7 and out.auto_retry_delay == 45.0
    assert out.on_complete_command == 'scan.exe "{file}"'
    assert out.category_dirs == {"Books": "D:\\Library"}, "a folder that was removed from its line is forgotten"
    assert out.categories["Books"] == ["epub", "mobi"] and "ts" in out.categories["Video"]


# ----------------------------------------------------- browser: silent add, refresh
def test_browser_download_starts_silently_when_asked(app, window, server, monkeypatch):
    mgr = window.manager
    asked: list[str] = []
    monkeypatch.setattr(AddDownloadDialog, "exec", lambda d: (asked.append(d.url()), QDialog.DialogCode.Rejected)[1])
    window._on_ipc({"cmd": "add", "url": server.url("/norange"), "kind": "download", "filename": "ask.zip"})
    assert asked == [server.url("/norange")] and mgr.snapshot() == [], "by default the dialog asks first"

    mgr.update_settings(replace(mgr.settings, browser_silent_add=True)).result(5)
    window._on_ipc(
        {
            "cmd": "add",
            "url": server.url("/norange"),
            "kind": "download",
            "filename": "silent.zip",
            "headers": {"Referer": "https://site.example/"},
        }
    )
    wait_until(app, lambda: len(mgr.snapshot()) == 1, 10, "silent task")
    task = mgr.snapshot()[0]
    assert len(asked) == 1, "no dialog this time"
    assert task.filename == "silent.zip" and Path(task.dest_dir).name == "Compressed"
    wait_until(app, lambda: task.status == Status.COMPLETED, 30, "completion")
    # A video page still needs its quality chosen.
    window._on_ipc({"cmd": "add", "url": "https://www.youtube.com/watch?v=a", "kind": "media"})
    assert len(asked) == 2


def test_new_link_is_caught_from_the_browser(app, window, server, monkeypatch):
    mgr = window.manager
    server.delay = 0.25
    task = mgr.add(server.url("/file"), filename="setup.exe").result(10)
    wait_until(app, lambda: task.downloaded > 0, 10, "some bytes")
    mgr.pause_task(task.id)
    wait_until(app, lambda: task.status == Status.PAUSED, 10, "pause")
    kept = task.downloaded

    choice = RefreshAddressDialog(task, "https://mirror.example/setup.exe")
    assert choice.url() == "https://mirror.example/setup.exe" and not choice.from_browser
    choice.browser_btn.click()
    assert choice.from_browser and choice.result() == QDialog.DialogCode.Accepted

    asked: list[str] = []
    monkeypatch.setattr(AddDownloadDialog, "exec", lambda d: (asked.append(d.url()), QDialog.DialogCode.Rejected)[1])
    window.wait_for_new_address(task, open_page=False)
    assert not window.refresh_label.isHidden() and "setup.exe" in window.refresh_label.text()

    # Another kind of file passing by is an ordinary download.
    window._on_ipc({"cmd": "add", "url": server.url("/norange"), "kind": "download", "filename": "other.pdf"})
    assert asked == [server.url("/norange")] and window._refresh_wait is not None

    server.delay = 0.0
    fresh = server.url("/file") + "?token=new"
    window._on_ipc(
        {"cmd": "add", "url": fresh, "kind": "download", "filename": "setup.exe", "headers": {"Cookie": "sid=2"}}
    )
    assert len(asked) == 1, "the fresh link does not open the add dialog"
    assert task.url == fresh and task.headers.get("Cookie") == "sid=2" and task.downloaded >= kept
    assert window._refresh_wait is None and window.refresh_label.isHidden()
    wait_until(app, lambda: task.status == Status.COMPLETED, 30, "continues from the new link")
    assert task.final_path.stat().st_size == FILE_SIZE and len(mgr.snapshot()) == 1

    # Cancelling, and a wait that outlived its download, both clear the notice.
    other = mgr.add(server.url("/norange"), filename="b.exe", start=False).result(10)
    window.wait_for_new_address(other, open_page=False)
    window.cancel_address_wait()
    assert window._refresh_wait is None
    window.wait_for_new_address(other, open_page=False)
    mgr.remove_task(other.id).result(10)
    window._tick()
    assert window._refresh_wait is None and window.refresh_label.isHidden()


def test_open_when_done_from_the_progress_window(app, window, server, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr("idm.gui.main_window._open_path", lambda p: opened.append(p.name))
    mgr = window.manager
    mgr.update_settings(replace(mgr.settings, show_complete_dialog=True)).result(5)
    server.delay = 0.2
    task = mgr.add(server.url("/file"), filename="movie.bin").result(10)
    wait_until(app, lambda: task.status == Status.DOWNLOADING, 10, "start")
    dlg = window.show_progress(task)
    dlg.open_when_done.setChecked(True)
    server.delay = 0.0
    wait_until(app, lambda: task.status == Status.COMPLETED, 30, "completion")
    wait_until(app, lambda: opened == ["movie.bin"], 5, "file opened")
    pump(app, 0.3)
    assert not any(d.isVisible() for d in window._complete_dialogs), "no 'Download complete' dialog on top of it"
