#!/usr/bin/env python3
"""What each reason may touch, written out (HUD-438).

app_rls.OPS_SPEC is the source. This file is a second copy on purpose: a
change to what a reason can read or write has to be made in both, so it shows
in review as a change to a reason, and a dropped or added column can't pass
unnoticed. Update it when a reason's reach is meant to change.

Run: .venv/bin/python backend/services/test_ops_spec_pinned.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.services import app_rls as A  # noqa: E402

PINNED = {'account.delete': {'access_grants': {'delete': True,
                                      'select': ['analytics_id', 'analytics_id_legacy', 'email', 'revoked_at'],
                                      'update': ['revoked_at'],
                                      'where': 'lower(email) = ANY ((SELECT '
                                               'public.hh_ops_subject_addresses())::text[])'},
                    'account_deletions': {'insert': ['context', 'status', 'user_id'],
                                          'select': ['context', 'id', 'status', 'steps', 'user_id'],
                                          'update': ['completed_at',
                                                     'context',
                                                     'error',
                                                     'started_at',
                                                     'status',
                                                     'steps'],
                                          'where': 'user_id = (SELECT '
                                                   "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                   "'')::integer)"},
                    'account_exports': {'delete': True,
                                        'select': ['path', 'status', 'user_id'],
                                        'update': ['error', 'path', 'status'],
                                        'where': 'user_id = (SELECT '
                                                 "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                 "'')::integer)"},
                    'email_events': {'delete': True,
                                     'select': ['id', 'outbox_id', 'recipient'],
                                     'where': 'lower(recipient) = ANY ((SELECT '
                                              'public.hh_ops_subject_addresses())::text[]) OR outbox_id IN (SELECT '
                                              'o.id FROM public.email_outbox o WHERE lower(o.to_address) = ANY '
                                              '((SELECT public.hh_ops_subject_addresses())::text[]) OR o.user_id = '
                                              "(SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                              "'')::integer))"},
                    'email_outbox': {'check_where': "kind = 'account_deleted'::text",
                                     'delete': True,
                                     'insert': ['dedupe_key',
                                                'from_address',
                                                'headers',
                                                'html',
                                                'kind',
                                                'last_error',
                                                'reply_to',
                                                'status',
                                                'subject',
                                                'text',
                                                'to_address',
                                                'user_id'],
                                     'select': ['id', 'to_address', 'user_id'],
                                     'where': 'lower(to_address) = ANY ((SELECT '
                                              'public.hh_ops_subject_addresses())::text[]) OR user_id = (SELECT '
                                              "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                              "'')::integer)"},
                    'email_preferences': {'delete': True,
                                          'select': ['address', 'category', 'id', 'user_id'],
                                          'where': 'lower(address) = ANY ((SELECT '
                                                   'public.hh_ops_subject_addresses())::text[]) OR user_id = (SELECT '
                                                   "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                   "'')::integer)"},
                    'email_suppressions': {'select': ['address', 'expires_at'],
                                           'where': 'lower(address) = ANY ((SELECT '
                                                    'public.hh_ops_subject_addresses())::text[])'},
                    'invite_codes': {'delete': True,
                                     'select': ['inviter_user_id'],
                                     'where': "inviter_user_id = (SELECT "
                                              "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                              "'')::integer)"},
                    'mcp_tokens': {'delete': True,
                                   'select': ['revoked_at', 'user_id'],
                                   'update': ['revoked_at'],
                                   'where': "user_id = (SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', "
                                            "true), '')::integer)"},
                    'oauth_refresh_tokens': {'delete': True,
                                             'select': ['revoked_at', 'user_id'],
                                             'update': ['revoked_at'],
                                             'where': 'user_id = (SELECT '
                                                      "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                      "'')::integer)"},
                    'support_grants': {'delete': True,
                                       'select': ['revoked_at', 'user_id'],
                                       'update': ['revoked_at', 'revoked_reason'],
                                       'where': 'user_id = (SELECT '
                                                "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                "'')::integer)"},
                    'task_comments': {'delete': True,
                                      'select': ['author_id', 'task_id'],
                                      'where': 'task_id IN (SELECT t.id FROM public.tasks t WHERE t.creator_id = '
                                               "(SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                               "'')::integer) OR t.project_id IN (SELECT p.id FROM "
                                               'public.task_projects p WHERE p.owner_id = (SELECT '
                                               "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                               "'')::integer))) OR author_id = (SELECT "
                                               "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                               "'')::integer)"},
                    'task_label_links': {'delete': True,
                                         'select': ['label_id', 'task_id'],
                                         'where': 'task_id IN (SELECT t.id FROM public.tasks t WHERE t.creator_id = '
                                                  "(SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', "
                                                  "true), '')::integer) OR t.project_id IN (SELECT p.id FROM "
                                                  'public.task_projects p WHERE p.owner_id = (SELECT '
                                                  "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                  "'')::integer))) OR label_id IN (SELECT l.id FROM "
                                                  'public.task_labels l WHERE l.owner_id = (SELECT '
                                                  "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                  "'')::integer))"},
                    'task_labels': {'delete': True,
                                    'select': ['id', 'owner_id'],
                                    'where': "owner_id = (SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', "
                                             "true), '')::integer)"},
                    'task_project_members': {'delete': True,
                                             'select': ['project_id'],
                                             'where': 'project_id IN (SELECT p.id FROM public.task_projects p WHERE '
                                                      'p.owner_id = (SELECT '
                                                      "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                      "'')::integer)) OR user_id = (SELECT "
                                                      "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                      "'')::integer)"},
                    'task_projects': {'delete': True,
                                      'select': ['id', 'owner_id'],
                                      'where': 'owner_id = (SELECT '
                                               "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                               "'')::integer)"},
                    'tasks': {'delete': True,
                              'select': ['creator_id', 'id', 'project_id'],
                              'where': "creator_id = (SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', "
                                       "true), '')::integer) OR project_id IN (SELECT p.id FROM public.task_projects "
                                       'p WHERE p.owner_id = (SELECT '
                                       "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), '')::integer))"},
                    'user_identities': {'delete': True,
                                        'select': ['email', 'user_id'],
                                        'where': 'user_id = (SELECT '
                                                 "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                 "'')::integer)"},
                    'users': {'delete': True,
                              'select': ['analytics_id', 'analytics_id_legacy', 'email', 'id', 'kind'],
                              'where': "id = (SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                       "'')::integer)"},
                    'waitlist': {'delete': True,
                                 'select': ['analytics_id', 'analytics_id_legacy', 'email'],
                                 'where': 'lower(email) = ANY ((SELECT public.hh_ops_subject_addresses())::text[])'}},
 'account.export': {'access_grants': {'select_all': True,
                                      'where': 'lower(email) = ANY ((SELECT '
                                               'public.hh_ops_subject_addresses())::text[])'},
                    'account_deletions': {'select': ['context', 'user_id'],
                                          'where': 'user_id = (SELECT '
                                                   "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                   "'')::integer)"},
                    'email_events': {'select_all': True,
                                     'where': 'lower(recipient) = ANY ((SELECT '
                                              'public.hh_ops_subject_addresses())::text[]) OR outbox_id IN (SELECT '
                                              'o.id FROM public.email_outbox o WHERE lower(o.to_address) = ANY '
                                              '((SELECT public.hh_ops_subject_addresses())::text[]) OR o.user_id = '
                                              "(SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                              "'')::integer))"},
                    'email_outbox': {'select_all': True,
                                     'where': 'lower(to_address) = ANY ((SELECT '
                                              'public.hh_ops_subject_addresses())::text[]) OR user_id = (SELECT '
                                              "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                              "'')::integer)"},
                    'email_preferences': {'select_all': True,
                                          'where': 'lower(address) = ANY ((SELECT '
                                                   'public.hh_ops_subject_addresses())::text[]) OR user_id = (SELECT '
                                                   "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                   "'')::integer)"},
                    'email_suppressions': {'select_all': True,
                                           'where': 'lower(address) = ANY ((SELECT '
                                                    'public.hh_ops_subject_addresses())::text[])'},
                    'invite_codes': {'select_all': True,
                                     'where': 'inviter_user_id = (SELECT '
                                              "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                              "'')::integer)"},
                    'task_comments': {'select_all': True,
                                      'where': 'task_id IN (SELECT t.id FROM public.tasks t WHERE t.creator_id = '
                                               "(SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                               "'')::integer) OR t.project_id IN (SELECT p.id FROM "
                                               'public.task_projects p WHERE p.owner_id = (SELECT '
                                               "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                               "'')::integer))) OR author_id = (SELECT "
                                               "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                               "'')::integer)"},
                    'task_label_links': {'select_all': True,
                                         'where': 'task_id IN (SELECT t.id FROM public.tasks t WHERE t.creator_id = '
                                                  "(SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', "
                                                  "true), '')::integer) OR t.project_id IN (SELECT p.id FROM "
                                                  'public.task_projects p WHERE p.owner_id = (SELECT '
                                                  "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                  "'')::integer))) OR label_id IN (SELECT l.id FROM "
                                                  'public.task_labels l WHERE l.owner_id = (SELECT '
                                                  "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                  "'')::integer))"},
                    'task_labels': {'select_all': True,
                                    'where': "owner_id = (SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', "
                                             "true), '')::integer)"},
                    'task_projects': {'select_all': True,
                                      'where': 'owner_id = (SELECT '
                                               "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                               "'')::integer)"},
                    'tasks': {'select_all': True,
                              'where': "creator_id = (SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', "
                                       "true), '')::integer) OR project_id IN (SELECT p.id FROM public.task_projects "
                                       'p WHERE p.owner_id = (SELECT '
                                       "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), '')::integer))"},
                    'user_identities': {'select': ['email', 'user_id'],
                                        'where': 'user_id = (SELECT '
                                                 "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                 "'')::integer)"},
                    'users': {'select': ['email', 'id'],
                              'where': "id = (SELECT NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                       "'')::integer)"},
                    'waitlist': {'select_all': True,
                                 'where': 'lower(email) = ANY ((SELECT public.hh_ops_subject_addresses())::text[])'}},
 'account.file_guard': {'user_identities': {'select': ['email', 'user_id']},
                        'users': {'select': ['email', 'id', 'kind']},
                        'wiki_images': {'select': ['filename', 'user_id']}},
 'analytics.resolve': {'access_grants': {'select': ['analytics_id', 'email', 'id', 'revoked_at']},
                       'user_identities': {'select': ['email', 'user_id']},
                       'users': {'select': ['analytics_id', 'email', 'id', 'kind']},
                       'waitlist': {'select': ['analytics_id', 'email', 'id']}},
 'auth.allowlist': {'access_grants': {'select': ['email', 'revoked_at']}},
 'auth.purge': {'oauth_authorization_codes': {'delete': True,
                                              'select': ['expires_at'],
                                              'where': 'expires_at::timestamptz < pg_catalog.now()'},
                'oauth_refresh_tokens': {'delete': True,
                                         'select': ['expires_at', 'revoked_at'],
                                         'where': 'expires_at::timestamptz < pg_catalog.now() OR '
                                                  "revoked_at::timestamptz < pg_catalog.now() - interval '30 days'"},
                'oauth_states': {'delete': True, 'select': ['expires_at'], 'where': 'expires_at < pg_catalog.now()'},
                'revoked_sessions': {'delete': True,
                                     'select': ['expires_at'],
                                     'where': 'expires_at < pg_catalog.now()'}},
 'auth.revoked_sessions': {'revoked_sessions': {'select': ['expires_at', 'jti']}},
 'costs.snapshot': {'usage_storage_snapshots': {'insert': ['db_bytes_genome',
                                                           'db_bytes_other',
                                                           'db_rows',
                                                           'file_bytes_genome',
                                                           'file_bytes_other',
                                                           'measured_on',
                                                           'user_id'],
                                                'select': ['measured_on', 'user_id'],
                                                'update': ['db_bytes_genome',
                                                           'db_bytes_other',
                                                           'db_rows',
                                                           'file_bytes_genome',
                                                           'file_bytes_other',
                                                           'measured_at']},
                    'user_identities': {'select': ['email', 'user_id']},
                    'users': {'select': ['email', 'id', 'kind']}},
 'cron.find_person': {'users': {'select': ['email', 'id']}},
 'invite.redeemed_names': {'invite_codes': {'select': ['inviter_user_id', 'redeemed_email'],
                                            'where': 'inviter_user_id = (SELECT '
                                                     "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                     "'')::integer)"},
                           'users': {'select': ['email', 'name'],
                                     'where': 'lower(email) IN (SELECT lower(i.redeemed_email) FROM '
                                              'public.invite_codes i WHERE i.inviter_user_id = (SELECT '
                                              "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                              "'')::integer) AND i.redeemed_email IS NOT NULL)"}},
 'mail.dispatch': {'email_outbox': {'select_all': True,
                                    'update': ['attempts',
                                               'html',
                                               'last_error',
                                               'next_attempt_at',
                                               'provider',
                                               'provider_message_id',
                                               'send_started_at',
                                               'sent_at',
                                               'status',
                                               'text',
                                               'updated_at']},
                   'email_preferences': {'select': ['address', 'category']},
                   'email_suppressions': {'insert': ['address', 'expires_at', 'reason', 'source'],
                                          'select': ['address', 'expires_at', 'reason', 'source'],
                                          'update': ['expires_at', 'reason', 'source']},
                   'support_email_consents': {'select': ['consent_version', 'user_id', 'withdrawn_at']},
                   'user_preferences': {'select': ['key', 'user_id', 'value'],
                                        'where': "key = 'digest.enabled'::text"},
                   'users': {'select': ['email', 'id', 'kind']}},
 'mail.events': {'email_events': {'insert': ['outbox_id', 'payload', 'provider_event_id', 'recipient', 'type'],
                                  'select': ['id', 'provider_event_id']},
                 'email_outbox': {'select': ['id', 'provider_message_id', 'status'],
                                  'update': ['last_error', 'sent_at', 'status', 'updated_at']},
                 'email_suppressions': {'insert': ['address', 'expires_at', 'reason', 'source'],
                                        'select': ['address', 'expires_at', 'reason', 'source'],
                                        'update': ['expires_at', 'reason', 'source']}},
 'mail.retention': {'email_events': {'select': ['id', 'outbox_id', 'payload', 'received_at', 'recipient', 'type'],
                                     'update': ['payload', 'recipient']},
                    'email_outbox': {'delete': True,
                                     'select': ['created_at',
                                                'headers',
                                                'html',
                                                'id',
                                                'sent_at',
                                                'status',
                                                'text',
                                                'updated_at'],
                                     'update': ['headers', 'html', 'text']},
                    'email_suppressions': {'delete': True, 'select': ['address', 'expires_at', 'id']}},
 'oauth.approve_client': {'oauth_clients': {'check_where': 'user_id = (SELECT '
                                                           "NULLIF(pg_catalog.current_setting('hh.ops_subject', "
                                                           "true), '')::integer)",
                                            'select': ['approved_at', 'client_id', 'user_id'],
                                            'update': ['approved_at', 'user_id'],
                                            'update_where': 'user_id IS NULL'}},
 'op.biomarkers': {'biomarker_review_queue': {'select': ['raw_name',
                                                         'seen_count',
                                                         'status',
                                                         'suggested_canonical_id'],
                                              'update': ['status', 'suggested_canonical_id']}},
 'op.costs': {'genome_sources': {'select': ['imported_at', 'kind', 'user_id']},
              'usage_events': {'select': ['category', 'meta', 'occurred_at', 'units', 'user_id']},
              'usage_storage_snapshots': {'select_all': True},
              'users': {'select': ['email', 'id', 'kind']},
              'weekly_activity': {'select': ['first_at', 'user_id']}},
 'op.invites': {'invite_codes': {'check_where': 'inviter_user_id IS NULL',
                                 'insert': ['code', 'expires_at', 'inviter_user_id', 'label', 'minted_by', 'reason'],
                                 'select_all': True,
                                 'update': ['revoked_at']},
                'users': {'select': ['email', 'id']}},
 'op.oura_webhooks': {'oura_webhook_subscriptions': {'delete': True,
                                                     'insert': ['callback_url',
                                                                'created_at',
                                                                'data_type',
                                                                'event_type',
                                                                'expiration_time',
                                                                'id',
                                                                'user_id'],
                                                     'select': ['callback_url',
                                                                'created_at',
                                                                'data_type',
                                                                'event_type',
                                                                'expiration_time',
                                                                'id']}},
 'op.support': {'email_outbox': {'insert': ['dedupe_key',
                                            'from_address',
                                            'headers',
                                            'html',
                                            'kind',
                                            'last_error',
                                            'reply_to',
                                            'status',
                                            'subject',
                                            'text',
                                            'to_address',
                                            'user_id'],
                                 'select': ['dedupe_key', 'id'],
                                 'where': "kind = ANY (ARRAY['support_reply'::text, 'support_reply_thread'::text])"},
                'email_suppressions': {'select': ['address', 'expires_at']},
                'support_access_log': {'select_all': True},
                'support_attachments': {'select_all': True},
                'support_grants': {'select_all': True, 'update': ['revoked_at', 'revoked_reason']},
                'support_messages': {'insert': ['author', 'author_operator_id', 'body', 'request_id', 'user_id'],
                                     'select_all': True},
                'support_requests': {'select_all': True, 'update': ['kind', 'resolved_at', 'status', 'updated_at']},
                'users': {'select': ['email', 'id']}},
 'op.support_granted': {'support_access_log': {'insert': ['author_operator_id',
                                                          'grant_id',
                                                          'outcome',
                                                          'record_id',
                                                          'request_id',
                                                          'row_count',
                                                          'table_name',
                                                          'user_id'],
                                               'select_all': True,
                                               'where': 'user_id = (SELECT '
                                                        "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                        "'')::integer)"},
                        'support_grants': {'check_where': 'false',
                                           'for_share': True,
                                           'select_all': True,
                                           'where': 'user_id = (SELECT '
                                                    "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                    "'')::integer)"},
                        'support_requests': {'select_all': True,
                                             'where': 'user_id = (SELECT '
                                                      "NULLIF(pg_catalog.current_setting('hh.ops_subject', true), "
                                                      "'')::integer)"}},
 'op.waitlist': {'access_grants': {'insert': ['analytics_id', 'email', 'granted_by', 'source'],
                                   'select_all': True,
                                   'update': ['revoked_at']},
                 'email_outbox': {'insert': ['dedupe_key',
                                             'from_address',
                                             'headers',
                                             'html',
                                             'kind',
                                             'last_error',
                                             'reply_to',
                                             'status',
                                             'subject',
                                             'text',
                                             'to_address',
                                             'user_id'],
                                  'select': ['dedupe_key', 'id'],
                                  'where': 'user_id IS NULL'},
                 'email_suppressions': {'select': ['address', 'expires_at']},
                 'user_identities': {'select': ['email', 'user_id']},
                 'users': {'select': ['analytics_id', 'email', 'id']},
                 'waitlist': {'select_all': True,
                              'update': ['approved_at',
                                         'approved_by',
                                         'declined_at',
                                         'declined_by',
                                         'revoked_at',
                                         'revoked_by',
                                         'status',
                                         'updated_at']}},
 'sweep.account': {'account_deletions': {'delete': True,
                                         'select': ['completed_at', 'id', 'status', 'steps'],
                                         'update': ['steps']},
                   'account_exports': {'select': ['downloaded_at', 'expires_at', 'id', 'path', 'status'],
                                       'update': ['path', 'status']},
                   'email_events': {'delete': True, 'select': ['outbox_id']},
                   'email_outbox': {'delete': True,
                                    'select': ['dedupe_key', 'id', 'kind', 'sent_at', 'status', 'updated_at'],
                                    'where': "kind = 'account_deleted'::text"},
                   'glp1_context': {'delete': True,
                                    'select': ['event_date', 'kind'],
                                    'where': "kind = 'procedure'::text"}},
 'sweep.cost_retention': {'usage_events': {'delete': True, 'select': ['occurred_at', 'user_id']},
                          'usage_storage_snapshots': {'delete': True, 'select': ['measured_on', 'user_id']},
                          'users': {'select': ['id']}},
 'sweep.digest': {'user_preferences': {'select': ['key', 'user_id', 'value'],
                                       'where': "key = 'digest.enabled'::text"},
                  'users': {'select': ['email', 'id', 'kind']}},
 'sweep.genome_connect': {'genome_connections': {'select': ['environment',
                                                            'id',
                                                            'imported_at',
                                                            'stage',
                                                            'status',
                                                            'user_id']}},
 'sweep.gratitude': {'user_preferences': {'select': ['key', 'user_id', 'value'],
                                          'where': "key = ANY (ARRAY['gratitude.enabled'::text, "
                                                   "'gratitude.time'::text])"},
                     'users': {'select': ['id', 'kind']}},
 'sweep.heal_runs': {'dna_insights_runs': {'select': ['heartbeat_at',
                                                      'started_at',
                                                      'status',
                                                      'updated_at',
                                                      'user_id'],
                                           'update': ['cancel_requested', 'error_message', 'status', 'updated_at']},
                     'life_insights_runs': {'select': ['status', 'updated_at', 'user_id'],
                                            'update': ['error_message', 'status', 'updated_at']}},
 'sweep.import_worker': {'import_jobs': {'select': ['created_at',
                                                    'current_stage',
                                                    'domain',
                                                    'file_path',
                                                    'heartbeat_at',
                                                    'id',
                                                    'job_type',
                                                    'retain_until',
                                                    'secondary_file_path',
                                                    'stages_json',
                                                    'started_at',
                                                    'status',
                                                    'user_id'],
                                         'update': ['completed_at',
                                                    'error_code',
                                                    'file_path',
                                                    'heartbeat_at',
                                                    'retain_until',
                                                    'secondary_file_path',
                                                    'stages_json',
                                                    'started_at',
                                                    'status',
                                                    'status_line',
                                                    'updated_at']}},
 'sweep.location': {'location_fixes': {'select': ['user_id']}},
 'sweep.nutrition': {'nutrition_imports': {'select': ['job_id', 'status', 'updated_at', 'user_id'],
                                           'update': ['error_code', 'error_message', 'status', 'updated_at']}},
 'sweep.oura': {'oauth_tokens': {'select': ['service', 'user_id'], 'where': "service = 'oura'::text"}},
 'sweep.peloton': {'oauth_tokens': {'select': ['service', 'user_id'], 'where': "service = 'peloton'::text"}},
 'sweep.support_prune': {'support_access_log': {'delete': True, 'select_all': True},
                         'support_attachments': {'delete': True, 'select_all': True},
                         'support_drafts': {'delete': True, 'select_all': True, 'update': ['sent_request_id']},
                         'support_grants': {'delete': True,
                                            'select_all': True,
                                            'update': ['revoked_at', 'revoked_reason']},
                         'support_messages': {'delete': True, 'select_all': True},
                         'support_requests': {'delete': True,
                                              'select_all': True,
                                              'update': ['resolved_at', 'status', 'updated_at']}},
 'sweep.uploads': {'upload_jobs': {'select': ['created_at',
                                              'file_path',
                                              'id',
                                              'job_type',
                                              'started_at',
                                              'status',
                                              'user_id'],
                                   'update': ['completed_at',
                                              'error_code',
                                              'error_message',
                                              'status',
                                              'status_line']}},
 'sweep.weather': {'weather_daily': {'select': ['user_id']}},
 'upload.biomarker_names': {'biomarker_review_queue': {'insert': ['raw_name', 'seen_count', 'status'],
                                                       'select': ['raw_name', 'seen_count'],
                                                       'update': ['seen_count']}},
 'webhook.genome_connect': {'genome_connection_events': {'insert': ['event_id',
                                                                    'genome_connection_id',
                                                                    'payload',
                                                                    'type',
                                                                    'user_id'],
                                                         'select': ['event_id']},
                            'genome_connections': {'select': ['client_user_reference',
                                                              'environment',
                                                              'genome_connection_id',
                                                              'id',
                                                              'user_id']}}}

PINNED_SHARED_WRITES = {'biomarker_aliases': {'INSERT': ['canonical_id', 'match_type', 'raw_name'],
                       'UPDATE': ['canonical_id', 'match_type', 'notes']},
 'biomarker_registry': {'INSERT': ['canonical_id', 'canonical_unit', 'category', 'display_name', 'loinc_code'],
                        'UPDATE': ['canonical_unit', 'category', 'display_name', 'loinc_code']},
 'biomarker_supplement_mappings': {'INSERT': ['biomarker_name',
                                              'category',
                                              'evidence_level',
                                              'flag_direction',
                                              'ingredient_key',
                                              'ingredient_name',
                                              'reasoning',
                                              'suggested_dose',
                                              'suggested_form']}}

FAILS: list[str] = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def _shape(sp) -> dict:
    d: dict = {}
    for f in ("select", "insert", "update"):
        if getattr(sp, f):
            d[f] = sorted(getattr(sp, f))
    for f in ("delete", "all_dml", "select_all", "for_share"):
        if getattr(sp, f):
            d[f] = True
    for f in ("where", "update_where", "check_where"):
        if getattr(sp, f):
            d[f] = getattr(sp, f)
    return d


def _run() -> int:
    live: dict = {}
    for table, specs in A.OPS_SPEC.items():
        for sp in specs:
            check(f"{table}: one spec per reason", table not in live.get(sp.reason, {}), sp.reason)
            live.setdefault(sp.reason, {})[table] = _shape(sp)
    check("the same reasons are pinned", set(live) == set(PINNED), sorted(set(live) ^ set(PINNED)))
    for reason in sorted(set(live) & set(PINNED)):
        check(f"{reason}: the same tables", set(live[reason]) == set(PINNED[reason]),
              sorted(set(live[reason]) ^ set(PINNED[reason])))
        for table in sorted(set(live[reason]) & set(PINNED[reason])):
            check(f"{reason} on {table}: columns, commands and rows as pinned",
                  live[reason][table] == PINNED[reason][table], (live[reason][table], PINNED[reason][table]))
    shared = {t: {k: sorted(v) for k, v in privs.items()} for t, privs in A.OPS_SHARED_WRITES.items()}
    check("OPS_SHARED_WRITES as pinned", shared == PINNED_SHARED_WRITES, shared)
    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(_run())
