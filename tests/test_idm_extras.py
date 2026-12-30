"""Named queues with their own schedules, move/rename, the site grabber, the drop target and
toolbar customisation."""

from __future__ import annotations

import os
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QMimeData, QPoint, Qt, QUrl
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

from idm.engine import DownloadManager, DownloadTask, Settings, Status
from idm.engine import schedule as sched
from idm.engine.grabber import GrabbedLink, extract_links, same_site
from idm.engine.settings import QueueSpec
from idm.gui.grabber_dialog import EVERYTHING, PAGES, SiteGrabberDialog, link_type
from idm.gui.main_window import MainWindow
from idm.gui.models import TaskFilter
from idm.gui.queues_dialog import MAIN_LABEL, QueuesDialog, valid_queue_name
from idm.gui.theme import apply_theme

from .test_engine import FILE_SIZE, LocalServer
from .test_gui import wait_until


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


# ------------------------------------------------------------------------ queues
def test_queue_specs_and_fallback_to_main():
    s = Settings(
        max_concurrent_downloads=4,
        schedule_enabled=True,
        schedule_start="01:00",
        schedule_stop="02:00",
        queues=[{"name": "Night", "schedule_enabled": True, "schedule_start": "23:00", "concurrent": 2}, {"name": " "}],
    )
    assert s.queue_names() == ["Night"]
    night = s.queue_spec("Night")
    assert (night.name, night.schedule_start, night.schedule_stop, night.concurrent) == ("Night", "23:00", "07:00", 2)
    main = s.queue_spec("")
    assert (main.name, main.schedule_start, main.concurrent, main.schedule_enabled) == ("", "01:00", 4, True)
    assert s.queue_spec("deleted long ago").name == ""
    assert s.queue_of("Night") == "Night" and s.queue_of("gone") == "" and s.queue_of("") == ""
    # The pure schedule functions take a queue just like the settings.
    assert sched.is_open(night, datetime(2026, 11, 2, 23, 30)) and not sched.is_open(
        night, datetime(2026, 11, 2, 12, 0)
    )
    assert sched.describe(QueueSpec(name="x"), datetime(2026, 11, 2, 12, 0)) == ""


def test_each_queue_has_its_own_window_and_limit(server, tmp_path):
    settings = _settings(
        tmp_path,
        max_concurrent_downloads=1,
        queues=[{"name": "Night", "schedule_enabled": True, "schedule_start": "23:00", "schedule_stop": "07:00"}],
    )
    fake = [datetime(2026, 11, 2, 12, 0).timestamp()]  # noon: Night is closed, the main queue is not scheduled
    m = DownloadManager(settings, state_path=tmp_path / "state.json")
    m.clock = lambda: fake[0]
    m.schedule_poll = 0.05
    m.start()
    try:
        night = m.add(server.url("/file"), filename="night.bin", start=False).result(10)
        m.set_task_queue([night.id], "Night").result(5)
        assert night.queue == "Night"
        m.start_all("Night").result(5)
        day = m.add(server.url("/file"), filename="day.bin").result(10)
        assert m.wait(day.id, 60).status == Status.COMPLETED  # the main queue runs although Night is closed
        assert night.status == Status.QUEUED and night.downloaded == 0
        assert m.schedule_note("Night") == "starts at 23:00" and m.schedule_note() == ""

        fake[0] = datetime(2026, 11, 2, 23, 5).timestamp()
        assert m.wait(night.id, 60).status == Status.COMPLETED
    finally:
        m.stop()


def test_closing_window_holds_only_that_queue(server, tmp_path):
    settings = _settings(
        tmp_path,
        max_concurrent_downloads=2,
        queues=[{"name": "Night", "schedule_enabled": True, "schedule_start": "23:00", "schedule_stop": "07:00"}],
    )
    fake = [datetime(2026, 11, 2, 23, 30).timestamp()]
    m = DownloadManager(settings, state_path=tmp_path / "state.json")
    m.clock = lambda: fake[0]
    m.schedule_poll = 0.05
    m.start()
    try:
        server.delay = 0.05
        night = m.add(server.url("/file"), filename="night.bin", start=False).result(10)
        m.set_task_queue([night.id], "Night").result(5)
        m.start_task(night.id)
        day = m.add(server.url("/file"), filename="day.bin").result(10)
        deadline = time.time() + 20
        while (night.downloaded < 128 * 1024 or day.downloaded < 128 * 1024) and time.time() < deadline:
            time.sleep(0.05)
        assert night.status == day.status == Status.DOWNLOADING, "a named queue runs beside the main one"

        fake[0] = datetime(2026, 11, 3, 7, 5).timestamp()  # Night closes
        deadline = time.time() + 10
        while night.status == Status.DOWNLOADING and time.time() < deadline:
            time.sleep(0.05)
        assert night.status == Status.QUEUED, "held by its schedule, not paused by the user"
        assert day.status == Status.DOWNLOADING, "the main queue is untouched"
        server.delay = 0.0
        assert m.wait(day.id, 60).status == Status.COMPLETED
        fake[0] = datetime(2026, 11, 3, 23, 0).timestamp()
        assert m.wait(night.id, 60).status == Status.COMPLETED
    finally:
        m.stop()


