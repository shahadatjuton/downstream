"""Archive extraction, per-site rules, the local remote-control API, metadata embedding and
interface translations."""

from __future__ import annotations

import io
import json
import os
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import replace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMenu

from idm.engine import DownloadManager, DownloadTask, Settings, Status
from idm.engine.extract import ExtractError, archive_kind, can_extract, default_target, extract_archive
from idm.engine.media import MediaRunner
from idm.gui import i18n
from idm.gui.locales import bn
from idm.gui.main_window import MainWindow
from idm.gui.settings_dialog import SettingsDialog
from idm.gui.theme import apply_theme

from .test_engine import LocalServer
from .test_gui import wait_until

ROOT = Path(__file__).resolve().parents[1]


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
        connections_per_download=4,
        use_categories=False,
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


@pytest.fixture
def bengali():
    i18n.set_language("bn")
    yield bn.STRINGS
    i18n.set_language("en")


def _zip(path: Path, files: dict[str, bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


def _finished_task(manager: DownloadManager, path: Path) -> DownloadTask:
    task = DownloadTask(
        url="https://example.com/" + path.name,
        filename=path.name,
        dest_dir=str(path.parent),
        size=path.stat().st_size,
        status=Status.COMPLETED,
    )
    manager.tasks[task.id] = task
    return task


# ------------------------------------------------------------------- extraction
def test_archive_kinds_and_target_names(tmp_path):
    assert archive_kind("a.ZIP") == "zip" and archive_kind("a.tar.gz") == "tar" and archive_kind("a.tgz") == "tar"
    assert archive_kind("a.7z") == "external" and archive_kind("movie.mp4") == ""
    assert can_extract("x.zip") and can_extract("x.tar.xz") and not can_extract("x.pdf")
    assert default_target(tmp_path / "photos.tar.gz") == tmp_path / "photos"
    assert default_target(tmp_path / "v1.2.zip") == tmp_path / "v1.2"
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "x.txt").write_text("x", "utf-8")
    assert default_target(tmp_path / "taken.zip") == tmp_path / "taken (1)", "an existing folder is never mixed into"


def test_extract_zip_and_tar(tmp_path):
    archive = _zip(tmp_path / "bundle.zip", {"readme.txt": b"hello", "docs/guide.txt": b"guide"})
    target = extract_archive(archive)
    assert target == tmp_path / "bundle"
    assert (target / "readme.txt").read_bytes() == b"hello" and (target / "docs" / "guide.txt").read_bytes() == b"guide"
    assert extract_archive(archive) == tmp_path / "bundle (1)", "a second run does not overwrite the first"

    tar_path = tmp_path / "logs.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        data = b"line\n" * 10
        info = tarfile.TarInfo("2026/app.log")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    assert (extract_archive(tar_path) / "2026" / "app.log").read_bytes() == b"line\n" * 10


def test_extract_refuses_escaping_members_and_bad_files(tmp_path):
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("../outside.txt", b"x")
    with pytest.raises(ExtractError, match="outside the target folder"):
        extract_archive(evil)
    assert not (tmp_path / "outside.txt").exists() and not (tmp_path.parent / "outside.txt").exists()

    link_tar = tmp_path / "link.tar"
    with tarfile.open(link_tar, "w") as tf:
        info = tarfile.TarInfo("shortcut")
        info.type = tarfile.SYMTYPE
        info.linkname = "C:/Windows"
        tf.addfile(info)
    with pytest.raises(ExtractError, match="link"):
        extract_archive(link_tar)

    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"this is not a zip file")
    with pytest.raises(ExtractError, match="could not unpack"):
        extract_archive(broken)
    with pytest.raises(ExtractError, match="not there"):
        extract_archive(tmp_path / "missing.zip")
    (tmp_path / "notes.txt").write_text("x", "utf-8")
    with pytest.raises(ExtractError, match="not an archive"):
        extract_archive(tmp_path / "notes.txt")


