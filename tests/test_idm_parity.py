"""More of IDM's own feature list: FTP downloads, download limits, zip preview, IDM export files,
links grabbed in the browser, dragging files out, capture rules, IDM-style command line."""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import zipfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog

from idm.__main__ import translate_idm_switches
from idm.engine import AuthRequiredError, DownloadManager, DownloadTask, Settings, Status
from idm.engine.ftp import decode_basic, parse_ftp_url, probe_ftp
from idm.engine.grabber import link_from
from idm.engine.zipview import ZipPreviewError, locate_directory, parse_central_directory
from idm.gui.main_window import MainWindow, make_app_icon
from idm.gui.models import TaskTableModel
from idm.gui.settings_dialog import SettingsDialog
from idm.gui.theme import apply_theme
from idm.gui.util import looks_like_ef2, looks_like_url, parse_ef2, to_ef2

from .test_engine import LocalServer
from .test_gui import wait_until

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = bytes((i * 31 + 7) % 251 for i in range(3 * 1024 * 1024 + 4321))
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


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


# ------------------------------------------------------------- a tiny FTP server
class FakeFtp:
    """Just enough FTP for a download manager: login, SIZE, REST, PASV, RETR, many clients at once."""

    def __init__(self, *, need_login: bool = False, can_rest: bool = True) -> None:
        self.need_login = need_login
        self.can_rest = can_rest
        self.delay = 0.0
        self.retr_offsets: list[int] = []
        self.logins: list[str] = []
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        self._alive = True
        threading.Thread(target=self._accept, daemon=True).start()

    def url(self, path: str = "/pub/data.bin", login: str = "") -> str:
        return f"ftp://{login + '@' if login else ''}127.0.0.1:{self.port}{path}"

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

    def _serve(self, conn: socket.socket) -> None:
        def say(line: str) -> None:
            conn.sendall((line + "\r\n").encode())

        user, authed, rest, passive = "", not self.need_login, 0, None
        try:
            say("220 fake ftp ready")
            reader = conn.makefile("rb")
            while True:
                raw = reader.readline()
                if not raw:
                    return
                cmd, _, arg = raw.decode("utf-8", "replace").strip().partition(" ")
                cmd = cmd.upper()
                if cmd == "USER":
                    user = arg
                    say("331 password please")
                elif cmd == "PASS":
                    ok = (user == "alice" and arg == "secret") or (not self.need_login)
                    authed = ok
                    self.logins.append(f"{user}:{'ok' if ok else 'refused'}")
                    say("230 logged in" if ok else "530 login incorrect")
                elif not authed:
                    say("530 please log in")
                elif cmd == "TYPE":
                    say("200 binary")
                elif cmd == "SIZE":
                    say(f"213 {len(PAYLOAD)}" if arg == "/pub/data.bin" else "550 no such file")
                elif cmd == "REST":
                    if self.can_rest:
                        rest = int(arg)
                        say("350 restarting")
                    else:
                        say("502 REST not implemented")
                elif cmd == "PASV":
                    passive = socket.socket()
                    passive.bind(("127.0.0.1", 0))
                    passive.listen(1)
                    p = passive.getsockname()[1]
                    say(f"227 Entering Passive Mode (127,0,0,1,{p >> 8},{p & 255})")
                elif cmd == "RETR":
                    if arg != "/pub/data.bin" or passive is None:
                        say("550 no such file")
                        continue
                    say("150 here it comes")
                    data, _ = passive.accept()
                    passive.close()
                    passive = None
                    self.retr_offsets.append(rest)
                    try:
                        for pos in range(rest, len(PAYLOAD), 32 * 1024):
                            data.sendall(PAYLOAD[pos : pos + 32 * 1024])
                            if self.delay:
                                time.sleep(self.delay)
                    except OSError:
                        pass  # the client had enough (segment end, pause)
                    finally:
                        data.close()
                    rest = 0
                    try:
                        say("226 done")
                    except OSError:
                        return
                elif cmd == "QUIT":
                    say("221 bye")
                    return
                else:
                    say("502 not implemented")
        except OSError:
            pass
        finally:
            conn.close()


