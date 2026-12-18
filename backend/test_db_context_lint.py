#!/usr/bin/env python3
"""The rules that keep the per-transaction person honest, checked in the source (HUD-438 a1).

`python backend/test_db_context_lint.py`. AST and text over backend/ and
mcp_server/ (tests and the import kit's fakes excluded):

  settings   `set_config` and the hh.* setting names are written only by
             backend/services/db_context.py. A session-level
             set_config(..., false) anywhere else would outlive its
             transaction (security review finding 2).
  WITH HOLD  no `withhold=True` and no `WITH HOLD`: a held cursor outlives the
             transaction it was bound in (finding 2).
  connect    `psycopg2.connect(` only where listed, each with its reason; the
             app's own connections are HHConnection.
  binding    `_bind_principal` only from the auth dependencies; the raw
             `_principal` ContextVar set only by db_context and MCP's
             set_caller_email.
  routers    `cross_user(` and `as_user(` in backend/routers only inside a
             route whose dependencies include require_operator* (finding 10).
  reasons    every cross_user(...) names a string literal registered in
             db_context.CROSS_USER_REASONS, from a call site that entry
             pins; every entry's pinned sites exist and use it.

Each rule's checker is also run on a synthetic snippet that must trip it, so
a checker that silently matches nothing fails here.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


DB_CONTEXT = "backend/services/db_context.py"

# path:function -> why it may open its own connection.
CONNECT_ALLOWED = {
    "backend/services/sql_reader.py:reader_connection":
        "logs in AS a person's reader role; row-level security, not this hook, scopes it",
    "mcp_server/dna_server.py:_connect_app":
        "the MCP tools' connection, made with connection_factory=HHConnection",
    "mcp_server/dna_server.py:_ensure_reader":
        "reader-role upkeep as the owner (CREATEROLE); HUD-438 (c) moves it to hh_admin.ensure_reader",
    "scripts/screenshot_seed.py:_refuse_unless_local":
        "screenshot seeding on a loopback-only throwaway database; refuses anything else",
    "scripts/screenshot_seed.py:seed_db":
        "screenshot seeding on a loopback-only throwaway database; refuses anything else",
    "mcp_server/dna_server.py:prepare_sql_readers":
        "reader-policy upkeep at startup, as the owner; the owner keeps DDL (HUD-438 section 1)",
}
BIND_ALLOWED = {"backend/auth/dependencies.py", DB_CONTEXT}
# maintenance() skips nothing in bound mode (it binds empty values) but it is
# the "no person, on purpose" principal; only migrations and the pool's own
# start-up may claim it.
MAINTENANCE_ALLOWED = {
    "backend/database.py",
    DB_CONTEXT,
    "backend/services/pipeline_versions.py",
    "backend/services/panel_alleles.py",
}
PRINCIPAL_SET_ALLOWED = {DB_CONTEXT, "mcp_server/dna_server.py"}
# The only places an address is bound for hh_auth, each from something signed:
# a typed address must never reach one (HUD-438). A new one is a review item.
AUTH_EMAIL_SITES = {
    "backend/auth/dependencies.py:_session_user_lookup": "payload.email",   # a verified session JWT
    "backend/auth/dependencies.py:_bearer_user_lookup": "payload.email",    # a verified bearer JWT
    "backend/routers/auth.py:callback": "google_user.email",                # Google's userinfo
    "backend/routers/waitlist.py:join_waitlist": "email",                   # from the signed waitlist token
    "backend/routers/invites.py:redeem_invite": "payload.email",            # the signed waitlist token
    "backend/services/single_user.py:ensure_account": "email",              # the operator's own config
}
# A jti after JWT verification, the Oura account after its signature: the table
# and the expression, per site, so "source" can't be asserted for anything else.
AUTH_KEY_SITES = {
    "backend/auth/token_manager.py:revoke_session": ("revoked_sessions", "payload.jti", "jwt"),
    "backend/auth/token_manager.py:validate_mcp_token": ("mcp_tokens", "payload.jti", "jwt"),
    "backend/routers/oura.py:receive_webhook": ("oura_accounts", "payload.get('user_id')", "oura_signature"),
}
# Every require_operator* route, and the reasons it holds. () means it runs as
# the operator's own person (hh_app: their rows and the team workspace). A new
# operator route fails here until someone decides which it is.
OPERATOR_ROUTE_ACCESS = {
    "backend/main.py:operator_health": (),
    "backend/routers/actions.py:extract_actions": (),
    "backend/routers/agy_login.py:agy_login_status": (),
    "backend/routers/agy_login.py:agy_login_start": (),
    "backend/routers/agy_login.py:agy_login_complete": (),
    "backend/routers/agy_login.py:agy_login_api_key": (),
    "backend/routers/agy_login.py:agy_login_disconnect": (),
    "backend/routers/agy_login.py:agy_login_test": (),
    "backend/routers/assistant.py:ask": (),
    "backend/routers/assistant.py:assistant_login_start": (),
    "backend/routers/assistant.py:assistant_login_complete": (),
    "backend/routers/assistant.py:assistant_login_status": (),
    "backend/routers/biomarkers.py:review_queue": ("op.biomarkers",),
    "backend/routers/biomarkers.py:approve_alias": ("op.biomarkers",),
    "backend/routers/costs.py:get_costs": ("op.costs",),
    "backend/routers/costs.py:start_snapshot": (),
    "backend/routers/cron_jobs.py:list_cron_jobs": (),
    "backend/routers/cron_jobs.py:update_cron_job": (),
    "backend/routers/cron_jobs.py:run_cron_job": (),
    "backend/routers/digest.py:digest_send_now": (),
    "backend/routers/email_admin.py:list_previews": (),
    "backend/routers/email_admin.py:preview": (),
    "backend/routers/genome.py:refresh_prs": (),
    "backend/routers/genome.py:refresh_density": (),
    "backend/routers/genome.py:run_prior_phenotype": (),
    "backend/routers/genome.py:run_absolute_risk": (),
    "backend/routers/genome.py:run_wgs_analyses": (),
    "backend/routers/genome.py:run_qc_now": (),
    "backend/routers/genome.py:register_reads": (),
    "backend/routers/insights.py:regenerate_insights": (),
    "backend/routers/insights.py:cancel_insights": (),
    "backend/routers/invites.py:mint_invites": ("op.invites",),
    "backend/routers/invites.py:list_invites": ("op.invites",),
    "backend/routers/invites.py:revoke_invites": ("op.invites",),
    "backend/routers/life_insights.py:cancel_life_insights": (),
    "backend/routers/life_insights.py:regenerate_life_insights": (),
    "backend/routers/oura.py:subscribe_webhooks": (),
    "backend/routers/oura.py:renew_webhooks": (),
    "backend/routers/oura.py:get_webhook_status": (),
    "backend/routers/oura.py:unsubscribe_webhooks": (),
    "backend/routers/stats.py:get_processing_status": (),
    "backend/routers/stats.py:get_query_timing": (),
    "backend/routers/support.py:inbox": ("op.support",),
    "backend/routers/support.py:operator_thread": ("op.support",),
    "backend/routers/support.py:operator_reply": ("op.support",),
    "backend/routers/support.py:operator_update": ("op.support",),
    "backend/routers/support.py:granted": ('op.support', 'op.support_granted'),
    "backend/routers/support.py:operator_attachment": ("op.support",),
    "backend/routers/upload.py:run_annotations_manual": (),
    "backend/routers/waitlist.py:list_waitlist": ("op.waitlist",),
    "backend/routers/waitlist.py:approve_waitlist": ("op.waitlist",),
    "backend/routers/waitlist.py:decline_waitlist": ("op.waitlist",),
    "backend/routers/waitlist.py:revoke_waitlist": ("op.waitlist",),
    "backend/routers/waitlist.py:list_access": ("op.waitlist",),
    "backend/routers/waitlist.py:revoke_access": ("op.waitlist",),
    "backend/routers/waitlist.py:revoke_access_email": ("op.waitlist",),
}
# Everything that starts a process or a thread in a fresh context, so with no
# person: each of these has to say who it runs for before HUD-438 (c), or be
# shown to touch no database. A new one fails here. Shrinks as they move to
# spawn(..., as_user_id=) or a job row.
UNBOUND_BACKGROUND = {
    "backend/main.py:_git": (1, "git, for /health's commit; no database"),
    "backend/routers/assistant.py:assistant_login_complete": (1, "pkill on the Fly server; no database"),
    "backend/routers/books.py:lookup_book_metadata": (1, "curl for a book page; no database"),
    "backend/routers/mcp.py:<module>": (3, "the MCP tool worker (each call runs in a copy of the caller's context via _on_tool_worker), the bounded SQL reader worker (each call runs in a copy of the caller's context via _on_sql_worker), and the bounded workout-video worker (R2 + ffmpeg only; no database)"),
    "backend/services/agy_auth.py:_run_agy": (1, "non-interactive agy CLI status/version/test check; no database"),
    "backend/services/agy_auth.py:_schedule_oauth_expiry": (1, "reaps an abandoned agy OAuth PTY session after TTL; no database"),
    "backend/services/agy_auth.py:_spawn_agy_pty": (1, "interactive agy PTY for operator SSH OAuth / logout; no database"),
    "backend/services/alphagenome.py:fetch_batch_via_uv": (1, "uv run AlphaGenome Atlas AVI runner for batch scoring; no database"),
    "backend/services/analytics.py:_ensure_worker": (1, "the PostHog sender; each batch resolves ids under analytics.resolve (_send)"),
    "backend/services/callable_blocks_store.py:query_tabix_blocks": (1, "local tabix range query over per-user bgzip index; no database"),
    "backend/services/dna_insights.py:_generate": (1, "workers of the same job, each submitted in a copy of its context (submit_inheriting)"),
    "backend/services/genome_brief.py:_run_agy": (1, "agy stream-json subprocess in isolated ephemeral HOME for Genome & Labs Brief synthesis; no database"),
    "backend/services/genome_bundle.py:prepare_bundle_callability": (2, "bgzip and tabix index build over coalesced callable blocks; no database"),
    "backend/services/imports/genome_array/reference.py:bases": (1, "samtools; no database"),
    "backend/services/insight_llm.py:ask_cli": (1, "the model CLI; no database"),
    "backend/services/life_insights.py:_spawn_generation": (1, "its own process, bound in its __main__ with as_user"),
    "backend/services/pdf_sandbox.py:_start_watchdog": (1, "kills an overrun PDF worker; no database"),
    "backend/services/supplement_images.py:safe_curl_get": (1, "curl for a supplement page/image; no database"),
    "backend/services/workout_video_reader.py:_run_bounded": (1, "local-file ffmpeg/ffprobe for keyframe extraction; no database"),
    "pipeline/ancestry_panel.py:collect_markers": (1, "command-line tools run by the pipeline; no database"),
    "pipeline/ancestry_subpops.py:_fetch_chrom": (1, "offline 1000G tabix builder for 26-pop centroids; no database"),
    "pipeline/ancestry_subpops.py:main": (1, "offline 1000G tabix builder for 26-pop centroids; no database"),
    "pipeline/clinvar_vcf.py:ensure_reference": (1, "command-line tools run by the pipeline; no database"),
    "pipeline/clinvar_vcf.py:normalize_vcf": (2, "command-line tools run by the pipeline; no database"),
    "pipeline/depth.py:compute_depth": (1, "command-line tools run by the pipeline; no database"),
    "pipeline/genome_tools.py:ensure_tools": (1, "command-line tools run by the pipeline; no database"),
    "pipeline/genome_tools.py:run": (1, "command-line tools run by the pipeline; no database"),
    "pipeline/pgsc_runner/fill_homref.py:main": (5, "command-line tools run by the pipeline; no database"),
    "pipeline/prs_reference.py:score_reference": (1, "command-line tools run by the pipeline; no database"),
}
BACKGROUND_CALLS = ("threading.Thread", "Thread", "ThreadPoolExecutor", "subprocess.Popen", "subprocess.run",
                    "subprocess.check_output", "subprocess.call", "subprocess.check_call")
BACKGROUND_FILES = ("backend/", "mcp_server/", "pipeline/")
# Each startup handler and cron route: "none" touches no database, a reason or
# "person" is how it reaches one, and "open: ..." is what isn't built yet.
BACKGROUND_ACCESS = {
    "backend/main.py:refuse_unsafe_db_role_at_boot": "maintenance",
    "backend/main.py:schedule_weather_sync": "sweep.weather, sweep.location, then as each person",
    "backend/main.py:schedule_oura_sync": "sweep.oura, then as each person",
    "backend/main.py:schedule_peloton_sync": "sweep.peloton, then as each person",
    "backend/main.py:schedule_nutrition_import_sweep": "sweep.nutrition",
    "backend/main.py:schedule_oura_webhooks": "op.oura_webhooks",
    "backend/main.py:schedule_genome_computer_poll": "sweep.genome_connect, then as each person",
    "backend/main.py:load_panel_alleles": "maintenance",
    "backend/main.py:prepare_sql_readers": "maintenance",
    "backend/main.py:schedule_account_jobs": "sweep.account, account.delete",
    "backend/main.py:reconcile_pipeline_versions": "maintenance",
    "backend/main.py:heal_dead_insights_runs": "sweep.heal_runs",
    "backend/main.py:ensure_cron_jobs": "none",
    "backend/main.py:log_config": "none",
    "backend/main.py:single_user_account": "server_config",
    "backend/routers/costs.py:cron_retention": "sweep.cost_retention",
    "backend/routers/costs.py:cron_snapshot": "costs.snapshot",
    "backend/routers/email_admin.py:_cron_caller": "none",
    "backend/routers/email_admin.py:cron_dispatch": "mail.dispatch",
    "backend/routers/email_admin.py:cron_events": "mail.events",
    "backend/routers/email_admin.py:cron_retention": "mail.retention, sweep.support_prune",
    "backend/routers/reminders.py:cron_gratitude_prompts": "sweep.gratitude, then as each person",
    "backend/routers/digest.py:cron_digest_run": "sweep.digest, then as each person",
    "backend/routers/life_insights.py:daily_life_insights": "cron.find_person, then as each person",
    "backend/routers/food_import.py:_sweep_on_startup": "sweep.nutrition",
    "backend/routers/upload.py:_sweep_blood_test_leftovers": "none",
    "backend/routers/upload_imaging.py:_log_pdf_sandbox_mode": "none",
    "backend/routers/upload.py:_fail_orphaned_jobs": "sweep.uploads",
    "backend/routers/upload.py:_delete_stranded_raw_files": "sweep.uploads",
}
# Unauthenticated routes and sweeps in routers that hold a reason because there's no person.
ROUTER_REASON_SITES = {"backend/routers/costs.py:_run_snapshot",
                       # Signed webhook resolves owner via narrow lookup, then runs as that person.
                       "backend/routers/genome_connect.py:webhook",
                       # Sweeps that live beside their routes.
                       "backend/routers/food_import.py:sweep_abandoned", "backend/routers/genome_connect.py:poll_all",
                       "backend/routers/upload.py:_fail_orphaned_jobs", "backend/routers/upload.py:_delete_stranded_raw_files"}
SETTING_RE = re.compile(r"\bset_config\b|hh\.(user_id|ops_reason|ops_subject|principal_kind|auth_key|auth_email)\b")
# Policy text reads these settings through current_setting; set_config is
# still refused there.
SETTING_READERS = {"backend/services/app_rls.py"}
HOLD_RE = re.compile(r"withhold\s*=\s*True|WITH\s+HOLD", re.I)


def sources():
    for base in ("backend", "mcp_server", "pipeline", "scripts"):
        for p in sorted((ROOT / base).rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            name = p.name
            if name.startswith("test_") or "/testing/" in rel or "/.venv/" in rel:
                continue
            yield rel, p.read_text(encoding="utf-8")


def _functions(tree):
    """(function node, enclosing function names) for every def."""
    out = []

    def walk(node, stack):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append((child, stack + [child.name]))
                walk(child, stack + [child.name])
            else:
                walk(child, stack)
    walk(tree, [])
    return out


def _call_name(call: ast.Call) -> str:
    f = call.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        base = f.value
        prefix = base.id + "." if isinstance(base, ast.Name) else ""
        return prefix + f.attr
    return ""


def _enclosing(tree):
    """call node -> innermost enclosing function name (or '<module>')."""
    where = {}
    for fn, _stack in _functions(tree):
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                where[id(node)] = fn.name   # inner defs overwrite outer: walk order is outer first
    return where


def check_settings(rel, text):
    if rel == DB_CONTEXT or "/migrations/" in rel:
        # m241's function bodies READ these settings with current_setting; no
        # migration may set_config them (checked below).
        if "/migrations/" in rel and re.search(r"\bset_config\b", text):
            return [f"{rel}: set_config in a migration"]
        return []
    pattern = re.compile(r"\bset_config\b") if rel in SETTING_READERS else SETTING_RE
    return [f"{rel}:{i}" for i, line in enumerate(text.splitlines(), 1)
            if pattern.search(line) and not line.lstrip().startswith("#")]


def _plain_reference(node) -> bool:
    """A name, a dotted name, x["k"] or x.get("k"): nothing computed."""
    if isinstance(node, ast.Name):
        return True
    if isinstance(node, ast.Attribute):
        return _plain_reference(node.value)
    if isinstance(node, ast.Subscript):
        return _plain_reference(node.value) and isinstance(node.slice, ast.Constant)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        return _plain_reference(node.func.value) and len(node.args) == 1 and isinstance(node.args[0], ast.Constant)
    return False


def check_auth_binding(rel, tree):
    """auth_bound / bind_auth_for_request: a literal source and table; an
    address, a jti and the Oura account only from their pinned site, with the
    pinned expression, and no computed value."""
    if rel == DB_CONTEXT:
        return []
    out = []
    where = _enclosing(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        if not name.endswith(("auth_bound", "bind_auth_for_request")):
            continue
        kw = {k.arg: k.value for k in node.keywords}
        site = f"{rel}:{where.get(id(node), '<module>')}"
        src = kw.get("source")
        literal = isinstance(src, ast.Constant) and isinstance(src.value, str)
        if not literal:
            out.append(f"{rel}:{node.lineno}: source must be a literal")
        key = kw.get("key")
        if key is not None and not (isinstance(key, ast.Tuple) and isinstance(key.elts[0], ast.Constant)):
            out.append(f"{rel}:{node.lineno}: key must be (\"table\", value) with a literal table")
            key = None
        if "email" in kw:
            expr = ast.unparse(kw["email"])
            if AUTH_EMAIL_SITES.get(site) != expr or not _plain_reference(kw["email"]):
                out.append(f"{rel}:{node.lineno}: binds address {expr!r} outside AUTH_EMAIL_SITES")
        if key is not None and literal and src.value in ("jwt", "oura_signature"):
            got = (key.elts[0].value, ast.unparse(key.elts[1]), src.value)
            if AUTH_KEY_SITES.get(site) != got or not _plain_reference(key.elts[1]):
                out.append(f"{rel}:{node.lineno}: {got} isn't the key pinned for this site")
    return out


def check_hold(rel, text):
    if rel == DB_CONTEXT:
        return []
    return [f"{rel}:{i}" for i, line in enumerate(text.splitlines(), 1) if HOLD_RE.search(line)]


def check_connect(rel, tree):
    bad = []
    where = _enclosing(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node) == "psycopg2.connect":
            key = f"{rel}:{where.get(id(node), '<module>')}"
            CONNECT_SEEN.add(key)
            if key not in CONNECT_ALLOWED:
                bad.append(key)
            elif key.endswith(":_connect_app") and not any(
                    k.arg == "connection_factory" for k in node.keywords):
                bad.append(f"{key} without connection_factory")
    return bad


def check_binding(rel, tree):
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name.endswith("_bind_principal") and rel not in BIND_ALLOWED:
                bad.append(f"{rel}:{node.lineno} _bind_principal")
            if (isinstance(node.func, ast.Attribute) and node.func.attr in ("set", "reset")
                    and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "_principal"
                    and rel not in PRINCIPAL_SET_ALLOWED):
                bad.append(f"{rel}:{node.lineno} _principal.{node.func.attr}")
    return bad


def check_maintenance(rel, tree):
    if rel in MAINTENANCE_ALLOWED or rel.startswith("backend/migrations/"):
        return []
    return [f"{rel}:{node.lineno} maintenance()" for node in ast.walk(tree)
            if isinstance(node, ast.Call) and _call_name(node).split(".")[-1] == "maintenance"
            and ("db_context" in _call_name(node) or _call_name(node) == "maintenance")]


_OPERATOR_DEP = r"require_operator|_operator_personal_modules"


def _operator_aliases(tree) -> set:
    """Names in this module that mean an operator dependency: an import under
    another name, `x = require_operator`, or `x = Depends(require_operator)`."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.asname and re.search(_OPERATOR_DEP, a.name):
                    names.add(a.asname)
        elif isinstance(node, ast.Assign) and re.search(_OPERATOR_DEP, ast.unparse(node.value)):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    return names


