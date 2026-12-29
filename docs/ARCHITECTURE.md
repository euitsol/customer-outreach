# Architecture (for developers)

## Code map

```
app/
  config.py            env settings (defaults; runtime settings live in the DB)
  db.py                engine, Base (naming convention), JSON/BigInt types, init_db()
  models.py            every table (CRM core, engagement, outreach, platform)
  migrations/          versioned schema migrations (runner, ops helpers, v0001, v0002, ...)
  clock.py             utcnow() - naive UTC everywhere
  settings.py          runtime settings table (delays, limits, window, footer...) + timezone helpers

  crm/                 CRM domain services (no Flask here)
    normalize.py       email / phone (E.164) / domain canonical forms
    audit.py           Actor + audit_log writes and diffs
    people.py          upsert, identities (contact points), tags, consent, timeline, merge
    companies.py       get_or_create by domain / name, update, delete
    deals.py           pipelines, create / move / update, board, forecast
    activities.py      notes / calls / meetings, tasks
    media.py           message attachments: allowed types, store an upload, public address
    conversations.py   inbox threads, inbound email & WhatsApp, outbound send (email / WhatsApp)
    calls.py           softphone calls: approve + log a call, Twilio progress, call log
    call_prompts.py    every text the AI caller is told: built-in wording, own version per script, checks
    call_agent.py      AI calling agent: scripts, the brief, its tools (only written down in a test), tickets, test log
    claude_calls.py    phone calls on which Claude talks over MCP: who an AI may call (`approve`), turns, ending
    call_email.py      the email after an AI call: standard text, better one by the text model, rehearsal view
    agent_phone.py     phone calls by the AI agent (Gemini): start, stop, store, the summary email and tasks afterwards
    planned_calls.py   calls for the agent with a time: plan, cancel, the worker's queue
    custom_fields.py   definitions + typed coercion of values into `attributes`
    apikeys.py         create / verify / revoke hashed API keys
    actions.py         use cases shared by the REST API and the MCP server (validated, JSON out)
    serialize.py       record -> dict

  channels/            delivery adapters
    __init__.py        channel account lookup / status
    whatsapp.py        Twilio: send text / template, webhook signature / parse
    voice.py           Twilio Voice: softphone access token (JWT), <Dial> TwiML
  mailer.py            SMTP: build MIME, tracking (pixel, links, unsubscribe), deliver through one mailbox
  mailboxes.py         sending mailboxes: credentials, rotation per campaign, sticky follow-ups, daily limits, panel save/test
  services.py          outreach domain: enroll, scheduling, queue / retry / skip, suppression, unsubscribe
  sender.py            render + send one campaign stage, bounce handling, link into the inbox
  merge.py             {{merge_fields}} context (person, company, custom fields, campaign variables)
  queries.py           list filters and statistics for campaign pages
  spamcheck.py         spam check of one email: sending domain DNS + content rules (no DB); `crm/deliverability.py`
                       picks the email and runs inbox tests (send to our own mailboxes, look in their IMAP folders)
  reports.py           email report: counts per mailbox / campaign / day (page in views/reports.py)
  importer.py          CSV/XLSX parsing, column mapping, campaign or CRM-only import, export
  sitecheck/           website checkers (no DB): net (public addresses only), page, checks, speed, browser,
                       guardproxy, catalog of findings; `crm/sitechecks.py` queues, stores and ranks them
  site_checker.py      container that queues due websites and runs the checks (Dockerfile.checker)
  warmup.py            mailbox warm-up: ramp brake, daily plan, warm-up sender, seed replies, message library
  warmup_content.py    built-in warm-up sentences (used while the message library is empty)
  worker.py            sending loop (pick manual queue, then due enrollments) + WhatsApp, warm-up and scheduled-email threads
  reply_checker.py     IMAP loop (replies, bounces, inbox logging)
  caller.py            container that joins a browser (WebSocket) to the AI for a test conversation
  voice_agent/         the live part, no DB: gemini (Google Gemini Live), conversation (line <-> model), phone (Twilio
                       Media Streams as a line, G.711)
  mcp_server.py        MCP server (stdio / streamable HTTP + bearer auth)
  manage.py            CLI (status, reset, seed, create-user, create-api-key)
  help/                in-app documentation: <module>.{en,bn}.md pages + loader / endpoint -> page map
  web.py               Flask app, auth guard, CSRF, template filters, blueprints
  views/               one blueprint per area (people, companies, deals, tasks, inbox, calls, enrollments,
                       campaigns, outbox, imports, admin, workspace, help, api, webhooks, tracking, dashboard)
templates/, static/    server-rendered pages; app.js is progressive enhancement only (calls.js + vendor/ Twilio Voice SDK: the softphone)
tests/                 pytest suite (SQLite by default, Postgres via TEST_DATABASE_URL)
```

