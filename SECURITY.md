# Security and privacy for self-hosted Autome

This inventory describes how the code handles personal information. Actual
isolation depends on the database role, configuration and integrations used
by each deployment. Review these settings before storing health records.
Use synthetic inputs when reporting a problem. Keep credentials, private
reports, logs and transcripts out of public issues.

## Database roles and isolation

- The app connects as one role that **owns every table** and so bypasses RLS
  (nothing uses `FORCE ROW LEVEL SECURITY`): `backend/services/sql_reader.py:24-28`.
  That role is not a superuser and holds no BYPASSRLS (it has CREATEROLE to
  manage readers): `backend/services/sql_reader.py:26-28`, proven by
  `backend/test_rls_catalog_pg.py`.
- So for every path except `run_sql_query`, isolation is **app-enforced**: each
  query has to carry `WHERE user_id = <the caller>`. RLS today guards only the
  per-person SQL reader roles.
- Open item (**HUD-438**): give the app's connection a non-owner role and a
  per-request user context, so a missing `WHERE user_id` returns nothing
  instead of everyone's rows. Design: `docs/design/hud-438-app-rls.md`.
  - **In place (a1), no change to what any query returns yet:**
    - Every app connection is a `db_context.HHConnection`: the pool
      (`backend/database.py`, `_get_pool`) and the MCP tools' connection
      (`mcp_server/dna_server.py`, `_connect_app`).
    - Each transaction is tied to one principal, the person, from a
      ContextVar.
    - In `shadow` mode (when the app connects as the owner), a
      transaction with no person, or a person change inside one, is only
      counted and logged, by caller.
    - In `bound` mode the person is set as transaction-local `hh.user_id`.
      A change inside a transaction raises, and is never re-bound.
    - A connection handed back to the pool is rolled back and `DISCARD ALL`ed
      (`return_raw_connection`, and the `get_connection` reuse path).
    - WITH HOLD cursors are refused.
    - m241 made the runtime roles `hh_app`, `hh_auth` and `hh_ops` as
      NOLOGIN; nothing connects as them yet.
  - **In place (a2a), still no change to what any query returns** (the
    owner bypasses all of it):
    - `backend/services/app_rls.py` keeps, at startup, as the owner:
      - `hh_app_own_rows` on every plain table with a `user_id`;
      - the same through the parent for parent-owned children;
      - `id = me` on `users`;
      - `hh_app_team` on the team workspace;
      - `hh_ops_all` (SELECT under a reason marked `reads_all`, none today, or
        for one named person under a `reads_subject` reason);
      - the matching grants.

      Each policy has USING and WITH CHECK under a marker. Materialized
      views, undo logs and auth tables without a `user_id` get no grant.
    - m244 made every view `security_invoker`. Before, the decoys view read
      every person's variants for whoever it was granted to.
    - Genome matviews refresh through `hh_admin.refresh_genome_views()`, a
      fixed list, and account deletion fails (and is retried) if the
      refresh fails. Before, a failed refresh let it finish with the person's
      genome still in the matviews.
    - `rls_catalog` and `sql_reader.problems()` accept exactly those policies
      and check the runtime roles' flags, memberships, grants, definer
      functions, schema privileges, views, default privileges and indexes.
    - Any other permissive policy that applies to PUBLIC or a runtime role
      fails the catalog check and is logged at ERROR by upkeep. A
      `CREATE POLICY` with no `TO` clause is PUBLIC; one on `mcp_tokens`
      handed hh_app another person's token in the review's probe.
    - `users`: hh_app may UPDATE only `activated_at`, `activation_sources`
      and `activation_client`, never `id`, `kind`, `slug`, `email` or
      `analytics_id`.
    - `geocode_cache` is derived from people's locations: a ~1 km grid of
      places someone has been, shared by everyone. hh_app may only read it
      and insert a missing cell (`services/location.py` inserts with
      `ON CONFLICT DO NOTHING`). It can't update or delete one.
    - Carried reference tables (`snpedia_annotations`, `gnomad_frequencies`,
      `alphamissense_scores`, `alphagenome_avi_scores`) have RLS; `gnomad_frequencies`
      and `alphagenome_avi_scores` grant `hh_app` SELECT + INSERT only (`ON CONFLICT DO NOTHING`,
      no UPDATE/DELETE) and `hh_readers` see only rows matching their own `variants`.
      `gencode_features` is pure genome-wide GENCODE v46 reference data (shared read-only).
    - Known limits, for (b) and HUD-439:
      - hh_app can write its own rows of audit and bookkeeping tables;
      - only Python checks that a cross-user reason is registered;
      - APOE gating on the app path stays in code;
      - a unique key without `user_id` can confirm someone else's row exists;
      - the three genome-view refreshes run sequentially in one call (upgraded
        to `REFRESH MATERIALIZED VIEW CONCURRENTLY` in m259 so concurrent
        readers are never blocked).

      All in `docs/design/hud-438-app-rls.md` §3.1.
  - **In place (a2b), still no change to what any query returns:**
    - `app_rls.AUTH_SPEC` gives `hh_auth` one `hh_auth_keyed` policy per
      credential table. A row is reachable only when it matches the credential
      the transaction presents, through `hh.auth_email` (an address) or
      `hh.auth_key` (a token, code or client id), or is one step from it: a
      `users` row through a linked address. An unset setting matches nothing.
      The app does not connect as hh_auth until (b).
    - Grants are per column, except table-level DELETE on `oauth_states`.
      hh_auth never reads a provider token, and UPDATE never covers `id`,
      `user_id`, `kind`, `email` or `slug`. `rls_catalog` checks both on what
      the catalog holds.
    - Booting with `HH_DB_ROLE=app` stops unless the pool logs in as `hh_app`,
      row-level security applies to it, the three runtime roles are safe and own
      nothing in `public`, and the whole catalog check is clean
      (`database.refuse_unsafe_db_role`, `refuse_on_catalog_problems`). A check
      that can't run refuses too. The role check runs for any process that opens
      the pool, before migrations; the whole-catalog check runs only at the web
      app's startup. The setting doesn't change the connection, so
      the check refuses an incompatible role.
    - `GET /api/operator/health` (operator-only, 404 otherwise) reports the
      role, the context mode, when the catalog check ran and its problem
      count, and the context counters. No person, no query text. The catalog
      check runs once per boot, reporting only.
    - `backend/test_two_user_isolation_pg.py` compares every caller with no
      person against `KNOWN_MISSING_CONTEXT`, a list that can only shrink.
  - **In place ((b), first slice: the sign-in paths).** No query's result
    changes when the app connects as the owner:
    - `db_context.auth_bound` / `bind_auth_for_request` present a credential
      for hh_auth. An address is bound only from a verified JWT, Google's
      userinfo (an unsigned HTTPS response from Google, fetched with the token
      from the code exchange), the signed waitlist token or the single user's
      own config. A jti is bound after JWT verification, and an Oura account
      after the webhook signature check.
    - `source` is a literal the caller chooses. `db_context` checks it against
      the table, and `test_db_context_lint` pins each address, jti and Oura
      binding to its site and its exact expression, refusing anything computed.
      A value that reaches that expression by a wrong path is still review's to
      catch; a `presented` or `minted` key is pinned only by its table.
    - A value too long to bind, holding a NUL or that won't encode binds no
      key, so the lookup finds nothing and the route refuses as before.
    - Every transaction's binding writes both credential settings, empty unless
      it is presenting one. `hh.auth_key` is `<table>:<value>`, so a value
      presented for one table can't match another's column.
    - hh_auth no longer inserts `user_identities` (a keyed insert could attach
      an address to anyone); that insert runs as the person. It inserts
      `access_grants` only through `hh_auth_invite_insert`: `source = 'invite'`,
      the presented invite code, which must be live and unredeemed, and its own
      inviter. It may also write a waitlist confirmation
      for the presented address (`email_outbox`, no `user_id`).
    - Writes before a person exists moved to the person (`mcp_tokens`,
      refresh tokens, codes, the mobile code) or to a registered reason
      (`app_rls.OPS_SPEC`: the allowlist and revoked-session lists, consent and
      binding a client, the inviter's name on a landing page).
      `hh_ops_all` is now an allowlist of reasons marked `reads_all`, empty
      today, so no reason reads across people's tables for everyone. One
      `reads_subject` reason, `op.support_granted`, reads one named person's
      tables through it, only while that person has a live support grant
      (below). Each reason has its own
      per-command policy (`hh_ops_scoped_select`, `_insert`, `_update`,
      `_delete`), so a reason that may read can't delete. `auth.purge` is held
      by the policy to expired rows and refresh tokens revoked over 30 days ago.
      `users` is per column for hh_ops, and each reason's rows are
      narrowed: `invite.redeemed_names` to people who redeemed that inviter's
      codes (the inviter travels in `hh.ops_subject`).
      Columns are granted per role, so a column one reason needs is readable
      under another on the rows that reason can see. A public invite link's
      inviter name binds the code as hh_auth, not a reason. While the code is
      live and unredeemed, that key reaches the inviter's `users` row through
      hh_auth's column grants, email included, not only the name. An inviter's
      list shows `safe_first_name` of who joined. `oauth.approve_client` binds
      only a client nobody owns, and only to the person it names; consent is
      written after, as the person.
    - Upkeep revokes grants to PUBLIC on relations and sequences in `public`,
      at table and column level, except objects an extension owns.
    - Production still connects as the owner in shadow mode, so none of this
      applies yet; `backend/test_hh_auth_real_queries_pg.py` runs the real
      routes under each role.
  - **In place ((b), second slice):** a person's own invite codes
    (`hh_app_inviter`), and their waitlist answers and grant by their own or a
    linked and verified address (`hh_app_own_address`, per column). hh_app may
    insert an identity only for its own account address, and can't rewrite an
    identity's address. A public share card binds
    its token (`bio_age_cards` by `hh.auth_key`), which also reaches the card's
    owner's row and its invite code, by column, only while the card is live. Expired credentials and
    sign-in state are removed by `credential_purge.sweep` on the existing hourly
    account job, under `auth.purge`. hh_auth no longer has `revoked_sessions`
    DELETE, and logout no longer purges.
    `KNOWN_MISSING_CONTEXT` is empty. That list is a per-function lower bound
    from a sweep that overrides auth, so empty is not done.
  - **In place ((b), operator paths):** every `require_operator*` route is
    listed in `test_db_context_lint.OPERATOR_ROUTE_ACCESS`, either as the
    operator's own person (their rows and the team workspace) or with the
    reasons it holds. `op.waitlist`, `op.invites`, `op.biomarkers`, `op.support`,
    `op.support_granted`, `op.costs` and `op.oura_webhooks` each have
    their own per-command policy in `app_rls.OPS_SPEC`; column grants are per
    role, so a column one reason needs is readable under another on the rows
    that reason can see. `biomarker_aliases` is a shared table with no RLS (a
    policy there would leave the SQL tool's readers with zero rows), so any
    hh_ops connection can write its approved columns, not only `op.biomarkers`.
    A granted support read binds the person who granted it (`hh.ops_subject`),
    and `hh_ops_all` lets it read all of that person's tables, and no one
    else's, while that person has a live grant in `support_grants`, in the
    policy itself (one grant opens all of that person's tables to the reason;
    which record it opens is held by the code). Without a live grant the
    reason still reads that person's `support_grants`, `support_requests` and
    `support_access_log` through its own scoped policy, to answer `no_grant`
    and count reads; those hold no record contents. Row limits keep a body in
    `email_outbox` from other reasons: `op.waitlist` sees rows with no user id,
    `op.support` the support kinds, `sweep.account` the account_deleted notice;
    each reason's reach is written out in `test_ops_spec_pinned`. Runtime role
    connections (`app_rls.role_dsn`) set default `statement_timeout` and
    `idle_in_transaction_session_timeout` via libpq startup options (`hh_app`
    and `hh_ops`: `60s` / `120s`; `hh_auth`: `15s` / `30s`) while leaving
    `pg_roles.rolconfig` empty; multi-minute bulk genome/export jobs widen
    locally via `SET LOCAL`. Routes for
    the waitlist, invites and the biomarker queue take only the operator's own
    session (`require_operator_hidden`), never an MCP or connector token.
    `backend/test_role_coverage_pg.py` calls operator routes and
    person GETs twice, as the owner and under the roles, and fails on an answer
    that differs. For operator routes a 500 from both fails too, apart
    from its named lists (`KNOWN_ROLE_GAPS`, which only shrinks; `NOT_COMPARABLE`,
    routes that start a thread or process; `BOTH_FAIL`, calls that can't succeed
    on a test database). A person's GET has only matching answers to compare:
    its seed is marker text, so some of those answer 500 both ways.
  - **In place ((b), person writes):** a person's request can't write shared
    reference tables. A blood upload files the person's rows as the person;
    the registry seed and the alias and review-queue tally run on their own
    connection under `upload.biomarker_names`, the tally after the person's
    commit, best effort. `supplements.seed_mappings` does the same for the
    supplement mappings. `gnomad_frequencies` is an insert-only cache for
    hh_app, like `geocode_cache`. The role coverage test sweeps every person
    write route, roles first.
  - **In place ((b), the rest):** account deletion and its hourly resume run
    under `account.delete`, held to one person (`hh.ops_subject`): a DELETE
    policy on every table with an owner, the person's rows only. Rows found by
    address are held to the subject's addresses
    (`hh_ops_subject_addresses()`: their account, identities and the deletion
    record), `email_outbox` and `email_preferences` also by `user_id`, and
    `email_events` through recipient or outbox row. The task workspace is held
    by id: owner, creator, or the subject's projects. Before deletion removes
    files, `account.file_guard` reads other people's addresses and wiki images
    on its own connection, and refuses to plan if the read is empty, shows
    only the person going, misses an identity's account, or misses one of
    the person's own wiki images. A dropped reader role goes through
    `hh_admin.drop_reader`, usable only by that reason for that person
    (m245); before m245 it is the owner's plain DROP ROLE. Other people's rows
    that only point at the person (their task's assignee, a grant's inviter,
    the redeemer on a code someone else minted) lose the pointer through
    `hh_admin.detach_person` (m245), held to that reason, that person and an
    open deletion; `account.delete` itself reads and writes none of those
    rows. An export runs as the person; the address-keyed rows
    and the task workspace come through `account.export` on their own
    connection. Every thread that does the person's or a reason's work starts
    with `spawn`, with no inherited principal; a job's heartbeat and workers
    copy their job's context (`spawn_inheriting`, `submit_inheriting`). What
    still starts a thread or process with no principal is listed in
    `test_db_context_lint.UNBOUND_BACKGROUND`, each with why it touches no
    database or binds itself. The cost snapshot reads rows-per-person through
    `hh_admin.owner_row_counts`, and every account's address from `users` and
    `user_identities`, with no row limit, under `costs.snapshot`. The PostHog
    sender resolves ids and addresses under `analytics.resolve`, which reads
    every account's address from `users`, `user_identities`, `access_grants`
    and `waitlist` with no row limit, only when a batch has events. The
    pipeline-version reconcile runs under `maintenance`, and it needs the owner
    connection at (c). hh_app's reads of two genome matviews go through
    security-barrier views over them, whose filter is the bound person; the
    code reads those views only when bound to a role. Bulk
    loads go through `copy_via_temp` once bound to a role, so the policy's
    WITH CHECK holds them; scripts and the pipeline's entry points run as the
    owner by importing `backend/db_owner.py`, which no app module may import.
  - **In place ((b), sweeps):** background passes find people under a named
    reason, then do the work as each person (weather, location, Oura,
    gratitude, the digest, the Genome Computer poll). Those reasons read the
    ids and the columns that pick who is due; the digest reads its one
    preference key and gratitude its two. A poll re-reads the whole row as
    its person. One person's
    failed connection or error stays theirs.
    Passes that are one list by nature hold a reason with per-command grants
    (mail dispatch, events and retention, account exports and prunes, nutrition
    imports, interrupted uploads, insights runs a restart killed, cost
    retention, support pruning). No new schedule.
    `test_db_context_lint` lists every startup handler and cron route and how
    it reaches the database, and every thread and process start.
  - **Query bugs, not injection.** This makes a missing
    owner filter return nothing. An injected statement could still set the
    context itself.
- Open item: `pg_stat_activity` shows a connection's current query text,
  literal values included (psycopg2 interpolates on the client), to every
  other connection of the same role and to members of `pg_read_all_stats`.
  Today that is the owner's own connections. At HUD-438 (c) it is every
  hh_app request seeing the others'. Review permissions with your database administrator.
  `rls_catalog.notices()` reports it until then.

---

## 1. HTTP API

**Mechanism**
- Every credential becomes a user id on the server side, never from the
  request: `backend/auth/dependencies.py`.
  - `resolve_person` (:70) maps an address to a user id via `user_identities`,
    then `users`.
  - Session cookie: `_session_user` (:311), JWT with `token_type == "session"`,
    checked against the revocation list.
  - Bearer (app or MCP token): `_bearer_user` (:328).
  - `_admitted` (:266) is the gate every request passes: refuses a missing
    user id, refuses non-person principals and `.invalid` addresses, requires the allowlist.
  - Entry points: `require_auth` (:369), `get_current_user`, `get_mcp_user`,
    `get_optional_user`; operator gates `require_operator` (:423),
    `require_operator_hidden` (:474, operator's own cookie or app token only,
    never an MCP token).
  - Each of these binds the database principal to the user it returns, and
    only to that one (`_bound`, HUD-438). The binding is set-once per
    request: a second, different person (cookie A with bearer B) is a 400.
    The token lookups before it run under `db_context.pre_auth()`.
    `require_operator_hidden` looks at both credentials and binds only the
    one it hands the route. Tested by
    `backend/auth/test_principal_binding.py`.
- Routers filter on the user id from `Depends(require_auth)`. Examples:
  - `backend/routers/blood_tests.py:96` (`WHERE r.user_id = ?`); single
    report `:112` (`WHERE id = ? AND user_id = ?`), children read only after it.
  - `backend/routers/diary.py:236`, `backend/routers/supplements.py`
    (cached/uploaded product images live per-user under
    `<UPLOAD_DIR>/<user_hash>/supplement_images/` and are served only via
    `GET /api/supplements/{id}/image/{filename}` after validating the filename
    pattern and matching `supplement_definitions.user_id` + `image_url`;
    `POST /api/supplements/{id}/image` verifies ownership and magic bytes;
    outbound fetches for `POST /api/supplements/{id}/refresh-image` and
    create/update run through `safe_fetch` + `curl --resolve`;
    `POST /api/supplements/scan-label` sniffs magic bytes, refuses a photo
    over 52 megapixels from its header before decoding
    (`backend/services/image_guard.py`), re-encodes every photo so no
    metadata (EXIF location, time and device, XMP, ICC, comments) goes to
    the model, and reads bottle
    photos through tool-less `extract_with_images` with fallback daily cap;
    a food estimate photo or progress photo over 3.75 MB passes the same
    pixel check before it is resized; one under 3.75 MB is never opened,
    and its original bytes, EXIF included, go to the model and to disk;
    `POST /api/supplements/parse-text` takes typed medication or supplement
    text (16 KB body, 1,000 characters), fenced as data, through tool-less
    `extract_text`, 30 an hour per person, under the same fallback daily cap;
    `GET /api/supplements/context` and `GET /api/supplements/{id}/impact` are
    owner-scoped and APOE-gated via `services.disclosure`;
    `POST /api/supplements/{id}/stop|resume|merge` write only through
    `services.supplement_stack` with ownership checks on both source and target),
    `backend/routers/workout_videos.py` (HUD-504: workout exercise and set
    videos live in private Cloudflare R2 under opaque per-user keys
    `u/<user_id>/workouts/<workout_id>/<uuid>.<ext>` with no public bucket
    domain; `POST /api/workouts/log/{workout_id}/videos/prepare` is per-user
    rate-limited, reaps expired pending uploads from DB and R2, checks
    workout/set ownership, allowlisted video MIME, 250 MB clip cap, 20 clips
    per workout, and 5 GB per-user quota before issuing a 10-min SigV4
    presigned PUT locked to exact `Content-Type` and `Content-Length`;
    `/complete` is rate-limited, rejects expired pending sessions, re-verifies
    quotas, checks object size via R2 HEAD and strict ISO BMFF / WebM magic
    bytes via Range GET, and deletes invalid objects; reads and `PATCH`
    operate only on `status = 'ready'` rows and return 15-min presigned GET
    URLs scoped to `user_id` with `response-content-disposition=inline` and
    allowlisted `response-content-type`; workout deletion removes backing R2
    objects and account deletion tracks failed R2 deletes for hourly retry
    rather than marking erasure done; `Caddyfile` CSP scopes `connect-src` and
    `media-src` to `https://*.r2.cloudflarestorage.com`; the MCP
    `get_workout_video` tool (HUD-505) is per-user rate-limited (30/hr),
    scopes lookups to `user_id` and `status = 'ready'`, validates `r2_key` /
    `thumb_r2_key` fail-closed against `u/{user_id}/workouts/`, runs R2
    download and decoding on a dedicated 2-worker executor off `_TOOL_WORKER`,
    returns a 15-min signed `video_url`, streams the clip from R2 with
    `allow_redirects=False` and byte/wall-clock caps to a private temporary
    directory (never passing URLs to child processes), extracts up to 12
    keyframes with a scrubbed minimal environment, pinned `-f` demuxer
    (`mov`/`matroska`), local-file-only `-protocol_whitelist file`,
    CPU/AS/CORE/FSIZE/wall-clock limits, and re-encodes every frame through
    `progress_photo_reader.prepare_for_model` to strip metadata),
    `backend/services/blob_store.py` (HUD-508: durable user uploads —
    wiki images, progress photos, food photos, supplement images, support
    screenshots, medical document PDFs, imaging DICOM/reports, account
    exports — and legacy single-operator `/data/genome` & `/data/pgsc_results`
    artifacts live in private Cloudflare R2 bucket `autome-uploads` under
    deterministic upload-root-relative keys `uploads/<rel>`, while
    bioinformatics reference caches & tools live in a separate bucket
    `autome-reference` with separate bucket-scoped R2 S3 tokens so reference
    credentials can never read user PII; no public `r2.dev` domain on either
    bucket; 24h abort-incomplete-multipart lifecycle rule on both; every file
    route stays behind FastAPI auth, ownership/grant checks, and
    path-traversal/symlink-ancestor containment; reads use R2-first with local
    disk fallback during backfill; `hg38.fa.bgz` hydration never downloads
    remote `.sha256`/`.fai`/`.gzi` sidecars and runs `verify_reference()`
    against code-pinned `REFERENCE_FASTA_SHA256` immediately on hydration;
    account export streams R2-backed files into the ZIP, one-shot export
    downloads delete the R2 object on completion, and `sweep_exports` retains
    `path` on R2 delete failure so expired exports retry cleanly; GDPR account
    deletion enumerates all `autome-uploads` keys via `plan_files` +
    `list_objects`, tracks failed deletes in `steps["r2_blobs"]`, and
    retries hourly rather than marking erasure done; note that legacy
    `genome/` and `pgsc_results/` prefixes are single-operator and outside
    `plan_files` until migrated to per-user keys),
    `backend/routers/habits.py` (`GET /api/habits/{id}` and
    `GET /api/habits/{id}/completions?all=true` filter by `user_id`),
    `backend/routers/search.py` (`GET /api/search/universal` scopes every
    per-user query to `user.user_id`, reads only cached correlations via
    `services.correlations.get_cached_correlations`, enforces `habits_off`,
    `gratitude.enabled`, `glp1.enabled`, and `mike_only` fail-closed, and
    applies `services.disclosure` APOE gating across variants, insights,
    narrative, genome brief, PGx, PRS via `gate_scores`, ancestry/ClinGen,
    correlations, actions via `drop_apoe_actions`, labs, and medical
    documents),
    `backend/routers/wallets.py:152`, `backend/routers/upload.py:4205-4275`,
    `backend/routers/withings.py` (`GET /api/withings/segmental` scopes every
    query to `user.user_id`; `withings_segmental_measurements` is in
    `_SQL_OWNED_TABLES`, `account_data.BY_USER_ID`, and `disconnect_withings`),
    `backend/routers/body_comp_scans.py` (HUD-577: every route requires
    `require_auth` and scopes `body_comp_scans` queries to `user.user_id`;
    `POST /api/body-comp-scans/extract` renders PDFs inside `pdf_sandbox` and
    sanitizes sheet photos via `image_guard.open_bounded` + EXIF strip before
    tool-less `extract_with_images` on `MODEL_SONNET`, validates every extracted
    metric against finite physiological bounds, and never writes files or rows
    until the user confirms via `POST /api/body-comp-scans`; source files live
    in per-user `blob_store` prefixes, are served from `GET /api/body-comp-scans/{scan_id}/file`
    with `Content-Disposition: attachment`, strict media-type allowlist, and
    `Content-Security-Policy: default-src 'none'; sandbox`, `PATCH`/`DELETE`
    carry IP+user rate limits and a 16 KB body cap, and `body_comp_scans` is
    registered in `account_data.BY_USER_ID`, `account_data.FILE_COLUMNS`, and
    `_SQL_OWNED_TABLES`),
    `backend/routers/peloton.py` (HUD-572: every route requires `require_auth`
    and scopes queries to `user.user_id`; `POST /api/peloton/auth/connect`
    exchanges email/password once against `https://auth.onepeloton.com/oauth/token`
    without ever storing or logging the password, or validates a pasted
    Bearer/refresh token against `https://api.onepeloton.com/api/me`, storing
    only `oauth_tokens` (`service='peloton'`) under the caller's `user_id`;
    all outbound requests pin `auth.onepeloton.com`/`api.onepeloton.com` with
    `allow_redirects=False` and explicit timeouts; `peloton_workouts` and
    `peloton_sync_state` are in `_SQL_OWNED_TABLES`, `account_data.BY_USER_ID`,
    and `DELETE /api/peloton/auth/disconnect`; MCP read paths (`get_workouts`,
    `get_peloton_workouts`, `get_workout_detail`, `get_workout_summary`,
    `get_exercises`, `get_database_stats`, and daily diary context in
    `mcp_server/dna_server.py`) scope every `peloton_workouts` and
    `peloton_sync_state` query to `current_user_id()` and never expose OAuth
    credentials (HUD-574); periodic hourly sync uses
    `db_context.cross_user("sweep.peloton")` scoped via `app_rls.py` to
    `oauth_tokens (user_id, service) WHERE service = 'peloton'` and runs each
    user's sync inside `db_context.as_user(u)`).
- No route takes a `user_id` path parameter. Webhooks and OAuth callbacks take
  the owner from our own stored row, never the payload:
  `backend/routers/oura.py:1253-1288` (after HMAC), `backend/routers/genome_connect.py:278`,
  `backend/routers/oura.py:928`, `backend/routers/withings.py:608`.
- Support (HUD-68): an operator reads a person's thread only through a live,
  unexpired, person-granted `support_grants` row, every read logged:
  `backend/services/support.py:716-751`.

**Enforced by:** the app only.

**Tests**
- `backend/test_route_auth.py:261`: every route the app mounts has an auth
  dependency or is on the deliberate `PUBLIC` list.
- `backend/test_owner_bindings.py`: every placeholder bound to a `user_id`
  column is handed a user id, not an address.
- `backend/test_two_user_isolation_pg.py` (HUD-325): two seeded people; every
  route is called as A with B's ids, and as B with A's; no B marker may come
  back and no B row may change.

**Open items**
- `POST /api/insights/life/daily?email=` picks the person from the query
  string: `backend/routers/life_insights.py:190-221`. The real guards are
  Caddy's 404 for the path (`Caddyfile:68,73`) and the cron token file
  (:209-211). The loopback check (:204) is not a layer: uvicorn runs with
  `--proxy-headers --forwarded-allow-ips '*'` (`scripts/start.sh:188-189`)
  and Caddy sets `X-Forwarded-For` from `CF-Connecting-IP` (`Caddyfile:111`),
  so `request.client.host` is whatever the forwarded header says. The same
  holds for the email cron routes (`backend/routers/email_admin.py:69`). It is
  still the only route whose target person is request input. Fits **HUD-439** (operator/job paths that act for
  a named person should go through the operator role and its audit log).
- `backend/test_route_auth.py:45` lists `require_admin`, which is defined
  nowhere: a stale entry, harmless but misleading. It also counts tolerant
  dependencies (`get_current_user`, `get_mcp_user`, which may return None) as
  auth; each handler must check for None, and all current ones do. No issue
  covers this; small enough to fold into **HUD-438**'s test work.
- The isolation test overrides auth at the dependency, so the
  token-to-person step is not exercised there
  (`backend/test_two_user_isolation_pg.py:38-39`).

### Shared biological-age cards (HUD-41)

A person can publish a card on purpose: `POST /api/share/bio-age` makes
`/s/<token>`, `/s/<token>/image.png` and `GET /api/share/bio-age/<token>`,
which need no session (`backend/routers/share.py`).

- **Exposes:** PhenoAge against actual age by date (at most 24 points,
  whole years, shown by month and year), the inviter's first name, and optionally one of
  the person's own unused invite codes. Never a lab value, marker, last
  name, address or user id (`backend/services/bio_age_card.py` copies three
  fields and nothing else).
- **Operating notes:** set `COOKIE_SECURE=true` for anything beyond localhost
and `JWT_SECRET_KEY` so sessions survive a restart. Rotating
`FULLDNA_ADMIN_TOKEN` does not end live sessions; rotate `JWT_SECRET_KEY` to do
that. `/api/demo` and `/api/mail` are also 404.

**What keeps it to that person:** the 32-character random token is the only
  handle (192 bits; checked against a strict pattern before any lookup);
  `points` is a snapshot, so later uploads never change a shared card; the
  person can revoke (DELETE, owner only), after which every public route is
  404 at our origin (previews already fetched elsewhere may persist); at most 5 live cards; account deletion removes the cards and export
  includes them; the token is redacted from the access log; the public paths
  are rate limited per caller. An invite code is shown only while unused and
  unexpired. HTML tags are escaped. No reader role can read `bio_age_cards`
  (RLS-exempt, in `_SQL_DENIED_TABLES`).
- **Test:** `backend/routers/test_share.py`.

### Single-user mode for self-hosting (HUD-448)

**Mechanism**
- Off unless `FULLDNA_SINGLE_USER` is 1/true/yes. `backend/services/single_user.py`.
- On, the one door is `POST /api/auth/local/login`: `FULLDNA_ADMIN_TOKEN` (at
  least 32 characters, generate it, constant-time compared, rate-limited to 10/min per
  caller, and 20 wrong guesses a minute across all callers, since the
  per-caller key is a header a proxy-less server lets the caller choose) for the ordinary session cookie of the one account
  (`FULLDNA_OWNER_EMAIL`, default `owner@` plus `fulldna.local`), created at startup.
- `_admitted` admits that account and nobody else (no allowlist, no grants), so
  a cookie, MCP token or OAuth token for any other address is refused.
- Middleware answers 404 for the hosted product's surfaces: waitlist, invites,
  operator and support inboxes,
  webhooks, internal cron doors, and the Google and mobile sign-in routes.
- `main.py` refuses to start if the mode is on and `FLY_APP_NAME` or
  `FLY_MACHINE_ID` is set, or the secret is missing or short.

**What keeps it to that person:** there is one person. The secret is the whole
gate, so a deployment is as strong as that secret and the network in front of it.

**Known gap:** the MCP OAuth authorize flow redirects to the (hidden) Google
login when there is no session; connecting an AI client needs the browser
signed in first. Tracked with the rest of the self-hosting work.

**Tests:** `backend/test_single_user.py` (off by default, startup refusals,
login, admission, hosted routes 404, every route refuses a stranger).

## 2. MCP tools

**Mechanism**
- The caller's identity lives in two ContextVars with no default:
  `mcp_server/dna_server.py:235,238`; `current_user_id()` (:271) raises
  without one. The HTTP transport sets them from the authenticated user per
  call and resets them in a `finally`: `backend/routers/mcp.py:2302-2320`,
  dispatched at :2170.
- Tools run on one worker thread in a copy of the request's context:
  `backend/routers/mcp.py:2138-2145`. Every tool shares one Postgres
  connection (`mcp_server/dna_server.py:304`), which is safe only because
  tools never overlap.
- No public tool takes a `user_id` or address argument; each per-person
  query passes `current_user_id()`.
- `run_sql_query` (`mcp_server/dna_server.py:2629`) has two independent layers:
  1. **Rewrite** (app): `_scope_sql_tables` (:1096) refuses quoted names,
     denied tables and any table on no list, and replaces each owned table,
     where it is named, with a subquery filtered to the caller. Lists:
     `_SQL_DENIED_TABLES` (:720), `_SQL_CARRIED_TABLES` (:816),
     `_SQL_SHARED_TABLES` (:861), `_SQL_OWNED_TABLES` (:882),
     `_SQL_PARENT_OWNED` (:947); APOE and preference gates at :1207-1236.
  2. **Row-level security** (database): the query runs on a connection that
     logs in as `hh_reader_<user_id>` (`backend/services/sql_reader.py:896`,
     `ensure_role` :821): NOSUPERUSER, NOBYPASSRLS, member of `hh_readers`
     only. Every owned table has the policy `hh_reader_own_rows`
     (`user_id = hh_reader_id()`, read from `session_user`, :128-130);
     parent-owned tables go through the parent; carried tables show only rows
     matching the caller's own variants. Anything not granted (credential
     tables, views, materialized views, new tables) is "permission denied".
     Upkeep is `ensure_schema` (:609), re-verified every 5 minutes (`RECHECK_S`).
     Owned relations that are materialized views (`user_clinvar_variants`,
     `variant_density_1mb`) can't carry RLS, so they are never granted and a
     reader gets "permission denied" on them, by design
     (`backend/services/sql_reader.py:431-434`).

**Enforced by:** the app for every tool except `run_sql_query`,
`list_tables` and `describe_table`, where the database enforces it as well.

**Tests**
- `mcp_server/test_mcp_tenancy.py`: the transport carries the authenticated
  caller to the tool; no identity of its own.
- `mcp_server/test_tool_scoping.py`: every statement in `dna_server.py`
  reading a person's table compares `user_id` to something.
- `mcp_server/test_table_registry.py`: every migration table with a `user_id`
  is on a list.
- `mcp_server/test_sql_safety.py`: the rewriter's escapes (CTE shadowing,
  OR-widening, unknown tables) and that the lists are disjoint.
- `backend/services/test_sql_reader_rls.py` (HUD-86, HUD-94): on Postgres,
  person 1's reader sees exactly person 1's rows; `query_to_xml`,
  `pg_stats`, `SET ROLE` and writes don't get around it; each unsafe catalog
  state is refused.
- `backend/test_rls_catalog_pg.py` (HUD-437): **every** table with a
  `user_id`, listed or not, has RLS on and the reader policy (permissive, for
  the group, with upkeep's USING, no other permissive SELECT policy beside it),
  or a reasoned exemption in `backend/services/rls_catalog.py` that no reader
  can read; every relation any reader role can read, at table or column level,
  is one upkeep grants; no role but the bootstrap superuser has SUPERUSER or
  BYPASSRLS. A canary makes twelve such breaks in every run and requires each
  to be reported, and `sql_reader.problems()` over the real lists must be
  empty too. Reader roles' memberships are walked recursively (only
  reader -> `hh_readers` is allowed, so `GRANT pg_read_all_data TO hh_readers`
  is caught), and any reader grant WITH GRANT OPTION is reported. "Upkeep's
  USING" is read from the policy marker (`sql_reader.policy_marker`), an
  unkeyed hash: it catches drift and hand edits, not a compromised app role,
  which could recompute it but owns the tables and reads past RLS anyway
  (**HUD-438**). The two checks are complementary: `sql_reader.problems()` starts
  from the lists, `rls_catalog` from the catalog.
- `mcp_server/test_apoe_twin_genomes.py`: APOE-hidden answers are identical
  for two genomes that differ only there.

**Open items**
- `rls_catalog` covers tables keyed by `user_id`. Tables keyed another way
  (`access_grants`, `invite_codes`, `waitlist`, the `task_*` tables with
  `owner_id`/`author_id`) are outside
  its policy rule; they are safe for readers only because they have no grant,
  which its grant rule does check. **HUD-441**: the daily check should also
  require every public table to be in exactly one of owned, parent-owned,
  shared, carried or denied.
- `test_tool_scoping.py:76` checks that `user_id` is compared to *something*,
  not that it is `current_user_id()`. Covered at run time by the isolation
  test's MCP sweep; at the database by **HUD-438**.
- Every tool shares one `_pg_conn`. Its transactions are kept apart by
  `max_workers=1` (`backend/routers/mcp.py:2120-2138`) and by `_pg_tx_lock`,
  which `transaction()`, `readonly()` and, since HUD-438 (a1),
  `PostgresConnectionWrapper.execute`, `commit()`, `rollback()` and
  `get_db`'s liveness probe all take. Before that, a plain
  statement didn't take the lock and could land inside another call's open
  transaction. The HUD-438 review reproduced that, with A's transaction
  running bound to B.
  - The connection is now an `HHConnection`. It holds its own lock from
    deciding a statement's person until the statement is done.
  - It refuses (in `bound` mode) a statement from another thread inside an
    open transaction, and a different person inside one.
  - `set_caller_email` binds the caller as its database principal.
  - Open item (**HUD-438 (b)**): a pooled connection per tool call instead
    of the shared one, before the app connects as `hh_app` at (c).

## 3. Background jobs

All jobs take the user id from a stored row or the caller, never from shared
state, and query per person. **Enforced by:** the app only (**HUD-438**).

- **Uploads and imports:** the worker gets the user id from the request
  (`backend/routers/upload_dna.py`); chunk resume checks the
  stored owner (`backend/routers/upload_dna.py`); job rows are
  `WHERE id = ? AND user_id = ?`. Genome upload starts (`/api/upload/dna`,
  `/api/upload/dna/chunked`) are rate-limited per IP (20/hr) and per user
  (10/hr); each user may have at most one active (`pending`/`processing`) DNA
  job at a time; `POST /api/upload/jobs/{job_id}/retry` is rate-limited per
  user (10/hr) and only atomically retries `status = 'failed'` jobs. Background
  DNA workers run on a dedicated bounded worker pool
  (`backend/services/dna_queue.py`, `db_context.spawn` + `queue.Queue`;
  `MAX_CONCURRENT_DNA_JOBS`, default 2; `MAX_QUEUED_DNA_JOBS`, default 6) so
  slow imports never starve AnyIO's shared threadpool.
- **Unified Imports v2 (`HUD-513` / `HUD-514`):** `import_jobs` (`m256`) is
  per-person RLS-protected (`_SQL_OWNED_TABLES`, `account_data.BY_USER_ID` and
  `FILE_COLUMNS` so referenced files and the per-user
  `UPLOAD_DIR/imports/<uid-hash>` staging directory are erased on account
  deletion). All `/api/imports*` routes (`backend/routers/imports.py`) require
  `require_auth`, scope every query and chunk session to `user.user_id`,
  enforce `ALLOWED_JOB_TYPES_BY_DOMAIN` + `filename`/`options` bounds, guard
  all chunk mutations (`PUT`/`finish`/`DELETE`) with per-session in-flight
  locks and atomic `0600` metadata writes inside a `0700` per-user directory,
  never return `file_path`, `secondary_file_path`, `file_sha256`, or
  `checkpoint_json`, and map all failures strictly to closed HUD-78
  `IMPORT_ERRORS` copy. Rate limits: `/api/imports/chunked` (40/hr IP, 30/hr
  user), `/api/imports/retry` (20/hr user), and `/api/imports/cancel` (30/hr
  user). Execution runs in a standalone OS worker
  (`backend/workers/import_worker.py`, started by `scripts/start.sh` with
  `HH_DB_POOL_MIN=1 HH_DB_POOL_MAX=3` and `secret_scrub.install_log_scrubbing()`)
  which uses `cross_user("sweep.import_worker")` strictly to claim queued rows
  (`LIMIT 1 FOR UPDATE SKIP LOCKED`), heal stale heartbeats, and sweep expired
  failed temp archives and abandoned chunked sessions across users (confined
  under `UPLOAD_DIR` without following symlinks), then switches into
  `db_context.as_user(user_id)` and `background_work.register_process(...)`
  before running any domain handler. Raw SNP array files (`domain == "array"`
  or `job_type == "array"`) are deleted immediately on completion, failure, or
  cancellation (D1).
- **Annotation pass:** `POST /api/upload/run-annotations`
  (`backend/routers/upload.py:2038`) runs SNPedia/ClinVar annotation over
  variants; restricted to operators (`require_operator`). It writes shared and
  carried reference tables, not anyone's output; carried tables are
  RLS-filtered for readers.
- **Reconciled findings (HUD-333, synchronous on-read, not a background job):**
  `GET /api/dna/insights` and the MCP `get_dna_insights` (both list/brief and
  `query=` search via `search_dna_insights`) add cards that pair a person's
  opposing findings with their own latest lab rows
  (`backend/services/insight_reconcile.py`). Deterministic, no model call;
  the lab query is scoped by `rep.user_id`, cards are built after JSON decoding
  and the APOE filter, and `biomarker_name` (PDF text) is not selected.
- **DNA insights:** generation runs for everyone, started on genome import
  (`backend/services/genome_bundle.py:963`) and when a pipeline version
  changes (`backend/services/pipeline_versions.py:119`); only `/regenerate`
  and `/cancel` are operator-only (`backend/routers/insights.py:176-187`).
  Prompts are built per user id. Where the model call goes depends on the
  backend (`backend/services/insight_llm.py:36-42`): on the `api` and `cli`
  backends `dna_insights._ask` calls `ask_model` and skips the person's tenant
  (`backend/services/dna_insights.py:2112-2116`); only the `channel` backend
  goes through `ask_claude`, which sends a non-operator to their own tenant
  (`backend/services/claude_channel.py:218-221`). See section 7.
- **Life insights and narrative:** a detached process per user id
  (`backend/services/life_insights.py:1607-1677`); its queries are
  `WHERE user_id = ?` (e.g. :113-130, :514-521).
- **Polygenic scores:** `run_prs_stage(conn, user_id)`
  (`backend/services/prs_stage.py:78`); cache keyed by user id and genome
  version (`backend/services/prs_scoring.py:905-925`); `lru_cache`s hold
  reference data only (:94-136).
- **Weekly digest:** app cron `weekly digest (HUD-43)` (`scripts/weekly-digest.sh`,
  registered in `backend/services/cron_registry.py`) calls
  `POST /api/internal/digest/run` (loopback + cron token, `backend/routers/digest.py`);
  `backend/services/weekly_digest.py:484` loops `candidates()` and calls
  `gather(conn, user_id)`, every query `user_id = %s` (:262-383).
- **Gratitude prompts, notifications, push:** per-user loops
  (`backend/services/gratitude_prompts.py:110-159`, `backend/services/notify.py:93`,
  `backend/services/push.py:68`, `backend/services/dna_notify.py:163-199`).
- **Cron jobs:** app cron entries are in `backend/services/cron_registry.py`
  and `docs/recurring.md`; the cron-jobs API is operator-only
  (`backend/routers/cron_jobs.py:133,158,180`).

**Tests:** the isolation test's sweep covers the HTTP routes that start jobs;
`backend/services/test_weekly_digest_pg.py`, `test_dna_notify_pg.py` and
`test_notifications_pg.py` seed more than one person.

**Open items**
- The life-insights cron route (section 1) and operator scripts
  (`scripts/regen-insights.py:29`, `scripts/import-genome-bundle.py:41`)
  choose a person by address with no audit record: **HUD-439**.

## 4. File and object storage

**RENPHO Health connection (HUD-579).** The signed-in user can initiate
a login with an email and password through the unofficial renpho-py client.
The client sends credentials over HTTPS to cloud.renpho.com. Redirects and
debug output are disabled. The endpoints have request limits and fixed
errors. FullDNA stores neither email nor password. The provider issues a
session token with account access, not a scoped OAuth grant. Treat it as
a credential. Only the owner profile is read. No family profile selection,
shard discovery or write operations are exposed.

The session and provider user ID are encrypted together using Fernet with
a per-user key derived from the app signing secret with a distinct purpose.
Rotating that secret requires reconnecting. A keyed account identifier
enforces one link per provider account. The RLS-protected connection table
is excluded from SQL tools and account exports and removed on deletion.
Disconnect removes the stored session locally and keeps imported readings.
The client never saves a session file. Manual sync requires the current
session and never retries using a stored password.

**RENPHO scale history (HUD-578).** The authenticated multipart endpoint
`POST /api/renpho/import` accepts a single profile export up to 5 MiB and
20,000 data rows. Preview parses without writing. Confirmation validates
again and inserts only timestamps and selected numeric measurements under
the session user in one transaction. Validation messages omit input values.
The app retains no source file and sends no CSV to external services.
`renpho_measurements` uses per-user RLS and participates in account export
and deletion. Charts read RENPHO Apple Health weights directly from the
existing sample store. Disconnecting Withings leaves both sources intact.

**Mechanism**
- Food estimates send the selected photos together to the tool-less reader.
  Only after the estimate passes validation does `_store_meal_photos` store
  the batch. It commits the owner-scoped rows together and attempts to remove
  the batch's files on failure. Saving the log links only the caller's
  unlinked photo IDs (`backend/routers/food.py`).
- Per-person folders: `UPLOAD_DIR/<first 8 hex of uuid5(email)>/`
  (`backend/routers/upload.py:270-276`); food photos
  (`backend/routers/food.py:51-55`), progress photos
  (`backend/routers/progress_photos.py:51-52`), supplement product images
  (`backend/services/supplement_images.py:supplement_images_dir`) and
  MCP-added PDFs
  (`mcp_server/dna_server.py:11051-11057`) use the same scheme. File names
  are server-generated (uuid4 or a hash); chunked-upload ids must be 32 hex
  (`backend/routers/upload.py:3894`).
- Every serve route finds the file through a row filtered on the caller:
  medical PDFs `backend/routers/medical_documents.py:44-47`; progress photos
  `backend/routers/progress_photos.py:314-317` (the MCP reader also refuses
  paths outside the root, `backend/services/progress_photo_reader.py:36-40`);
  food photos `backend/routers/food.py:693-697`; supplement product images
  `backend/routers/supplements.py:get_supplement_image` (filename regex,
  symlink refusal, owner + `image_url` match, `X-Content-Type-Options: nosniff`);
  imaging
  `backend/routers/imaging.py:get_dicom_file` and `list_series_instances`,
  instance and series paths confined to the study folder; support attachments
  `backend/services/support.py:attachment_file` (owner filter, no symlinks,
  root check); account export `backend/services/account_data.py:claim_download`
  (owner, single claim, root check).
- GLP-1 export (HUD-149): `GET /api/glp1/export` streams the caller's own regimens,
  doses and symptoms, scoped by user id, behind the `glp1.enabled` gate (404 when
  off), `Cache-Control: no-store`, nothing written to disk or logged
  (`backend/services/glp1/export.py`); CSV cells that start a formula are quoted.
- GLP-1 day-since-dose grid (HUD-452): `GET /api/glp1/dose-grid` reads the caller's
  own doses, side effects and food log by user id, behind the `glp1.enabled` gate
  (404 when off); aggregates only, nothing written, logged or sent anywhere
  (`backend/services/glp1/store.py`, `rules.dose_day_grid`).
- GLP-1 section of the doctor summary (HUD-454): `GET /api/summary/doctor` adds the
  caller's own regimens, dose counts, per-period weight, side-effect counts and HbA1c,
  read by user id and only when their `glp1.enabled` is on (the key is null otherwise);
  same owner-only route as the rest of the page, nothing written, logged or sent
  (`backend/services/doctor_summary.py`, `load_glp1`).
- Wiki images: one content-addressed folder shared by everyone, with a grant
  row per person and file; the serve route returns 404 without a grant and
  stops traversal (`backend/main.py:962-971`, `backend/routers/wiki.py:3121-3135`).
- Genome bundles: unpacked to a temp folder, members with `..` or absolute
  paths refused (`backend/services/genome_bundle.py:195-196`); rows written by
  user id (:625-639); imports serialized per person with an advisory lock
  (`backend/services/genome_store.py:82-92`).
- PDF sandbox: each PDF is parsed by a separate uid (199900 + slot) with no
  network; the caller sends code only, never a path or uid; only uvicorn's
  uid may connect (`scripts/pdf-sandbox-broker.py:11-13,49,195-198,385-388`).
- Claude tenants: each person's Claude runs as uid 200000 + user id with a
  0700 home (`scripts/claude-tenant-broker.py:579-616`), MCP tools only
  (:869-870), no session persistence (:855), and a short-lived MCP token for
  that one person, revoked afterwards (`backend/services/claude_tenants.py:284-353`).

**Enforced by:** the app (row lookups) and the OS (sandbox and tenant uids,
file modes). Not the database.

**Tests:** `backend/test_wiki_image_dir.py`, `backend/test_spa_path_escape.py`,
`backend/services/test_genome_store.py`, `backend/services/test_claude_tenants_busy.py`,
`backend/services/test_account_data.py`; the isolation test calls every
serve route as the other person.

**Open items**
- Folders are keyed on a 32-bit hash of the address, not the user id, and the
  hash depends on the address's case (`backend/services/account_data.py:605-615`).
  A collision puts two people in one folder; deletion copes (:739-745), and
  serving is safe because it goes through owner-filtered rows, but the folder
  is not a boundary. No issue yet (see "Gaps not covered").
- Medical PDF and imaging report serving don't check the stored path is under
  the upload root (`backend/routers/medical_documents.py:50-56`,
  `backend/routers/imaging.py:357-367`). Only the server writes those paths.
- The tenant broker trusts the user id the app sends
  (`backend/services/claude_tenants.py:348`): app-enforced, **HUD-438**.

## 5. Caches

- Per-person caches are keyed by the person: PRS
  (`backend/services/prs_scoring.py:915`), actions (`backend/routers/actions.py:512`),
  tenant state (`backend/services/claude_tenants.py:208`), MCP SSE sessions store
  their owner and check it (`backend/routers/mcp.py:2431-2433`), and the
  active-burn shape (`backend/services/planned_burn.py`, `cached_accrual_curve`):
  keyed by person and day, a derived 97-point curve, in-process, bounded at 512
  entries. App-enforced; with no person it isn't cached. Cross-record correlations
  (`backend/services/correlations.py`, `_CACHE`): keyed by person, window, APOE
  gate, habits/GLP-1 flags, and lab units, 15-minute TTL, bounded at 256 entries,
  invalidated on preference change and account deletion (`account_data.py`).
  Genome & Labs Brief staleness hash (`backend/services/genome_brief.py`,
  `_HASH_CACHE`): keyed strictly by `(user_id, include_apoe)`, stores only a
  SHA-256 digest (no genomic or lab values), 5-minute TTL, bounded at 512
  entries, invalidated on genome/lab/preference/APOE writes and account deletion
  (`account_data.py`). Fitness Brief staleness hash
  (`backend/services/fitness_insights_brief.py`, `_HASH_CACHE`): keyed strictly
  by `user_id`, stores only a SHA-256 digest (no health metrics), 5-minute TTL,
  bounded at 512 entries, invalidated on brief regeneration and account deletion
  (`account_data.py`). Wiki concept-map & context index
  (`backend/services/wiki_cache.py`, `_CONCEPT_CACHE`): keyed strictly by
  `user_id`, 5-minute TTL, bounded at 128 entries, invalidated on wiki writes
  (`routers/wiki.py`, `routers/wiki_collections.py`, `routers/supplements.py`,
  `services/places.py`, `mcp_server/dna_server.py`) and account deletion (`account_data.py`).
  DNA Insights response & GWAS tail caches (`backend/services/dna_insights_cache.py`,
  `_RESPONSE_CACHE`, `_GWAS_TAIL_CACHE`): keyed strictly by `(user_id, apoe_hidden)`
  (plus cited-traits hash for `_GWAS_TAIL_CACHE`), bounded at 256 entries each
  (2-minute TTL for responses, 5-minute TTL for GWAS tail), bypassed while a run is
  generating/pending, gated by live `apoe_hidden()` and `dna_insights_runs` stamp on
  every read, and invalidated on DNA insight writes (`services/dna_insights.py`),
  genome loads (`services/genome_store.py`), blood-test mutations (`routers/upload.py`,
  `routers/blood_tests.py`, `routers/biomarkers.py`), APOE/lab-unit preference changes
  (`routers/preferences.py`), and account deletion (`account_data.py`). Also caches
  the static non-tenant `glossary` reference table (`_GLOSSARY_CACHE`, 10-minute TTL).
- Counts cached by **address**, 5-minute TTL, never cleared on deletion or
  re-import: `backend/routers/stats.py:124`, `backend/routers/variants.py:285,295`.
  Not a cross-person leak while one address is one account; a re-registered
  address could see the old account's counts for up to 5 minutes.
- Address-to-person lookup, 60 s TTL (`backend/auth/dependencies.py:53-54`),
  cleared by the process that deletes an account (`backend/services/account_data.py:1001`);
  coordinate cache invalidation when running multiple workers.
- OAuth MCP tokens & refresh policy (`backend/auth/token_manager.py`,
  `backend/auth/config.py`): OAuth access tokens are stateless JWTs (no `jti`
  DB lookup in `validate_mcp_token`) defaulting to 24 h
  (`OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS`, clamped 300–604800 s), so already-issued
  access tokens remain valid until expiry after client revocation while client
  revocation immediately blocks all further refreshes. Refresh tokens default
  to non-rotating across their 90-day lifetime
  (`OAUTH_ROTATE_REFRESH_TOKENS=false`) so multi-process CLI/IDE MCP clients
  sharing one token file do not revoke each other's chain; every refresh still
  validates client auth and live DB `revoked_at`/`expires_at`, and client
  revocation (`revoke_oauth_client`) revokes both the client and its refresh
  tokens in one transaction. When `OAUTH_ROTATE_REFRESH_TOKENS=true`, single-use
  rotation with the bounded `_refresh_grace` cache (512 entries, 60 s TTL,
  `OAUTH_REFRESH_GRACE_SECONDS`, clamped 0–300 s) enforces OAuth 2.1 §6.1
  post-grace chain revocation, cleared on client revocation and account deletion
  (`account_data._forget_auth_caches`).
- `gene_cache` and `exercise_cache` are tables refreshed by user id
  (`backend/services/gene_cache.py:37-104`, `backend/services/exercise_cache.py:24-70`),
  covered by RLS for readers.
- On-disk caches (`pipeline/*_client.py`, `/data/cache`) hold reference data only.
- `lru_cache`s in `prs_scoring.py:94-136` and `mcp_server/dna_server.py:38`
  hold reference data only.

**Enforced by:** the app only. No cache was found holding per-person data under
a key without the person in it.

## 6. Email outbox (`backend/services/mail/`)

- A kind may carry only the context keys it lists
  (`backend/services/mail/render.py:93-95`, `backend/services/mail/kinds.py`).
- Recipients are `users.email` looked up by user id
  (`backend/services/weekly_digest.py:460`, `backend/services/support.py:235,580`,
  `backend/services/dna_notify.py:202`, `backend/services/notify.py:83`).
- Own-address kinds (the digest) must be sent to the account's own address,
  checked at enqueue (`backend/services/mail/outbox.py:98-109`) and again at
  send time by `before_send` (`backend/services/mail/dispatcher.py:184`,
  `backend/services/weekly_digest.py:541-563`); agent addresses are refused.
- The digest's data is gathered per user id (`backend/services/weekly_digest.py:258-383`).

**Enforced by:** the app only. **Tests:** `backend/services/test_mail_templates.py`
(health-data scan, two exempt kinds), `backend/services/test_weekly_digest_pg.py`.

**Open item:** `support_reply_thread` is not an own-address kind
(`backend/services/mail/kinds.py:185`) and its send-time recheck covers the
opt-in only (`backend/services/support_email.py:108-133`), not that the
recipient is still the thread owner's address. No issue yet.

## 7. LLM prompts

A person's prompt must hold only their own data.

- Non-operators' Claude calls go to their own tenant; `user_id` is required
  (`backend/services/claude_channel.py:218-221`).
- Prompt builders query by user id: `backend/services/life_insights.py:105-306`
  (m263 adds `life_insights.correlation_keys`, validated strictly against the
  user's APOE-gated `record.verified_correlations` in `_clean_insight`, and
  `life_insight_state`, a `PRIMARY KEY (user_id, insight_key)` table under
  `app_rls` `hh_app_own_rows`, `_SQL_OWNED_TABLES`, and `account_data.BY_USER_ID`
  storing only opaque `life:<16-hex>` pin/dismiss keys via
  `POST /api/insights/life/state` under `require_auth` — never raw health or
  APOE text; `GET /api/insights/life` runs APOE filtering before computing
  `dismissed_count` and `total`, and `build_context` filters APOE out of
  `dismissed_findings` before planning),
  `backend/services/correlations.py` (deterministic, strictly user-scoped,
  APOE-gated via `services.disclosure`, habits/GLP-1 preference-gated; exposed
  via `backend/routers/correlations.py` under `require_auth` and MCP
  `get_health_briefing(include_correlations=True)`; pin/dismiss/baseline state
  stored in `user_preferences` as opaque 16-hex hashes only, never raw health or
  APOE text),
  `backend/services/dna_insights.py:347-704`, `backend/services/doctor_summary.py:135-330`,
  `backend/services/genome_brief.py` (user-scoped context + strict APOE twin-genome
  gating via `services.disclosure`, separate `(user_id, apoe_included)` rows in
  `genome_labs_briefs` under RLS and `SQL_GATED`, Stage 1 plain-English snapshot
  curation with XML-tagged untrusted-data boundaries, `agy` isolated ephemeral `HOME`
  + allowlist env + `--sandbox` + process-group `SIGKILL` timeout, and bounded Stage 3
  readability polish re-checked through `parse_brief_output`, link sanitization, and
  the APOE disclosure gate),
  `backend/services/fitness_insights_brief.py` (user-scoped 4-domain workouts,
  cardio/recovery, body-comp & nutrition context stored per `user_id` in
  `fitness_briefs` under RLS / `_SQL_OWNED_TABLES` / `account_data.BY_USER_ID`,
  exposed via `GET /api/workouts/insights-brief` and CSRF+rate-limited
  `POST /api/workouts/insights-brief/generate` under `require_auth`, plus
  owner-scoped auto-refresh hooks via `maybe_refresh_fitness_brief_after_workout`
  on manual workout completion/save/MCP log and newly imported third-party
  cardio sessions in HealthKit/Oura syncs, gated by `FITNESS_BRIEF_AUTO_REFRESH`,
  per-user `USER_LIMITS` (4/hr), active principal match, `_INFLIGHT`, and
  `inputs_hash` dedupe; reuses
  `genome_brief._invoke_engine`'s isolated sandbox, releases the DB read
  transaction via `conn.rollback()` before LLM synthesis, enforces strict
  internal-only `#insight:<slug>` / single-slash app-path link sanitization,
  and emits zero PHI in logs),
  `backend/routers/progress_photos.py:173-197`, food estimates
  (`backend/routers/food.py:213-288`, `backend/services/food_estimate.py`). No few-shot or cross-person examples found.
- Batch runs on the CLI have no tools, no MCP servers and no shared settings
  (`backend/services/insight_llm.py:58-70`), so a run writing one person's
  insights can't reach anyone else's data.

**Enforced by:** the app only.

**Provider access**

Review which account supplies the API or CLI credentials for batch insights.
The CLI path disables session persistence and tools in
`backend/services/insight_llm.py`. Health data still leaves the deployment
when sent to a remote model. Review the provider's data handling before use.

## 8. PostHog / analytics

- Server: the distinct id is a random `analytics_id`, anything with `@` is
  refused (`backend/services/analytics.py:75-78`); address and name keys are
  stripped (:202-211); the only person property is `operator` (:315).
- Frontend: no autocapture, no session recording, URLs reduced to route shape,
  identify by analytics id only (`frontend/src/lib/analytics.ts:158-175`,
  `frontend/src/App.tsx:50`).
- No other person's data can reach a person through analytics; the concern is
  what reaches PostHog. Open items (privacy, not cross-person):
  - every MCP tool call sends its tool name and parameter names
    (`backend/routers/mcp.py:2289-2295`); names like an APOE or mood tool say
    which health areas a person uses (GLP-1 and other private tools are
    excluded, :2287);
  - genome vendor and chip are sent (`backend/services/funnel.py:126-128`,
    `frontend/src/pages/DNA.tsx:186-188`);
  - the client IP is forwarded for geolocation (`Caddyfile:98`).

**Tests:** `backend/services/test_analytics_id.py`.

### Wiki embeds (HUD-562)

A YouTube or Google Docs/Sheets/Slides link standing alone on its line in a
wiki page (or as a whole outline block) loads a third-party frame when the
page is viewed, with no click. That is a deliberate exception to the rule in
`frontend/src/lib/safeMarkdown.ts` that markdown never fetches anything
without a click: embeds are user-authored in their own page bodies.
Where the AI writes on its own beside a person's text (AI notes,
`AiNotes.tsx`) embeds are off, so links there stay links. Pages an agent
writes whole (`team::` pages from `scripts/wiki`, agent diaries) and pages
an agent edits through MCP render embeds like any other page body; what it buys an attacker who steers it is a "this page was
opened" signal and a few bits from choosing among videos or docs they own.

