"""Everything a person has here: exporting it, and erasing it (HUD-34).

"Your data, your database; export or delete it any time" is only true if
both of these reach every table, every file and every copy. So the first
thing in this module is a classification of every table the schema has ever
created, and `test_account_data.py` fails when a table exists that is not
in it — the same rule `test_table_registry.py` holds the SQL tool to, for
the same reason: a list kept by hand falls behind the schema, silently.

Each table is in exactly one of these:

  BY_USER_ID     rows carry `user_id`; erased and exported by it.
  BY_PARENT      rows belong to whoever owns their parent row.
  SPECIAL        ownership is an address or several person columns; the
                 code below handles each one by name.
  KEPT           deliberately survives deletion, with the reason.
  DERIVED_VIEWS  views over `variants`: refreshed after an erase, never
                 deleted from (Postgres can't).
  NOT_PERSONAL   shared reference data or caches with no owner column.

And separately, NOT_EXPORTED: erased tables left out of the archive, each
with the reason (credentials, mostly — an export is a file that leaves the
service, and a live refresh token in it would be a way back in).

On top of the static list, both jobs ask the live database which tables
have a `user_id` column. Anything that has one and isn't classified (a table
made by a script, or one this list hasn't caught up with) is still exported
and still erased, and is named in the job's outcome so it gets classified.

Erasure runs in two phases:

  request_deletion  — in the request: records the deletion, revokes every
                      grant and token so nothing can sign in as the person
                      again, and commits. Fast.
  run_deletion      — in the background: revokes provider tokens where an
                      API exists, deletes every row in one transaction,
                      then the files, the per-person Claude home, the SQL
                      reader role, the analytics person, and refreshes the
                      genome views. Resumable: what it needs after the
                      `users` row is gone is kept on the deletion row until
                      it finishes.

Nothing here sends health data anywhere. The two emails are "your export
is ready" (a link) and "your account has been deleted", with nothing about
the data in either (CLAUDE.md, "Email").
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Callable, Iterable, Optional

from .apple_health import APPLE_DERIVED_TABLES, APPLE_TABLES

logger = logging.getLogger(__name__)

# ─── The classification ───────────────────────────────────────────────

BY_USER_ID = frozenset(set(APPLE_TABLES) | {
    # Apple Health (HUD-25) comes from services/apple_health.py's own list,
    # so a table added there is erased here without a second edit.
    # Health and life data.
    "absolute_risk", "amazon_orders", "bio_age_cards", "blood_test_reports", "bookmarks", "books",
    "chat_conversations", "daily_diary", "daily_locations", "dna_insights",
    "dna_insights_runs", "dna_summary_cache", "exercise_aliases", "exercise_library",
    "family_medical_history", "fitness_briefs", "food_goals", "food_log", "food_log_deletions",
    "food_photos", "foods", "gene_assessments", "genome_bundles",
    "genome_concordance_sample", "genome_connection_events", "genome_connections",
    "genome_labs_briefs", "genome_qc_reports", "genome_reads", "genome_sources",
    # Dropped in m267 (HUD-564); kept classified so pre-m267 backup restores still erase them.
    "granola_transcripts",
    "habits", "health_actions", "health_notes", "health_questionnaire",
    "imaging_studies", "import_jobs", "insight_rejections", "lab_test_reports", "lab_upload_failures",
    "life_insight_state", "life_insights",
    "life_insights_history", "life_insights_runs", "life_narrative",
    "life_narrative_history", "location_days", "location_fixes", "location_places",
    "manual_exercise_notes", "manual_sets", "manual_workouts", "medical_documents",
    "mood_asrm_responses", "mood_gad7_responses", "mood_hcl32_responses",
    "mood_phq9_responses", "mood_shaps_responses", "mood_state_of_mind",
    "nutrition_import_days", "nutrition_imported_daily", "nutrition_imports", "oura_accounts",
    "oura_daily_activity", "oura_daily_cardiovascular_age", "oura_daily_readiness",
    "oura_daily_sleep", "oura_daily_spo2", "oura_daily_stress", "oura_heart_rate", "oura_sleep_sessions",
    "oura_sync_state", "oura_tags", "oura_vo2_max", "oura_webhook_subscriptions", "oura_workouts",
    "peloton_sync_state", "peloton_workouts",
    "personal_medical_history", "pharmcat_diplotypes", "pharmcat_recommendations",
    "phenoage_results", "portfolio_snapshots", "prior_phenotype_status", "prs_runs",
    "prs_scores", "progress_photos", "body_comp_scans", "renpho_measurements", "questionnaire_drafts", "saved_places", "screen_time_crossings",
    "screen_time_targets", "spotify_artists", "spotify_concerts", "spotify_genres",
    "spotify_recent_plays", "spotify_tracks", "strong_sets", "strong_workouts",
    "supplement_definitions", "supplement_recommendations", "supplements",
    "task_project_members", "upload_jobs", "user_addresses", "user_allele_matches",
    "user_ancestry", "user_apoe", "user_clinvar_variants_prev",
    "user_exercise_summary", "user_gene_variant_counts", "user_gene_variants",
    "user_haplogroups", "user_callable_blocks", "user_locus_depth", "user_preferences", "user_profile",
    "variants", "visits", "wallets", "weather_daily", "wgs_analyses", "wiki_aliases",
    "wiki_ai_notes", "wiki_block_revisions", "wiki_mcp_write_log", "wiki_blocks", "wiki_concept_map", "wiki_images", "wiki_links", "wiki_pages",
    "wiki_sections", "withings_accounts", "withings_blood_pressure",
    "withings_measurements", "withings_segmental_measurements", "withings_sleep", "withings_sync_state",
    "workout_hr_samples", "workout_templates", "workout_videos",
    # HUD-279: workouts removed as duplicates, kept as JSON for a reversal.
    "dedupe_log_m213",
    # HUD-283: the exercise renames, kept so they can be undone.
    "exercise_rename_log_m217",
    # Legacy audit table for estimated drink units.
    "food_log_alcohol_fix_m238",
    # Account, sign-in and product state.
    "user_identities", "user_sessions", "mcp_tokens", "oauth_tokens", "oauth_clients",
    "oauth_states", "oauth_refresh_tokens", "oauth_authorization_codes",
    "oauth_client_consents", "push_device_tokens",
    "onboarding", "ai_answer_sources", "ai_clients", "weekly_activity",
    "spotify_tokens", "renpho_accounts",
    # Dropped in m267 (HUD-564); kept classified for pre-m267 backup restores.
    "granola_auth", "granola_oauth_state",
    # This module's own export jobs.
    "account_exports",
    # Support and feedback (HUD-68): every row carries the owner's user_id,
    # operator-written rows included, so a person's threads, screenshots,
    # grants, the log of operator reads and their AI's drafts all go with
    # the account and come out in the export.
    "support_requests", "support_messages", "support_attachments", "support_grants",
    "support_access_log", "support_drafts",
    # Their opt-in to support replies emailed in full: wording, when given,
    # when withdrawn (HUD-118).
    "support_email_consents",
    # Which versions of the terms and privacy policy the person accepted,
    # and when (HUD-62).
    "legal_acceptances",
    # Cost per user (HUD-38): operator telemetry keyed by user id — AI runs,
    # genome job time, third-party calls, daily storage totals. No health
    # data, but it is about the person, so it goes with the account and comes
    # out in the export.
    "usage_events", "usage_storage_snapshots",
    # GLP-1 tracking (HUD-140, security G8): medicines, doses, side effects
    # and the medical context the person added.
    "glp1_regimens", "glp1_doses", "glp1_symptoms", "glp1_context",
    # The gratitude journal (HUD-320, m228): three lines a day.
    "gratitude_entries",
    # The books, movies and TV list (HUD-392, m234).
    "media_recommendations",
    # Browser push subscriptions and the ledger of scheduled notifications
    # (HUD-320, m229).
    "web_push_subscriptions", "notification_sends", "user_time_zones",
    # The team's agents' credentials (HUD-240, m202). Keyed by an agent's
    # user id, never a person's; listed so the classification is complete.
    "agent_clients", "agent_tokens",
    # The shared team wiki (HUD-259, m212): owned by the team principal.
    "team_page_blocks", "team_page_revisions", "team_write_log",
})

# child -> (parent, the child's key into it). Erased before the parents.
BY_PARENT = {
    "blood_test_results": ("blood_test_reports", "report_id"),
    "lab_test_results": ("lab_test_reports", "report_id"),
    "habit_completions": ("habits", "habit_id"),
    "chat_messages": ("chat_conversations", "conversation_id"),
    "imaging_series": ("imaging_studies", "study_id"),
    "supplement_periods": ("supplement_definitions", "definition_id"),
    "holdings": ("wallets", "wallet_id"),
    "trades": ("wallets", "wallet_id"),
    # Legacy (pipeline/schema.sql), still written by create_refresh_token.
    "mcp_refresh_tokens": ("mcp_tokens", "mcp_token_id"),
}

# Copies scripts made of a table, keyed by the copied row's id and with no
# owner column of their own (privacy review P1). Erased through the rows
# they copy: copy -> (the table copied, which is in BY_PARENT).
COPIES = {
    # scripts/post-deploy-hud-28.sh; HUD-77 drops it.
    "blood_test_results_backup_hud28": "blood_test_results",
    # Legacy reference-range repair backup.
    "blood_test_results_backup_hud81": "blood_test_results",
}

# The id match can't reach a copied row whose original result was deleted
# before (by the person, or a re-import): nothing joins it to anyone. These
# copies are temporary, and that is the answer — each is dropped on a fixed
# date. Every deletion that finds one present logs this.
COPY_DROP_PLAN = {
    "blood_test_results_backup_hud28": "dropped by HUD-77 (m196)",
    "blood_test_results_backup_hud81": "retire 7 days after applying the legacy repair",
}

# Handled by name in _erase_special / _export_special.
SPECIAL = {
    "users": "the account row itself, by id; deleted last",
    "waitlist": "keyed by address",
    "access_grants": "keyed by address; grants this person issued to others lose the inviter",
    "invite_codes": "codes this person minted; their address on a code someone else minted",
    "tasks": "creator_id / assignee_id (m108)",
    "task_projects": "owner_id",
    "task_labels": "owner_id",
    "task_comments": "author_id, and comments on this person's tasks",
    "task_label_links": "links on this person's tasks and labels",
    "email_outbox": "services/mail/forget.py, by address and user id",
    "email_events": "services/mail/forget.py",
    "email_preferences": "services/mail/forget.py",
}

KEPT = {
    "email_suppressions": "the do-not-email list (address, reason, date): the one exception "
                          "the privacy policy states, so a later sign-up can't mail an address "
                          "that bounced or complained",
    "account_deletions": "the record that a deletion happened: user id, timestamps, the total "
                         "row count and each step's outcome, kept 3 years (DELETION_RECORD_RETENTION); "
                         "the addresses and paths it needed are cleared when it finishes",
    "revoked_sessions": "ended sessions' ids (a random jti, the user id, the expiry): what keeps "
                        "a signed-out or deleted account's cookie dead. No health data; each row "
                        "goes when the session would have expired (token_manager.revoke_session)",
}

DELETION_RECORD_RETENTION = timedelta(days=3 * 365)

DERIVED_VIEWS = {
    "variant_density_1mb": "materialized view over variants",
    "user_clinvar_variants": "materialized view over variants",
    "genome_clinvar_hits": "materialized view over variants",
    "user_clinvar_rsid_decoys": "plain view; holds nothing",
    "user_clinvar_variants_own": "plain view; holds nothing",
    "variant_density_1mb_own": "plain view; holds nothing",
    "unmapped_biomarkers": "plain view over shared biomarker tables",
    "pgs_selected": "plain view over the shared PGS catalog (services/pgs_catalog.py)",
}

NOT_PERSONAL = {
    # Reference corpora and lookups (the SQL tool's shared list).
    "biomarker_aliases": "reference", "biomarker_registry": "reference",
    "biomarker_supplement_mappings": "reference", "biomarker_definitions": "reference (legacy)",
    "clingen_dosage": "reference", "clingen_gene_validity": "reference",
    "clingen_variants": "reference", "clinvar_annotations": "reference",
    "gwas_associations": "reference", "pharmgkb_alleles": "reference",
    "pharmgkb_annotations": "reference", "supplement_ingredient_index": "reference",
    "supplement_products": "reference", "glossary": "reference", "rsid_merges": "reference",
    "pgs_catalog_pulls": "reference", "pgs_catalog_scores": "reference",
    "pgs_override_gaps": "reference", "pgs_overrides": "reference",
    "pgs_reference_distributions": "reference",
    "prs_panel_alleles": "reference (PRS panel alleles, HUD-71 m180)",
    "prs_panel_allele_builds": "reference (which panel-allele build is loaded)",
    "gencode_features": "reference (GENCODE v46 MANE Select gene/exon/splice coordinates, HUD-510)",
    # App plumbing.
    "processing_status": "plumbing", "schema_migrations": "plumbing",
    "annotation_runs": "plumbing", "pipeline_versions": "plumbing",
    "oauth_tokens_new": "m001's scratch table, dropped on completion",
    # Agent enrollment requests (HUD-245, m205): operator and agent
    # infrastructure. No user_id; decided_by is the operator who approved,
    # set NULL if that account goes.
    "agent_enrollments": "agent infrastructure (HUD-245)",
    "linear_agent_events": "agent infrastructure (HUD-342)",
    # The roles' Linear OAuth apps and their secrets (HUD-379, m232): no user_id.
    "linear_agent_apps": "agent infrastructure (HUD-379)",
    # The dev box's rituals, their runs and the pause switches (HUD-241,
    # m206): operator infrastructure, no user_id, nothing about a person.
    "rituals": "ritual infrastructure (HUD-241)",
    "ritual_state": "ritual infrastructure (HUD-241)",
    "ritual_runs": "ritual infrastructure (HUD-241)",
    "ritual_alerts": "ritual infrastructure (HUD-241)",
    "ritual_budget_changes": "ritual infrastructure (HUD-269)",
    # Proposed edits to the team's rules files (HUD-250, m207): operator
    # infrastructure; author_user_id is the operator, SET NULL on delete.
    "rules_edits": "rules editor infrastructure (HUD-250)",
    # The team's goals (HUD-284, m219): one row, no user_id; updated_by is
    # the operator, SET NULL on delete.
    "team_goals": "team infrastructure (HUD-284)",
    "user_notes": "single-user SQLite-era table (pipeline/schema.sql) with no owner column",
    # Shared caches whose rows exist because somebody's data asked for them,
    # but which no column ties to a person, so there is nothing to erase per
    # person. Listed for the privacy review rather than hidden.
    "snpedia_annotations": "shared cache, filled by carried rsIDs",
    "alphamissense_scores": "shared cache, filled by carried variants",
    "alphagenome_avi_scores": "shared cache, filled by carried variants (AlphaGenome AVI research predictions, HUD-510)",
    "gnomad_frequencies": "shared cache, filled by carried variants",
    "genotype_annotations": "shared cache, one SNPedia page per genotype somebody carries",
    "geocode_cache": "shared cache of place names for coordinates",
    "biomarker_review_queue": "unresolved biomarker names, no owner column",
    # Import scratch tables for the shared corpora, swapped in and dropped.
    "clinvar_annotations_staging": "reference (rebuild staging, HUD-73)",
    "gencode_features_staging": "reference (rebuild staging, HUD-510)",
    "alphamissense_scores_staging": "reference (rebuild staging)",
    "gwas_associations_staging": "reference (rebuild staging)",
    "pharmgkb_alleles_staging": "reference (rebuild staging)",
    "pharmgkb_annotations_staging": "reference (rebuild staging)",
    "page_cache": "the SNPedia client's own SQLite cache file, not in Postgres",
}

NOT_EXPORTED = {
    **APPLE_DERIVED_TABLES,
    "user_sessions": "session credentials",
    "mcp_tokens": "bearer credentials",
    "mcp_refresh_tokens": "bearer credentials",
    "renpho_accounts": "encrypted RENPHO session credentials",
    "oauth_tokens": "Oura and Withings credentials",
    "oauth_states": "sign-in state",
    "oauth_refresh_tokens": "credentials",
    "oauth_authorization_codes": "credentials",
    "granola_auth": "Granola credentials (dropped in m267, HUD-564)",
    "granola_oauth_state": "sign-in state (dropped in m267, HUD-564)",
    "spotify_tokens": "Spotify credentials",
    "push_device_tokens": "device push credentials",
    "web_push_subscriptions": "browser push credentials (HUD-320)",
    "agent_clients": "agent credentials (HUD-240)",
    "agent_tokens": "agent credentials (HUD-240)",
    "team_page_blocks": "the shared team wiki (HUD-259), owned by the team principal",
    "team_page_revisions": "the shared team wiki (HUD-259), owned by the team principal",
    "team_write_log": "the shared team wiki's write counter (HUD-259), no owner",
    "account_exports": "this export's own job row",
    "blood_test_results_backup_hud28": "a script's copy of rows already in tables/blood_test_results.csv",
    "blood_test_results_backup_hud81": "a script's copy of rows already in tables/blood_test_results.csv",
}

# Things that hold the person's data but aren't rows or uploads, named in the
# manifest so the archive says what it doesn't contain.
def not_exported_elsewhere() -> dict:
    """Things that hold the person's data but aren't rows or uploads, named
    in the manifest so the archive says what it doesn't contain.

    The contact is the privacy policy's: the reply-to address the mail
    package already uses, so HUD-92's swap to a role alias changes it here
    too. (HUD-92: the policy page has its own literal; point both at one
    constant.)"""
    from .mail.render import reply_to_address
    return {
        "claude_home": "Your own Claude's working directory on our server (/data/tenants/<your id>). "
                       f"Not included here. Ask us and we'll send it within one month: {reply_to_address()}",
    }

CONVENTIONS = {
    "user_id": "your account's id; every row in tables/ is yours",
    "id": "the row's id here; other tables refer to it (e.g. report_id, study_id)",
    "timestamps": "ISO 8601",
    "json": "cells holding a list or object are JSON",
    "empty": "an empty cell is no value",
}

# A line per table, by exact name or by prefix: the data dictionary in the
# manifest. test_account_data.py checks every exportable table has one.
DICTIONARY = {
    "users": "your account: address, name, when it was created, and the random id our product "
             "analytics (PostHog) knows you by",
    "user_identities": "the sign-in addresses linked to your account",
    "user_profile": "profile details you entered", "user_preferences": "app settings",
    "user_addresses": "addresses you saved (home, other houses)",
    "oauth_clients": "apps you connected to your data (secrets removed)",
    "oauth_client_consents": "which connected apps you approved, and when",
    "waitlist": "your waitlist sign-up", "access_grants": "your access to the service",
    "bio_age_cards": "biological-age cards you made to share (the numbers on the card, not the link's visitors)",
    "invite_codes": "invite codes you created", "onboarding": "your first-run answers",
    "ai_answer_sources": "which of your data your AI used to answer, by category",
    "ai_clients": "which AI apps you used with your data", "weekly_activity": "which weeks you used the app",
    "email_outbox": "email we sent you", "email_events": "what happened to each email (delivered, bounced)",
    "email_preferences": "your email choices", "email_suppressions": "addresses we won't email",
    "apple_health_samples": "Apple Health readings: resting heart rate, HRV (SDNN), VO2 max (with test type) "
                            "and weight, one row per sample, with the app and device that wrote it",
    "apple_health_daily_totals": "Apple Health steps and active energy per day, as HealthKit summed them, "
                                 "with each app's share",
    "apple_health_heart_rate_hourly": "Apple Health heart rate per hour: lowest, average and highest",
    "apple_health_sleep_segments": "Apple Health sleep stages (in bed, core, deep, REM, awake), one row "
                                   "per segment, with the app and device that wrote it",
    "variants": "your genome calls, one row per site (also genome/variants.vcf.gz)",
    "genome_sources": "each genome file you imported: kind, build, counts",
    "genome_bundles": "imported .genome bundles", "genome_reads": "sequencing read files on record",
    "genome_qc_reports": "quality checks on your genome", "genome_concordance_sample": "genome cross-checks",
    "genome_labs_briefs": "written plain-English summary synthesizing your genetic findings and latest lab results",
    "fitness_briefs": "written plain-English summary synthesizing your workouts, muscle balance, cardio, body composition, and nutrition",
    "genome_connections": "genome services you connected", "genome_connection_events": "their events",
    "gene_assessments": "per-gene findings", "wgs_analyses": "whole-genome analyses",
    "absolute_risk": "absolute risk estimates", "prs_runs": "polygenic score runs", "prs_scores": "polygenic scores",
    "pharmcat_": "drug-gene (pharmacogenomic) results", "phenoage_results": "biological-age results",
    "prior_phenotype_status": "how your genetics compare with your recorded traits",
    "dna_": "DNA insights and summaries", "insight_rejections": "insights held back by checks",
    "user_allele_matches": "annotations matched to alleles you carry",
    "user_ancestry": "ancestry estimate", "user_apoe": "APOE genotype", "user_haplogroups": "haplogroups",
    "user_clinvar_variants_prev": "previous ClinVar matches", "user_gene_": "per-gene variant summaries",
    "user_callable_blocks": "genome-wide callable sequencing ranges",
    "user_locus_depth": "sequencing depth at key sites", "user_exercise_summary": "exercise totals",
    "blood_test_": "blood test reports and their results", "lab_test_": "other lab reports and results",
    "lab_upload_failures": "lab report uploads that were refused, and why",
    "imaging_": "imaging studies and series", "medical_documents": "medical documents and notes",
    "health_": "health notes, actions and questionnaire", "family_medical_history": "family history",
    "personal_medical_history": "your medical history", "visits": "places you visited",
    "mood_": "mood questionnaires and check-ins", "questionnaire_drafts": "answers saved part-way through a mood questionnaire, before it is submitted", "daily_diary": "journal entries (also journal/)",
    "food_": "food log, goals and photos", "foods": "foods you added", "nutrition_import": "nutrition imports",
    "supplement": "supplements, their periods and recommendations",
    "dedupe_log_m213": "duplicate Strong workouts removed in a cleanup, kept so it can be undone",
    "habit": "habits and completions", "manual_": "workouts you logged", "strong_": "Strong app workouts",
    "workout_": "workout templates and heart-rate samples", "exercise_": "your exercises and aliases",
    "oura_daily_spo2": "Oura ring overnight blood oxygen (SpO2) and breathing disturbance index",
    "oura_": "Oura ring data", "peloton_": "Peloton workouts and performance metrics", "withings_segmental_measurements": "segmental body composition by body part (torso, arms, legs)", "withings_": "Withings scale and blood pressure data",
    "location_": "location history and places", "daily_locations": "where you were each day",
    "saved_places": "places you saved", "weather_daily": "weather where you were",
    "screen_time_": "screen time targets", "spotify_": "Spotify listening",
    "granola_transcripts": "meeting transcripts (dropped in m267, HUD-564)", "chat_": "conversations in the app",
    "life_insight_state": "which life insights you pinned or dismissed (stored as opaque keys)",
    "life_": "life insights and narratives", "wiki_": "your wiki (pages also in wiki/)",
    "bookmarks": "bookmarks", "books": "books", "amazon_orders": "Amazon orders",
    "wallets": "wallets", "holdings": "wallet holdings", "trades": "wallet trades",
    "portfolio_snapshots": "portfolio values", "upload_jobs": "your uploads and their processing",
    "import_jobs": "your unified file imports and their stage progress",
    "task": "tasks, projects, labels and comments",
    "progress_photos": "progress photos",
    "renpho_measurements": "RENPHO scale readings",
    "body_comp_scans": "InBody and DEXA body composition scans",
    "workout_videos": "workout exercise and set videos (metadata; video files live in private R2 storage)",
    "support_requests": "support requests you sent: kind, status, app details, the record each was about",
    "support_messages": "the messages in your support threads, yours and ours",
    "support_attachments": "screenshots you attached to support requests (files in files/)",
    "support_grants": "when you let support see a record, for how long, and when it ended",
    "support_access_log": "each time support read a record under your grant: who, which record, how many rows",
    "support_drafts": "support messages your AI drafted for you to confirm",
    "support_email_consents": "whether you asked for support replies to be emailed in full, the wording "
                              "you agreed to, when you turned it on and when you turned it off",
    "legal_acceptances": "which version of the Terms of Service you agreed to, and which version of the Privacy "
                         "Policy you were shown, when, and where (web or iOS)",
    "usage_events": "each time the service ran AI, processed genetic data or looked something up for "
                    "you, and when: AI requests (which "
                    "feature, the model, token counts, how long it took and whether your Claude "
                    "account or ours paid; never the text), genetic data processing jobs (type and "
                    "duration), and postcode, map and weather lookups (which service, not what was "
                    "looked up)",
    "glp1_regimens": "GLP-1 medicines you logged: medicine, dose, schedule, and when each started and ended",
    "glp1_doses": "GLP-1 doses you logged: taken, late or missed, when, the injection site and your note",
    "glp1_symptoms": "GLP-1 side effects you logged, by day and severity",
    "glp1_context": "whether you said you take insulin or a sulfonylurea, and a planned procedure's date",
    "gratitude_entries": "your gratitude journal: what you wrote each day",
    "media_recommendations": "your books, movies and TV list: what was recommended, why, your status, rating and notes",
    "user_time_zones": "the time zone your browser or phone last reported, used to send reminders at your local time",
    "notification_sends": "the reminders we sent you (such as the daily gratitude prompt): which kind, "
                          "for which day, when, and whether it went to your phone, your browser or by email",
    "usage_storage_snapshots": "how much storage your data took up each day: total bytes in our "
                               "database and in uploaded files, each split into genetic data and "
                               "everything else, and a total row count",
}
UNDESCRIBED = "rows of yours in a table not described yet"


def describe(table: str) -> str:
    t = re.sub(r"_\d+$", "", table) if table not in DICTIONARY else table
    if t in DICTIONARY:
        return DICTIONARY[t]
    best = max((k for k in DICTIONARY if t.startswith(k)), key=len, default=None)
    return DICTIONARY[best] if best else UNDESCRIBED

# Columns never written into an archive, whatever table they're in.
_SECRET_COLUMN = re.compile(
    r"(^|_)(token|access_token|refresh_token|token_hash|client_secret|secret|secret_hash|"
    r"password|code_verifier)$")

# File columns: table -> columns holding a path under the upload root.
FILE_COLUMNS = {
    "medical_documents": ("file_path",),
    "progress_photos": ("file_path",),
    "body_comp_scans": ("file_path",),
    "food_photos": ("file_path",),
    "upload_jobs": ("file_path",),
    "import_jobs": ("file_path", "secondary_file_path"),
    "imaging_studies": ("storage_path", "pdf_report_path"),
    "genome_reads": ("path",),
    "support_attachments": ("file_path",),
}

EXPORT_TTL = timedelta(hours=24)


def classified() -> dict:
    """table -> its category, for the test and for the live sweep."""
    out: dict[str, str] = {}
    for name, cat in ((BY_USER_ID, "by_user_id"), (BY_PARENT, "by_parent"),
                      (COPIES, "copy"), (SPECIAL, "special"), (KEPT, "kept"),
                      (DERIVED_VIEWS, "derived_view"), (NOT_PERSONAL, "not_personal")):
        for t in name:
            if t in out:
                raise RuntimeError(f"{t} is classified twice ({out[t]}, {cat})")
            out[t] = cat
    return out


# ─── Paths ────────────────────────────────────────────────────────────


def upload_root() -> Path:
    """Where the routers keep each person's files (routers/upload.py)."""
    env = os.getenv("UPLOAD_DIR")
    if env:
        return Path(env)
    data = Path("/data")
    if data.exists() and os.access(data, os.W_OK):
        return Path("/data/uploads")
    return Path("./data/uploads")


