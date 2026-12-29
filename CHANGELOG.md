# Changelog

## Unreleased

- **Every instruction the AI caller gets can be changed** per script: *Calls > AI agent > Edit script > AI instructions (system
  prompt)*. Rules, way of speaking, what it knows, directions during the call, the email writer and Claude's calls. Bring the
  original back per text, and *See everything the AI is told* before saving. Claude can do it too (`save_call_script`,
  `prompts`). Unchanged scripts get the same instructions as before. Migration v0014 (`call_scripts.prompts`).
- AI calls that reach an answering machine or nobody are tried again after 3 days, at most twice more (both set under
  *Calling hours*). Migration v0013 (`planned_calls.attempt`, `followed_up`).
- Planned calls: change the script of one call or of the ticked ones; the list has pages.
- Planned AI calls: tick several and press *They all said yes* or *Remove*.
- AI phone calls: the agent waits for their hello, hangs up on answering machines at once without a word, and no longer
  says the report "has been sent" during the call.
- AI agent page: finished planned calls folded under *Done*, counts of what waits, past conversations in tabs by result,
  with the company and the length of each call.
- **Calls per day** for AI calls is set on the AI agent page (*Calling hours*) instead of only in `.env`.
- **Always listen** on the AI agent page: every call is played live by itself while the page is open.
- **Recordings of AI phone calls**, on our own server (volume `recordings`), played on the conversation page and deleted
  after 30 days: own phones always, customers only when switched on, and then the agent says so in its first sentence.
- **Listen to AI calls live**: *Calls > AI agent > Live > Listen* plays both sides while they talk. Nothing is recorded; who
  listened is in the audit log.
- **You approve every email after an AI call.** The email is now written after the call, from the whole conversation, and waits
  at the top of the *Outbox* until you press *Approve and send*. No email for people who said no to everything. In a test or
  rehearsal it is shown with the conversation. New optional setting `GEMINI_TEXT_MODEL`.
- **The AI agent finishes its goodbye** before the line closes, and asks plainly whether to email the report.
- **Calling hours** are a setting on the AI agent page: which days and times the AI may call, on the clock of the person called.
- **Planned AI calls: ask people first.** People who have not agreed to an AI call can go on the list as *Waiting for their
  yes*. *Ask on WhatsApp* opens a ready message; *They said yes* records the permission and lets the call go ahead; *Remove*
  takes them off. *Change time* moves a call to the time they proposed, in their time or yours (`reschedule_planned_call` for
  Claude). Nobody is rung before their yes. Also through `plan_ai_calls`. No migration.
- **Live view of AI calls**: *Calls > AI agent > Live* shows who is being called and every word while the call runs, with a
  Hang up button; the lists on the page renew themselves.
- The AI agent page shows the **Twilio balance** and warns when it is low (`TWILIO_LOW_BALANCE`, default 10); Google's balance
  can only be seen in Google AI Studio, which is linked.
- **Planned AI calls**: *Calls > AI agent > Planned calls* phones several people one after the other, now or at a set time.
  A website without a recent report is checked before the call. Migration 0012.
- The AI agent knows the person's name, role, business and the previous AI call, and tells people they will get an **email
  about the conversation**: it writes it, and it goes out after 10 minutes in the Outbox (with the website report's link when
  they asked for it). Can be switched off per script.
- Claude (MCP) can read all AI conversations, delete scripts, and plan, list and cancel AI calls: `list_ai_conversations`,
  `get_ai_conversation`, `delete_call_script`, `plan_ai_calls`, `list_planned_calls`, `cancel_planned_call`.
- The AI agent page shows which number calls come from, and for each customer where they are and what time it is there.
- **The AI agent can phone**: *Calls > AI agent > Let it phone* rings your own phone (a rehearsal) or a person who agreed to
  phone calls, with the same voice and script as the browser test. Promised reports and callbacks become tasks, and
  "don't call again" is recorded. Uses the existing `/agent-audio` address; no new setting or migration.
