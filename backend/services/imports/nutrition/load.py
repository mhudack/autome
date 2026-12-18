"""Writing a parsed nutrition export (spec §3, N-R3).

One transaction under a per-person advisory lock:

  1. the same file already imported by this person → WouldOverwrite
     ("Already imported."), nothing written
  2. the window is every calendar day from the file's first dated day to its
     last; on each, this source's rows and day records are replaced, so a
     day emptied in the app is emptied here
  3. one owner per day: a window day that has rows from another source
     (`fulldna` or another app) and that this source doesn't already own is
     a conflict. Conflicts are skipped (`conflict_skipped`) unless
     `ctx.options["choices"][day] == "alongside"`. A `fulldna` row is never
     changed or deleted
  4. rows are inserted with `import_id`, `source_key`, `granularity`,
     `servings = 1`; `created_at` is the row's local time on its diary day,
     converted through the person's timezone history (the `wall_time`
     provider), never the import time
  5. `nutrition_import_days` records the owner of every stored day

Deleting imported rows writes no `food_log_deletions` tombstone: they were
never exported to Apple Health (`/food/export/nutrition` sends `fulldna`
rows only).

`conn` is a raw psycopg2 connection (or the import kit's FakeConn); None
takes one from the pool. Options: `import_id` (the job's
`nutrition_imports` row, created when absent), `choices`, `log`.
Providers: `wall_time(log_date: str, "HH:MM") -> naive UTC datetime`
(default: the wall time read as UTC).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Optional

from ..contract import ImportContext, ImportSummary, ParseResult, WouldOverwrite

LOCK_NAMESPACE = 27_027          # pg_advisory_xact_lock(namespace, user_id)
ALREADY_IMPORTED = "Already imported."
BATCH = 1000

COLUMNS = ("user_id", "source", "import_id", "source_key", "source_meal", "granularity", "log_date",
           "meal", "food_name", "servings", "calories", "protein", "carbs", "fat", "fiber", "sugar",
           "sodium", "caffeine", "alcohol_drinks", "created_at")
RANK = {"entry": 0, "meal": 1, "day": 2}


def _day(v) -> str:
    return v.isoformat()[:10] if isinstance(v, (date, datetime)) else str(v)[:10]


def _days(lo: str, hi: str) -> list:
    a, b = date.fromisoformat(lo[:10]), date.fromisoformat(hi[:10])
    return [(a + timedelta(days=i)).isoformat() for i in range((b - a).days + 1)]


def _default_wall_time(log_date: str, hhmm: str) -> datetime:
    return datetime.fromisoformat(f"{log_date}T{hhmm}:00")


def production_wall_time(user_id: int):
    """`wall_time` for production: `utils.day.wall_time_to_utc` on its own
    connection, memoized per (day, time), so a year of imports costs one
    lookup per distinct time, not per row. Runs before the load's
    transaction opens, so its error recovery can't roll the import back."""
    from datetime import time as dtime
    cache: dict = {}

    def wall(log_date: str, hhmm: str) -> datetime:
        k = (log_date, hhmm)
        if k not in cache:
            from ....database import get_db_context
            from ....utils.day import wall_time_to_utc
            hh, mm = (int(x) for x in hhmm.split(":"))
            with get_db_context() as c:
                cache[k] = wall_time_to_utc(c, user_id, log_date, dtime(hour=hh, minute=mm))
        return cache[k]
    return wall


def _rows(cur) -> list:
    rows = cur.fetchall() or []
    cols = [d[0] for d in (cur.description or [])]
    out = []
    for r in rows:
        if isinstance(r, dict):
            out.append(r)
        else:
            out.append(dict(zip(cols, r)))
    return out