def wiki_images_dir() -> Path:
    """Where wiki images are kept (routers/wiki.py)."""
    env = os.getenv("WIKI_IMAGES_DIR")
    if env:
        return Path(env).resolve()
    root = Path(os.getenv("UPLOAD_DIR", "/data/uploads"))
    if root.is_dir():
        return (root / "wiki-images").resolve()
    return (Path(__file__).resolve().parents[2] / "data" / "wiki-images").resolve()


def user_hash(address: str) -> str:
    """The directory name the routers file a person's uploads under."""
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, address))[:8]


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


# ─── Small helpers over the connection ───────────────────────────────
#
# `conn` is the app's connection (backend/database.py ConnectionWrapper, or
# importkit's FakeAppConn in tests): `execute(sql, params)` returns a cursor
# with dict rows. Every statement here is plain enough for the fake to run.


def _rows(conn, sql: str, params=()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _rowcount(cur) -> int:
    n = getattr(cur, "rowcount", None)
    if n is None:
        n = getattr(getattr(cur, "_cursor", None), "rowcount", 0)
    return max(int(n or 0), 0)


_CATALOG_SQL = (
    "SELECT c.relname AS table_name, c.relkind AS kind, "
    "array_agg(a.attname::text) AS columns "
    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
    "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'm', 'v') "
    "GROUP BY c.relname, c.relkind"
)
_FK_SQL = (
    "SELECT cl.relname AS child, pr.relname AS parent "
    "FROM pg_constraint k JOIN pg_class cl ON cl.oid = k.conrelid "
    "JOIN pg_class pr ON pr.oid = k.confrelid "
    "JOIN pg_namespace n ON n.oid = cl.relnamespace "
    "WHERE k.contype = 'f' AND n.nspname = 'public' AND cl.relname <> pr.relname"
)


@dataclass
class Catalog:
    tables: dict            # name -> set of columns (base tables only)
    views: set              # views and materialized views
    fks: list               # (child, parent)

    def has(self, table: str, *cols: str) -> bool:
        return table in self.tables and all(c in self.tables[table] for c in cols)


def read_catalog(conn) -> Catalog:
    tables, views = {}, set()
    for r in _rows(conn, _CATALOG_SQL):
        if r["kind"] in ("r", "p"):
            tables[r["table_name"]] = set(c for c in (r["columns"] or []) if c)
        else:
            views.add(r["table_name"])
    fks = [(r["child"], r["parent"]) for r in _rows(conn, _FK_SQL)]
    return Catalog(tables, views, fks)


def unregistered_owned(cat: Catalog) -> list[str]:
    """Live tables with a user_id that this module's classification misses."""
    known = classified()
    return sorted(t for t, cols in cat.tables.items() if "user_id" in cols and t not in known)


def _children_first(tables: Iterable[str], fks: list) -> list[str]:
    """Order so a table is deleted before any table it references."""
    tables = sorted(set(tables))
    inside = set(tables)
    refs = {t: set() for t in tables}          # t -> tables that reference t
    for child, parent in fks:
        if child in inside and parent in inside:
            refs[parent].add(child)
    out, done = [], set()

    def visit(t, stack=()):
        if t in done:
            return
        if t in stack:           # a cycle: let it fall where it is
            return
        for c in sorted(refs[t]):
            visit(c, stack + (t,))
        done.add(t)
        out.append(t)

    for t in tables:
        visit(t)
    return out


@dataclass
class Person:
    user_id: int
    addresses: list            # lowercased, primary first
    other_addresses: set       # everyone else's, as stored and lowercased
    stored: list = field(default_factory=list)   # this person's, exactly as stored

    @property
    def lowered(self) -> list:
        return list(self.addresses)

    def folder_names(self) -> list:
        """Every upload-folder name this person's files could be under.

        The routers hash the address as stored on the users row
        (routers/upload.py `_ensure_upload_dir(user.email)`), not
        lowercased, so a mixed-case address has a different folder than its
        lowercase form. Both are candidates."""
        out = []
        for a in list(self.stored) + list(self.addresses):
            h = user_hash(a)
            if a and h not in out:
                out.append(h)
        return out


def load_person(conn, user_id: int) -> Optional[Person]:
    u = _rows(conn, "SELECT id, email FROM users WHERE id = %s", (user_id,))
    if not u:
        return None
    stored = [(u[0]["email"] or "").strip()]
    for r in _rows(conn, "SELECT email FROM user_identities WHERE user_id = %s", (user_id,)):
        a = (r["email"] or "").strip()
        if a and a not in stored:
            stored.append(a)
    addresses = []
    for a in stored:
        if a and a.lower() not in addresses:
            addresses.append(a.lower())
    others = set()
    # People only: an agent's reserved address (HUD-240) shares no folder.
    for r in _rows(conn, "SELECT id, email FROM users WHERE kind = 'person'"):
        if r["id"] != user_id and r["email"]:
            others |= {r["email"].strip(), r["email"].strip().lower()}
    for r in _rows(conn, "SELECT user_id, email FROM user_identities"):
        if r["user_id"] != user_id and r["email"]:
            others |= {r["email"].strip(), r["email"].strip().lower()}
    return Person(user_id, addresses, others, [a for a in stored if a])


def analytics_ids(conn, person: Person) -> list:
    """Every analytics id this person's events went out under (HUD-125): the
    account's, and any on their waitlist row or grants. Read before the rows
    go, kept on the deletion row, and used to delete the PostHog person."""
    out = []
    rows = _rows(conn, "SELECT analytics_id FROM users WHERE id = %s", (person.user_id,))
    if person.addresses:
        for t in ("waitlist", "access_grants"):
            rows += _rows(conn, f"SELECT analytics_id FROM {t} WHERE lower(email) = ANY(%s)",
                          (person.addresses,))
    for r in rows:
        a = r.get("analytics_id")
        if a and a not in out:
            out.append(a)
    return out


def legacy_analytics_addresses(conn, person: Person) -> list:
    """The addresses PostHog may hold a person under from before HUD-125:
    those on this person's rows that m192/m193 backfilled
    (`analytics_id_legacy`), lowercased as they were sent. An account
    created after the change, with a waitlist row and grants made after it,
    has none, and its deletion sends PostHog no address at all."""
    out = []
    rows = _rows(conn, "SELECT email FROM users WHERE id = %s AND analytics_id_legacy",
                 (person.user_id,))
    if person.addresses:
        for t in ("waitlist", "access_grants"):
            rows += _rows(conn, f"SELECT email FROM {t} WHERE lower(email) = ANY(%s) AND analytics_id_legacy",
                          (person.addresses,))
    for r in rows:
        a = (r.get("email") or "").strip().lower()
        if a and a not in out:
            out.append(a)
    return out


# ─── Files ────────────────────────────────────────────────────────────
#
# A person's upload folder is named by 8 hex characters of a hash of their
# address, so two addresses can share one (security review S3). Two rules
# follow:
#
#   * Export takes only files a row of theirs points at, never a folder's
#     contents: after a deletion, a colliding folder could hold the deleted
#     person's leftovers, or someone else's.
#   * Deletion removes the referenced files, and a whole folder only when no
#     other account's address hashes to it — then everything in it is
#     provably theirs.
#
# Follow-up (not this ticket): key the folders by user id, which is a
# migration across every router that writes them.


@dataclass
class FilePlan:
    dirs: list = field(default_factory=list)          # whole folders, provably theirs (deletion only)
    files: list = field(default_factory=list)         # referenced files and directories
    wiki_images: list = field(default_factory=list)   # (path, shared?)
    outside_root: int = 0                             # referenced, but not under the root


def _referenced(conn, person: Person, cat: Optional[Catalog]) -> tuple[list, int]:
    """Paths rows of this person's point at, under the upload root."""
    root = upload_root()
    paths, outside = [], 0
    queries = [(t, f"SELECT {', '.join(cols)} FROM {t} WHERE user_id = %s", (person.user_id,), cols)
               for t, cols in FILE_COLUMNS.items()
               if cat is None or cat.has(t, "user_id", *cols)]
    if cat is None or (cat.has("imaging_series", "study_id", "storage_path")
                       and cat.has("imaging_studies", "user_id")):
        ids = _ids(conn, "SELECT id FROM imaging_studies WHERE user_id = %s", (person.user_id,))
        if ids:
            queries.append(("imaging_series", "SELECT storage_path FROM imaging_series WHERE study_id = ANY(%s)",
                            (ids,), ("storage_path",)))
    from . import blob_store as _blob, r2_storage as _r2
    r2_on = _r2.is_uploads_configured()
    for _t, sql, params, cols in queries:
        for r in _rows(conn, sql, params):
            for c in cols:
                p = r.get(c)
                if not p:
                    continue
                path = Path(p)
                if not path.is_absolute():
                    path = root / path
                if _blob.upload_key_for_path(path, root=root) is None:
                    outside += 1
                    continue
                if str(path) not in paths:
                    paths.append(str(path))
    if cat is None or cat.has("supplement_definitions", "user_id", "image_url"):
        from .supplement_images import FILENAME_RE
        for r in _rows(conn, "SELECT image_url FROM supplement_definitions WHERE user_id = %s", (person.user_id,)):
            url = r.get("image_url") or ""
            if not url.startswith("/api/supplements/") or "/image/" not in url:
                continue
            fname = url.rsplit("/", 1)[-1]
            if not FILENAME_RE.match(fname):
                continue
            for h in person.folder_names():
                cand = root / h / "supplement_images" / fname
                if (cand.is_file() and not cand.is_symlink() and _inside(cand, root)) or r2_on:
                    if str(cand) not in paths:
                        paths.append(str(cand))
    return paths, outside


@dataclass
class FileGuard:
    """Who else holds an upload address or a wiki image: read across people,
    because a deletion's own reason sees only the person going."""
    others: set
    image_owners: dict    # filename -> {user ids}

    def image_shared(self, name: str, user_id: int) -> bool:
        return bool(self.image_owners.get(name, set()) - {user_id})


def read_file_guard(get_conn, user_id: int) -> FileGuard:
    """On its own connection, under its own reason. Raises if it can see
    nobody: an empty answer would read as "this folder is all theirs", and a
    deletion would remove files that belong to someone else."""
    from . import db_context
    with db_context.cross_user("account.file_guard"), get_conn() as conn:
        users = _rows(conn, "SELECT id, email, kind FROM users")
        identities = _rows(conn, "SELECT user_id, email FROM user_identities")
        images = _rows(conn, "SELECT user_id, filename FROM wiki_images")
    if not users and not identities:
        raise RuntimeError("account: the file guard read nobody; refusing to plan any files")
    # Every database holds the team's principal (m212) besides the person, so
    # a read that shows only them, or misses an identity's account, was
    # narrowed by a policy slip, not by an empty table.
    seen = {r["id"] for r in users}
    if not seen - {user_id}:
        raise RuntimeError("account: the file guard read only the person going; refusing to plan any files")
    if any(r["user_id"] not in seen for r in identities):
        raise RuntimeError("account: the file guard missed an identity's account; refusing to plan any files")
    others: set = set()
    for r in users:
        if r["id"] != user_id and r["email"] and r.get("kind") == "person":
            others |= {r["email"].strip(), r["email"].strip().lower()}
    for r in identities:
        if r["user_id"] != user_id and r["email"]:
            others |= {r["email"].strip(), r["email"].strip().lower()}
    owners: dict = {}
    for r in images:
        owners.setdefault(r["filename"], set()).add(r["user_id"])
    return FileGuard(others, owners)


def plan_files(conn, person: Person, cat: Optional[Catalog] = None, guard: Optional[FileGuard] = None) -> FilePlan:
    root = upload_root()
    if guard is not None:
        person.other_addresses = guard.others
    plan = FilePlan()
    other_hashes = {user_hash(a) for a in person.other_addresses}
    from . import r2_storage
    r2_uploads_on = r2_storage.is_uploads_configured()
    for h in person.folder_names():
        d = root / h
        if h in other_hashes:
            logger.error("account: an upload folder is shared with another account (user %s); "
                         "taking referenced files only", person.user_id)
            continue
        if (d.is_dir() or r2_uploads_on) and str(d) not in plan.dirs:
            plan.dirs.append(str(d))
    # Imports v2 (HUD-514): private per-user chunked upload staging directory
    # keyed by uid hash (distinct from email-hashed upload_dna folders).
    from . import import_jobs as _ij
    imp_dir = root / "imports" / _ij.user_import_folder_name(person.user_id)
    if imp_dir.is_dir() and str(imp_dir) not in plan.dirs:
        plan.dirs.append(str(imp_dir))
    # WGS callable blocks tabix store (HUD-518): private per-user bgzip+tabix
    # directory keyed by uid hash (local disk + R2 under uploads/callable_blocks/).
    from . import callable_blocks_store as _cbs
    cb_dir = _cbs.user_callable_dir(person.user_id, root=root)
    if (cb_dir.is_dir() or r2_uploads_on) and str(cb_dir) not in plan.dirs:
        plan.dirs.append(str(cb_dir))
    plan.files, plan.outside_root = _referenced(conn, person, cat)
    if cat is None or cat.has("wiki_images", "user_id", "filename"):
        wdir = wiki_images_dir()
        mine = [r["filename"] for r in _rows(
            conn, "SELECT filename FROM wiki_images WHERE user_id = %s", (person.user_id,))]
        for name in mine:
            if not name or "/" in name or "\\" in name or name.startswith("."):
                continue
            if guard is not None:
                if person.user_id not in guard.image_owners.get(name, set()):
                    # The guard can't see an image the person's own read says
                    # is theirs, so it can't see who else holds it either.
                    raise RuntimeError("account: the file guard missed the person's own wiki image; "
                                       "refusing to plan any files")
                shared = guard.image_shared(name, person.user_id)
            else:
                others = _rows(conn, "SELECT user_id FROM wiki_images WHERE filename = %s", (name,))
                shared = any(o["user_id"] != person.user_id for o in others)
            plan.wiki_images.append((str(wdir / name), shared))
    return plan


def _remove_files(plan: FilePlan) -> dict:
    out = {"dirs": 0, "files": 0, "wiki_images": 0, "wiki_images_shared_kept": 0,
           "outside_root": plan.outside_root, "errors": 0}
    root = upload_root().resolve()
    for d in plan.dirs:
        p = Path(d)
        if not _inside(p, root) or p.resolve() == root:
            out["errors"] += 1
            continue
        try:
            if p.exists():
                shutil.rmtree(p)
            out["dirs"] += 1
        except OSError:
            logger.exception("account: could not remove an upload folder")
            out["errors"] += 1
    for f in plan.files:
        p = Path(f)
        try:
            if p.is_dir() and not p.is_symlink():
                # A referenced directory (an imaging study): never a top-level
                # folder, which could be someone else's too.
                if len(p.resolve().relative_to(root).parts) < 2:
                    out["errors"] += 1
                    continue
                shutil.rmtree(p)
            else:
                p.unlink(missing_ok=True)
            out["files"] += 1
        except OSError:
            out["errors"] += 1
    for f, shared in plan.wiki_images:
        if shared:
            out["wiki_images_shared_kept"] += 1
            continue
        try:
            Path(f).unlink(missing_ok=True)
            out["wiki_images"] += 1
        except OSError:
            out["errors"] += 1
    return out


# ─── Erasure: the rows ────────────────────────────────────────────────


def _admin_function(conn, signature: str) -> bool:
    """Is this hh_admin function there? A boot whose m245 timed out stays at
    schema 244 and goes on (the migration docstring), so callers keep the
    path that worked before it."""
    row = conn.execute("SELECT to_regprocedure(%s) IS NOT NULL AS ok", (signature,)).fetchone()
    return bool(row and row["ok"])


def _ids(conn, sql, params) -> list:
    return [r["id"] for r in _rows(conn, sql, params)]


def erase_rows(conn, person: Person, cat: Catalog,
               forget: Optional[Callable] = None) -> dict:
    """Delete every row this person owns, in the caller's transaction.

    Returns {table: rows removed} plus "_unregistered": live tables with a
    user_id that the classification doesn't know (erased anyway)."""
    uid = person.user_id
    addrs = person.lowered
    counts: dict[str, int] = {}

    def run(table, sql, params):
        cur = conn.execute(sql, params)
        counts[table] = counts.get(table, 0) + _rowcount(cur)

    # Other people's rows that only point at this person keep the row and
    # lose the pointer. Under the reason that is hh_admin.detach_person (m245):
    # account.delete can't see a row once it no longer names them, and
    # Postgres checks an UPDATE's new row against the SELECT policies too.
    # Before m245 (the owner's connection) the plain UPDATEs below.
    detached = _admin_function(conn, "hh_admin.detach_person(integer)")
    if detached:
        got = _json(conn.execute("SELECT hh_admin.detach_person(%s) AS r", (uid,)).fetchone()["r"]) or {}
        for t, n in got.items():
            counts[t] = counts.get(t, 0) + int(n or 0)

    # Tasks first: their links and comments hang off rows deleted below.
    if cat.has("tasks", "id"):
        projects = _ids(conn, "SELECT id FROM task_projects WHERE owner_id = %s", (uid,)) \
            if cat.has("task_projects", "owner_id") else []
        tasks = set(_ids(conn, "SELECT id FROM tasks WHERE creator_id = %s", (uid,))) \
            if cat.has("tasks", "creator_id") else set()
        if projects and cat.has("tasks", "project_id"):
            tasks |= set(_ids(conn, "SELECT id FROM tasks WHERE project_id = ANY(%s)", (projects,)))
        labels = _ids(conn, "SELECT id FROM task_labels WHERE owner_id = %s", (uid,)) \
            if cat.has("task_labels", "owner_id") else []
        tasks = sorted(tasks)
        if cat.has("task_label_links", "task_id"):
            if tasks:
                run("task_label_links", "DELETE FROM task_label_links WHERE task_id = ANY(%s)", (tasks,))
            if labels:
                run("task_label_links", "DELETE FROM task_label_links WHERE label_id = ANY(%s)", (labels,))
        if cat.has("task_comments", "task_id"):
            if tasks:
                run("task_comments", "DELETE FROM task_comments WHERE task_id = ANY(%s)", (tasks,))
            if cat.has("task_comments", "author_id"):
                run("task_comments", "DELETE FROM task_comments WHERE author_id = %s", (uid,))
        if cat.has("tasks", "assignee_id") and not detached:
            run("tasks", "UPDATE tasks SET assignee_id = NULL WHERE assignee_id = %s", (uid,))
        if tasks:
            run("tasks", "DELETE FROM tasks WHERE id = ANY(%s)", (tasks,))
        if labels:
            run("task_labels", "DELETE FROM task_labels WHERE id = ANY(%s)", (labels,))
        if projects:
            if cat.has("task_project_members", "project_id"):
                run("task_project_members",
                    "DELETE FROM task_project_members WHERE project_id = ANY(%s)", (projects,))
            run("task_projects", "DELETE FROM task_projects WHERE id = ANY(%s)", (projects,))

    # Script-made copies, through the rows they copy, before those go.
    for copy_, source in sorted(COPIES.items()):
        if source not in BY_PARENT or not cat.has(copy_, "id"):
            continue
        parent, key = BY_PARENT[source]
        if not (cat.has(source, key) and cat.has(parent, "user_id")):
            continue
        pids = _ids(conn, f"SELECT id FROM {parent} WHERE user_id = %s", (uid,))
        rids = _ids(conn, f"SELECT id FROM {source} WHERE {key} = ANY(%s)", (pids,)) if pids else []
        if rids:
            run(copy_, f"DELETE FROM {copy_} WHERE id = ANY(%s)", (rids,))

    # Children owned through a parent, before the parents go.
    for child, (parent, key) in sorted(BY_PARENT.items()):
        if not (cat.has(child, key) and cat.has(parent, "user_id")):
            continue
        ids = _ids(conn, f"SELECT id FROM {parent} WHERE user_id = %s", (uid,))
        if ids:
            run(child, f"DELETE FROM {child} WHERE {key} = ANY(%s)", (ids,))

    # Every user_id table, classified or not, children before parents.
    unregistered = unregistered_owned(cat)
    owned = [t for t in (set(BY_USER_ID) | set(unregistered))
             if cat.has(t, "user_id") and t != "users"]
    for t in _children_first(owned, cat.fks):
        run(t, f"DELETE FROM {t} WHERE user_id = %s", (uid,))

    # Address-keyed rows.
    if addrs:
        if cat.has("waitlist", "email"):
            run("waitlist", "DELETE FROM waitlist WHERE lower(email) = ANY(%s)", (addrs,))
        if cat.has("access_grants", "email"):
            run("access_grants", "DELETE FROM access_grants WHERE lower(email) = ANY(%s)", (addrs,))
        if cat.has("invite_codes", "redeemed_email") and not detached:
            run("invite_codes", "UPDATE invite_codes SET redeemed_email = NULL "
                "WHERE lower(redeemed_email) = ANY(%s)", (addrs,))
    if cat.has("access_grants", "inviter_user_id") and not detached:
        run("access_grants", "UPDATE access_grants SET inviter_user_id = NULL "
            "WHERE inviter_user_id = %s", (uid,))
    if cat.has("invite_codes", "inviter_user_id"):
        run("invite_codes", "DELETE FROM invite_codes WHERE inviter_user_id = %s", (uid,))

    # Email records (privacy policy §7), the do-not-email list excepted.
    if cat.has("email_outbox", "to_address"):
        if forget is None:
            from .mail.forget import forget_address as forget
        first = True
        for a in addrs or [""]:
            got = forget(conn, a, user_id=uid if first else None)
            first = False
            for k, v in (got or {}).items():
                counts[f"email_{k}"] = counts.get(f"email_{k}", 0) + int(v or 0)

    if cat.has("users", "id"):
        run("users", "DELETE FROM users WHERE id = %s", (uid,))

    counts = {k: v for k, v in counts.items() if v}
    counts["_unregistered"] = unregistered
    return counts


# ─── Erasure: the job ────────────────────────────────────────────────


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def request_deletion(conn, user_id: int) -> int:
    """Record the deletion and shut every door, in one transaction.

    After this commits nothing the person held still works: their access
    grant is revoked (so no sign-in is admitted), their bearer tokens and
    OAuth refresh tokens are revoked. The rows themselves go in
    run_deletion. Returns the deletion id; a second request while one is
    open returns the open one."""
    open_ = _rows(conn, "SELECT id FROM account_deletions WHERE user_id = %s "
                        "AND status = ANY(%s)", (user_id, ["pending", "running", "failed"]))
    if open_:
        return open_[0]["id"]
    person = load_person(conn, user_id)
    if person is None:
        raise LookupError("no such account")
    row = conn.execute(
        "INSERT INTO account_deletions (user_id, status, context) VALUES (%s, %s, %s) RETURNING id",
        (user_id, "pending", json.dumps({"addresses": person.addresses,
                                         "analytics_ids": analytics_ids(conn, person),
                                         "legacy_addresses": legacy_analytics_addresses(conn, person)})),
    ).fetchone()
    now = _now()
    if person.addresses:
        conn.execute("UPDATE access_grants SET revoked_at = %s "
                     "WHERE lower(email) = ANY(%s) AND revoked_at IS NULL", (now, person.addresses))
        # Immediately lock out all sessions/sign-ins in this process until
        # run_deletion removes the users row (covers OPEN_SIGNUPS accounts
        # that have no access_grants row).
        try:
            from ..auth.config import auth_config
            auth_config.block_addresses(person.addresses)
        except Exception:  # noqa: BLE001
            pass
    conn.execute("UPDATE mcp_tokens SET revoked_at = %s WHERE user_id = %s AND revoked_at IS NULL",
                 (now, user_id))
    conn.execute("UPDATE oauth_refresh_tokens SET revoked_at = %s "
                 "WHERE user_id = %s AND revoked_at IS NULL", (now, user_id))
    # The phones stop receiving at once, not when the rows are erased (HUD-434).
    conn.execute("DELETE FROM push_device_tokens WHERE user_id = %s", (user_id,))
    conn.execute("DELETE FROM oauth_client_consents WHERE user_id = %s", (user_id,))
    # Support access grants end with the account, now, not when the rows go
    # (HUD-68 S17): an operator read in between finds no live grant.
    conn.execute("UPDATE support_grants SET revoked_at = %s, revoked_reason = %s "
                 "WHERE user_id = %s AND revoked_at IS NULL", (now, "account", user_id))
    # Exports: an archive of everything must not outlive the request to
    # delete everything (security review S4). One being built notices at
    # its end (run_export re-checks) and throws its work away.
    # UPDATE … RETURNING, not a read first: it waits on a job finishing its
    # row and sees the path that job just wrote.
    gone = conn.execute("UPDATE account_exports SET status = %s, error = %s "
                        "WHERE user_id = %s AND status = ANY(%s) RETURNING path",
                        ("failed", "account deleted", user_id, ["pending", "running", "ready"])).fetchall()
    gone += conn.execute("UPDATE account_exports SET error = %s WHERE user_id = %s AND status = %s "
                         "AND path IS NOT NULL RETURNING path",
                         ("account deleted", user_id, "downloaded")).fetchall()
    for e in gone:
        _unlink_archive(e["path"])
    conn.execute("UPDATE account_exports SET path = NULL WHERE user_id = %s", (user_id,))
    conn.commit()
    _forget_auth_caches()
    return row["id"]


def _unlink_archive(path) -> bool:
    """Remove an export archive from R2 and local disk. Returns False if R2 deletion failed."""
    if not path:
        return True
    root = upload_root()
    from . import blob_store
    ok, failed_key = blob_store.delete_upload(path, root=root)
    if failed_key is not None:
        logger.warning("account: R2 archive delete failed for %s; will retry on next sweep", failed_key)
    p = Path(path)
    local_ok = True
    if _inside(p, root):
        try:
            p.unlink(missing_ok=True)
            p.with_name(p.name + ".part").unlink(missing_ok=True)
        except OSError:
            local_ok = False
    return bool(ok and local_ok)


def account_open(conn, user_id: int) -> bool:
    """The account exists and no deletion of it has been asked for."""
    if not _rows(conn, "SELECT id FROM users WHERE id = %s", (user_id,)):
        return False
    return not _rows(conn, "SELECT id FROM account_deletions WHERE user_id = %s AND status = ANY(%s)",
                     (user_id, ["pending", "running", "failed", "done"]))


def _forget_auth_caches() -> None:
    try:
        from ..auth.dependencies import _forget_person
        _forget_person()
    except Exception:  # noqa: BLE001
        logger.debug("account: person cache not cleared", exc_info=True)
    try:
        from ..auth.config import auth_config
        auth_config.forget_grants()
    except Exception:  # noqa: BLE001
        logger.debug("account: grants cache not cleared", exc_info=True)
    try:
        from ..auth.token_manager import TokenManager
        TokenManager.clear_refresh_grace()
    except Exception:  # noqa: BLE001
        logger.debug("account: refresh grace cache not cleared", exc_info=True)


@dataclass
class Effects:
    """What a deletion does outside the database. Swapped out in tests."""
    revoke_provider: Callable = None      # (service, access_token) -> str
    disconnect_tenant: Callable = None    # (user_id) -> str
    drop_reader_role: Callable = None     # (user_id) -> str
    delete_analytics_person: Callable = None  # (distinct_id) -> str
    delete_r2_objects: Callable = None    # (keys) -> tuple[int, list[str]]
    delete_r2_upload_objects: Callable = None  # (keys) -> tuple[int, list[str]]
    refresh_views: Callable = None        # () -> dict
    alert: Callable = None                # (message) -> None; ids and step names only
    notify: bool = True                   # queue the "account deleted" notice

    def __post_init__(self):
        self.revoke_provider = self.revoke_provider or revoke_provider_token
        self.disconnect_tenant = self.disconnect_tenant or _disconnect_tenant
        self.drop_reader_role = self.drop_reader_role or _drop_reader_role
        self.delete_analytics_person = self.delete_analytics_person or _delete_analytics_person
        self.delete_r2_objects = self.delete_r2_objects or _delete_r2_objects
        self.delete_r2_upload_objects = self.delete_r2_upload_objects or _delete_r2_upload_objects
        self.refresh_views = self.refresh_views or _refresh_views
        self.alert = self.alert or alert_operators


def revoke_provider_token(service: str, access_token: str) -> str:
    """Tell the provider to forget the grant, where it has an API for it.

    Oura documents one (GET /oauth/revoke). Withings doesn't: the
    tokens are deleted here and the person revokes the app on their side
    (listed in the deletion runbook)."""
    if service != "oura":
        return "manual"
    try:
        import httpx
        r = httpx.get("https://api.ouraring.com/oauth/revoke",
                      params={"access_token": access_token}, timeout=10)
        return "revoked" if r.status_code < 300 else f"http_{r.status_code}"
    except Exception:  # noqa: BLE001
        logger.warning("account: Oura revoke failed", exc_info=False)
        return "error"


def _disconnect_tenant(user_id: int) -> str:
    try:
        from . import claude_tenants
        claude_tenants.disconnect(user_id)
        return "removed"
    except Exception as e:  # noqa: BLE001
        logger.error("account: could not remove tenant home for user %s: %s",
                     user_id, type(e).__name__)
        return "error"


def _drop_reader_role(user_id: int) -> str:
    """DROP ROLE hh_reader_<id> on its own connection, after the erase.

    Its grants are memberships and role settings, which go with it; it owns
    nothing, so nothing blocks the drop."""
    from . import sql_reader
    try:
        from ..database import get_db_context
        with get_db_context() as conn:
            if _admin_function(conn, "hh_admin.drop_reader(integer)"):
                # SECURITY DEFINER, held to account.delete and this person (m245).
                outcome = conn.execute("SELECT hh_admin.drop_reader(%s) AS r", (int(user_id),)).fetchone()["r"]
            else:
                # Before m245 (a boot whose m245 timed out): the owner's
                # connection, which can drop the role itself.
                role = sql_reader.role_name(user_id)
                if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                    conn.execute(f"DROP ROLE IF EXISTS {role}")
                    outcome = "dropped"
                else:
                    outcome = "absent"
            conn.commit()
        with sql_reader._lock:
            sql_reader._ensured_roles.discard(int(user_id))
        return outcome
    except Exception as e:  # noqa: BLE001
        logger.error("account: could not drop reader role for user %s: %s",
                     user_id, type(e).__name__)
        return "error"


def _delete_analytics_person(distinct_id: str) -> str:
    from . import analytics
    return analytics.delete_person(distinct_id)


def _delete_r2_objects(keys: list[str]) -> tuple[int, list[str]]:
    from . import r2_storage
    return r2_storage.delete_objects_with_failures(keys)


def _delete_r2_upload_objects(keys: list[str]) -> tuple[int, list[str]]:
    from . import blob_store
    return blob_store.delete_r2_upload_objects_with_failures(keys)


def _refresh_views() -> dict:
    from .genome_views import refresh_genome_views
    return refresh_genome_views()


def alert_operators(message: str, title: str = "Account deletion needs a look") -> None:
    """An operator alert: the log line, and a push to each operator's
    devices. Names people by user id only (CLAUDE.md, "Email")."""
    logger.error("account: ALERT %s", message)
    try:
        from ..auth.config import auth_config
        from ..database import get_db_context
        from .push import send_push
        ops = [e.lower() for e in (auth_config.operators or [])]
        if not ops:
            return
        with get_db_context() as conn:
            ids = [r["id"] for r in conn.execute(
                "SELECT id FROM users WHERE lower(email) = ANY(%s)", (ops,)).fetchall()]
        for i in ids:
            send_push(i, title, message[:180])
    except Exception:  # noqa: BLE001 — the log line is the alert of record
        logger.debug("account: operator push not sent", exc_info=True)


def unclassified_live(cat: Catalog) -> list:
    """Every live table or view this module doesn't classify, owner column
    or not: a script's backup copy (`blood_test_results_backup_hud28`) holds
    people's rows with no user_id, and outlives their deletion unless
    somebody looks (privacy review P1)."""
    known = classified()
    return sorted(t for t in set(cat.tables) | set(cat.views) if t not in known)


def request_own_deletion(get_conn, user_id: int) -> int:
    """request_deletion for the person asking: under account.delete, since
    it touches credential rows no person's connection may write."""
    from . import db_context
    with db_context.cross_user("account.delete", subject=int(user_id)), get_conn() as conn:
        return request_deletion(conn, int(user_id))


def _deletion_owner(get_conn, deletion_id: int) -> Optional[int]:
    from . import db_context
    with db_context.cross_user("sweep.account"), get_conn() as conn:
        rows = _rows(conn, "SELECT user_id FROM account_deletions WHERE id = %s", (deletion_id,))
    return int(rows[0]["user_id"]) if rows and rows[0]["user_id"] is not None else None


def run_deletion(get_conn, deletion_id: int, effects: Optional[Effects] = None) -> dict:
    """Finish a deletion, under account.delete for its owner."""
    from . import db_context
    uid = _deletion_owner(get_conn, deletion_id)
    if uid is None:
        return {}
    with db_context.cross_user("account.delete", subject=uid):
        return _run_deletion(get_conn, deletion_id, effects)


def _run_deletion(get_conn, deletion_id: int, effects: Optional[Effects] = None) -> dict:
    """Finish a deletion. Safe to run again on one that stopped part-way.

    `get_conn` is a context-manager factory for the app's connection.

    What the deletion row keeps (privacy review P2): the total number of
    rows deleted and each step's outcome. Never per-table counts — "12 PHQ-9
    responses" is a health fact about the person — and, once done, nothing
    that names them."""
    effects = effects or Effects()
    with get_conn() as conn:
        rows = _rows(conn, "SELECT id, user_id, status, context, steps FROM account_deletions "
                           "WHERE id = %s", (deletion_id,))
        if not rows or rows[0]["status"] == "done":
            return (_json(rows[0]["steps"]) or {}) if rows else {}
        d = rows[0]
        uid = d["user_id"]
        context = _json(d["context"]) or {}
        steps = _json(d["steps"]) or {}
        conn.execute("UPDATE account_deletions SET status = %s, started_at = %s WHERE id = %s",
                     ("running", _now(), deletion_id))
        conn.commit()

    try:
        if "db" not in steps:
            queued = False
            # Before this connection opens, and before anything is removed.
            guard = read_file_guard(get_conn, uid)
            with get_conn() as conn:
                cat = read_catalog(conn)
                person = load_person(conn, uid)
                if person is None:
                    person = Person(uid, context.get("addresses") or [], set(),
                                    context.get("stored") or [])
                files = plan_files(conn, person, cat, guard=guard)
                # Merged with what the request kept: a resumed run may find
                # the users row already gone.
                ids = analytics_ids(conn, person)
                for a in context.get("analytics_ids") or []:
                    if a not in ids:
                        ids.append(a)
                legacy = legacy_analytics_addresses(conn, person)
                for a in context.get("legacy_addresses") or []:
                    if a not in legacy:
                        legacy.append(a)
                r2_keys: list[str] = list(context.get("r2_keys") or [])
                if cat.has("workout_videos", "user_id", "r2_key"):
                    cols = "r2_key, thumb_r2_key" if cat.has("workout_videos", "thumb_r2_key") else "r2_key"
                    for vr in _rows(conn, f"SELECT {cols} FROM workout_videos WHERE user_id = %s", (uid,)):
                        if vr.get("r2_key") and vr["r2_key"] not in r2_keys:
                            r2_keys.append(vr["r2_key"])
                        if vr.get("thumb_r2_key") and vr["thumb_r2_key"] not in r2_keys:
                            r2_keys.append(vr["thumb_r2_key"])
                r2_blob_keys: list[str] = list(context.get("r2_blob_keys") or [])
                from . import blob_store as _blob
                for uk in _blob.collect_user_r2_upload_keys(
                    files.dirs, files.files, files.wiki_images, root=upload_root(),
                ):
                    if uk not in r2_blob_keys:
                        r2_blob_keys.append(uk)
                context = {"addresses": person.addresses, "stored": person.stored,
                           "analytics_ids": ids, "legacy_addresses": legacy,
                           "dirs": files.dirs, "files": files.files,
                           "wiki_images": files.wiki_images, "outside_root": files.outside_root,
                           "r2_keys": r2_keys, "r2_blob_keys": r2_blob_keys}
                # Provider grants, while the tokens still exist. Outcomes
                # are kept as counts: which devices someone used is theirs.
                outcomes = []
                if cat.has("oauth_tokens", "user_id", "service", "access_token"):
                    # As the person, whose own rows these are: no reason reads a token.
                    from . import db_context
                    with db_context.as_user(uid), get_conn() as own:
                        tokens = _rows(own, "SELECT service, access_token FROM oauth_tokens WHERE user_id = %s", (uid,))
                    for r in tokens:
                        outcomes.append(effects.revoke_provider(r["service"], r["access_token"]))
                conn.execute("UPDATE account_deletions SET context = %s WHERE id = %s",
                             (json.dumps(context), deletion_id))
                conn.commit()

                conn.execute("SET LOCAL statement_timeout = '30min'")
                conn.execute("SET LOCAL idle_in_transaction_session_timeout = '30min'")
                counts = erase_rows(conn, person, cat)
                # The notice, in the transaction that did the deleting and
                # after forget_address, which would otherwise remove it.
                if effects.notify and person.addresses:
                    conn.execute("SAVEPOINT deletion_notice")
                    try:
                        from .mail.outbox import enqueue
                        enqueue(conn, "account_deleted", person.addresses[0],
                                dedupe_key=f"account_deleted:{deletion_id}")
                        conn.execute("RELEASE SAVEPOINT deletion_notice")
                        queued = True
                    except Exception:  # noqa: BLE001
                        conn.execute("ROLLBACK TO SAVEPOINT deletion_notice")
                        logger.exception("account: deletion notice not queued")
                steps["providers"] = {o: outcomes.count(o) for o in sorted(set(outcomes))}
                steps["db"] = {"rows": sum(v for k, v in counts.items() if not k.startswith("_")),
                               "unregistered": counts["_unregistered"]}
                steps["notice"] = "queued" if queued else "none"
                conn.execute("UPDATE account_deletions SET steps = %s WHERE id = %s",
                             (json.dumps(steps), deletion_id))
                conn.commit()
            if queued:
                try:
                    from .mail.outbox import kick_after_commit
                    kick_after_commit()
                except Exception:  # noqa: BLE001
                    pass
            present = sorted(c for c in COPIES if c in cat.tables)
            steps["copies_present"] = present
            for c in present:
                logger.warning("account: deletion %s: %s may still hold copied rows whose original is "
                               "already gone, which no id can match; the table is %s",
                               deletion_id, c, COPY_DROP_PLAN[c])
            stray = unclassified_live(cat)
            steps["unclassified_tables"] = stray
            if stray:
                effects.alert(f"deletion {deletion_id} (user {uid}): live tables not classified in "
                              f"services/account_data.py, check them for this person's rows: "
                              + ", ".join(stray))
            _forget_auth_caches()
            try:
                from ..auth.config import auth_config
                auth_config.unblock_addresses(context.get("addresses") or ())
            except Exception:  # noqa: BLE001
                pass
            try:
                from . import prs_scoring
                prs_scoring.invalidate_cache(str(uid))
            except Exception:  # noqa: BLE001
                pass
            try:
                from . import correlations as _corr
                _corr.invalidate_cache(uid)
            except Exception:  # noqa: BLE001
                pass
            try:
                from . import genome_brief as _gb
                _gb.invalidate_inputs_hash_cache(uid)
            except Exception:  # noqa: BLE001
                pass
            try:
                from . import fitness_insights_brief as _fb
                _fb.invalidate_inputs_hash_cache(uid)
            except Exception:  # noqa: BLE001
                pass
            try:
                from . import wiki_cache as _wc
                _wc.invalidate_user_wiki_cache(uid)
            except Exception:  # noqa: BLE001
                pass
            try:
                from . import dna_insights_cache as _dic
                _dic.invalidate_dna_insights_cache(uid)
            except Exception:  # noqa: BLE001
                pass

        if "files" not in steps:
            plan = FilePlan(dirs=context.get("dirs") or [], files=context.get("files") or [],
                            wiki_images=[tuple(x) for x in context.get("wiki_images") or []],
                            outside_root=int(context.get("outside_root") or 0))
            steps["files"] = _remove_files(plan)
        prev_r2 = steps.get("r2_objects")
        if not isinstance(prev_r2, dict) or prev_r2.get("remaining"):
            if isinstance(prev_r2, dict) and prev_r2.get("remaining"):
                pending_keys = list(prev_r2["remaining"])
                total_requested = int(prev_r2.get("requested") or len(pending_keys))
                prev_removed = int(prev_r2.get("removed") or 0)
            else:
                pending_keys = list(context.get("r2_keys") or [])
                total_requested = len(pending_keys)
                prev_removed = 0
            if pending_keys:
                removed, failed_keys = effects.delete_r2_objects(pending_keys)
                steps["r2_objects"] = {
                    "requested": total_requested,
                    "removed": prev_removed + removed,
                    "remaining": failed_keys,
                }
            else:
                steps["r2_objects"] = {"requested": total_requested, "removed": prev_removed, "remaining": []}
        prev_r2_up = steps.get("r2_blobs")
        if not isinstance(prev_r2_up, dict) or prev_r2_up.get("remaining"):
            if isinstance(prev_r2_up, dict) and prev_r2_up.get("remaining"):
                pending_up = list(prev_r2_up["remaining"])
                total_up = int(prev_r2_up.get("requested") or len(pending_up))
                prev_up_removed = int(prev_r2_up.get("removed") or 0)
            else:
                pending_up = list(context.get("r2_blob_keys") or [])
                total_up = len(pending_up)
                prev_up_removed = 0
            if pending_up:
                removed_up, failed_up = effects.delete_r2_upload_objects(pending_up)
                steps["r2_blobs"] = {
                    "requested": total_up,
                    "removed": prev_up_removed + removed_up,
                    "remaining": failed_up,
                }
            else:
                steps["r2_blobs"] = {"requested": total_up, "removed": prev_up_removed, "remaining": []}
            # Post-R2 local tabix sweep: if an in-flight request hydrated
            # callable blocks between `_remove_files` and `r2_blobs`, remove
            # the re-hydrated local copy now that R2 objects are gone (HUD-518).
            if not steps["r2_blobs"].get("remaining"):
                try:
                    from . import callable_blocks_store as _cbs
                    _cbs.delete_tabix_blocks(uid, delete_r2=False)
                except Exception:  # noqa: BLE001
                    pass
        if steps.get("tenant") != "removed":
            steps["tenant"] = effects.disconnect_tenant(uid)
        if steps.get("reader_role") not in ("dropped", "absent"):
            steps["reader_role"] = effects.drop_reader_role(uid)
        if steps.get("analytics") not in ("deleted", "not_found"):
            # By analytics id (HUD-125). By address only for rows that
            # existed before HUD-125 (legacy_analytics_addresses), whose
            # email-keyed PostHog person may remain; drop that once the
            # runbook in docs/account-deletion-runbook.md has cleared them.
            keys = list(context.get("analytics_ids") or []) + list(context.get("legacy_addresses") or [])
            outcomes = [effects.delete_analytics_person(a) for a in keys]
            steps["analytics"] = _worst(outcomes) if outcomes else "not_found"
        # The genome views are snapshots of `variants`: until they rebuild they
        # still hold this person's rows. A refresh that failed, or reported
        # nothing, fails the deletion (retried hourly) instead of finishing it
        # with their genome still in the matviews (HUD-438, finding 7).
        views_ok = lambda v: isinstance(v, dict) and bool(v) and all(v.values())
        if not views_ok(steps.get("views")):
            try:
                res = effects.refresh_views() or {}
            except Exception:  # noqa: BLE001
                logger.exception("account: deletion %s: genome view refresh raised", deletion_id)
                res = {}
            steps["views"] = {k: (v is not None) for k, v in res.items()}

        failed = [k for k in ("tenant", "reader_role") if steps.get(k) == "error"] \
            + (["files"] if steps["files"].get("errors") else []) \
            + (["r2_objects"] if (steps.get("r2_objects") or {}).get("remaining") else []) \
            + (["r2_blobs"] if (steps.get("r2_blobs") or {}).get("remaining") else []) \
            + ([] if views_ok(steps.get("views")) else ["views"])
        with get_conn() as conn:
            if failed:
                conn.execute("UPDATE account_deletions SET status = %s, steps = %s, error = %s "
                             "WHERE id = %s",
                             ("failed", json.dumps(steps), "incomplete: " + ", ".join(failed), deletion_id))
            else:
                conn.execute("UPDATE account_deletions SET status = %s, steps = %s, context = NULL, "
                             "completed_at = %s, error = NULL WHERE id = %s",
                             ("done", json.dumps(steps), _now(), deletion_id))
            conn.commit()
        if failed:
            effects.alert(f"deletion {deletion_id} (user {uid}) incomplete: {', '.join(failed)}; "
                          "retried hourly")
        logger.info("account: deletion %s for user %s %s", deletion_id, uid,
                    "incomplete" if failed else "complete")
        return steps
    except Exception as e:
        logger.exception("account: deletion %s failed", deletion_id)
        try:
            with get_conn() as conn:
                conn.rollback()
                conn.execute("UPDATE account_deletions SET status = %s, error = %s, steps = %s "
                             "WHERE id = %s",
                             ("failed", type(e).__name__, json.dumps(steps), deletion_id))
                conn.commit()
        except Exception:  # noqa: BLE001
            logger.exception("account: could not record deletion %s failure", deletion_id)
        try:
            effects.alert(f"deletion {deletion_id} (user {uid}) failed: {type(e).__name__}; retried hourly")
        except Exception:  # noqa: BLE001
            pass
        raise


def _worst(outcomes: list) -> str:
    for o in ("error", "not_configured", "not_found"):
        if o in outcomes:
            return o
    return outcomes[0]


def _json(v):
    if v is None or isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return None


def resume_open_deletions(get_conn, effects: Optional[Effects] = None, startup: bool = True) -> list:
    """Finish deletions that stopped. At startup every open one (a deploy
    killed its thread); hourly after that, the failed ones only — a pending
    or running one may be in a thread right now."""
    statuses = ["pending", "running", "failed"] if startup else ["failed"]
    from . import db_context
    with db_context.cross_user("sweep.account"), get_conn() as conn:
        ids = [r["id"] for r in _rows(conn, "SELECT id FROM account_deletions WHERE status = ANY(%s)",
                                      (statuses,))]
    for i in ids:
        try:
            run_deletion(get_conn, i, effects)
        except Exception:  # noqa: BLE001
            pass
    return ids


def prune_deletion_records(conn, now: Optional[datetime] = None) -> int:
    """Deletion records go 3 years after the deletion finished."""
    cutoff = (now or datetime.now(timezone.utc)) - DELETION_RECORD_RETENTION
    gone = conn.execute("DELETE FROM account_deletions WHERE status = %s AND completed_at < %s "
                        "RETURNING id", ("done", cutoff.isoformat())).fetchall()
    conn.commit()
    return len(gone)


NOTICE_RETENTION = timedelta(days=30)
_NOTICE_FINAL = ("sent", "failed", "suppressed", "unknown")


def prune_deletion_notices(conn, now: Optional[datetime] = None) -> int:
    """The "account deleted" email's outbox row holds the address; section 7
    promises email records go within 30 days. Once a notice has been in a
    final state for 30 days its outcome is written onto the deletion record
    (`steps.notice`: sent, or failed/suppressed/unknown — the proof it went)
    and the outbox row and its delivery events are deleted."""
    cutoff = (now or datetime.now(timezone.utc)) - NOTICE_RETENTION
    done = 0
    for r in _rows(conn, "SELECT id, dedupe_key, status, sent_at, updated_at FROM email_outbox "
                         "WHERE kind = %s AND status = ANY(%s)", ("account_deleted", list(_NOTICE_FINAL))):
        at = _when(r.get("sent_at")) or _when(r.get("updated_at"))
        if at is None or at > cutoff:
            continue
        m = re.match(r"account_deleted:(\d+)$", r["dedupe_key"] or "")
        if m:
            d = _rows(conn, "SELECT steps FROM account_deletions WHERE id = %s", (int(m.group(1)),))
            if d:
                steps = _json(d[0]["steps"]) or {}
                steps["notice"] = r["status"]
                conn.execute("UPDATE account_deletions SET steps = %s WHERE id = %s",
                             (json.dumps(steps), int(m.group(1))))
        conn.execute("DELETE FROM email_events WHERE outbox_id = %s", (r["id"],))
        conn.execute("DELETE FROM email_outbox WHERE id = %s", (r["id"],))
        done += 1
    conn.commit()
    return done


def redo_deletions(get_conn, user_ids: Iterable[int], effects: Optional[Effects] = None) -> dict:
    """After restoring a backup: delete again every account deleted since the
    backup was taken. The ids come from the deletion records of the database
    as it was before the restore (the runbook says how). An id with no
    account in the restored database is already gone."""
    out = {}
    for uid in user_ids:
        with get_conn() as conn:
            if not _rows(conn, "SELECT id FROM users WHERE id = %s", (int(uid),)):
                out[int(uid)] = "absent"
                continue
            did = request_deletion(conn, int(uid))
        try:
            steps = run_deletion(get_conn, did, effects)
            out[int(uid)] = "deleted" if steps.get("db") else "incomplete"
        except Exception:  # noqa: BLE001
            out[int(uid)] = "failed"
    return out


# ─── Export ───────────────────────────────────────────────────────────


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str, sort_keys=True)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, (bytes, memoryview)):
        return bytes(v).hex()
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    return v


