"""Run this process as the schema owner (HUD-438, design section 4).

The app's request and job paths connect as the runtime roles once HH_DB_ROLE
is `app`. A one-off script or the data pipeline isn't one of those: it does
what no role the app holds may do, so it connects as the owner, with no
principal to bind. Import this before anything that opens the pool.
"""
import os
import sys

if "backend.main" in sys.modules:
    raise RuntimeError("backend.db_owner is for scripts: the app must never run as the owner by importing it")
_db = sys.modules.get("backend.database")
if _db is not None and getattr(_db, "_pool", None) is not None:
    raise RuntimeError("import backend.db_owner before the pool opens")
os.environ["HH_DB_ROLE"] = "owner"
os.environ["HH_DB_CONTEXT"] = "shadow"
os.environ.pop("HH_DB_CONTEXT_STRICT", None)
_ctx = sys.modules.get("backend.services.db_context")
if _ctx is not None:                # already read its mode at import
    _ctx.configure(mode="shadow", strict=False)
