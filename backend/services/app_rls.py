"""Row-level security for the app's own roles: hh_app, hh_ops and hh_auth (HUD-438 a2).

`sql_reader` polices the per-person SQL readers. This polices the roles the
app itself will connect as at HUD-438 (c) (docs/design/hud-438-app-rls.md,
3.1). Until then the app connects as the owner, which bypasses every policy,
so nothing here changes what a query returns: it puts the policies and grants
in place and keeps them right, so the flip only changes the login.

What it wants, per table, from dna_server's lists and the catalog:

  owned          every plain table with a user_id (credential tables too):
                 `hh_app_own_rows FOR ALL TO hh_app USING (user_id = me)
                 WITH CHECK (user_id = me)`, DML for hh_app.
  users          the same policy keyed on `id`. SELECT, and UPDATE of only
                 the columns the app writes (USERS_UPDATE_COLUMNS), never id,
                 kind, slug, email or analytics_id (a1/a2 review: a person
                 could set their own kind to 'agent'). Sign-up goes through
                 hh_auth, deletion through ops.
  parent-owned   `<key> IN (SELECT id FROM <parent> WHERE user_id = me)`,
                 USING and WITH CHECK, so a child can't be attached to
                 someone else's parent either.
  team           the team workspace (TEAM_TABLES, security design finding
                 14): `hh_app_team`, open only to a request whose bound
                 principal is an agent or the operator (TEAM; the principal's
                 kind from db_context, not users.kind). A person's request
                 sees none of it.
  shared         reference data (dna_server's shared list and
                 APP_SHARED_EXTRA): SELECT, no policy; more only where
                 APP_WRITES_SHARED says.
  carried        reference data readers see only for their own variants
                 (snpedia_annotations, gnomad_frequencies, alphamissense_scores,
                 alphagenome_avi_scores):
                 RLS required. hh_app reads the whole table through its own
                 policy: the rows are the same for everyone, and the join to
                 the person's own variants is what makes them personal.
  views          views the app reads (APP_VIEWS): SELECT. They are
                 security_invoker (m244), so the base tables' policies apply.
  hh_ops         `hh_ops_all FOR SELECT TO hh_ops USING (one of the reads_all reasons)` on
                 every policed table but the credential ones, SELECT on the
                 shared ones; no reason is marked reads_all today. Each
                 registered reason gets exactly what OPS_SPEC lists, through
                 `hh_ops_scoped`, and some of those write.
  nothing        anything else (matviews, the migration undo logs in
                 APP_EXEMPT, auth and operator tables without a user_id):
                 no grant, so "permission denied".

Each policy's comment carries a marker: a hash of the USING and WITH CHECK
text it was made from and of the expressions Postgres stored. A policy
edited by hand, or recreated WITH CHECK (true), no longer matches.

  hh_auth        `hh_auth_keyed FOR ALL TO hh_auth` on the tables in AUTH_SPEC:
                 a row is reachable only when it matches the credential the
                 transaction presented, through `hh.auth_email` (an address)
                 or `hh.auth_key` (a token, code or client id). Grants are per
                 column, so a credential lookup never reads a token it wasn't
                 handed, and UPDATE never covers an owner column. Inert until
                 HUD-438 (b) moves the callers: the app still connects as the
                 owner, and nothing logs in as hh_auth.

Upkeep (`ensure`) runs as the owner at startup, next to sql_reader's. It
alters only what differs, one table per transaction under a lock timeout,
and reports what it couldn't change; the catalog check (rls_catalog) is what
says whether the result is right.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

logger = logging.getLogger(__name__)

APP, OPS, AUTH = "hh_app", "hh_ops", "hh_auth"
RUNTIME_ROLES = (APP, AUTH, OPS)

ME = "(SELECT public.hh_app_user_id())"
KIND = "(SELECT public.hh_principal_kind())"
REASON = "(SELECT public.hh_ops_reason())"
OWN = f"user_id = {ME}"
OWN_USERS = f"id = {ME}"
TEAM = f"{KIND} = ANY (ARRAY['agent'::text, 'operator'::text])"


# A person's live grant, for a reads_subject reason. An uncorrelated subquery,
# so Postgres runs it once per query; it reads support_grants under hh_ops's
# own policy there, which is why the table's own hh_ops_all can't use it.
LIVE_GRANT = ("EXISTS (SELECT 1 FROM public.support_grants g WHERE g.user_id = "
              "(SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', true), '')::integer) "
              "AND g.revoked_at IS NULL AND g.expires_at > pg_catalog.now())")


def ops_all_using(owner: Optional[str] = None, live: bool = True) -> str:
    """hh_ops_all's USING: the reasons that really read across people
    (`Reason.reads_all`), none today. `owner` is the expression tying a row to
    hh.ops_subject: with it, a `reads_subject` reason reads that one person's
    rows, nobody else's, and only while that person has a live grant.
    `live=False` on support_grants itself: the condition reads that table,
    so its own policy can't, or Postgres reports infinite recursion."""
    from .db_context import CROSS_USER_REASONS
    names = sorted(n for n, r in CROSS_USER_REASONS.items() if r.reads_all)
    array = f"ARRAY[{', '.join(repr(n) + '::text' for n in names)}]" if names else "ARRAY[]::text[]"
    base = f"{REASON} = ANY ({array})"
    if owner is None:
        return base
    out = base
    for needs_grant in (False, True):
        names = sorted(n for n, r in CROSS_USER_REASONS.items() if r.reads_subject and r.live_grant == needs_grant)
        if names:
            arr = f"ARRAY[{', '.join(repr(n) + '::text' for n in names)}]"
            grant = f" AND {LIVE_GRANT}" if needs_grant and live else ""
            out = f"({out}) OR ({REASON} = ANY ({arr}) AND {owner}{grant})"
    return out



P_OWN = "hh_app_own_rows"
P_TEAM = "hh_app_team"
P_OPS = "hh_ops_all"
P_OPS_SCOPED = "hh_ops_scoped"      # replaced by the per-command four below; kept so upkeep drops it
P_OPS_SELECT, P_OPS_INSERT = "hh_ops_scoped_select", "hh_ops_scoped_insert"
P_OPS_UPDATE, P_OPS_DELETE = "hh_ops_scoped_update", "hh_ops_scoped_delete"
P_AUTH = "hh_auth_keyed"
P_AUTH_UPDATE = "hh_auth_keyed_update"
P_AUTH_INVITE = "hh_auth_invite_insert"
P_APP_ADDRESS = "hh_app_own_address"
P_APP_INVITER = "hh_app_inviter"
P_APP_PRINCIPALS = "hh_app_principals"
P_APP_CARRIED = "hh_app_reference"
P_APP_CARRIED_INSERT = "hh_app_reference_insert"
P_APP_TEAM_WIKI_READ, P_APP_TEAM_WIKI_WRITE = "hh_app_team_wiki_read", "hh_app_team_wiki_write"
# Every policy name this module makes, and the one role each may name.
AUDIENCE = {P_APP_CARRIED_INSERT: APP, P_OWN: APP, P_TEAM: APP, P_APP_ADDRESS: APP, P_APP_INVITER: APP, P_APP_PRINCIPALS: APP, P_APP_CARRIED: APP, P_APP_TEAM_WIKI_READ: APP,
            P_APP_TEAM_WIKI_WRITE: APP, P_OPS: OPS, P_OPS_SCOPED: OPS,
            P_OPS_SELECT: OPS, P_OPS_INSERT: OPS, P_OPS_UPDATE: OPS, P_OPS_DELETE: OPS,
            P_AUTH: AUTH, P_AUTH_UPDATE: AUTH, P_AUTH_INVITE: AUTH}

DML = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})
READ = frozenset({"SELECT"})

# The team workspace: agents' and the operator's, no person's rows.
TEAM_TABLES = frozenset({
    "tasks", "task_comments", "task_label_links", "task_labels", "task_projects",
})

# Reference data the app reads that dna_server's SQL-tool lists don't name
# (the SQL tool refuses them, the app's own code reads them).
APP_SHARED_EXTRA = frozenset({
    "genotype_annotations", "geocode_cache",
    "pgs_catalog_pulls", "pgs_catalog_scores", "pgs_override_gaps", "pgs_overrides",
    "pgs_reference_distributions",
})
# Shared tables the app writes at request time, and exactly what it may do
# there. HUD-438 (b) completes this from the hh_app pass of the isolation
# test. geocode_cache is a ~1 km grid of places people have been: the app
# reads a cell and inserts a missing one (ON CONFLICT DO NOTHING,
# services/location.py), so no UPDATE and no DELETE.
APP_WRITES_SHARED = {"geocode_cache": frozenset({"SELECT", "INSERT"}),
                     # A public frequency keyed by the variant, cached insert-only on a
                     # person's lookup (ON CONFLICT DO NOTHING). Carried, so it has RLS.
                     "gnomad_frequencies": frozenset({"SELECT", "INSERT"}),
                     # AlphaGenome AVI research scores keyed by variant, cached insert-only
                     # on a lookup or batch seed (ON CONFLICT DO NOTHING). Carried, so it has RLS.
                     "alphagenome_avi_scores": frozenset({"SELECT", "INSERT"})}
# The only columns of users the app updates (services/activation.py).
USERS_UPDATE_COLUMNS = frozenset({"activated_at", "activation_sources", "activation_client"})
APP_VIEWS = frozenset({"user_clinvar_rsid_decoys", "pgs_selected"})
# Materialized views have no RLS. These are hh_app's only way in: security-barrier
# views (m245) that run as their owner and return the bound person's rows. The
# code reads them only when bound to a role (genome_views._own); the owner in
# shadow mode goes on reading the matview.
APP_MATVIEW_VIEWS = {"user_clinvar_variants_own": "user_clinvar_variants",
                     "variant_density_1mb_own": "variant_density_1mb"}

# Tables with a user_id the app's roles get nothing on, each with its reason.
_UNDO = "a migration's undo log (copies of people's rows); read by hand as the owner, never by the app"
APP_EXEMPT: dict[str, str] = {
    "dedupe_log_m213": _UNDO,
    "exercise_rename_log_m217": _UNDO,
    "food_log_alcohol_fix_m238": _UNDO,
}