def _stream(conn, sql: str, params, batch: int = 5000):
    """(columns, rows) for a query, streamed from a server-side cursor on a
    real connection so a 5M-row table never sits in memory."""
    raw = getattr(conn, "_conn", None)
    if raw is not None:
        import psycopg2.extras
        cur = raw.cursor(name=f"export_{secrets.token_hex(4)}",
                         cursor_factory=psycopg2.extras.RealDictCursor)
        cur.itersize = batch
        cur.execute(sql, params)
        first = cur.fetchmany(batch)
        cols = [d[0] for d in cur.description] if cur.description else []

        def it():
            rows = first
            try:
                while rows:
                    for r in rows:
                        yield r
                    rows = cur.fetchmany(batch)
            finally:
                cur.close()
        return cols, it()
    cur = conn.execute(sql, params)
    cols = [d[0] for d in (cur.description or [])]
    return cols, iter(cur.fetchall())


class _Archive:
    def __init__(self, zf: zipfile.ZipFile):
        self.zf = zf
        self.manifest = {"tables": {}, "files": [], "not_exported": {}, "genome": None}

    def table(self, name: str, cols: list, rows) -> int:
        keep = [c for c in cols if not _SECRET_COLUMN.search(c)]
        n = 0
        with self.zf.open(f"tables/{name}.csv", "w", force_zip64=True) as raw:
            out = io.TextIOWrapper(raw, encoding="utf-8", newline="")
            w = csv.writer(out)
            w.writerow(keep)
            for r in rows:
                r = dict(r)
                w.writerow([_cell(r.get(c)) for c in keep])
                n += 1
            out.flush()
            out.detach()
        prev = self.manifest["tables"].get(name)
        self.manifest["tables"][name] = {"file": f"tables/{name}.csv",
                                         "rows": n + (prev["rows"] if prev else 0), "columns": keep}
        return n

    def file(self, src: Path, arcname: str) -> None:
        self.zf.write(src, arcname)
        self.manifest["files"].append(arcname)

    def stream_file(self, chunks, arcname: str) -> None:
        try:
            with self.zf.open(arcname, "w", force_zip64=True) as dst:
                for chunk in chunks:
                    dst.write(chunk)
        finally:
            if hasattr(chunks, "close"):
                chunks.close()
        self.manifest["files"].append(arcname)


