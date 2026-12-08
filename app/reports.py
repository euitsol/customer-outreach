"""Email report: what happened to campaign emails, by mailbox, by campaign and by day.

An email counts once per outcome (three opens of one email are one "opened"), on the day the outcome first
happened. The mailbox of a reply, bounce or unsubscribe is the mailbox that sent the email it belongs to."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, select

from app import settings as app_settings
from app.models import Campaign, Enrollment, Event, Mailbox, Message

STATUSES = [("sent", "Sent"), ("failed", "Failed"), ("opened", "Opened"), ("clicked", "Clicked"),
            ("replied", "Replied"), ("bounced", "Bounced"), ("unsubscribed", "Unsubscribed")]
TYPES = tuple(k for k, _ in STATUSES)
RATES = ("opened", "clicked", "replied", "bounced", "unsubscribed")   # shown as a share of the emails sent
NO_MAILBOX = "Mailbox not recorded"


def utc_range(s, start=None, end=None):
    """Local dates `start`..`end` (both included) as naive UTC (from, before); None = open ended."""
    tz = app_settings.tz_of(s)

    def at(d):
        return datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    return (at(start) if start else None), (at(end + timedelta(days=1)) if end else None)


def _first():
    """One row per email and outcome: (enrollment, stage, type, first time it happened)."""
    return (select(Event.enrollment_id, Event.stage, Event.type, func.min(Event.created_at).label("at"))
            .where(Event.type.in_(TYPES))
            .group_by(Event.enrollment_id, Event.stage, Event.type).subquery())


def _filtered(q, first, since, until, campaign_id, mailbox_id):
    q = (q.join(Enrollment, Enrollment.id == first.c.enrollment_id)
         .join(Campaign, Campaign.id == Enrollment.campaign_id)
         .outerjoin(Message, and_(Message.enrollment_id == first.c.enrollment_id, Message.position == first.c.stage))
         .filter(Campaign.channel != "whatsapp"))
    if since is not None:
        q = q.filter(first.c.at >= since)
    if until is not None:
        q = q.filter(first.c.at < until)
    if campaign_id:
        q = q.filter(Enrollment.campaign_id == campaign_id)
    if mailbox_id:
        q = q.filter(Message.mailbox_id == mailbox_id)
    return q


def _blank():
    return {t: 0 for t in TYPES}


def with_rates(counts):
    """Counts plus `<outcome>_rate` in percent of sent (None when nothing was sent)."""
    out = dict(counts)
    sent = counts.get("sent") or 0
    for t in RATES:
        out[t + "_rate"] = round(100.0 * counts.get(t, 0) / sent, 1) if sent else None
    return out


def _by_sent(row):
    return -row["sent"], row["name"].lower()


def build(session, s, start=None, end=None, campaign_id=None, mailbox_id=None):
    """{"total": counts, "mailboxes": [...], "campaigns": [...], "days": [...]} for local dates start..end.

    Mailbox and campaign rows are sorted by emails sent (most first); days are newest first and only list
    days on which something happened."""
    since, until = utc_range(s, start, end)
    first = _first()
    q = _filtered(session.query(first.c.type, first.c.at, Message.mailbox_id, Enrollment.campaign_id),
                  first, since, until, campaign_id, mailbox_id)
    total, by_box, by_campaign, by_day = _blank(), {}, {}, {}
    for typ, at, box_id, camp_id in q.yield_per(5000):
        day = app_settings.to_local(at, s).date()
        total[typ] += 1
        for bucket, key in ((by_box, box_id), (by_campaign, camp_id), (by_day, day)):
            bucket.setdefault(key, _blank())[typ] += 1

    boxes = {m.id: m for m in session.query(Mailbox).filter(Mailbox.id.in_([k for k in by_box if k]))} if by_box else {}
    camps = ({c.id: c for c in session.query(Campaign).filter(Campaign.id.in_(list(by_campaign)))}
             if by_campaign else {})
    mailboxes = []
    for box_id, counts in by_box.items():
        mb = boxes.get(box_id)
        mailboxes.append({"id": box_id if mb else None, "name": mb.name if mb else NO_MAILBOX,
                          "email": mb.email if mb else "", **with_rates(counts)})
    campaigns = [{"id": cid, "name": camps[cid].name if cid in camps else f"Campaign {cid}", **with_rates(c)}
                 for cid, c in by_campaign.items()]
    days = [{"date": d, **with_rates(c)} for d, c in sorted(by_day.items(), reverse=True)]
    return {"total": with_rates(total), "mailboxes": sorted(mailboxes, key=_by_sent),
            "campaigns": sorted(campaigns, key=_by_sent), "days": days}


def emails_query(session, s, start=None, end=None, campaign_id=None, mailbox_id=None, status=None):
    """The emails behind the numbers, newest first: rows of
    (type, at, stage, enrollment_id, email, campaign_id, campaign, mailbox, subject)."""
    since, until = utc_range(s, start, end)
    first = _first()
    q = _filtered(
        session.query(first.c.type.label("type"), first.c.at.label("at"), first.c.stage.label("stage"),
                      Enrollment.id.label("enrollment_id"), Enrollment.email.label("email"),
                      Campaign.id.label("campaign_id"), Campaign.name.label("campaign"),
                      Mailbox.email.label("mailbox"), Message.sent_subject.label("subject")),
        first, since, until, campaign_id, mailbox_id).outerjoin(Mailbox, Mailbox.id == Message.mailbox_id)
    if status in TYPES:
        q = q.filter(first.c.type == status)
    return q.order_by(first.c.at.desc(), first.c.enrollment_id.desc())