# Credentials and sign-in state: the person's own rows for hh_app (a
# settings page lists them), nothing for hh_ops until a reason writes them.
CREDENTIAL_TABLES = frozenset({
    "user_sessions", "revoked_sessions", "user_identities", "mcp_tokens", "oauth_tokens",
    "oauth_clients", "oauth_states", "oauth_refresh_tokens", "oauth_authorization_codes",
    "oauth_client_consents", "push_device_tokens",
    "web_push_subscriptions",
})

# hh_auth: what a credential lookup may reach before a person is known
# (design 3.4). `hh.auth_email` is an address. `hh.auth_key` is `<table>:<value>`
# (db_context.auth_bound writes it), so a value presented for one table never
# matches a column of another. A transaction can hold both: joining the
# waitlist spends a token and writes the address's row together. An unset,
# empty or other-table setting matches nothing.
AUTH_EMAIL = "(SELECT NULLIF(pg_catalog.current_setting('hh.auth_email', true), ''))"


def _key(table: str) -> str:
    """The value of hh.auth_key if it was presented for `table`, else NULL."""
    n = len(table) + 2
    return (f"(SELECT pg_catalog.substr(k.v, {n}) FROM (SELECT pg_catalog.current_setting('hh.auth_key', true) AS v) k "
            f"WHERE pg_catalog.left(k.v, {n - 1}) = '{table}:' AND pg_catalog.length(k.v) >= {n})")


_BY_EMAIL = f"lower(email) = {AUTH_EMAIL}"
_BY_ADDRESS = f"address = {AUTH_EMAIL}"


@dataclass(frozen=True)
class AuthSpec:
    using: str
    check: str
    select: frozenset
    insert: frozenset = frozenset()
    update: frozenset = frozenset()
    delete: bool = False
    # An INSERT policy of its own: this WITH CHECK, and the row's other
    # commands split out so the general key can't also authorize an insert.
    insert_check: Optional[str] = None


def _keyed(col: str, table: str) -> str:
    return f"{col} = {_key(table)}"


def _f(*names: str) -> frozenset:
    return frozenset(names)


# A users row is reachable through its own address, a linked identity's
# address (resolve_person joins users after matching the alias), or a shared
# bio-age card / active invite code presented by the transaction.
_USERS_USING = (f"{_BY_EMAIL} OR id IN (SELECT i.user_id FROM public.user_identities i "
                f"WHERE lower(i.email) = {AUTH_EMAIL}) "
                f"OR id IN (SELECT c.user_id FROM public.bio_age_cards c WHERE c.token = {_key('bio_age_cards')} "
                f"AND c.revoked_at IS NULL) "
                f"OR id IN (SELECT i.inviter_user_id FROM public.invite_codes i WHERE i.code = {_key('invite_codes')} "
                f"AND i.redeemed_at IS NULL AND i.revoked_at IS NULL AND i.expires_at > pg_catalog.now())")
# A grant from an invite, and nothing else, may be written with a key: the
# code it names is the one presented, for the address presented.
_INVITE_GRANT = (f"lower(email) = {AUTH_EMAIL} AND source = 'invite'::text AND invite_code = {_key('invite_codes')} "
                 f"AND EXISTS (SELECT 1 FROM public.invite_codes c WHERE c.code = {_key('invite_codes')} "
                 "AND c.redeemed_at IS NULL AND c.revoked_at IS NULL AND c.expires_at > pg_catalog.now() "
                 "AND c.inviter_user_id IS NOT DISTINCT FROM access_grants.inviter_user_id)")
_WAITLIST_ANSWERS = _f("name", "email_verified", "tracks", "tracks_other", "ai", "has_blood_test",
                       "has_dna_file", "has_wgs", "country", "channel_first", "channel_last", "invite_code")

# The contract is this table, and rls_catalog pins it. Columns come from the
# queries that move here at HUD-438 (b): token_manager, resolve_person and
# record_identity, sign-up, waitlist, invites, agent credentials, the Oura
# webhook owner lookup. SELECT also lists what a WHERE, a RETURNING or an ON
# CONFLICT DO UPDATE reads. Tables a known person reaches (oauth_tokens,
# oauth_client_consents, user_sessions, push tokens, and the
# INSERT into mcp_tokens or oauth_refresh_tokens) stay on hh_app's own rows.
AUTH_SPEC: dict[str, AuthSpec] = {
    "users": AuthSpec(
        _USERS_USING, _BY_EMAIL,
        select=_f("id", "email", "name", "picture", "created_at", "kind", "analytics_id", "slug", "display_name"),
        insert=_f("email", "name", "picture", "last_login", "analytics_id"),
        update=_f("name", "picture", "last_login")),
    "user_identities": AuthSpec(
        _BY_EMAIL, _BY_EMAIL,
        select=_f("id", "user_id", "email", "provider_subject", "email_verified"),
        update=_f("last_login", "provider_subject", "email_verified")),
    "revoked_sessions": AuthSpec(
        _keyed("jti", "revoked_sessions"), _keyed("jti", "revoked_sessions"), select=_f("jti"),
        insert=_f("jti", "user_id", "expires_at")),
    "mcp_tokens": AuthSpec(
        _keyed("id", "mcp_tokens"), _keyed("id", "mcp_tokens"), select=_f("id", "revoked_at"),
        update=_f("last_used_at")),
    "oauth_refresh_tokens": AuthSpec(
        _keyed("token_hash", "oauth_refresh_tokens"), _keyed("token_hash", "oauth_refresh_tokens"),
        select=_f("id", "token_hash", "client_id", "user_id", "scope", "expires_at", "used_at", "revoked_at"),
        update=_f("used_at")),
    "oauth_authorization_codes": AuthSpec(
        _keyed("code", "oauth_authorization_codes"), _keyed("code", "oauth_authorization_codes"),
        select=_f("code", "client_id", "user_id", "redirect_uri", "scope", "code_challenge",
                  "code_challenge_method", "expires_at", "used_at"),
        update=_f("used_at")),
    "oauth_clients": AuthSpec(
        _keyed("client_id", "oauth_clients"), _keyed("client_id", "oauth_clients"),
        select=_f("client_id", "client_secret_hash", "user_id", "name", "scope", "expires_at", "revoked_at",
                  "redirect_uris", "token_endpoint_auth_method", "approved_at"),
        insert=_f("client_id", "client_secret_hash", "name", "created_at", "redirect_uris",
                  "token_endpoint_auth_method"),
        update=_f("last_used_at")),
    "oauth_states": AuthSpec(
        _keyed("state", "oauth_states"), _keyed("state", "oauth_states"),
        select=_f("state", "expires_at", "flow", "user_id", "params", "return_to", "native"),
        insert=_f("state", "expires_at", "flow", "params"), update=_f("expires_at", "flow", "params"), delete=True),
    "access_grants": AuthSpec(
        _BY_EMAIL, _BY_EMAIL,
        select=_f("id", "email", "source", "created_at", "revoked_at", "first_sign_in_at", "analytics_id"),
        insert=_f("email", "granted_by", "source", "inviter_user_id", "invite_code", "analytics_id"),
        update=_f("first_sign_in_at"), insert_check=_INVITE_GRANT),
    "invite_codes": AuthSpec(
        # A public card shows its own invite's state (share.py _live_card).
        f"{_keyed('code', 'invite_codes')} OR code IN "
        f"(SELECT c.invite_code FROM public.bio_age_cards c WHERE c.token = {_key('bio_age_cards')} "
        f"AND c.revoked_at IS NULL)",
        _keyed("code", "invite_codes"),
        select=_f("code", "inviter_user_id", "reason", "created_at", "expires_at", "revoked_at", "redeemed_at"),
        update=_f("redeemed_at", "redeemed_email", "grant_id")),
    "waitlist": AuthSpec(
        _BY_EMAIL, _BY_EMAIL,
        select=_WAITLIST_ANSWERS | _f("id", "email", "status", "created_at", "updated_at", "analytics_id"),
        insert=_WAITLIST_ANSWERS | _f("email", "analytics_id"),
        update=_WAITLIST_ANSWERS | _f("updated_at", "status", "approved_at", "approved_by", "declined_at",
                                      "declined_by", "revoked_at", "revoked_by")),
    "oura_accounts": AuthSpec(
        _keyed("oura_user_id", "oura_accounts"), _keyed("oura_user_id", "oura_accounts"),
        select=_f("user_id", "oura_user_id")),
    # A join's confirmation (mail.enqueue, in the join's transaction): queued
    # for the presented address, with no person on it.
    "email_outbox": AuthSpec(
        f"lower(to_address) = {AUTH_EMAIL}", f"lower(to_address) = {AUTH_EMAIL} AND user_id IS NULL",
        select=_f("id", "dedupe_key"),
        insert=_f("user_id", "kind", "to_address", "from_address", "reply_to", "subject", "html", "text", "headers",
                  "dedupe_key", "status", "last_error")),
    "email_suppressions": AuthSpec(_BY_ADDRESS, _BY_ADDRESS, select=_f("address", "expires_at")),
    "bio_age_cards": AuthSpec(
        f"{_keyed('token', 'bio_age_cards')} AND revoked_at IS NULL", _keyed("token", "bio_age_cards"),
        select=_f("token", "user_id", "invite_code", "points", "created_at", "revoked_at")),
}


@dataclass(frozen=True)
class OpsSpec:
    """What one registered reason (db_context.CROSS_USER_REASONS) may touch."""
    reason: str
    select: frozenset = frozenset()
    insert: frozenset = frozenset()
    update: frozenset = frozenset()
    delete: bool = False
    all_dml: bool = False      # a table-level grant, for a table that is one queue
    select_all: bool = False   # table-level SELECT, for a `SELECT *` over a table the reason owns
    where: Optional[str] = None         # narrows the rows, for this reason only
    update_where: Optional[str] = None  # the rows it may UPDATE, if narrower than it may read
    check_where: Optional[str] = None   # what an INSERT or UPDATE may leave behind
    for_share: bool = False    # takes FOR SHARE on its rows, which applies the UPDATE policy (no column grant)
    delete_where: Optional[str] = None  # the rows it may DELETE, if narrower than it may read