@pytest.fixture
def ftp():
    server = FakeFtp()
    yield server
    server.stop()


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_ftp_address_parsing_and_logins():
    t = parse_ftp_url("ftp://bob:p%40ss@files.example.org:2121/pub/My%20File.zip")
    assert (t.host, t.port, t.user, t.password, t.path) == (
        "files.example.org",
        2121,
        "bob",
        "p@ss",
        "/pub/My File.zip",
    )
    assert parse_ftp_url("ftp://example.org/a.bin").port == 21
    assert decode_basic("Basic YWxpY2U6c2VjcmV0") == ("alice", "secret")
    assert decode_basic("Bearer x") is None and decode_basic(None) is None
    assert looks_like_url("ftp://example.org/a.bin") and looks_like_url("https://example.org/a.bin")
    assert not looks_like_url("gopher://example.org/a.bin")


def test_ftp_probe_and_download_with_several_connections(ftp, manager, tmp_path):
    pr = probe_ftp(ftp.url())
    assert (pr.size, pr.resumable, pr.filename) == (len(PAYLOAD), True, "data.bin")
    task = manager.add(ftp.url(), filename="from-ftp.bin").result(15)
    assert task.size == len(PAYLOAD) and task.resumable and task.connections == 3
    assert manager.wait(task.id, 60).status == Status.COMPLETED, task.error
    assert _sha(tmp_path / "dl" / "from-ftp.bin") == DIGEST
    assert len([o for o in ftp.retr_offsets if o > 0]) >= 2, "segments start in the middle of the file (REST)"


def test_ftp_pause_and_resume_continue_where_they_stopped(ftp, manager, tmp_path):
    ftp.delay = 0.03
    task = manager.add(ftp.url(), filename="resumed.bin", connections=1).result(15)
    assert _wait(lambda: task.downloaded > 200_000, 20)
    manager.pause_task(task.id)
    assert _wait(lambda: task.status == Status.PAUSED, 15)
    kept = task.downloaded
    assert 0 < kept < len(PAYLOAD)
    ftp.delay = 0.0
    ftp.retr_offsets.clear()
    manager.start_task(task.id)
    assert manager.wait(task.id, 60).status == Status.COMPLETED, task.error
    assert _sha(tmp_path / "dl" / "resumed.bin") == DIGEST
    assert ftp.retr_offsets and min(ftp.retr_offsets) >= kept - 64 * 1024, "it did not start from the beginning again"


def test_ftp_login(tmp_path):
    server = FakeFtp(need_login=True)
    m = DownloadManager(_settings(tmp_path), state_path=tmp_path / "s.json")
    m.start()
    try:
        with pytest.raises(AuthRequiredError):
            m.probe(server.url()).result(15)
        with pytest.raises(AuthRequiredError):
            m.probe(server.url(), username="alice", password="wrong").result(15)
        assert m.probe(server.url(), username="alice", password="secret").result(15).size == len(PAYLOAD)

        typed = m.add(server.url(), filename="typed.bin", username="alice", password="secret", remember_login=False)
        task = typed.result(15)
        assert m.wait(task.id, 60).status == Status.COMPLETED, task.error
        assert _sha(tmp_path / "dl" / "typed.bin") == DIGEST

        in_url = m.add(server.url(login="alice:secret"), filename="in-url.bin").result(15)
        assert m.wait(in_url.id, 60).status == Status.COMPLETED, in_url.error

        m.save_credential("127.0.0.1", "alice", "secret")  # Settings › Saved logins
        saved = m.add(server.url(), filename="saved.bin").result(15)
        assert m.wait(saved.id, 60).status == Status.COMPLETED, saved.error
        assert "alice:ok" in server.logins and "alice:refused" in server.logins
    finally:
        m.stop()
        server.stop()


def test_ftp_without_resume_and_missing_file(tmp_path):
    server = FakeFtp(can_rest=False)
    m = DownloadManager(_settings(tmp_path), state_path=tmp_path / "s.json")
    m.start()
    try:
        pr = m.probe(server.url()).result(15)
        assert pr.size == len(PAYLOAD) and pr.resumable is False
        task = m.add(server.url(), filename="plain.bin").result(15)
        assert m.wait(task.id, 60).status == Status.COMPLETED, task.error
        assert _sha(tmp_path / "dl" / "plain.bin") == DIGEST and server.retr_offsets == [0]
        with pytest.raises(Exception, match="FTP"):
            m.probe(server.url("/pub/nothing.bin")).result(15)
    finally:
        m.stop()
        server.stop()