def test_queue_limit_and_start_stop_by_queue(server, tmp_path):
    settings = _settings(tmp_path, max_concurrent_downloads=3, queues=[{"name": "Slow", "concurrent": 1}])
    m = DownloadManager(settings, state_path=tmp_path / "state.json")
    m.start()
    try:
        server.delay = 0.25
        slow = [m.add(server.url("/file"), filename=f"s{i}.bin", start=False).result(10) for i in range(3)]
        other = m.add(server.url("/file"), filename="main.bin", start=False).result(10)
        m.set_task_queue([t.id for t in slow], "Slow").result(5)
        m.start_all("Slow").result(5)
        deadline = time.time() + 10
        while slow[0].status != Status.DOWNLOADING and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.4)
        assert [t.status for t in slow] == [Status.DOWNLOADING, Status.QUEUED, Status.QUEUED], "one at a time"
        assert other.status == Status.PAUSED, "starting one queue leaves the others alone"

        m.pause_queued("Slow").result(5)
        assert [t.status for t in slow] == [Status.DOWNLOADING, Status.PAUSED, Status.PAUSED]
        m.pause_all("Slow").result(5)
        deadline = time.time() + 10
        while slow[0].status == Status.DOWNLOADING and time.time() < deadline:
            time.sleep(0.05)
        assert slow[0].status == Status.PAUSED

        # Deleting the queue sends its files back to the main one.
        m.update_settings(replace(m.settings, queues=[])).result(5)
        assert m.settings.queue_of(slow[0].queue) == ""
        assert DownloadTask.from_dict(slow[0].to_dict()).queue == "Slow"
    finally:
        m.stop()


def test_queue_name_rules():
    assert valid_queue_name("Night", ["Work"]) == ""
    assert "name" in valid_queue_name("  ", [])
    assert "already" in valid_queue_name("work", ["Work"])
    assert "already" in valid_queue_name(MAIN_LABEL, [])
    assert "long" in valid_queue_name("x" * 41, [])


def test_scheduler_dialog_edits_queues(app, tmp_path, monkeypatch):
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Ok)
    settings = _settings(tmp_path, max_concurrent_downloads=3, queues=[{"name": "Night", "concurrent": 2}])
    dlg = QueuesDialog(settings, select="Night")
    assert [dlg.list.item(i).text() for i in range(dlg.list.count())] == [MAIN_LABEL, "Night"]
    assert dlg.title.text() == "Night" and dlg.concurrent.value() == 2 and dlg.delete_btn.isEnabled()
    dlg.enabled.setChecked(True)
    dlg.start.setTime(dlg.start.time().fromString("22:15", "HH:mm"))
    dlg.days[6].setChecked(False)
    assert not dlg.add_queue("night"), "duplicate names are refused"
    assert dlg.add_queue("Weekend")
    dlg.concurrent.setValue(5)
    dlg.list.setCurrentRow(0)
    assert dlg.title.text() == MAIN_LABEL and not dlg.delete_btn.isEnabled() and dlg.concurrent.value() == 3
    dlg.concurrent.setValue(4)
    out = dlg.result_settings()
    assert out.max_concurrent_downloads == 4 and out.schedule_enabled is False
    assert out.queue_names() == ["Night", "Weekend"]
    night = out.queue_spec("Night")
    assert night.schedule_enabled and night.schedule_start == "22:15" and night.schedule_days == [0, 1, 2, 3, 4, 5]
    assert out.queue_spec("Weekend").concurrent == 5
    dlg.list.setCurrentRow(1)
    dlg._delete_queue()
    assert dlg.result_settings().queue_names() == ["Weekend"]


