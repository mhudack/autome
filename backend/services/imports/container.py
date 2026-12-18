"""Opening an uploaded file safely, for every importer (HUD-29 §7, HUD-27 N-C0).

One copy of the checks, parameterized by a `ContainerPolicy`, so a fix made
for one importer (the zip entry walk, S6) holds for all of them. Each
importer passes its own policy; `genome_array.container` keeps its module
and names and calls into this one.

  R1  the container is recognized by its bytes (zip / gzip magic), never by
      the filename;
  R2  a zip is never extracted: members are read through `ZipFile.open`;
      symlinks, absolute paths, `..`, encrypted members and nested archives
      are refused; members must match the policy's count, depth and suffix
      allowlist;
  R3  raw size, total decompressed size (counted as it streams, across every
      member read), a decompression ratio, and the zip entry count (read
      from the file's tail before `ZipFile()` parses the directory);
  R4  a wall-clock budget;
  R5  text decoding: strict UTF-8 with a BOM allowed, NUL refused; importers
      that need more (N-P1) use `decode_text`'s ladder.

Messages are fixed sentences plus counts; nothing from the file is ever put
in one (D5). Every refusal raised here carries `container_reason`, a short
code an importer can map to its own copy without parsing the message.
"""

from __future__ import annotations

import codecs
import stat
import struct
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Optional

from .contract import MalformedInput, TooLarge

MB = 1024 * 1024
ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06")   # local file header; empty archive
GZIP_MAGIC = b"\x1f\x8b"
CHUNK = 64 * 1024


@dataclass(frozen=True)
class ContainerPolicy:
    """The caps one importer accepts. Defaults are HUD-29's.

    `max_decompressed_bytes` is the total across every member read (N-C4).
    `member_ok(name)` is the allowlist for zip members (a lowercased name);
    when None, `member_suffixes` decides. Messages default to HUD-29's
    wording, so that importer's refusals read exactly as before."""
    max_raw_bytes: int = 64 * MB
    max_decompressed_bytes: int = 64 * MB
    max_member_bytes: Optional[int] = None          # None: max_decompressed_bytes
    max_ratio: int = 100
    max_zip_entries: int = 8
    min_members: int = 1
    max_members: int = 1
    max_member_depth: int = 1                        # "/" in a member name
    member_suffixes: tuple = (".txt",)
    member_ok: Optional[Callable[[str], bool]] = None
    max_seconds: float = 120.0
    msg_member_count: str = "The zip must contain exactly one .txt file; it contains {n} files."
    msg_member_depth: str = "The zip must contain exactly one .txt file at its top level."
    msg_member_name: str = "The zip must contain exactly one .txt file."
    extra: dict = field(default_factory=dict)


def refuse(exc_cls, message: str, reason: str):
    e = exc_cls(message)
    e.container_reason = reason
    return e


def container_of(head: bytes) -> str:
    """`zip`, `gzip` or `text`, from the first bytes."""
    if head.startswith(ZIP_MAGIC):
        return "zip"
    if head.startswith(GZIP_MAGIC):
        return "gzip"
    return "text"


# ------------------------------------------------------------- zip tail --

_EOCD_SIG = b"PK\x05\x06"
_ZIP64_LOCATOR_SIG = b"PK\x06\x07"
_ZIP64_EOCD_SIG = b"PK\x06\x06"
_CD_SIG = b"PK\x01\x02"
_EOCD_MAX_SEARCH = 22 + 0xFFFF          # the record plus the longest comment


def _damaged():
    return refuse(MalformedInput, "The zip file is damaged.", "damaged")


def zip_entry_count(path: Path, walk_limit: int = 8) -> int:
    """How many entries `zipfile.ZipFile()` would build, read from the
    file's tail without it.

    `zipfile.ZipFile()` builds a ZipInfo for every central-directory entry
    before anyone can count them, so a zip with millions of entries costs
    memory just by being opened. This finds the End-Of-Central-Directory
    record (the zip64 record when the classic one is saturated) and then
    walks the central directory's fixed-size headers the way zipfile will
    — locating it exactly as zipfile does, by the record's position minus
    the directory's size — stopping one past `walk_limit`. The declared
    count is not trusted on its own: zipfile ignores it, so a record that
    says 1 over a directory of 600,000 entries would otherwise pass
    (security re-review). The larger of the declared and walked counts is
    returned. More than one EOCD signature in the tail, or a missing
    record, is a damaged zip."""
    path = Path(path)
    size = path.stat().st_size
    with path.open("rb") as f:
        start = max(0, size - _EOCD_MAX_SEARCH)
        f.seek(start)
        tail = f.read()
        if tail.count(_EOCD_SIG) > 1:
            raise _damaged()
        i = tail.rfind(_EOCD_SIG)
        if i < 0 or len(tail) - i < 22:
            raise _damaged()
        (_sig, _disk, _cd_disk, on_disk, total, cd_size, cd_off,
         clen) = struct.unpack("<4sHHHHIIH", tail[i:i + 22])
        if i + 22 + clen != len(tail):
            raise _damaged()
        location = start + i
        count = max(on_disk, total)
        if i >= 20 and tail[i - 20:i - 16] == _ZIP64_LOCATOR_SIG:
            # zip64: the locator points at the zip64 EOCD record.
            _s, _d, rec_off, _n = struct.unpack("<4sIQI", tail[i - 20:i])
            if rec_off + 56 > size:
                raise _damaged()
            f.seek(rec_off)
            rec = f.read(56)
            if rec[:4] != _ZIP64_EOCD_SIG:
                raise _damaged()
            on_disk64, total64, cd_size, cd_off = struct.unpack("<QQQQ", rec[24:56])
            count = max(count if count != 0xFFFF else 0, on_disk64, total64)
            location = start + i - 20 - 56
        # Where zipfile will read the directory from (it allows for data
        # prepended to the archive the same way).
        cd_start = location - cd_size
        if cd_start < 0:
            raise _damaged()
        f.seek(cd_start)
        walked = read = 0
        while read < cd_size and walked <= walk_limit:
            head = f.read(46)
            if len(head) < 46 or head[:4] != _CD_SIG:
                break                     # zipfile refuses this zip itself
            n, m, k = struct.unpack("<HHH", head[28:34])
            f.seek(n + m + k, 1)
            read += 46 + n + m + k
            walked += 1
    return max(count, walked)