def test_manager_unpacks_and_reports(manager, tmp_path):
    events: list[tuple[str, str, str]] = []
    manager.on_event = lambda name, task: events.append((name, task.filename, task.dest_dir))
    archive = _zip(tmp_path / "dl" / "pack.zip", {"a.txt": b"a"})
    task = _finished_task(manager, archive)
    target = manager.extract_task(task.id).result(20)
    assert Path(target) == tmp_path / "dl" / "pack" and (Path(target) / "a.txt").exists()
    assert ("extracted", "pack.zip", target) in events and archive.exists()

    # The automatic path can delete the archive once it is unpacked.
    again = manager._call(manager._extract_task(task.id, True)).result(20)
    assert Path(again).name == "pack (1)" and not archive.exists()

    bad = tmp_path / "dl" / "bad.zip"
    bad.write_bytes(b"nope")
    with pytest.raises(ExtractError):
        manager.extract_task(_finished_task(manager, bad).id).result(20)
    assert any(name == "extract-failed" and filename == "bad.zip" for name, filename, _ in events)
    unfinished = DownloadTask(url="https://e/x.zip", filename="x.zip", dest_dir=str(tmp_path), status=Status.PAUSED)
    manager.tasks[unfinished.id] = unfinished
    with pytest.raises(ExtractError, match="finished"):
        manager.extract_task(unfinished.id).result(20)


def test_extract_here_from_the_window(app, window, tmp_path):
    archive = _zip(tmp_path / "dl" / "site.zip", {"index.html": b"<html></html>"})
    task = _finished_task(window.manager, archive)
    window._tick()
    window._select_task(task.id)
    assert window.selected_tasks() == [task]
    window.extract_selected()
    wait_until(app, lambda: (tmp_path / "dl" / "site" / "index.html").exists(), 20, "unpacked")
    wait_until(app, lambda: "unpacked to" in window.statusBar().currentMessage(), 5, "status message")


# ------------------------------------------------------------------- site rules
def test_site_rule_matching():
    s = Settings(
        site_rules=[
            {"host": "example.com", "connections": 2},
            {"host": "cdn.example.com", "connections": 6, "speed_kb": 100},
            {"host": "", "connections": 9},
        ]
    )
    assert s.site_rule("https://example.com/a")["connections"] == 2
    assert s.site_rule("https://www.example.com/a")["connections"] == 2
    assert s.site_rule("https://img.cdn.example.com/a")["connections"] == 6, "the most specific rule wins"
    assert s.site_rule("https://notexample.com/a") is None and s.site_rule("not a url") is None


def test_site_rule_shapes_the_download(server, tmp_path):
    rules = [{"host": "127.0.0.1", "connections": 2, "speed_kb": 4096, "user_agent": "SiteRuleAgent/1.0"}]
    m = DownloadManager(_settings(tmp_path, site_rules=rules), state_path=tmp_path / "s.json")
    m.start()
    try:
        task = m.add(server.url("/file"), filename="ruled.bin").result(10)
        assert task.connections == 2 and task.speed_limit == 4096 * 1024
        assert task.headers.get("User-Agent") == "SiteRuleAgent/1.0"
        assert m.wait(task.id, 60).status == Status.COMPLETED
        agents = {r.get("User-Agent") for r in server.requests}
        assert "SiteRuleAgent/1.0" in agents

        explicit = m.add(server.url("/file"), filename="explicit.bin", connections=5, start=False).result(10)
        assert explicit.connections == 5, "a number chosen in the dialog beats the site rule"
    finally:
        m.stop()


