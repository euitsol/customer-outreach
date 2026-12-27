# Operations: install, configure, deploy, back up

## Services

| Container | Command | Job |
|---|---|---|
| `db` | Postgres 16 | All data (volume `pgdata`) |
| `web` | `gunicorn app.web:app` on `127.0.0.1:8091` | Panel, REST API (`/api/v1`), tracking (`/t/...`), WhatsApp webhooks (`/webhooks/twilio/...`) |
| `worker` | `python -m app.worker` | Sends campaign emails: due stages, retries, pacing, daily limit, send window |
| `reply_checker` | `python -m app.reply_checker` | Reads the IMAP inbox: replies (stop sequences, log to inbox) and bounces |
| `mcp` | `python -m app.mcp_server` on `127.0.0.1:8092` | MCP server for Claude |
| `caller` | `python -m app.caller` on `127.0.0.1:8093` | AI calling agent: sound between the browser and Google Gemini Live |

Every Python container runs `init_db()` at start-up: schema migrations (serialised by a Postgres
advisory lock, so exactly one container migrates) and default rows.

## Environment variables (`.env`)

| Variable | Required | Meaning |
|---|---|---|
| `POSTGRES_PASSWORD`, `DATABASE_URL` | yes | Database (`postgresql+psycopg2://mailcampaign:PASS@db:5432/mailcampaign`) |
| `ADMIN_USER`, `ADMIN_PASSWORD` | yes | Built-in admin login (personal users are added in the panel) |
| `SECRET_KEY` | recommended | Session signing key (long random string) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | for email | Outgoing mail (587 STARTTLS or 465 SSL). Becomes the "Default mailbox"; more mailboxes are added in the panel (Workspace > Mailboxes) and need no `.env` change |
| `SENDER_NAME`, `SENDER_EMAIL` | for email | From header |
| `IMAP_HOST`, `IMAP_PORT`, `IMAP_USER`, `IMAP_PASSWORD` | for replies | Inbox of the default mailbox, watched for replies and bounces (other mailboxes have their own IMAP settings in the panel) |
| `TRACK_BASE_URL` | yes | Public HTTPS URL for tracking pixels, links, unsubscribe and webhooks |
| `PUBLIC_BASE_URL` | no | Panel URL shown in instructions (defaults to `TRACK_BASE_URL`) |
| `TIMEZONE` | no | Default timezone for sending windows and display (`Europe/Dublin`) |
| `MIN_DELAY_SECONDS`, `MAX_DELAY_SECONDS`, `MAX_PER_DAY`, `CHECK_INTERVAL_SECONDS` | no | Defaults only; edited live in *Sending settings* |
| `DEFAULT_PHONE_REGION` | no | Country for phone numbers without `+` (ISO code, default `IE`) |
| `DEFAULT_CURRENCY` | no | Deal currency (default `EUR`) |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` | for WhatsApp | Twilio credentials; the token also verifies webhook signatures (unsigned webhooks are rejected) |
| `TWILIO_WHATSAPP_FROM` | for WhatsApp | Your WhatsApp sender, `whatsapp:+14155238886` |
| `TWILIO_DAILY_LIMIT` | no | WhatsApp campaign messages per day (default 250, the starting Meta tier; raise it when Meta raises your tier) |
| `TWILIO_LOOKUP_DAILY_LIMIT` | no | Starting value for how many new phone numbers are checked per day with Twilio Lookup v2 (default 50, 0 = off). Change it any time under Settings > WhatsApp number check, or run `python -m app.manage check-phones [--limit N]` now |
| `TWILIO_LOOKUP_PAID` | no | Starting value for the paid line-type check (about $0.008 per number; blocks landlines / toll-free as `no-whatsapp`). Also a Settings checkbox. Neither check tells whether a number is on WhatsApp |
| `TWILIO_COOLDOWN_DAYS` | no | Days a person waits between messages from two different WhatsApp campaigns (default 7, 0 = off). Follow-up stages of the same campaign are not delayed |
| `TWILIO_MESSAGING_SERVICE_SID` | no | Send through a Messaging Service (`MG...`) instead of the single sender |
| `TWILIO_VOICE_FROM` | no | Caller ID for the Calls page: a voice-capable Twilio number, `+18175550123`. Defaults to the number in `TWILIO_WHATSAPP_FROM` |
| `TWILIO_API_KEY_SID`, `TWILIO_API_KEY_SECRET`, `TWILIO_TWIML_APP_SID` | for calls | API key that signs the softphone's access tokens and the TwiML App Twilio asks for call instructions. Created and printed by `python tools/twilio_voice_setup.py` |
| `GEMINI_API_KEY` | for the AI agent | Google AI Studio key; empty = the AI agent page only lets you write scripts |
| `GEMINI_LIVE_MODEL` | no | Default `gemini-live-1` |
| `RECORDING_DAYS` | no | Recordings of AI phone calls (volume `recordings`, `/data/recordings` in web and caller) are deleted after this many days (default 30) |
| `CALL_AGENT_MAX_SESSIONS` | no | Test conversations at the same time (default 3) |
| `TWILIO_LOW_BALANCE` | no | The AI agent page warns when the Twilio balance is below this (default 10, in the account's currency) |
| `CLAUDE_CALLS_PER_DAY` | no | Phone calls an AI may place in 24 hours, the agent and Claude together (default 20), until it is set on the AI agent page (*Calling hours*) |
| `CALL_AGENT_WS_URL` | no | WebSocket address for browsers when it is not `wss://<panel host>/agent-audio` |
| `MCP_HOST`, `MCP_PORT` | no | MCP bind address (`0.0.0.0:8092` inside the container) |
| `MCP_ALLOWED_HOSTS` | no | Comma separated Host values for DNS-rebinding protection |

