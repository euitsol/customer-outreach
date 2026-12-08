# Reports

How many campaign emails went out, and how many were opened, answered, bounced or unsubscribed: per mailbox, per campaign and per day.

## What it is for

Answering questions like "how many emails did each mailbox send last week?", "which mailbox has the worst bounce rate?" or "how is this campaign doing from this mailbox?" without counting rows on the [Activity](/help/activity) page.

## How to use it

1. Open **Reports** in the menu. It starts with the last 30 days.
2. Choose the dates with **From** and **To**, or click **Today**, **Last 7 days**, **Last 30 days**, **This month** or **All time**.
3. Narrow it with **Mailbox** and **Campaign**. Leave Campaign on *All campaigns* to see a mailbox across every campaign; pick both to see one mailbox inside one campaign.
4. Read the tiles at the top for the totals, then the tables:
   * **By mailbox**: emails sent from each mailbox with its open, click, reply, bounce and unsubscribe counts. The small percentage next to a number is its share of the emails sent from that mailbox.
   * **By campaign** and **By day**: the same numbers split the other ways.
   * **Emails**: the individual emails behind the numbers. Use **Status (email list)** to show only one kind, for example every *Bounced* email from one mailbox.
5. Click a mailbox or campaign name in a table to filter the whole report to it.
6. **CSV** on each table downloads that table with the current filters.

## Good to know

* Each email counts once per outcome: three opens of the same email are one *Opened*.
* Numbers are counted on the day the thing happened. A reply today to an email sent last week counts as *Replied* today, so over a short period a rate can be above 100%. Use a longer period, or *All time*, for fair rates.
* A reply, bounce or unsubscribe belongs to the mailbox that sent the email it answers.
* **Mailbox not recorded** collects emails sent before mailboxes were tracked, or from a mailbox that was deleted since.
* **Failed** counts emails that could not be sent at least once; an email that failed and was sent later is in both columns.
* Days follow the time zone in [Sending settings](/help/settings).
* Only campaign emails are counted. One-to-one emails from the [Inbox](/help/inbox), WhatsApp messages and warm-up emails are not; see [Activity](/help/activity) for those.
* *Opened* and *Clicked* depend on tracking and are approximate.