def check_zip_entry_count(path: Path, limit: int = 8) -> int:
    n = zip_entry_count(path, walk_limit=limit)
    if n > limit:
        raise refuse(MalformedInput, f"The zip has {n:,} entries; at most {limit} are accepted.",
                     "too_many_entries")
    return n


def open_zip(path: Path, policy: ContainerPolicy) -> zipfile.ZipFile:
    """`ZipFile(path)`, only after the entry count is known to be within the
    policy (R3, S6)."""
    check_zip_entry_count(path, policy.max_zip_entries)
    try:
        return zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError, ValueError):
        raise _damaged() from None


# ------------------------------------------------------------- members --

def check_member_name(name: str) -> None:
    if not name or name.startswith(("/", "\\")) or "\\" in name or ":" in name:
        raise refuse(MalformedInput, "The zip contains a file with an unsafe path.", "unsafe_path")
    parts = name.split("/")
    if any(p == ".." for p in parts):
        raise refuse(MalformedInput, "The zip contains a file with an unsafe path.", "unsafe_path")


def zip_members(zf: zipfile.ZipFile, policy: ContainerPolicy) -> list:
    """The regular-file members of a zip, checked against R2/R3 and the
    policy's allowlist, in archive order; or a refusal."""
    infos = zf.infolist()
    if len(infos) > policy.max_zip_entries:
        raise refuse(MalformedInput,
                     f"The zip has {len(infos)} entries; at most {policy.max_zip_entries} are accepted.",
                     "too_many_entries")
    files = []
    for info in infos:
        check_member_name(info.filename)
        mode = (info.external_attr >> 16) & 0xFFFF
        if mode and stat.S_ISLNK(mode):
            raise refuse(MalformedInput, "The zip contains a symbolic link.", "symlink")
        if info.is_dir():
            continue
        if info.flag_bits & 0x1:
            raise refuse(MalformedInput, "The zip is encrypted.", "encrypted")
        files.append(info)
    if not (policy.min_members <= len(files) <= policy.max_members):
        raise refuse(MalformedInput, policy.msg_member_count.format(n=len(files)), "member_count")
    cap = policy.max_member_bytes or policy.max_decompressed_bytes
    total = 0
    for info in files:
        name = info.filename
        if "/" in name.rstrip("/") and name.count("/") > policy.max_member_depth:
            raise refuse(MalformedInput, policy.msg_member_depth, "member_depth")
        low = name.lower()
        ok = policy.member_ok(low) if policy.member_ok else low.endswith(policy.member_suffixes)
        if not ok:
            raise refuse(MalformedInput, policy.msg_member_name, "unknown_member")
        if info.file_size > cap:
            raise refuse(TooLarge, f"The file inside the zip is larger than {cap // MB} MB.", "too_large")
        if info.compress_size and info.file_size / max(info.compress_size, 1) > policy.max_ratio:
            raise refuse(TooLarge, "The file inside the zip expands to more than "
                                   f"{policy.max_ratio} times its compressed size.", "ratio")
        total += info.file_size
    if total > policy.max_decompressed_bytes:
        raise refuse(TooLarge, f"The files inside the zip are larger than "
                               f"{policy.max_decompressed_bytes // MB} MB in total.", "too_large")
    return files


