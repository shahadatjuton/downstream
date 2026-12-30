"""Responsiveness and polish: the list only announces what changed, the selection survives list
changes, speed text is steady, removal can be undone, and a move does not block the window."""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QApplication

from idm.engine import DownloadManager, DownloadTask, Settings, Status
from idm.engine.download import Segment
from idm.gui.main_window import MainWindow
from idm.gui.models import COL_ETA, COL_PROGRESS, COL_SPEED, TaskTableModel
from idm.gui.theme import apply_theme
from idm.gui.winchrome import TaskbarProgress, follow_theme, set_title_bar_dark

from .test_engine import LocalServer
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
        use_categories=False,
        first_run_done=True,
        check_updates=False,
        show_complete_dialog=False,
        show_progress_dialog=False,
    )
    base.update(kw)
    return Settings(**base)


def _task(name: str, status: Status = Status.PAUSED, size: int = 1000, done: int = 0, **kw) -> DownloadTask:
    t = DownloadTask(url=f"https://e.com/{name}", filename=name, dest_dir="d", size=size, status=status)
    t.segments = [Segment(0, size - 1, done)]
    for k, v in kw.items():
        setattr(t, k, v)
    return t


@pytest.fixture
def idle_manager(tmp_path: Path):
    """A manager that is never started: tasks are placed by hand and nothing moves by itself."""
    return DownloadManager(_settings(tmp_path), state_path=tmp_path / "state.json")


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


class _Spy:
    def __init__(self, model: TaskTableModel) -> None:
        self.changed: list[tuple[int, int, int, int]] = []
        self.resets = self.inserted = self.removed = self.layouts = 0
        model.dataChanged.connect(
            lambda a, b, _roles=None: self.changed.append((a.row(), b.row(), a.column(), b.column()))
        )
        model.modelReset.connect(lambda: setattr(self, "resets", self.resets + 1))
        model.rowsInserted.connect(lambda *_: setattr(self, "inserted", self.inserted + 1))
        model.rowsRemoved.connect(lambda *_: setattr(self, "removed", self.removed + 1))
        model.layoutChanged.connect(lambda *_: setattr(self, "layouts", self.layouts + 1))

    def clear(self) -> None:
        self.changed.clear()
        self.resets = self.inserted = self.removed = self.layouts = 0


# ------------------------------------------------------------------ the model
def test_refresh_announces_only_rows_that_changed(app, idle_manager):
    mgr = idle_manager
    tasks = [_task(f"f{i}.bin") for i in range(6)]
    for t in tasks:
        mgr.tasks[t.id] = t
    model = TaskTableModel(mgr, apply_theme(app))
    model.refresh()
    spy = _Spy(model)

    model.refresh()
    assert spy.changed == [] and spy.resets == 0, "nothing changed: nothing is repainted"

    tasks[1].status = Status.COMPLETED
    tasks[2].error, tasks[2].status = "TimeoutError: ", Status.ERROR
    tasks[4].description = "note"
    model.refresh()
    assert [(a, b) for a, b, _c, _d in spy.changed] == [(1, 2), (4, 4)], "neighbouring rows are announced together"
    assert all(c == 0 and d == model.columnCount() - 1 for _a, _b, c, d in spy.changed)

    spy.clear()
    tasks[0].status = Status.DOWNLOADING
    tasks[0].speed = 1e6
    tasks[0].size = 50_000_000
    tasks[0].segments = [Segment(0, 49_999_999, 0)]
    model.refresh()
    spy.clear()
    tasks[0].segments[0].downloaded = 3  # a few bytes more: under a tenth of a percent, same text
    model.refresh()
    assert spy.changed == []
    model.refresh_progress()
    assert spy.changed == [(0, 0, COL_PROGRESS, COL_PROGRESS)], "only the bar of the running download is repainted"