# hh.ops_subject: who a reason acts for, where the policy narrows by it.
OPS_SUBJECT = "(SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', true), '')::integer)"
_EXPIRED = "expires_at < pg_catalog.now()"

# {table: every reason that touches it}. Each command gets its own policy, so a
# reason that may read can't delete. hh_ops holds only this until a reason is
# marked reads_all.
OPS_SPEC: dict[str, tuple] = {
    "access_grants": (OpsSpec("auth.allowlist", select=_f("email", "revoked_at")),),
    "revoked_sessions": (OpsSpec("auth.revoked_sessions", select=_f("jti", "expires_at")),
                         OpsSpec("auth.purge", select=_f("expires_at"), delete=True, where=_EXPIRED)),
    # Binds an unclaimed client to its first approver, and only to the person
    # the reason names. Consent itself is written as the person, and a client
    # someone already owns can't be re-bound.
    "oauth_clients": (OpsSpec("oauth.approve_client", select=_f("client_id", "approved_at", "user_id"),
                              update=_f("approved_at", "user_id"), update_where="user_id IS NULL",
                              check_where=f"user_id = {OPS_SUBJECT}"),),
    "invite_codes": (OpsSpec("invite.redeemed_names", select=_f("inviter_user_id", "redeemed_email"),
                             where=f"inviter_user_id = {OPS_SUBJECT}"),),
    "users": (OpsSpec("invite.redeemed_names", select=_f("email", "name"),
                      where="lower(email) IN (SELECT lower(i.redeemed_email) FROM public.invite_codes i "
                            f"WHERE i.inviter_user_id = {OPS_SUBJECT} AND i.redeemed_email IS NOT NULL)"),),
    "oauth_states": (OpsSpec("auth.purge", select=_f("expires_at"), delete=True, where=_EXPIRED),),
    "oauth_refresh_tokens": (OpsSpec("auth.purge", select=_f("expires_at", "revoked_at"), delete=True,
                                     where="expires_at::timestamptz < pg_catalog.now() OR "
                                           "revoked_at::timestamptz < pg_catalog.now() - interval '30 days'"),),
    "oauth_authorization_codes": (OpsSpec("auth.purge", select=_f("expires_at"), delete=True,
                                          where="expires_at::timestamptz < pg_catalog.now()"),),
}
_OPS_ADD: dict[str, tuple] = {
    "waitlist": (OpsSpec("op.waitlist", select_all=True,
                         update=_f("status", "approved_at", "approved_by", "declined_at", "declined_by",
                                   "revoked_at", "revoked_by", "updated_at")),),
    "access_grants": (OpsSpec("op.waitlist", select_all=True, update=_f("revoked_at"),
                              insert=_f("email", "granted_by", "source", "analytics_id")),),
    "user_identities": (OpsSpec("op.waitlist", select=_f("user_id", "email")),
                        OpsSpec("costs.snapshot", select=_f("user_id", "email"))),
    # mail.dispatch's table-level SELECT makes email_outbox readable column by
    # column to every reason: the rows are what keep a body from another one.
    "email_outbox": (OpsSpec("op.waitlist", select=_f("id", "dedupe_key"),
                             insert=_f("user_id", "kind", "to_address", "from_address", "reply_to", "subject",
                                       "html", "text", "headers", "dedupe_key", "status", "last_error"),
                             where="user_id IS NULL"),
                     OpsSpec("op.support", select=_f("id", "dedupe_key"),
                             insert=_f("user_id", "kind", "to_address", "from_address", "reply_to", "subject",
                                       "html", "text", "headers", "dedupe_key", "status", "last_error"),
                             where="kind = ANY (ARRAY['support_reply'::text, 'support_reply_thread'::text])")),
    "email_suppressions": (OpsSpec("op.waitlist", select=_f("address", "expires_at")),
                           OpsSpec("op.support", select=_f("address", "expires_at"))),
    "invite_codes": (OpsSpec("op.invites", select_all=True, update=_f("revoked_at"),
                             insert=_f("code", "inviter_user_id", "minted_by", "reason", "label", "expires_at"),
                             check_where="inviter_user_id IS NULL"),),
    "biomarker_review_queue": (OpsSpec("op.biomarkers", select=_f("raw_name", "seen_count", "suggested_canonical_id", "status"),
                                       update=_f("status", "suggested_canonical_id")),
                               OpsSpec("upload.biomarker_names", select=_f("raw_name", "seen_count"),
                                       insert=_f("raw_name", "seen_count", "status"), update=_f("seen_count"))),
    "usage_events": (OpsSpec("op.costs", select=_f("user_id", "category", "units", "meta", "occurred_at")),),
    "usage_storage_snapshots": (OpsSpec("op.costs", select_all=True),
                                OpsSpec("costs.snapshot", select=_f("user_id", "measured_on"),
                                        insert=_f("user_id", "measured_on", "db_bytes_genome", "db_bytes_other", "db_rows",
                                                  "file_bytes_genome", "file_bytes_other"),
                                        update=_f("db_bytes_genome", "db_bytes_other", "db_rows", "file_bytes_genome",
                                                  "file_bytes_other", "measured_at"))),
    "weekly_activity": (OpsSpec("op.costs", select=_f("user_id", "first_at")),),
    "genome_sources": (OpsSpec("op.costs", select=_f("user_id", "kind", "imported_at")),),
    "oura_webhook_subscriptions": (OpsSpec("op.oura_webhooks", select=_f("id", "data_type", "event_type", "callback_url",
                                                                         "expiration_time", "created_at"), delete=True,
                                           insert=_f("id", "data_type", "event_type", "callback_url", "expiration_time",
                                                     "user_id", "created_at")),),
    "support_requests": (OpsSpec("op.support", select_all=True, update=_f("status", "kind", "updated_at", "resolved_at")),
                         OpsSpec("op.support_granted", select_all=True, where=f"user_id = {OPS_SUBJECT}")),
    "support_messages": (OpsSpec("op.support", select_all=True,
                                 insert=_f("user_id", "request_id", "author", "author_operator_id", "body")),),
    "support_grants": (OpsSpec("op.support", select_all=True, update=_f("revoked_at", "revoked_reason")),
                       OpsSpec("op.support_granted", select_all=True, where=f"user_id = {OPS_SUBJECT}",
                               for_share=True, check_where="false")),   # a lock, never a write
    "support_attachments": (OpsSpec("op.support", select_all=True),),
    "support_access_log": (OpsSpec("op.support", select_all=True),
                           OpsSpec("op.support_granted", select_all=True,
                                   insert=_f("user_id", "request_id", "grant_id", "author_operator_id", "table_name",
                                             "record_id", "row_count", "outcome"), where=f"user_id = {OPS_SUBJECT}")),
}
_DEL_EXPIRED_STATUS = _f("status", "updated_at")
_OPS_ADD.update({
    "weather_daily": (OpsSpec("sweep.weather", select=_f("user_id")),),
    "location_fixes": (OpsSpec("sweep.location", select=_f("user_id")),),
    "oauth_tokens": (
        OpsSpec("sweep.oura", select=_f("user_id", "service"), where="service = 'oura'::text"),
        OpsSpec("sweep.peloton", select=_f("user_id", "service"), where="service = 'peloton'::text"),
    ),
    "nutrition_imports": (OpsSpec("sweep.nutrition", select=_f("job_id", "user_id", "status", "updated_at"),
                                  update=_f("status", "error_code", "error_message", "updated_at")),),
    "genome_connections": (
        OpsSpec("sweep.genome_connect", select=_f("id", "user_id", "environment", "status",
                                                  "imported_at", "stage")),
        OpsSpec("webhook.genome_connect", select=_f("id", "user_id", "environment",
                                                    "genome_connection_id", "client_user_reference")),
    ),
    "genome_connection_events": (
        OpsSpec("webhook.genome_connect",
                select=_f("event_id"),
                insert=_f("event_id", "user_id", "genome_connection_id", "type", "payload")),
    ),
    "account_exports": (OpsSpec("sweep.account", select=_f("id", "path", "expires_at", "status", "downloaded_at"), update=_f("status", "path")),),
    "account_deletions": (OpsSpec("sweep.account", select=_f("id", "steps", "status", "completed_at"), update=_f("steps"), delete=True),),
    "glp1_context": (OpsSpec("sweep.account", select=_f("kind", "event_date"), delete=True,
                             where="kind = 'procedure'::text"),),
    "dna_insights_runs": (OpsSpec("sweep.heal_runs", select=_f("user_id", "status", "heartbeat_at", "updated_at", "started_at"),
                                  update=_f("status", "error_message", "cancel_requested", "updated_at")),),
    "life_insights_runs": (OpsSpec("sweep.heal_runs", select=_f("user_id", "status", "updated_at"),
                                   update=_f("status", "error_message", "updated_at")),),
    "upload_jobs": (OpsSpec("sweep.uploads", select=_f("id", "job_type", "file_path", "user_id", "status", "started_at", "created_at"),
                            update=_f("status", "completed_at", "error_code", "status_line", "error_message")),),
    "import_jobs": (OpsSpec(
        "sweep.import_worker",
        select=_f("id", "user_id", "domain", "job_type", "status", "file_path", "secondary_file_path",
                  "stages_json", "current_stage", "heartbeat_at", "started_at", "created_at", "retain_until"),
        update=_f("status", "stages_json", "error_code", "status_line", "file_path", "secondary_file_path",
                  "retain_until", "started_at", "completed_at", "heartbeat_at", "updated_at"),
    ),),
    "support_drafts": (OpsSpec("sweep.support_prune", select_all=True, update=_f("sent_request_id"), delete=True),),
    "email_events": (OpsSpec("sweep.account", select=_f("outbox_id"), delete=True),
                     OpsSpec("mail.events", select=_f("id", "provider_event_id"),
                             insert=_f("outbox_id", "provider_event_id", "type", "recipient", "payload")),
                     OpsSpec("mail.retention", select=_f("id", "outbox_id", "type", "recipient", "payload", "received_at"),
                             update=_f("recipient", "payload"))),
    "email_preferences": (OpsSpec("mail.dispatch", select=_f("address", "category")),),
    "user_preferences": (OpsSpec("sweep.digest", select=_f("user_id", "key", "value"), where="key = 'digest.enabled'::text"),
                         OpsSpec("sweep.gratitude", select=_f("user_id", "key", "value"),
                                 where="key = ANY (ARRAY['gratitude.enabled'::text, 'gratitude.time'::text])"),
                         OpsSpec("mail.dispatch", select=_f("user_id", "key", "value"), where="key = 'digest.enabled'::text")),
    "support_email_consents": (OpsSpec("mail.dispatch", select=_f("user_id", "withdrawn_at", "consent_version")),),
})
for _t, _extra in (
    ("email_outbox", (OpsSpec("sweep.account", select=_f("id", "kind", "dedupe_key", "status", "sent_at", "updated_at"), delete=True,
                              where="kind = 'account_deleted'::text"),
                      OpsSpec("mail.dispatch", select_all=True,
                              update=_f("status", "attempts", "send_started_at", "updated_at", "last_error", "provider",
                                        "provider_message_id", "next_attempt_at", "sent_at", "html", "text")),
                      OpsSpec("mail.events", select=_f("id", "status", "provider_message_id"),
                              update=_f("status", "last_error", "updated_at", "sent_at")),
                      OpsSpec("mail.retention", select=_f("id", "status", "sent_at", "updated_at", "created_at", "html", "text", "headers"),
                              update=_f("html", "text", "headers"), delete=True))),
    ("email_suppressions", (OpsSpec("mail.dispatch", select=_f("address", "reason", "source", "expires_at"),
                                    insert=_f("address", "reason", "source", "expires_at"),
                                    update=_f("reason", "source", "expires_at")),
                            OpsSpec("mail.events", select=_f("address", "reason", "source", "expires_at"),
                                    insert=_f("address", "reason", "source", "expires_at"),
                                    update=_f("reason", "source", "expires_at")),
                            OpsSpec("mail.retention", select=_f("id", "address", "expires_at"), delete=True))),
    ("usage_events", (OpsSpec("sweep.cost_retention", select=_f("user_id", "occurred_at"), delete=True),)),
    ("usage_storage_snapshots", (OpsSpec("sweep.cost_retention", select=_f("user_id", "measured_on"), delete=True),)),
    ("support_requests", (OpsSpec("sweep.support_prune", select_all=True, update=_f("status", "resolved_at", "updated_at"), delete=True),)),
    ("support_messages", (OpsSpec("sweep.support_prune", select_all=True, delete=True),)),
    ("support_grants", (OpsSpec("sweep.support_prune", select_all=True, update=_f("revoked_at", "revoked_reason"), delete=True),)),
    ("support_attachments", (OpsSpec("sweep.support_prune", select_all=True, delete=True),)),
    ("support_access_log", (OpsSpec("sweep.support_prune", select_all=True, delete=True),)),
):
    _OPS_ADD[_t] = _OPS_ADD.get(_t, ()) + _extra
