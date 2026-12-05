"""Sending mailboxes: credentials, which mailbox sends what, per-mailbox daily limits.

The mailbox flagged `from_env` uses SMTP_* / IMAP_* from .env; every other row has its own credentials.
A campaign rotates through the mailboxes listed in `campaign.mailbox_ids` (none listed = the default
mailbox only, so adding a mailbox never changes what an existing campaign sends from). Follow-ups stay on
the mailbox that sent the previous email to that person. A single pending email can name its own mailbox
(`Message.mailbox_id` before it is sent): that choice wins over rotation while the mailbox can send.
"""
import imaplib
import re
from email.utils import parseaddr

from sqlalchemy import func, or_

from app import config, mailer, settings as app_settings
from app.mailer import smtp_creds
from app.crm import audit, normalize
from app.models import Campaign, ConversationMessage, Mailbox, Message

PASSWORD_FIELDS = ("smtp_password", "imap_password")

# Ready-made server settings: pick the provider and only the name, address and password are needed.
PROVIDERS = {
    "google": {"label": "Google (Gmail / Google Workspace)", "smtp_host": "smtp.gmail.com", "smtp_port": 465,
               "imap_host": "imap.gmail.com", "imap_port": 993},
}
GOOGLE_HELP = ("Google needs an App Password here, not the normal password: turn on 2-Step Verification for the "
               "account, then create one at myaccount.google.com/apppasswords and paste its 16 letters.")
_LOGIN_REFUSED = ("535", "534", "username and password not accepted", "application-specific password",
                  "authenticationfailed", "invalid credentials", "login failed")


def provider_of(mb):
    """'google' when the mailbox uses Google's servers, else 'custom'."""
    host = (getattr(mb, "smtp_host", None) or "").strip().lower()
    for key, preset in PROVIDERS.items():
        if host == preset["smtp_host"]:
            return key
    return "custom"


def login_hint(mb, error):
    """A how-to-fix sentence for a refused login on a Google mailbox ('' otherwise)."""
    text = str(error or "").lower()
    if provider_of(mb) == "google" and any(k in text for k in _LOGIN_REFUSED):
        return GOOGLE_HELP
    return ""


def _apply_provider(data):
    """Form data with the provider's servers filled in (logins = the email address). Raises ValueError."""
    provider = (data.get("provider") or "").strip().lower()
    if not provider or provider == "custom":
        return data
    preset = PROVIDERS.get(provider)
    if preset is None:
        raise ValueError("Unknown mail provider.")
    out = {k: data.get(k) for k in data.keys()}
    out.update({k: v for k, v in preset.items() if k != "label"})
    out.update(smtp_user="", imap_user="")
    for field in PASSWORD_FIELDS:                  # Google shows app passwords as "abcd efgh ijkl mnop"
        if out.get(field):
            out[field] = re.sub(r"\s+", "", out[field])
    return out


# ---------------------------------------------------------------------- credentials

def imap_creds(mb):
    """(host, port, user, password) for reading replies, or None when IMAP is not set up."""
    if mb.from_env:
        host, port, user, pw = config.IMAP_HOST, config.IMAP_PORT, config.IMAP_USER, config.IMAP_PASSWORD
    else:
        host, port = mb.imap_host, mb.imap_port or 993
        user, pw = mb.imap_user or mb.smtp_user or mb.email, mb.imap_password or mb.smtp_password
    return (host, port, user, pw) if host and user and pw else None


def addresses(mb):
    """Every address mail from this mailbox can carry (From address and login names), lower case."""
    out = {mb.email}
    for creds in (smtp_creds(mb), imap_creds(mb)):
        if creds:
            out.add(creds[2])
    return {a.lower() for a in out if a}


# ---------------------------------------------------------------------- lookup

def usable(session):
    """Active mailboxes that can send, the .env one first."""
    rows = (session.query(Mailbox).filter(Mailbox.status == "active")
            .order_by(Mailbox.from_env.desc(), Mailbox.id).all())
    return [m for m in rows if smtp_creds(m)]


def ready(session):
    return bool(usable(session))


def get(session, mailbox_id):
    return session.get(Mailbox, mailbox_id) if mailbox_id else None


def default_mailbox(session):
    boxes = usable(session)
    return boxes[0] if boxes else None


def eligible_from(boxes, campaign):
    chosen = list(getattr(campaign, "mailbox_ids", None) or [])
    if not chosen:
        return boxes[:1]
    return [m for m in boxes if m.id in chosen]