def test_rows_are_inserted_removed_and_moved_without_a_reset(app, idle_manager):
    mgr = idle_manager
    tasks = [_task(f"f{i}.bin") for i in range(5)]
    for t in tasks:
        mgr.tasks[t.id] = t
    model = TaskTableModel(mgr, apply_theme(app))
    model.refresh()
    spy = _Spy(model)

    new = _task("new.bin")
    mgr.tasks[new.id] = new
    model.refresh()
    assert (spy.inserted, spy.removed, spy.resets) == (1, 0, 0) and model.task_at(5) is new

    spy.clear()
    del mgr.tasks[tasks[1].id], mgr.tasks[tasks[3].id]
    model.refresh()
    assert (spy.inserted, spy.removed, spy.resets) == (0, 2, 0)
    assert [model.task_at(r).filename for r in range(model.rowCount())] == ["f0.bin", "f2.bin", "f4.bin", "new.bin"]

    spy.clear()
    mgr.tasks = {t.id: t for t in (new, tasks[0], tasks[2], tasks[4])}  # queue order changed
    model.refresh()
    assert spy.resets == 0 and spy.layouts == 1
    assert [model.task_at(r).filename for r in range(model.rowCount())] == ["new.bin", "f0.bin", "f2.bin", "f4.bin"]


def test_speed_and_time_left_are_smoothed(app, idle_manager):
    mgr = idle_manager
    t = _task("big.bin", Status.DOWNLOADING, size=100_000_000, done=20_000_000, speed=1_000_000.0)
    mgr.tasks[t.id] = t
    model = TaskTableModel(mgr, apply_theme(app))
    model.refresh()
    assert model.smooth_speed(t) == 1_000_000.0, "the first sample is shown as it is"
    t.speed = 5_000_000.0  # one wild sample
    model.refresh()
    shown = model.smooth_speed(t)
    assert 1_000_000 < shown < 3_000_000, "one spike moves the number only part of the way"
    assert model.index(0, COL_SPEED).data(Qt.ItemDataRole.DisplayRole).endswith("/s")
    eta = model.smooth_eta(t)
    assert eta is not None and abs(eta - 80_000_000 / shown) < 1
    assert model.index(0, COL_ETA).data(Qt.ItemDataRole.DisplayRole) != ""
    for _ in range(40):
        model.refresh()
    assert abs(model.smooth_speed(t) - 5_000_000) < 50_000, "a lasting change is followed"
    t.status = Status.PAUSED
    model.refresh()
    assert model.smooth_speed(t) == 0.0 and model.smooth_eta(t) is None
    assert model.index(0, COL_SPEED).data(Qt.ItemDataRole.DisplayRole) == ""


def test_category_lookup_edge_cases():
    s = Settings()
    assert s.category_for("movie.MP4") == "Video" and s.category_for("a.tar.gz") == "Compressed"
    assert s.category_for("noextension") is None and s.category_for(".bashrc") is None
    assert s.category_for("ends.with.dot.") is None and s.category_for("") is None


# ------------------------------------------------------------------ the window
def test_selection_and_scroll_survive_list_changes(app, window):
    mgr = window.manager
    # no network needed: the entries are placed by hand
    tasks = [_task(f"file-{i:02}.bin") for i in range(40)]
    for t in tasks:
        mgr.tasks[t.id] = t
    window._tick()
    assert window.table.verticalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerPixel
    window._select_task(tasks[25].id)
    window.table.scrollTo(window.proxy.index(25, 0), QAbstractItemView.ScrollHint.PositionAtCenter)
    pump(app, 0.1)
    scroll = window.table.verticalScrollBar().value()
    assert scroll > 0 and [t.filename for t in window.selected_tasks()] == ["file-25.bin"]

    extra = _task("zz-new.bin")
    mgr.tasks[extra.id] = extra  # a download is added at the end
    del mgr.tasks[tasks[30].id]  # and another one, below the selection, goes away
    window._tick()
    pump(app, 0.1)
    assert [t.filename for t in window.selected_tasks()] == ["file-25.bin"], "the selection stays on its download"
    assert window.table.verticalScrollBar().value() == scroll, "the list does not jump"

    mgr.tasks = {t.id: t for t in reversed(list(mgr.tasks.values()))}  # order turned around
    window._tick()
    assert [t.filename for t in window.selected_tasks()] == ["file-25.bin"], "it follows the row when the order changes"


