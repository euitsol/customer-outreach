# Connecting Claude (MCP server)

The CRM ships an [MCP](https://modelcontextprotocol.io) server (`app/mcp_server.py`, the `mcp`
container). Once connected, Claude can search and update the CRM, keep the timeline up to date, manage
deals and tasks, enroll people in campaigns, read the inbox and - with your permission - send messages.

## 1. Create an API key

*Workspace > Users & API keys > API keys & Claude > Create a key*

![API keys](images/08-api-keys.png)

| Permission | Lets Claude... |
|---|---|
| `read` | search and view people, companies, deals, tasks, campaigns, conversations |
| `write` | create / update people, companies, deals, tasks; log notes; merge people; enroll in campaigns |
| `send` | email people now or at a set time, WhatsApp people, phone people, start / pause / archive campaigns, change a running campaign (things that reach real people) |

Start with `read` + `write`. Add `send` only to a key you want Claude to send messages with. The key is
shown **once**; copy it. Keys can expire and be revoked; *Last used* shows activity.

CLI alternative: `docker compose exec web python -m app.manage create-api-key "Claude" --scopes read,write`

## 2. Connect a client

### Claude Code (HTTP)
```bash
claude mcp add --transport http outreach-crm https://YOUR-PANEL-DOMAIN/mcp \
  --header "Authorization: Bearer oc_xxxxxxxx_..."
```
Locally: `http://localhost:8092/mcp`. On the server the `mcp` container listens on `127.0.0.1:8092`;
your reverse proxy forwards `/mcp` to it (see `Caddyfile`).

### Claude Desktop (stdio, on the machine running Docker)
Settings > Developer > Edit config, add:
```json
{
  "mcpServers": {
    "outreach-crm": {
      "command": "docker",
      "args": ["compose", "-f", "/path/to/customer-outreach/docker-compose.yml",
               "exec", "-T", "-e", "OUTREACH_API_KEY=oc_xxxxxxxx_...",
               "web", "python", "-m", "app.mcp_server", "--stdio"]
    }
  }
}
```
Without `OUTREACH_API_KEY` the stdio server runs as "local" with `read,write`
(override with `OUTREACH_MCP_SCOPES`).

### claude.ai (remote connector)
Add a custom connector with URL `https://YOUR-PANEL-DOMAIN/mcp` and the API key as bearer token.
The server must be reachable over HTTPS.

## 3. What Claude can do