# --------------------------------------------------------------- download limits
def test_download_limit_holds_and_releases(tmp_path):
    http_server = LocalServer().start()
    fake = [datetime(2026, 11, 2, 12, 0).timestamp()]
    settings = _settings(tmp_path, connections_per_download=1, quota_enabled=True, quota_mb=1, quota_hours=2)
    m = DownloadManager(settings, state_path=tmp_path / "s.json")
    m.clock = lambda: fake[0]
    m.quota_poll = 0.05
    m.start()
    try:
        assert m.quota_note() == "" and m.quota_used() == 0
        http_server.delay = 0.01
        task = m.add(http_server.url("/file"), filename="limited.bin").result(10)
        assert _wait(lambda: task.status == Status.QUEUED and task.downloaded >= 1024 * 1024, 30), task.status
        held_at = task.downloaded
        assert held_at < task.size, "it stopped at the limit, not at the end"
        note = m.quota_note()
        assert note.startswith("download limit reached (1 MB in 2 h), continues at 14:0"), note
        time.sleep(0.4)
        assert task.downloaded == held_at and task.status == Status.QUEUED, "held, not paused by the user"

        later = m.add(http_server.url("/norange"), filename="later.bin").result(10)
        time.sleep(0.3)
        assert later.status == Status.QUEUED and later.downloaded == 0, "nothing new starts either"

        fake[0] += 2 * 3600 + 60  # the window has moved on
        assert _wait(lambda: task.downloaded > held_at, 20), "room again: it continues by itself"

        m.update_settings(replace(m.settings, quota_enabled=False)).result(10)
        http_server.delay = 0.0
        assert m.wait(task.id, 60).status == Status.COMPLETED
        assert m.wait(later.id, 60).status == Status.COMPLETED
        assert m.quota_note() == ""
    finally:
        m.stop()
        http_server.stop()


# ------------------------------------------------------------------- zip preview
def _zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("readme.txt", "hello " * 200)
        zf.writestr("docs/", "")
        zf.writestr("docs/manual.pdf", b"%PDF" + b"x" * 5000)
        zf.writestr("ünïcode-name.txt", "x")
    return buf.getvalue()


class _RangeServer:
    """HTTP server for one blob, with or without byte ranges."""

    def __init__(self, blob: bytes, ranges: bool = True) -> None:
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                rng = self.headers.get("Range")
                outer.requests.append(rng or "")
                if rng and outer.ranges:
                    a, _, b = rng.removeprefix("bytes=").partition("-")
                    start, end = int(a), min(int(b) if b else len(blob) - 1, len(blob) - 1)
                    part = blob[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(blob)}")
                else:
                    part = blob
                    self.send_response(200)
                self.send_header("Content-Length", str(len(part)))
                self.end_headers()
                self.wfile.write(part)

        self.ranges = ranges
        self.requests: list[str] = []
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, name: str = "bundle.zip") -> str:
        return f"http://127.0.0.1:{self.port}/{name}"

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def test_zip_directory_parsing():
    blob = _zip_bytes()
    offset, size = locate_directory(blob, 0)
    entries = parse_central_directory(blob[offset : offset + size])
    assert [e.name for e in entries] == ["readme.txt", "docs/", "docs/manual.pdf", "ünïcode-name.txt"]
    readme = entries[0]
    assert readme.size == 1200 and 0 < readme.compressed < 200 and not readme.is_dir and not readme.encrypted
    assert entries[1].is_dir
    with pytest.raises(ZipPreviewError, match="does not look like a zip"):
        locate_directory(b"plain text, no zip at all" * 10, 0)


