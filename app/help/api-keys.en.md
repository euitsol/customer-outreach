# API keys & Claude

Let Claude and other tools work with your CRM safely.

## What it is for

You can connect Claude (Claude Desktop, Claude Code or claude.ai) to the CRM. Claude can then search, read and update records, log notes, create tasks and deals, enroll people in campaigns and, only if you allow it, send messages. Ask it things like:

* "Give me my CRM briefing for today."
* "Who replied to the Ireland campaign this week, and what do they want?"
* "Create a deal for Sprout & Co, €18k, stage Qualified, and a task to send the proposal Friday."
* "Here is a list of 200 contacts. Tell me which are already in the CRM, then add the new ones with the tag expo." Claude checks the whole list in one go (by email, phone, name, business name or website) and adds up to 500 people per step.
* "Email Dana this HTML proposal tomorrow at 10:00, and follow up after 3 and 7 days if there is no answer." Claude can send plain or designed HTML emails now or at a set time, and send you a test first. What is waiting is in the [Outbox](/help/outbox), where you can cancel it.
* "Will this email land in spam?" Claude checks the text and your domain, says what to fix and, if you allow sending, tests it in your own mailboxes ([Outbox](/help/outbox)).
* "Add a follow-up with this design to the Ireland campaign, 5 days after the last email." Claude can add and change campaign stages, the start time and the mailboxes ([Campaigns](/help/campaigns)).

## Creating a key

1. Go to *Workspace > Users & API keys > API keys & Claude* and click **Create a key**.
2. Name it and choose its permissions:

| Permission | Lets the key... |
|---|---|
| `read` | search and view people, companies, deals, tasks, campaigns, conversations |
| `write` | create and update people, companies, deals, tasks; log notes; merge people; enroll in campaigns |
| `send` | email people now or at a set time, WhatsApp people, change a running campaign, start, pause or archive campaigns, submit WhatsApp templates for approval: things that reach real people |

3. Optionally set **Expires after (days)**.
4. **Copy the key now. It is shown only once.**

## Good to know

* Start with `read` + `write`. Add `send` only to a key that should send messages.
* Keys can be revoked at any time; *Last used* shows activity.
* Everything Claude changes appears in the [audit log](/help/audit) as "Claude".
* Connection steps for each Claude app are on the page itself and on [Integrations](/help/integrations).