def test_queues_in_the_tree_and_toolbar_scope(app, window, server, monkeypatch):
    mgr = window.manager
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Ok)
    a = mgr.add(server.url("/norange"), filename="a.bin", start=False).result(10)
    b = mgr.add(server.url("/norange"), filename="b.bin", start=False).result(10)
    wait_until(app, lambda: window.model.rowCount() == 2, 10, "rows")
    window._select_task(a.id)
    assert window.create_queue("Night", move_selection=True)
    assert not window.create_queue("night"), "duplicate"
    assert a.queue == "Night" and b.queue == ""

    queues = window._sidebar_tops()[-1]
    assert queues.text(0) == TaskFilter.QUEUES
    assert [queues.child(i).text(0) for i in range(queues.childCount())] == [MAIN_LABEL, "Night"]
    window._tick()
    from idm.gui.main_window import CountRole

    assert [queues.child(i).data(0, CountRole) for i in range(2)] == [1, 1] and queues.data(0, CountRole) == 2

    window.select_queue("Night")
    assert [window.model.task_at(r).filename for r in range(window.model.rowCount())] == ["a.bin"]
    assert window.current_queue() == "Night"
    window._tick()
    assert window.act_start_queue.isEnabled()

    # Start Queue with a queue chosen starts that queue only.
    window.act_start_queue.trigger()
    wait_until(app, lambda: a.status == Status.COMPLETED, 30, "queue item completes")
    assert b.status == Status.PAUSED
    window._tick()
    assert window.model.rowCount() == 0, "finished files leave the queue view"
    assert not window.act_start_queue.isEnabled()

    window.select_queue("")
    assert window.current_queue() == ""
    assert [window.model.task_at(r).filename for r in range(window.model.rowCount())] == ["b.bin"]
    window._select_task(b.id)
    window.set_queue_selected("Night")
    assert b.queue == "Night"
    window.select_filter(TaskFilter.ALL)
    assert window.current_queue() is None


# ------------------------------------------------------------------- move / rename
def test_move_finished_file_and_partial_download(server, manager, tmp_path):
    done = manager.add(server.url("/norange"), filename="report.bin").result(10)
    assert manager.wait(done.id, 60).status == Status.COMPLETED
    target = tmp_path / "archive" / "2026" / "final report.bin"
    manager.relocate_task(done.id, str(target)).result(30)
    assert target.stat().st_size == FILE_SIZE and not (tmp_path / "dl" / "report.bin").exists()
    assert done.final_path == target and done.filename == "final report.bin"

    other = manager.add(server.url("/norange"), filename="other.bin").result(10)
    assert manager.wait(other.id, 60).status == Status.COMPLETED
    with pytest.raises(FileExistsError):
        manager.relocate_task(other.id, str(target)).result(30)
    assert other.final_path.exists(), "nothing is lost when the target is taken"

    # A stopped download takes its partial data along and finishes at the new place.
    server.delay = 0.1
    part = manager.add(server.url("/file"), filename="big.bin").result(10)
    deadline = time.time() + 20
    while part.downloaded < 256 * 1024 and time.time() < deadline:
        time.sleep(0.05)
    with pytest.raises(ValueError, match="stop the download"):
        manager.relocate_task(part.id, str(tmp_path / "x.bin")).result(30)
    manager.pause_task(part.id)
    deadline = time.time() + 10
    while part.status != Status.PAUSED and time.time() < deadline:
        time.sleep(0.05)
    kept = part.downloaded
    moved = tmp_path / "elsewhere" / "renamed.bin"
    manager.relocate_task(part.id, str(moved)).result(30)
    assert Path(str(moved) + ".part").exists() and part.downloaded == kept > 0
    server.delay = 0.0
    manager.start_task(part.id)
    assert manager.wait(part.id, 60).status == Status.COMPLETED
    assert moved.stat().st_size == FILE_SIZE


def test_move_rename_from_the_window(app, window, server, tmp_path, monkeypatch):
    task = window.manager.add(server.url("/norange"), filename="old name.bin").result(10)
    wait_until(app, lambda: task.status == Status.COMPLETED, 30, "completion")
    wait_until(app, lambda: window.selected_tasks(), 5, "selection")
    window._tick()
    assert window.act_move.isEnabled()
    target = tmp_path / "moved" / "new name.bin"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), ""))
    window.act_move.trigger()
    assert "Moving" in window.statusBar().currentMessage(), "the move runs in the background"
    wait_until(app, lambda: target.exists() and task.filename == "new name.bin", 20, "moved")
    wait_until(app, lambda: "Now at" in window.statusBar().currentMessage(), 5, "result reported")
    warned: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    (tmp_path / "moved" / "taken.bin").write_bytes(b"x")
    window.relocate_task(task, str(tmp_path / "moved" / "taken.bin"))
    wait_until(app, lambda: bool(warned), 20, "refusal reported")
    assert "already exists" in warned[0] and target.exists()