def _export_table(arc: _Archive, conn, name: str, sql: str, params) -> None:
    cols, rows = _stream(conn, sql, params)
    if name in arc.manifest["tables"]:
        name = f"{name}_{len(arc.manifest['tables'])}"
    arc.table(name, cols, rows)


def _vcf(arc: _Archive, conn, uid: int, cat: Catalog) -> None:
    if not cat.has("variants", "user_id", "chrom", "pos", "ref", "alt", "genotype"):
        return
    build = "GRCh38"
    if cat.has("genome_sources", "user_id", "build_out", "is_primary"):
        src = _rows(conn, "SELECT build_out FROM genome_sources WHERE user_id = %s AND is_primary = %s",
                    (uid, True))
        if src and src[0]["build_out"]:
            build = src[0]["build_out"]
    extra = [c for c in ("rsid", "qual", "filter", "depth", "genotype_quality") if cat.has("variants", c)]
    cols, rows = _stream(conn, f"SELECT chrom, pos, ref, alt, genotype, {', '.join(extra) or 'chrom'} "
                               "FROM variants WHERE user_id = %s ORDER BY chrom, pos", (uid,))
    n = 0
    with arc.zf.open("genome/variants.vcf.gz", "w", force_zip64=True) as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb") as gz:
            out = io.TextIOWrapper(gz, encoding="utf-8", newline="\n")
            out.write("##fileformat=VCFv4.2\n")
            out.write(f"##reference={build}\n")
            out.write("##source=Autome export\n")
            out.write('##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n')
            out.write('##FORMAT=<ID=DP,Number=1,Type=Integer,Description="Read depth">\n')
            out.write('##FORMAT=<ID=GQ,Number=1,Type=Integer,Description="Genotype quality">\n')
            out.write("#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n")
            for r in rows:
                r = dict(r)
                dp, gq = r.get("depth"), r.get("genotype_quality")
                out.write("\t".join([
                    str(r["chrom"]), str(r["pos"]), r.get("rsid") or ".", str(r["ref"]),
                    str(r["alt"] or "."), "." if r.get("qual") is None else str(r["qual"]),
                    r.get("filter") or ".", ".", "GT:DP:GQ",
                    f"{r['genotype']}:{'.' if dp is None else dp}:{'.' if gq is None else gq}",
                ]) + "\n")
                n += 1
            out.flush()
            out.detach()
    arc.manifest["genome"] = {"file": "genome/variants.vcf.gz", "build": build, "records": n}