# ----------------------------------------------------------------------- the API
def _call(
    port: int,
    method: str,
    path: str,
    token: str | None = "secret-token",
    body: dict | None = None,
    host: str | None = None,
):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    if token is not None:
        req.add_header("X-API-Key", token)
    if host:
        req.add_header("Host", host)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=15) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_local_api_controls_downloads(server, tmp_path):
    settings = _settings(tmp_path, api_enabled=True, api_port=0, api_token="secret-token")
    m = DownloadManager(settings, state_path=tmp_path / "s.json")
    m.start()
    try:
        port = m.api_port
        assert port and port > 0

        assert _call(port, "GET", "/api/v1/status", token=None)[0] == 401
        assert _call(port, "GET", "/api/v1/status", token="wrong")[0] == 401
        code, body = _call(port, "GET", "/api/v1/status", host="evil.example.com")
        assert code == 403 and "127.0.0.1" in body["error"], "requests naming another host are refused"
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1/status")
        req.add_header("Authorization", "Bearer secret-token")
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = json.loads(resp.read())
        assert status["ok"] and status["total"] == 0 and "version" in status

        assert _call(port, "POST", "/api/v1/downloads", body={"url": "ftp://x/y"})[0] == 400
        assert _call(port, "POST", "/api/v1/downloads", body={"nope": 1})[0] == 400
        server.delay = 0.25
        code, body = _call(port, "POST", "/api/v1/downloads", body={"url": server.url("/file"), "filename": "api.bin"})
        assert code == 201 and body["download"]["filename"] == "api.bin"
        tid = body["download"]["id"]
        task = m.tasks[tid]
        deadline = time.time() + 15
        while task.downloaded == 0 and time.time() < deadline:
            time.sleep(0.05)

        code, body = _call(port, "GET", "/api/v1/downloads")
        assert code == 200 and [d["id"] for d in body["downloads"]] == [tid]
        assert body["downloads"][0]["status"] == "downloading" and body["downloads"][0]["downloaded"] > 0
        assert _call(port, "GET", "/api/v1/downloads?status=completed")[1]["downloads"] == []

        assert _call(port, "POST", f"/api/v1/downloads/{tid}/pause")[0] == 200
        deadline = time.time() + 10
        while task.status != Status.PAUSED and time.time() < deadline:
            time.sleep(0.05)
        assert _call(port, "GET", f"/api/v1/downloads/{tid}")[1]["download"]["status"] == "paused"

        server.delay = 0.0
        assert _call(port, "POST", f"/api/v1/downloads/{tid}/resume")[0] == 200
        assert m.wait(tid, 60).status == Status.COMPLETED
        done = _call(port, "GET", f"/api/v1/downloads/{tid}")[1]["download"]
        assert done["status"] == "completed" and done["progress"] == 1.0 and done["path"].endswith("api.bin")

        assert _call(port, "DELETE", f"/api/v1/downloads/{tid}?delete_file=1")[0] == 200
        assert tid not in m.tasks and not Path(done["path"]).exists()
        assert _call(port, "GET", f"/api/v1/downloads/{tid}")[0] == 404

        # Switching it off in Settings closes the port; a new token replaces the old one.
        m.update_settings(replace(m.settings, api_token="other")).result(10)
        assert _call(m.api_port, "GET", "/api/v1/status")[0] == 401
        assert _call(m.api_port, "GET", "/api/v1/status", token="other")[0] == 200
        m.update_settings(replace(m.settings, api_enabled=False)).result(10)
        assert m.api_port is None
    finally:
        m.stop()


def test_api_is_off_by_default(manager):
    assert manager.settings.api_enabled is False and manager.api_port is None


# ---------------------------------------------------------- metadata and thumbnail
def test_media_runner_embeds_metadata_and_cover(monkeypatch, tmp_path):
    import yt_dlp

    from .test_idm_inspired import _FakeYDL

    monkeypatch.setattr(yt_dlp, "YoutubeDL", _FakeYDL)
    _FakeYDL.reply = None

    def opts_for(ffmpeg: str | None, **kw) -> dict:
        _FakeYDL.seen = []
        task = DownloadTask(url="https://v.example/x", filename="clip.mp4", dest_dir=str(tmp_path), kind="media")
        MediaRunner(task, ffmpeg=ffmpeg, **kw)._run_blocking()
        return _FakeYDL.seen[-1]

    both = opts_for("C:/ffmpeg/ffmpeg.exe", embed_metadata=True, embed_thumbnail=True)
    keys = [p["key"] for p in both["postprocessors"]]
    assert keys == ["FFmpegMetadata", "EmbedThumbnail"] and both["writethumbnail"] is True
    only_meta = opts_for("C:/ffmpeg/ffmpeg.exe", embed_metadata=True)
    assert [p["key"] for p in only_meta["postprocessors"]] == ["FFmpegMetadata"] and "writethumbnail" not in only_meta
    without = opts_for(None, embed_metadata=True, embed_thumbnail=True)
    assert "postprocessors" not in without and "writethumbnail" not in without, "nothing to embed with, no ffmpeg"
    assert Settings().embed_metadata is True and Settings().embed_thumbnail is False


