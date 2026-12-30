"""ZIP preview: list what is inside a zip on a server before downloading it.

A zip keeps its table of contents at the end of the file, so two small ranged requests are
enough: the tail (to find the 'end of central directory' record) and the central directory.
The server has to support byte ranges, which is also what makes a download resumable.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

import aiohttp

EOCD = b"PK\x05\x06"
CENTRAL = b"PK\x01\x02"
TAIL = 66 * 1024  # the end record is 22 bytes plus a comment of at most 65535
MAX_DIRECTORY = 16 * 1024 * 1024


class ZipPreviewError(Exception):
    pass


@dataclass(frozen=True)
class ZipEntry:
    name: str
    size: int  # unpacked
    compressed: int
    is_dir: bool = False
    encrypted: bool = False
    offset: int = 0  # where its local header starts in the archive
    method: int = 0  # 0 = stored, 8 = deflate
    crc: int = 0


def parse_central_directory(data: bytes, limit: int = 20000) -> list[ZipEntry]:
    entries: list[ZipEntry] = []
    pos = 0
    while pos + 46 <= len(data) and data[pos : pos + 4] == CENTRAL and len(entries) < limit:
        flags = struct.unpack_from("<H", data, pos + 8)[0]
        method = struct.unpack_from("<H", data, pos + 10)[0]
        crc, compressed, size = struct.unpack_from("<III", data, pos + 16)
        offset = struct.unpack_from("<I", data, pos + 42)[0]
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", data, pos + 28)
        raw = data[pos + 46 : pos + 46 + name_len]
        name = raw.decode("utf-8" if flags & 0x800 else "cp437", errors="replace")
        entries.append(ZipEntry(name, size, compressed, name.endswith("/"), bool(flags & 0x1), offset, method, crc))
        pos += 46 + name_len + extra_len + comment_len
    return entries


def locate_directory(tail: bytes, tail_start: int) -> tuple[int, int]:
    """(offset, size) of the central directory, from the last bytes of the file."""
    at = tail.rfind(EOCD)
    if at < 0 or at + 22 > len(tail):
        raise ZipPreviewError("this does not look like a zip file")
    size, offset = struct.unpack_from("<II", tail, at + 12)
    if offset == 0xFFFFFFFF or size == 0xFFFFFFFF:
        raise ZipPreviewError("this zip is larger than 4 GB (zip64); its contents cannot be previewed")
    if size > MAX_DIRECTORY:
        raise ZipPreviewError("this zip holds too many files to preview")
    return offset, size


async def _range(session: aiohttp.ClientSession, url: str, start: int, end: int, headers, proxy) -> bytes:
    hdrs = dict(headers or {})
    hdrs["Range"] = f"bytes={start}-{end}"
    async with session.get(url, headers=hdrs, proxy=proxy or None) as resp:
        if resp.status != 206:
            raise ZipPreviewError("the server does not allow reading parts of the file")
        return await resp.read()


async def list_remote_zip(
    session: aiohttp.ClientSession, url: str, size: int, headers: dict[str, str] | None = None, proxy: str | None = None
) -> list[ZipEntry]:
    if not size or size < 22:
        raise ZipPreviewError("the size of the file is not known")
    tail_start = max(0, size - TAIL)
    tail = await _range(session, url, tail_start, size - 1, headers, proxy)
    offset, length = locate_directory(tail, tail_start)
    if length == 0:
        return []
    if offset >= tail_start:
        directory = tail[offset - tail_start : offset - tail_start + length]
    else:
        directory = await _range(session, url, offset, offset + length - 1, headers, proxy)
    return parse_central_directory(directory)


async def fetch_entry(
    session: aiohttp.ClientSession,
    url: str,
    entry: ZipEntry,
    target: Path,
    headers: dict[str, str] | None = None,
    proxy: str | None = None,
) -> None:
    """Download one file out of a zip on a server: read from its local header on, skip the
    header, and unpack exactly its compressed bytes into `target`. The rest of the archive is
    never transferred."""
    if entry.is_dir:
        target.mkdir(parents=True, exist_ok=True)
        return
    if entry.encrypted:
        raise ZipPreviewError(f"{entry.name} is password protected")
    if entry.method not in (0, 8):
        raise ZipPreviewError(f"{entry.name} uses a compression this app cannot unpack")
    if entry.offset == 0xFFFFFFFF or entry.compressed == 0xFFFFFFFF:
        raise ZipPreviewError(f"{entry.name} is stored in zip64 format")
    hdrs = dict(headers or {})
    hdrs["Range"] = f"bytes={entry.offset}-"
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    crc = 0
    written = 0
    try:
        async with session.get(url, headers=hdrs, proxy=proxy or None) as resp:
            if resp.status != 206:
                raise ZipPreviewError("the server does not allow reading parts of the file")
            local = await resp.content.readexactly(30)
            if local[:4] != b"PK\x03\x04":
                raise ZipPreviewError(f"{entry.name}: the archive changed on the server")
            name_len, extra_len = struct.unpack_from("<HH", local, 26)
            await resp.content.readexactly(name_len + extra_len)
            unpack = zlib.decompressobj(-15) if entry.method == 8 else None
            left = entry.compressed
            with open(part, "wb") as fh:
                while left > 0:
                    chunk = await resp.content.read(min(64 * 1024, left))
                    if not chunk:
                        raise ZipPreviewError(f"{entry.name}: the connection closed early")
                    left -= len(chunk)
                    data = unpack.decompress(chunk) if unpack else chunk
                    crc = zlib.crc32(data, crc)
                    written += len(data)
                    fh.write(data)
                if unpack:
                    tail = unpack.flush()
                    crc = zlib.crc32(tail, crc)
                    written += len(tail)
                    fh.write(tail)
        if written != entry.size or (entry.crc and crc != entry.crc):
            raise ZipPreviewError(f"{entry.name}: the unpacked data does not match the archive's checksum")
        part.replace(target)
    except (aiohttp.ClientError, zlib.error, EOFError) as exc:
        raise ZipPreviewError(f"{entry.name}: {exc}") from exc
    finally:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass
