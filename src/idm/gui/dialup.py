"""Dial-up / VPN connections of Windows (IDM: Options › Dial Up / VPN).

A connection chosen in Settings is opened when a download starts and can be closed again when
everything has finished. Windows does the work through its own `rasdial` tool, with the user
name and password that are saved with the connection; nothing is stored by this app.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def phonebooks() -> list[Path]:
    """The files in which Windows keeps its dial-up and VPN connections."""
    books = []
    for base in (os.environ.get("APPDATA", ""), os.environ.get("ProgramData", "")):
        if base:
            books.append(Path(base) / "Microsoft" / "Network" / "Connections" / "Pbk" / "rasphone.pbk")
    return books


def parse_phonebook(text: str) -> list[str]:
    """Connection names: every '[Name]' section header."""
    names = []
    for line in text.splitlines():
        line = line.strip()
        if len(line) > 2 and line.startswith("[") and line.endswith("]"):
            names.append(line[1:-1])
    return names


def list_entries() -> list[str]:
    names: list[str] = []
    for book in phonebooks():
        try:
            text = book.read_text("utf-8", errors="replace")
        except OSError:
            continue
        for name in parse_phonebook(text):
            if name not in names:
                names.append(name)
    return names


def _rasdial(*args: str, timeout: float = 60.0) -> tuple[int, str]:
    if sys.platform != "win32":
        return 1, "dial-up connections are a Windows feature"
    try:
        done = subprocess.run(  # noqa: S603 - fixed program, arguments passed as a list
            ["rasdial.exe", *args],
            capture_output=True,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    return done.returncode, (done.stdout or done.stderr or b"").decode(
        "mbcs" if sys.platform == "win32" else "utf-8", "replace"
    )


def parse_connected(output: str) -> list[str]:
    """`rasdial` without arguments prints a heading, the open connections, and a closing line
    (or just 'No connections' and the closing line). The wording depends on the Windows
    language, the layout does not."""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    return lines[1:-1] if len(lines) > 2 else []


def connected() -> list[str]:
    code, out = _rasdial(timeout=15)
    return parse_connected(out) if code == 0 else []


def connect(name: str) -> tuple[bool, str]:
    """Open the connection with its saved login. (True, '') or (False, what Windows said)."""
    if not name:
        return False, "no connection chosen"
    if name in connected():
        return True, ""
    code, out = _rasdial(name)
    return code == 0, "" if code == 0 else (out.strip().splitlines() or ["rasdial failed"])[-1]


def disconnect(name: str) -> bool:
    if not name:
        return False
    code, _out = _rasdial(name, "/disconnect", timeout=30)
    return code == 0
