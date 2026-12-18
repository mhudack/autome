"""Joining a request path onto a directory without leaving it."""

from pathlib import Path
from typing import Optional


def file_within(root: Path, relative: str) -> Optional[Path]:
    """The file `relative` names under `root`, or None if it isn't a file or
    resolves anywhere outside `root` (`..`, an absolute path, a symlink out).

    uvicorn decodes %2f before routing and nothing normalizes `..`, so a raw
    join of a URL path onto a directory reads the whole disk."""
    base = root.resolve()
    target = (root / relative).resolve()
    if target.is_relative_to(base) and target.is_file():
        return target
    return None