def _mentions_operator(expr, aliases) -> bool:
    text = ast.unparse(expr)
    return bool(re.search(_OPERATOR_DEP, text)) or any(re.search(rf"\b{re.escape(a)}\b", text) for a in aliases)


def _operator_route(fn, aliases=frozenset()) -> bool:
    """A route whose dependencies reach an operator check: a default, the
    Annotated form, a decorator's dependencies=, or any of those under an alias."""
    args = fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs
    exprs = list(fn.args.defaults) + [d for d in fn.args.kw_defaults if d is not None]
    exprs += [a.annotation for a in args if a.annotation is not None]
    for d in fn.decorator_list:
        if isinstance(d, ast.Call):
            exprs += [k.value for k in d.keywords if k.arg == "dependencies"]
    return any(_mentions_operator(e, aliases) for e in exprs)


def operator_routes(rel, tree):
    """{site: reasons its handler names} for each require_operator* route in this file."""
    if not (rel.startswith("backend/routers/") or rel == "backend/main.py"):
        return {}
    out = {}
    aliases = _operator_aliases(tree)
    for fn, _stack in _functions(tree):         # nested routes too
        if _operator_route(fn, aliases):
            reasons = {n.args[0].value for n in ast.walk(fn)
                       if isinstance(n, ast.Call) and _call_name(n).endswith("cross_user")
                       and n.args and isinstance(n.args[0], ast.Constant)}
            out[f"{rel}:{fn.name}"] = tuple(sorted(reasons))
    return out