for _t, _specs in _OPS_ADD.items():
    OPS_SPEC[_t] = OPS_SPEC.get(_t, ()) + _specs
# account.delete on what isn't keyed by user_id. Row limits where the row names
# the person; the address-keyed ones match the person's addresses through
# hh_ops_subject_addresses(), since hh.ops_subject is an id and these hold an
# address.
_SUBJECT = f"user_id = {OPS_SUBJECT}"
_ADDRS = "(SELECT public.hh_ops_subject_addresses())::text[]"
_OWN_EMAIL = f"lower(email) = ANY ({_ADDRS})"
_OUTBOX = f"lower(to_address) = ANY ({_ADDRS}) OR user_id = {OPS_SUBJECT}"
_EVENTS = (f"lower(recipient) = ANY ({_ADDRS}) OR outbox_id IN (SELECT o.id FROM public.email_outbox o "
           f"WHERE lower(o.to_address) = ANY ({_ADDRS}) OR o.user_id = {OPS_SUBJECT})")
_PREFS = f"lower(address) = ANY ({_ADDRS}) OR user_id = {OPS_SUBJECT}"
_THEIR_PROJECTS = f"(SELECT p.id FROM public.task_projects p WHERE p.owner_id = {OPS_SUBJECT})"
_THEIR_TASKS = f"(SELECT t.id FROM public.tasks t WHERE t.creator_id = {OPS_SUBJECT} OR t.project_id IN {_THEIR_PROJECTS})"
_THEIR_LABELS = f"(SELECT l.id FROM public.task_labels l WHERE l.owner_id = {OPS_SUBJECT})"
_TASK_OWNED = f"creator_id = {OPS_SUBJECT} OR project_id IN {_THEIR_PROJECTS}"
_ACCOUNT_DELETE_ADD: dict[str, tuple] = {
    "users": (OpsSpec("account.delete", select=_f("id", "email", "analytics_id", "analytics_id_legacy", "kind"), delete=True,
                      where=f"id = {OPS_SUBJECT}"),
              OpsSpec("costs.snapshot", select=_f("id", "email", "kind"))),
    "account_deletions": (OpsSpec("account.delete", select=_f("id", "user_id", "status", "context", "steps"),
                                  insert=_f("user_id", "status", "context"),
                                  update=_f("status", "started_at", "context", "steps", "error", "completed_at"), where=_SUBJECT),),
    "account_exports": (OpsSpec("account.delete", select=_f("user_id", "status", "path"),
                                update=_f("status", "error", "path"), delete=True, where=_SUBJECT),),
    "mcp_tokens": (OpsSpec("account.delete", select=_f("user_id", "revoked_at"), update=_f("revoked_at"), delete=True, where=_SUBJECT),),
    "oauth_refresh_tokens": (OpsSpec("account.delete", select=_f("user_id", "revoked_at"), update=_f("revoked_at"), delete=True, where=_SUBJECT),),
    "support_grants": (OpsSpec("account.delete", select=_f("user_id", "revoked_at"), update=_f("revoked_at", "revoked_reason"),
                               delete=True, where=_SUBJECT),),
    "user_identities": (OpsSpec("account.delete", select=_f("user_id", "email"), delete=True, where=_SUBJECT),),
    # Other people's rows that only point at the person (a grant they issued,
    # a code they redeemed, a task assigned to them) are cleared by
    # hh_admin.detach_person (m245), not here: an UPDATE's new row must also
    # pass the SELECT policy, and a row no longer naming them passes none.
    "access_grants": (OpsSpec("account.delete", select=_f("email", "revoked_at", "analytics_id", "analytics_id_legacy"),
                              update=_f("revoked_at"), delete=True, where=_OWN_EMAIL),),
    "waitlist": (OpsSpec("account.delete", select=_f("email", "analytics_id", "analytics_id_legacy"), delete=True, where=_OWN_EMAIL),),
    "invite_codes": (OpsSpec("account.delete", select=_f("inviter_user_id"), delete=True,
                             where=f"inviter_user_id = {OPS_SUBJECT}"),),
    "task_projects": (OpsSpec("account.delete", select=_f("id", "owner_id"), delete=True, where=f"owner_id = {OPS_SUBJECT}"),),
    "task_labels": (OpsSpec("account.delete", select=_f("id", "owner_id"), delete=True, where=f"owner_id = {OPS_SUBJECT}"),),
    "tasks": (OpsSpec("account.delete", select=_f("id", "creator_id", "project_id"), delete=True, where=_TASK_OWNED),),
    "task_label_links": (OpsSpec("account.delete", select=_f("task_id", "label_id"), delete=True,
                                 where=f"task_id IN {_THEIR_TASKS} OR label_id IN {_THEIR_LABELS}"),),
    "task_comments": (OpsSpec("account.delete", select=_f("task_id", "author_id"), delete=True,
                              where=f"task_id IN {_THEIR_TASKS} OR author_id = {OPS_SUBJECT}"),),
    "task_project_members": (OpsSpec("account.delete", select=_f("project_id"), delete=True,
                                     where=f"project_id IN {_THEIR_PROJECTS} OR user_id = {OPS_SUBJECT}"),),
    "email_outbox": (OpsSpec("account.delete", select=_f("id", "to_address", "user_id"), delete=True, where=_OUTBOX,
                             insert=_f("user_id", "kind", "to_address", "from_address", "reply_to", "subject", "html", "text",
                                       "headers", "dedupe_key", "status", "last_error"),
                             check_where="kind = 'account_deleted'::text"),),
    "email_events": (OpsSpec("account.delete", select=_f("id", "outbox_id", "recipient"), delete=True, where=_EVENTS),),
    "email_preferences": (OpsSpec("account.delete", select=_f("id", "address", "user_id", "category"), delete=True, where=_PREFS),),
    "email_suppressions": (OpsSpec("account.delete", select=_f("address", "expires_at"), where=f"lower(address) = ANY ({_ADDRS})"),),
}

# account.export: the rows keyed by an address, which hh_app has no table-level
# read on. Limited to the person's ids and addresses, as above.
for _t, _w in (("waitlist", _OWN_EMAIL), ("access_grants", _OWN_EMAIL), ("email_suppressions", f"lower(address) = ANY ({_ADDRS})"),
               ("email_outbox", _OUTBOX), ("email_events", _EVENTS), ("email_preferences", _PREFS),
               ("invite_codes", f"inviter_user_id = {OPS_SUBJECT}"), ("tasks", _TASK_OWNED),
               ("task_projects", f"owner_id = {OPS_SUBJECT}"), ("task_labels", f"owner_id = {OPS_SUBJECT}"),
               ("task_comments", f"task_id IN {_THEIR_TASKS} OR author_id = {OPS_SUBJECT}"),
               ("task_label_links", f"task_id IN {_THEIR_TASKS} OR label_id IN {_THEIR_LABELS}")):
    OPS_SPEC[_t] = OPS_SPEC.get(_t, ()) + (OpsSpec("account.export", select_all=True, where=_w),)
# What hh_ops_subject_addresses() reads, for the person the export is for.
for _t, _spec in (("users", OpsSpec("account.export", select=_f("id", "email"), where=f"id = {OPS_SUBJECT}")),
                  ("user_identities", OpsSpec("account.export", select=_f("user_id", "email"), where=_SUBJECT)),
                  ("account_deletions", OpsSpec("account.export", select=_f("user_id", "context"), where=_SUBJECT))):
    OPS_SPEC[_t] = OPS_SPEC.get(_t, ()) + (_spec,)

