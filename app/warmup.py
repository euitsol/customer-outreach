"""Mailbox warm-up.

Two parts, switched on per mailbox (Workspace > Warm-up):

* **Volume ramp**: the mailbox's daily limit starts low and grows every day up to a target
  (`mailboxes.ramp_limit`). Campaign and one-to-one emails count toward it; warm-up emails don't (they have
  their own daily range and are never held back by the limit).
  An automatic brake takes a few days of growth back when the mailbox's bounce or unsubscribe rate over
  the last 7 days gets too high (`brake`).
* **Warm-up emails to seed addresses**: every day each mailbox picks a random number of warm-up emails
  and sends them at random times during working hours to the team's own addresses (`WarmupSeed`). The team
  reads them and sometimes answers; when an answer comes back (read by the reply checker) the mailbox may
  answer again in the same thread, so real conversations build up. Warm-up emails never reach people in the
  CRM, the inbox or campaign statistics. An email goes to one seed or, now and then, to several at once.
  The text comes from the team's message library (`WarmupText`, editable on the page and over MCP) and falls
  back to built-in sentences (`app.warmup_content`) while the library is empty.

The worker calls `run` about once a minute. Functions named run / send_due commit (one email at a time, so
a crash never sends twice); everything else leaves committing to the caller.
"""
import random
import re
from datetime import datetime, time as dtime, timedelta
from email.utils import formataddr, parseaddr

from sqlalchemy import and_, exists, func

from app import mailboxes, mailer, merge, settings as app_settings, warmup_content as content
from app.clock import utcnow
from app.crm import audit, normalize
from app.models import Event, Mailbox, Message, WarmupEmail, WarmupSeed, WarmupText

SYSTEM = audit.Actor("system", label="warm-up")
MAILBOX_FIELDS = ["warmup_enabled", "warmup_start_date", "warmup_start_limit", "warmup_increase", "warmup_target",
                  "warmup_seed"]
_NOT_A_PERSON = ("mailbox", "outreach", "marketing", "default", "info", "sales", "team", "support", "admin")


# ---------------------------------------------------------------------- small helpers

def persona(mb):
    """(full name, first name) to sign warm-up emails with, when the mailbox name looks like a person."""
    name = (mb.name or "").strip()
    if re.fullmatch(r"[^\W\d_]+(?:[ '’-][^\W\d_]+){0,2}", name) and not any(w in name.lower() for w in _NOT_A_PERSON):
        return name, name.split()[0]
    return "", ""


def first_name(name):
    return (name or "").strip().split(" ")[0] if (name or "").strip() else ""


def _hhmm(value):
    try:
        h, m = str(value).strip().split(":")
        h, m = int(h), int(m)
    except (ValueError, AttributeError):
        raise ValueError(f"'{value}' is not a time (use HH:MM, e.g. 08:30).")
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"'{value}' is not a time (use HH:MM, e.g. 08:30).")
    return h, m


def window_utc(s, day):
    """(start, end) of the warm-up hours on a local date, as naive UTC."""
    (h1, m1), (h2, m2) = _hhmm(s["warmup_hours_start"]), _hhmm(s["warmup_hours_end"])
    start = app_settings.local_to_utc(datetime.combine(day, dtime(h1, m1)), s)
    end = app_settings.local_to_utc(datetime.combine(day, dtime(h2, m2)), s)
    return start, end


def _sending_day(s, day):
    return not (s["warmup_weekdays_only"] and day.weekday() >= 5)


def next_slot(s, when, rng=random):
    """`when` if it falls inside the warm-up hours, else a random moment early in the next warm-up hours."""
    day = app_settings.local_today(s, when)
    for i in range(9):
        d = day + timedelta(days=i)
        if not _sending_day(s, d):
            continue
        start, end = window_utc(s, d)
        if when < start:
            return start + timedelta(minutes=rng.randint(0, 60))
        if when < end:
            return when
    return when


def active_seeds(session):
    return session.query(WarmupSeed).filter(WarmupSeed.is_active == True).order_by(WarmupSeed.id).all()  # noqa: E712


