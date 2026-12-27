"""Deliverability of one email: check it before sending (app.spamcheck), and measure where it lands by sending it to
our own mailboxes and looking in their folders over IMAP.

Where an email landed at a client can't be known: no mail provider reports it. A test needs no table of its own: the
audit entry written when it is sent holds the Message-IDs, and the result is read from the mailboxes each time."""
import email as email_lib
import imaplib
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import func

from app import mailboxes, mailer, merge, spamcheck
from app.clock import utcnow
from app.crm import audit, normalize
from app.models import AuditLog, Campaign, Enrollment, Mailbox, Message, ScheduledEmail

ENTITY = "inbox_test"
MAX_RECEIVERS = 8
GIVE_UP = timedelta(minutes=10)                      # after this an email that isn't there counts as not arrived
SPAM_NAMES = {"spam", "junk", "junk e-mail", "junk email", "bulk", "bulk mail"}
GMAIL_TABS = ("promotions", "social", "updates", "forums")


class NotFound(LookupError):
    pass


# ---------------------------------------------------------------------- which email

def _campaign_email(session, camp, enrollment, step, message, s, mailbox_id):
    from app.sender import render_for, tracking_opts
    from app.services import campaign_vars, steps_of
    if camp.channel == "whatsapp":
        raise ValueError("This is a WhatsApp message: the check is for emails.")
    steps = steps_of(session, camp.id)
    with session.no_autoflush:                       # the enrollment may be a made-up sample
        if message is not None and message.sent_body:
            subject, body = message.sent_subject or "", message.sent_body
        else:
            subject, body = render_for(session, enrollment, step, steps, message, camp, s)
        opts = tracking_opts(camp, s)
        plain, html = mailer.prepare_bodies(session, body, enrollment.id, step.position, "test", "test",
                                            {**opts, "track_opens": False, "track_clicks": False})
        wanted = mailbox_id or (message.mailbox_id if message is not None else None)
        box = mailboxes.choose(session, camp, None, s, enforce_limit=False, mailbox_id=wanted)
    known = set(merge.BUILTIN_VARS) | set(campaign_vars(session, camp.id))
    return {"label": f"{camp.name}, stage {step.position}", "subject": subject, "plain": plain, "html": html if body else "",
            "mailbox": box, "sender_name": camp.sender_name or s["sender_name"], "reply_to": camp.reply_to or s["reply_to"],
            "campaign": True, "first": step.position == 1, "footer": bool(opts["footer_enabled"]),
            "track_clicks": opts["track_clicks"],
            "unknown_fields": merge.unknown_vars(f"{step.subject or ''} {step.body or ''}", known)}


def load_email(session, s, *, campaign_id=None, stage=1, message_id=None, scheduled_id=None, subject=None, body=None,
               mailbox_id=None):
    """The email to check, exactly as it would go out: a campaign stage, one person's campaign email, a scheduled
    one-to-one email, or a subject and text."""
    from app.services import sample_enrollment, steps_of

    def get(model, id_, label):
        row = session.get(model, id_)
        if row is None:
            raise NotFound(f"{label} {id_} not found.")
        return row
    if mailbox_id and mailbox_id not in {m.id for m in mailboxes.usable(session)}:
        raise ValueError("That mailbox is not available: choose an active mailbox with SMTP set up.")
    if message_id:
        m = get(Message, message_id, "Message")
        out = _campaign_email(session, m.enrollment.campaign, m.enrollment, m.step, m, s, mailbox_id)
        out["label"] += f", to {m.enrollment.email}"
    elif campaign_id:
        camp = get(Campaign, campaign_id, "Campaign")
        step = next((x for x in steps_of(session, camp.id) if x.position == stage), None)
        if step is None:
            raise NotFound(f"Stage {stage} not found in '{camp.name}'.")
        first = session.query(Enrollment.id).filter_by(campaign_id=camp.id).order_by(Enrollment.id).first()
        out = _campaign_email(session, camp, sample_enrollment(session, camp.id, first[0] if first else None), step, None,
                              s, mailbox_id)
    else:
        label = "One-to-one email"
        if scheduled_id:
            row = get(ScheduledEmail, scheduled_id, "Scheduled email")
            label, body = f"Scheduled email to {row.person.display_name}", row.body
            subject = row.subject or "Re: (current thread)"
            mailbox_id = mailbox_id or row.mailbox_id
        if not (body or "").strip():
            raise ValueError("Give a campaign stage, a scheduled email, or a subject and body.")
        plain, html = mailer.simple_bodies(body, s["signature"])
        boxes = mailboxes.usable(session)
        box = next((m for m in boxes if m.id == mailbox_id), None) or (boxes[0] if boxes else None)
        out = {"label": label, "subject": (subject or "").strip(), "plain": plain, "html": html, "mailbox": box,
               "sender_name": s["sender_name"], "reply_to": s["reply_to"], "campaign": False,
               "first": not scheduled_id, "footer": True, "track_clicks": False, "unknown_fields": []}
    if out["mailbox"] is None:
        raise ValueError("No mailbox is available to send from. Add or enable one under Workspace > Mailboxes.")
    return out