_THREADISH = {"threading.Thread", "threading.Timer", "concurrent.futures.ThreadPoolExecutor",
              "concurrent.futures.ProcessPoolExecutor", "multiprocessing.Process", "multiprocessing.Pool",
              "subprocess.Popen", "subprocess.run", "subprocess.check_output", "subprocess.call",
              "subprocess.check_call", "subprocess.getoutput", "subprocess.getstatusoutput"}


def _import_map(tree) -> dict:
    """Local name -> dotted origin, so `sp.run` and a bare `Popen` read as subprocess's."""
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for a in node.names:
                out[a.asname or a.name] = f"{node.module}.{a.name}"
    return out


def _is_background(call, imports) -> bool:
    name = _call_name(call)
    if not name:
        return False
    head, _, rest = name.partition(".")
    resolved = imports.get(head, head) + (f".{rest}" if rest else "")
    return resolved in _THREADISH or name in BACKGROUND_CALLS or (not rest and head in ("Thread", "ThreadPoolExecutor"))


# Reasons that belong to the operator's own session: an MCP or connector token
# for an operator's account must not reach them.
OPERATOR_SESSION_ONLY = {"op.waitlist", "op.invites", "op.biomarkers"}


def operator_session_routes(rel, tree):
    """Sites holding one of those reasons whose route doesn't require the operator's session."""
    if not rel.startswith("backend/routers/"):
        return []
    bad = []
    for fn, _stack in _functions(tree):
        reasons = {n.args[0].value for n in ast.walk(fn)
                   if isinstance(n, ast.Call) and _call_name(n).endswith("cross_user")
                   and n.args and isinstance(n.args[0], ast.Constant)}
        if reasons & OPERATOR_SESSION_ONLY and _operator_route(fn, _operator_aliases(tree)) \
                and not re.search(r"require_operator_hidden|require_operator_personal_modules", ast.unparse(fn.args)):
            bad.append(f"{rel}:{fn.name}")
    return bad