def seed_emails(session):
    return {e for (e,) in session.query(WarmupSeed.email)}


# ---------------------------------------------------------------------- message library

TEXT_KINDS = ("new", "reply")
TEXT_VARS = ("first_name", "sender_name", "sender_first_name")
_LINK_RE = re.compile(r"https?://|www\.", re.I)


def list_texts(session, kind=None):
    q = session.query(WarmupText)
    if kind:
        q = q.filter(WarmupText.kind == kind)
    return q.order_by(WarmupText.kind, WarmupText.id).all()


def check_text(kind, subject, body):
    """Cleaned (kind, subject, body) for a library message. Raises ValueError."""
    kind = (kind or "new").strip().lower()
    if kind not in TEXT_KINDS:
        raise ValueError("Kind must be 'new' (starts a thread) or 'reply' (answers a seed).")
    subject = " ".join((subject or "").split())
    body = (body or "").replace("\r\n", "\n").strip()
    if kind == "new" and not subject:
        raise ValueError("A new warm-up message needs a subject.")
    if kind == "reply":
        subject = ""
    if not body:
        raise ValueError("The message text is empty.")
    if len(subject) > 200:
        raise ValueError("The subject is too long (200 characters at most).")
    if len(body) > 3000:
        raise ValueError("The message is too long (3000 characters at most); warm-up emails should be short.")
    if _LINK_RE.search(subject + " " + body):
        raise ValueError("Leave links out of warm-up messages; they make them look like marketing.")
    unknown = merge.unknown_vars(subject + " " + body, TEXT_VARS)
    if unknown:
        raise ValueError(f"Unknown field {{{{{unknown[0]}}}}}; use {{{{first_name}}}}, {{{{sender_name}}}} "
                         "or {{sender_first_name}}.")
    return kind, subject or None, body


def add_texts(session, items, actor=None):
    """Add library messages: [{kind, subject, body}]. All or nothing. Returns the new rows. No commit."""
    if not items:
        raise ValueError("No messages given.")
    if len(items) > 200:
        raise ValueError("Add at most 200 messages at a time.")
    cleaned = []
    for i, item in enumerate(items, 1):
        try:
            cleaned.append(check_text(item.get("kind"), item.get("subject"), item.get("body")))
        except ValueError as e:
            raise ValueError(f"Message {i}: {e}" if len(items) > 1 else str(e))
    rows = [WarmupText(kind=k, subject=sub, body=b, times_used=0) for k, sub, b in cleaned]
    session.add_all(rows)
    session.flush()
    audit.record(session, actor, "create", "warmup_text", rows[0].id if len(rows) == 1 else None,
                 {"added": len(rows), "kinds": sorted({r.kind for r in rows})})
    return rows


def delete_texts(session, ids=None, everything=False, kind=None, actor=None):
    """Delete library messages by id, or all of them (optionally one kind). Planned emails keep their text.
    Returns how many were deleted. No commit."""
    if kind and kind not in TEXT_KINDS:
        raise ValueError("Kind must be 'new' or 'reply'.")
    q = session.query(WarmupText)
    if everything:
        if kind:
            q = q.filter(WarmupText.kind == kind)
    else:
        ids = sorted({int(i) for i in (ids or [])})
        if not ids:
            raise ValueError("Say which messages to delete, or delete all.")
        q = q.filter(WarmupText.id.in_(ids))
    found = [t.id for t in q.with_entities(WarmupText.id)]
    if not found:
        return 0
    session.query(WarmupEmail).filter(WarmupEmail.text_id.in_(found)) \
        .update({WarmupEmail.text_id: None}, synchronize_session=False)
    session.query(WarmupText).filter(WarmupText.id.in_(found)).delete(synchronize_session=False)
    audit.record(session, actor, "delete", "warmup_text", found[0] if len(found) == 1 else None,
                 {"deleted": len(found), "all": bool(everything), "kind": kind})
    return len(found)


