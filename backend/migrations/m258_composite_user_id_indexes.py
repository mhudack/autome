"""
Migration 258: Restore composite (user_id, ...) indexes dropped by m103, add
user_id-led composite indexes on variants / oura_heart_rate / withings_*, and
add the unique index on user_clinvar_variants (user_id, variant_id) preparing
for concurrent matview refresh (HUD-526).

Why:
- m101 only twinned UNIQUE indexes on user_email; when m103 dropped user_email
  across ~98 tables, Postgres cascade-dropped ~35+ non-unique composite and
  expression indexes (food_log, Oura daily/sleep/workouts, manual_workouts,
  user_gene_variants, wiki_pages/links/aliases, dna_insights, health_actions,
  etc.), leaving only single-column ix_<table>_user_id from m099.
- variants (5M+ rows/user) has only single-column user_id plus non-user_id
  (chrom, pos) and (rsid); adding (user_id, chrom, pos) and partial
  (user_id, rsid) WHERE rsid IS NOT NULL aligns every locus/rsID lookup with
  per-user RLS.
- oura_heart_rate (100k+ rows/user) and withings_* lacked (user_id, day/date)
  composites.
- Adding a unique index on user_clinvar_variants (user_id, variant_id) unblocks
  switching hh_admin.refresh_genome_views() to REFRESH CONCURRENTLY in a
  follow-up PR once HUD-523 merges (updating test_app_rls_pg.py's lock test).

All index builds use CREATE [UNIQUE] INDEX CONCURRENTLY IF NOT EXISTS in
autocommit mode on Postgres so live reads and writes are never blocked.
"""

MIGRATION_VERSION = 258

# (table_name, index_name, unique, expression_sql)
INDEXES = (
    # Core 5M-row/user variants table
    ("variants", "idx_variants_user_chrom_pos", False, "(user_id, chrom, pos)"),
    ("variants", "idx_variants_user_rsid", False, "(user_id, rsid) WHERE rsid IS NOT NULL"),
    # Unique index on user_clinvar_variants so REFRESH CONCURRENTLY never blocks readers
    ("user_clinvar_variants", "idx_ucv_user_variant_uniq", True, "(user_id, variant_id)"),
    # Food log (m007 dropped by m103)
    ("food_log", "idx_food_log_user_date", False, "(user_id, log_date DESC)"),
    ("food_log", "idx_food_log_user_meal", False, "(user_id, log_date, meal)"),
    # Oura tables (m032 + m040 dropped by m103, plus oura_heart_rate)
    ("oura_daily_sleep", "idx_oura_daily_sleep_user_day", False, "(user_id, day)"),
    ("oura_daily_activity", "idx_oura_daily_activity_user_day", False, "(user_id, day)"),
    ("oura_daily_readiness", "idx_oura_daily_readiness_user_day", False, "(user_id, day)"),
    ("oura_daily_stress", "idx_oura_daily_stress_user_day", False, "(user_id, day)"),
    ("oura_sleep_sessions", "idx_oura_sleep_sessions_user_day", False, "(user_id, day)"),
    ("oura_heart_rate", "idx_oura_heart_rate_user_day", False, "(user_id, day)"),
    ("oura_heart_rate", "idx_oura_heart_rate_user_source_day", False, "(user_id, source, day)"),
    ("oura_workouts", "idx_oura_workouts_user_day", False, "(user_id, day DESC)"),
    # Withings tables
    ("withings_measurements", "idx_withings_meas_user_date", False, "(user_id, date DESC)"),
    ("withings_measurements", "idx_withings_meas_user_ts", False, "(user_id, timestamp DESC)"),
    ("withings_blood_pressure", "idx_withings_bp_user_date", False, "(user_id, date DESC)"),
    ("withings_sleep", "idx_withings_sleep_user_date", False, "(user_id, date DESC)"),
    # Workouts & exercises (m040, m041 dropped by m103)
    ("manual_workouts", "idx_manual_workouts_user_start", False, "(user_id, start_time DESC)"),
    ("strong_workouts", "idx_strong_workouts_user_date", False, "(user_id, date DESC)"),
    ("user_exercise_summary", "idx_user_exercise_summary_lookup", False, "(user_id, lower(exercise_name))"),
    # Gene page caches (m037, m038 dropped by m103)
    ("user_gene_variants", "idx_user_gene_variants_lookup", False, "(user_id, lower(symbol))"),
    ("user_gene_variant_counts", "idx_user_gene_counts_lower", False, "(user_id, lower(symbol))"),
    # Wiki (m022, m028 dropped by m103 + lower(target_title) for backlinks)
    ("wiki_pages", "idx_wiki_pages_user_updated", False, "(user_id, updated_at DESC)"),
    ("wiki_links", "idx_wiki_links_user_target", False, "(user_id, target_title)"),
    ("wiki_links", "idx_wiki_links_user_target_lower", False, "(user_id, lower(target_title))"),
    ("wiki_aliases", "idx_wiki_aliases_user_alias_lower", False, "(user_id, lower(alias))"),
    # Insights, actions, chat, weather, photos, docs, mood, phenoage, granola, pharmcat
    ("dna_insights", "idx_dna_insights_user_domain", False, "(user_id, domain)"),
    ("life_insights", "idx_life_insights_user_domain", False, "(user_id, domain)"),
    ("health_actions", "idx_health_actions_user_status", False, "(user_id, status)"),
    ("chat_conversations", "idx_chat_conv_user_updated", False, "(user_id, updated_at DESC)"),
    ("weather_daily", "idx_weather_user_date", False, "(user_id, date)"),
    ("daily_locations", "idx_daily_locations_user_date", False, "(user_id, date)"),
    ("progress_photos", "idx_progress_photos_user_date", False, "(user_id, photo_date DESC)"),
    ("medical_documents", "idx_medical_documents_user_date", False, "(user_id, doc_date DESC)"),
    ("food_photos", "idx_food_photos_user_created", False, "(user_id, created_at DESC)"),
    ("bookmarks", "idx_bookmarks_user_date", False, "(user_id, created_at DESC)"),
    ("mood_phq9_responses", "idx_phq9_user_date", False, "(user_id, response_date DESC)"),
    ("mood_gad7_responses", "idx_gad7_user_date", False, "(user_id, response_date DESC)"),
    ("mood_hcl32_responses", "idx_hcl32_user_date", False, "(user_id, response_date DESC)"),
    ("mood_asrm_responses", "idx_asrm_user_date", False, "(user_id, response_date DESC)"),
    ("mood_shaps_responses", "idx_shaps_user_date", False, "(user_id, response_date DESC)"),
    ("mood_state_of_mind", "idx_state_of_mind_user_date", False, "(user_id, recorded_at)"),
    ("phenoage_results", "idx_phenoage_user_date", False, "(user_id, as_of_date)"),
    ("granola_transcripts", "idx_granola_user_created", False, "(user_id, created_at DESC)"),
    ("pharmcat_recommendations", "idx_pharmcat_rec_user_drug", False, "(user_id, drug)"),
    ("life_narrative_history", "idx_life_narrative_history_user_gen", False, "(user_id, generated_at DESC)"),
    ("life_insights_history", "idx_life_insights_history_user_run", False, "(user_id, run_at DESC)"),
    ("life_insights_history", "idx_life_insights_history_user_title", False, "(user_id, title)"),
)


