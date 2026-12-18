"""An in-memory stand-in for the four email tables, for the tests.

Not a SQL engine: it recognizes the statements the mail package issues (by
their shape) and applies them to lists of dicts, with commit/rollback, a
clock the test moves, and a log of commits so a test can check ordering.
A statement it doesn't recognize raises, so a changed query fails the tests
rather than passing against a fake that ignored it.

The SQL itself is exercised against real Postgres separately (see the HUD-55
report); this is for the logic around it.
"""

from __future__ import annotations

import copy
import json
import re
from contextlib import contextmanager


class _Result:
    def __init__(self, rows):
        self._rows = rows or []
        self.rowcount = len(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeMailDB:
    def __init__(self):
        self.clock = 1_000_000.0
        self.state = {"outbox": [], "suppressions": [], "events": [], "preferences": []}
        self._committed = copy.deepcopy(self.state)
        self.log: list[str] = []
        self.statements: list[str] = []
        self.fail_on: str | None = None   # a substring: raise when a statement contains it
        self.agents: set = set()          # user ids that are agents (HUD-240)

    # ── connection protocol ──
    @contextmanager
    def connect(self):
        yield self

    def commit(self):
        self._committed = copy.deepcopy(self.state)
        self.log.append("commit")

    def rollback(self):
        self.state = copy.deepcopy(self._committed)
        self.log.append("rollback")

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        self.statements.append(q)
        if self.fail_on and self.fail_on in q:
            raise RuntimeError(f"injected failure on {self.fail_on!r}")
        p = list(params or ())
        o = self.state["outbox"]

        if q.startswith("SELECT kind FROM users WHERE id"):
            # HUD-240: enqueue refuses agents. `agents` holds the user ids a
            # test makes agents; everyone else is a person.
            return _Result([{"kind": "agent" if p[0] in self.agents else "person"}])
        if q.startswith("SELECT 1 FROM email_suppressions"):
            a = p[0]
            return _Result([{"?": 1} for s in self.state["suppressions"]
                            if s["address"] == a and (s["expires_at"] is None or s["expires_at"] > self.clock)])
        if q.startswith("SELECT 1 FROM email_preferences"):
            return _Result([{"?": 1} for s in self.state["preferences"]
                            if s["address"] == p[0] and s["category"] == p[1]])
        if q.startswith("INSERT INTO email_outbox"):
            (user_id, kind, to, frm, reply, subject, html, text, headers, dedupe, status, err) = p
            if any(r["dedupe_key"] == dedupe for r in o):
                return _Result([])
            row = dict(id=len(o) + 1, user_id=user_id, kind=kind, to_address=to, from_address=frm,
                       reply_to=reply, subject=subject, html=html, text=text,
                       headers=json.loads(headers), dedupe_key=dedupe, status=status, attempts=0,
                       next_attempt_at=self.clock, provider=None, provider_message_id=None,
                       last_error=err, updated_at=self.clock, sent_at=None, send_started_at=None,
                       created_at=self.clock)
            o.append(row)
            return _Result([{"id": row["id"]}])
        if q.startswith("UPDATE email_outbox SET status = %s, last_error = %s, provider = COALESCE"):
            status, err, prov, mid, delay, _delay, _st, rid, attempts = p
            assert "AND status = 'sending' AND attempts = %s RETURNING id" in q
            r = self._row(rid)
            if r["status"] != "sending" or r["attempts"] != attempts:
                return _Result([])
            r.update(status=status, last_error=err, updated_at=self.clock)
            r["provider"] = prov or r["provider"]
            r["provider_message_id"] = mid or r["provider_message_id"]
            if delay is not None:
                r["next_attempt_at"] = self.clock + delay
            if status == "sent":
                r["sent_at"] = self.clock
            return _Result([{"id": rid}])
        if q.startswith("INSERT INTO email_suppressions"):
            a, reason, source, days = p[0].lower(), p[1], p[2], p[3]
            expires = None if days is None else self.clock + days * 86400
            for s in self.state["suppressions"]:
                if s["address"] == a:
                    if s["reason"] != "complaint":
                        s.update(reason=reason, source=source, expires_at=expires)
                    return _Result([])
            self.state["suppressions"].append(dict(id=len(self.state["suppressions"]) + 1, address=a,
                                                   reason=reason, source=source, expires_at=expires,
                                                   created_at=self.clock))
            return _Result([])
        if q.startswith("SELECT id, kind, attempts, to_address, send_started_at FROM email_outbox"):
            age = p[0]
            return _Result([dict(r) for r in o if r["status"] == "sending"
                            and r["updated_at"] < self.clock - age])
        if q.startswith("UPDATE email_outbox SET status = 'pending', updated_at = now() WHERE id = %s"):
            r = self._row(p[0])
            if r["status"] == "sending":
                r.update(status="pending", updated_at=self.clock)
            return _Result([])
        if q.startswith("UPDATE email_outbox SET send_started_at = now()"):
            rid, attempts = p
            r = self._row(rid)
            if r["status"] == "sending" and r["attempts"] == attempts and r["send_started_at"] is None:
                r.update(send_started_at=self.clock, updated_at=self.clock)
                return _Result([{"id": rid}])
            return _Result([])
        if q.startswith("UPDATE email_outbox SET status = 'sending', attempts = attempts + 1"):
            limit = p[0]
            due = sorted([r for r in o if r["status"] == "pending" and r["next_attempt_at"] <= self.clock],
                         key=lambda r: (r["next_attempt_at"], r["id"]))[:limit]
            for r in due:
                r.update(status="sending", attempts=r["attempts"] + 1, updated_at=self.clock,
                         send_started_at=None)
            return _Result([dict(r) for r in due])
        if q.startswith("UPDATE email_outbox SET status = 'pending', attempts = GREATEST"):
            assert "AND attempts = %s" in q
            rid, attempts = p
            r = self._row(rid)
            if r["status"] == "sending" and r["attempts"] == attempts and r["send_started_at"] is None:
                r.update(status="pending", attempts=max(r["attempts"] - 1, 0))
            return _Result([])
        if q.startswith("SELECT id, status FROM email_outbox WHERE provider_message_id = %s"):
            return _Result([{"id": r["id"], "status": r["status"]} for r in o
                            if r["provider_message_id"] == p[0]])
        if q.startswith("INSERT INTO email_events"):
            outbox_id, eid, etype, rcpt, payload = p
            if any(e["provider_event_id"] == eid for e in self.state["events"]):
                return _Result([])
            ev = dict(id=len(self.state["events"]) + 1, outbox_id=outbox_id, provider_event_id=eid,
                      type=etype, recipient=rcpt, payload=json.loads(payload), received_at=self.clock)
            self.state["events"].append(ev)
            return _Result([{"id": ev["id"]}])
        if q.startswith("UPDATE email_outbox SET status = 'failed', last_error = %s"):
            self._row(p[1]).update(status="failed", last_error=p[0])
            return _Result([])
        if q.startswith("UPDATE email_outbox SET status = 'sent', sent_at = COALESCE"):
            r = self._row(p[0])
            r.update(status="sent", sent_at=r["sent_at"] or self.clock)
            return _Result([])
        # ── forget (services/mail/forget.py) ──
        if q.startswith("SELECT id FROM email_outbox WHERE to_address = %s OR"):
            a, uid = p[0], p[1]
            return _Result([{"id": r["id"]} for r in o
                            if r["to_address"] == a or (uid is not None and r["user_id"] == uid)])
        if q.startswith("DELETE FROM email_events WHERE outbox_id = ANY"):
            ids, a = set(p[0]), p[1]
            gone = [e for e in self.state["events"] if e["outbox_id"] in ids or (a and e["recipient"] == a)]
            self.state["events"] = [e for e in self.state["events"] if e not in gone]
            return _Result([{"id": e["id"]} for e in gone])
        if q.startswith("DELETE FROM email_outbox WHERE id = ANY"):
            ids = set(p[0])
            gone = [r for r in o if r["id"] in ids]
            self.state["outbox"] = [r for r in o if r["id"] not in ids]
            return _Result([{"id": r["id"]} for r in gone])
        if q.startswith("DELETE FROM email_preferences WHERE"):
            a, uid = p[0], p[2]
            prefs = self.state["preferences"]
            gone = [x for x in prefs if (a and x["address"] == a) or (uid is not None and x.get("user_id") == uid)]
            self.state["preferences"] = [x for x in prefs if x not in gone]
            return _Result([{"id": 0} for _ in gone])
        # ── retention (services/mail/retention.py) ──
        day, month = 86400, 30 * 86400
        if q.startswith("UPDATE email_outbox SET html = '', text = '', headers = '{}'::jsonb"):
            final, days = p
            hit = [r for r in o if r["status"] in final
                   and (r["sent_at"] or r["updated_at"]) < self.clock - days * day
                   and (r["html"] or r["text"] or r["headers"])]
            for r in hit:
                r.update(html="", text="", headers={})
            return _Result([{"id": r["id"]} for r in hit])
        if q.startswith("DELETE FROM email_outbox WHERE status = ANY"):
            final, months = p
            gone = [r for r in o if r["status"] in final and r["created_at"] < self.clock - months * month]
            ids = {r["id"] for r in gone}
            self.state["outbox"] = [r for r in o if r["id"] not in ids]
            for e in self.state["events"]:
                if e["outbox_id"] in ids:
                    e["outbox_id"] = None
            return _Result([{"id": i} for i in ids])
        if q.startswith("UPDATE email_events SET recipient = NULL, payload = jsonb_build_object"):
            days = p[0]
            hit = []
            for e in self.state["events"]:
                small = {"type": e["type"], "outbox_id": e["outbox_id"], "received_at": e["received_at"]}
                if e["received_at"] < self.clock - days * day and (e["recipient"] is not None
                                                                   or set(e["payload"]) - set(small)):
                    e.update(recipient=None, payload=small)
                    hit.append({"id": e["id"]})
            return _Result(hit)
        if q.startswith("DELETE FROM email_suppressions WHERE expires_at IS NOT NULL"):
            keep = [x for x in self.state["suppressions"]
                    if x["expires_at"] is None or x["expires_at"] > self.clock]
            gone = len(self.state["suppressions"]) - len(keep)
            self.state["suppressions"] = keep
            return _Result([{"id": 0}] * gone)
        raise AssertionError(f"FakeMailDB: unrecognized statement: {q[:120]}")

    def _row(self, rid):
        for r in self.state["outbox"]:
            if r["id"] == rid:
                return r
        raise AssertionError(f"no outbox row {rid}")

    # ── helpers for tests ──
    @property
    def outbox(self):
        return self.state["outbox"]

    def suppressed(self, address):
        return any(s["address"] == address for s in self.state["suppressions"])


_IDENT = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")


def template_variables(text: str) -> set[str]:
    """The $names a string.Template refers to ($$ is a literal dollar)."""
    return set(_IDENT.findall(text.replace("$$", "")))