def pick_text(session, kind, rng=random):
    """A random library message of this kind, favouring the less used half. None when there are none."""
    texts = session.query(WarmupText).filter(WarmupText.kind == kind).order_by(WarmupText.times_used,
                                                                               WarmupText.id).all()
    if not texts:
        return None
    return rng.choice(texts[:max(1, (len(texts) + 1) // 2)])


def compose(session, kind, sender_first, seed_first, rng=random, now=None, sender_full=""):
    """(subject, body, text_id) for a warm-up email: a library message with its fields filled in, or built-in
    sentences while the library has none of this kind."""
    text = pick_text(session, kind, rng)
    if text is None:
        if kind == "reply":
            return None, content.reply_email(sender_first, seed_first), None
        subject, body = content.new_email(sender_first, seed_first)
        return subject, body, None
    text.times_used = (text.times_used or 0) + 1
    text.last_used_at = now or utcnow()
    ctx = {"first_name": seed_first or "", "sender_name": sender_full or sender_first,
           "sender_first_name": sender_first}
    body = merge.render(text.body, ctx)
    if not ctx["first_name"]:
        body = re.sub(r"^(Hi|Hello|Hey|Dear) +,", r"\1,", body)      # "Hi {{first_name}}," with no name
    subject = merge.render(text.subject, ctx) if text.subject else None
    return subject, body, text.id


def public_text(t):
    return {"id": t.id, "kind": t.kind, "subject": t.subject, "body": t.body, "times_used": t.times_used or 0,
            "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None,
            "created_at": t.created_at.isoformat() if t.created_at else None}


# ---------------------------------------------------------------------- planning and sending

def _recipient_count(s, seeds_n, rng):
    """How many seeds go on one email: usually 1, sometimes 2..warmup_max_recipients."""
    most = min(max(1, s["warmup_max_recipients"]), seeds_n)
    if most >= 2 and rng.randint(1, 100) <= s["warmup_multi_pct"]:
        return rng.randint(2, most)
    return 1


def _sent_new_today(session, mb, s, now):
    return (session.query(func.count(WarmupEmail.id))
            .filter(WarmupEmail.mailbox_id == mb.id, WarmupEmail.kind == "new", WarmupEmail.status == "sent",
                    WarmupEmail.sent_at >= app_settings.local_midnight_utc(s, now)).scalar() or 0)


def replan(session, reason="Re-planned after a settings change."):
    """Plan today again on the next cycle: today's not-yet-sent new emails are dropped and every mailbox plans
    the rest of the day afresh (answers to seeds stay). Returns how many emails were dropped. No commit."""
    dropped = (session.query(WarmupEmail).filter(WarmupEmail.status == "planned", WarmupEmail.kind == "new")
               .update({WarmupEmail.status: "skipped", WarmupEmail.error: reason}, synchronize_session=False))
    session.query(Mailbox).update({Mailbox.warmup_planned_on: None}, synchronize_session=False)
    return dropped


def plan_day(session, mb, s, now=None, rng=random):
    """Plan today's warm-up emails for one mailbox (once per local day): a random number between the minimum
    and maximum, at random times within the warm-up hours, each to one seed or sometimes several. Warm-up emails
    are separate from the mailbox's daily limit. New emails already sent today (before a re-plan) are taken off.
    Returns how many emails were planned. No commit."""
    now = now or utcnow()
    today = app_settings.local_today(s, now)
    if mb.warmup_planned_on == today:
        return 0
    seeds = active_seeds(session)
    if not seeds:
        return 0                          # plan as soon as there is someone to write to
    mb.warmup_planned_on = today
    if not _sending_day(s, today):
        return 0
    lo, hi = sorted((max(0, s["warmup_min_per_day"]), max(0, s["warmup_max_per_day"])))
    n = rng.randint(lo, hi) - _sent_new_today(session, mb, s, now)
    start, end = window_utc(s, today)
    earliest = max(start, now + timedelta(minutes=2))
    if n <= 0 or earliest >= end:
        return 0
    groups = [rng.sample(seeds, _recipient_count(s, len(seeds), rng)) for _ in range(n)]
    span = (end - earliest).total_seconds()
    times = sorted(earliest + timedelta(seconds=rng.uniform(0, span)) for _ in groups)
    sender_full, sender_first = persona(mb)
    for when, group in zip(times, groups):
        seed_first = first_name(group[0].name) if len(group) == 1 else "all"
        subject, body, text_id = compose(session, "new", sender_first, seed_first, rng, now, sender_full)
        session.add(WarmupEmail(
            mailbox_id=mb.id, seed_id=group[0].id, seed_email=group[0].email,
            recipients=", ".join(g.email for g in group), recipient_count=len(group), text_id=text_id,
            direction="out", kind="new", status="planned", subject=subject, body=body, scheduled_at=when))
    session.flush()
    return len(groups)


def _skip_reason(row, mb, s, now):
    if row.scheduled_at and row.scheduled_at < now - timedelta(hours=12):
        return "Not sent in time (the worker was not running)."
    if mb.status != "active" or not mailer.smtp_creds(mb):
        return "The mailbox is disabled or not set up."
    if not mb.warmup_seed:
        return "Warm-up emails were switched off for this mailbox."
    return None


def send_due(session, s, now=None, batch=10):
    """Send warm-up emails whose time has come. Commits after each one. Returns how many were sent."""
    now = now or utcnow()
    rows = (session.query(WarmupEmail)
            .filter(WarmupEmail.status == "planned", WarmupEmail.scheduled_at <= now)
            .order_by(WarmupEmail.scheduled_at, WarmupEmail.id).limit(batch).all())
    if not rows:
        return 0
    sent = 0
    for row in rows:
        mb = row.mailbox
        reason = _skip_reason(row, mb, s, now)
        if reason:
            row.status, row.error = "skipped", reason
            session.commit()
            continue
        full, _ = persona(mb)
        to = row.recipient_list
        plain, html_doc = mailer.simple_bodies(row.body or "", "")
        msg, new_id = mailer.build_message(
            to_email=to[0], to_name=row.seed.name if row.seed and len(to) == 1 else "", subject=row.subject or "",
            plain=plain, html_doc=html_doc, sender_name=full or s["sender_name"], reply_to=None,
            from_email=mb.email, in_reply_to=row.in_reply_to)
        if len(to) > 1:
            names = {e: n for e, n in session.query(WarmupSeed.email, WarmupSeed.name).filter(WarmupSeed.email.in_(to))}
            msg.replace_header("To", ", ".join(formataddr((names.get(a) or "", a)) for a in to))
        try:
            mailer.deliver(msg, to, mb)
        except mailer.SendError as e:
            row.status, row.error = "failed", str(e)[:1000]
            session.commit()
            print(f"warm-up FAILED {mb.email} -> {', '.join(to)}: {e}", flush=True)
            continue
        row.status, row.sent_at, row.message_id, row.error = "sent", now, new_id, None
        row.thread_id = row.thread_id or new_id
        sent += 1
        session.commit()
        print(f"warm-up sent {mb.email} -> {', '.join(to)} ({row.kind})", flush=True)
    return sent


# ---------------------------------------------------------------------- replies from seed addresses

def record_inbound(session, msg, sender, mailbox=None, now=None, rng=random):
    """A seed address wrote to one of our mailboxes (usually answering a warm-up email): log it in the
    warm-up history and maybe plan an answer in the same thread. Never touches the CRM. No commit."""
    from app.reply_checker import _decode, _message_ids, _msg_date, body_text
    now = now or utcnow()
    message_id = (msg.get("Message-ID") or "").strip() or None
    if message_id and session.query(WarmupEmail).filter(WarmupEmail.direction == "in",
                                                          WarmupEmail.message_id == message_id).first():
        return None
    ids = _message_ids(msg)
    parent = (session.query(WarmupEmail).filter(WarmupEmail.message_id.in_(ids))
              .order_by(WarmupEmail.id.desc()).first()) if ids else None
    mb = parent.mailbox if parent else mailbox
    if mb is None:
        return None
    seed = session.query(WarmupSeed).filter(WarmupSeed.email == sender).first()
    thread = (parent.thread_id or parent.message_id) if parent else message_id
    subject = _decode(msg.get("Subject"))
    inbound = WarmupEmail(
        mailbox_id=mb.id, seed_id=seed.id if seed else None, seed_email=sender, direction="in", kind="inbound",
        status="received", subject=subject[:500], body=body_text(msg, 5000), message_id=message_id,
        in_reply_to=(msg.get("In-Reply-To") or "").strip() or None, thread_id=thread, sent_at=_msg_date(msg))
    session.add(inbound)
    session.flush()
    _maybe_answer(session, inbound, mb, seed, app_settings.load(session), now, rng)
    return inbound


def _maybe_answer(session, inbound, mb, seed, s, now, rng):
    if not (mb.warmup_seed and mb.status == "active" and inbound.message_id and inbound.thread_id):
        return None
    length = (session.query(func.count(WarmupEmail.id))
              .filter(WarmupEmail.thread_id == inbound.thread_id,
                      WarmupEmail.status.in_(("sent", "received", "planned"))).scalar() or 0)
    if length >= max(2, s["warmup_max_thread"]) or rng.randint(1, 100) > s["warmup_reply_pct"]:
        return None
    subject = inbound.subject or ""
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}".strip()
    sender_full, sender_first = persona(mb)
    _, body, text_id = compose(session, "reply", sender_first, first_name(seed.name) if seed else "", rng, now,
                               sender_full)
    row = WarmupEmail(
        mailbox_id=mb.id, seed_id=seed.id if seed else None, seed_email=inbound.seed_email,
        recipients=inbound.seed_email, recipient_count=1, text_id=text_id, direction="out",
        kind="reply", status="planned", subject=subject[:500], body=body,
        scheduled_at=next_slot(s, now + timedelta(minutes=rng.randint(15, 240)), rng),
        in_reply_to=inbound.message_id, thread_id=inbound.thread_id)
    session.add(row)
    session.flush()
    return row


# ---------------------------------------------------------------------- automatic brake

def _rate(session, mb, kind, since, sent):
    n = (session.query(func.count(func.distinct(Event.enrollment_id)))
         .filter(Event.type == kind, Event.created_at >= since,
                 exists().where(and_(Message.enrollment_id == Event.enrollment_id, Message.mailbox_id == mb.id,
                                     Message.status == "sent")))
         .scalar() or 0)
    return 100.0 * n / sent


def brake(session, s, now=None):
    """Once a day: a ramping mailbox whose campaign emails of the last 7 days bounced or were unsubscribed
    from too often loses `brake_step_days` days of growth. Returns the ids slowed down. No commit."""
    now = now or utcnow()
    today = app_settings.local_today(s, now)
    if app_settings.get_raw(session, "warmup_brake_day") == today.isoformat():
        return []
    since = now - timedelta(days=7)
    slowed = []
    for mb in session.query(Mailbox).filter(Mailbox.warmup_enabled == True).order_by(Mailbox.id):  # noqa: E712
        sent = (session.query(func.count(Message.id))
                .filter(Message.mailbox_id == mb.id, Message.status == "sent", Message.sent_at >= since).scalar() or 0)
        if sent < max(1, s["brake_min_sent"]):
            continue
        bounces, unsubs = _rate(session, mb, "bounced", since, sent), _rate(session, mb, "unsubscribed", since, sent)
        if not ((s["brake_bounce_pct"] and bounces >= s["brake_bounce_pct"])
                or (s["brake_unsub_pct"] and unsubs >= s["brake_unsub_pct"])):
            continue
        before = mailboxes.ramp_limit(mb, s, today)
        day = min(mailboxes.ramp_day(mb, s, today), mailboxes.ramp_days_to_target(mb))
        mb.warmup_start_date = today - timedelta(days=max(0, day - max(1, s["brake_step_days"])))
        after = mailboxes.ramp_limit(mb, s, today)
        mb.warmup_note = (f"Slowed down on {today:%d %b}: {bounces:.1f}% bounces and {unsubs:.1f}% unsubscribes "
                          f"in the last 7 days. Limit {before} -> {after} a day.")[:300]
        audit.record(session, SYSTEM, "warmup_slowdown", "mailbox", mb.id,
                     {"bounce_pct": round(bounces, 1), "unsubscribe_pct": round(unsubs, 1), "sent_7d": sent,
                      "limit": [before, after]})
        print(f"warm-up: {mb.email} slowed down ({bounces:.1f}% bounces, {unsubs:.1f}% unsubscribes)", flush=True)
        slowed.append(mb.id)
    app_settings.put(session, "warmup_brake_day", today.isoformat())
    return slowed


# ---------------------------------------------------------------------- worker entry point

def _status(session, s, now):
    """Why the warm-up is or isn't sending right now, in plain words (shown on the Warm-up page)."""
    if s["sending_paused"]:
        return "Paused: 'Pause all sending' is on in Sending settings."
    if not active_seeds(session):
        return "Waiting: add at least one seed address."
    if not session.query(Mailbox).filter(Mailbox.status == "active", Mailbox.warmup_seed == True).count():  # noqa: E712
        return "Waiting: switch on warm-up emails for a mailbox (Set up)."
    today = app_settings.local_today(s, now)
    if not _sending_day(s, today):
        return "Weekend: 'Weekdays only' is on, warm-up emails start again on Monday."
    start, end = window_utc(s, today)
    if now < start:
        return f"Before the warm-up hours: today's emails go out between {s['warmup_hours_start']} and {s['warmup_hours_end']}."
    if now >= end:
        return f"After the warm-up hours ({s['warmup_hours_end']}): the next emails are planned tomorrow."
    planned = session.query(func.count(WarmupEmail.id)).filter(WarmupEmail.status == "planned").scalar() or 0
    return f"Running: {planned} warm-up email{'s' if planned != 1 else ''} scheduled for later today."


def run(session, now=None):
    """One warm-up cycle: brake check, plan today's emails, send what is due, note the status. Commits."""
    s = app_settings.load(session)
    now = now or utcnow()
    sent = 0
    if not s["sending_paused"]:
        brake(session, s, now)
        for mb in session.query(Mailbox).filter(Mailbox.status == "active", Mailbox.warmup_seed == True):  # noqa: E712
            if mailer.smtp_creds(mb):
                plan_day(session, mb, s, now)
        session.commit()
        sent = send_due(session, s, now)
    app_settings.put(session, "warmup_status", _status(session, s, now))
    app_settings.put(session, "warmup_last_run", now.isoformat(timespec="seconds"))
    session.commit()
    return sent


def worker_state(session, now=None):
    """(last run as naive UTC or None, status text, running?) for the Warm-up page."""
    now = now or utcnow()
    raw = app_settings.get_raw(session, "warmup_last_run")
    try:
        last = datetime.fromisoformat(raw) if raw else None
    except ValueError:
        last = None
    running = bool(last and now - last < timedelta(minutes=5))
    return last, app_settings.get_raw(session, "warmup_status") or "", running


# ---------------------------------------------------------------------- panel / settings

def _truthy(v):
    return str(v or "").strip().lower() in ("1", "on", "true", "yes")


def _int(data, name, default, lo, hi, label):
    raw = str(data.get(name, "") if data.get(name) is not None else "").strip()
    if raw == "":
        return default
    try:
        n = int(raw)
    except ValueError:
        raise ValueError(f"{label} must be a whole number.")
    if not lo <= n <= hi:
        raise ValueError(f"{label} must be between {lo} and {hi}.")
    return n


SETTING_RULES = [  # key, label, lowest, highest
    ("warmup_min_per_day", "Minimum warm-up emails a day", 0, 50),
    ("warmup_max_per_day", "Maximum warm-up emails a day", 0, 50),
    ("warmup_reply_pct", "Chance of answering a reply", 0, 100),
    ("warmup_max_thread", "Longest thread", 2, 20),
    ("warmup_multi_pct", "Chance of several recipients", 0, 100),
    ("warmup_max_recipients", "Most recipients on one email", 1, 10),
    ("ramp_start_limit", "Starting limit", 1, 1000),
    ("ramp_increase", "Daily increase", 0, 500),
    ("ramp_target", "Target", 1, 5000),
    ("brake_bounce_pct", "Bounce rate", 0, 100),
    ("brake_unsub_pct", "Unsubscribe rate", 0, 100),
    ("brake_min_sent", "Minimum emails before slowing down", 1, 10000),
    ("brake_step_days", "Days taken back", 1, 30),
]


PLAN_KEYS = {"warmup_min_per_day", "warmup_max_per_day", "warmup_hours_start", "warmup_hours_end",
             "warmup_weekdays_only", "warmup_multi_pct", "warmup_max_recipients"}


def save_settings(session, data, actor=None):
    """Validate and store the warm-up settings. Raises ValueError. No commit."""
    s = app_settings.load(session)
    values = {k: _int(data, k, s[k], lo, hi, label) for k, label, lo, hi in SETTING_RULES}
    if values["warmup_min_per_day"] > values["warmup_max_per_day"]:
        raise ValueError("The minimum number of warm-up emails can't be higher than the maximum.")
    if values["ramp_target"] < values["ramp_start_limit"]:
        raise ValueError("The target must be at least the starting limit.")
    start = (data.get("warmup_hours_start") or s["warmup_hours_start"]).strip()
    end = (data.get("warmup_hours_end") or s["warmup_hours_end"]).strip()
    if _hhmm(start) >= _hhmm(end):
        raise ValueError("The warm-up hours must end after they start.")
    values.update(warmup_hours_start="%02d:%02d" % _hhmm(start), warmup_hours_end="%02d:%02d" % _hhmm(end),
                  warmup_weekdays_only=_truthy(data.get("warmup_weekdays_only")))
    changed = {k: [s[k], v] for k, v in values.items() if s[k] != v}
    app_settings.save_many(session, values)
    if changed:
        audit.record(session, actor, "update", "warmup_settings", None, changed)
    if set(changed) & PLAN_KEYS:
        replan(session)
    return changed


def save_mailbox(session, mb, data, actor=None):
    """Switch the ramp / warm-up emails on or off for one mailbox and set its ramp. Raises ValueError. No commit."""
    s = app_settings.load(session)
    before = audit.diff(mb, MAILBOX_FIELDS)
    ramp, seed = _truthy(data.get("warmup_enabled")), _truthy(data.get("warmup_seed"))
    if ramp:
        start = _int(data, "warmup_start_limit", mb.warmup_start_limit or s["ramp_start_limit"], 1, 1000,
                     "Starting limit")
        inc = _int(data, "warmup_increase", mb.warmup_increase if mb.warmup_increase is not None else s["ramp_increase"],
                   0, 500, "Daily increase")
        target = _int(data, "warmup_target", mb.warmup_target or s["ramp_target"], 1, 5000, "Target")
        if target < start:
            raise ValueError("The target must be at least the starting limit.")
        raw_date = (data.get("warmup_start_date") or "").strip()
        if raw_date:
            try:
                day = datetime.strptime(raw_date, "%Y-%m-%d").date()
            except ValueError:
                raise ValueError("The start date must look like 2026-12-07.")
        else:
            day = mb.warmup_start_date if mb.warmup_enabled and mb.warmup_start_date else app_settings.local_today(s)
        mb.warmup_start_limit, mb.warmup_increase, mb.warmup_target, mb.warmup_start_date = start, inc, target, day
        if not mb.warmup_enabled:
            mb.warmup_note = None
    if seed and not mb.warmup_seed:
        mb.warmup_planned_on = None                    # plan today straight away
    mb.warmup_enabled, mb.warmup_seed = ramp, seed
    if not seed:
        for row in session.query(WarmupEmail).filter(WarmupEmail.mailbox_id == mb.id,
                                                       WarmupEmail.status == "planned"):
            row.status, row.error = "skipped", "Warm-up emails were switched off for this mailbox."
    session.flush()
    delta = audit.changes(before, audit.diff(mb, MAILBOX_FIELDS))
    if delta:
        audit.record(session, actor, "update", "mailbox_warmup", mb.id, delta)
    return delta


def parse_seed_lines(text):
    """[(email, name)] from text with one address per line: `anna@gmail.com`, `Anna Byrne <anna@gmail.com>`
    or `anna@gmail.com, Anna Byrne`."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if "<" in line:
            name, addr = parseaddr(line)
        elif "," in line:
            parts = [p.strip() for p in line.split(",")]
            addr = next((p for p in parts if normalize.email(p)), "")
            name = " ".join(p for p in parts if p and p != addr)
        else:
            name, addr = "", line
        out.append((normalize.email(addr), (name or "").strip()[:200] or None, line))
    return out


def add_seeds(session, text, actor=None):
    """Add seed addresses. Returns (added, problems[]). No commit."""
    own = {m.email for m in session.query(Mailbox)}
    added, problems = 0, []
    for addr, name, line in parse_seed_lines(text):
        if not addr:
            problems.append(f"'{line}' is not an email address.")
            continue
        if addr in own:
            problems.append(f"{addr} is one of your sending mailboxes; warm-up emails must go to other inboxes.")
            continue
        existing = session.query(WarmupSeed).filter(WarmupSeed.email == addr).first()
        if existing:
            if name and not existing.name:
                existing.name = name
            continue
        session.add(WarmupSeed(email=addr, name=name, is_active=True))
        added += 1
    session.flush()
    if added:
        audit.record(session, actor, "create", "warmup_seed", None, {"added": added})
    return added, problems


def set_seed(session, seed, action, actor=None):
    if action == "delete":
        audit.record(session, actor, "delete", "warmup_seed", seed.id, {"email": seed.email})
        session.query(WarmupEmail).filter(WarmupEmail.seed_id == seed.id, WarmupEmail.status == "planned") \
            .update({WarmupEmail.status: "skipped", WarmupEmail.error: "Seed address removed."},
                    synchronize_session=False)
        session.delete(seed)
    elif action in ("pause", "resume"):
        seed.is_active = action == "resume"
        audit.record(session, actor, action, "warmup_seed", seed.id, {"email": seed.email})
    else:
        raise ValueError("Unknown action.")


def overview(session, s, now=None):
    """Per-mailbox figures for the Warm-up page."""
    now = now or utcnow()
    midnight = app_settings.local_midnight_utc(s, now)
    tomorrow = midnight + timedelta(days=1)
    since = now - timedelta(days=7)
    counts = mailboxes.sent_today(session, s)

    def grouped(*conds):
        return dict(session.query(WarmupEmail.mailbox_id, func.count(WarmupEmail.id)).filter(*conds)
                    .group_by(WarmupEmail.mailbox_id).all())

    warm_sent = dict(session.query(WarmupEmail.mailbox_id, func.sum(WarmupEmail.recipient_count))
                     .filter(WarmupEmail.direction == "out", WarmupEmail.status == "sent",
                             WarmupEmail.sent_at >= midnight).group_by(WarmupEmail.mailbox_id).all())
    warm_planned = grouped(WarmupEmail.status == "planned", WarmupEmail.scheduled_at < tomorrow)
    replies_in = grouped(WarmupEmail.direction == "in", WarmupEmail.sent_at >= since)
    answers_out = grouped(WarmupEmail.kind == "reply", WarmupEmail.status == "sent", WarmupEmail.sent_at >= since)
    sent_7d = grouped(WarmupEmail.direction == "out", WarmupEmail.status == "sent", WarmupEmail.sent_at >= since)
    rows = []
    for mb in session.query(Mailbox).order_by(Mailbox.from_env.desc(), Mailbox.id):
        rows.append(dict(
            mb=mb, can_send=bool(mailer.smtp_creds(mb)), reads=bool(mailboxes.imap_creds(mb)),
            limit=mailboxes.limit_today(mb, s), ramp_limit=mailboxes.ramp_limit(mb, s),
            day=mailboxes.ramp_day(mb, s), days_to_target=mailboxes.ramp_days_to_target(mb),
            sent_today=counts.get(mb.id, 0), warm_sent=warm_sent.get(mb.id, 0),
            warm_planned=warm_planned.get(mb.id, 0), warm_sent_7d=sent_7d.get(mb.id, 0),
            replies_7d=replies_in.get(mb.id, 0), answers_7d=answers_out.get(mb.id, 0)))
    return rows