def _is_postgres(conn) -> bool:
    raw = getattr(conn, "_conn", conn)
    return any(cls.__module__.startswith("psycopg2") for cls in type(raw).__mro__)


def migrate(conn) -> None:
    if not _is_postgres(conn):
        for table, name, unique, expr in INDEXES:
            u = "UNIQUE " if unique else ""
            try:
                conn.execute(f"CREATE {u}INDEX IF NOT EXISTS {name} ON {table} {expr}")
            except Exception:
                pass
        conn.commit()
        print(f"  Migration {MIGRATION_VERSION} complete (SQLite)")
        return

    raw = getattr(conn, "_conn", conn)
    conn.commit()
    prev_autocommit = raw.autocommit
    created = 0
    skipped = 0
    try:
        raw.autocommit = True
        cur = raw.cursor()
        try:
            for table, name, unique, expr in INDEXES:
                cur.execute("SELECT to_regclass(%s)", (f"public.{table}",))
                if cur.fetchone()[0] is None:
                    skipped += 1
                    continue
                u = "UNIQUE " if unique else ""
                sql = f'CREATE {u}INDEX CONCURRENTLY IF NOT EXISTS "{name}" ON public."{table}" {expr}'
                try:
                    cur.execute(sql)
                    created += 1
                except Exception as exc:  # noqa: BLE001 — e.g. invalid prior index or missing column on partial schema
                    print(f"    skip {table}.{name}: {type(exc).__name__}: {exc}")
                    skipped += 1
        finally:
            cur.close()
    finally:
        raw.autocommit = prev_autocommit

    print(f"  Migration {MIGRATION_VERSION}: {created} index(es) ensured, {skipped} skipped")
