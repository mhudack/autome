"""The import test kit (HUD-63; spec docs/plans/hud-29-array-import.md §6).

    from backend.testing.importkit import ImporterSpec, run_suite

See README.md in this directory for how an importer plugs in.
"""

from . import bootstrap  # noqa: F401 — first: sys.path, env, network and DB guards
from .runner import ImporterSpec, Report, run_suite  # noqa: E402

__all__ = ["ImporterSpec", "Report", "run_suite"]