- AI agent and calls by Claude: the agent knows the email address in the CRM and asks whether it is still right, instead
  of asking for it. With `own_phone`, `start_ai_call` takes a `company_id`: you play that customer.
- **Claude can make phone calls (MCP)**: `start_ai_call`, `ai_call_turn` and `end_ai_call` ring a number through Twilio and
  let Claude talk, turn by turn, with a call script (`list_call_scripts`, `save_call_script`). Only your own phones and people
  who agreed to phone calls, in working hours where they are; every call says it is an AI. Conversations are under
  *Calls > AI agent*. Permission for phone calls can now be recorded on the person page. Migration 0011,
  `CLAUDE_CALLS_PER_DAY`.
- `tools/openlitespeed_agent_audio.sh`: one command that lets the browser test of the AI agent connect on CyberPanel /
  OpenLiteSpeed servers.
- **AI agent (test in the browser)**: *Calls > AI agent* has call scripts (goal, opening, talking points, objections,
  things never to say) and a test where you talk to the AI through your microphone. It knows the confirmed problems from
  the company's website check, always says it is an AI, and only writes down what it would do. Transcript, result and
  reply time are kept; nobody is phoned. New `caller` container (port 8093, WebSocket `/agent-audio`), `GEMINI_API_KEY`,
  migration 0010.
- Calls page: Mute and Hang up are now hidden until there is a call.
- **Deliverability** (Outbox > Check deliverability, and *Spam check* on campaign stages, campaign emails and
  scheduled emails): checks an email before it is sent (SPF, DKIM and DMARC of the sending domain, recent bounces,
  subject, wording, links, images, size, unsubscribe link) with how to fix each problem. An *inbox test* sends the
  same email to your own mailboxes and shows where it landed: Inbox, a Gmail tab or Spam. MCP:
  `check_deliverability`, `send_inbox_test`, `get_inbox_test`. No new table and no outside service gets the email.
- **Emails planned by Claude (MCP)**: `schedule_email` sends a one-to-one email, text or designed HTML, at a set time
  and can hold it back when the person writes first (follow-ups); `list_`, `update_` and `cancel_scheduled_email`
  manage them, and the Outbox shows them with a Cancel button. Campaigns: `update_campaign` (start time, limit,
  mailboxes), `save_campaign_stage` (add a follow-up or change a stage), `send_test_email`, and stage texts in
  `get_campaign`. Times may carry an offset (`+06:00`). New table `scheduled_emails` (migration 0009).
- An email without a subject now answers the latest email in the thread, theirs or ours, so a follow-up arrives in
  the same thread even when the person never replied.
- **Designed HTML emails**: an email body that starts with `<table>`, `<div>`, `<html>` or `<!doctype html>` is now
  sent as a designed email (images, buttons, layout) instead of showing its code. Works in campaigns, stage tests and
  one-to-one emails, with a text version, link tracking and the unsubscribe footer. The stage preview shows the design.

## Unreleased

- Websites page: speed (Google PageSpeed), SEO, technical, security and on-screen (headless browser) checks of
  company websites, automatic daily checking, confirmed findings with proof, public report links with follow-up
  tasks, draft campaigns, call tasks, MCP and REST tools. New `site_checker` container; migration 0008.

## Unreleased

### Changed
- **WhatsApp now runs on Twilio** instead of the Meta Cloud API: `TWILIO_*` settings replace `WHATSAPP_*`,
  webhooks are `/webhooks/twilio/whatsapp` (incoming) and `/webhooks/twilio/status` (delivery), templates are
  registered by Twilio Content SID (`HX...`), and a STOP reply opts the person out of WhatsApp.

### Added
- **Reports**: a new *Reports* page counts campaign emails sent, opened, clicked, replied, bounced, unsubscribed
  and failed for any date range, with totals at the top and tables per mailbox, per campaign and per day (counts
  and rates). Filter by mailbox, campaign and dates (mailbox alone = across all campaigns); list the individual
  emails by status; each table downloads as CSV. Logic in `app/reports.py`.