def load(conn, result: ParseResult, ctx: ImportContext) -> ImportSummary:
    user_id = int(ctx.user_id)
    opts = ctx.options or {}
    log = opts.get("log") or (lambda _m: None)
    choices = {str(k)[:10]: v for k, v in (opts.get("choices") or {}).items()}
    s = result.summary
    d = s.detected or {}
    vendor = d.get("vendor")
    records = [r for r in result.records if r.table == "food_log"]
    for r in records:
        if int(r.values["user_id"]) != user_id:
            raise ValueError("a parsed record belongs to a different person than the import")
        if r.values["source"] != vendor:
            raise ValueError("a parsed record has a different source than the file")
    if vendor is None:
        raise ValueError("parse result names no vendor")

    # Timestamps first, outside the transaction (the provider may read the
    # database on a connection of its own).
    wall = (ctx.providers or {}).get("wall_time") or _default_wall_time
    created = [wall(r.values["log_date"], r.values["local_time"]) for r in records]

    window_from, window_to = d.get("date_from"), d.get("date_to")
    if records and not (window_from and window_to):
        window_from = min(r.values["log_date"] for r in records)
        window_to = max(r.values["log_date"] for r in records)

    owned_conn = conn is None
    if owned_conn:
        from ....database import get_raw_connection
        conn = get_raw_connection()
    out = ImportSummary(parsed=s.parsed, stored=0, skipped=dict(s.skipped), warnings=list(s.warnings),
                        detected=dict(d))
    try:
        cur = conn.cursor()
        cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_NAMESPACE, user_id))
        sha = d.get("file_sha256")
        if sha:
            cur.execute("SELECT id FROM nutrition_imports WHERE user_id = %s AND file_sha256 = %s "
                        "AND status = %s", (user_id, sha, "done"))
            if cur.fetchall():
                raise WouldOverwrite(ALREADY_IMPORTED)

        owned_days: set = set()
        others: dict = {}            # day → kcal from other sources
        if window_from:
            cur.execute("SELECT log_date, granularity FROM nutrition_import_days WHERE user_id = %s "
                        "AND source = %s AND log_date >= %s AND log_date <= %s",
                        (user_id, vendor, window_from, window_to))
            owned_gran = {_day(r["log_date"]): r.get("granularity") for r in _rows(cur)}
            owned_days = set(owned_gran)
            cur.execute("SELECT log_date, source, calories, servings FROM food_log WHERE user_id = %s "
                        "AND log_date >= %s AND log_date <= %s", (user_id, window_from, window_to))
            for r in _rows(cur):
                src = r.get("source") or "fulldna"
                if src == vendor:
                    continue
                k = _day(r["log_date"])
                kcal = (float(r["calories"]) * float(r.get("servings") or 1)) if r.get("calories") is not None else 0.0
                others[k] = others.get(k, 0.0) + kcal

        file_days = sorted({r.values["log_date"] for r in records})
        # Entries win across imports too (§3): a day this source already
        # holds at a finer level keeps it, and this file's coarser rows for
        # that day are superseded rather than replacing it.
        incoming = {}
        for r in records:
            g = r.values["granularity"]
            if r.values["log_date"] not in incoming or RANK[g] < RANK[incoming[r.values["log_date"]]]:
                incoming[r.values["log_date"]] = g
        protected = {x for x, g in incoming.items()
                     if owned_gran.get(x) in RANK and RANK[owned_gran[x]] < RANK[g]}
        replace_days = [x for x in _days(window_from, window_to) if x not in protected] if window_from else []
        conflicts = [x for x in file_days if x in others and x not in owned_days]
        skip_days = {x for x in conflicts if choices.get(x) != "alongside"}

        import_id = opts.get("import_id")
        if import_id is None:
            cur.execute("INSERT INTO nutrition_imports (user_id, vendor, container, file_sha256, status) "
                        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                        (user_id, vendor, d.get("container") or "csv", sha, "importing"))
            import_id = _rows(cur)[0]["id"]

        removed = 0
        if window_from and not protected:
            cur.execute("DELETE FROM food_log WHERE user_id = %s AND source = %s AND log_date >= %s "
                        "AND log_date <= %s", (user_id, vendor, window_from, window_to))
            removed = cur.rowcount if isinstance(cur.rowcount, int) and cur.rowcount > 0 else 0
            cur.execute("DELETE FROM nutrition_import_days WHERE user_id = %s AND source = %s "
                        "AND log_date >= %s AND log_date <= %s", (user_id, vendor, window_from, window_to))
        elif replace_days:
            days = [date.fromisoformat(x) for x in replace_days]
            cur.execute("DELETE FROM food_log WHERE user_id = %s AND source = %s AND log_date = ANY(%s)",
                        (user_id, vendor, days))
            removed = cur.rowcount if isinstance(cur.rowcount, int) and cur.rowcount > 0 else 0
            cur.execute("DELETE FROM nutrition_import_days WHERE user_id = %s AND source = %s "
                        "AND log_date = ANY(%s)", (user_id, vendor, days))

        rows, day_gran = [], {}
        skipped_conflict = superseded = 0
        for r, at in zip(records, created):
            v = r.values
            if v["log_date"] in protected:
                superseded += 1
                continue
            if v["log_date"] in skip_days:
                skipped_conflict += 1
                continue
            rows.append(tuple([user_id, vendor, import_id, v["source_key"], v.get("source_meal"),
                               v["granularity"], v["log_date"], v["meal"], v["food_name"], 1.0,
                               v.get("calories"), v.get("protein"), v.get("carbs"), v.get("fat"),
                               v.get("fiber"), v.get("sugar"), v.get("sodium"), v.get("caffeine"),
                               v.get("alcohol_drinks"), at]))
            g = day_gran.get(v["log_date"])
            if g is None or RANK[v["granularity"]] < RANK[g]:
                day_gran[v["log_date"]] = v["granularity"]
        sql = f"INSERT INTO food_log ({', '.join(COLUMNS)}) VALUES %s"
        from psycopg2.extras import execute_values
        for i in range(0, len(rows), BATCH):
            execute_values(cur, sql, rows[i:i + BATCH], page_size=BATCH)

        completed = d.get("day_completed") or {}
        rec = d.get("recorded") or {}
        day_rows = [(user_id, vendor, day, import_id, g, completed.get(day), bool(rec.get("caffeine")),
                     bool(rec.get("alcohol"))) for day, g in sorted(day_gran.items())]
        if day_rows:
            execute_values(cur, "INSERT INTO nutrition_import_days (user_id, source, log_date, import_id, "
                                "granularity, completed, caffeine_recorded, alcohol_recorded) VALUES %s",
                           day_rows, page_size=BATCH)

        if skipped_conflict:
            out.skip("conflict_skipped", skipped_conflict)
        if superseded:
            out.skip("superseded", superseded)
        out.stored = len(rows)
        days_imported = len(day_gran)
        cur.execute(
            "UPDATE nutrition_imports SET vendor = %s, container = %s, file_sha256 = %s, date_from = %s, "
            "date_to = %s, days_imported = %s, days_skipped_conflict = %s, rows_stored = %s, "
            "skipped = %s, status = %s WHERE id = %s AND user_id = %s",
            (vendor, d.get("container") or "csv", sha, window_from, window_to, days_imported,
             len(skip_days), len(rows), _json(out.skipped), "done", import_id, user_id))
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        if owned_conn:
            from ....database import return_raw_connection
            return_raw_connection(conn)

    out.detected.update({"import_id": import_id, "days_imported": days_imported,
                         "days_skipped_conflict": len(skip_days), "rows_replaced": removed,
                         "conflict_days": sorted(conflicts)})
    log(f"stored {len(rows)} rows over {days_imported} days; {len(skip_days)} conflict days skipped")
    return out