def background_sites(rel, tree):
    """The startup handlers and cron routes in this file, and a count of its
    thread and process starts per site (one more in a listed function shows)."""
    if not rel.startswith(BACKGROUND_FILES):
        return set(), {}
    handlers, starts = set(), {}
    text = ast.unparse(tree)
    imports = _import_map(tree)
    for fn in tree.body:
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            decos = [ast.unparse(d) for d in fn.decorator_list]
            body = ast.unparse(fn)
            if any("on_event" in d and "startup" in d for d in decos) or any("/api/internal" in d for d in decos) \
                    or "_cron_caller(" in body or (decos and "CRON_TOKEN_FILE" in body) \
                    or re.search(rf"add_event_handler\('startup', {fn.name}\)", text):
                handlers.add(f"{rel}:{fn.name}")
    if rel == DB_CONTEXT:
        return handlers, starts
    inside = set()
    for fn, _stack in _functions(tree):
        counted = 0
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                inside.add(id(node))
                if _is_background(node, imports):
                    counted += 1
        # Outer and nested defs both walk an inner start; the innermost wins.
        if counted:
            starts[f"{rel}:{fn.name}"] = max(starts.get(f"{rel}:{fn.name}", 0), counted)
    # An enclosing def's walk counted its nested starts too: keep them out.
    for fn, stack in _functions(tree):
        for child, cstack in _functions(fn):
            if child is not fn and f"{rel}:{child.name}" in starts and f"{rel}:{fn.name}" in starts:
                starts[f"{rel}:{fn.name}"] -= starts[f"{rel}:{child.name}"]
    starts = {k: v for k, v in starts.items() if v > 0}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and id(node) not in inside and _is_background(node, imports):
            starts[f"{rel}:<module>"] = starts.get(f"{rel}:<module>", 0) + 1
    return handlers, starts