def eligible(session, campaign):
    return eligible_from(usable(session), campaign)


# ---------------------------------------------------------------------- daily limits and rotation

def sent_today(session, s):
    """{mailbox_id: emails sent from it since local midnight}: campaign emails, one-to-one emails and
    warm-up emails, so a mailbox's limit covers everything it sends."""
    from app.models import WarmupEmail
    since = app_settings.local_midnight_utc(s)
    out = dict(session.query(Message.mailbox_id, func.count(Message.id))
               .filter(Message.status == "sent", Message.mailbox_id.isnot(None), Message.sent_at >= since)
               .group_by(Message.mailbox_id).all())
    by_email = {m.email: m.id for m in session.query(Mailbox)}
    for sender, n in (session.query(func.lower(ConversationMessage.sender), func.count(ConversationMessage.id))
                      .filter(ConversationMessage.channel == "email", ConversationMessage.direction == "out",
                              ConversationMessage.sequence_message_id.is_(None),
                              ConversationMessage.status.in_(("sent", "delivered", "read")),
                              ConversationMessage.sent_at >= since)
                      .group_by(func.lower(ConversationMessage.sender))):
        if sender in by_email:
            out[by_email[sender]] = out.get(by_email[sender], 0) + n
    for mb_id, n in (session.query(WarmupEmail.mailbox_id, func.sum(WarmupEmail.recipient_count))
                     .filter(WarmupEmail.direction == "out", WarmupEmail.status == "sent",
                             WarmupEmail.sent_at >= since)
                     .group_by(WarmupEmail.mailbox_id)):
        out[mb_id] = out.get(mb_id, 0) + int(n or 0)
    return out


# ---------------------------------------------------------------------- warm-up ramp

def ramp_day(mb, s=None, today=None):
    """Day number of the mailbox's ramp (0 = first day), or None when the ramp is off."""
    if not mb.warmup_enabled:
        return None
    today = today or app_settings.local_today(s)
    return max(0, (today - (mb.warmup_start_date or today)).days)


def ramp_limit(mb, s=None, today=None):
    """Today's ramp limit: start + increase per day, never above the target. None when the ramp is off."""
    day = ramp_day(mb, s, today)
    if day is None:
        return None
    start = mb.warmup_start_limit or 10
    target = max(start, mb.warmup_target or start)
    return min(target, start + (mb.warmup_increase or 0) * day)


