"""Unpack a finished archive into a folder beside it.

zip and tar (plain, gz, bz2, xz) are handled with the standard library; 7z and rar are handed to
7-Zip or WinRAR when one of them is installed. Members that try to leave the target folder
(absolute paths, '..') are refused, and an archive that would not fit on the disk is not started.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
EXTERNAL_SUFFIXES = (".7z", ".rar")


class ExtractError(Exception):
    pass


def find_unpacker() -> tuple[str, str] | None:
    """('7z' | 'winrar', path to the program) for formats Python cannot read itself."""
    found = shutil.which("7z") or shutil.which("7za")
    if found:
        return "7z", found
    for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
        if not base:
            continue
        seven = Path(base) / "7-Zip" / "7z.exe"
        if seven.exists():
            return "7z", str(seven)
    for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
        if not base:
            continue
        rar = Path(base) / "WinRAR" / "WinRAR.exe"
        if rar.exists():
            return "winrar", str(rar)
    return None


def archive_kind(path: Path | str) -> str:
    """'zip' | 'tar' | 'external' | '' (not an archive this app unpacks)."""
    name = Path(path).name.lower()
    if name.endswith(".zip"):
        return "zip"
    if name.endswith(TAR_SUFFIXES):
        return "tar"
    if name.endswith(EXTERNAL_SUFFIXES):
        return "external"
    return ""


def can_extract(path: Path | str) -> bool:
    kind = archive_kind(path)
    return kind in ("zip", "tar") or (kind == "external" and find_unpacker() is not None)


def default_target(path: Path) -> Path:
    """<folder of the archive>/<its name without the extension>, made unique if that exists."""
    name = path.name
    low = name.lower()
    for suffix in sorted((*TAR_SUFFIXES, *EXTERNAL_SUFFIXES, ".zip"), key=len, reverse=True):
        if low.endswith(suffix):
            name = name[: -len(suffix)]
            break
    base = path.parent / (name.strip(" .") or "extracted")
    target, n = base, 1
    while target.exists() and (target.is_file() or any(target.iterdir())):
        target = base.with_name(f"{base.name} ({n})")
        n += 1
    return target


def _inside(target: Path, member: str) -> bool:
    if not member or member.startswith(("/", "\\")) or (len(member) > 1 and member[1] == ":"):
        return False
    resolved = (target / member).resolve()
    return resolved == target.resolve() or target.resolve() in resolved.parents


def extract_archive(path: Path | str, dest: Path | str | None = None) -> Path:
    """Blocking. Unpacks `path` and returns the folder the files went to."""
    path = Path(path)
    kind = archive_kind(path)
    if not path.is_file():
        raise ExtractError(f"{path.name} is not there any more")
    if not kind:
        raise ExtractError(f"{path.name} is not an archive this app can unpack")
    target = Path(dest) if dest else default_target(path)
    try:
        if kind == "zip":
            _extract_zip(path, target)
        elif kind == "tar":
            _extract_tar(path, target)
        else:
            _extract_external(path, target)
    except ExtractError:
        raise
    except (OSError, zipfile.BadZipFile, tarfile.TarError, RuntimeError) as exc:
        raise ExtractError(f"could not unpack {path.name}: {exc}") from exc
    return target


def _check_room(target: Path, needed: int) -> None:
    probe = target
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        free = shutil.disk_usage(probe).free
    except OSError:
        return
    if needed > free:
        raise ExtractError(f"not enough free space: the contents need {needed / 1024**2:.0f} MB")


def _extract_zip(path: Path, target: Path) -> None:
    with zipfile.ZipFile(path) as zf:
        members = zf.infolist()
        for m in members:
            if not _inside(target, m.filename):
                raise ExtractError(f"refused: '{m.filename}' would be written outside the target folder")
            if m.flag_bits & 0x1:
                raise ExtractError("the archive is password protected")
        _check_room(target, sum(m.file_size for m in members))
        target.mkdir(parents=True, exist_ok=True)
        zf.extractall(target)


def _extract_tar(path: Path, target: Path) -> None:
    with tarfile.open(path) as tf:
        members = tf.getmembers()
        for m in members:
            if not _inside(target, m.name) or m.issym() or m.islnk() or m.isdev():
                raise ExtractError(f"refused: '{m.name}' is a link or would be written outside the target folder")
        _check_room(target, sum(m.size for m in members))
        target.mkdir(parents=True, exist_ok=True)
        if hasattr(tarfile, "data_filter"):
            tf.extractall(target, filter="data")
        else:  # pragma: no cover - Python before 3.11.4
            tf.extractall(target)  # noqa: S202 - members were checked above


def _extract_external(path: Path, target: Path) -> None:
    tool = find_unpacker()
    if tool is None:
        raise ExtractError("7-Zip or WinRAR is needed to unpack this kind of archive")
    name, exe = tool
    target.mkdir(parents=True, exist_ok=True)
    if name == "7z":
        cmd = [exe, "x", "-y", "-bd", f"-o{target}", str(path)]
    else:
        cmd = [exe, "x", "-ibck", "-y", "-o+", str(path), str(target) + os.sep]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    done = subprocess.run(cmd, capture_output=True, creationflags=flags, timeout=3600)  # noqa: S603
    if done.returncode not in (0, 1):  # 1 = finished with warnings
        detail = (done.stderr or done.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        raise ExtractError(detail[-1] if detail else f"{Path(exe).name} failed (code {done.returncode})")
