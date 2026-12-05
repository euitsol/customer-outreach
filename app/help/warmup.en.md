# Warm-up

Get new mailboxes trusted by Gmail and Outlook: raise each mailbox's daily volume slowly, and send a few personal emails a day to your own addresses that your team reads and answers.

## Why warm up

A brand-new mailbox or domain has no sending history. If it suddenly sends a lot of cold email, providers put it in spam. Warm-up builds a good history first:

* **Volume ramp**: the mailbox starts with a small daily limit that grows every day until it reaches a target.
* **Warm-up emails**: every day the mailbox writes a few short, normal emails to your team's own inboxes (the *seed addresses*). Your team opens them, answers some, and rescues any that land in spam. Real people reading and answering is the strongest signal there is.

## Seed addresses

Under **Seed addresses**, add the inboxes your team actually reads (Gmail, Outlook...), one per line: `anna@gmail.com` or `Anna Byrne <anna@gmail.com>`. The name is used in the greeting. Your own sending mailboxes can't be seed addresses.

*Pause* stops sending to an address for now; the bin removes it.

## Switching it on for a mailbox

Click **Set up** on the mailbox row:

* **Volume ramp**: choose the start date, the starting limit (emails on day 1), the daily increase and the target. Example: start 10, +2 a day, target 40 = 40 a day after 15 days.
* **Send warm-up emails to the seed addresses**: tick it to start the daily warm-up emails.

You can use either one or both. A new mailbox should use both.

## How the ramp works

* Today's limit = starting limit + daily increase × days since the start date, never above the target.
* **What counts**: campaign emails and one-to-one emails (Inbox, person page, API, Claude). Warm-up emails are extra: they never use up the limit and are never held back by it.
* When the mailbox is full, campaigns wait for tomorrow or use another mailbox. One-to-one emails are never blocked.
* If the mailbox also has a fixed daily limit on the [Mailboxes](/help/mailboxes) tab, the lower of the two applies.

## How the warm-up emails work

* Each day every mailbox picks a **random number** between the minimum and maximum in **Settings** and sends them at **random times** between the warm-up hours.
* Most go to **one** seed address; now and then one goes to **several at once** (chance and maximum in **Settings**), greeting them with "Hi all".
* The text comes from your **message library** (below), or from built-in messages while the library is empty.
* They are plain personal emails: no tracking, no links, no unsubscribe footer.
* When someone in your team **answers**, the reply checker sees it (the mailbox needs IMAP) and the mailbox may write back in the same thread, after a natural delay and only during the warm-up hours. The chance and the longest thread are set in **Settings**.
* Warm-up emails and the answers never appear in the Inbox, People, the timeline or campaign statistics.

## Is it running?

The line at the top of the page says what the warm-up worker is doing, checked every minute: *Running* (with how many emails are still scheduled today), *Before / After the warm-up hours*, *Weekend* (when **Weekdays only** is on), *Waiting* (no seed address, or no mailbox with warm-up emails on) or *Paused* (**Pause all sending**). If it says the worker is not running, restart the `worker` container.

Changing the number per day, the hours, **Weekdays only** or the recipient settings plans today again straight away. **Plan today again** does the same by hand: emails not sent yet are replaced by a new random plan for the rest of today (emails already sent today are taken off the new number; answers to seeds stay).

## Message library

Under **Message library** you write the warm-up messages yourself; the mailbox picks one at random each time, favouring the ones used least.

* **New** messages start a thread and need a subject. **Reply** messages are used when the mailbox answers a seed (the subject becomes "Re: ...").
* Fields: `{{first_name}}` (the seed's first name, or "all" for a group email), `{{sender_first_name}}` and `{{sender_name}}` (the mailbox's person). A fallback works too: `{{first_name|there}}`.
* Keep them short and normal, like emails between colleagues. Links are refused.
* The bin deletes one message; **Delete all** (or all new / all replies) empties the library. Emails already scheduled keep their text.
* Refresh the library every few weeks so the same sentences don't keep repeating. **Claude** can do it over MCP: "delete all warm-up messages and write 30 new ones and 15 replies" (`delete_warmup_messages`, `create_warmup_messages`).

## What your team should do

1. Open every warm-up email.
2. Answer some of them, not all, in your own words.
3. Star a few, and move any that land in **Spam** or **Promotions** to the main inbox.
4. Don't delete them straight away.

## Automatic slow-down

Once a day the CRM checks every mailbox with a ramp. If over the last 7 days its campaign emails bounced or were unsubscribed from too often (rates set in **Settings**, and only after a minimum number of emails), the ramp loses a few days of growth. The mailbox row shows a note and the [Audit log](/help/audit) records it (action `warmup_slowdown`).

## Settings

| Setting | Meaning |
|---|---|
| **Per mailbox per day** | Range for the random daily number of warm-up emails |
| **From / Until** | Warm-up hours, in your timezone |
| **Weekdays only** | No warm-up emails on Saturday and Sunday |
| **Answer a reply** | Chance (%) that the mailbox writes back when a seed address answers |
| **Longest thread** | The mailbox stops answering once a thread has this many emails |
| **Several recipients** | Chance (%) that a warm-up email goes to more than one seed address (0 = always one) |
| **Most recipients on one email** | Upper limit for a group email |
| **Ramp defaults** | Values filled in when you switch on a mailbox's ramp |
| **Automatic slow-down** | Bounce and unsubscribe rates that slow a mailbox down, the minimum number of emails, and how many days of growth are taken back |

**Pause all sending** in [Sending settings](/help/settings) also pauses warm-up.

## The tables

* **Mailboxes**: ramp day and today's limit, everything sent today, warm-up emails sent and still to go today, and the last 7 days (warm-up emails sent, replies in, answers sent).
* **Message library**: your messages, their kind and how often each was used.
* **Recent warm-up emails**: the last 60, both ways, with every seed address on the email, with their status: *Scheduled*, *Sent*, *Reply in*, *Skipped* (with the reason) or *Failed*.