# The PostHog sender: an id for an id or address (services/analytics.py), and
# what deletion's file guard needs to see of other people.
for _t, _spec in (("users", OpsSpec("analytics.resolve", select=_f("id", "email", "analytics_id", "kind"))),
                  ("user_identities", OpsSpec("analytics.resolve", select=_f("user_id", "email"))),
                  ("access_grants", OpsSpec("analytics.resolve", select=_f("id", "email", "analytics_id", "revoked_at"))),
                  ("waitlist", OpsSpec("analytics.resolve", select=_f("id", "email", "analytics_id"))),
                  ("users", OpsSpec("account.file_guard", select=_f("id", "email", "kind"))),
                  ("user_identities", OpsSpec("account.file_guard", select=_f("user_id", "email"))),
                  ("wiki_images", OpsSpec("account.file_guard", select=_f("user_id", "filename")))):
    OPS_SPEC[_t] = OPS_SPEC.get(_t, ()) + (_spec,)

# Shared reference tables a reason writes. Column grants only: a table on the
# readers' shared list has no reader policy, so turning RLS on for hh_ops would
# leave every reader with zero rows. hh_ops already reads them, as shared.
# test_app_rls fails if a table is both here and in OPS_SPEC, or if any shared
# table gets RLS.
OPS_SHARED_WRITES: dict[str, dict] = {
    "biomarker_aliases": {"INSERT": _f("raw_name", "canonical_id", "match_type"),
                          "UPDATE": _f("canonical_id", "match_type", "notes")},
    "biomarker_registry": {"INSERT": _f("canonical_id", "display_name", "loinc_code", "canonical_unit", "category"),
                           "UPDATE": _f("display_name", "loinc_code", "canonical_unit", "category")},
    "biomarker_supplement_mappings": {"INSERT": _f("biomarker_name", "flag_direction", "ingredient_key", "ingredient_name",
                                                    "category", "suggested_dose", "suggested_form", "reasoning",
                                                    "evidence_level")},
}

for _t, _extra in _ACCOUNT_DELETE_ADD.items():
    OPS_SPEC[_t] = OPS_SPEC.get(_t, ()) + _extra

OPS_SPEC["users"] = OPS_SPEC["users"] + (
    OpsSpec("op.waitlist", select=_f("id", "email", "analytics_id")),
    OpsSpec("op.invites", select=_f("id", "email")),
    OpsSpec("op.costs", select=_f("id", "email", "kind")),
    OpsSpec("op.support", select=_f("id", "email")),
    OpsSpec("sweep.digest", select=_f("id", "kind", "email")),
    OpsSpec("sweep.gratitude", select=_f("id", "kind")),
    OpsSpec("sweep.cost_retention", select=_f("id")),
    OpsSpec("cron.find_person", select=_f("id", "email")),
    OpsSpec("mail.dispatch", select=_f("id", "email", "kind")),
)

# hh_app's rows that aren't keyed on user_id. A person reads their own
# waitlist answers and grant by their account address or a linked one, and
# holds the invite codes issued to them.
def _own_address(column: str) -> str:
    return (f"lower({column}) IN (SELECT lower(u.email) FROM public.users u WHERE u.id = {ME} "
            f"UNION SELECT lower(i.email) FROM public.user_identities i WHERE i.user_id = {ME} AND i.email_verified)")


# {table: (the columns, the column holding the address)}
APP_ADDRESS_READS = {
    "waitlist": (_f("email", "tracks", "ai", "has_blood_test", "has_dna_file", "has_wgs", "updated_at"), "email"),
    "access_grants": (_f("email", "first_sign_in_at"), "email"),
    # mail.enqueue, for a person's own message.
    "email_suppressions": (_f("address", "expires_at"), "address"),
    "email_preferences": (_f("address", "category"), "address"),
}
# Own rows whose write is tighter than their read. An identity can be written
# only for the person's own account address: a person can't claim another's.
OWN_CHECKS = {"user_identities": f"{OWN} AND lower(email) = (SELECT lower(u.email) FROM public.users u WHERE u.id = {ME})"}
# hh_app's table privileges where DML is too much: no scope or address rewrites.
APP_OWN_GRANTS = {
    "user_identities": (frozenset({"SELECT", "INSERT", "DELETE"}), _f("last_login", "provider_subject", "email_verified")),
}
_INVITER = f"inviter_user_id = {ME}"
APP_INVITE_COLUMNS = {
    "SELECT": _f("code", "inviter_user_id", "reason", "created_at", "expires_at", "revoked_at", "redeemed_at",
                 "redeemed_email"),
    "INSERT": _f("code", "inviter_user_id", "minted_by", "reason", "label", "expires_at"),
    "UPDATE": _f("revoked_at"),
}

# Checked by rls_catalog on what the catalog actually holds, not on AUTH_SPEC,
# so a spec that drifted is caught too. No credential lookup reads a provider
# token, and no credential lookup moves a row to another owner or identity.
AUTH_NEVER_SELECT = frozenset({"access_token", "refresh_token"})
AUTH_NEVER_UPDATE = frozenset({"id", "user_id", "kind", "email", "slug"})

_PLAIN = ("r", "p")


@dataclass(frozen=True)
class Want:
    name: str
    role: str
    cmd: str                 # '*', 'r', 'a', 'w', 'd' as pg_policy.polcmd
    using: Optional[str]     # None for an INSERT policy
    check: Optional[str]     # None for a SELECT policy

    def sql_cmd(self) -> str:
        return {"*": "ALL", "r": "SELECT", "a": "INSERT", "w": "UPDATE", "d": "DELETE"}[self.cmd]


def marker(w: Want, qual: str, withcheck: Optional[str]) -> str:
    """The comment upkeep writes: what the policy was made from and what
    Postgres stored, hashed (an unkeyed hash: drift and hand edits, not a
    compromised owner, which reads past RLS anyway)."""
    h = lambda t: hashlib.sha256((t or "").encode()).hexdigest()[:16]
    return f"{w.name} v1 using={h(w.using)} check={h(w.check)} qual={h(qual)} withcheck={h(withcheck)}"


def matches(w: Optional[Want], p: dict) -> bool:
    """Is catalog policy `p` exactly what `w` wants: name, permissive, command,
    the one role, and a marker over today's text and its stored expressions?"""
    if w is None or p.get("name") != w.name:
        return False
    roles = tuple(sorted(p.get("roles") or ()))
    return (bool(p.get("permissive")) and p.get("cmd") == w.cmd and roles == (w.role,)
            and (w.using is None) == (not p.get("qual")) and (w.check is None) == (p.get("withcheck") is None)
            and p.get("comment") == marker(w, p.get("qual") or "", p.get("withcheck")))


@dataclass
class Wanted:
    policies: dict      # {table: {policy name: Want}}
    grants: dict        # {(relation, role): frozenset(privileges)}
    rls: set            # tables that must have RLS enabled
    exempt: dict        # {table: reason}: user_id tables the app's roles get nothing on
    column_grants: dict = None   # {(relation, role, privilege): frozenset(columns)}