| Tool | Permission | Purpose |
|---|---|---|
| `crm_overview` | read | People / companies count, open & weighted pipeline, overdue / due tasks, unread inbox, email stats, active campaigns |
| `search` | read | People, companies and deals at once - always used before creating |
| `list_people` | read | Filter by text, lifecycle stage, tag, company, campaign; paginated |
| `get_person` | read | Full profile by id or email: identities, consent, enrollments, open tasks, deals, timeline |
| `create_person` | write | New person (+ company by name / website); refuses duplicates by email |
| `check_contacts` | read | A whole list at once (up to 500 rows of name / email / phone / company / domain): per row `exists` (same email or phone, same name at the same company, or a known business), `possible` (same name only), `new` or `invalid`, with the matching person and company, and totals |
| `create_people` | write | Create up to 500 people in one call. Rows already in the CRM are skipped (or, with `update_existing`, get their empty fields filled; nothing is overwritten); bad rows are reported and the rest still go in. `tags` for all of them, `dry_run` to preview |
| `update_person` | write | Change fields, primary email / phone, lifecycle, lead status, owner, do-not-contact, tags, custom fields |
| `merge_people` | write | Fold a duplicate into another person (irreversible) |
| `list_companies`, `get_company` | read | Accounts with people, deals and recent activity |
| `create_company`, `update_company` | write | Manage accounts |
| `list_pipelines`, `list_deals` | read | Stages and deals, with pipeline summary |
| `create_deal`, `update_deal` | write | Stage by name (`"Proposal sent"`, `"Won"`), amount, close date, contacts, lost reason |
| `log_activity` | write | Note / call / meeting on a person, company or deal |
| `list_tasks`, `create_task`, `update_task` | read / write | Follow-ups: open, today, overdue, done |
| `list_campaigns`, `get_campaign` | read | Campaigns and per-stage funnel; `include_bodies` adds each stage's text or HTML |
| `create_campaign` | write | Create a **draft** email or WhatsApp campaign with its stages (WhatsApp stage = Twilio template name or Content SID + template values). Optional `start_at` and `mailbox_ids` |
| `update_campaign` | write (**send** while active) | Name, description, daily limit, start time, mailboxes |
| `save_campaign_stage` | write (**send** while active) | Add a follow-up at the end of the sequence, or change a stage's subject, text / HTML or delay |
| `send_test_email` | **send** | Send a campaign stage, or a one-to-one email, to your own address with a [TEST] subject |
| `list_templates` | read | Saved templates on the Templates page (email and WhatsApp); filter by channel or text |
| `create_template`, `update_template` | write | Save / change a template: email subject + body, or WhatsApp Content SID (or Twilio template name) + values. Updates change only the fields given |
| `list_whatsapp_templates` | read | Twilio WhatsApp templates with sid, body and approval status (approved / pending / rejected...); filter by status |
| `create_whatsapp_template` | write | Create a draft template in Twilio (`{{1}}` variables + one example each); not yet seen by WhatsApp |
| `submit_whatsapp_template` | **send** | Send a draft to WhatsApp for approval (MARKETING or UTILITY). It can't be edited afterwards |
| `enroll_in_campaign` | write | Add people (ids or emails) to a sequence |
| `set_campaign_status` | **send** | Start / pause / archive a campaign |
| `list_conversations`, `get_conversation` | read | Inbox threads and messages; WhatsApp 24h window status |
| `send_message` | **send** | Email or WhatsApp a person now (respects opt-outs, do-not-contact, 24h rule). Optional `mailbox_id` picks the sending mailbox |
| `schedule_email` | **send** | One-to-one email at a set time; `only_if_no_reply` holds a follow-up back when the person writes first |
| `list_scheduled_emails` | read | What is waiting, sent, skipped, failed or cancelled; `draft`: written after an AI call, only you can approve it (Outbox) |
| `update_scheduled_email` | **send** | Change the time, text or conditions of an email that is still waiting |
| `cancel_scheduled_email` | write | Cancel one that is still waiting |
| `list_call_scripts` | read | Call scripts, and the team's own phones that may always be rung; `include_prompts` adds the original of every AI instruction |
| `save_call_script` | write | Create or change a call script; `prompts` changes the AI's instructions for it |
| `delete_call_script` | write | Delete a call script and its planned calls |
| `list_ai_conversations`, `get_ai_conversation` | read | What the AI agent and Claude said on calls and in tests: words, actions, outcome, reply time, the agent's instructions |
| `plan_ai_calls` | **send** | The AI agent phones one or more people (or your own phone), now or at a time. People who have not agreed yet wait on the list until you record their yes in the panel |
| `list_planned_calls` | read | Planned calls, what they wait for, how they went |
| `reschedule_planned_call` | **send** | Give a planned or waiting call another time |
| `cancel_planned_call` | write | Take a planned or waiting call off the list |
| `start_ai_call` | **send** | Ring somebody; Claude then talks. Returns the instructions for the call |
| `ai_call_turn` | **send** | Say something on the call and wait for the answer |
| `end_ai_call` | **send** | Say goodbye, hang up, store outcome and summary |
| `check_deliverability` | read | Spam check of a campaign stage, a scheduled email or any subject + body: sending domain (SPF, DKIM, DMARC, bounces) and content. Sends nothing |
| `send_inbox_test` | **send** | Send the same email to your own mailboxes (never to clients) to see where it lands |
| `get_inbox_test` | read | Per mailbox: inbox, a Gmail tab, spam, still on its way or not arrived, with the receiver's SPF / DKIM / DMARC results |
| `list_mailboxes` | read | Sending mailboxes with id, status, daily limit, today's limit (warm-up ramp), sent today and warm-up state (no passwords) |
| `list_warmup_messages` | read | The warm-up message library (new-thread messages and replies) with how often each was used |
| `create_warmup_messages` | write | Add warm-up messages (`[{kind, subject, body}]`, up to 200, no links). Nothing is sent now |
| `delete_warmup_messages` | write (destructive) | Delete warm-up messages by id, or all of them (optionally one kind) |

Prompts: **daily_briefing** (read-only morning summary) and **account_research** (look up an account,
log a summary note, propose a next step).

The server also gives Claude standing instructions: search before creating, prefer updates, log what it
did, never send or start campaigns unless you asked, and how the WhatsApp window works.

### Designed HTML emails and follow-ups

Any email body (`send_message`, `schedule_email`, campaign stages, templates) that starts with `<table>`, `<div>`,
`<html>` or `<!doctype html>` is sent as a designed email; a text version is added automatically.

| You want | Claude uses |
|---|---|
| One person, now | `send_message` |
| One person, later, or a follow-up if they don't answer | `schedule_email` (several calls for a series) |
| A sequence, or the same email to many people | `create_campaign` with stages, `enroll_in_campaign`, `set_campaign_status` |

* Scheduled one-to-one emails go out within about 30 seconds of their time. You chose the time, so the send window
  and daily limits of campaigns don't apply; *Pause all sending* does (they go out when you resume).
* Opt-outs, do-not-contact and the suppression list are checked when scheduling and again when sending.
* A temporary mail server problem is retried twice, 10 and 20 minutes later. A failed email shows its reason in the
  Outbox.
* Merge fields work in campaigns only. One-to-one emails need the final text; `{{...}}` is refused when scheduling.
* Times are UTC, or carry an offset (`2026-11-03T15:30+06:00`). Results repeat the time in the CRM's timezone.

### Reviewing and improving AI calls

"Read this week's AI calls and tell me where people hung up. Suggest a better opening." → `list_ai_conversations`,
`get_ai_conversation` (with `include_brief` when the agent said something odd), then `save_call_script` once you agree.
"Let the agent call Orla, Ben and Mary tomorrow at 10 with the website review." → `plan_ai_calls`. The agent does the
talking there; the section below is about calls on which Claude itself talks.