class Budget:
    """Counts decompressed bytes and elapsed time while streams are read.
    One budget spans every member an import reads (N-C4)."""

    def __init__(self, raw_size: int, compressed: bool, policy: ContainerPolicy = ContainerPolicy()):
        self.raw_size = max(raw_size, 1)
        self.compressed = compressed
        self.policy = policy
        self.total = 0
        self.started = time.monotonic()

    def add(self, n: int) -> None:
        p = self.policy
        self.total += n
        if self.total > p.max_decompressed_bytes:
            raise refuse(TooLarge, f"The file is larger than {p.max_decompressed_bytes // MB} MB "
                                   "once decompressed.", "too_large")
        if self.compressed and self.total > MB and self.total / self.raw_size > p.max_ratio:
            raise refuse(TooLarge, f"The file expands to more than {p.max_ratio} times its "
                                   "compressed size.", "ratio")
        self.check_time()

    def check_time(self) -> None:
        if time.monotonic() - self.started > self.policy.max_seconds:
            raise refuse(TooLarge, "The file took too long to read.", "timeout")


def check_raw_size(path: Path, policy: ContainerPolicy) -> int:
    raw_size = Path(path).stat().st_size
    if raw_size > policy.max_raw_bytes:
        raise refuse(TooLarge, f"The file is larger than {policy.max_raw_bytes // MB} MB.", "raw_too_large")
    if raw_size == 0:
        raise refuse(MalformedInput, "The file is empty.", "empty")
    return raw_size


def iter_member(zf: zipfile.ZipFile, info, budget: Budget, *,
                refuse_nested: bool = True) -> Iterator[bytes]:
    """One member's bytes, through the shared budget. A member that starts
    with zip or gzip magic is an archive inside an archive (R2)."""
    try:
        with zf.open(info) as member:
            first = True
            while True:
                chunk = member.read(CHUNK)
                if not chunk:
                    break
                if first and refuse_nested and container_of(chunk[:4]) != "text":
                    raise refuse(MalformedInput, "The file is an archive inside an archive.", "nested")
                first = False
                budget.add(len(chunk))
                yield chunk
    except (zipfile.BadZipFile, OSError, EOFError, zlib.error, RuntimeError, NotImplementedError):
        raise _damaged() from None


def read_member(zf: zipfile.ZipFile, info, budget: Budget, *, refuse_nested: bool = True) -> bytes:
    return b"".join(iter_member(zf, info, budget, refuse_nested=refuse_nested))


# ------------------------------------------------------------- text --

UTF8_BOM = b"\xef\xbb\xbf"


def decode_text(data: bytes, cp1252_ok: Optional[Callable[[str], bool]] = None) -> tuple[str, str]:
    """(text, encoding) by the N-P1 ladder, no guessing library:

    1. strict UTF-8, a leading BOM allowed;
    2. UTF-16, only when it starts with a BOM (Excel's "Unicode text");
    3. cp1252, only when `cp1252_ok(decoded_text)` accepts it (the caller
       checks that the header row is exactly a known schema).

    NUL (after decoding) is refused. Anything else is a fixed refusal with
    `container_reason = "encoding"`."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError:
            raise refuse(MalformedInput, "The file's text can't be read.", "encoding") from None
        text = text.lstrip("﻿")
        if "\x00" in text:
            raise refuse(MalformedInput, "The file contains NUL bytes.", "encoding")
        return text, "utf-16"
    if b"\x00" in data:
        raise refuse(MalformedInput, "The file contains NUL bytes.", "encoding")
    body = data[3:] if data.startswith(UTF8_BOM) else data
    try:
        return body.decode("utf-8", errors="strict"), "utf-8"
    except UnicodeDecodeError:
        pass
    if cp1252_ok is not None:
        try:
            text = body.decode("cp1252", errors="strict")
        except UnicodeDecodeError:
            text = None
        if text is not None and cp1252_ok(text):
            return text, "cp1252"
    raise refuse(MalformedInput, "The file's text can't be read.", "encoding")


def utf8_line_decoder(max_line_chars: int, nul_message: str, utf8_message: str,
                      line_message: str) -> Callable[[Iterator[bytes]], Iterator[str]]:
    """A streaming strict-UTF-8 line splitter with a per-line cap (R4/R5),
    as HUD-29 reads genotype files. CRLF and LF both end a line; a lone CR
    inside a line stays in it."""

    def iter_lines(chunks: Iterator[bytes]) -> Iterator[str]:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
        buf = ""
        first = True
        for chunk in chunks:
            if b"\x00" in chunk:
                raise MalformedInput(nul_message)
            try:
                text = decoder.decode(chunk)
            except UnicodeDecodeError:
                raise MalformedInput(utf8_message) from None
            if first and text:
                if text.startswith("﻿"):
                    text = text[1:]
                first = False
            buf += text
            while True:
                i = buf.find("\n")
                if i < 0:
                    break
                line = buf[:i]
                buf = buf[i + 1:]
                if line.endswith("\r"):
                    line = line[:-1]
                if len(line) > max_line_chars:
                    raise MalformedInput(line_message)
                yield line
            if len(buf) > max_line_chars:
                raise MalformedInput(line_message)
        try:
            tail = decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            raise MalformedInput(utf8_message) from None
        buf += tail
        if buf:
            if buf.endswith("\r"):
                buf = buf[:-1]
            if len(buf) > max_line_chars:
                raise MalformedInput(line_message)
            yield buf

    return iter_lines