## Install (fresh server)

```bash
git clone <repo> && cd customer-outreach
cp .env.example .env && nano .env          # fill in the table above
docker compose up -d --build
docker compose exec web python -m app.manage create-user you@example.com --name "You"
```

Point your reverse proxy at `127.0.0.1:8091` (panel + `TRACK_BASE_URL` domain) and send `/mcp` to
`127.0.0.1:8092` and `/agent-audio` (a WebSocket) to `127.0.0.1:8093` (example: `Caddyfile`).

## Local development / testing

```bash
docker compose up -d --build                                                   # real SMTP from .env
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build # Mailtrap sandbox, no IMAP
```
`.env.mailtrap` (git-ignored) holds the Mailtrap SMTP credentials and `TRACK_BASE_URL=http://localhost:8091`.

Tests: `python -m pytest` (SQLite) or `TEST_DATABASE_URL=<empty postgres db> python -m pytest`.

## Deploy

`./deploy.sh` (on the VPS):

1. `git reset --hard origin/main`
2. `docker compose build`
3. **dumps the database** to `backups/pre-deploy-<date>-<commit>.sql.gz` (keeps the last 10; aborts the
   deploy if the dump fails)
4. `docker compose up -d` - containers restart; the first one migrates the schema
5. waits for `/healthz`, prints applied migrations, checks the MCP server

## Migrations

