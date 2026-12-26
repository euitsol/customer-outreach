# Campaigns

Automatic email sequences sent to the people enrolled in them.

## Creating a campaign

1. Click **New campaign** and give it a name.
2. Open the **Sequence** tab and write each stage.
    * Stage 1 needs a subject. Later stages can leave it empty to reply in the same thread ("Re: ...").
    * Set the **wait** before each follow-up (days and hours).
    * Click a merge-field chip to insert it. `{{first_name|there}}` uses "there" when the first name is empty. Available: name, company, job title, email, phone, company website and domain, your custom fields and any imported column.
    * For a **designed email** (logo, images, buttons), paste its HTML as the body. It must start with `<table>`, `<div>`, `<html>` or `<!doctype html>`; anything else is sent as plain text. Merge fields work, a text version is added automatically, and the signature from Settings is left out. The unsubscribe footer stays.
    * **Preview** with a real person and **send a test** to yourself.
3. **Enroll people**: import a sheet into the campaign ([Import](/help/import)), select people on [People](/help/people) and click *Enroll*, or use *Enroll someone*.
4. **Settings** tab (optional): start date and time, its own daily limit, delays, which mailboxes to send from ([Mailboxes](/help/mailboxes)), sender name, reply-to, tracking on or off.
5. Click **Start campaign**. The worker sends within your limits and send window.

> Nothing is sent while a campaign is a draft or paused.

## What stops an enrollment automatically

A reply (any channel), an unsubscribe, a bounce, "needs verification", paused sending, the person's do-not-contact switch, or the address being on the [Do not contact](/help/suppression) list.

## WhatsApp campaigns

Choose **WhatsApp** as the channel when you create a campaign (it can't be changed later). Each stage sends one approved template instead of an email:

* **Twilio Content SID**: the `HX...` id of a template approved in Twilio ([Templates](/help/templates)).
* **Template values**: what goes into the template's `{{1}}`, `{{2}}`... placeholders, separated by `|`, for example `{{first_name|there}} | {{company}}`. An empty value is sent as `-`.

Enroll people from the [People](/help/people) list (select people, *Add to campaign*): they need a phone number in international format; people who opted out of WhatsApp, are do-not-contact or are on the block list are skipped. Sends are paced a few seconds apart and capped per day (`TWILIO_DAILY_LIMIT`, default 250). A reply stops the sequence; a read receipt counts as an *opened*. Messages also appear in the person's WhatsApp thread in the [Inbox](/help/inbox). All WhatsApp messages to one person share a single thread, so keep campaigns short (one message and at most one follow-up), and note that a person who just received a message from another WhatsApp campaign waits (7 days by default) before the next campaign messages them.

## Overview tab

A funnel per stage: sent, opened, clicked, replied, failed and waiting. Buttons let you retry failures, send a stage now, or cancel queued sends.

## Per-person changes

Open a person's enrollment ([Enrollments](/help/enrollments)) to change a stage's subject, text or send date for just that person, send a stage now, skip it, re-open it or restart the sequence.

## Good to know

* Campaign statuses: draft, active, paused, archived. Starting, pausing and archiving reach real people, so an API key needs the `send` permission to do them ([API keys & Claude](/help/api-keys)).
* Check scheduled and failed emails in the [Outbox](/help/outbox) and all events in [Email activity](/help/activity).
* Global limits and the send window are in [Sending settings](/help/settings).
* **Verify pending numbers** (WhatsApp campaigns, header button): queues every still-pending number in the campaign for a Twilio Lookup check; the worker works through them. Verified and blocked people are skipped, so only pending numbers are affected (and billed, when the paid line-type check is on).