ROUTER_SITES_SEEN: set = set()      # filled by check_routers, for the stale check
CONNECT_SEEN: set = set()            # filled by check_connect, for the stale check


def check_routers(rel, tree):
    if not rel.startswith("backend/routers/"):
        return []
    bad = []
    aliases = _operator_aliases(tree)
    for fn, stack in _functions(tree):
        if len(stack) != 1:
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and _call_name(node).split(".")[-1] in ("cross_user", "as_user"):
                if f"{rel}:{fn.name}" in ROUTER_REASON_SITES:
                    ROUTER_SITES_SEEN.add(f"{rel}:{fn.name}")
                elif not _operator_route(fn, aliases):
                    bad.append(f"{rel}:{node.lineno} {_call_name(node)} in {fn.name}, not a require_operator* route")
    for node in tree.body:   # module level
        for sub in ast.walk(node):
            if (not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    and isinstance(sub, ast.Call) and _call_name(sub).split(".")[-1] in ("cross_user", "as_user")):
                bad.append(f"{rel}:{sub.lineno} at module level")
    return bad


def cross_user_calls(rel, tree):
    """[(site 'path:function', reason literal or None, lineno)]"""
    where = _enclosing(tree)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node).split(".")[-1] == "cross_user":
            if rel == DB_CONTEXT:
                continue
            arg = node.args[0] if node.args else None
            lit = arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else None
            out.append((f"{rel}:{where.get(id(node), '<module>')}", lit, node.lineno))
    return out


def check_reasons(calls, registry):
    bad = []
    used: dict[str, set] = {}
    for site, reason, line in calls:
        if reason is None:
            bad.append(f"{site}:{line} cross_user without a string literal")
            continue
        entry = registry.get(reason)
        if entry is None:
            bad.append(f"{site}:{line} unregistered reason {reason!r}")
            continue
        if site not in entry.sites:
            bad.append(f"{site}:{line} reason {reason!r} not pinned to this site")
        used.setdefault(reason, set()).add(site)
    for reason, entry in registry.items():
        for site in entry.sites:
            if site not in used.get(reason, set()):
                bad.append(f"{reason!r} pins {site}, which doesn't use it")
        if not entry.sites:
            bad.append(f"{reason!r} pins no call site")
    return bad


