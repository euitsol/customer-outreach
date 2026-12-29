# Database design

Postgres 16 in production (SQLite only for the test suite). SQLAlchemy models live in
[`app/models.py`](../app/models.py); versioned migrations in [`app/migrations/`](../app/migrations/).

## Shape

```mermaid
erDiagram
    users ||--o{ people : owns
    users ||--o{ deals : owns
    users ||--o{ tasks : "assigned"
    companies ||--o{ people : employs
    companies }o--o{ tags : "company_tags"
    people }o--o{ tags : "person_tags"
    people ||--o{ contact_points : "reached at"
    people ||--o{ consents : "per channel"
    people ||--o{ enrollments : "in campaigns"
    people ||--o{ conversations : "talks in"
    people |o--o{ calls : "phoned"
    people }o--o{ deals : "deal_people (role)"
    pipelines ||--o{ pipeline_stages : has
    pipeline_stages ||--o{ deals : "current stage"
    companies ||--o{ deals : "account"
    people ||--o{ activities : timeline
    deals ||--o{ activities : timeline
    people ||--o{ tasks : "follow-ups"
    campaigns ||--o{ campaign_steps : sequence
    campaigns ||--o{ enrollments : members
    enrollments ||--o{ messages : "one per step"
    campaign_steps ||--o{ messages : template
    enrollments ||--o{ events : engagement
    enrollments ||--o{ click_links : tracking
    channel_accounts ||--o{ conversations : "sent via"
    conversations ||--o{ conversation_messages : thread
    messages |o--o{ conversation_messages : "campaign email shown in inbox"
```

### CRM core

| Table | Purpose | Notes |
|---|---|---|
| `people` | A real person (CRM contact) | `email` (unique, lower-case) and `phone` (E.164) mirror the primary contact points for fast lookup and sorting. `lifecycle_stage`, `lead_status`, `owner_id`, `do_not_contact`. Flexible data in `attributes` (JSONB). |
| `companies` | Accounts | `domain` unique (NULL allowed) - the key used to match imports, websites and email domains. |
| `contact_points` | Every email address / phone / WhatsApp number / profile of a person | Unique `(kind, value)`: an inbound email or WhatsApp message maps to exactly one person. `status` tracks bounced / invalid identities. |
| `consents` | Opt-in / opt-out per person per channel | Unique `(person_id, channel)`. Email opt-out stops all campaigns; WhatsApp needs its own opt-in. |
| `tags`, `person_tags`, `company_tags` | Labels | Explicit many-to-many tables (can carry `created_at`), shared tag vocabulary. |
| `custom_fields` | Definitions of extra fields for people / companies / deals | Values are stored typed in the record's `attributes` JSONB under the field key; GIN indexes make them filterable. Hybrid model = no ALTER TABLE per customer field, still validated and documented. |
| `pipelines`, `pipeline_stages` | Sales processes | Stage `kind` = open / won / lost; `probability` drives the weighted forecast. |
| `deals`, `deal_people` | Opportunities | `amount NUMERIC(14,2)` + `currency`; `deal_people` is M2M with a `role` (decision maker, champion...). |
| `activities` | Timeline entries: notes, calls, meetings, logged messages | Can point to a person, company and/or deal; index `(person_id, occurred_at)`. |
| `tasks` | Follow-ups | Partial index on open tasks by due date. |

### Engagement (omnichannel)

