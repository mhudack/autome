"""Are the root brokers running the code in the checkout? (HUD-102, M2)

The two brokers run as root from root-owned copies baked into the image at
/usr/local/lib/fulldna (HUD-75), while the app runs from the volume checkout
and reloads without a deploy. When the two disagree, the app can be asking a
broker for something it no longer accepts: a PDF broker whose list of child
files differs from the app's turns every upload into a 503 until the next
`fly deploy`. /health reports both hashes so the drift is visible from
outside, and scripts/server-reload.sh refuses to create it.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional

BROKER_NAMES = ("claude-tenant-broker.py", "pdf-sandbox-broker.py")
IMAGE_DIR = Path("/usr/local/lib/fulldna")
# Enough to tell versions apart; /health is public.
HASH_CHARS = 12


def _sha(path: Path) -> Optional[str]:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:HASH_CHARS]
    except OSError:
        return None


def broker_files(source_root: Path, image_dir: Path = IMAGE_DIR) -> dict:
    """Per broker: the image copy's hash, the checkout's, and whether they
    match. `match` is None where there is no image copy (development)."""
    out = {}
    for name in BROKER_NAMES:
        image = _sha(image_dir / name)
        checkout = _sha(source_root / "scripts" / name)
        out[name] = {"image": image, "checkout": checkout,
                     "match": None if image is None else image == checkout}
    return out