_ACCESS_WORDS = {"none", "maintenance", "server_config", "then as each person"}


def _access_ok(how: str, reasons) -> bool:
    """A BACKGROUND_ACCESS value: registered reasons and the fixed words,
    comma-separated, or an `open: ...` naming what isn't built yet."""
    if not how:
        return False
    return all(part.startswith("open:") or part in _ACCESS_WORDS or part in reasons
               for part in (p.strip() for p in how.split(",")))


_POOL_NAMES = {"get_db_context", "get_db", "get_raw_connection", "get_db_connection"}


def _backend_imports(tree) -> list:
    """(lineno, dotted module) for every import of backend, in source order."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(node.lineno, a.name) for a in node.names if a.name.split(".")[0] == "backend"]
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module and node.module.split(".")[0] == "backend":
            out += [(node.lineno, f"{node.module}.{a.name}") for a in node.names]
    return sorted(out)


def _reaches_pool(tree) -> bool:
    for _line, name in _backend_imports(tree):
        parts = name.split(".")
        if name.startswith("backend.database") or parts[-1] in _POOL_NAMES:
            return True
    return False


def _imports_owner_directly(tree) -> list:
    """Line numbers of imports of backend.db_owner, however written."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name == "backend.db_owner" for a in node.names):
            out.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "backend.db_owner" or (any(a.name == "db_owner" for a in node.names) and mod in ("backend", "")):
                out.append(node.lineno)
    return out


def _in_main_guard(tree) -> set:
    """Line numbers inside an `if __name__ == "__main__":` block."""
    lines = set()
    for node in tree.body:
        if isinstance(node, ast.If) and "__main__" in ast.unparse(node.test):
            for sub in ast.walk(node):
                if hasattr(sub, "lineno"):
                    lines.add(sub.lineno)
    return lines


def owner_import_problems(rel, tree) -> list:
    """backend.db_owner is for scripts and the pipeline's own entry points.
    Any other import of it would run the app as the owner."""
    lines = _imports_owner_directly(tree)
    if rel == "backend/db_owner.py":
        return []
    if rel.startswith(("backend/", "mcp_server/")):
        return [f"{rel}:{n}: imports backend.db_owner" for n in lines]
    if rel.startswith("pipeline/"):
        guard = _in_main_guard(tree)
        return [f"{rel}:{n}: imports backend.db_owner outside __main__" for n in lines if n not in guard]
    return []


def _script_owner_problem(rel, tree) -> Optional[str]:
    """A script that reaches the pool imports db_owner, before any other backend import."""
    if not _reaches_pool(tree):
        return None
    if rel.startswith("pipeline/") and not _in_main_guard(tree):
        return None     # a module, not an entry point
    owner = _imports_owner_directly(tree)
    if not owner:
        return f"{rel}: opens the pool without backend.db_owner"
    first = _backend_imports(tree)[0]
    if rel.startswith("scripts/") and first[0] < min(owner):
        return f"{rel}:{first[0]}: {first[1]} imported before backend.db_owner"
    return None