### Phone calls

Claude can hold a phone call: the server rings the number through Twilio, Twilio speaks Claude's sentences and writes
down the answers. "Call my phone with the website review script and pretend I am the owner of Acme Bakery."

* **Allow the tools first.** Claude's app may ask you to approve every tool use. During a call that leaves the person in
  silence, so set `ai_call_turn` and `end_ai_call` to *always allow*. The key needs `send`.
* **Who can be called**: your own phones (*Calls > When someone calls*) at any time, and people whose permission for
  phone calls is recorded (person page > Consent > Phone calls > grant), within the calling hours set on the AI agent page (on their clock).
  Claude cannot record that permission itself. Do-not-contact rules apply as everywhere.
* With `own_phone` and a `company_id` you play that customer. Claude knows the email address on file and confirms it
  instead of asking for it.
* One call at a time, at most the *Calls per day* set on the AI agent page (else `CLAUDE_CALLS_PER_DAY`) in 24 hours. Every call opens with "Hello, this is an AI assistant calling
  for ...", which Claude cannot change.
* **Expect pauses.** Claude thinks for some seconds before each answer. After about 7 seconds the person hears "One
  moment, please."; after about 27 the call ends with an apology. Keep the chat open until the call is over.
* An answering machine is hung up without a message. The conversation is under *Calls > AI agent* and the summary in the
  call log. The sound is not recorded.

### Deliverability

* The inbox test needs a second mailbox with IMAP. It may be *Disabled*, so nothing is ever sent from it. A mailbox
  on another domain (for example a free Gmail address) tells more than one inside your own company.
* The test sends the exact email, without a [TEST] mark: that would change the result. The unsubscribe link in it
  does nothing, and opens and clicks are not tracked.
* Nobody can see in which folder a client's copy landed: mail providers don't report it.

## 4. Safety model

* **Every request is authenticated** with an API key (HTTP: `Authorization: Bearer`); invalid, expired
  or revoked keys get `401`.
* **Permissions are checked per tool.** Without `send`, Claude cannot message anyone or start a
  campaign; the error tells it to ask you.
* **Business rules still apply**: opt-outs, do-not-contact, suppression list, WhatsApp window,
  duplicate protection - Claude goes through the same service layer as the panel.
* **Audit**: every change is recorded with actor "mcp: <key name>"; filter *Audit log* by *Claude*.
* Revoke a key at any time; it stops working immediately.
* Optional DNS-rebinding protection for the HTTP server: `MCP_ALLOWED_HOSTS=panel.example.com`.

## 5. Example requests

* "Daily briefing." → `crm_overview`, `list_tasks(overdue/today)`, `list_conversations(unread)`.
* "Who at Harcourt Hotel have we talked to and what's the status?" → `search`, `get_company`,
  `get_person`.
* "Danielle wants pricing: create a €9.5k deal at Proposal sent and remind me Friday 10:00 to follow up."
  → `create_deal`, `create_task`.
* "Add these three emails to the Ireland hospitality campaign." → `enroll_in_campaign`.
* "Refresh the warm-up messages: delete them all and write 30 new ones and 15 replies, casual, about
  everyday work." → `delete_warmup_messages(delete_all=true)`, `create_warmup_messages`.
* "Email Dana this HTML proposal tomorrow at 10:00 my time, and follow up after 3 and 7 days if there is no
  answer." → `send_test_email`, then `schedule_email` three times (needs `send`).
* "Add a third follow-up to the Ireland campaign with this design, 5 days after the last one." →
  `get_campaign(include_bodies=true)`, `save_campaign_stage`.
* "Will stage 1 of the Ireland campaign land in spam? Fix what you find." → `check_deliverability`,
  `save_campaign_stage`, then `send_inbox_test` and `get_inbox_test` (needs `send`).
* "Reply to Clare on WhatsApp: yes, the offer runs until Friday." → `get_conversation` (window check),
  `send_message` (needs `send`).

## 6. Troubleshooting

| Symptom | Fix |
|---|---|
| `401 unauthorized` | Wrong / revoked / expired key, or missing `Bearer ` prefix |
| "does not have the 'write' / 'send' permission" | Create a key with that permission |
| Claude Desktop shows no tools | Run the `docker compose ... exec` command from the config in a terminal; it must print nothing to stdout before MCP starts. Check `docker compose ps` |
| `curl localhost:8092/healthz` fails | `docker compose logs mcp` |
| Proxy returns 421 / host errors | Remove or correct `MCP_ALLOWED_HOSTS` |

For developers: tools are thin wrappers around `app/crm/actions.py`, which the REST API also uses.
Add a tool by adding an action there and a decorated function in `app/mcp_server.py`; cover it in
`tests/test_mcp.py`.

## Website checks

| Tool | Scope | What it does |
|---|---|---|
| `list_website_checks` | read | Websites with scores, best opportunities first; filter by problem or slow mobile speed |
| `get_website_report` | read | One company's problems with proof; quote only the confirmed ones |
| `run_website_check` | write | Queue a check (nothing is sent to the company) |