# ------------------------------------------------------------------ translations
def test_tr_handles_shortcut_marks_and_falls_back(bengali):
    assert i18n.language() == "bn"
    assert i18n.tr("Add URL") == bengali["Add URL"]
    assert i18n.tr("&Add new download…") == bengali["Add new download"] + "…"
    assert i18n.tr("&Open\tEnter") == bengali["Open"] + "\tEnter"
    assert i18n.tr("Add one link, or many at once  (Ctrl+N)") == bengali["Add one link, or many at once"] + "  (Ctrl+N)"
    assert i18n.tr("Receiving data…") == bengali["Receiving data…"]
    assert i18n.tr("Something nobody translated") == "Something nobody translated"
    assert i18n.tr("") == ""
    i18n.set_language("en")
    assert i18n.tr("Add URL") == "Add URL" and i18n.language() == "en"
    assert i18n.set_language("xx") == "en"
    assert i18n.resolve_language("bn") == "bn" and i18n.resolve_language("klingon") == "en"
    assert i18n.resolve_language("auto") in i18n.LANGUAGES


def test_every_translated_text_exists_in_the_interface():
    """A typo in a key would silently leave that text in English: every key must be real."""
    sources = [p.read_text("utf-8") for p in (ROOT / "src" / "idm" / "gui").glob("*.py")]
    sources += [(ROOT / "src" / "idm" / "engine" / name).read_text("utf-8") for name in ("media.py", "settings.py")]
    text = "\n".join(sources).replace("&", "")

    def real(key: str) -> bool:
        # "When done: Sleep" is put together from "When done: " and "Sleep" at run time.
        return key in text or (key.startswith("When done: ") and key.removeprefix("When done: ") in text)

    missing = [key for key in bn.STRINGS if not real(key)]
    assert not missing, f"not found in the interface code: {missing}"
    assert all(value.strip() for value in bn.STRINGS.values())
    assert len(bn.STRINGS) > 250


def test_window_is_translated_when_shown(app, tmp_path, bengali):
    mgr = DownloadManager(_settings(tmp_path), state_path=tmp_path / "state.json")
    mgr.start()
    win = MainWindow(mgr, apply_theme(app))
    try:
        i18n.translate_tree(win)
        labels = [a.iconText() for a in win.toolbar.actions() if not a.isSeparator() and a.iconText()]
        assert labels[0] == bengali["Add URL"] and bengali["Stop Queue"] in labels and "Add URL" not in labels
        menus = [a.text() for a in win.menuBar().actions()]
        assert menus == [bengali[k] for k in ("Tasks", "File", "Downloads", "View", "Help")]
        assert win.act_add.text() == bengali["Add new download"] + "…"
        assert win.act_add.shortcut().toString() == "Ctrl+N", "shortcuts are untouched"
        assert win.model.headerData(0, Qt.Orientation.Horizontal) == bengali["File name"]
        assert win.when_done.itemText(0) == bengali["When done: Do nothing"] and win.when_done.itemData(0) == "nothing"
        i18n.translate_tree(win)
        assert win.act_add.text() == bengali["Add new download"] + "…", "translating twice changes nothing"

        from idm.gui.models import status_text

        t = DownloadTask(url="https://e/a.zip", filename="a.zip", dest_dir="d", status=Status.PAUSED)
        assert status_text(t) == bengali["Paused"]

        # The category tree keeps its English names as keys (filters, tests) and paints the translation.
        assert win.sidebar.topLevelItem(0).text(0) == "All downloads"
        win.select_filter("Compressed")

        # Settings: tabs, check boxes; and the grabber's filter still works by data, not by text.
        dlg = SettingsDialog(mgr.settings, manager=mgr)
        i18n.translate_tree(dlg)
        assert (
            dlg.tabs.tabText(0) == bengali["General"]
            and dlg.show_progress.text() == bengali["Open a progress window when a download starts"]
        )
        dlg.show_tab("Scheduler")  # still found by its English name? it was translated: falls through quietly
        from idm.engine.grabber import extract_links
        from idm.gui.grabber_dialog import SiteGrabberDialog

        grab = SiteGrabberDialog(mgr, win.theme)
        i18n.translate_tree(grab)
        grab.set_links(
            extract_links('<a href="/a.jpg">a</a><a href="/b.zip">b</a><a href="/c.html">c</a>', "https://e.com/")
        )
        grab.kind.setCurrentIndex(grab.kind.findData("Images"))
        assert [it.text(0) for it in grab._items() if not it.isHidden()] == ["a.jpg"]
        menu = QMenu()
        menu.addAction("&Properties")
        i18n.translate_tree(menu)
        assert menu.actions()[0].text() == bengali["Properties"]
    finally:
        win._timer.stop()
        mgr.on_event = None
        mgr.stop()
        win.close()