def _scripts_without_owner() -> list:
    out = []
    for base in ("scripts", "pipeline"):
        for p in sorted((ROOT / base).rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if p.name.startswith("test_") or p.name.startswith("screenshot"):
                continue
            problem = _script_owner_problem(rel, ast.parse(p.read_text(encoding="utf-8")))
            if problem:
                out.append(problem)
    return out


MATVIEW_READ = re.compile(r"\b(?:FROM|JOIN)\s+(user_clinvar_variants|variant_density_1mb|genome_clinvar_hits)\b", re.I)


def direct_matview_reads(rel, tree) -> list:
    """A matview named in SQL outside genome_views: hh_app has no grant on one."""
    if rel in ("backend/services/genome_views.py",) or "/migrations/" in rel or not rel.startswith(("backend/", "mcp_server/")):
        return []
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and MATVIEW_READ.search(node.value):
            out.append(f"{rel}:{node.lineno}: {MATVIEW_READ.search(node.value).group(0)}")
    return out


def _canaries():
    from backend.services import db_context as D
    t = ast.parse
    check("canary: a policy-text reader of the settings may still not set_config",
          check_settings("backend/services/app_rls.py", "x = \"SELECT set_config('hh.auth_key','k',false)\""))
    check("canary: a stray set_config trips the settings rule",
          check_settings("backend/x.py", "cur.execute(\"SELECT set_config('hh.user_id','2',false)\")"))
    check("canary: withhold=True trips the hold rule", check_hold("backend/x.py", "c.cursor('n', withhold=True)"))
    check("canary: an unlisted psycopg2.connect trips the connect rule",
          check_connect("backend/x.py", t("import psycopg2\ndef f():\n    psycopg2.connect('x')\n")))
    check("canary: _bind_principal outside auth trips the binding rule",
          check_binding("backend/routers/x.py", t("def f():\n    db_context._bind_principal(1)\n")))
    check("canary: maintenance() outside database.py and migrations trips its rule",
          check_maintenance("backend/services/x.py", t("def f():\n    with db_context.maintenance():\n        pass\n")))
    check("canary: maintenance() in a migration passes",
          not check_maintenance("backend/migrations/m999_x.py", t("def f():\n    with maintenance():\n        pass\n")))
    check("canary: as_user in a plain route trips the routers rule",
          check_routers("backend/routers/x.py", t(
              "@router.get('/x')\ndef f(user=Depends(require_auth)):\n    with as_user(2):\n        pass\n")))
    check("canary: as_user in an operator route passes the routers rule",
          not check_routers("backend/routers/x.py", t(
              "@router.get('/x')\ndef f(user=Depends(require_operator_hidden)):\n    with as_user(2):\n        pass\n")))
    reg = {"a.b": D.Reason("x", sites=frozenset({"backend/y.py:g"}))}
    check("canary: a non-literal reason, an unpinned site and an unused pin all trip the reasons rule",
          len(check_reasons([("backend/x.py:f", None, 1), ("backend/x.py:f", "a.b", 2)], reg)) == 3,
          check_reasons([("backend/x.py:f", None, 1), ("backend/x.py:f", "a.b", 2)], reg))
    check("canary: a pinned, registered literal passes",
          not check_reasons([("backend/y.py:g", "a.b", 1)], reg))


def _run() -> int:
    from backend.services import db_context as D
    _canaries()
    settings, hold, connect, binding, routers, calls, maint, auth_binds = [], [], [], [], [], [], [], []
    op_routes = {}
    bg_handlers, bg_starts = set(), {}
    session_only: list = []
    spawn_without_person: list = []
    owner_problems: list = []
    spawn_started: list = []
    matview_reads: list = []
    for rel, text in sources():
        tree = ast.parse(text, filename=rel)
        settings += check_settings(rel, text)
        hold += check_hold(rel, text)
        connect += check_connect(rel, tree)
        binding += check_binding(rel, tree)
        routers += check_routers(rel, tree)
        maint += check_maintenance(rel, tree)
        calls += cross_user_calls(rel, tree)
        auth_binds += check_auth_binding(rel, tree)
        op_routes.update(operator_routes(rel, tree))
        session_only += operator_session_routes(rel, tree)
        owner_problems += owner_import_problems(rel, tree)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "start"
                    and isinstance(node.func.value, ast.Call) and _call_name(node.func.value).endswith(("spawn", "spawn_inheriting"))):
                spawn_started.append(f"{rel}:{node.lineno}")
        matview_reads += direct_matview_reads(rel, tree)
        if rel.startswith("backend/routers/"):
            for fn, _s in _functions(tree):
                for node in ast.walk(fn):
                    if isinstance(node, ast.Call) and _call_name(node).endswith("spawn") and not any(k.arg == "as_user_id" for k in node.keywords) \
                            and f"{rel}:{fn.name}" != "backend/routers/costs.py:_start_snapshot":
                        spawn_without_person.append(f"{rel}:{fn.name}")
        handlers, starts = background_sites(rel, tree)
        bg_handlers |= handlers
        bg_starts.update(starts)
    check("every startup handler and cron route says how it reaches the database",
          bg_handlers == set(BACKGROUND_ACCESS), sorted(bg_handlers ^ set(BACKGROUND_ACCESS)))
    check("every thread and process start is on the list that only shrinks, by count per site",
          bg_starts == {k: v[0] for k, v in UNBOUND_BACKGROUND.items()},
          sorted(set(bg_starts.items()) ^ {(k, v[0]) for k, v in UNBOUND_BACKGROUND.items()}))
    check("each one says why it needs no principal", all(v[1] and "TODO" not in v[1] for v in UNBOUND_BACKGROUND.values()))
    check("waitlist, invite and biomarker routes take the operator's own session, not a token", not session_only, session_only)
    check("every script that opens the app's pool imports backend.db_owner first", not _scripts_without_owner(), _scripts_without_owner())
    def scr(code):
        return _script_owner_problem("scripts/x.py", ast.parse(code))
    check("canary: a script opening the pool without it is seen", bool(scr("from backend.database import get_db_context\n")))
    check("canary: get_db_connection counts too", bool(scr("from backend.database import get_db_connection\n")))
    check("canary: importing the pool before it is seen",
          "before" in (scr("from backend.database import get_db\nimport backend.db_owner\n") or ""))
    check("canary: the right order passes", scr("import backend.db_owner\nfrom backend.database import get_db\n") is None)
    check("canary: a script that opens no pool needs nothing", scr("import os\n") is None)
    check("canary: an app module importing it is refused", bool(owner_import_problems("backend/routers/x.py", ast.parse("from backend import db_owner\n"))))
    check("canary: a pipeline module importing it outside __main__ is refused",
          bool(owner_import_problems("pipeline/x.py", ast.parse("import backend.db_owner\n"))))
    check("canary: a pipeline entry point in __main__ is allowed",
          not owner_import_problems("pipeline/x.py", ast.parse("if __name__ == '__main__':\n    import backend.db_owner\n")))
    check("no app or library module imports backend.db_owner", not owner_problems, owner_problems)
    probe = subprocess.run([sys.executable, "-c", "import sys; sys.modules['backend.main'] = object(); import backend.db_owner"],
                           cwd=ROOT, capture_output=True, text=True, timeout=30)
    check("db_owner refuses to load when the app is loaded", probe.returncode != 0 and "backend.db_owner is for scripts" in probe.stderr, probe.stderr[-200:])
    check("no SQL reads a genome matview directly (hh_app has no grant on one)", not matview_reads, matview_reads)
    check("canary: a direct matview read is seen", bool(direct_matview_reads("backend/x.py", ast.parse("q = 'SELECT 1 FROM user_clinvar_variants WHERE a'\n"))))
    check("nothing calls .start() on what spawn returns (it already started)", not spawn_started, spawn_started)
    check("every spawn in a router names its person, or is the listed snapshot", not spawn_without_person, spawn_without_person)
    check("CONNECT_ALLOWED names only sites that connect", CONNECT_SEEN >= set(CONNECT_ALLOWED),
          sorted(set(CONNECT_ALLOWED) - CONNECT_SEEN))
    check("ROUTER_REASON_SITES names only sites that bind a reason or person",
          ROUTER_SITES_SEEN >= ROUTER_REASON_SITES, sorted(ROUTER_REASON_SITES - ROUTER_SITES_SEEN))
    for site, how in BACKGROUND_ACCESS.items():
        check(f"BACKGROUND_ACCESS {site} is a known access", _access_ok(how, D.CROSS_USER_REASONS), how)
    for label, code, expect in (
            ("a new thread start", "def f():\n    threading.Thread(target=g).start()\n", {"backend/x.py:f": 1}),
            ("a Timer", "from threading import Timer\ndef f():\n    Timer(5, g).start()\n", {"backend/x.py:f": 1}),
            ("an aliased subprocess", "import subprocess as sp\ndef f():\n    sp.run(['x'])\n", {"backend/x.py:f": 1}),
            ("a bare Popen", "from subprocess import Popen\ndef f():\n    Popen(['x'])\n", {"backend/x.py:f": 1}),
            ("multiprocessing", "import multiprocessing as mp\ndef f():\n    mp.Process(target=g).start()\n", {"backend/x.py:f": 1}),
            ("a module-level thread", "import threading\nthreading.Thread(target=g).start()\n", {"backend/x.py:<module>": 1}),
            ("a second thread in one function", "import threading\ndef f():\n    threading.Thread(target=g).start()\n    threading.Thread(target=h).start()\n", {"backend/x.py:f": 2}),
            ("a nested start, once", "import threading\ndef f():\n    def g():\n        threading.Thread(target=h).start()\n    g()\n", {"backend/x.py:g": 1})):
        _h, seen = background_sites("backend/x.py", ast.parse(code))
        check(f"canary: {label} is seen", seen == expect, seen)
    for label, code in (
            ("decorator dependencies=", "@router.get('/x', dependencies=[Depends(require_operator)])\ndef f():\n    with cross_user('op.x'):\n        pass\n"),
            ("Annotated", "def f(u: Annotated[User, Depends(require_operator_hidden)]):\n    with cross_user('op.x'):\n        pass\n"),
            ("an aliased Depends", "Op = Depends(require_operator)\ndef f(u=Op):\n    with cross_user('op.x'):\n        pass\n"),
            ("an imported alias", "from a import require_operator as gate\ndef f(u=Depends(gate)):\n    with cross_user('op.x'):\n        pass\n"),
            ("a nested route", "def make():\n    @router.get('/x')\n    def f(u=Depends(require_operator)):\n        with cross_user('op.x'):\n            pass\n")):
        got = operator_routes("backend/routers/x.py", ast.parse(code))
        check(f"canary: an operator route via {label} is found", got == {"backend/routers/x.py:f": ("op.x",)}, got)
    check("canary: a free-text access is refused", not _access_ok("reads everything it needs", D.CROSS_USER_REASONS))
    check("canary: an unregistered reason is refused", not _access_ok("sweep.nope, then as each person", D.CROSS_USER_REASONS))
    undeclared = sorted(set(op_routes) - set(OPERATOR_ROUTE_ACCESS))
    stale = sorted(set(OPERATOR_ROUTE_ACCESS) - set(op_routes))
    wrong = sorted(k for k in set(op_routes) & set(OPERATOR_ROUTE_ACCESS) if op_routes[k] != OPERATOR_ROUTE_ACCESS[k])
    canary = operator_routes("backend/routers/x.py", ast.parse(
        "@router.get('/x')\ndef f(user=Depends(require_operator)):\n    with cross_user('op.x'):\n        pass\n"))
    check("canary: the operator-route scan finds a route and its reason", canary == {"backend/routers/x.py:f": ("op.x",)}, canary)
    check("every operator route has declared how it reaches the database", not undeclared, undeclared)
    check("OPERATOR_ROUTE_ACCESS names only routes that exist", not stale, stale)
    check("and each one's reasons are the ones its handler holds", not wrong, wrong)
    check("hh_auth bindings: literal source and table, addresses only from the pinned sites", not auth_binds, auth_binds)
    check("canary: the right site with a different expression is refused", check_auth_binding(
        "backend/routers/auth.py", ast.parse("def callback(body):\n    bind_auth_for_request(email=body.email, source='google_callback')\n")))
    check("canary: a jti bound from another site or value is refused", check_auth_binding(
        "backend/x.py", ast.parse("def f(body):\n    auth_bound(key=('mcp_tokens', body.jti), source='jwt')\n")))
    check("canary: a computed value is refused even at a pinned site", check_auth_binding(
        "backend/auth/token_manager.py", ast.parse("def revoke_session(p):\n    auth_bound(key=('revoked_sessions', f(p)), source='jwt')\n")))
    check("canary: a typed address bound elsewhere is refused", check_auth_binding("backend/x.py", ast.parse(
        "def f(body):\n    with auth_bound(email=body.email, source='jwt'):\n        pass\n")))
    check("set_config and the hh.* settings are written only by db_context", not settings, settings)
    check("no WITH HOLD cursor anywhere", not hold, hold)
    check("psycopg2.connect only where listed (and the app's with HHConnection)", not connect, connect)
    check("the principal is bound only by auth, set only by db_context and MCP", not binding, binding)
    check("cross_user / as_user in routers only on require_operator* routes", not routers, routers)
    check("maintenance() only in database.py and migrations", not maint, maint)
    reasons = check_reasons(calls, D.CROSS_USER_REASONS)
    check("every cross_user reason is a registered literal, pinned both ways", not reasons, reasons)
    for reason, entry in D.CROSS_USER_REASONS.items():
        check(f"reason {reason!r} matches the pattern", bool(D.REASON_RE.match(reason)))
        check(f"reason {reason!r} lists what it writes as a set of table names",
              all(re.match(r"^[a-z_][a-z0-9_]*$", t) for t in entry.writes))
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
