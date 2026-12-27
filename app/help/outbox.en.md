# Outbox

Scheduled, queued and failed campaign emails.

## What it is for

The outbox shows what is waiting to be sent and what went wrong. Open it when you want to know "did that email go out?".

## Tabs

* **Upcoming**: emails scheduled for later.
* **Queued**: emails you asked to send now; the worker picks them up first.
* **Failed**: emails that could not be delivered, with the error.

Filter by search text, campaign and stage.

**One-to-one emails with a send time** are listed above the campaign emails when there are any. These are emails you asked Claude to send later ([API keys & Claude](/help/api-keys)). You see who gets it, when, and whether it is held back if the person replies first (*only if they haven't replied*). Click **Cancel** to stop one. Emails that failed or were held back stay in the list for a week, with the reason. They go out at the exact time you chose: the send window and daily limits are for campaigns, but *Pause all sending* stops them too.

## Emails waiting for your approval

After a call, the [AI agent](/help/call-agent) writes the email it promised. It is shown at the top as **Waiting for your approval**, and the number next to *Outbox* in the menu tells you how many there are. Nothing is sent before you approve it.

* **Approve and send**: the email goes out as it is in the box now, within about a minute.
* **Save changes**: keep your changes and decide later.
* **Discard**: it is not sent.

The person was told to expect an email, so don't leave it too long.

## Actions

Tick rows, then:

* **Retry**: put failed emails back in the queue (not for bounced or unsubscribed people).
* **Cancel**: take queued emails out of the queue.
* **Skip**: skip that stage for those people.

Click a message to see exactly what was sent or will be sent.

## Will it land in spam?

Click **Check deliverability** at the top, or **Spam check** on a campaign stage, a campaign email or a scheduled email. Choose a campaign and stage, or paste any email, and click **Check**. Nothing is sent.

* **The email**: subject, wording, links, pictures, size and unsubscribe link.
* **The sending domain**: SPF, DKIM and DMARC (records that prove the email is really yours) and recent bounces.

**Fix** means solve it before sending, **Improve** means it would help, **Unknown** means it could not be checked right now. Each line says what to do. The records are added where your domain is managed.

**Inbox test** shows where the email really lands. It sends the same email to your own mailboxes, never to clients, and shows *Inbox*, a Gmail tab such as *Promotions*, or *Spam* for each. You need a second mailbox with IMAP under [Mailboxes](/help/mailboxes). A free Gmail address set to **Disabled** works well: nothing is ever sent from it. A mailbox in your own company says little, because providers trust mail inside one company.

No tool can show which folder a client's copy went to, because mail providers don't tell. Use the test as a sign, together with replies and bounces in [Reports](/help/reports).

## If nothing is being sent

1. On the [Dashboard](/help/dashboard) *System* box: is sending switched off, is SMTP configured, is the worker alive?
2. Is the campaign **active**? Is it outside the send window or over the daily limit ([Sending settings](/help/settings))?
3. Is the person replied, unsubscribed, bounced, needs verification, paused or do-not-contact? The enrollment page says why ([Enrollments](/help/enrollments)).

## Why is something still waiting?

The banner above **Scheduled** shows today's sends against the daily limit, each mailbox's sent / limit, and any reason sending is held (paused, outside the send window, a limit reached). Emails that were due yesterday are simply due now: the worker sends them oldest first as the limits allow, so you never need to reschedule them. A campaign with no mailbox ticked sends only from the default mailbox; tick more under the campaign's Settings > Send from.

## Good to know

Failures retry automatically a few times. After that, use **Retry**. The number of attempts and the pause between them are set in [Sending settings](/help/settings).

* **WhatsApp campaigns** appear here too, marked *WhatsApp*, with the filter **Channel**. The *Sent from* column shows your WhatsApp number. A WhatsApp message that Twilio could not deliver (for example the number is not on WhatsApp) moves to **Failed** with the reason; it is not retried automatically. If the reason is that the number cannot receive WhatsApp (error 63024), the number is also blocked for all campaigns, the person is tagged `whatsapp-invalid` and the enrollment counts as bounced; remove the entry under [Do not contact](/help/suppression) and the tag if the number was corrected.
* **Sent from** column (email): the mailbox each email goes out from (chosen for that email, the same as the person's earlier email, or the campaign's automatic rotation).