Layering: **views / API / MCP → crm.actions (API & MCP) → crm.* & services → models**. Views never
contain business rules that the API or MCP would also need; those live in services so every entry
point behaves the same (dedupe, consent, audit, WhatsApp window...).

## Key flows

**Campaign send** (`worker.run_cycle`): settings (paused? window? daily cap?) → `pick_manual` (queued
messages) else `pick_auto` (due enrollment in an active campaign that is sendable, not suppressed, email
consent OK, not blocked by retries, campaign has a mailbox with room) → `sender.send_stage` picks the mailbox
(`mailboxes.choose`), renders merge fields, adds tracking, delivers over that mailbox's SMTP → on success: message `sent`, enrollment stage advances, `events(sent)`, conversation message
linked to the person's email thread, next due time recomputed → sleep a random delay.

**Scheduled one-to-one email** (`crm/scheduled.run_due`, every 30 seconds in a worker thread): claim the next due
row (`sending`, committed) → skip it when `only_if_no_reply` and the person wrote since → `conversations.send`
(consent, suppression, thread, mailbox, inbox log) → store the outcome. A row left in `sending` for 15 minutes
means the worker died half-way: it is marked failed, never sent again by itself.

**Reply / bounce** (`reply_checker.handle_message`): own mail ignored; bounces mark enrollments, contact
point and suppression; auto-replies ignored; replies match by `In-Reply-To/References` → sent
`messages.message_id`, else by sender address → enrollments `replied` + event; the email body (quotes
stripped) is logged in the person's inbox thread (idempotent on Message-ID). Mail from a warm-up seed
address goes to `warmup.record_inbound` instead (logged in `warmup_emails`, maybe answered) and never
touches enrollments or the inbox.