- What goes out: the viewer's IP, user agent and, for a Docs preview, their
  Google cookies (that's how Google decides whether they may see the
  document, and it can tell the doc's owner who looked); the YouTube player
  sets cookies once played. From us: the video or document id, the page's
  origin (`referrerPolicy="strict-origin-when-cross-origin"`), and only
  these pattern-checked extras: a YouTube start time, a Doc's `tab` and
  `#heading`, a Sheet's `gid`, a Slides `#slide`. The frame URL is rebuilt
  from them (`frontend/src/lib/embeds.ts`); nothing else from the link
  reaches it. No page title, path or content.
- Where: the first load only ever goes to `www.youtube-nocookie.com` or
  `docs.google.com`. On the web the CSP's `frame-src` (`Caddyfile`; plus
  `'self'` for the imaging report preview) also holds the frame there if it
  navigates. The iOS app has no CSP, so there a frame can navigate onward
  (Google's sign-in, links in a published doc) to any origin.
- The frame is sandboxed without `allow-top-navigation`, so it can't move
  this tab. It is cross-origin, so it can't read the page.

**Tests:** `frontend/test_wiki_embeds.py`, `scripts/wiki_embeds_e2e.mjs`.

## 9. Logs

- Sentry: `send_default_pii=False`, no local variables, no request bodies,
  every event scrubbed of secrets (`backend/services/secret_scrub.py:480-487`).
- Access log redaction covers invite, unsubscribe and Linear parameters, and shared-card tokens in the path (HUD-41)
  (`backend/middleware/log_redaction.py:26-33`).
- Secret scrubbing does not guarantee removal of personal information.
  Addresses, request paths, search terms and page titles can appear in
  diagnostic events. Check log destinations, access and retention before
  enabling collection.

## 10. Backups

Include stored uploads when planning database backups. Restrict access to
snapshots, encrypt them and test restores using isolated infrastructure.
Review deletion and retention policies for each storage provider.

## 11. Development environments

Use synthetic records and isolated databases for development. Keep live
connectors and credentials out of test sessions. An AI tool can retain
query results in a transcript even when the database connection is read-only.

## 12. Tests that enforce isolation today

| Test | Proves | Where it runs |
|---|---|---|
| `backend/test_two_user_isolation_pg.py` (HUD-325) | every route and MCP tool, called as A with B's ids, returns nothing of B's and changes nothing of B's; canaries | pg-suite (ship gate) |
| `backend/test_rls_catalog_pg.py` (HUD-437, HUD-438) | every `user_id` table policed as upkeep wants or exempt and unreadable; readers read only what upkeep grants; `sql_reader.problems()` empty; no stray SUPERUSER/BYPASSRLS; the app's roles' policies, grants, roles, memberships, definers, schema privileges, views, default privileges and indexes exactly as app upkeep makes them; a canary of twelve reader breaks and eleven app breaks (WITH CHECK (true) under the old comment, a plain view granted to hh_app, and more) | pg-suite (ship gate) |
| `backend/services/test_rls_catalog.py` | each rule of `catalog_problems()` on synthetic rows; every exempt table is in `_SQL_DENIED_TABLES` | `./scripts/test.sh` |
| `backend/services/test_sql_reader_rls.py` (HUD-86/94) | a reader sees only its own rows; escapes and unsafe catalog states refused | CI `rls` job, pg-suite |
| `backend/test_fresh_database_bootstrap.py` | listed tables policed after a fresh bootstrap | CI `bootstrap` job, pg-suite |
| `mcp_server/test_table_registry.py` | every migration `user_id` table is on a list | `./scripts/test.sh` |
| `mcp_server/test_tool_scoping.py` | every person-table statement in `dna_server.py` filters on the owner | `./scripts/test.sh` |
| `mcp_server/test_mcp_tenancy.py` | the transport carries the caller to the tool | `./scripts/test.sh` |
| `mcp_server/test_sql_safety.py` | rewriter escapes, disjoint lists | `./scripts/test.sh` |
| `backend/test_route_auth.py` | every route has auth or is deliberately public | `./scripts/test.sh` |
| `backend/test_owner_bindings.py` | `user_id` placeholders get user ids | `./scripts/test.sh` |
| `mcp_server/test_apoe_twin_genomes.py` | APOE-hidden answers don't depend on the genotype | `./scripts/test.sh` |
| `backend/test_hh_auth_real_queries_pg.py` (HUD-438) | every sign-in, OAuth, waitlist, and invite flow, through the real routes and functions, under the role it will use (bound and strict); the same flows as the owner in shadow mode pass the same assertions | pg-suite (ship gate) |
| `backend/test_app_rls_pg.py` (HUD-438) | as `hh_app`, a policed table returns nothing with no person, only A's rows as A, and WITH CHECK refuses B's. Nothing carries between transactions: a session-level setting, savepoint revert, a named cursor, WITH HOLD, the pool's and the thread-local path's DISCARD ALL. A second thread inside an open transaction is refused, and MCP's wrapper waits for `_pg_tx_lock`. m241 refuses a pre-existing runtime role that is wrong in any way. COPY goes through a temp table. `hh_admin.ensure_reader` resists `pg_temp` shadowing and makes only the caller's own reader. | pg-suite (ship gate) |
| `backend/services/test_genome_views.py` | a genome view the refresh function doesn't report, or reports as failed, is a failure; one not on the list is ignored | `./scripts/test.sh` |
| `backend/services/test_app_rls.py` | what app upkeep wants per table category; a policy loosened (WITH CHECK (true), USING (true), a second role, no marker) no longer matches; what upkeep would change | `./scripts/test.sh` |
| `backend/services/test_db_context.py` | the per-statement decision: bind a new transaction, never re-bind, empty when nobody, passthrough for liveness; set-once binding; `as_user`, `spawn` | `./scripts/test.sh` |
| `backend/auth/test_principal_binding.py` | the database principal is the user the route receives; cookie A + bearer B is refused, or bound to the one the route gets | `./scripts/test.sh` |
| `mcp_server/test_caller_principal.py` | `set_caller_email` binds the MCP caller: a different person from the request's raises, the same is a no-op, reset restores | `./scripts/test.sh` |
| `backend/test_health_database.py` | `/health`'s `database.rls` comes from the catalog read at pool open, never a constant; the operator detail sits behind `require_operator_hidden`; `HH_DB_ROLE=app` refuses to boot on a role problem, a failed check or an unknown value | `./scripts/test.sh` |
| `backend/test_db_context_lint.py` | `set_config` only in `db_context`, no WITH HOLD, `psycopg2.connect` allowlisted, binding only from auth, `cross_user`/`as_user` in routers only on operator routes, `maintenance()` only in `database.py` and migrations, reasons registered and pinned; over `backend/`, `mcp_server/`, `pipeline/` and `scripts/`; `auth_bound` and `bind_auth_for_request` take a literal source and table, and an address only from `AUTH_EMAIL_SITES` (sites, not values) | `./scripts/test.sh` |

## Deployment review

Review support recipient checks, upload namespace separation, analytics
metadata, and backup retention before enabling these features. Run isolation
tests against disposable databases after configuration changes.

**Open sign-ups (`OPEN_SIGNUPS=true`)** — `AuthConfig.is_email_allowed()`
   (`backend/auth/config.py`) admits any Google-verified person email that is
   not explicitly revoked in `access_grants` (`revoked_at IS NOT NULL` with no
   newer live grant), failing closed to `ALLOWED_USERS` if `access_grants` has
   never been readable in the process. Agent addresses are refused inside
   `is_email_allowed()` as well as at `/api/auth/callback`
   (`backend/routers/auth.py`), `_admitted()` (`backend/auth/dependencies.py`),
   and `rolling_session_refresh()` (`backend/main.py`). Linked identities are
   checked with AND semantics under `OPEN_SIGNUPS` (revoking either canonical
   or linked address revokes the person across callback, requests, and cookie
   refresh). Revoked addresses cannot bypass revocation via `invites.redeem()`,
   operators can revoke any open-signup address via
   `POST /api/admin/access/revoke-email`, and `request_deletion()` blocks the
   deleting user's addresses in-process immediately until `users` is erased.