def desired(relations: dict, *, owned, parent_owned: dict, shared, carried) -> Wanted:
    """Pure. `relations`: {name: {"kind", "has_user_id"[, "columns"]}} for
    public. With "columns", column grants are limited to columns that exist."""
    plain = lambda t: relations.get(t, {}).get("kind") in _PLAIN
    pol: dict = {}
    grants: dict = {}
    rls: set = set()
    cols: dict = {}
    exempt = {t: r for t, r in APP_EXEMPT.items() if t in relations}
    all_using = ops_all_using()
    ops_read = lambda t, using=all_using: pol.setdefault(t, {}).__setitem__(
        P_OPS, Want(P_OPS, OPS, "r", using, None))

    for t in sorted(relations):
        rel = relations[t]
        if not plain(t) or t in exempt:
            continue
        if t in TEAM_TABLES:
            pol.setdefault(t, {})[P_TEAM] = Want(P_TEAM, APP, "*", TEAM, TEAM)
            ops_read(t)
            grants[(t, APP)], grants[(t, OPS)] = DML, READ
            rls.add(t)
        elif t == "users":
            pol.setdefault(t, {})[P_OWN] = Want(P_OWN, APP, "*", OWN_USERS, OWN_USERS)
            ops_read(t)
            grants[(t, APP)], grants[(t, OPS)] = READ, READ
            have = rel.get("columns")
            update = frozenset(c for c in USERS_UPDATE_COLUMNS if have is None or c in have)
            if update:
                cols[(t, APP, "UPDATE")] = update
            rls.add(t)
        elif t in parent_owned and plain(parent_owned[t][0]):
            parent, key = parent_owned[t]
            via = f"{key} IN (SELECT {parent}.id FROM public.{parent} WHERE {parent}.{OWN})"
            pol.setdefault(t, {})[P_OWN] = Want(P_OWN, APP, "*", via, via)
            ops_read(t, ops_all_using(f"{key} IN (SELECT {parent}.id FROM public.{parent} WHERE {parent}.user_id = {OPS_SUBJECT})"))
            grants[(t, APP)], grants[(t, OPS)] = DML, READ
            rls.add(t)
        elif rel["has_user_id"]:
            pol.setdefault(t, {})[P_OWN] = Want(P_OWN, APP, "*", OWN, OWN_CHECKS.get(t, OWN))
            if t in APP_OWN_GRANTS:
                grants[(t, APP)] = APP_OWN_GRANTS[t][0]
                have = rel.get("columns")
                cols[(t, APP, "UPDATE")] = frozenset(c for c in APP_OWN_GRANTS[t][1] if have is None or c in have)
            else:
                grants[(t, APP)] = DML
            if t not in CREDENTIAL_TABLES:
                ops_read(t, ops_all_using("user_id = " + OPS_SUBJECT, live=t != "support_grants"))
                grants[(t, OPS)] = READ
            rls.add(t)
        elif t in carried:
            # Annotations keyed by variant, the same for everyone. The app joins
            # them to the person's own variants; the readers keep their filter.
            pol.setdefault(t, {})[P_APP_CARRIED] = Want(P_APP_CARRIED, APP, "r", "true", None)
            grants[(t, APP)] = APP_WRITES_SHARED.get(t, READ)
            if "INSERT" in grants[(t, APP)]:
                pol[t][P_APP_CARRIED_INSERT] = Want(P_APP_CARRIED_INSERT, APP, "a", None, "true")
            rls.add(t)
        elif t in shared or t in APP_SHARED_EXTRA:
            grants[(t, APP)] = APP_WRITES_SHARED.get(t, READ)
            grants[(t, OPS)] = READ
    for v in APP_VIEWS:
        if relations.get(v, {}).get("kind") == "v":
            grants[(v, APP)] = READ
            grants[(v, OPS)] = READ
    for v in APP_MATVIEW_VIEWS:
        if relations.get(v, {}).get("kind") == "v":
            grants[(v, APP)] = READ
    for t, spec in AUTH_SPEC.items():
        if not plain(t) or t in exempt:
            continue
        wants = pol.setdefault(t, {})
        if spec.insert_check is not None:
            wants[P_AUTH] = Want(P_AUTH, AUTH, "r", spec.using, None)
            wants[P_AUTH_UPDATE] = Want(P_AUTH_UPDATE, AUTH, "w", spec.using, spec.check)
            wants[P_AUTH_INVITE] = Want(P_AUTH_INVITE, AUTH, "a", None, spec.insert_check)
        else:
            wants[P_AUTH] = Want(P_AUTH, AUTH, "*", spec.using, spec.check)
        rls.add(t)
        have = relations[t].get("columns")
        for priv, columns in (("SELECT", spec.select), ("INSERT", spec.insert), ("UPDATE", spec.update)):
            keep = frozenset(c for c in columns if have is None or c in have)
            if keep:
                cols[(t, AUTH, priv)] = keep
        if spec.delete:
            grants[(t, AUTH)] = frozenset({"DELETE"})
    # account.delete reaches every table with an owner, each row held to the
    # person in hh.ops_subject. Exempt undo logs included: they hold that
    # person's rows too, and erasing them is the point.
    specs_by_table = dict(OPS_SPEC)
    for t in sorted(relations):
        if plain(t) and relations[t]["has_user_id"] and t not in _ACCOUNT_DELETE_ADD:
            specs_by_table[t] = specs_by_table.get(t, ()) + (OpsSpec("account.delete", select=_f("user_id"), delete=True, where=_SUBJECT),)
    for t in exempt:
        if plain(t):
            specs_by_table[t] = specs_by_table.get(t, ()) + (OpsSpec("account.export", select_all=True, where=_SUBJECT),)
    for t, (parent, key) in parent_owned.items():
        if plain(t) and plain(parent) and t not in _ACCOUNT_DELETE_ADD:
            via = f"{key} IN (SELECT {parent}.id FROM public.{parent} WHERE {parent}.user_id = {OPS_SUBJECT})"
            specs_by_table[t] = specs_by_table.get(t, ()) + (OpsSpec("account.delete", select=_f(key), delete=True, where=via),)
    for t in _ACCOUNT_DELETE_ADD:
        if plain(t) and relations[t]["has_user_id"]:
            cols[(t, OPS, "SELECT")] = cols.get((t, OPS, "SELECT"), frozenset()) | {"user_id"}
    for t, specs in specs_by_table.items():
        if not plain(t) or (t in exempt and t in OPS_SPEC):
            continue
        def cl(sp, extra):
            return f"{REASON} = '{sp.reason}'::text" + (f" AND ({extra})" if extra else "")

        def joined(clauses):
            return clauses[0] if len(clauses) == 1 else " OR ".join(f"({c})" for c in clauses)

        reads = [cl(sp, sp.where) for sp in specs if sp.select or sp.all_dml or sp.select_all]
        inserts = [cl(sp, sp.check_where or sp.where) for sp in specs if sp.insert or sp.all_dml]
        updates = [sp for sp in specs if sp.update or sp.all_dml or sp.for_share]
        deletes = [cl(sp, sp.delete_where or sp.where) for sp in specs if sp.delete or sp.all_dml]
        wants = pol.setdefault(t, {})
        if reads:
            wants[P_OPS_SELECT] = Want(P_OPS_SELECT, OPS, "r", joined(reads), None)
        if inserts:
            wants[P_OPS_INSERT] = Want(P_OPS_INSERT, OPS, "a", None, joined(inserts))
        if updates:
            wants[P_OPS_UPDATE] = Want(P_OPS_UPDATE, OPS, "w",
                                       joined([cl(sp, sp.update_where or sp.where) for sp in updates]),
                                       joined([cl(sp, sp.check_where or sp.update_where or sp.where) for sp in updates]))
        if deletes:
            wants[P_OPS_DELETE] = Want(P_OPS_DELETE, OPS, "d", joined(deletes), None)
        rls.add(t)
        table = set(DML) if any(sp.all_dml for sp in specs) else ({"DELETE"} if any(sp.delete for sp in specs) else set())
        if any(sp.select_all for sp in specs):
            table.add("SELECT")
        if t not in OPS_SPEC:           # only account.delete here: what the table already had stays
            table |= set(grants.get((t, OPS), frozenset()))
        if table:
            grants[(t, OPS)] = frozenset(table)
        else:
            grants.pop((t, OPS), None)      # column grants only: see the module doc
        have = relations[t].get("columns")
        for sp in specs:
            for priv, columns in (("SELECT", sp.select), ("INSERT", sp.insert), ("UPDATE", sp.update)):
                keep = frozenset(c for c in columns if have is None or c in have)
                if keep:
                    cols[(t, OPS, priv)] = cols.get((t, OPS, priv), frozenset()) | keep
    for t, privs in OPS_SHARED_WRITES.items():
        if plain(t) and t not in exempt:
            have = relations[t].get("columns")
            for priv, columns in privs.items():
                cols[(t, OPS, priv)] = frozenset(c for c in columns if have is None or c in have)
    for t, (columns, addr_col) in APP_ADDRESS_READS.items():
        if plain(t) and t not in exempt:
            pol.setdefault(t, {})[P_APP_ADDRESS] = Want(P_APP_ADDRESS, APP, "r", _own_address(addr_col), None)
            have = relations[t].get("columns")
            cols[(t, APP, "SELECT")] = frozenset(c for c in columns if have is None or c in have)
            rls.add(t)
    if plain("invite_codes") and "invite_codes" not in exempt:
        pol.setdefault("invite_codes", {})[P_APP_INVITER] = Want(P_APP_INVITER, APP, "*", _INVITER, _INVITER)
        have = relations["invite_codes"].get("columns")
        for priv, columns in APP_INVITE_COLUMNS.items():
            cols[("invite_codes", APP, priv)] = frozenset(c for c in columns if have is None or c in have)
        rls.add("invite_codes")
    return Wanted(pol, grants, rls, exempt, cols)


def desired_from_lists(relations: dict, lists: dict) -> Wanted:
    """desired() from dna_server.reader_lists()."""
    return desired(relations, owned=set(lists["owned"]), parent_owned=dict(lists["parent_owned"]),
                   shared=set(lists["shared"]), carried=dict(lists["carried"]))


# ── What is there ──────────────────────────────────────────────────────────