# -------------------------------------------------------------------- site grabber
PAGE = """
<html><head><base href="/gallery/"></head><body>
<a href="photos/one.JPG">First photo</a>
<a href="/files/setup.exe" title="Installer"></a>
<a href="https://other.example.org/movie.mkv">Movie</a>
<a href="page2.html">Next page</a> <a href="page2.html#top">again</a>
<a href="mailto:me@example.com">mail</a> <a href="javascript:void(0)">js</a> <a href="#frag">frag</a>
<img src="thumb.png" alt="A thumbnail"> <img srcset="small.webp 1x, large.webp 2x">
<video src="clip.mp4"></video><audio><source src="song.mp3"></audio>
<a href="photos/one.JPG">duplicate</a>
<a href="/download?id=7">No extension</a>
</body></html>
"""


def test_extract_links():
    links = extract_links(PAGE, "https://www.example.com/index.html")
    by_url = {link.url: link for link in links}
    assert list(by_url) == [
        "https://www.example.com/gallery/photos/one.JPG",
        "https://www.example.com/files/setup.exe",
        "https://other.example.org/movie.mkv",
        "https://www.example.com/gallery/page2.html",
        "https://www.example.com/gallery/thumb.png",
        "https://www.example.com/gallery/large.webp",
        "https://www.example.com/gallery/clip.mp4",
        "https://www.example.com/gallery/song.mp3",
        "https://www.example.com/download?id=7",
    ]
    photo = by_url["https://www.example.com/gallery/photos/one.JPG"]
    assert (photo.name, photo.ext, photo.text, photo.tag, photo.is_page) == (
        "one.JPG",
        "jpg",
        "First photo",
        "a",
        False,
    )
    assert by_url["https://www.example.com/files/setup.exe"].text == "Installer"
    assert by_url["https://www.example.com/gallery/thumb.png"].text == "A thumbnail"
    assert by_url["https://www.example.com/gallery/page2.html"].is_page
    assert by_url["https://www.example.com/download?id=7"].is_page
    assert not by_url["https://www.example.com/gallery/clip.mp4"].is_page
    assert extract_links("<a href='x.zip'", "https://e.com/") == [] or True  # broken markup never raises
    assert same_site("https://www.example.com/a", "http://example.com/b")
    assert not same_site("https://example.com/a", "https://other.example.org/b")

    settings = Settings()
    types = {link.name: link_type(link, settings) for link in links}
    assert types["one.JPG"] == "Images" and types["setup.exe"] == "Programs" and types["movie.mkv"] == "Video"
    assert types["song.mp3"] == "Music" and types["page2.html"] == "Web page" and types["large.webp"] == "Images"


def test_grab_links_from_a_live_page(server, manager):
    links = manager.grab_links(server.url("/page")).result(20)
    assert [(link.url, link.tag) for link in links] == [(server.url("/file"), "video")]
    with pytest.raises(Exception):  # noqa: B017 - any network error is fine, it must just not hang
        manager.grab_links(server.url("/missing")).result(20)


def test_grabber_dialog_filters_and_picks(app, manager):
    dlg = SiteGrabberDialog(manager, apply_theme(app))
    assert not dlg.download_btn.isEnabled()
    dlg.url_edit.setText("ftp://nope")
    dlg.fetch()
    assert "not a web address" in dlg.status.text()
    dlg.set_links(extract_links(PAGE, "https://www.example.com/index.html"))
    items = dlg._items()
    assert len(items) == 9
    shown = lambda: sorted(it.text(0) for it in items if not it.isHidden())  # noqa: E731
    assert "page2.html" not in shown() and len(shown()) == 7, "web pages are left out by default"
    dlg.kind.setCurrentText("Images")
    assert shown() == ["large.webp", "one.JPG", "thumb.png"]
    dlg.needle.setText("photos")
    assert shown() == ["one.JPG"]
    dlg.needle.clear()
    dlg._set_shown(Qt.CheckState.Checked)
    assert sorted(dlg.urls()) == [
        "https://www.example.com/gallery/large.webp",
        "https://www.example.com/gallery/photos/one.JPG",
        "https://www.example.com/gallery/thumb.png",
    ]
    assert dlg.download_btn.isEnabled() and dlg.download_btn.text() == "Download ticked (3)"
    dlg.kind.setCurrentText(PAGES)
    assert shown() == ["download", "page2.html"]
    dlg.kind.setCurrentText(EVERYTHING)
    assert len(shown()) == 9
    assert len(dlg.urls()) == 3, "ticks survive changing the filter"
    dlg._set_shown(Qt.CheckState.Unchecked, everything=True)
    assert dlg.urls() == [] and not dlg.download_btn.isEnabled()
    dlg.close()