def _address_rows(arc, conn, cat: Catalog, addrs: list, by_address, uid: int) -> None:
    """The rows keyed by this person's address, which hh_app has no read on:
    on their own connection under account.export, when one is given."""
    if by_address is None:
        _address_tables(arc, conn, cat, addrs)
        return
    from . import db_context
    with db_context.cross_user("account.export", subject=uid), by_address() as c:
        _address_tables(arc, c, cat, addrs)


def _address_tables(arc, conn, cat: Catalog, addrs: list) -> None:
    for t in ("waitlist", "access_grants"):
        if cat.has(t, "email"):
            _export_table(arc, conn, t, f"SELECT * FROM {t} WHERE lower(email) = ANY(%s)", (addrs,))
    if cat.has("email_suppressions", "address"):
        _export_table(arc, conn, "email_suppressions",
                      "SELECT * FROM email_suppressions WHERE address = ANY(%s)", (addrs,))
    if cat.has("email_outbox", "to_address"):
        _export_table(arc, conn, "email_outbox",
                      "SELECT * FROM email_outbox WHERE to_address = ANY(%s)", (addrs,))
    if cat.has("email_events", "outbox_id", "type", "received_at"):
        sent = _ids(conn, "SELECT id FROM email_outbox WHERE to_address = ANY(%s)", (addrs,))
        if sent:
            # Reduced to what happened and when: the provider's
            # payload is theirs, not a record of yours.
            _export_table(arc, conn, "email_events",
                          "SELECT type, received_at FROM email_events WHERE outbox_id = ANY(%s)",
                          (sent,))
    if cat.has("email_preferences", "address"):
        _export_table(arc, conn, "email_preferences",
                      "SELECT * FROM email_preferences WHERE address = ANY(%s)", (addrs,))