def ramp_days_to_target(mb):
    start = mb.warmup_start_limit or 10
    target = max(start, mb.warmup_target or start)
    inc = mb.warmup_increase or 0
    return 0 if not inc else -(-(target - start) // inc)


def limit_today(mb, s=None, today=None):
    """Emails this mailbox may send today: the lower of its fixed daily limit and its ramp (None = no limit)."""
    limits = [x for x in (mb.daily_limit, ramp_limit(mb, s, today)) if x]
    return min(limits) if limits else None


def has_room(mb, counts, s=None, need=1):
    """True when the mailbox can send `need` more emails today (one email per recipient)."""
    limit = limit_today(mb, s)
    return not limit or counts.get(mb.id, 0) + need <= limit


def campaigns_without_room(session, s):
    """Active campaigns that cannot send right now: no usable mailbox, or every one is at its daily limit."""
    boxes, counts, out = usable(session), sent_today(session, s), []
    for c in session.query(Campaign).filter(Campaign.status == "active"):
        if not any(has_room(m, counts, s) for m in eligible_from(boxes, c)):
            out.append(c.id)
    return out


def previous_mailbox_id(session, enrollment):
    """Mailbox that sent the latest email to this enrollment (None if nothing was sent yet)."""
    if enrollment is None or not enrollment.id:
        return None
    row = (session.query(Message.mailbox_id)
           .filter(Message.enrollment_id == enrollment.id, Message.status == "sent", Message.mailbox_id.isnot(None))
           .order_by(Message.position.desc()).first())
    return row[0] if row else None


def choose(session, campaign, enrollment, s, enforce_limit=True, mailbox_id=None):
    """Mailbox for the next campaign email, or None.

    A mailbox chosen for this email (mailbox_id) is used if it is active and can send (None while it is at
    its daily limit). Otherwise: stay on the mailbox used for this person before, else the eligible mailbox
    that has sent the fewest emails today. enforce_limit=False (send now / retry by hand) may exceed a
    mailbox's daily limit.
    """
    counts = sent_today(session, s)
    if mailbox_id:
        pinned = next((m for m in usable(session) if m.id == mailbox_id), None)
        if pinned:
            return pinned if (not enforce_limit or has_room(pinned, counts, s)) else None
    boxes = eligible(session, campaign)
    room = [m for m in boxes if has_room(m, counts, s)]
    pool = room or ([] if enforce_limit else boxes)
    if not pool:
        return None
    prev = previous_mailbox_id(session, enrollment)
    for m in pool:
        if m.id == prev:
            return m
    return min(pool, key=lambda m: (counts.get(m.id, 0), m.id))


def full_today(session, s):
    """Ids of mailboxes that reached their daily limit today."""
    counts = sent_today(session, s)
    limited = session.query(Mailbox).filter(or_(Mailbox.daily_limit.isnot(None), Mailbox.warmup_enabled == True))  # noqa: E712
    return [m.id for m in limited if not has_room(m, counts, s)]


def find(session, value):
    """Mailbox by email address or id (as written in an import file), or None."""
    v = str(value or "").strip().lstrip("#").lower()
    if not v:
        return None
    if v.isdigit():
        return session.get(Mailbox, int(v))
    return session.query(Mailbox).filter(func.lower(Mailbox.email) == v).first()


def for_conversation(session, conv, mailbox_id=None):
    """Mailbox for a one-to-one email: the one asked for, else the one that last wrote in this thread,
    else the default. None when no mailbox can send."""
    boxes = usable(session)
    if mailbox_id:
        for m in boxes:
            if m.id == mailbox_id:
                return m
        raise ValueError("That mailbox is not available: choose an active mailbox with SMTP set up.")
    last = (session.query(ConversationMessage.sender)
            .filter(ConversationMessage.conversation_id == conv.id, ConversationMessage.direction == "out",
                    ConversationMessage.sender.isnot(None))
            .order_by(ConversationMessage.id.desc()).first())
    if last:
        for m in boxes:
            if m.email == (last[0] or "").lower():
                return m
    return boxes[0] if boxes else None


# ---------------------------------------------------------------------- management (panel)

def _port(value, default, label):
    value = (str(value).strip() if value is not None else "")
    if not value:
        return default
    try:
        port = int(value)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise ValueError(f"{label} must be a number between 1 and 65535.")
    return port


def save(session, mb, data, actor=None):
    """Create (mb is None) or update a mailbox from form-like `data`. Blank passwords keep the stored ones.
    Raises ValueError with a message for the user. Does not commit."""
    creating = mb is None
    if creating:
        mb = Mailbox()
    if not mb.from_env:
        data = _apply_provider(data)
    if mb.from_env:
        values = {"name": (data.get("name") or mb.name).strip()[:200],
                  "daily_limit": _limit(data.get("daily_limit")),
                  "status": data.get("status") if data.get("status") in ("active", "disabled") else mb.status}
        if not values["name"]:
            raise ValueError("Enter a name for the mailbox.")
    else:
        name = (data.get("name") or "").strip()
        email = normalize.email(data.get("email"))
        if not name:
            raise ValueError("Enter a name for the mailbox.")
        if not email:
            raise ValueError("Enter the mailbox's email address.")
        clash = session.query(Mailbox).filter(func.lower(Mailbox.email) == email, Mailbox.id != (mb.id or 0)).first()
        if clash:
            raise ValueError(f"{email} is already set up as '{clash.name}'.")
        host = (data.get("smtp_host") or "").strip()
        if not host:
            raise ValueError("Enter the outgoing (SMTP) server.")
        if creating and not (data.get("smtp_password") or ""):
            raise ValueError("Enter the mailbox password.")
        values = {
            "name": name[:200], "email": email, "smtp_host": host[:300],
            "smtp_port": _port(data.get("smtp_port"), 587, "SMTP port"),
            "smtp_user": (data.get("smtp_user") or "").strip()[:320] or None,
            "imap_host": (data.get("imap_host") or "").strip()[:300] or None,
            "imap_port": _port(data.get("imap_port"), 993, "IMAP port"),
            "imap_user": (data.get("imap_user") or "").strip()[:320] or None,
            "daily_limit": _limit(data.get("daily_limit")),
            "status": data.get("status") if data.get("status") in ("active", "disabled") else (mb.status or "active"),
        }
        for field in PASSWORD_FIELDS:                      # blank = keep what is stored
            if data.get(field):
                values[field] = data[field]
    before = audit.diff(mb, values.keys()) if not creating else {}
    for k, v in values.items():
        setattr(mb, k, v)
    if creating:
        session.add(mb)
    session.flush()
    shown = {k: v for k, v in values.items() if k not in PASSWORD_FIELDS}
    audit.record(session, actor, "create" if creating else "update", "mailbox", mb.id,
                 shown if creating else audit.changes(before, audit.diff(mb, shown.keys())))
    return mb


def parse_google_lines(text):
    """[(name, email, password, line)] from `Name <email> app password` or `email app password` lines."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if "<" in line and ">" in line:
            head, rest = line.split(">", 1)
            name, addr = parseaddr(head + ">")
        else:
            parts = line.replace(",", " ").split()
            addr, rest, name = (parts[0] if parts else ""), " ".join(parts[1:]), ""
        addr = normalize.email(addr)
        if addr and not name:
            name = addr.split("@")[0].replace(".", " ").replace("_", " ").title()
        out.append((name.strip(), addr, re.sub(r"[\s,]+", "", rest or ""), line))
    return out


def add_google_many(session, text, daily_limit=None, warmup_on=False, actor=None):
    """Add several Google mailboxes at once. Returns (added mailboxes, problems[]). No commit."""
    from app import warmup
    added, problems = [], []
    for name, addr, password, line in parse_google_lines(text):
        shown = line.split(">")[0] + ">" if ">" in line else (addr or line.split()[0])
        if not addr:
            problems.append(f"'{shown}' has no valid email address.")
            continue
        if not password:
            problems.append(f"{addr}: the app password is missing.")
            continue
        try:
            mb = save(session, None, {"provider": "google", "name": name, "email": addr,
                                      "smtp_password": password, "daily_limit": daily_limit or ""}, actor)
        except ValueError as e:
            problems.append(f"{addr}: {e}")
            continue
        if warmup_on:
            warmup.save_mailbox(session, mb, {"warmup_enabled": "1", "warmup_seed": "1"}, actor)
        added.append(mb)
    return added, problems


def _limit(value):
    value = (str(value).strip() if value is not None else "")
    if not value:
        return None
    try:
        n = int(value)
    except ValueError:
        n = 0
    if n < 1:
        raise ValueError("The daily limit must be a whole number of 1 or more, or blank for no limit.")
    return n


def delete(session, mb, actor=None):
    if mb.from_env:
        raise ValueError("The mailbox from the server's .env file cannot be deleted. Disable it instead.")
    used = [c.name for c in session.query(Campaign).all() if mb.id in (c.mailbox_ids or [])]
    if used:
        raise ValueError(f"Campaign(s) {', '.join(used)} send from this mailbox. Remove it there first, "
                         "or disable the mailbox instead.")
    audit.record(session, actor, "delete", "mailbox", mb.id, {"email": mb.email})
    session.delete(mb)


def send_test(mb, to, s):
    """Send a short test email through this mailbox. Raises mailer.SendError."""
    msg, _ = mailer.build_message(
        to_email=to, to_name="", subject="Test email from your outreach panel",
        plain=f"If you can read this, sending from {mb.email} works.",
        html_doc=f"<p>If you can read this, sending from {mb.email} works.</p>",
        sender_name=s["sender_name"], reply_to=s["reply_to"] or None, from_email=mb.email)
    mailer.deliver(msg, to, mb)


def test_imap(mb):
    """Log in to the mailbox's IMAP server. Raises ValueError / OSError / imaplib errors."""
    creds = imap_creds(mb)
    if not creds:
        raise ValueError("IMAP is not set up for this mailbox, so its replies are not read.")
    host, port, user, pw = creds
    imap = imaplib.IMAP4_SSL(host, port, timeout=10)
    try:
        imap.login(user, pw)
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def public(mb, counts=None, s=None):
    """Mailbox as JSON for the API / MCP: never any password."""
    counts = counts if counts is not None else {}
    return {"id": mb.id, "name": mb.name, "email": mb.email, "status": mb.status,
            "can_send": bool(smtp_creds(mb)), "reads_replies": bool(imap_creds(mb)),
            "daily_limit": mb.daily_limit, "limit_today": limit_today(mb, s), "sent_today": counts.get(mb.id, 0),
            "from_env": mb.from_env,
            "warmup": {"ramp": bool(mb.warmup_enabled), "ramp_day": ramp_day(mb, s),
                       "ramp_limit_today": ramp_limit(mb, s), "ramp_target": mb.warmup_target if mb.warmup_enabled else None,
                       "seed_emails": bool(mb.warmup_seed), "note": mb.warmup_note}}