```bash
docker compose exec web python -m app.manage status     # row counts + applied migrations
docker compose exec web python -m app.manage flag-invalid-whatsapp   # block + tag numbers whose WhatsApp delivery failed (safe to re-run)
docker compose exec web python -m app.manage backfill-whatsapp-status [--dry-run]   # tag every number from past results: blocked / verified / pending (safe to re-run)
```
Migrations are automatic and versioned (`schema_migrations`). Details and how to write one:
[DATABASE.md](DATABASE.md#migrations).

Upgrading from the pre-CRM version (contacts table) happens on the first start of this version:
`contacts` becomes `enrollments`, every distinct email becomes a person, company names become
companies (with website domains), phone numbers become E.164, notes become timeline notes, tags move to
people, unsubscribes become email opt-outs, bounces mark the address. Sent history, custom texts and
follow-up dates are kept. It was rehearsed on a copy of a production-shaped database.

## Backup & restore

```bash
# backup now
docker compose exec -T db pg_dump -U mailcampaign mailcampaign | gzip > backups/manual-$(date +%F).sql.gz

# restore into a fresh database (stops writes first)
docker compose stop web worker reply_checker mcp
docker compose exec -T db dropdb -U mailcampaign mailcampaign
docker compose exec -T db createdb -U mailcampaign mailcampaign
gunzip -c backups/<file>.sql.gz | docker compose exec -T db psql -U mailcampaign mailcampaign
docker compose up -d
```
Restoring an older backup is fine: the containers migrate it forward on start.

## WhatsApp

1. In the [Twilio Console](https://console.twilio.com) copy the **Account SID** and **Auth Token**
   (Dashboard > Account Info) and your WhatsApp sender number (Messaging > Senders > WhatsApp senders).
2. In `.env`: `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM=whatsapp:+...`. Redeploy.
3. On the sender (or its Messaging Service) set **Incoming messages** to
   `https://<TRACK_BASE_URL host>/webhooks/twilio/whatsapp` (HTTP POST). Delivery callbacks use
   `/webhooks/twilio/status`, passed with every message, so nothing to configure there.
4. *Workspace > Integrations*: send a test to your phone (sandbox: join it first); reply and the
   message appears in the Inbox.
   Also set the sender's **Fallback URL** to the same address (retries are safe: duplicates are ignored) and its
   **Status callback URL** to `https://<TRACK_BASE_URL host>/webhooks/twilio/status` (messages sent by the app
   already carry it, this covers anything sent from elsewhere).
5. Create templates in Twilio's Content Template Builder, get them approved, and register each Content
   SID (`HX...`) in *Templates* (channel WhatsApp) to use them outside the 24-hour window. Template
   placeholders `{{1}}`, `{{2}}` are filled from "template values".

Attachments sent over WhatsApp are stored in the database (`media_files`, so they are in every backup) and
Twilio downloads them from `https://<TRACK_BASE_URL host>/t/m/<token>/<name>`: that path must stay public, like
the other `/t/` links. If a reverse proxy limits upload size, allow at least 16 MB (nginx:
`client_max_body_size 20m;`). Files people send are fetched from Twilio when someone opens the thread.

Webhooks are verified with Twilio's `X-Twilio-Signature` and stored in `webhook_events` (unique per
message/status), so retries never create duplicates. A reply of STOP / UNSUBSCRIBE / CANCEL / END / QUIT
revokes the person's WhatsApp consent.

Mailbox warm-up runs in a third thread of the `worker` container (once a minute: slow-down check, daily
plan, due warm-up emails). It obeys **Pause all sending**; log lines are `warm-up sent <mailbox> -> <seeds>`,
`warm-up FAILED ...` and `warm-up: <mailbox> slowed down ...`. Seed answers are read by `reply_checker`
(the mailbox needs IMAP).

One-to-one emails with a send time (scheduled by Claude) go out from a fourth thread of the `worker` container,
every 30 seconds. It obeys **Pause all sending**, not the send window or daily limits; log lines are
`scheduled email <id>: sent` / `skipped` / `failed - <reason>`.

WhatsApp campaigns are sent by a second loop inside the `worker` container (same send window and pause switch
as email; its own daily cap `TWILIO_DAILY_LIMIT`; status line `wa_worker_status` in settings; log lines are the
same `sent [campaign / stage] +353...` format). *Integrations > Recent webhook deliveries* shows failures.

## Voice calls

The Calls page is a softphone: the browser talks to Twilio over WebRTC (Twilio Voice JavaScript SDK, vendored
in `static/vendor/`), and Twilio rings the number with your Twilio number as caller ID. It reuses
`TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN`.

1. Have a Twilio number that can make **voice** calls (Phone Numbers > Manage > Active numbers, Voice ticked).
   The WhatsApp sandbox number will not do. If it is the number in `TWILIO_WHATSAPP_FROM`, leave
   `TWILIO_VOICE_FROM` empty (that number is used); otherwise put it in `.env` as `TWILIO_VOICE_FROM`.
2. Run `docker compose exec web python tools/twilio_voice_setup.py`. It creates a TwiML App whose Voice URL
   is `https://<TRACK_BASE_URL host>/webhooks/twilio/voice` and an API key, and prints
   `TWILIO_API_KEY_SID`, `TWILIO_API_KEY_SECRET`, `TWILIO_TWIML_APP_SID` for `.env` (the secret is shown once).
   Running it again re-points the existing TwiML App and keeps a key that is already in `.env`.
3. Redeploy. *Workspace > Integrations* shows **Voice calls: Connected**.
4. In Twilio, Voice > Settings > Geo permissions: tick the countries to call. A trial account can only call
   verified numbers.
5. Serve the panel over **https** (browsers refuse the microphone otherwise) and let WebRTC out: UDP
   10000-60000 to Twilio's media ranges, or TCP/TLS 443 as the fallback.

Incoming calls: the same script sets the number's "A call comes in" URL to
`https://<TRACK_BASE_URL host>/webhooks/twilio/voice/incoming` and its status callback to
`/webhooks/twilio/voice/status` (voice only; WhatsApp and SMS settings stay as they are). A call is logged in
`calls` (`direction` in) and answered with a `<Dial>` that rings every active user's browser identity
(`admin`, `user_<id>`) plus the phones saved under *Calls > When someone calls*, ten targets at most, for
`voice_ring_seconds`. A browser rings only while the panel is open in a tab (`static/phone.js` registers the
Twilio device on every page). Forwarded legs to your phones are billed by Twilio.

How an outgoing call runs: `POST /calls/start` checks the number and the do-not-contact rules and writes a `calls` row;
the browser then connects with that row's id; Twilio posts to `/webhooks/twilio/voice` and gets a `<Dial>`
only for a row that is waiting and whose number matches; progress and the final result arrive at
`/webhooks/twilio/voice/status`. Both webhooks are verified with `X-Twilio-Signature`. Calls are not recorded.
Each call is billed by Twilio as a browser leg plus a phone leg.

## AI calling agent (`caller` container)

People test the agent under *Calls > AI agent* by talking to it in the browser, without Twilio. From the same page it can
phone: Twilio rings, and streams the sound to `/agent-audio`, so the rule below is needed for both. Calls also need the
Twilio settings of the Calls page.

1. Get a key at [Google AI Studio](https://aistudio.google.com) and put it in `.env` as `GEMINI_API_KEY`. Recreate
   the containers: `docker compose up -d --build`.
2. Publish the WebSocket on the panel's own https address.

   **CyberPanel / OpenLiteSpeed**: on the server, as root, once (after `./deploy.sh`):
   ```bash
   sudo bash tools/openlitespeed_agent_audio.sh
   ```
   It adds the rule to the website's `vhost.conf`, restarts OpenLiteSpeed, tests the connection and puts the old file
   back when it fails. CyberPanel can rewrite that file: run it again if the agent stops connecting.

   **Caddy**: see `Caddyfile`. **nginx**:

   ```nginx
   location = /agent-audio {
       proxy_pass http://127.0.0.1:8093;
       proxy_http_version 1.1;
       proxy_set_header Upgrade $http_upgrade;
       proxy_set_header Connection "upgrade";
       proxy_read_timeout 900s;
   }
   ```
   On your own computer (`http://localhost:8091`) no proxy is needed: the browser uses port 8093 directly.
3. Check: `curl 127.0.0.1:8093/healthz`, logs `docker compose logs -f caller` (one line per test).

Google's free tier has low daily limits and lets Google use what is said, and its terms do not allow it for users in the
EEA, UK or Switzerland. Turn on billing for the Google project before customers ever talk to the agent.
"Could not reach the AI agent service" on the page means the proxy rule is missing or the container is down.

A phone call logs `ai agent call <id>: ended (first word after 0.9 s)`: how long the person waited after picking up. When a
conversation says that the call was answered but its sound did not arrive, Twilio could not open
`wss://<TRACK_BASE_URL host>/agent-audio` (Twilio Console > Monitor > Errors has the reason). Twilio bills the call and Media
Streams per minute, Google the conversation. `CLAUDE_CALLS_PER_DAY` counts these calls too.

Planned calls are placed by a thread of the `worker` container (log: `planned call <id>: called` / `skipped - <reason>`), and
missing website reports are made by `site_checker`: both must run. Emails after calls are drafts until approved in the Outbox, then go
out as scheduled emails; the `caller` log says `email written` or `standard email kept: <reason>` (text model: `GEMINI_TEXT_MODEL`).

**Caller ID.** All calls use one number: `TWILIO_VOICE_FROM`, or the WhatsApp sender's number when that is empty (*Integrations*
shows it). Calls to another country may show a different number on the phone: carriers can replace a foreign caller ID, and
Twilio cannot guarantee it. A Twilio number of the destination country is shown most reliably.

### Phone calls by Claude (MCP)

Uses the same Twilio settings as the Calls page and the ordinary https webhooks (`/webhooks/twilio/voice/ai/...`); it
needs neither Gemini nor the WebSocket rule. Twilio speaks and listens, Claude decides what to say. On top of the
phone call Twilio bills speech recognition per answer, text to speech per 100 characters and answering machine
detection per call. Who may be called and what Claude can do: [MCP.md](MCP.md#phone-calls).

## Monitoring & troubleshooting

* Dashboard *System* card: sending switch, worker heartbeat, SMTP, IMAP, WhatsApp.
* `docker compose logs -f worker` - each send: `sent [campaign / stage] email` or `FAILED ...`.
* `docker compose logs -f reply_checker` - replies and bounces detected.
* `curl 127.0.0.1:8091/healthz`, `curl 127.0.0.1:8092/healthz`, `curl 127.0.0.1:8093/healthz`.
* *Workspace > Audit log* - who changed what (users, API keys, Claude, imports).

| Problem | Check |
|---|---|
| Worker "SMTP problem, pausing 5 min" | SMTP credentials / provider limits; `Sending settings > SMTP test` |
| Nothing sends | sending paused? campaign active? send window? daily limit reached? |
| Replies not detected | IMAP settings of the mailbox that sent the email (Workspace > Mailboxes shows the last check per mailbox); the reply must come from a known address or quote a sent Message-ID |
| Webhook 403 | `TWILIO_AUTH_TOKEN` wrong, or `TRACK_BASE_URL` differs from the URL set in Twilio (the signature covers the exact URL) |
| Web won't start after deploy | `docker compose logs web` - a failed migration is rolled back and logged; restore the pre-deploy backup if needed |

## Scaling notes

The schema and indexes are designed to stay fast into the hundreds of thousands of people on one small
VPS (not load-tested yet; the tests cover correctness, not volume). When you outgrow it see
[DATABASE.md](DATABASE.md#scalability-notes): partition `events` / `audit_log`, run several workers
with `SKIP LOCKED`, add read replicas for reporting.

## Website checks (`site_checker` container)

Built from `Dockerfile.checker` (the app plus headless Chromium). `docker compose up -d --build` starts it.

* `PAGESPEED_API_KEY` in `.env`: free key from Google Cloud (enable "PageSpeed Insights API"). Without it,
  speed checks are skipped and caught up automatically once the key is added.
* `SITE_CHECK_THREADS` (default 2): checks at once. The container is limited to 2 GB of memory.
* It only gets the settings it needs, not the whole `.env`, because it opens strangers' websites. It refuses
  private and internal addresses, including through redirects. Chromium runs as an unprivileged user without
  its own sandbox, so keep the image rebuilt for browser updates.
* Logs: `docker compose logs -f site_checker`.