def _team_rows(arc, conn, cat: Catalog, uid: int, by_address) -> None:
    """Invite codes and the task workspace: tables whose rows name the person
    in another column, which a person's connection doesn't read as a table."""
    if by_address is None:
        _team_tables(arc, conn, cat, uid)
        return
    from . import db_context
    with db_context.cross_user("account.export", subject=uid), by_address() as c:
        _team_tables(arc, c, cat, uid)


def _team_tables(arc, conn, cat: Catalog, uid: int) -> None:
    if cat.has("invite_codes", "inviter_user_id"):
        _export_table(arc, conn, "invite_codes",
                      "SELECT * FROM invite_codes WHERE inviter_user_id = %s", (uid,))
    for t, col in (("tasks", "creator_id"), ("task_projects", "owner_id"),
                   ("task_labels", "owner_id"), ("task_comments", "author_id")):
        if cat.has(t, col):
            _export_table(arc, conn, t, f"SELECT * FROM {t} WHERE {col} = %s", (uid,))
    if cat.has("task_label_links", "label_id") and cat.has("task_labels", "owner_id"):
        labels = _ids(conn, "SELECT id FROM task_labels WHERE owner_id = %s", (uid,))
        if labels:
            _export_table(arc, conn, "task_label_links",
                          "SELECT * FROM task_label_links WHERE label_id = ANY(%s)", (labels,))