| Table | Purpose |
|---|---|
| `mailboxes` | Sending mailboxes (SMTP, optional IMAP, daily limit, status, reply-checker position). The row with `from_env` mirrors the `.env` account and takes its credentials from `.env`; other rows store their own passwords (never returned by the API or shown in the panel). `messages.mailbox_id` records which mailbox sent an email; `campaigns.mailbox_ids` lists the mailboxes a campaign rotates through. Warm-up columns (v0005): `warmup_enabled`, `warmup_start_date`, `warmup_start_limit`, `warmup_increase`, `warmup_target` (volume ramp), `warmup_seed` (send warm-up emails), `warmup_planned_on` (local day already planned), `warmup_note` (last automatic slow-down). |
| `warmup_seeds` | The team's own addresses that receive warm-up emails (unique lower-case `email`, `name`, `is_active`). |
| `warmup_texts` | The warm-up message library: `kind` new / reply, `subject` (new only), `body` with `{{first_name}}`-style fields, `times_used`, `last_used_at`. |
| `warmup_emails` | Warm-up emails both ways: planned / sent / failed / skipped (ours, `direction` out, `kind` new or reply) and received (a seed's answer, `direction` in). `seed_email` is the first recipient, `recipients` all of them (comma separated) and `recipient_count` how many people got it (warm-up emails don't count toward the mailbox's daily limit); `text_id` the library message used (SET NULL on delete); `message_id`, `in_reply_to`, `thread_id` thread them. Never linked to people, conversations or campaigns. 64-bit id. |
| `channel_accounts` | The SMTP mailbox, WhatsApp Business numbers, ... (secrets stay in env; this is identity + config + health). |
| `conversations` | One thread per person per channel (the shared inbox): status, assignee, unread count, `last_inbound_at` (WhatsApp 24-hour window). |
| `conversation_messages` | Every message in/out. Unique `(channel, external_id)` makes webhook retries and IMAP re-reads idempotent. Campaign emails are not copied: the row links to `messages` via `sequence_message_id`. 64-bit id. |
| `calls` | One row per phone call, placed from the Calls page (`direction` out) or received on the Twilio number (`direction` in; then `from_number` is the caller and `external_id` the caller's CallSid) (v0006): `to_number` / `from_number` (E.164), `person_id` (SET NULL; empty for a number not in the CRM), `user_id`, `status` initiated / ringing / in-progress / completed / busy / no-answer / failed / canceled, `external_id` (Twilio CallSid of the browser leg, unique), `duration_seconds`, `note`, `error`, `started_at` / `answered_at` / `ended_at`. Written before the browser dials, so Twilio is only told to ring approved numbers. |
| `call_scripts` | What the AI agent talks about (v0010): `name` (unique), `caller_company`, `goal`, `opening`, `talking_points`, `questions`, `objections`, `never_say`, `voice`, `language`, `max_minutes`, `email_after` (v0012: promise and send an email about the call), `prompts` (v0014: the AI instructions this script words differently, `{key: text}`, keys in `crm/call_prompts.py`). |
| `planned_calls` | Calls the AI agent makes later (v0012): `script_id` / `person_id` (CASCADE) or `own_phone` with `company_id`, `call_at`, `status` waiting (for the person's yes) / planned / calling / called / skipped / failed / cancelled, `note` (what it waits for or why not), `agent_call_id`, `created_by`, `attempt` and `followed_up` (v0013: tried again after an answering machine or no answer). |
| `agent_calls` | Test conversations with the AI agent (v0010): `script_id` / `company_id` / `user_id` (SET NULL), `status` waiting / live / completed / failed, `ticket_hash` (SHA-256 of the one-time ticket), `brief` (exactly what the agent was told), `transcript`, `actions` (what it would have done), `outcome`, `summary`, `reply_ms` (median wait for an answer), `error`. v0011: `call_id` (the phone call, SET NULL; empty for a browser test) and `turn` dialling / person / agent / over for calls on which Claude talks. No sound is stored. |
| `scheduled_emails` | One-to-one emails with a send time (v0009): `person_id` (CASCADE), `mailbox_id` (SET NULL; empty = the thread's mailbox), `subject` (empty = answer the thread), `body`, `send_at`, `only_if_no_reply`, `status` draft (written after an AI call, waits for approval) / scheduled / sending / sent / skipped / failed / cancelled, `attempts`, `error`, `conversation_message_id` (the message it became), `created_by`. The worker marks a row `sending` and commits before it sends, so an email never goes out twice. |
| `media_files` | Files attached to outgoing WhatsApp messages (v0007): `token` (unique; the public `/t/m/<token>/<name>` address Twilio downloads from), `filename`, `content_type`, `size`, `data` (the bytes, loaded only when served), `conversation_message_id` (CASCADE). Received media is not copied: the message's `meta.media` keeps Twilio's address and the panel fetches it on demand. |
| `webhook_events` | Raw provider callbacks with unique `(provider, external_id)` - deduplication, replay and debugging. |

### Outreach

| Table | Purpose |
|---|---|
| `campaigns`, `campaign_steps` | Sequences. `campaigns.channel` is `email` or `whatsapp`; a WhatsApp stage holds the Twilio Content SID in `wa_template` and its placeholder values in `body`. For WhatsApp campaigns `enrollments.email` holds the destination number (E.164). |
| `enrollments` | A person in a campaign (was `contacts`). Campaign state only: stage, next due time, flags; the send-to `email`; campaign-specific merge `variables` (JSONB). Unique `(campaign_id, person_id)`. |
| `messages` | One per enrollment per step: per-person overrides, delivery state, sent snapshot, tracking tokens. Unique `(enrollment_id, step_id)`. |
| `events`, `click_links` | Engagement log and tracked links (64-bit ids). |
| `suppressions`, `templates`, `settings` | Do-not-contact list (email / domain / phone), reusable texts (email or WhatsApp template refs), runtime settings. |

### Platform

`users` (roles owner / admin / member, hashed passwords), `api_keys` (SHA-256 of the key only, scopes
read / write / send, expiry, revocation), `audit_log` (actor type user / api / mcp / system, action,
entity, JSON diff of changed fields), `schema_migrations`.

## Conventions

* Naive UTC timestamps everywhere; the UI converts to the configured timezone.
* Explicit foreign keys with `ON DELETE` rules: child rows of a campaign / enrollment cascade,
  references to owners and companies are `SET NULL`, deals block deletion of a stage in use.
* Deterministic constraint names (`fk_<table>_<column>_<ref>`, `uq_...`, `ix_...`) so migrations can
  find them.
* JSON only where the shape genuinely varies per customer (custom field values, campaign merge
  variables, provider payloads, audit diffs); everything that is queried, joined or constrained is a
  real column.
* Identities are normalised before storage (lower-case email, E.164 phone, bare domain) so uniqueness
  constraints do the de-duplication.

## Scalability notes

* Hot paths are indexed for their exact predicates: the worker's "what is due" query uses the partial
  index `ix_enrollments_sendable_due`; queued sends use `ix_messages_queued_only`; reply matching uses
  `ix_messages_message_id`.
* Search uses `pg_trgm` GIN indexes on people (name / email / phone) and companies (name / domain) so
  `ILIKE '%term%'` stays fast past millions of rows.
* `attributes` / `variables` have `jsonb_path_ops` GIN indexes for containment filters.
* Append-only tables (`events`, `click_links`, `conversation_messages`, `audit_log`, `webhook_events`)
  use BIGINT keys; they are the candidates for time-based partitioning or archiving when they grow.
* List pages load related rows with `selectinload` (no N+1) and paginate in SQL.
* Next steps when needed: partition `events` / `audit_log` by month, move the worker to
  `SELECT ... FOR UPDATE SKIP LOCKED` for multiple senders, add a `workspace_id` to every table for
  multi-tenancy.

## Migrations

`init_db()` (called by every process at start-up, serialised with a Postgres advisory lock) runs
[`app.migrations.migrate`](../app/migrations/__init__.py):

* empty database: `create_all` from the models, every migration stamped as applied;
* database from before versioning: every migration from the baseline;
* otherwise: only the missing ones, each in its own transaction.

Then it creates the idempotent extras (partial / GIN / trigram indexes) and default rows (sales
pipeline, email channel). `python -m app.manage status` lists applied migrations.

To change the schema: add `app/migrations/v0003_<name>.py` with `VERSION`, `NAME` and
`upgrade(conn)`, append it to `MIGRATIONS`, use the idempotent helpers in `ops.py`, update the model,
and keep `tests/test_migrations.py::test_migrated_schema_matches_fresh_schema` green (it fails when a
migrated database and a fresh one diverge).

`deploy.sh` stores a gzipped `pg_dump` in `backups/` before every deploy. Restore with:

```bash
gunzip -c backups/pre-deploy-XXXX.sql.gz | docker compose exec -T db psql -U mailcampaign mailcampaign
```
(into an empty database).

## Website checks (migration 0008)

* `site_profiles` (one per company): latest scores, confirmed problem codes, opportunity score, report token
  and views.
* `site_checks`: one row per run of one kind (speed, seo, technical, security, browser). `queued` rows are the
  work queue; `not_before` delays the second look that confirms measurements.
* `site_screenshots`: only the latest picture per company, kind and screen.

All three are deleted with their company.