# ---------------------------------------------------------------------- check before sending

def _bounce_check(session, mb, now):
    from app.warmup import _rate
    since = now - timedelta(days=7)
    sent = (session.query(func.count(Message.id))
            .filter(Message.mailbox_id == mb.id, Message.status == "sent", Message.sent_at >= since).scalar() or 0)
    if sent < 20:
        return spamcheck.finding("ok", "Bounces", f"Only {sent} campaign emails in the last 7 days: too few to judge.")
    rate = _rate(session, mb, "bounced", since, sent)
    text = f"{rate:.1f}% of {sent} campaign emails in the last 7 days bounced."
    if rate < 2:
        return spamcheck.finding("ok", "Bounces", text)
    return spamcheck.finding("bad" if rate >= 5 else "warn", "Bounces", text,
                             "Check the addresses before sending: many bounces damage the domain's reputation.")


def check(session, mail, lookup=None):
    mb = mail["mailbox"]
    sender = spamcheck.domain_checks(mb.email, mailboxes.provider_of(mb) == "google", lookup)
    sender.append(_bounce_check(session, mb, utcnow()))
    content = spamcheck.content_checks(mail["subject"], mail["html"], **{
        k: mail[k] for k in ("campaign", "first", "footer", "track_clicks", "unknown_fields")})
    return {"email": mail["label"], "subject": mail["subject"], "from": mb.email,
            "verdict": spamcheck.verdict(sender + content), "sender": sender, "content": content}


# ---------------------------------------------------------------------- inbox test: send

def receivers(session, sender=None):
    """Our mailboxes whose folders can be read. A disabled mailbox counts too: it can serve as a test inbox only."""
    rows = session.query(Mailbox).order_by(Mailbox.id).all()
    return [m for m in rows if mailboxes.imap_creds(m) and (sender is None or m.email != sender.email)]


def start(session, mail, to_ids=None, actor=None):
    """Send the email to our own mailboxes. Returns the test id."""
    from app.services import is_suppressed
    boxes = receivers(session, mail["mailbox"])
    if to_ids is not None:
        if not to_ids:
            raise ValueError("Tick at least one mailbox to receive the test.")
        unknown = set(to_ids) - {m.id for m in boxes}
        if unknown:
            raise ValueError(f"Can't be used as a test inbox: {', '.join(map(str, sorted(unknown)))}. It needs IMAP set up "
                             "and can't be the sending mailbox.")
        boxes = [m for m in boxes if m.id in to_ids]
    if not boxes:
        raise ValueError("An inbox test needs a second mailbox with IMAP set up. Add one under Workspace > Mailboxes, for "
                         "example a free Gmail address (it can be Disabled, so nothing is ever sent from it).")
    if not mail["html"]:
        raise ValueError("The email is empty: write it first.")
    token, sent = secrets.token_hex(8), {}
    for m in boxes[:MAX_RECEIVERS]:
        if is_suppressed(session, m.email):
            sent[str(m.id)] = {"email": m.email, "error": "This address is on the do-not-contact list."}
            continue
        msg, new_id = mailer.build_message(
            to_email=m.email, to_name="", subject=mail["subject"], plain=mail["plain"], html_doc=mail["html"],
            sender_name=mail["sender_name"], reply_to=mail["reply_to"] or None, from_email=mail["mailbox"].email,
            unsub_token="test" if mail["campaign"] else None)
        msg["X-CRM-Test"] = token                    # some servers replace the Message-ID
        try:
            mailer.deliver(msg, m.email, mail["mailbox"])
            sent[str(m.id)] = {"email": m.email, "message_id": new_id}
        except mailer.SendError as e:
            sent[str(m.id)] = {"email": m.email, "error": f"Could not be sent: {e}"[:300]}
    if not any("message_id" in x for x in sent.values()):
        raise ValueError("The test could not be sent. " + next(iter(sent.values()))["error"])
    audit.record(session, actor, "send", ENTITY, token, {
        "email": mail["label"], "subject": mail["subject"], "from": mail["mailbox"].email, "to": sent})
    return token


# ---------------------------------------------------------------------- inbox test: read the result

def _folders(imap):
    """(spam folders, all-mail folder) by their IMAP flags, or by name where the server sets none."""
    spam, everything = [], None
    for line in imap.list()[1] or []:
        m = re.match(rb'\(([^)]*)\) (?:"[^"]*"|NIL) (.+)$', line) if isinstance(line, bytes) else None
        if not m:
            continue
        flags, name = m.group(1).decode().lower(), m.group(2).decode("ascii", "replace").strip()
        last = re.split(r"[/.]", name.strip('"'))[-1].lower()
        if "\\junk" in flags or last in SPAM_NAMES:
            spam.append(name)
        elif "\\all" in flags.split():
            everything = name
    return spam, everything


