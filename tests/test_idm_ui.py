"""The IDM-style pieces: category tree, progress window, properties, refresh address, redownload,
queue controls, speed limiter switch and batch links."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from idm.engine import DownloadManager, DownloadTask, Settings, Status
from idm.engine.download import Segment
from idm.gui.batch_dialog import BatchDownloadDialog, expand_letters, expand_numbers
from idm.gui.main_window import MainWindow
from idm.gui.models import TaskFilter, description_text
from idm.gui.progress_dialog import DownloadProgressDialog, downloaded_text, live_status
from idm.gui.properties_dialog import PropertiesDialog, can_refresh_address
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


@pytest.fixture
def window(app, tmp_path: Path):
    settings = Settings(
        download_dir=str(tmp_path / "dl"),
        connections_per_download=4,
        use_categories=False,
        first_run_done=True,
        check_updates=False,
        show_complete_dialog=False,
    )
    mgr = DownloadManager(settings, state_path=tmp_path / "state.json")
    mgr.start()
    win = MainWindow(mgr, apply_theme(app))
    win.show()
    yield win
    win._timer.stop()
    mgr.on_event = None
    mgr.stop()
    win.close()


# ------------------------------------------------------------------ pure helpers
def test_batch_expansion():
    assert expand_numbers("https://x/img*.jpg", 8, 11, 3) == [
        "https://x/img008.jpg",
        "https://x/img009.jpg",
        "https://x/img010.jpg",
        "https://x/img011.jpg",
    ]
    assert expand_numbers("https://x/a*b*.zip", 1, 2) == ["https://x/a1b1.zip", "https://x/a2b2.zip"]
    assert expand_numbers("https://x/no-wildcard.zip", 1, 5) == []
    assert expand_numbers("https://x/*.zip", 5, 1) == []
    assert expand_letters("https://x/part-*.rar", "a", "c") == [
        "https://x/part-a.rar",
        "https://x/part-b.rar",
        "https://x/part-c.rar",
    ]
    assert expand_letters("https://x/part-*.rar", "c", "a") == []


def test_batch_dialog_preview_and_urls(app):
    dlg = BatchDownloadDialog("https://example.com/p/img*.jpg")
    dlg.first.setValue(1)
    dlg.last.setValue(120)
    dlg.digits.setValue(3)
    urls = dlg.urls()
    assert len(urls) == 120 and urls[0].endswith("img001.jpg") and urls[-1].endswith("img120.jpg")
    assert "120 files" in dlg.preview.text() and dlg.ok.isEnabled()
    dlg.template.setText("https://example.com/p/img.jpg")
    assert not dlg.ok.isEnabled() and "asterisk" in dlg.preview.text()
    dlg.template.setText("mailto:example.com/p/img*.jpg")
    assert dlg.urls() == []


def test_filter_states_narrow_categories():
    settings = Settings()
    done = DownloadTask(url="https://x/a.zip", filename="a.zip", dest_dir="d", status=Status.COMPLETED)
    busy = DownloadTask(url="https://x/b.zip", filename="b.zip", dest_dir="d", status=Status.PAUSED)
    doc = DownloadTask(url="https://x/c.pdf", filename="c.pdf", dest_dir="d", status=Status.PAUSED)
    assert TaskFilter("Compressed").accepts(done, settings) and TaskFilter("Compressed").accepts(busy, settings)
    unfinished = TaskFilter("Compressed", TaskFilter.ACTIVE)
    assert unfinished.accepts(busy, settings) and not unfinished.accepts(done, settings)
    assert not unfinished.accepts(doc, settings)
    finished = TaskFilter("Compressed", TaskFilter.DONE)
    assert finished.accepts(done, settings) and not finished.accepts(busy, settings)
    assert TaskFilter(TaskFilter.ACTIVE) == TaskFilter(TaskFilter.ACTIVE, TaskFilter.ALL)
    assert TaskFilter("Compressed") != unfinished


def test_live_status_and_downloaded_text():
    t = DownloadTask(url="https://x/a.bin", filename="a.bin", dest_dir="d", size=1000)
    t.segments = [Segment(start=0, end=999, downloaded=250)]
    assert live_status(t) == "Waiting in the queue…"
    assert live_status(t, "starts 23:00") == "Waiting · scheduler starts 23:00"
    t.status = Status.DOWNLOADING
    assert live_status(t) == "Receiving data…"
    assert downloaded_text(t) == "250 B (25.00 %)"
    t.note = "verifying checksum"
    assert live_status(t) == "Verifying checksum"
    t.status = Status.ERROR
    t.error = "ClientResponseError: 403, message='Forbidden'"
    assert live_status(t) == "Error: HTTP 403 Forbidden"
    t.status = Status.COMPLETED
    assert downloaded_text(t) == "1000 B (100.00 %)"


def test_description_prefers_the_users_note():
    t = DownloadTask(url="https://www.example.com/a.zip", filename="a.zip", dest_dir="d", title="Page title")
    assert description_text(t) == "Page title"
    t.description = "for the Friday demo"
    assert description_text(t) == "for the Friday demo"
    assert DownloadTask.from_dict(t.to_dict()).description == "for the Friday demo"


# ------------------------------------------------------------------- main window
def test_category_tree_layout_and_counts(app, window, server):
    tops = [window.sidebar.topLevelItem(i) for i in range(window.sidebar.topLevelItemCount())]
    assert [t.text(0) for t in tops] == [TaskFilter.ALL, TaskFilter.ACTIVE, TaskFilter.DONE, TaskFilter.QUEUES]
    children = [tops[0].child(i).text(0) for i in range(tops[0].childCount())]
    assert "Compressed" in children and children[-1] == TaskFilter.TORRENTS
    assert tops[0].isExpanded() and not tops[1].isExpanded()

    window.manager.add(server.url("/norange"), filename="a.zip", start=False).result(10)
    done = window.manager.add(server.url("/norange"), filename="b.zip").result(10)
    wait_until(app, lambda: done.status == Status.COMPLETED, 60, "completion")
    window._tick()
    assert window.filter_counts()["Compressed"] == 2

    window.select_filter("Compressed", TaskFilter.ACTIVE)
    assert tops[1].isExpanded()
    assert [window.model.task_at(r).filename for r in range(window.model.rowCount())] == ["a.zip"]
    window.select_filter("Compressed", TaskFilter.DONE)
    assert [window.model.task_at(r).filename for r in range(window.model.rowCount())] == ["b.zip"]
    window.select_filter("Documents", TaskFilter.DONE)
    assert window.model.rowCount() == 0


def test_toolbar_has_the_idm_buttons_and_no_duplicate_shortcuts(app, window):
    labels = [a.iconText() for a in window.toolbar.actions() if not a.isSeparator() and a.iconText()]
    assert labels == [
        "Add URL",
        "Resume",
        "Stop",
        "Stop All",
        "Delete",
        "Delete Completed",
        "Options",
        "Scheduler",
        "Start Queue",
        "Stop Queue",
        "Grabber",
    ]
    menus = [a.text().replace("&", "") for a in window.menuBar().actions()]
    assert menus == ["Tasks", "File", "Downloads", "View", "Help"]
    from PySide6.QtGui import QAction

    seen: dict[str, str] = {}
    for a in window.findChildren(QAction):
        key = a.shortcut().toString()
        if key:
            assert key not in seen, f"{key} is claimed by both {seen[key]!r} and {a.text()!r}"
            seen[key] = a.text()
    assert {"Ctrl+N", "Del", "Ctrl+F", "Ctrl+,", "Alt+Return"} <= set(seen)


def test_progress_window_follows_a_download(app, window, server):
    server.delay = 0.25
    task = window.manager.add(server.url("/file"), filename="big.bin").result(10)
    wait_until(app, lambda: task.id in window._progress_dialogs, 10, "progress window to open on start")
    dlg: DownloadProgressDialog = window._progress_dialogs[task.id]
    wait_until(app, lambda: task.status == Status.DOWNLOADING and task.downloaded > 0, 10, "progress")
    window._tick()
    assert dlg.isVisible()
    assert "big.bin" in dlg.windowTitle() and "%" in dlg.windowTitle()
    assert dlg.status.text() == "Receiving data…"
    assert dlg.resume.text() == "Yes"
    assert dlg.connections.topLevelItemCount() == len(task.segments) > 1
    assert dlg.pause_btn.text() == "Pause"

    # The limiter tab caps this download only, immediately.
    dlg.limit_spin.setValue(64)
    dlg.limit_on.setChecked(True)
    wait_until(app, lambda: task.speed_limit == 64 * 1024, 5, "per-download limit")
    dlg.limit_on.setChecked(False)
    wait_until(app, lambda: task.speed_limit == 0, 5, "limit removed")

    # Pause from the window; it stays open and offers Resume.
    dlg.pause_btn.click()
    wait_until(app, lambda: task.status == Status.PAUSED, 10, "pause")
    window._tick()
    assert dlg.isVisible() and dlg.pause_btn.text() == "Resume" and dlg.status.text() == "Paused"
    assert dlg.cancel_btn.text() == "Close"

    # Hiding the details keeps the window usable.
    dlg.details_btn.click()
    assert dlg.details.isHidden() and dlg.details_btn.text() == "Show details >>"

    server.delay = 0.0
    dlg.pause_btn.click()
    wait_until(app, lambda: task.status == Status.COMPLETED, 30, "completion")
    wait_until(app, lambda: not dlg.isVisible(), 5, "progress window closes on completion")
    assert task.id not in window._progress_dialogs


def test_progress_window_is_optional_and_opens_on_double_click(app, window, server):
    from dataclasses import replace

    window.manager.update_settings(replace(window.manager.settings, show_progress_dialog=False)).result(5)
    server.delay = 0.25
    task = window.manager.add(server.url("/file"), filename="quiet.bin").result(10)
    wait_until(app, lambda: task.status == Status.DOWNLOADING, 10, "start")
    pump(app, 0.3)
    assert not window._progress_dialogs
    wait_until(app, lambda: window.selected_tasks(), 5, "selection")
    window.activate_selected()
    assert window._progress_dialogs[task.id].isVisible()
    # Cancel stops the download and closes the window; the entry stays resumable.
    window._progress_dialogs[task.id].cancel_btn.click()
    wait_until(app, lambda: task.status == Status.PAUSED, 10, "cancel pauses")
    window._tick()
    assert not window._progress_dialogs


def test_refresh_address_and_properties(app, window, server, monkeypatch):
    server.delay = 0.25
    task = window.manager.add(server.url("/file"), filename="moved.bin").result(10)
    wait_until(app, lambda: task.downloaded > 0, 10, "some bytes")
    assert not can_refresh_address(task) or task.status == Status.QUEUED
    window.manager.pause_task(task.id)
    wait_until(app, lambda: task.status == Status.PAUSED, 10, "pause")
    kept = task.downloaded
    assert kept > 0 and can_refresh_address(task)

    # Properties: a new address and a description are saved on OK.
    dlg = PropertiesDialog(task, window.manager, window.theme)
    assert not dlg.address.isReadOnly()
    new_url = server.url("/file") + "?token=fresh"
    dlg.address.setText(new_url)
    dlg.description.setText("mirror 2")
    dlg.accept()
    wait_until(app, lambda: task.url == new_url and task.description == "mirror 2", 5, "properties saved")
    assert task.downloaded == kept, "refreshing the address keeps what is on disk"

    # A bad address is refused and nothing changes.
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Ok)
    bad = PropertiesDialog(task, window.manager, window.theme)
    bad.address.setText("not a link")
    bad.accept()
    assert bad.result() != QDialog.DialogCode.Accepted and task.url == new_url
    with pytest.raises(ValueError):
        window.manager.set_task_url(task.id, "gopher://example.com/x").result(5)

    server.delay = 0.0
    window.manager.start_task(task.id)
    wait_until(app, lambda: task.status == Status.COMPLETED, 30, "completes from the new address")
    assert task.final_path.stat().st_size == FILE_SIZE
    assert not can_refresh_address(task)
    done = PropertiesDialog(task, window.manager, window.theme)
    assert done.address.isReadOnly()
    done.close()


def test_redownload_starts_over(app, window, server, monkeypatch):
    task = window.manager.add(server.url("/norange"), filename="again.bin").result(10)
    wait_until(app, lambda: task.status == Status.COMPLETED, 30, "first run")
    first = task.final_path
    assert first.exists()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    window._select_task(task.id)
    window.redownload_selected()
    wait_until(app, lambda: task.status == Status.COMPLETED and task.final_path != first, 30, "second run")
    assert first.exists() and task.final_path.exists(), "the first copy is kept, the new one gets its own name"
    assert task.final_path.name == "again (1).bin"


def test_queue_controls_and_download_later(app, window, server):
    from dataclasses import replace

    mgr = window.manager
    mgr.update_settings(replace(mgr.settings, max_concurrent_downloads=1, show_progress_dialog=False)).result(5)
    server.delay = 0.25
    later = [mgr.add(server.url("/file"), filename=f"q{i}.bin", start=False).result(10) for i in range(3)]
    window._tick()
    assert window.act_start_queue.isEnabled() and not window.act_stop_all.isEnabled()
    window.act_start_queue.trigger()
    wait_until(app, lambda: later[0].status == Status.DOWNLOADING, 10, "queue starts with the first item")
    assert [t.status for t in later[1:]] == [Status.QUEUED, Status.QUEUED]
    window._tick()
    assert window.act_stop_queue.isEnabled()

    # Stop Queue: the running download keeps going, the waiting ones are parked.
    window.act_stop_queue.trigger()
    wait_until(app, lambda: all(t.status == Status.PAUSED for t in later[1:]), 5, "waiting items parked")
    assert later[0].status == Status.DOWNLOADING

    # Stop All stops the running one too.
    window.act_stop_all.trigger()
    wait_until(app, lambda: later[0].status == Status.PAUSED, 10, "stop all")


def test_speed_limiter_switch_reaches_running_downloads(app, window, server):
    from dataclasses import replace

    mgr = window.manager
    mgr.update_settings(replace(mgr.settings, show_progress_dialog=False, speed_limiter_kb=96)).result(5)
    server.delay = 0.25
    task = mgr.add(server.url("/file"), filename="capped.bin").result(10)
    wait_until(app, lambda: task.id in mgr._runners, 10, "runner")
    runner = mgr._runners[task.id]
    assert runner.effective_limit == 0 and not window.limiter_label.isVisible()

    window.act_limiter.setChecked(True)
    assert mgr.settings.speed_limit_bytes == 96 * 1024
    assert runner.effective_limit == 96 * 1024
    assert "96.0 KB/s" in window.limiter_label.text()

    window.act_limiter.setChecked(False)
    assert mgr.settings.speed_limit_bytes == 0 and runner.effective_limit == 0
    assert mgr.settings.speed_limiter_kb == 96, "the rate is remembered for the next time it is switched on"
    mgr.pause_task(task.id)
    wait_until(app, lambda: task.status == Status.PAUSED, 10, "pause")


def test_export_and_import_links(app, window, server, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from idm.gui.add_dialog import AddDownloadDialog

    mgr = window.manager
    for name in ("one.bin", "two.bin"):
        mgr.add(server.url("/norange") + f"?n={name}", filename=name, start=False).result(10)
    wait_until(app, lambda: window.model.rowCount() == 2, 10, "rows")
    out = tmp_path / "links.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    window.table.clearSelection()
    window.export_links()
    lines = out.read_text("utf-8").split()
    assert lines == [server.url("/norange") + "?n=one.bin", server.url("/norange") + "?n=two.bin"]

    seen: list[list[str]] = []

    def fake_exec(dlg: AddDownloadDialog) -> int:
        seen.append(dlg.batch_urls())
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(AddDownloadDialog, "exec", fake_exec)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(out), ""))
    window.import_links()
    assert seen == [lines]


def test_add_dialog_has_idm_buttons_and_description(app, window, server):
    from idm.gui.add_dialog import AddDownloadDialog

    dlg = AddDownloadDialog(window.manager, window.theme, server.url("/norange"))
    wait_until(app, lambda: dlg.start_btn.isEnabled(), 10, "probe")
    assert dlg.windowTitle() == "Download file info"
    assert dlg.later_btn.text() == "Download later" and dlg.start_btn.text() == "Start download"
    dlg.desc_edit.setText("weekly backup")
    dlg.name_edit.setText("noted.bin")
    dlg._download_later()
    task = dlg.submit()[0].result(10)
    assert task.status == Status.PAUSED, "'Download later' queues without starting"
    wait_until(app, lambda: task.description == "weekly backup", 5, "description stored")
    window._tick()
    from PySide6.QtCore import Qt

    from idm.gui.models import COL_DESC

    row = window.model.row_of(task.id)
    assert window.model.index(row, COL_DESC).data(Qt.ItemDataRole.DisplayRole) == "weekly backup"