def test_grabber_from_the_window_hands_links_to_the_add_dialog(app, window, server, monkeypatch):
    from idm.gui.add_dialog import AddDownloadDialog

    def grabber_exec(dlg: SiteGrabberDialog) -> int:
        wait_until(app, lambda: bool(dlg.links), 20, "links from the page")
        dlg.kind.setCurrentText(EVERYTHING)
        dlg._set_shown(Qt.CheckState.Checked)
        return QDialog.DialogCode.Accepted

    seen: list[list[str]] = []

    def add_exec(dlg: AddDownloadDialog) -> int:
        seen.append(dlg.batch_urls() or [dlg.url()])  # one link opens the ordinary dialog
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(SiteGrabberDialog, "exec", grabber_exec)
    monkeypatch.setattr(AddDownloadDialog, "exec", add_exec)
    window.run_grabber(server.url("/page"))
    assert seen == [[server.url("/file")]]


# ------------------------------------------------------- drop target and toolbar
def test_drop_target_shows_hides_and_adds(app, window, server, monkeypatch):
    assert window.drop_target is None
    window.act_drop_target.setChecked(True)
    target = window.drop_target
    assert target is not None and target.isVisible()
    assert target.windowFlags() & Qt.WindowType.WindowStaysOnTopHint

    added: list[str] = []
    monkeypatch.setattr(window, "add_url", lambda url="", **kw: added.append(url))
    mime = QMimeData()
    mime.setUrls([QUrl(server.url("/file"))])
    assert window._urls_from_mime(mime) == [server.url("/file")]
    target.dropped.emit([server.url("/file")])
    target.dropped.emit(["https://a.example/x.zip", "https://a.example/y.zip"])
    assert added == [server.url("/file"), "https://a.example/x.zip\nhttps://a.example/y.zip"]

    target.move(QPoint(120, 140))
    window._save_ui_state()
    target.hide_requested.emit()
    assert not window.act_drop_target.isChecked() and not target.isVisible()
    target.place(QPoint(-90000, -90000))  # a position on a monitor that is gone falls back to the default
    assert target.pos() != QPoint(-90000, -90000)


def test_toolbar_customisation_persists(app, window):
    def labels() -> list[str]:
        return [a.iconText() for a in window.toolbar.actions() if not a.isSeparator() and a.iconText()]

    def separators() -> int:
        return sum(1 for a in window.toolbar.actions() if a.isSeparator())

    assert len(labels()) == 11 and separators() == 5
    assert window.toolbar.iconSize().width() == 30
    window._set_toolbar_button("Grabber", False)
    window._set_toolbar_button("Options", False)
    window._set_toolbar_button("Scheduler", False)
    assert "Grabber" not in labels() and "Options" not in labels() and len(labels()) == 8
    assert separators() == 3, "an emptied group takes its separator with it"
    assert window.act_options.isVisible(), "hidden on the toolbar, still in the menus"
    window.customize_toolbar(small=True, labels=False)
    assert window.toolbar.iconSize().width() == 22
    assert window.toolbar.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonIconOnly

    window._save_ui_state()
    window.customize_toolbar(small=False, labels=True, hidden=set())
    assert len(labels()) == 11
    window._restore_ui_state()
    assert len(labels()) == 8 and window._toolbar_hidden == {"Grabber", "Options", "Scheduler"}
    assert window.toolbar.iconSize().width() == 22 and not window._toolbar_labels

    # View › Toolbar lists every button and resets.
    from PySide6.QtWidgets import QMenu

    menu = QMenu()
    window._fill_toolbar_menu(menu)
    texts = [a.text() for a in menu.actions() if not a.isSeparator()]
    assert texts[:2] == ["&Small buttons", "&Text labels"] and "Stop Queue" in texts and texts[-1] == "Reset toolbar"
    menu.actions()[-1].trigger()
    assert len(labels()) == 11 and window.toolbar.iconSize().width() == 30


def test_grabbed_link_is_hashable_and_plain():
    link = GrabbedLink("https://e.com/a.zip", "a.zip", "zip", "", "a")
    assert {link: 1}[link] == 1 and not link.is_page