def test_remove_can_be_undone(app, window, server, monkeypatch):
    mgr = window.manager
    names = ["a.bin", "b.bin", "c.bin", "d.bin"]
    tasks = [mgr.add(server.url("/norange"), filename=n, start=False).result(10) for n in names]
    mgr.start_task(tasks[1].id)
    wait_until(app, lambda: tasks[1].status == Status.COMPLETED, 30, "b completes")
    wait_until(app, lambda: window.model.rowCount() == 4, 10, "rows")
    window.table.clearSelection()
    window.table.selectRow(window.proxy.row_of(tasks[1].id))
    window.table.selectionModel().select(
        window.proxy.index(window.proxy.row_of(tasks[2].id), 0),
        window.table.selectionModel().SelectionFlag.Select | window.table.selectionModel().SelectionFlag.Rows,
    )
    assert {t.filename for t in window.selected_tasks()} == {"b.bin", "c.bin"}
    finished_file = tasks[1].final_path
    window.remove_selected()
    wait_until(app, lambda: len(mgr.snapshot()) == 2, 10, "removed")
    assert not window.undo_label.isHidden() and "2 downloads" in window.undo_label.text()
    assert finished_file.exists(), "removing from the list never touches the file"
    wait_until(app, lambda: bool(window.selected_tasks()), 5, "the next row is selected, the keyboard keeps working")

    window.undo_remove()
    wait_until(app, lambda: len(mgr.snapshot()) == 4, 10, "restored")
    assert [t.filename for t in mgr.snapshot()] == names, "back in their old places"
    assert tasks[1].status == Status.COMPLETED and tasks[2].status == Status.PAUSED
    assert window.undo_label.isHidden() and window._undo is None
    window.undo_remove()  # nothing left to undo: harmless
    assert len(mgr.snapshot()) == 4

    # Deleting the files as well is final: no undo is offered.
    monkeypatch.setattr("idm.gui.main_window.QMessageBox.question", lambda *a, **k: 16384)  # Yes
    window.table.clearSelection()
    window.table.selectRow(window.proxy.row_of(tasks[1].id))
    window.remove_selected(True)
    wait_until(app, lambda: len(mgr.snapshot()) == 3, 10, "deleted")
    assert window.undo_label.isHidden() and not finished_file.exists()

    # The offer expires by itself.
    window.table.clearSelection()
    window.table.selectRow(window.proxy.row_of(tasks[0].id))
    window.remove_selected()
    wait_until(app, lambda: len(mgr.snapshot()) == 2, 10, "removed again")
    removed, places, _deadline = window._undo
    window._undo = (removed, places, time.monotonic() - 1)
    window._tick()
    assert window._undo is None and window.undo_label.isHidden()


def test_restore_keeps_what_can_be_kept(server, tmp_path):
    m = DownloadManager(_settings(tmp_path), state_path=tmp_path / "s.json")
    m.start()
    try:
        server.delay = 0.2
        task = m.add(server.url("/file"), filename="part.bin").result(10)
        deadline = time.time() + 15
        while task.downloaded == 0 and time.time() < deadline:
            time.sleep(0.05)
        m.pause_task(task.id)
        deadline = time.time() + 10
        while task.status != Status.PAUSED and time.time() < deadline:
            time.sleep(0.05)
        assert task.downloaded > 0
        m.remove_task(task.id).result(15)
        assert m.snapshot() == [] and not task.part_path.exists()
        assert m.restore_tasks([task], [0]).result(10) == 1
        assert m.snapshot() == [task] and task.status == Status.PAUSED
        assert task.segments == [], "its partial file is gone, so it honestly starts over"
        assert m.restore_tasks([task], [0]).result(10) == 0, "restoring twice adds nothing"
        server.delay = 0.0
        m.start_task(task.id)
        assert m.wait(task.id, 60).status == Status.COMPLETED
    finally:
        m.stop()


def test_window_shell_helpers_never_raise(app, window):
    bar = TaskbarProgress()
    bar.set(window, 0.5)
    bar.set(window, None)
    assert isinstance(bar.available, bool)
    set_title_bar_dark(window, True)
    follow_theme(app, False)
    window._update_taskbar(window.manager.snapshot())
    window._fast_tick()
    assert window._fast_timer.interval() < window._timer.interval(), "bars are repainted more often than the text"
    assert Settings().sound_on_complete is False
