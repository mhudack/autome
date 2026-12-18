"""Serve the built frontend plus the public demo API, for screenshots (HUD-228).

Only two things: frontend/dist (with the SPA fallback) and the demo router,
which reads static fixtures from backend/data/demo and touches no database.
Every other /api path answers 401, so the app sees a signed-out visitor.
DATABASE_URL is forced to an unreachable address before anything imports, the
same one ./scripts/test.sh uses, so nothing here can reach a real database.

    python scripts/screenshot_server.py <port>
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ["DATABASE_URL"] = "postgresql://unused:unused@127.0.0.1:1/unused"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402

from backend.routers.demo import router as demo_router  # noqa: E402

DIST = ROOT / "frontend" / "dist"

app = FastAPI()
app.include_router(demo_router)


@app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
def signed_out(rest: str):
    return JSONResponse({"detail": "Not authenticated"}, status_code=401)


@app.get("/{rest:path}")
def spa(rest: str):
    f = (DIST / rest).resolve()
    if rest and f.is_file() and DIST in f.parents:
        return FileResponse(f)
    return FileResponse(DIST / "index.html")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 4318
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