- **Bulk contact check and bulk create for Claude and the API**: `check_contacts` (MCP) / `POST /api/v1/people/check`
  takes up to 500 rows of name, email, phone, company or domain and says which already exist, which only share a
  name and which are new; `create_people` (MCP) / `POST /api/v1/people/bulk` creates up to 500 people in one call,
  skipping (or, on request, filling in) the ones already there, with a dry run and per-row results.
- **WhatsApp pictures and files**: attach one file (JPG, PNG, PDF, Word, Excel, PowerPoint, MP4, MP3, OGG; up to
  16 MB) to a WhatsApp reply in the Inbox or on the person page, with the message as its caption; allowed while
  the 24-hour window is open. Pictures, voice notes, videos and documents people send now show in the thread
  (they used to appear only as `[image/jpeg]`). Files are kept in the new table `media_files` (migration 0007)
  and served to Twilio from `/t/m/<token>/<name>`.
- **Incoming calls**: calls to the Twilio number ring in every open tab of the panel (a card with Answer /
  Decline on any page, the caller's name when known, an optional desktop notification) and, at the same time, on
  up to ten phones listed under *Calls > When someone calls*. The first to answer gets the caller; unanswered
  calls are logged as *Missed* and the caller hears that nobody is available. New webhook
  `/webhooks/twilio/voice/incoming` (`tools/twilio_voice_setup.py` points the number at it); settings
  `voice_ring_browser`, `voice_forward_numbers`, `voice_ring_seconds`.
- **Calls**: a softphone in the panel. The new *Calls* page dials any number or a person from the browser
  (Twilio Voice, your Twilio number as caller ID) with mute, keypad and hang-up, and keeps a call log with
  result, duration, who called and a note; calls also show on the person's timeline. *Call* buttons on the
  person page and in inbox threads. Do-not-contact people and numbers are refused. Needs `TWILIO_VOICE_FROM`,
  `TWILIO_API_KEY_SID`, `TWILIO_API_KEY_SECRET`, `TWILIO_TWIML_APP_SID` (`tools/twilio_voice_setup.py` creates
  the key and the TwiML App); new table `calls` (migration 0006). Outgoing only, not recorded.
  When the number is busy or does not answer, the dial pad says so (it used to report a lost connection), and
  Twilio's result replaces the browser's guess in the call log.
- **Google mailboxes in one step**: the Add mailbox form has a provider choice. *Google (Gmail / Google
  Workspace)* needs only the name, address and App Password (servers `smtp.gmail.com:465` /
  `imap.gmail.com:993` are filled in, spaces in the app password are ignored), with step-by-step App Password
  instructions. **Add several Google mailboxes at once** takes one `Name <email> app password` per line and can
  start warm-up for them straight away. A refused Google login in the SMTP / IMAP test explains how to fix it.
- **Mailbox warm-up** (Workspace > Warm-up, migration v0005):
  - **Volume ramp** per mailbox: today's limit starts low (e.g. 10) and grows each day (+2) up to a target (40).
    Campaign and one-to-one emails count toward it; warm-up emails are extra and never use up the limit. The
    lower of the fixed daily limit and the ramp applies.
  - **Automatic slow-down**: once a day, a ramping mailbox whose campaign emails of the last 7 days bounced or
    were unsubscribed from too often loses a few days of growth (Audit log action `warmup_slowdown`).
  - **Warm-up emails to seed addresses**: the team's own inboxes. Each day every mailbox sends a random number of
    short personal emails at random times in the warm-up hours, to one seed or sometimes several at once. A status
    line says whether the warm-up worker is running and why nothing goes out (weekend, outside the hours, no seed,
    paused); changing the plan settings or **Plan today again** re-plans the rest of the day. When a seed answers, the reply checker logs it and the mailbox may write back
    in the same thread. Warm-up mail never reaches the Inbox, People or campaign statistics.
  - **Message library**: write the warm-up messages yourself (new-thread messages with a subject, and replies)
    with `{{first_name}}`, `{{sender_first_name}}` and `{{sender_name}}`; the planner picks the less used ones at
    random. Built-in messages are used while the library is empty. MCP: `list_warmup_messages`,
    `create_warmup_messages`, `delete_warmup_messages` (delete all, then let Claude write a fresh set); REST:
    `/api/v1/warmup-messages`.
  - `list_mailboxes` (API / MCP) now returns `limit_today` and a `warmup` block.
- **WhatsApp templates in the composer show one input per value**: on the person page and in the Inbox, picking a
  template (or pasting a Content SID) loads its text from Twilio and shows a labelled box for each `{{1}}`, `{{2}}`...
  with the surrounding words and Twilio's example, suggested values from the person and the saved template, and a
  live preview. Empty values are refused. Threads and the person timeline now show the **real message that was
  sent** (earlier template messages are rebuilt from the template), with the template name and SID underneath.
- **Saved templates from the API and MCP**: `list_templates`, `create_template` and `update_template` (REST:
  `/api/v1/templates`) manage the Templates page, so Claude can save an email template or register a WhatsApp
  template by Twilio name or Content SID.
- **Twilio WhatsApp templates from the API and MCP**: `list_whatsapp_templates` shows every template with its
  approval status, `create_whatsapp_template` makes a draft and `submit_whatsapp_template` (needs the `send`
  permission) sends it to WhatsApp for approval; REST: `/api/v1/whatsapp-templates`. `create_campaign` now also
  accepts a template name instead of its Content SID.
- **Daily phone-number check**: the WhatsApp worker checks up to 50 new numbers a day with Twilio Lookup v2,
  numbers in WhatsApp campaigns first. The limit and an optional paid line-type check (about $0.008 per number)
  are set under Settings > WhatsApp number check (`manage check-phones` runs it now). People get a status tag:
  `whatsapp-pending`, `whatsapp-verified` (a message was delivered or they wrote), `whatsapp-invalid` or
  `no-whatsapp` (blocked). Filter by them in a campaign's enrollments. `manage backfill-whatsapp-status`
  tags existing numbers from past delivered / failed WhatsApp messages. Every check is logged (Audit log,
  action `whatsapp_check`, and the worker log); a **Verify WhatsApp number** button on the person page and a
  **Verify pending numbers** button on WhatsApp campaigns check only still-pending numbers.
- **Undeliverable WhatsApp numbers are blocked automatically**: when Twilio reports that a number can't receive
  WhatsApp (error 63024 / 63003 / 21211 / 21614) the number is added to the do-not-contact list, its campaign
  enrollments are marked bounced and the person is tagged `whatsapp-invalid`; one-to-one sends and new WhatsApp
  campaign enrollments for it are refused. Email is not affected.
  Hard-bounced emails now also get the tag `email-bounced`. Run
  `docker compose exec web python -m app.manage flag-invalid-whatsapp` once to flag failures that already happened.
- **Activity shows every sent message**: one-to-one emails and WhatsApp messages (Inbox replies, person page, API,
  Claude) now appear next to campaign events, with a *Source* filter and in the CSV export. The Outbox *Scheduled*
  tab shows today's sends vs the daily and per-mailbox limits and why anything is waiting.
- **Create campaigns from the API and MCP**: `POST /api/v1/campaigns` and the `create_campaign` MCP tool create a
  draft email or WhatsApp campaign with its stages; starting a WhatsApp campaign through the API/MCP now also checks
  that every stage has a Content SID.
- **WhatsApp cooldown between campaigns**: a person who got a message from one WhatsApp campaign waits
  `TWILIO_COOLDOWN_DAYS` (default 7) before another WhatsApp campaign messages them, so one thread isn't flooded.
- **WhatsApp in the Outbox and Activity pages**: channel filter and badge, WhatsApp rows in *Scheduled* use the
  WhatsApp consent / phone block-list rules, new *Delivered* event, read receipts shown as *Opened*, messages Twilio
  could not deliver land in *Outbox > Failed* with the reason, and the message page shows template, delivery and read times.
- **WhatsApp campaigns**: choose *WhatsApp* when creating a campaign. Each stage sends an approved Twilio
  template (Content SID + values with merge fields) to people's phone numbers, with the usual delays,
  follow-ups and stop-on-reply. Messages appear in the person's WhatsApp thread; read receipts count as opens.
  A separate worker loop paces sends and caps them at `TWILIO_DAILY_LIMIT` (default 250) per day.
  Migration `0004` adds `campaign_steps.wa_template`.
- **In-app help** in English and Bengali (বাংলা): a guide for every module under *Help & guides*, and a
  **Help** button on every page (English / বাংলা) that opens the guide for the page you are on.
  Pages are Markdown files in `app/help/` rendered with the new `Markdown` dependency.
- **Mailbox per email**: one campaign email can name its own sending mailbox (*Send from* on the
  person's stage, or an `Email 1 mailbox` / `Follow-up 1 mailbox` import column, also via the API import).
  It wins over the campaign's rotation, waits for the next day when that mailbox is at its daily limit,
  and falls back to the rotation when the mailbox is disabled. The Outbox and email pages show the mailbox.
  No database change.
- REST API `POST /campaigns/import`: the Import page as an API call (draft campaign, people, per-person
  stage text and dates from CSV text; `dry_run` to preview).

## 2.0.0 - CRM (2026-10-25)

The campaign manager became a full CRM. Upgrading is automatic on first start (see "Upgrade" below).

### Added
- **People** with multiple emails / phones / WhatsApp numbers, lifecycle stage, lead status, owner,
  source, tags, custom fields, consent per channel, do-not-contact, timeline, duplicate merge.
- **Companies** (matched by website domain), **Deals** with pipelines, stages, probabilities, kanban
  board, weighted forecast, multiple people per deal with roles.
- **Tasks** and **activities** (notes, calls, meetings) on people, companies and deals.
- **Inbox**: email replies and WhatsApp chats per person, assignment, status, unread counts; campaign
  emails threaded in.
- **WhatsApp Business** (via Twilio): send text / templates, signed webhooks, delivery / read
  receipts, 24-hour window handling, idempotent processing.
- **Users** with roles; **API keys** with read / write / send scopes; **REST API** `/api/v1`.
- **MCP server** so Claude can use the CRM (26 tools, 2 prompts), with audit attribution.
- **Audit log** of every change; **custom field** definitions; **CRM-only import**.
- Versioned **schema migrations**, pre-deploy database backups, Postgres trigram / JSONB / partial
  indexes, BIGINT keys on append-only tables, proper foreign-key delete rules.
- Docs: user guide, operations, architecture, database, API, MCP, AI-assistant guide.

### Changed
- `contacts` → `enrollments` (campaign membership only); person data moved to people / companies.
  The **Contacts** menu is now **Enrollments**; old `/contacts` URLs redirect.
- A reply on any channel (email or WhatsApp) stops that person's sequences.
- Unsubscribes record an email opt-out on the person; bounces mark the address.
- Import maps "Website" to the company website, and "Job title" / "Company website" columns.

### Upgrade
`./deploy.sh` backs up the database, then the first container to start runs migrations
`0001_baseline_campaign_manager` and `0002_crm_core`. Each distinct email becomes one person; company
names become companies; phones become E.164; notes become timeline notes; tags move to people; sent
history, custom texts and follow-up dates are kept. Check with
`docker compose exec web python -m app.manage status`. Rollback: restore the `backups/pre-deploy-*`
dump and deploy the previous commit.

## 1.x
Multi-page campaign manager: sequences, per-contact emails, paced sending, reply / bounce detection,
open / click tracking, import / export.