def _json(v) -> str:
    import json
    return json.dumps(v, sort_keys=True)


def conflicts_for(conn, user_id: int, result: ParseResult) -> list:
    """The preview's conflict list: [{date, existing_kcal, file_kcal}] for
    each file day that another source already has and this source doesn't
    own. Read-only; `conn` is the app's (`?`-placeholder) connection."""
    d = result.summary.detected or {}
    vendor = d.get("vendor")
    lo, hi = d.get("date_from"), d.get("date_to")
    if not (vendor and lo and hi):
        return []
    owned = {_day(r["log_date"]) for r in conn.execute(
        "SELECT log_date FROM nutrition_import_days WHERE user_id = ? AND source = ? "
        "AND log_date >= ? AND log_date <= ?", (user_id, vendor, lo, hi)).fetchall()}
    others: dict = {}
    sources: dict = {}
    for r in conn.execute(
            "SELECT log_date, source, SUM(COALESCE(calories, 0) * COALESCE(servings, 1)) AS kcal "
            "FROM food_log WHERE user_id = ? AND source <> ? AND log_date >= ? AND log_date <= ? "
            "GROUP BY log_date, source", (user_id, vendor, lo, hi)).fetchall():
        k = _day(r["log_date"])
        others[k] = others.get(k, 0.0) + float(r["kcal"] or 0)
        sources.setdefault(k, set()).add(r["source"] or "fulldna")
    file_kcal: dict = {}
    for rec in result.records:
        v = rec.values
        file_kcal[v["log_date"]] = file_kcal.get(v["log_date"], 0.0) + float(v.get("calories") or 0)
    return [{"date": day, "existing_kcal": round(others[day]), "file_kcal": round(file_kcal[day]),
             "existing_sources": sorted(sources.get(day, ()))}
            for day in sorted(file_kcal) if day in others and day not in owned]


class Locked(Exception):
    """The person's import lock is held (an import is loading). Callers
    answer "busy" at once rather than wait on the lock with a pool thread."""


def delete_import(conn, user_id: int, import_id: int) -> Optional[dict]:
    """Remove exactly one import's rows and day records (§3 Undo). No
    tombstones. Only a finished (`done`) import can be deleted, under the
    per-person advisory lock. Returns counts, or None when the import isn't
    this person's or isn't done. `conn` is the app's (`?`-placeholder) connection; the caller
    commits."""
    # The same per-person lock a load holds (S4): a delete can't interleave
    # with an import rewriting the same days.
    got = conn.execute("SELECT pg_try_advisory_xact_lock(?, ?) AS ok",
                       (LOCK_NAMESPACE, int(user_id))).fetchone()
    if not got or not got["ok"]:
        raise Locked()
    row = conn.execute("SELECT id, status FROM nutrition_imports WHERE id = ? AND user_id = ?",
                       (import_id, user_id)).fetchone()
    if not row or row["status"] != "done":
        return None
    rows = conn.execute("DELETE FROM food_log WHERE user_id = ? AND import_id = ? RETURNING id",
                        (user_id, import_id)).fetchall()
    days = conn.execute("DELETE FROM nutrition_import_days WHERE user_id = ? AND import_id = ? "
                        "RETURNING log_date", (user_id, import_id)).fetchall()
    conn.execute("UPDATE nutrition_imports SET status = 'deleted' WHERE id = ? AND user_id = ?",
                 (import_id, user_id))
    return {"rows_deleted": len(rows), "days_deleted": len(days)}