**Warm-up** (`warmup.run`, every minute in the worker's warm-up thread): once a day `brake` slows down a
ramping mailbox with too many bounces / unsubscribes; `plan_day` plans each mailbox's random number of
emails (one or several seed recipients each; separate from the mailbox's daily limit) with text from
the `warmup_texts` library (`compose`, least-used half at random) or the built-in sentences; `send_due`
sends what is due, one commit per email; each cycle stores a plain-words status (`warmup_status`,
`warmup_last_run` settings) for the page. `mailboxes.sent_today` counts campaign and one-to-one emails, so the
ramp caps those; warm-up emails never use up the limit. Saving plan-related settings calls `replan`.

**WhatsApp inbound** (`views/webhooks` → `conversations.process_whatsapp_webhook`): signature check →
each message/status stored in `webhook_events` (unique) → message: find person by phone (or create),
add WhatsApp contact point, append to thread, stop that person's sequences → status: update
sent / delivered / read / failed on the outbound message.

**One-to-one send** (`conversations.send`): consent / do-not-contact / suppression checks → email
(threaded to last inbound Message-ID) or WhatsApp (24h window or template) → recorded as a
conversation message (failed attempts are recorded too) → audit.

**Voice call** (`views/calls` → `crm/calls`): `POST /calls/start` normalises the number, applies do-not-contact
/ phone opt-out / block list, writes a `calls` row (`initiated`) and audits it → the browser (`static/calls.js`,
Twilio Voice SDK, token from `/calls/token`) connects with that row's id → Twilio posts to
`/webhooks/twilio/voice`; `calls.connect` hands out a `<Dial>` only for a waiting row with the same number →
`/webhooks/twilio/voice/status` → `calls.record_status` (ringing / answered / final result and duration; a
finished call never goes back). The browser also reports the end (`/calls/<id>/end`) so a row closes even when
Twilio's update is lost.

**Incoming call**: Twilio posts to `/webhooks/twilio/voice/incoming` → `calls.receive` logs it (`direction` in,
person by phone) → `calls.ring_targets` (browser identities + forwarding numbers from settings) →
`voice.ring_twiml` → the browser (`static/phone.js`, on every page) shows the card and reports
`/calls/<id>/answered` → the dial result at `/webhooks/twilio/voice/status` → `calls._record_incoming`.

**AI agent test** (`views/call_agent` → `crm/call_agent` → `app/caller.py`): `POST /calls/agent/start` builds the brief
(script + the texts of `call_prompts`, or the script's own version of them + confirmed website problems), stores it on an `agent_calls` row and returns
a one-time ticket → the browser (`static/agent.js`) opens the WebSocket `/agent-audio` of the `caller` container and
sends the ticket as its first message → `call_agent.join` (once, within two minutes) → `GeminiSession` +
`Conversation` pass sound both ways (16 kHz PCM up, 24 kHz down), stop playback when the person interrupts and write
the transcript → tool calls go to `call_agent.rehearse_action`, which only describes what would happen →
`call_agent.finish`.

**Phone call by the AI agent** (`views/call_agent` → `crm/agent_phone` → `app/caller.py`): `claude_calls.approve` (do-not-contact,
recorded consent or our own phone, calling hours from the settings `ai_call_*` on the clock of the person called, one at a time) → Twilio rings → answered: Twilio asks
`/webhooks/twilio/voice/agent/<id>` and gets `<Connect><Stream>` to the same `/agent-audio` WebSocket, with a one-time ticket
→ `PhoneLine` + the same `Conversation` as in the browser (8 kHz up; 24 kHz speech reduced to 8 kHz mu-law down) → the
agent's last words are awaited with a Twilio mark → `agent_phone.finish` stores it and, unless it was our own phone, turns
keeps its promises: the promised email becomes a `scheduled_emails` draft with a standard text (a task when the address is new or
there is no report), a callback a task, an opt-out revoked consent → Twilio asks `.../after` and hangs up (with an apology when
something broke). Once the line is closed, the caller process has Google's text model (`GEMINI_TEXT_MODEL`) write the email
from the whole transcript (`crm/call_email.improve`); a text with links, amounts or gaps is refused and the standard one stays.
Drafts are never sent by the worker: `scheduled.approve` (Outbox) turns them into `scheduled`.

**Phone call by Claude** (`mcp_server` → `crm/claude_calls` ↔ `views/webhooks`): `start_ai_call` applies `calls.start` and
`check_allowed`, writes `calls` + `agent_calls` rows and rings through Twilio's REST API → answered: Twilio asks
`/webhooks/twilio/voice/ai/<id>`, which says the opening (always naming the AI and the company) inside a speech
`<Gather>` → their words arrive at `.../heard` (`turn` = agent) and Twilio is told to hold the line → `ai_call_turn`,
which was polling the row, returns them to Claude; Claude's next words replace the running TwiML (`turn` = person).
The two processes only share the database row. No answer in 27 seconds: Twilio apologises and hangs up by itself.
`.../machine` ends a call answered by a machine; `/voice/status` closes the row.

**Start and machines** (`voice_agent/conversation.py`): on a phone line (it has `spoke_at`) the agent is told to begin only
after their hello (`HELLO_*`), unless it already answered by itself. A recorded greeting heard in the first
`MACHINE_WINDOW` seconds, before the agent said `MACHINE_WORDS` words, ends the call at once as `voicemail` (`MACHINE`).
Tool answers during a call (`after_...` in `call_prompts`) say what will happen afterwards, never that it was done.

**Trying again** (`planned_calls.follow_up`, run by the worker with `run_due`): a planned call that ended as `voicemail` or
`no_answer` gets a new planned call `ai_retry_days` later (same script, `attempt` + 1), at most `ai_retry_times` more;
`followed_up` marks that it was decided once. Not when another call to that person is already on the list.

**Recording** (`voice_agent.phone.Recorder`): the caller service keeps both sides of a phone call as Twilio plays them
(their sound sets the clock, ours is placed where it starts, an interruption drops what was not played) and writes one
8 kHz WAV to `RECORDINGS_DIR/<agent_calls id>.wav` (volume `recordings`, shared with web) when the call ends; files older
than `RECORDING_DAYS` are deleted then. Who: `agent_phone.records` - our own phones always, silently; customers only with
setting `ai_call_record`, and then the script's "recording" text (any wording) is in the brief so the agent says so first. Played by
`/calls/agent/tests/<id>/recording.wav`.

**Listening in** (`static/agent-listen.js`): the panel signs a one-minute ticket (`agent_phone.listen`, audited), the browser
takes it to the same `/agent-audio` WebSocket, and `caller._share` puts a copy of both sides' sound in a queue per listener
(first byte 0 = person at 8 kHz, 1 = agent at 24 kHz; `clear` when the agent is interrupted). A slow listener is dropped, the
call never waits, nothing is stored. The keys of web and caller must match (`SECRET_KEY`).

**Live view** (`static/agent-live.js`): the caller process saves the transcript every second while a call runs
(`call_agent.progress`, only while the row is `live`); the page asks `/calls/agent/live.json` every 1.5 seconds during a call,
every 3 otherwise, and re-reads its lists when `stamp` changes. Polling, because the panel's gunicorn workers are few and
synchronous: an open stream per viewer would block them.

**Planned calls** (`crm/planned_calls`, worker thread every 5 seconds): next due row while no AI is on the phone → website never
checked or older than 30 days: `call_agent.website_ready` queues the checks and the call waits up to 4 minutes →
marked `calling` and committed → `agent_phone.start`. `claude_calls.NotNow` (hours, limit) puts it back, any other refusal
ends it with the reason. People without phone consent are `waiting`: every run (`_release`) moves them to `planned` once consent
is granted (list button `planned_calls.agreed`, or the person page) and to `cancelled` when it is revoked. MCP can add
them but has no tool that records a yes. `reschedule` moves a waiting or planned row; the panel takes the time on their clock
or ours (`from_their_time`, zone from the phone number).

**Import**: parse → map → analyse (dry run) → apply: `people.upsert` (match by any known email) →
company by website domain / name → enroll (campaign mode) → per-stage overrides → recompute schedule.

## Conventions

* All writes that matter go through a service and record an `audit.Actor` (user / api / mcp / system).
* Identities are normalised before storage; uniqueness constraints do the de-duplication.
* Naive UTC datetimes in the DB; convert only for display / input (`settings.to_local`,
  `parse_local_input`).
* No business logic in templates; JS only enhances (forms work without it).
* Flash messages are written for end users; errors raised by services are user-presentable
  (`ValueError` messages surface in the UI, API and MCP).
* Commit in the view / API / MCP layer, not in services (exceptions: recording a failed send attempt).

## Adding things

* **A field on a record**: usually a *custom field* (no code). If it must be queried / constrained, add
  a column: model + `v000N` migration (`ops.add_column`) + forms / serializer.
* **A new channel (SMS, Telegram, ...)**: `app/channels/<name>.py` (send + webhook parse/verify), a
  branch in `conversations.send`, inbound recording like `record_whatsapp_inbound`, a webhook route,
  a `channel_accounts` row in `migrations.ensure_defaults`, Integrations card, tests.
* **A new MCP tool / API endpoint**: add the use case to `crm/actions.py`, then a thin wrapper in
  `mcp_server.py` and/or `views/api.py`; test in `tests/test_mcp.py` / `tests/test_crm.py`.
* **A schema change**: see [DATABASE.md](DATABASE.md#migrations); keep
  `test_migrated_schema_matches_fresh_schema` green.

* **A new page / module**: add `app/help/<slug>.en.md` and `<slug>.bn.md`, register the slug in
  `MODULES` in `app/help/__init__.py` (menu group, main endpoint, endpoints it documents). The Help
  button in `base.html` then appears on its pages. `tests/test_help.py` fails if a page has no help or a
  language is missing. Pages are `# Title`, a one-line summary paragraph, then `##` sections; link to
  other guides as `/help/<slug>`; indent nested lists by 4 spaces.

## Testing

```bash
.venv/bin/python -m pytest                                   # SQLite
TEST_DATABASE_URL=postgresql+psycopg2://u:p@host/empty .venv/bin/python -m pytest   # Postgres
```
`tests/test_app.py` (campaign end-to-end with mocked SMTP), `test_crm.py` (CRM UI flows, WhatsApp
webhooks, REST API, users, custom fields, CRM import), `test_mcp.py` (tools, permissions, HTTP auth),
`test_calls.py` (softphone token, call approval, voice webhooks, call log),
`test_call_agent.py` (AI agent: brief, ticket, conversation, audio service), `test_claude_calls.py` (calls by Claude), `test_agent_phone.py` (calls by the agent),
`test_migrations.py` (old schemas upgrade; migrated == fresh), `test_manage.py` (CLI),
`test_help.py` (every module documented in English and Bengali, Help links on every page).