def test_install_watches_windows_and_can_be_switched_back(app):
    from PySide6.QtWidgets import QDialog, QPushButton, QVBoxLayout

    try:
        assert i18n.install(app, "bn") == "bn"
        dlg = QDialog()
        button = QPushButton("Cancel")
        QVBoxLayout(dlg).addWidget(button)
        dlg.setWindowTitle("Download file info")
        dlg.show()
        app.processEvents()
        assert button.text() == bn.STRINGS["Cancel"] and dlg.windowTitle() == bn.STRINGS["Download file info"]
        dlg.close()
        assert i18n.install(app, "en") == "en"
        plain = QDialog()
        other = QPushButton("Cancel")
        QVBoxLayout(plain).addWidget(other)
        plain.show()
        app.processEvents()
        assert other.text() == "Cancel"
        plain.close()
    finally:
        i18n.install(app, "en")


# --------------------------------------------------------------------- settings
def test_settings_dialog_sites_remote_control_and_language(app, tmp_path):
    settings = _settings(
        tmp_path, site_rules=[{"host": "example.com", "connections": 4, "speed_kb": 0, "user_agent": ""}]
    )
    dlg = SettingsDialog(settings)
    assert dlg.sites.rowCount() == 1 and dlg.sites.item(0, 0).text() == "example.com"
    dlg._add_site_row({})
    dlg.sites.item(1, 0).setText("https://CDN.Example.org/some/path")
    dlg.sites.item(1, 1).setText("99")
    dlg.sites.item(1, 2).setText("250")
    dlg.sites.item(1, 3).setText("Mozilla/5.0 Test")
    dlg._add_site_row({})  # left empty: dropped
    assert dlg.site_rules() == [
        {"host": "example.com", "connections": 4, "speed_kb": 0, "user_agent": ""},
        {"host": "cdn.example.org", "connections": 32, "speed_kb": 250, "user_agent": "Mozilla/5.0 Test"},
    ]
    dlg.sites.selectRow(0)
    dlg._remove_site_rows()
    assert [r["host"] for r in dlg.site_rules()] == ["cdn.example.org"]

    assert dlg.api_token.text() == "" and not dlg.api_enabled.isChecked()
    dlg.api_enabled.setChecked(True)
    token = dlg.api_token.text()
    assert len(token) >= 24, "a token is created when the API is switched on"
    dlg._new_token()
    assert dlg.api_token.text() != token
    dlg.api_port.setValue(7001)
    assert "7001" in dlg.api_example.text()
    dlg.sound_rows["complete"][0].setChecked(True)
    dlg.embed_thumbnail.setChecked(True)
    dlg.auto_extract.setChecked(True)
    assert dlg.auto_extract_delete.isEnabled()
    out = dlg.result_settings()
    assert out.api_enabled and out.api_port == 7001 and out.api_token == dlg.api_token.text()
    assert (
        out.sounds["complete"] == "default" and out.embed_thumbnail and out.auto_extract and not out.auto_extract_delete
    )
    assert not hasattr(dlg, "language_box") and out.language == "en", "no language choice in Settings"
    assert [r["host"] for r in out.site_rules] == ["cdn.example.org"]


def test_add_dialog_uses_the_site_rule_for_connections(app, window, server):
    from idm.gui.add_dialog import AddDownloadDialog

    mgr = window.manager
    mgr.update_settings(replace(mgr.settings, site_rules=[{"host": "127.0.0.1", "connections": 3}])).result(5)
    dlg = AddDownloadDialog(mgr, window.theme, server.url("/file"), window)
    assert dlg.conn_spin.value() == 4
    wait_until(app, lambda: dlg.start_btn.isEnabled(), 10, "probe")
    assert dlg.conn_spin.value() == 3
    dlg.close()