def test_zip_preview_reads_only_the_end_of_the_file(app, manager):
    blob = _zip_bytes() + b""  # small: one ranged request covers it
    server = _RangeServer(blob)
    try:
        entries = manager.zip_contents(server.url(), len(blob)).result(20)
        assert [e.name for e in entries if not e.is_dir] == ["readme.txt", "docs/manual.pdf", "ünïcode-name.txt"]
        assert len(server.requests) == 1 and server.requests[0].startswith("bytes="), "a ranged read, not a download"

        from idm.gui.zip_dialog import ZipPreviewDialog, summary

        assert summary(entries).startswith("3 files, ")
        dlg = ZipPreviewDialog(manager, server.url(), len(blob), "bundle.zip")
        wait_until(app, lambda: dlg.tree.topLevelItemCount() == 3, 20, "entries listed")
        assert dlg.tree.topLevelItem(1).text(0) == "docs/manual.pdf" and dlg.status.text().startswith("3 files")
        dlg.close()
    finally:
        server.stop()

    plain = _RangeServer(blob, ranges=False)
    try:
        with pytest.raises(ZipPreviewError, match="parts of the file"):
            manager.zip_contents(plain.url(), len(blob)).result(20)
    finally:
        plain.stop()


def test_zip_preview_with_directory_before_the_tail(manager):
    """A big archive: the table of contents is not in the last 66 KB, so it is fetched separately."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for i in range(3):
            zf.writestr(f"part{i}.bin", os.urandom(40_000))
        zf.comment = b"c" * 60_000
    blob = buf.getvalue()
    server = _RangeServer(blob)
    try:
        entries = manager.zip_contents(server.url("big.zip"), len(blob)).result(20)
        assert [e.name for e in entries] == ["part0.bin", "part1.bin", "part2.bin"]
        assert all(e.size == 40_000 for e in entries)
    finally:
        server.stop()


def test_add_dialog_offers_zip_preview_only_for_zips(app, window):
    from idm.gui.add_dialog import AddDownloadDialog

    blob = _zip_bytes()
    server = _RangeServer(blob)
    try:
        dlg = AddDownloadDialog(window.manager, window.theme, server.url("bundle.zip"), window)
        wait_until(app, lambda: dlg.start_btn.isEnabled(), 15, "probe")
        assert not dlg.zip_btn.isHidden()
        other = AddDownloadDialog(window.manager, window.theme, server.url("bundle.bin"), window)
        wait_until(app, lambda: other.start_btn.isEnabled(), 15, "probe 2")
        assert other.zip_btn.isHidden()
        dlg.close()
        other.close()
    finally:
        server.stop()


# ---------------------------------------------------------- IDM export files
EF2 = "<\r\nhttps://example.com/a.zip\r\nreferer: https://example.com/\r\nUser-Agent: X\r\n>\r\n<\r\nftp://files.example.org/b.iso\r\n>\r\n"


def test_ef2_parse_and_write():
    assert looks_like_ef2(EF2) and not looks_like_ef2("https://example.com/a.zip\n")
    assert parse_ef2(EF2) == ["https://example.com/a.zip", "ftp://files.example.org/b.iso"]
    assert parse_ef2("<\nnot a link\n>\n") == []
    text = to_ef2([("https://example.com/a.zip", "https://example.com/"), ("https://example.com/b.zip", "")])
    assert (
        text
        == "<\r\nhttps://example.com/a.zip\r\nreferer: https://example.com/\r\n>\r\n<\r\nhttps://example.com/b.zip\r\n>\r\n"
    )
    assert parse_ef2(text) == ["https://example.com/a.zip", "https://example.com/b.zip"]


def test_import_and_export_idm_files_from_the_window(app, window, tmp_path, monkeypatch):
    from idm.gui.add_dialog import AddDownloadDialog

    source = tmp_path / "from-idm.ef2"
    source.write_bytes(EF2.encode("utf-8"))
    seen: list[list[str]] = []
    monkeypatch.setattr(
        AddDownloadDialog, "exec", lambda d: (seen.append(d.batch_urls()), QDialog.DialogCode.Rejected)[1]
    )
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(source), ""))
    window.import_links()
    assert seen == [["https://example.com/a.zip", "ftp://files.example.org/b.iso"]]

    http_server = LocalServer().start()
    try:
        mgr = window.manager
        mgr.add(http_server.url("/norange"), filename="x.bin", start=False, referrer="https://ref.example/").result(10)
        wait_until(app, lambda: window.model.rowCount() == 1, 10, "row")
        out = tmp_path / "list.ef2"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
        window.table.clearSelection()
        window.export_links()
        written = out.read_bytes().decode("utf-8")
        assert written == f"<\r\n{http_server.url('/norange')}\r\nreferer: https://ref.example/\r\n>\r\n"
    finally:
        http_server.stop()


# ------------------------------------------------- links grabbed in the browser
def test_links_sent_by_the_browser_open_the_grabber(app, window, monkeypatch):
    from idm.gui.add_dialog import AddDownloadDialog
    from idm.gui.grabber_dialog import SiteGrabberDialog

    assert link_from("javascript:void(0)") is None and link_from("") is None
    made = link_from(" https://example.com/files/a.zip#top ", "  A   file ", "a", "https://example.com/")
    assert (made.url, made.name, made.ext, made.text) == ("https://example.com/files/a.zip", "a.zip", "zip", "A file")

    shown: list[list[str]] = []

    def grab_exec(dlg: SiteGrabberDialog) -> int:
        shown.append(sorted(it.text(0) for it in dlg._items()))
        dlg._set_shown(Qt.CheckState.Checked)
        return QDialog.DialogCode.Accepted

    queued: list[list[str]] = []
    monkeypatch.setattr(SiteGrabberDialog, "exec", grab_exec)
    monkeypatch.setattr(
        AddDownloadDialog, "exec", lambda d: (queued.append(d.batch_urls()), QDialog.DialogCode.Rejected)[1]
    )
    window._on_ipc(
        {
            "cmd": "grab",
            "page_url": "https://example.com/gallery",
            "links": [
                {"url": "https://example.com/files/a.zip", "text": "A", "tag": "a"},
                {"url": "https://example.com/files/a.zip", "text": "again", "tag": "a"},
                {"url": "https://example.com/img/p.jpg", "text": "", "tag": "img"},
                {"url": "mailto:x@example.com", "text": "mail", "tag": "a"},
                "garbage",
            ],
        }
    )
    assert shown == [["a.zip", "p.jpg"]], "duplicates and non-links are dropped; nothing is fetched again"
    assert queued and sorted(queued[0]) == ["https://example.com/files/a.zip", "https://example.com/img/p.jpg"]

    window._on_ipc({"cmd": "grab", "page_url": "https://example.com/", "links": []})
    assert len(shown) == 1 and "no links" in window.statusBar().currentMessage()


# ------------------------------------------------------------ dragging files out
def test_finished_files_can_be_dragged_out(app, tmp_path):
    mgr = DownloadManager(_settings(tmp_path), state_path=tmp_path / "state.json")
    done_file = tmp_path / "done.zip"
    done_file.write_bytes(b"zip")
    done = DownloadTask(url="https://e/done.zip", filename="done.zip", dest_dir=str(tmp_path), status=Status.COMPLETED)
    gone = DownloadTask(url="https://e/gone.zip", filename="gone.zip", dest_dir=str(tmp_path), status=Status.COMPLETED)
    busy = DownloadTask(url="https://e/busy.zip", filename="busy.zip", dest_dir=str(tmp_path), status=Status.PAUSED)
    for t in (done, gone, busy):
        mgr.tasks[t.id] = t
    model = TaskTableModel(mgr, apply_theme(app))
    model.refresh()
    assert model.flags(model.index(0, 0)) & Qt.ItemFlag.ItemIsDragEnabled
    assert not model.flags(model.index(2, 0)) & Qt.ItemFlag.ItemIsDragEnabled, (
        "an unfinished download has no file to give"
    )
    mime = model.mimeData([model.index(r, c) for r in range(3) for c in range(2)])
    assert [u.toLocalFile() for u in mime.urls()] == [str(done_file).replace("\\", "/")], (
        "one entry per file that exists"
    )
    assert model.mimeData([model.index(2, 0)]) is None
    assert model.supportedDragActions() == Qt.DropAction.CopyAction


# ----------------------------------------------------------------- command line
def test_idm_style_command_line():
    assert translate_idm_switches(["/d", "https://e.com/a.zip", "/p", "D:\\dl", "/f", "b.zip", "/n", "/q"]) == [
        "https://e.com/a.zip",
        "--dir",
        "D:\\dl",
        "--output",
        "b.zip",
    ]
    assert translate_idm_switches(["https://e.com/a.zip", "-n", "4"]) == ["https://e.com/a.zip", "-n", "4"]
    assert translate_idm_switches(["/D", "magnet:?xt=urn:btih:abc"]) == ["magnet:?xt=urn:btih:abc"]
    assert translate_idm_switches(["/d"]) == ["/d"], (
        "a switch without its value is left for the parser to complain about"
    )


# --------------------------------------------------------------------- settings
def test_settings_download_limits_and_manual_login(app, tmp_path):
    mgr = DownloadManager(_settings(tmp_path), state_path=tmp_path / "state.json")
    dlg = SettingsDialog(mgr.settings, manager=mgr)
    assert not dlg.quota_enabled.isChecked() and not dlg.quota_mb.isEnabled()
    dlg.quota_enabled.setChecked(True)
    dlg.quota_mb.setValue(750)
    dlg.quota_hours.setValue(6)
    out = dlg.result_settings()
    assert (out.quota_enabled, out.quota_mb, out.quota_hours) == (True, 750, 6)
    assert dlg.store_login("ftp://alice@Files.Example.org/pub/x", "alice", "secret")
    assert not dlg.store_login("", "alice", "x") and not dlg.store_login("example.org", " ", "x")
    assert [dlg.logins.item(i).text() for i in range(dlg.logins.count())] == ["files.example.org"]
    cred = mgr.credentials.get("ftp://files.example.org/other.bin")
    assert cred is not None and cred.username == "alice"
    mgr.forget_credential("files.example.org")
    assert not make_app_icon(True).isNull() and not make_app_icon().isNull()


# ----------------------------------------------------- extension capture rules
def test_extension_capture_rules():
    background = (ROOT / "extension" / "background.js").read_text("utf-8")
    assert "if (!captureAllowed(item, settings)) return;" in background
    assert background.index("captureAllowed(item, settings)) return;") < background.index(
        "await chrome.downloads.cancel(item.id)"
    )
    for menu in ('id: "dl-all"', 'id: "dl-selection"', 'cmd: "grab"'):
        assert menu in background
    assert 'msg.type !== "collect-links"' in (ROOT / "extension" / "content.js").read_text("utf-8")
    popup = (ROOT / "extension" / "popup.html").read_text("utf-8")
    assert 'id="captureTypes"' in popup and 'id="excludeSites"' in popup

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed: the rules themselves are not executed")
    start = background.index("function splitList")
    end = background.index("// ---------------------------------------------------------------- download interception")
    cases = [
        (
            {"filename": "C:\\dl\\movie.MP4", "url": "https://cdn.example.com/x"},
            {"captureTypes": "zip mp4", "excludeSites": ""},
            True,
        ),
        (
            {"filename": "", "url": "https://cdn.example.com/files/doc.pdf?x=1"},
            {"captureTypes": "zip, .mp4", "excludeSites": ""},
            False,
        ),
        (
            {"filename": "a.zip", "url": "https://dl.bank.example.com/a.zip"},
            {"captureTypes": "", "excludeSites": "bank.example.com"},
            False,
        ),
        (
            {"filename": "a.zip", "url": "https://cdn.other.com/a.zip", "referrer": "https://bank.example.com/p"},
            {"captureTypes": "", "excludeSites": "bank.example.com"},
            False,
        ),
        (
            {"filename": "a.zip", "url": "https://notbank.example.org/a.zip"},
            {"captureTypes": "", "excludeSites": "bank.example.com"},
            True,
        ),
        ({"filename": "noext", "url": "https://x.example.com/get"}, {"captureTypes": "", "excludeSites": ""}, True),
    ]
    script = background[start:end] + "\nconst cases = " + json.dumps([[a, b] for a, b, _ in cases]) + ";\n"
    script += "console.log(JSON.stringify(cases.map(([item, s]) => captureAllowed(item, s))));\n"
    done = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [want for _a, _b, want in cases]
