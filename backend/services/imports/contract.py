"""The contract every importer implements, and the import test kit drives.

An importer turns a file someone uploaded into rows that belong to them. It
comes in three stages, and the middle one is the one that matters for tests:

    detect(path, head)      -> a format id, or None if this isn't ours
    parse(path, ctx)        -> ParseResult   PURE: no database, no network
    load(conn, result, ctx) -> ImportSummary the only stage that writes

Keeping `parse` pure is what lets `backend/testing/importkit` run every
importer the same way: feed it a fixture, diff the normalized records against
a golden file, and check the things every importer owes — the same output
twice, every row accounted for, every row owned by the person importing,
malformed input refused with a clear error. Anything a parse needs from the
outside world (a liftover chain, a reference genome) arrives through
`ctx.providers`, so tests pass a small slice and production passes the real
thing.

First consumer: 23andMe and AncestryDNA genotype files (HUD-29). Next: food
and workout exports. Spec: docs/plans/hud-29-array-import.md §6.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional, Protocol


@dataclass(frozen=True)
class ImportContext:
    """Who is importing, and what the importer may use.

    `now` is injected rather than read from the clock, so a parse is
    deterministic. `providers` holds outside data sources by name (for
    genomes: "liftover", "reference"); importers must not reach for them any
    other way."""
    user_id: int
    filename: str
    now: datetime
    tz: str = "UTC"
    providers: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)   # e.g. {"replace": True}


@dataclass(frozen=True, slots=True)
class Record:
    """One normalized row, independent of how it will be written.

    `table` names the destination table; `key` is the row's natural key
    within that table for this person (used to sort and diff goldens and to
    check idempotency); `values` are the column values, including `user_id`;
    `source_line` points back into the input (1-based), so every stored row
    can be traced to where it came from."""
    table: str
    key: tuple
    values: dict
    source_line: int


@dataclass
class ImportSummary:
    """What happened, in counts. `parsed == stored + sum(skipped.values())`
    must hold: a row is stored, or skipped for a named reason, never lost.
    `skipped` keys come from the importer's closed set of reason codes.
    `detected` describes the input (vendor, version, build, encoding)."""
    parsed: int = 0
    stored: int = 0
    skipped: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    detected: dict = field(default_factory=dict)

    def skip(self, reason: str, n: int = 1) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + n

    def reconciles(self) -> bool:
        return self.parsed == self.stored + sum(self.skipped.values())


@dataclass
class ParseResult:
    records: list
    summary: ImportSummary


class ImportError(ValueError):
    """A refusal the person can read. `code` is a stable machine string;
    the message is a fixed sentence plus counts, at most 300 characters, and
    never contains text from the uploaded file."""
    code = "import_error"

    def __init__(self, message: str, code: Optional[str] = None):
        if len(message) > 300:
            message = message[:297] + "..."
        super().__init__(message)
        if code:
            self.code = code


class UnsupportedFormat(ImportError):
    code = "unsupported_format"


class MalformedInput(ImportError):
    code = "malformed_input"


class TooLarge(ImportError):
    code = "too_large"


class WouldOverwrite(ImportError):
    code = "would_overwrite"


class Importer(Protocol):
    """What an importer module exposes. A module satisfies this by defining
    module-level functions with these names and a FORMATS tuple."""
    FORMATS: tuple

    def detect(self, path: Path, head: bytes) -> Optional[str]: ...
    def parse(self, path: Path, ctx: ImportContext) -> ParseResult: ...
    def load(self, conn: Any, result: ParseResult, ctx: ImportContext) -> ImportSummary: ...


# Signature aliases, for anyone who prefers plain callables over a module.
Detect = Callable[[Path, bytes], Optional[str]]
Parse = Callable[[Path, ImportContext], ParseResult]
Load = Callable[[Any, ParseResult, ImportContext], ImportSummary]
