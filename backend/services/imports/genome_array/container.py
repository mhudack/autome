"""Opening an uploaded genotype file safely (spec §7, R1–R5).

A file arrives as plain text, gzip, or a zip holding exactly one `.txt`. This
module turns any of them into a stream of decoded lines and refuses anything
outside the caps — always while streaming, never by unpacking first:

  R1  the container is recognized by its bytes (zip / gzip magic), never by
      the filename;
  R2  a zip is never extracted: exactly one regular-file member, named
      `.txt`, read through `ZipFile.open`; symlinks, absolute paths, `..`,
      encrypted members and nested archives are refused;
  R3  64 MB raw, 64 MB decompressed (counted as it streams), a
      decompression ratio of at most 100:1, at most 8 zip entries;
  R4  at most 1 KB per line, 2,000,000 data rows, 200 header lines, and a
      wall-clock budget, with bounded memory;
  R5  strict UTF-8 (a leading BOM is allowed); a NUL byte is refused.

Error messages are fixed sentences plus counts. Nothing from the file is ever
put in one (D5).
"""

from __future__ import annotations

import gzip
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

from ..contract import MalformedInput, TooLarge
from .. import container as _shared
from ..container import (  # noqa: F401 — re-exported, HUD-29's names
    CHUNK, GZIP_MAGIC, ZIP_MAGIC, ContainerPolicy, container_of, zip_entry_count as _zip_entry_count,
)

MAX_RAW_BYTES = 64 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_RATIO = 100
MAX_ZIP_ENTRIES = 8
MAX_LINE_CHARS = 1024
MAX_ROWS = 2_000_000
MAX_HEADER_LINES = 200
MAX_SECONDS = 120.0

# The shared checks (backend/services/imports/container.py) with this
# importer's caps: exactly one `.txt` member, at most one folder deep.
POLICY = ContainerPolicy(
    max_raw_bytes=MAX_RAW_BYTES, max_decompressed_bytes=MAX_DECOMPRESSED_BYTES,
    max_ratio=MAX_RATIO, max_zip_entries=MAX_ZIP_ENTRIES, min_members=1, max_members=1,
    max_member_depth=1, member_suffixes=(".txt",), max_seconds=MAX_SECONDS,
)


def zip_entry_count(path: Path, walk_limit: int = MAX_ZIP_ENTRIES) -> int:
    """How many entries `zipfile.ZipFile()` would build; see
    `imports.container.zip_entry_count`."""
    return _zip_entry_count(path, walk_limit)


def check_zip_entry_count(path: Path, limit: int = MAX_ZIP_ENTRIES) -> int:
    return _shared.check_zip_entry_count(path, limit)


@dataclass
class ZipMember:
    info: zipfile.ZipInfo


_check_member_name = _shared.check_member_name


def zip_single_member(zf: zipfile.ZipFile, raw_size: int) -> zipfile.ZipInfo:
    """The one `.txt` member of a zip, checked against R2/R3, or a refusal."""
    return _shared.zip_members(zf, POLICY)[0]


class _Budget(_shared.Budget):
    """Counts decompressed bytes and elapsed time while a stream is read."""

    def __init__(self, raw_size: int, compressed: bool):
        super().__init__(raw_size, compressed, POLICY)


def iter_bytes(path: Path) -> Iterator[bytes]:
    """The file's content as byte chunks, unwrapped from gzip or a zip."""
    path = Path(path)
    raw_size = _shared.check_raw_size(path, POLICY)
    with path.open("rb") as f:
        head = f.read(4)
    kind = container_of(head)
    budget = _Budget(raw_size, compressed=kind != "text")

    if kind == "text":
        with path.open("rb") as f:
            while chunk := f.read(CHUNK):
                budget.add(len(chunk))
                yield chunk
        return

    if kind == "gzip":
        try:
            with gzip.open(path, "rb") as g:
                first = True
                while True:
                    chunk = g.read(CHUNK)
                    if not chunk:
                        break
                    if first and container_of(chunk[:4]) != "text":
                        raise MalformedInput("The file is an archive inside an archive.")
                    first = False
                    budget.add(len(chunk))
                    yield chunk
        except (OSError, EOFError, zlib.error):
            raise MalformedInput("The gzip file is damaged or truncated.") from None
        return

    # R3: the declared entry count, before ZipFile parses the directory.
    zf = _shared.open_zip(path, POLICY)
    with zf:
        info = zip_single_member(zf, raw_size)
        yield from _shared.iter_member(zf, info, budget)


iter_lines = _shared.utf8_line_decoder(
    MAX_LINE_CHARS,
    nul_message="The file contains NUL bytes; it is not a text genotype file.",
    utf8_message="The file is not valid UTF-8 text.",
    line_message=f"A line is longer than {MAX_LINE_CHARS} characters.")
iter_lines.__doc__ = """Decoded lines without their line endings: strict UTF-8, a BOM allowed
    at the very start, NUL refused, each line at most MAX_LINE_CHARS."""


def open_lines(path: Path) -> Iterator[str]:
    return iter_lines(iter_bytes(path))


def head_text(path: Path, n_bytes: int = 8192) -> Optional[str]:
    """Up to `n_bytes` of the decoded content (any container), or None when
    it can't be read as a genotype text file. For detection only; never
    raises."""
    try:
        out = bytearray()
        for chunk in iter_bytes(path):
            out += chunk
            if len(out) >= n_bytes:
                break
        if b"\x00" in out:
            return None
        text = bytes(out[:n_bytes]).decode("utf-8", errors="ignore")
        return text[1:] if text.startswith("﻿") else text
    except Exception:  # noqa: BLE001 — detection must not raise
        return None