def write_export(conn, user_id: int, dest, cat: Optional[Catalog] = None, by_address=None) -> dict:
    """Write everything this person has into the zip at `dest` (a path or a
    binary file object). Returns the manifest."""
    cat = cat or read_catalog(conn)
    person = load_person(conn, user_id)
    if person is None:
        raise LookupError("no such account")
    uid, addrs = person.user_id, person.addresses
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        arc = _Archive(zf)
        # The account row, and the address-keyed and person-column tables.
        _export_table(arc, conn, "users", "SELECT * FROM users WHERE id = %s", (uid,))
        if addrs:
            _address_rows(arc, conn, cat, addrs, by_address, uid)
        _team_rows(arc, conn, cat, uid, by_address)
        # Owned through a parent.
        for child, (parent, key) in sorted(BY_PARENT.items()):
            if child in NOT_EXPORTED or not (cat.has(child, key) and cat.has(parent, "user_id")):
                continue
            ids = _ids(conn, f"SELECT id FROM {parent} WHERE user_id = %s", (uid,))
            if ids:
                _export_table(arc, conn, child, f"SELECT * FROM {child} WHERE {key} = ANY(%s)", (ids,))
        # Every user_id table, classified or not.
        unregistered = unregistered_owned(cat)
        for t in sorted(set(BY_USER_ID) | set(unregistered)):
            if not cat.has(t, "user_id"):
                continue
            if t in NOT_EXPORTED:
                arc.manifest["not_exported"][t] = NOT_EXPORTED[t]
                continue
            from .app_rls import APP_EXEMPT
            if t in APP_EXEMPT and by_address is not None:
                # A migration's undo log holds copies of their rows, and hh_app has no way in.
                from . import db_context
                with db_context.cross_user("account.export", subject=uid), by_address() as c:
                    _export_table(arc, c, t, f"SELECT * FROM {t} WHERE user_id = %s", (uid,))
                continue
            _export_table(arc, conn, t, f"SELECT * FROM {t} WHERE user_id = %s", (uid,))
        _vcf(arc, conn, uid, cat)
        # Wiki pages and the journal as plain text, beside their CSVs.
        if cat.has("wiki_pages", "user_id", "title", "content"):
            used = set()
            for r in _rows(conn, "SELECT id, title, content FROM wiki_pages WHERE user_id = %s", (uid,)):
                slug = re.sub(r"[^A-Za-z0-9._-]+", "-", r["title"] or "").strip("-")[:80] or f"page-{r['id']}"
                if slug.lower() in used:
                    slug = f"{slug}-{r['id']}"
                used.add(slug.lower())
                zf.writestr(f"wiki/{slug}.md", f"# {r['title']}\n\n{r['content'] or ''}\n")
                arc.manifest["files"].append(f"wiki/{slug}.md")
        if cat.has("daily_diary", "user_id", "entry_date", "content"):
            for r in _rows(conn, "SELECT entry_date, content FROM daily_diary WHERE user_id = %s", (uid,)):
                name = f"journal/{_cell(r['entry_date'])[:10]}.md"
                zf.writestr(name, (r["content"] or "") + "\n")
                arc.manifest["files"].append(name)
        # Original files: only what a row of theirs points at (a referenced
        # imaging directory brings its contents), and their wiki images.
        # Never a folder's contents — see the note on FilePlan.
        root = upload_root().resolve()
        used = set()
        from . import blob_store as _blob, r2_storage as _r2
        r2_cfg = _r2.load_uploads_config()

        def _arcname_for_rel(rel_parts: tuple[str, ...], leaf: str) -> str:
            name = "files/" + "/".join(rel_parts[1:] if len(rel_parts) > 1 else rel_parts)
            if name in used:
                name = f"files/{len(used)}-{leaf}"
            used.add(name)
            return name

        def add_local(p: Path):
            rel = p.resolve().relative_to(root).parts
            arc.file(p, _arcname_for_rel(rel, p.name))

        def add_r2_key(key: str) -> bool:
            if r2_cfg is None or not key.startswith("uploads/"):
                return False
            rel_parts = tuple(p for p in key[len("uploads/"):].split("/") if p)
            if not rel_parts:
                return False
            stream = _r2.iter_object(key, cfg=r2_cfg)
            if stream is None:
                return False
            chunks, _size, _ct = stream
            arc.stream_file(chunks, _arcname_for_rel(rel_parts, rel_parts[-1]))
            return True

        files, _outside = _referenced(conn, person, cat)
        for f in files:
            p = Path(f)
            r2_key = _blob.upload_key_for_path(f, root=root)
            r2_keys_added: set[str] = set()
            if r2_cfg is not None and r2_key is not None:
                if add_r2_key(r2_key):
                    continue
                # Directory-style reference (e.g. imaging study folder) in R2
                prefix = r2_key.rstrip("/") + "/"
                objs = _r2.list_objects(prefix, cfg=r2_cfg)
                for obj in sorted(objs, key=lambda o: o["key"]):
                    if add_r2_key(obj["key"]):
                        r2_keys_added.add(obj["key"])
            if p.is_symlink() or not _inside(p, root):
                continue
            if p.is_file():
                add_local(p)
            elif p.is_dir():
                for q in sorted(p.rglob("*")):
                    if q.is_file() and not q.is_symlink() and _inside(q, root):
                        qk = _blob.upload_key_for_path(q, root=root)
                        if qk and qk in r2_keys_added:
                            continue
                        add_local(q)
        if cat.has("wiki_images", "user_id", "filename"):
            wdir = wiki_images_dir()
            for r in _rows(conn, "SELECT filename FROM wiki_images WHERE user_id = %s", (uid,)):
                name = r["filename"] or ""
                wkey = _blob.wiki_image_key(name)
                if not wkey:
                    continue
                if r2_cfg is not None:
                    stream = _r2.iter_object(wkey, cfg=r2_cfg)
                    if stream is not None:
                        chunks, _size, _ct = stream
                        arc.stream_file(chunks, f"files/wiki-images/{name}")
                        continue
                p = wdir / name
                if p.is_file() and not p.is_symlink():
                    arc.file(p, f"files/wiki-images/{name}")
        arc.manifest["not_exported"].update(not_exported_elsewhere())
        arc.manifest["dictionary"] = {t: describe(t) for t in sorted(arc.manifest["tables"])}
        arc.manifest["conventions"] = CONVENTIONS
        arc.manifest["unregistered_tables"] = unregistered
        arc.manifest["format"] = "autome-export/1"
        arc.manifest["created_at"] = _now()
        zf.writestr("manifest.json", json.dumps(arc.manifest, indent=2, sort_keys=True))
        zf.writestr("README.txt", _README)
    return arc.manifest


