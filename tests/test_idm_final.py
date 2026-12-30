"""Synchronisation queues, single files out of a zip, background start, SOCKS and per-protocol
proxies, sounds per event, category picker, grabber projects, dial-up / VPN."""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import os
import select
import socket
import struct
import threading
import time
import zipfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from idm.engine import DownloadManager, Settings, Status
from idm.engine.zipview import ZipEntry, ZipPreviewError
from idm.gui import dialup
from idm.gui.add_dialog import AddDownloadDialog
from idm.gui.main_window import MainWindow, play_sound
from idm.gui.models import TaskFilter
from idm.gui.queues_dialog import QueuesDialog
from idm.gui.settings_dialog import SettingsDialog
from idm.gui.theme import apply_theme

from .test_engine import FILE_SIZE, LocalServer
from .test_gui import pump, wait_until


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _settings(tmp_path: Path, **kw) -> Settings:
    base = dict(
        download_dir=str(tmp_path / "dl"),
        connections_per_download=3,
        use_categories=False,
        first_run_done=True,
        check_updates=False,
        show_complete_dialog=False,
        show_progress_dialog=False,
        auto_retry_count=0,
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
    mgr = DownloadManager(_settings(tmp_path, use_categories=True), state_path=tmp_path / "state.json")
    mgr.start()
    win = MainWindow(mgr, apply_theme(app))
    win.show()
    yield win
    win._timer.stop()
    mgr.on_event = None
    mgr.stop()
    win.close()


@pytest.fixture
def server():
    s = LocalServer().start()
    yield s
    s.stop()


def _wait(cond, timeout: float = 20.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class BlobServer:
    """One file whose content can change, with ETag and byte ranges (also open-ended ones)."""

    def __init__(self, blob: bytes) -> None:
        outer = self
        self.blob = blob
        self.delay = 0.0
        self.requests: list[str] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                blob = outer.blob
                rng = self.headers.get("Range")
                outer.requests.append(rng or "")
                if rng:
                    a, _, b = rng.removeprefix("bytes=").partition("-")
                    start, end = int(a), min(int(b) if b else len(blob) - 1, len(blob) - 1)
                    part = blob[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(blob)}")
                else:
                    part = blob
                    self.send_response(200)
                self.send_header("Content-Length", str(len(part)))
                self.send_header("ETag", '"' + hashlib.md5(blob).hexdigest() + '"')  # noqa: S324
                self.end_headers()
                try:
                    for i in range(0, len(part), 64 * 1024):
                        self.wfile.write(part[i : i + 64 * 1024])
                        if outer.delay:
                            time.sleep(outer.delay)
                except OSError:
                    pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, name: str = "data.bin") -> str:
        return f"http://127.0.0.1:{self.port}/{name}"

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


# ---------------------------------------------------------- synchronisation
def test_sync_queue_fetches_changed_files_again(tmp_path):
    old, new = os.urandom(300_000), os.urandom(420_000)
    blob = BlobServer(old)
    fake = [datetime(2026, 11, 2, 12, 0).timestamp()]
    settings = _settings(tmp_path, queues=[{"name": "Mirror", "sync_hours": 2}])
    m = DownloadManager(settings, state_path=tmp_path / "s.json")
    m.clock = lambda: fake[0]
    m.sync_poll = 0.1
    events: list[tuple[str, str, str]] = []
    m.on_event = lambda name, task: events.append((name, task.filename, task.note))
    m.start()
    try:
        task = m.add(blob.url("list.dat"), filename="list.dat").result(10)
        m.set_task_queue([task.id], "Mirror").result(5)
        assert m.wait(task.id, 30).status == Status.COMPLETED
        path = task.final_path
        assert path.read_bytes() == old

        assert m.sync_queue("Mirror").result(20) == 0, "nothing changed: nothing is fetched"
        assert ("synced", "Mirror", "0") in events and path.read_bytes() == old

        blob.blob = new
        assert m.sync_queue("Mirror").result(20) == 1
        assert _wait(lambda: task.status == Status.COMPLETED and path.exists() and path.read_bytes() == new, 30)
        assert task.final_path == path and task.size == len(new), "the new copy takes the old one's place and name"
        assert not (path.parent / "list (1).dat").exists()

        # And by itself, once the interval has passed.
        blob.blob = old
        time.sleep(0.4)
        assert path.read_bytes() == new, "not before its time"
        fake[0] += 2 * 3600 + 5
        assert _wait(lambda: path.exists() and path.read_bytes() == old and task.status == Status.COMPLETED, 30)

        # Files of other queues are left alone.
        other = m.add(blob.url("other.dat"), filename="other.dat").result(10)
        assert m.wait(other.id, 30).status == Status.COMPLETED
        blob.blob = new
        assert m.sync_queue("Mirror").result(20) == 1
        assert _wait(lambda: task.status == Status.COMPLETED and path.read_bytes() == new, 30)
        assert other.final_path.read_bytes() == old
    finally:
        m.stop()
        blob.stop()


def test_sync_queue_in_scheduler_dialog_and_tree(app, tmp_path):
    settings = _settings(tmp_path, queues=[{"name": "Mirror"}])
    dlg = QueuesDialog(settings, select="Mirror")
    dlg.show()
    assert not dlg.sync_hours.isHidden() and dlg.sync_hours.value() == 0
    dlg.sync_hours.setValue(6)
    dlg.list.setCurrentRow(0)
    assert dlg.sync_hours.isHidden(), "the main queue has no synchronisation"
    out = dlg.result_settings()
    dlg.close()
    assert out.queue_spec("Mirror").sync_hours == 6 and out.queue_spec("").sync_hours == 0

    from idm.engine import DownloadTask

    done = DownloadTask(url="https://e/a.bin", filename="a.bin", dest_dir="d", status=Status.COMPLETED, queue="Mirror")
    assert TaskFilter(TaskFilter.QUEUES, queue="Mirror").accepts(done, out), "a sync queue shows its finished files"
    assert not TaskFilter(TaskFilter.QUEUES, queue="Mirror").accepts(done, settings), "an ordinary queue does not"
    assert not TaskFilter(TaskFilter.QUEUES, queue=TaskFilter.ANY_QUEUE).accepts(done, out)


def test_sync_now_from_the_window(app, window, monkeypatch):
    mgr = window.manager
    asked: list[str] = []
    monkeypatch.setattr(mgr, "sync_queue", lambda name: asked.append(name))
    window.sync_now()
    assert asked == [] and "No synchronisation queue" in window.statusBar().currentMessage()
    mgr.update_settings(replace(mgr.settings, queues=[{"name": "Mirror", "sync_hours": 3}, {"name": "Plain"}])).result(
        5
    )
    window._rebuild_sidebar()
    window.sync_now()
    assert asked == ["Mirror"], "without a queue chosen: every synchronisation queue"
    from idm.engine import DownloadTask

    window._on_engine_event("synced", DownloadTask(url="", filename="Mirror", dest_dir="", note="2"))
    assert "Mirror: 2 file(s) had changed" in window.statusBar().currentMessage()


# ------------------------------------------------- single files out of a zip
def _zip_blob() -> tuple[bytes, dict[str, bytes]]:
    files = {
        "readme.txt": b"hello world\n" * 500,
        "docs/manual.pdf": b"%PDF-1.7 " + os.urandom(40_000),
        "raw/stored.bin": os.urandom(25_000),
        "big/filler.dat": os.urandom(600_000),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            kind = zipfile.ZIP_STORED if name.startswith("raw/") else zipfile.ZIP_DEFLATED
            zf.writestr(zipfile.ZipInfo(name), data, compress_type=kind)
    return buf.getvalue(), files


def test_single_files_are_fetched_out_of_a_zip(manager, tmp_path):
    blob, files = _zip_blob()
    server = BlobServer(blob)
    try:
        entries = {e.name: e for e in manager.zip_contents(server.url("pack.zip"), len(blob)).result(20)}
        assert entries["raw/stored.bin"].method == 0 and entries["readme.txt"].method == 8
        assert entries["docs/manual.pdf"].offset > 0 and entries["readme.txt"].crc != 0
        server.requests.clear()
        wanted = [entries["readme.txt"], entries["docs/manual.pdf"], entries["raw/stored.bin"]]
        target = tmp_path / "picked"
        written = manager.download_zip_entries(server.url("pack.zip"), wanted, str(target)).result(30)
        assert sorted(Path(p).relative_to(target).as_posix() for p in written) == sorted(e.name for e in wanted)
        for entry in wanted:
            assert (target / entry.name).read_bytes() == files[entry.name]
        assert not (target / "big").exists(), "the big file nobody asked for was never transferred"
        assert len(server.requests) == 3 and all(r.startswith("bytes=") for r in server.requests)
        assert not list(target.rglob("*.part"))

        tampered = replace(entries["readme.txt"], crc=entries["readme.txt"].crc ^ 0xFFFF)
        with pytest.raises(ZipPreviewError, match="checksum"):
            manager.download_zip_entries(server.url("pack.zip"), [tampered], str(tmp_path / "bad")).result(30)
        assert not (tmp_path / "bad" / "readme.txt").exists(), "a file that fails its check is not left behind"
        escaping = replace(entries["readme.txt"], name="../outside.txt")
        with pytest.raises(ZipPreviewError, match="outside"):
            manager.download_zip_entries(server.url("pack.zip"), [escaping], str(tmp_path / "bad")).result(30)
        with pytest.raises(ZipPreviewError, match="password"):
            locked = ZipEntry("s.txt", 1, 1, encrypted=True)
            manager.download_zip_entries(server.url("pack.zip"), [locked], str(tmp_path / "bad")).result(30)
    finally:
        server.stop()


def test_zip_dialog_downloads_only_the_ticked_files(app, manager, tmp_path):
    from idm.gui.zip_dialog import ZipPreviewDialog

    blob, files = _zip_blob()
    server = BlobServer(blob)
    try:
        dlg = ZipPreviewDialog(manager, server.url("pack.zip"), len(blob), "pack.zip")
        wait_until(app, lambda: dlg.tree.topLevelItemCount() == 4, 20, "listed")
        assert not dlg.fetch_btn.isEnabled()
        dlg.tree.topLevelItem(1).setCheckState(0, Qt.CheckState.Checked)
        assert dlg.fetch_btn.isEnabled() and dlg.fetch_btn.text() == "Download 1 ticked file only"
        assert dlg.target_dir() == tmp_path / "dl" / "pack"
        dlg.fetch_ticked()
        wait_until(app, lambda: bool(dlg.saved), 30, "saved")
        assert (tmp_path / "dl" / "pack" / "docs" / "manual.pdf").read_bytes() == files["docs/manual.pdf"]
        assert "1 file(s) saved to" in dlg.status.text()
        dlg.close()
    finally:
        server.stop()


# ------------------------------------------------------- background start
def test_prefetch_is_invisible_until_adopted(server, tmp_path):
    events: list[tuple[str, str]] = []
    m = DownloadManager(_settings(tmp_path), state_path=tmp_path / "s.json")
    m.on_event = lambda name, task: events.append((name, task.filename))
    m.start()
    try:
        server.delay = 0.2
        pr = m.probe(server.url("/file")).result(10)
        early = m.prefetch(server.url("/file"), pr).result(10)
        assert early.pending and m.snapshot() == [] and m.find_duplicate(server.url("/file")) is None
        assert _wait(lambda: early.downloaded > 0, 15), "it downloads behind the dialog"
        m._save()
        assert json.loads((tmp_path / "s.json").read_text("utf-8"))["tasks"] == [], "and is not written to the list"
        assert events == []
        assert Path(early.dest_dir) == DownloadManager.prefetch_dir()

        had = early.downloaded
        server.delay = 0.0
        task = m.adopt_prefetch(
            early.id, dest_dir=str(tmp_path / "chosen"), filename="picked.bin", connections=2
        ).result(20)
        assert task is early and not task.pending and m.snapshot() == [task]
        assert (task.filename, Path(task.dest_dir), task.connections) == ("picked.bin", tmp_path / "chosen", 2)
        assert ("added", "picked.bin") in events
        assert m.wait(task.id, 60).status == Status.COMPLETED
        assert (tmp_path / "chosen" / "picked.bin").stat().st_size == FILE_SIZE
        assert task.downloaded >= had and not list(DownloadManager.prefetch_dir().glob("*"))
        with pytest.raises(KeyError):
            m.adopt_prefetch(task.id).result(10)
    finally:
        m.stop()


def test_prefetch_finished_before_the_answer_and_discarded(server, tmp_path):
    events: list[str] = []
    m = DownloadManager(_settings(tmp_path), state_path=tmp_path / "s.json")
    m.on_event = lambda name, task: events.append(name)
    m.start()
    try:
        pr = m.probe(server.url("/file")).result(10)
        early = m.prefetch(server.url("/file"), pr).result(10)
        assert _wait(lambda: early.status == Status.COMPLETED, 30)
        assert events == [], "even its completion stays quiet"
        (tmp_path / "dl").mkdir(exist_ok=True)
        (tmp_path / "dl" / "payload.bin").write_bytes(b"already here")
        later = m.adopt_prefetch(early.id, start=False).result(20)
        assert later.status == Status.COMPLETED and later.filename == "payload (1).bin", "never on top of another file"
        assert (tmp_path / "dl" / "payload (1).bin").stat().st_size == FILE_SIZE
        assert events[:2] == ["added", "completed"]

        server.delay = 0.2
        dropped = m.prefetch(server.url("/file"), pr).result(10)
        assert _wait(lambda: dropped.downloaded > 0, 15)
        part = dropped.part_path
        m.discard_prefetch(dropped.id).result(20)
        assert dropped.id not in m.tasks and not part.exists() and len(m.snapshot()) == 1
        assert "removed" not in events
    finally:
        m.stop()


def test_add_dialog_starts_in_the_background(app, window, server):
    mgr = window.manager
    server.delay = 0.2
    dlg = AddDownloadDialog(mgr, window.theme, server.url("/file"), window)
    wait_until(app, lambda: dlg.start_btn.isEnabled() and dlg._prefetch is not None, 10, "probe and background start")
    early = dlg._prefetch.result(10)
    wait_until(app, lambda: early.downloaded > 0, 15, "bytes behind the dialog")
    assert window.model.rowCount() == 0, "nothing shows in the list yet"
    dlg.name_edit.setText("named.bin")
    server.delay = 0.0
    dlg.accept()
    task = dlg.submit()[0].result(20)
    assert task is early and task.filename == "named.bin"
    wait_until(app, lambda: window.model.rowCount() == 1, 10, "now it is listed")
    wait_until(app, lambda: task.status == Status.COMPLETED, 30, "completion")
    assert task.final_path.stat().st_size == FILE_SIZE

    # Cancel throws the early part away.
    server.delay = 0.2
    second = AddDownloadDialog(mgr, window.theme, server.url("/file") + "?again=1", window)
    wait_until(app, lambda: second._prefetch is not None, 10, "second background start")
    dropped = second._prefetch.result(10)
    second.reject()
    wait_until(app, lambda: dropped.id not in mgr.tasks, 15, "discarded")
    assert len(mgr.snapshot()) == 1 and not dropped.part_path.exists()

    # A link that is already in the list is not fetched twice behind the user's back.
    dup = AddDownloadDialog(mgr, window.theme, server.url("/file"), window)
    wait_until(app, lambda: dup.duplicate_of is not None, 10, "duplicate noticed")
    assert dup._prefetch is None
    dup.reject()

    mgr.update_settings(replace(mgr.settings, prefetch_while_asking=False)).result(5)
    off = AddDownloadDialog(mgr, window.theme, server.url("/file") + "?off=1", window)
    wait_until(app, lambda: off.start_btn.isEnabled(), 10, "probe")
    pump(app, 0.2)
    assert off._prefetch is None
    off.reject()


# --------------------------------------------------------------------- proxies
def test_proxy_choice_per_address():
    s = Settings(proxy="http://proxy:8080", proxy_https="http://secure:8443")
    assert s.proxy_for("http://example.com/a") == "http://proxy:8080"
    assert s.proxy_for("https://example.com/a") == "http://secure:8443"
    assert Settings(proxy="http://proxy:8080").proxy_for("https://example.com/a") == "http://proxy:8080"
    assert Settings().proxy_for("https://example.com/a") is None
    socks = Settings(proxy="socks5://user:pw@127.0.0.1:1080", proxy_https="http://secure:8443")
    assert socks.is_socks_proxy() and socks.proxy_for("https://example.com/a") is None
    assert socks.proxy_for("http://example.com/a") is None, "SOCKS is part of the connection pool, not of a request"
    assert not Settings(proxy="http://proxy:8080").is_socks_proxy()


class Socks5:
    """A minimal SOCKS5 proxy (no authentication, CONNECT only) that counts what it relays."""

    def __init__(self) -> None:
        self.targets: list[tuple[str, int]] = []
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        self._alive = True
        threading.Thread(target=self._accept, daemon=True).start()

    def stop(self) -> None:
        self._alive = False
        self._sock.close()

    def _accept(self) -> None:
        while self._alive:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    @staticmethod
    def _read(conn: socket.socket, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = conn.recv(n - len(data))
            if not chunk:
                raise OSError("closed")
            data += chunk
        return data

    def _serve(self, conn: socket.socket) -> None:
        remote = None
        try:
            _ver, n = self._read(conn, 2)
            self._read(conn, n)
            conn.sendall(b"\x05\x00")
            _ver, _cmd, _rsv, kind = self._read(conn, 4)
            if kind == 1:
                host = socket.inet_ntoa(self._read(conn, 4))
            else:
                host = self._read(conn, self._read(conn, 1)[0]).decode()
            port = struct.unpack(">H", self._read(conn, 2))[0]
            self.targets.append((host, port))
            remote = socket.create_connection((host, port), timeout=10)
            conn.sendall(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack(">H", 0))
            while True:
                ready, _, _ = select.select([conn, remote], [], [], 30)
                if not ready:
                    return
                for s in ready:
                    data = s.recv(65536)
                    if not data:
                        return
                    (remote if s is conn else conn).sendall(data)
        except OSError:
            pass
        finally:
            conn.close()
            if remote is not None:
                remote.close()


def test_downloads_go_through_a_socks_proxy(server, tmp_path):
    proxy = Socks5()
    settings = _settings(tmp_path, proxy=f"socks5://127.0.0.1:{proxy.port}")
    m = DownloadManager(settings, state_path=tmp_path / "s.json")
    m.start()
    try:
        assert type(m._session.connector).__name__ == "ProxyConnector"
        task = m.add(server.url("/file"), filename="via-socks.bin").result(15)
        assert m.wait(task.id, 60).status == Status.COMPLETED, task.error
        assert (tmp_path / "dl" / "via-socks.bin").stat().st_size == FILE_SIZE
        assert proxy.targets and all(port == server.port for _host, port in proxy.targets), (
            "every connection was relayed"
        )

        # Changing the proxy in Settings rebuilds the connection pool.
        seen = len(proxy.targets)
        m.update_settings(replace(m.settings, proxy="")).result(10)
        assert type(m._session.connector).__name__ == "TCPConnector"
        direct = m.add(server.url("/norange"), filename="direct.bin").result(15)
        assert m.wait(direct.id, 60).status == Status.COMPLETED
        assert len(proxy.targets) == seen
    finally:
        m.stop()
        proxy.stop()


# ---------------------------------------------------------------------- sounds
def test_sound_settings_and_playback(monkeypatch):
    assert Settings().sound_for("complete") == "" and Settings().sound_for("error") == ""
    assert Settings(sound_on_complete=True).sound_for("complete") == "default", "the old single switch still counts"
    assert Settings(sound_on_complete=True, sounds={"complete": ""}).sound_for("complete") == ""
    custom = Settings(sounds={"complete": "C:\\ding.wav", "all_done": "default"})
    assert custom.sound_for("complete") == "C:\\ding.wav" and custom.sound_for("all_done") == "default"

    import winsound

    played: list[tuple] = []
    monkeypatch.setattr(winsound, "MessageBeep", lambda kind: played.append(("beep", kind)))
    monkeypatch.setattr(winsound, "PlaySound", lambda path, flags: played.append(("wav", path)))
    play_sound("", "complete")
    play_sound("default", "complete")
    play_sound("default", "error")
    play_sound("default", "all_done")
    play_sound("C:\\ding.wav", "complete")
    assert played == [
        ("beep", winsound.MB_ICONASTERISK),
        ("beep", winsound.MB_ICONHAND),
        ("beep", winsound.MB_ICONEXCLAMATION),
        ("wav", "C:\\ding.wav"),
    ]


def test_sounds_page_and_events_in_the_window(app, window, server, monkeypatch):
    dlg = SettingsDialog(window.manager.settings, manager=window.manager)
    assert all(not box.isChecked() and not path.isEnabled() for box, path in dlg.sound_rows.values())
    dlg.sound_rows["complete"][0].setChecked(True)
    dlg.sound_rows["error"][0].setChecked(True)
    dlg.sound_rows["error"][1].setText("C:\\oops.wav")
    out = dlg.result_settings()
    assert out.sounds == {"complete": "default", "error": "C:\\oops.wav", "all_done": ""}

    heard: list[tuple[str, str]] = []
    monkeypatch.setattr("idm.gui.main_window.play_sound", lambda value, event="complete": heard.append((value, event)))
    mgr = window.manager
    mgr.update_settings(replace(out, sounds={**out.sounds, "all_done": "default"})).result(5)
    task = mgr.add(server.url("/norange"), filename="ding.bin").result(10)
    wait_until(app, lambda: task.status == Status.COMPLETED, 30, "completion")
    wait_until(app, lambda: ("default", "complete") in heard, 5, "complete sound")
    window._tick()
    wait_until(app, lambda: ("default", "all_done") in heard, 5, "all-done sound")
    bad = mgr.add(server.url("/norange"), filename="bad.bin", checksum="0" * 64).result(10)
    wait_until(app, lambda: bad.status == Status.ERROR, 30, "failure")
    wait_until(app, lambda: ("C:\\oops.wav", "error") in heard, 5, "error sound")


# ------------------------------------------------------------ category picker
def test_category_can_be_chosen_and_created_in_the_add_dialog(app, window, server, tmp_path):
    mgr = window.manager
    mgr.update_settings(replace(mgr.settings, prefetch_while_asking=False)).result(5)
    dlg = AddDownloadDialog(mgr, window.theme, server.url("/norange"), window)
    wait_until(app, lambda: dlg.start_btn.isEnabled(), 10, "probe")
    names = [dlg.category_box.itemText(i) for i in range(dlg.category_box.count())]
    assert names[0] == "Automatic (by file type)" and "Video" in names and "Compressed" in names

    dlg.category_box.setCurrentIndex(dlg.category_box.findData("Video"))
    dlg._category_chosen(dlg.category_box.currentIndex())
    assert Path(dlg.folder_edit.text()) == tmp_path / "dl" / "Video" and not dlg.use_category.isChecked()
    dlg._category_chosen(0)
    assert Path(dlg.folder_edit.text()) == tmp_path / "dl" and dlg.use_category.isChecked()

    dlg.name_edit.setText("level.sav")
    assert dlg.add_category("Game saves", "sav, .DAT zip")
    assert mgr.settings.categories["Game saves"] == ["sav", "dat", "zip"]
    assert "zip" not in mgr.settings.categories["Compressed"], "an extension belongs to one category"
    assert dlg.category_box.currentData() == "Game saves"
    assert Path(dlg.folder_edit.text()) == tmp_path / "dl" / "Game saves"
    assert not dlg.add_category("  ", "x")
    dlg._download_later()
    task = dlg.submit()[0].result(10)
    assert Path(task.dest_dir) == tmp_path / "dl" / "Game saves" and task.filename == "level.sav"
    assert mgr.settings.category_for("other.sav") == "Game saves"


# ------------------------------------------------------------ grabber projects
def test_grabber_projects_are_saved_and_loaded(app, manager, monkeypatch):
    from idm.gui.grabber_dialog import PAGES, SiteGrabberDialog

    dlg = SiteGrabberDialog(manager, apply_theme(app))
    assert dlg.projects.count() == 1 and not dlg.delete_project_btn.isEnabled()
    assert not dlg.save_project("Wallpapers"), "a project needs a page"
    dlg.url_edit.setText("https://example.com/wallpapers")
    dlg.deep.setChecked(True)
    dlg.kind.setCurrentIndex(dlg.kind.findData("Images"))
    dlg.needle.setText("4k")
    assert dlg.save_project("Wallpapers")
    assert manager.settings.grabber_projects == [
        {"name": "Wallpapers", "url": "https://example.com/wallpapers", "deep": True, "kind": "Images", "filter": "4k"}
    ]
    dlg.kind.setCurrentIndex(dlg.kind.findData(PAGES))
    assert dlg.save_project("wallpapers") and len(manager.settings.grabber_projects) == 1, "same name: replaced"
    assert dlg.projects.currentText() == "wallpapers" and dlg.delete_project_btn.isEnabled()

    fetched: list[tuple[str, bool]] = []
    other = SiteGrabberDialog(manager, apply_theme(app))
    monkeypatch.setattr(other, "fetch", lambda: fetched.append((other.url_edit.text(), other.deep.isChecked())))
    assert other.projects.count() == 2
    other.projects.setCurrentIndex(1)
    other._load_project(1)
    assert fetched == [("https://example.com/wallpapers", True)]
    assert other.kind.currentData() == PAGES and other.needle.text() == "4k"
    other.delete_project()
    assert manager.settings.grabber_projects == [] and other.projects.count() == 1


# --------------------------------------------------------------- dial-up / VPN
def test_dialup_parsing_and_commands(monkeypatch):
    book = "[Work VPN]\nEncoding=1\nPBVersion=8\n\n[Mobile broadband]\nType=1\n"
    assert dialup.parse_phonebook(book) == ["Work VPN", "Mobile broadband"]
    assert dialup.parse_connected("Connected to\nWork VPN\nCommand completed successfully.\n") == ["Work VPN"]
    assert dialup.parse_connected("No connections\nCommand completed successfully.\n") == []
    assert dialup.parse_connected("Verbunden mit\nWork VPN\nHome\nDer Befehl wurde erfolgreich ausgeführt.\n") == [
        "Work VPN",
        "Home",
    ]
    assert dialup.parse_connected("") == []

    calls: list[tuple] = []
    state = {"open": []}

    def fake(*args, timeout=60.0):
        calls.append(args)
        if not args:
            names = "\n".join(state["open"])
            return 0, f"Connected to\n{names}\nCommand completed successfully." if names else "No connections\nDone."
        if len(args) == 2 and args[1] == "/disconnect":
            state["open"] = [n for n in state["open"] if n != args[0]]
            return 0, "Command completed successfully."
        if args[0] == "Broken":
            return 623, "Remote Access error 623 - The system could not find the phone book entry for this connection."
        state["open"].append(args[0])
        return 0, "Successfully connected."

    monkeypatch.setattr(dialup, "_rasdial", fake)
    assert dialup.connect("Work VPN") == (True, "") and state["open"] == ["Work VPN"]
    calls.clear()
    assert dialup.connect("Work VPN") == (True, "") and calls == [()], "already open: it is not dialled again"
    ok, message = dialup.connect("Broken")
    assert not ok and "623" in message
    assert dialup.connect("") == (False, "no connection chosen")
    assert dialup.disconnect("Work VPN") and state["open"] == [] and not dialup.disconnect("")


def test_dialup_settings_and_window_hooks(app, window, monkeypatch):
    monkeypatch.setattr(dialup, "list_entries", lambda: ["Work VPN"])
    dlg = SettingsDialog(window.manager.settings, manager=window.manager)
    assert [dlg.dialup.itemText(i) for i in range(dlg.dialup.count())] == ["None", "Work VPN"]
    dlg.dialup.setCurrentIndex(1)
    dlg.dialup_hangup.setChecked(True)
    dlg.proxy.setText("socks5://127.0.0.1:1080")
    dlg.proxy_https.setText("http://secure:8443")
    dlg.prefetch.setChecked(False)
    out = dlg.result_settings()
    assert (out.dialup_entry, out.dialup_hangup, out.prefetch_while_asking) == ("Work VPN", True, False)
    assert (out.proxy, out.proxy_https) == ("socks5://127.0.0.1:1080", "http://secure:8443")

    dialled: list[str] = []
    hung: list[str] = []
    monkeypatch.setattr(dialup, "connect", lambda name: (dialled.append(name), (False, "no answer"))[1])
    monkeypatch.setattr(dialup, "disconnect", lambda name: hung.append(name) or True)
    mgr = window.manager
    window._dial_up()
    pump(app, 0.3)
    assert dialled == [], "nothing is dialled unless a connection was chosen"
    mgr.update_settings(replace(mgr.settings, dialup_entry="Work VPN", dialup_hangup=True)).result(5)
    window._dial_up()
    window._dial_up()
    wait_until(app, lambda: dialled == ["Work VPN"], 5, "dialled once, not once per download")
    wait_until(
        app,
        lambda: "Could not open the connection 'Work VPN': no answer" in window.statusBar().currentMessage(),
        5,
        "failure shown",
    )
    window._hang_up()
    wait_until(app, lambda: hung == ["Work VPN"], 5, "disconnected when everything is done")