def read(cur) -> dict:
    """Catalog reads only. {"relations": {name: {kind, has_user_id, rls, force}},
    "policies": {table: [{name, permissive, cmd, roles, qual, withcheck, comment}]},
    "grants": {(relation, role): {"privs": set, "grantable": bool}} table-level for
              the runtime roles, "column_grants": [(relation, column, role, privilege)],
    "column_grantable": {(relation, role, privilege)} held WITH GRANT OPTION,
    "sequences": {table: [sequence, ...]} owned by a table's column,
    "seq_grants": {(sequence, role): set}, "roles": [the runtime roles that exist],
    "public_grants": {relation: {"kind", "privs"}} granted to PUBLIC}."""
    cur.execute(
        "SELECT c.relname, c.relkind, "
        "EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a WHERE a.attrelid = c.oid "
        "        AND a.attname = 'user_id' AND NOT a.attisdropped), "
        "c.relrowsecurity, c.relforcerowsecurity "
        "FROM pg_catalog.pg_class c WHERE c.relnamespace = 'public'::regnamespace "
        "AND c.relkind IN ('r', 'p', 'v', 'm')")
    relations = {r[0]: {"kind": r[1], "has_user_id": bool(r[2]), "rls": bool(r[3]), "force": bool(r[4]),
                        "columns": set()} for r in cur.fetchall()}
    cur.execute("SELECT c.relname, a.attname FROM pg_catalog.pg_attribute a "
                "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
                "WHERE c.relnamespace = 'public'::regnamespace AND a.attnum > 0 AND NOT a.attisdropped "
                "AND c.relkind IN ('r', 'p', 'v', 'm')")
    for t, col in cur.fetchall():
        relations[t]["columns"].add(col)
    cur.execute(
        "SELECT c.relname, p.polname, p.polpermissive, p.polcmd, "
        "ARRAY(SELECT CASE WHEN r = 0 THEN 'public' ELSE pg_catalog.pg_get_userbyid(r)::text END "
        "      FROM unnest(p.polroles) r), "
        "pg_catalog.pg_get_expr(p.polqual, p.polrelid), pg_catalog.pg_get_expr(p.polwithcheck, p.polrelid), "
        "pg_catalog.obj_description(p.oid, 'pg_policy') "
        "FROM pg_catalog.pg_policy p JOIN pg_catalog.pg_class c ON c.oid = p.polrelid "
        "WHERE c.relnamespace = 'public'::regnamespace")
    policies: dict = {}
    for t, name, permissive, cmd, roles, qual, withcheck, comment in cur.fetchall():
        policies.setdefault(t, []).append({"name": name, "permissive": bool(permissive), "cmd": cmd,
                                           "roles": tuple(sorted(roles or ())), "qual": qual,
                                           "withcheck": withcheck, "comment": comment})
    cur.execute(
        "SELECT c.relname, pg_catalog.pg_get_userbyid(x.grantee)::text, x.privilege_type, x.is_grantable "
        "FROM pg_catalog.pg_class c CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) x "
        "WHERE c.relnamespace = 'public'::regnamespace AND x.grantee <> 0 "
        "AND pg_catalog.pg_get_userbyid(x.grantee) = ANY(%s)", (list(RUNTIME_ROLES),))
    grants: dict = {}
    for rel, role, priv, grantable in cur.fetchall():
        g = grants.setdefault((rel, role), {"privs": set(), "grantable": False})
        g["privs"].add(priv)
        g["grantable"] = g["grantable"] or bool(grantable)
    cur.execute(
        "SELECT c.relname, a.attname::text, pg_catalog.pg_get_userbyid(x.grantee)::text, x.privilege_type, "
        "x.is_grantable "
        "FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
        "CROSS JOIN LATERAL pg_catalog.aclexplode(a.attacl) x "
        "WHERE c.relnamespace = 'public'::regnamespace AND a.attacl IS NOT NULL AND NOT a.attisdropped "
        "AND x.grantee <> 0 AND pg_catalog.pg_get_userbyid(x.grantee) = ANY(%s)", (list(RUNTIME_ROLES),))
    rows = cur.fetchall()
    column_grants = [tuple(r[:4]) for r in rows]
    column_grantable = {(r[0], r[2], r[3]) for r in rows if r[4]}
    # Granted to PUBLIC, on anything in public an extension doesn't own.
    cur.execute(
        "SELECT c.relname, c.relkind, x.privilege_type FROM pg_catalog.pg_class c "
        "CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) x "
        "WHERE c.relnamespace = 'public'::regnamespace AND x.grantee = 0 AND c.relkind IN ('r', 'p', 'v', 'm', 'S') "
        "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend d WHERE d.classid = 'pg_catalog.pg_class'::regclass "
        "                AND d.objid = c.oid AND d.deptype = 'e') "
        "UNION ALL SELECT c.relname, c.relkind, x.privilege_type FROM pg_catalog.pg_attribute a "
        "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid CROSS JOIN LATERAL pg_catalog.aclexplode(a.attacl) x "
        "WHERE c.relnamespace = 'public'::regnamespace AND a.attacl IS NOT NULL AND NOT a.attisdropped AND x.grantee = 0 "
        "AND c.relkind IN ('r', 'p', 'v', 'm') "
        "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend d WHERE d.classid = 'pg_catalog.pg_class'::regclass "
        "                AND d.objid = c.oid AND d.deptype = 'e')")
    public_grants: dict = {}
    for rel, relkind, priv in cur.fetchall():
        public_grants.setdefault(rel, {"kind": relkind, "privs": set()})["privs"].add(priv)
    cur.execute(
        "SELECT t.relname, s.relname FROM pg_catalog.pg_depend d "
        "JOIN pg_catalog.pg_class s ON s.oid = d.objid AND s.relkind = 'S' "
        "JOIN pg_catalog.pg_class t ON t.oid = d.refobjid "
        "WHERE d.classid = 'pg_catalog.pg_class'::regclass AND d.refclassid = 'pg_catalog.pg_class'::regclass "
        "AND d.deptype IN ('a', 'i') AND t.relnamespace = 'public'::regnamespace")
    sequences: dict = {}
    for t, s in cur.fetchall():
        sequences.setdefault(t, []).append(s)
    cur.execute(
        "SELECT c.relname, pg_catalog.pg_get_userbyid(x.grantee)::text, x.privilege_type "
        "FROM pg_catalog.pg_class c CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) x "
        "WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'S' AND x.grantee <> 0 "
        "AND pg_catalog.pg_get_userbyid(x.grantee) = ANY(%s)", (list(RUNTIME_ROLES),))
    seq_grants: dict = {}
    for s, role, priv in cur.fetchall():
        seq_grants.setdefault((s, role), set()).add(priv)
    cur.execute("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(%s)", (list(RUNTIME_ROLES),))
    roles = sorted(r[0] for r in cur.fetchall())
    return {"relations": relations, "policies": policies, "grants": grants, "column_grants": column_grants,
            "column_grantable": column_grantable, "sequences": sequences, "seq_grants": seq_grants, "roles": roles,
            "public_grants": public_grants}


def wanted_sequences(state: dict, want: Wanted) -> dict:
    """{(sequence, role): {"USAGE"}} for each table the role may INSERT into,
    at table level or on some columns (an INSERT on listed columns still
    draws the table's serial default)."""
    out = {}
    inserts = {key for key, privs in want.grants.items() if "INSERT" in privs}
    inserts |= {(t, role) for t, role, priv in (want.column_grants or {}) if priv == "INSERT"}
    for t, role in inserts:
        for s in state["sequences"].get(t, []):
            out[(s, role)] = {"USAGE"}
    return out


# ── What differs ───────────────────────────────────────────────────────────

def plan(state: dict, want: Wanted) -> dict:
    """{relation: [action, ...]} for what differs. Actions:
    ("rls_on",), ("no_force",), ("drop", policy), ("create", Want),
    ("grants", role, privileges) (revoke all, then grant these; empty to revoke),
    ("seq", sequence, role, privileges)."""
    out: dict = {}
    rels = state["relations"]
    for t in sorted(set(want.policies) | set(want.rls) | set(state["policies"])):
        acts = []
        if t in want.rls and t in rels:
            if not rels[t]["rls"]:
                acts.append(("rls_on",))
            if rels[t]["force"]:
                acts.append(("no_force",))
        have = {p["name"]: p for p in state["policies"].get(t, []) if p["name"] in AUDIENCE}
        wanted = want.policies.get(t, {})
        for name, p in sorted(have.items()):
            if not matches(wanted.get(name), p):
                acts.append(("drop", name))
        for name, w in sorted(wanted.items()):
            if not matches(w, have.get(name, {})):
                acts.append(("create", w))
        if acts:
            out.setdefault(t, []).extend(acts)
    have_cols: dict = {}
    for rel, column, role, priv in state["column_grants"]:
        have_cols.setdefault((rel, role, priv), set()).add(column)
    keys = set(want.grants) | set(state["grants"])
    for rel, role in sorted(keys):
        if rel not in rels:
            continue
        w = want.grants.get((rel, role), frozenset())
        h = state["grants"].get((rel, role), {"privs": set(), "grantable": False})
        if set(h["privs"]) != set(w) or h["grantable"]:
            out.setdefault(rel, []).append(("grants", role, frozenset(w)))
            # REVOKE ALL takes the role's column grants with it; re-grant them
            # after, so healing a stray table grant doesn't lose those.
            for (r, ro, priv), columns in (want.column_grants or {}).items():
                if r == rel and ro == role:
                    out[rel].append(("columns", role, priv, frozenset(have_cols.get((r, ro, priv), ())),
                                     frozenset(columns)))
    want_cols = want.column_grants or {}
    for key in sorted(set(have_cols) | set(want_cols)):
        rel, role, priv = key
        if rel not in rels:
            continue
        h, w = frozenset(have_cols.get(key, set())), frozenset(want_cols.get(key, frozenset()))
        grantable = key in state.get("column_grantable", ())
        if h != w or grantable:
            out.setdefault(rel, []).append(("columns", role, priv, h, w, grantable))
    for rel, held in sorted(state.get("public_grants", {}).items()):
        out.setdefault(rel, []).append(("public_revoke", ", ".join(sorted(held["privs"])), held["kind"]))
    seqs = wanted_sequences(state, want)
    for key in sorted(set(seqs) | set(state["seq_grants"])):
        s, role = key
        if set(state["seq_grants"].get(key, set())) != set(seqs.get(key, set())):
            out.setdefault(s, []).append(("seq", s, role, frozenset(seqs.get(key, set()))))
    return out


def _apply(cur, rel: str, acts: list) -> None:
    for a in acts:
        kind = a[0]
        if kind == "rls_on":
            cur.execute(f'ALTER TABLE public."{rel}" ENABLE ROW LEVEL SECURITY')
        elif kind == "no_force":
            cur.execute(f'ALTER TABLE public."{rel}" NO FORCE ROW LEVEL SECURITY')
        elif kind == "drop":
            cur.execute(f'DROP POLICY IF EXISTS {a[1]} ON public."{rel}"')
        elif kind == "create":
            w: Want = a[1]
            cur.execute(f'DROP POLICY IF EXISTS {w.name} ON public."{rel}"')
            check = f" WITH CHECK ({w.check})" if w.check is not None else ""
            using = f" USING ({w.using})" if w.using is not None else ""
            cur.execute(f'CREATE POLICY {w.name} ON public."{rel}" AS PERMISSIVE FOR {w.sql_cmd()} '
                        f"TO {w.role}{using}{check}")
            cur.execute("SELECT pg_catalog.pg_get_expr(p.polqual, p.polrelid), "
                        "pg_catalog.pg_get_expr(p.polwithcheck, p.polrelid) FROM pg_catalog.pg_policy p "
                        "WHERE p.polrelid = %s::regclass AND p.polname = %s", (f'public."{rel}"', w.name))
            qual, withcheck = cur.fetchone()
            cur.execute(f'COMMENT ON POLICY {w.name} ON public."{rel}" IS %s', (marker(w, qual, withcheck),))
        elif kind == "grants":
            role, privs = a[1], a[2]
            cur.execute(f'REVOKE ALL ON public."{rel}" FROM {role}')
            if privs:
                cur.execute(f'GRANT {", ".join(sorted(privs))} ON public."{rel}" TO {role}')
        elif kind == "columns":
            role, priv, have, wanted = a[1], a[2], a[3], a[4]
            if have:
                cols = ", ".join(f'"{c}"' for c in sorted(have))
                cur.execute(f'REVOKE {priv} ({cols}) ON public."{rel}" FROM {role}')
            if wanted:
                cols = ", ".join(f'"{c}"' for c in sorted(wanted))
                cur.execute(f'GRANT {priv} ({cols}) ON public."{rel}" TO {role}')
        elif kind == "public_revoke":
            # REVOKE ALL takes column-level grants with it, and no role here
            # is meant to hold anything through PUBLIC.
            on = "SEQUENCE " if a[2] == "S" else ""
            cur.execute(f'REVOKE ALL ON {on}public."{rel}" FROM PUBLIC')
        elif kind == "seq":
            s, role, privs = a[1], a[2], a[3]
            cur.execute(f'REVOKE ALL ON SEQUENCE public."{s}" FROM {role}')
            if privs:
                cur.execute(f'GRANT {", ".join(sorted(privs))} ON SEQUENCE public."{s}" TO {role}')