_README = """Autome export

tables/        one CSV per table, with a header row. Values that are lists or
               objects are JSON. Timestamps are ISO 8601.
genome/        your genome calls as a gzipped VCF (VCFv4.2), when you have them.
wiki/          wiki pages as Markdown.
journal/       journal entries as Markdown, one file per day.
files/         the files you uploaded, as uploaded.
manifest.json  every file in this archive, row counts per table, and the tables
               left out (sign-in credentials) with the reason.
"""


# ─── Export: the job ──────────────────────────────────────────────────


def export_dir(folder: str) -> Path:
    """`folder` is one of Person.folder_names(): the routers' own folder."""
    d = upload_root() / folder / "exports"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def start_export(conn, user_id: int) -> str:
    """Create an export row (or return the one already in progress)."""
    busy = _rows(conn, "SELECT id FROM account_exports WHERE user_id = %s AND status = ANY(%s)",
                 (user_id, ["pending", "running"]))
    if busy:
        return busy[0]["id"]
    export_id = secrets.token_urlsafe(18)
    conn.execute("INSERT INTO account_exports (id, user_id, status) VALUES (%s, %s, %s)",
                 (export_id, user_id, "pending"))
    conn.commit()
    return export_id


def run_export(get_conn, export_id: str, notify: bool = True) -> dict:
    """Build the archive, mark it ready, and queue the "ready" notice."""
    with get_conn() as conn:
        r = _rows(conn, "SELECT id, user_id, status FROM account_exports WHERE id = %s", (export_id,))
        if not r or r[0]["status"] not in ("pending", "running"):
            return {}
        uid = r[0]["user_id"]
        conn.execute("UPDATE account_exports SET status = %s WHERE id = %s", ("running", export_id))
        conn.commit()
    path = None
    try:
        with get_conn() as conn:
            person = load_person(conn, uid)
            if person is None or not account_open(conn, uid):
                raise LookupError("no such account")
            path = export_dir(person.folder_names()[0]) / f"{export_id}.zip"
            part = path.with_name(path.name + ".part")
            # One snapshot for the whole archive, so a sync landing half-way
            # through can't leave a child row without its parent.
            conn.rollback()
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '15min'")
            conn.execute("SET LOCAL idle_in_transaction_session_timeout = '30min'")
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                manifest = write_export(conn, uid, fh, by_address=get_conn)
            conn.rollback()
            # Deleted while this was being built (security review S4)? The
            # row lock orders this against request_deletion's update of it.
            # Widen idle-in-transaction locally so multi-hundred-MB WGS ZIP
            # uploads to R2 inside this locked transaction never hit 25P03.
            conn.execute("SET LOCAL statement_timeout = '5min'")
            conn.execute("SET LOCAL idle_in_transaction_session_timeout = '30min'")
            row = conn.execute("SELECT status FROM account_exports WHERE id = %s FOR UPDATE",
                               (export_id,)).fetchone()
            if not row or row["status"] != "running" or not account_open(conn, uid):
                conn.rollback()
                part.unlink(missing_ok=True)
                logger.info("account: export %s discarded, the account is being deleted", export_id)
                return {}
            size = part.stat().st_size
            from . import blob_store as _blob, r2_storage as _r2
            if _r2.is_uploads_configured():
                _blob.put_upload_file(
                    path, part,
                    content_type="application/zip",
                    remove_src_on_r2=True,
                    root=upload_root(),
                )
            else:
                os.replace(part, path)
                os.chmod(path, 0o600)
            expires = datetime.now(timezone.utc) + EXPORT_TTL
            conn.execute("UPDATE account_exports SET status = %s, path = %s, size_bytes = %s, "
                         "finished_at = %s, expires_at = %s WHERE id = %s",
                         ("ready", str(path), size, _now(), expires.isoformat(), export_id))
            queued = False
            if notify:
                # In the same transaction as "ready" (the outbox rule), but a
                # notice that can't be queued mustn't take the export with it.
                conn.execute("SAVEPOINT export_notice")
                try:
                    from .mail.outbox import enqueue
                    enqueue(conn, "export_ready", person.addresses[0],
                            dedupe_key=f"export_ready:{export_id}", user_id=uid)
                    conn.execute("RELEASE SAVEPOINT export_notice")
                    queued = True
                except Exception:  # noqa: BLE001 — the export is still there to download
                    conn.execute("ROLLBACK TO SAVEPOINT export_notice")
                    logger.exception("account: export-ready notice not queued")
            conn.commit()
            if queued:
                try:
                    from .mail.outbox import kick_after_commit
                    kick_after_commit()
                except Exception:  # noqa: BLE001
                    pass
        logger.info("account: export %s ready for user %s (%d bytes)", export_id, uid, size)
        return manifest
    except Exception as e:
        logger.exception("account: export %s failed", export_id)
        if path is not None:
            try:
                _unlink_archive(path)
            except Exception:  # noqa: BLE001
                logger.warning("account: could not clean up failed export archive")
        with get_conn() as conn:
            conn.rollback()
            conn.execute("UPDATE account_exports SET status = %s, error = %s, finished_at = %s "
                         "WHERE id = %s", ("failed", type(e).__name__, _now(), export_id))
            conn.commit()
        return {}


def export_status(conn, user_id: int, export_id: Optional[str] = None) -> Optional[dict]:
    if export_id:
        rows = _rows(conn, "SELECT id, status, size_bytes, created_at, finished_at, expires_at "
                           "FROM account_exports WHERE id = %s AND user_id = %s", (export_id, user_id))
    else:
        rows = _rows(conn, "SELECT id, status, size_bytes, created_at, finished_at, expires_at "
                           "FROM account_exports WHERE user_id = %s ORDER BY created_at DESC LIMIT 1",
                     (user_id,))
    if not rows:
        return None
    r = rows[0]
    return {"id": r["id"], "status": r["status"], "size_bytes": r["size_bytes"],
            "created_at": _cell(r["created_at"]) or None,
            "finished_at": _cell(r["finished_at"]) or None,
            "expires_at": _cell(r["expires_at"]) or None}


def claim_download(conn, user_id: int, export_id: str) -> Optional[Path]:
    """Mark a ready export as downloaded and return its path, once.

    The status flips in the same statement that checks it, so two requests
    racing for one archive get it once between them."""
    cur = conn.execute("UPDATE account_exports SET status = %s, downloaded_at = %s "
                       "WHERE id = %s AND user_id = %s AND status = %s RETURNING path, expires_at",
                       ("downloaded", _now(), export_id, user_id, "ready"))
    row = cur.fetchone()
    conn.commit()
    if not row or not row["path"]:
        return None
    exp = row["expires_at"]
    if isinstance(exp, str):
        try:
            exp = datetime.fromisoformat(exp)
        except ValueError:
            exp = None
    if exp is not None and exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    p = Path(row["path"])
    root = upload_root()
    from . import blob_store as _blob
    if _blob.upload_key_for_path(p, root=root) is None:
        return None
    if (exp is not None and exp < datetime.now(timezone.utc)) or not _blob.upload_exists(p, root=root):
        _unlink_archive(p)
        return None
    return p


def sweep_exports(conn, startup: bool = False) -> int:
    """Delete archives past their expiry. At startup, also fail the jobs a
    restart interrupted (nothing is running yet) and remove what they left."""
    now = datetime.now(timezone.utc)
    removed = 0
    failed_this_pass: set = set()
    for r in _rows(conn, "SELECT id, path, expires_at, status FROM account_exports "
                         "WHERE status = ANY(%s)", (["ready", "running", "pending"],)):
        exp = r["expires_at"]
        if isinstance(exp, str):
            try:
                exp = datetime.fromisoformat(exp)
            except ValueError:
                exp = None
        if exp is not None and exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        stale = r["status"] in ("running", "pending")
        if stale and not startup:
            continue
        if r["status"] == "ready" and (exp is None or exp > now):
            continue
        cleaned = _unlink_archive(r["path"]) if r["path"] else True
        if cleaned:
            conn.execute("UPDATE account_exports SET status = %s, path = NULL WHERE id = %s",
                         ("failed" if stale else "expired", r["id"]))
            removed += 1
        else:
            # Keep `path` so the next sweep retries R2 deletion rather than orphaning PII.
            failed_this_pass.add(r["id"])
            conn.execute("UPDATE account_exports SET status = %s WHERE id = %s",
                         ("failed" if stale else "expired", r["id"]))
    # A download a restart cut short leaves its archive behind (the stream
    # deletes it only when it finishes). An hour is longer than any download.
    # Also retry expired/failed rows whose R2 delete previously failed (HUD-508).
    hour_ago = now - timedelta(hours=1)
    for r in _rows(conn, "SELECT id, path, status, downloaded_at FROM account_exports "
                         "WHERE status = ANY(%s) AND path IS NOT NULL",
                   (["downloaded", "expired", "failed"],)):
        if r["id"] in failed_this_pass:
            continue
        if r["status"] == "downloaded":
            at = _when(r["downloaded_at"])
            if at is not None and at > hour_ago:
                continue
        if _unlink_archive(r["path"]):
            conn.execute("UPDATE account_exports SET path = NULL WHERE id = %s", (r["id"],))
            removed += 1
    conn.commit()
    return removed


def _when(v) -> Optional[datetime]:
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v)
        except ValueError:
            return None
    if isinstance(v, datetime) and v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return v if isinstance(v, datetime) else None


def in_background(fn, *args, as_user_id: Optional[int] = None) -> threading.Thread:
    """A job started from a request, in a fresh context. A deletion binds its
    own reason; an export runs as the person (`as_user_id`)."""
    from . import db_context
    return db_context.spawn(fn, *args, as_user_id=as_user_id, name=f"account-{fn.__name__}")