def _find(imap, folder, message_id, token, since):
    """Headers of our email if it is in this folder. Read-only: nothing is marked as read."""
    if imap.select(folder, readonly=True)[0] != "OK":
        return None
    data = imap.uid("SEARCH", None, "SINCE", since.strftime("%d-%b-%Y"))[1]
    uids = (data[0] or b"").split()[-60:] if data else []
    if not uids:
        return None
    for part in imap.uid("FETCH", b",".join(uids).decode(), "(BODY.PEEK[HEADER])")[1]:
        if isinstance(part, tuple):
            headers = email_lib.message_from_bytes(part[1])
            if (headers.get("Message-ID") or "").strip() == message_id or headers.get("X-CRM-Test") == token:
                return headers
    return None


def _gmail_tab(imap, message_id):
    """Which Gmail tab an inbox email is in; None = Primary (or the account has no tabs)."""
    imap.select("INBOX", readonly=True)
    for tab in GMAIL_TABS:
        typ, data = imap.uid("SEARCH", None, "X-GM-RAW", f'"category:{tab} rfc822msgid:{message_id.strip("<>")}"')
        if typ == "OK" and data and data[0]:
            return tab
    return None


def _auth(headers):
    """What the receiving server says about SPF, DKIM and DMARC, and its spam score if it gives one."""
    results = headers.get_all("Authentication-Results") or [""]
    out = {k: (m.group(1).lower() if (m := re.search(rf"\b{k}=(\w+)", str(results[0]))) else None)
           for k in ("spf", "dkim", "dmarc")}
    score = headers.get("X-Spam-Score") or ""
    m = re.search(r"-?\d+(?:\.\d+)?", str(score)) or re.search(r"score=(-?\d+(?:\.\d+)?)", str(headers.get("X-Spam-Status") or ""))
    out["spam_score"] = m.group(m.lastindex or 0) if m else None
    return out


def _look(creds, message_id, token, sent_at):
    host, port, user, password = creds
    imap = imaplib.IMAP4_SSL(host, port, timeout=20)
    try:
        imap.login(user, password)
        since = sent_at - timedelta(days=1)
        spam, everything = _folders(imap)
        for place, folder in [("inbox", "INBOX")] + [("spam", f) for f in spam] + ([("other", everything)] if everything else []):
            headers = _find(imap, folder, message_id, token, since)
            if headers is None:
                continue
            tab = None
            if place == "inbox" and "gmail" in host:
                try:
                    tab = _gmail_tab(imap, message_id)
                except imaplib.IMAP4.error:
                    pass
            return {"placement": tab or place, "folder": folder.strip('"'), **_auth(headers)}
        return None
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def recent(session, limit=10):
    return (session.query(AuditLog).filter_by(entity_type=ENTITY, action="send")
            .order_by(AuditLog.id.desc()).limit(limit).all())


def result(session, token, now=None):
    """Where the test emails are right now. placement: inbox | promotions | social | updates | forums | spam | other |
    waiting | missing | error."""
    row = session.query(AuditLog).filter_by(entity_type=ENTITY, entity_id=str(token), action="send").first()
    if row is None:
        raise NotFound(f"Inbox test {token} not found.")
    data, age = row.changes, (now or utcnow()) - row.created_at
    boxes = {str(m.id): m for m in session.query(Mailbox)}
    sender_domain = normalize.email_domain(data["from"])
    jobs = {k: (mailboxes.imap_creds(boxes[k]) if k in boxes else None) for k in data["to"]}

    def one(item):
        key, sent = item
        out = {"mailbox": sent["email"], "same_domain": normalize.email_domain(sent["email"]) == sender_domain}
        if "error" in sent:
            return {**out, "placement": "error", "error": sent["error"]}
        if jobs[key] is None:
            return {**out, "placement": "error", "error": "This mailbox was removed or no longer has IMAP set up."}
        try:
            found = _look(jobs[key], sent["message_id"], row.entity_id, row.created_at)
        except (OSError, imaplib.IMAP4.error) as e:
            return {**out, "placement": "error", "error": f"The mailbox could not be read: {e}"[:300]}
        return {**out, **(found or {"placement": "waiting" if age < GIVE_UP else "missing"})}

    with ThreadPoolExecutor(MAX_RECEIVERS) as pool:
        results = list(pool.map(one, data["to"].items()))
    landed = [r["placement"] for r in results]
    return {"test_id": row.entity_id, "email": data["email"], "subject": data["subject"], "from": data["from"],
            "sent_at": row.created_at.isoformat(timespec="seconds"), "waiting": "waiting" in landed, "results": results,
            "summary": {p: landed.count(p) for p in dict.fromkeys(landed)}}