def open_policies(state: dict, want: Wanted) -> list[tuple[str, str, tuple]]:
    """[(table, policy, roles)] for every permissive policy on a public table
    that applies to PUBLIC or to a runtime role and isn't exactly one app
    upkeep made (a1/a2 review: a policy with no TO clause is stored as PUBLIC,
    so `CREATE POLICY x ON mcp_tokens USING (true)` opened every token to
    hh_app). Upkeep doesn't drop what it didn't make; it says so, loudly, and
    the catalog check fails on it."""
    runtime = set(RUNTIME_ROLES)
    out = []
    for t, pols in sorted(state["policies"].items()):
        for p in pols:
            if not p.get("permissive", True):
                continue
            roles = set(p.get("roles") or ())
            if not (roles & ({"public"} | runtime)):
                continue
            if p["name"] in AUDIENCE and matches(want.policies.get(t, {}).get(p["name"]), p):
                continue
            out.append((t, p["name"], tuple(sorted(roles))))
    return out


LOCK_TIMEOUT = "5s"
# After a boot where a table was busy: the delays before each further try.
# Runs on the startup thread and ends, so a table held by a long query heals
# without waiting for the next deploy. Not a schedule.
UPKEEP_RETRY_S = (15, 60, 240)


def stale_on(policies_by_table: dict, foreign: dict, tables) -> list:
    """Tables among `tables` holding an app-audience policy that isn't what
    upkeep wants today: sql_reader.problems() refuses reader queries on
    those, so the reader path repairs them (QA a2a: one stale policy whose
    startup upkeep hit a lock refused run_sql_query until restart)."""
    out = []
    for t in sorted(tables):
        for p in policies_by_table.get(t, []):
            if p["name"] in AUDIENCE and not matches(foreign.get(t, {}).get(p["name"]), p):
                out.append(t)
                break
    return out


def ensure(conn, lists: dict, only=None) -> dict:
    """Put the catalog in the wanted state, as the owner. Alters only what
    differs; each relation in its own transaction, under a lock timeout, so
    a busy table is skipped (and reported) rather than waited on. `only`:
    limit the changes to these relations (the reader path's repair).
    Returns {"changed": [relations], "failed": {relation: error}, "skipped": reason | None}."""
    cur = conn.cursor()
    state = read(cur)
    conn.rollback()
    missing = [r for r in RUNTIME_ROLES if r not in state["roles"]]
    if missing:
        logger.error("app_rls: runtime roles missing (%s); upkeep skipped", ", ".join(missing))
        return {"changed": [], "failed": {}, "skipped": f"roles missing: {', '.join(missing)}"}
    want = desired_from_lists({n: {"kind": r["kind"], "has_user_id": r["has_user_id"], "columns": r["columns"]}
                               for n, r in state["relations"].items()}, lists)
    todo = plan(state, want)
    if only is not None:
        todo = {rel: acts for rel, acts in todo.items() if rel in set(only)}
    was_open = bool(open_policies(state, want))
    changed, failed = [], {}
    for rel, acts in todo.items():
        try:
            cur.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
            _apply(cur, rel, acts)
            conn.commit()
            changed.append(rel)
        except Exception as e:  # noqa: BLE001
            conn.rollback()
            failed[rel] = f"{type(e).__name__}: {str(e).splitlines()[0][:160]}"
    if was_open:
        # What is still there after upkeep, not what upkeep just replaced:
        # a policy of ours from the previous release reads as open until then.
        state = read(cur)
        conn.rollback()
        # A table upkeep couldn't reach, or wasn't asked to, is reported as
        # that below, not as someone else's policy: only a policy upkeep had
        # its chance at and left is one it didn't make.
        scope = None if only is None else set(only)
        stray = [(t, n, r) for t, n, r in open_policies(state, want)
                 if t not in failed and (scope is None or t in scope)]
        if stray:
            logger.error("app_rls: %d permissive polic(ies) open to PUBLIC or a runtime role that upkeep didn't "
                         "make; they widen what those roles read: %s", len(stray),
                         "; ".join(f"{t}.{n} ({', '.join(r)})" for t, n, r in stray[:10]))
    if failed:
        logger.error("app_rls: upkeep could not change %d relation(s): %s", len(failed),
                     "; ".join(f"{k} ({v})" for k, v in sorted(failed.items())[:10]))
    elif changed:
        logger.info("app_rls: upkeep changed %d relation(s)", len(changed))
    return {"changed": changed, "failed": failed, "skipped": None}


def retry_failed(conn, lists: dict, failed, sleep=time.sleep) -> list:
    """Startup upkeep could not lock these relations: try them again a few
    times. Returns what is still undone, which the next boot would also fix."""
    remaining = sorted(failed)
    for delay in UPKEEP_RETRY_S:
        if not remaining:
            break
        sleep(delay)
        try:
            remaining = sorted(ensure(conn, lists, only=remaining)["failed"])
        except Exception as e:  # noqa: BLE001
            logger.error("app_rls: upkeep retry failed: %s", type(e).__name__)
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
    if failed and not remaining:
        logger.info("app_rls: upkeep retry repaired %d relation(s)", len(list(failed)))
    return remaining


# ── Runtime role logins (HUD-438 (c)) ──────────────────────────────────────

def role_password(role: str) -> str:
    """Derive a runtime role's password from JWT_SECRET_KEY (HUD-438 section 1).

    Never stored in the database or env; sent to Postgres only as a SCRAM-SHA-256
    verifier so the cleartext password never appears in SQL logs.
    """
    if role not in RUNTIME_ROLES:
        raise ValueError(f"not a runtime role: {role!r}")
    key = (os.environ.get("JWT_SECRET_KEY") or "").encode()
    if not key:
        raise RuntimeError("JWT_SECRET_KEY is required to derive runtime role passwords")
    return hmac.new(key, f"app-role:{role}:v1".encode(), hashlib.sha256).hexdigest()


# Default session timeouts for runtime roles (HUD-523), sent via libpq
# startup `options` in `role_dsn()`. Because startup options become the
# session reset value, `DISCARD ALL` and `RESET statement_timeout` restore
# them while `pg_roles.rolconfig` stays empty (strict m241 / rls_catalog).
# Legitimate multi-minute bulk genome/export operations widen locally with
# `SET LOCAL statement_timeout = '...'`.
ROLE_TIMEOUTS: dict[str, tuple[int, int]] = {
    # role: (statement_timeout_ms, idle_in_transaction_session_timeout_ms)
    APP: (60_000, 120_000),
    AUTH: (15_000, 30_000),
    OPS: (60_000, 120_000),
}


def role_connect_options(role: str) -> str:
    """libpq `options` string carrying the runtime role's default timeouts."""
    stmt_ms, idle_tx_ms = ROLE_TIMEOUTS[role]
    return f"-c statement_timeout={stmt_ms} -c idle_in_transaction_session_timeout={idle_tx_ms}"


_ALLOWED_LOCAL_TIMEOUTS: frozenset[str] = frozenset({"5min", "10min", "15min", "30min"})


def set_local_timeouts(
    conn,
    *,
    statement: Optional[str] = None,
    idle_in_transaction: Optional[str] = None,
) -> None:
    """Widen transaction-scoped Postgres timeouts on psycopg2 connections;
    no-op on SQLite or in-memory test stubs."""
    raw = getattr(conn, "_conn", conn)
    if not any(cls.__module__.startswith("psycopg2") for cls in type(raw).__mro__):
        return
    if statement is not None:
        if statement not in _ALLOWED_LOCAL_TIMEOUTS:
            raise ValueError(f"unsupported statement_timeout budget: {statement!r}")
        conn.execute(f"SET LOCAL statement_timeout = '{statement}'")
    if idle_in_transaction is not None:
        if idle_in_transaction not in _ALLOWED_LOCAL_TIMEOUTS:
            raise ValueError(f"unsupported idle_in_transaction_session_timeout budget: {idle_in_transaction!r}")
        conn.execute(f"SET LOCAL idle_in_transaction_session_timeout = '{idle_in_transaction}'")


def role_dsn(owner_dsn: str, role: str, password: Optional[str] = None) -> str:
    """Build a Postgres DSN pointing at the same server/db as `owner_dsn`,
    logging in as `role` with its derived password and default timeouts."""
    pw = role_password(role) if password is None else password
    parts = urlsplit(owner_dsn)
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port is not None else ""
    netloc = f"{quote(role, safe='')}:{quote(pw, safe='')}@{host}{port}"
    query = parts.query
    if role in ROLE_TIMEOUTS:
        default_opts = role_connect_options(role)
        params = parse_qsl(query, keep_blank_values=True)
        merged = []
        seen_opts = False
        for k, v in params:
            if k == "options":
                seen_opts = True
                v = f"{default_opts} {v}".strip()
            merged.append((k, v))
        if not seen_opts:
            merged.append(("options", default_opts))
        query = urlencode(merged, quote_via=quote)
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def ensure_runtime_logins(conn) -> None:
    """Grant LOGIN and set the derived SCRAM-SHA-256 password on hh_app,
    hh_auth and hh_ops (HUD-438 (c)). Runs as the owner at boot.

    Intentionally alters ONLY LOGIN and PASSWORD — never strips tampered
    attributes like BYPASSRLS or CREATEDB, so `refuse_unsafe_db_role` still
    catches and refuses an unsafe role.
    """
    from psycopg2 import sql as _sql
    from . import sql_reader
    cur = conn.cursor()
    try:
        cur.execute("SET LOCAL lock_timeout = '5s'")
        for role in RUNTIME_ROLES:
            verifier = sql_reader.scram_verifier(role_password(role))
            cur.execute(
                _sql.SQL("ALTER ROLE {} LOGIN PASSWORD %s").format(_sql.Identifier(role)),
                (verifier,),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
