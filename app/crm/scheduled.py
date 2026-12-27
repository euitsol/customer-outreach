"""One-to-one emails that go out later (a follow-up in three days, a proposal on Monday at 9:00).

Created by Claude over MCP, sent by the worker with `conversations.send`, so opt-outs, the thread, the mailbox
choice and the inbox log are the same as for an email sent now. Campaigns have their own schedule.

Emails the AI agent promised on the phone start as `draft`: the worker never sends those. Somebody reads them in the
Outbox first (`approve`)."""
import traceback
from datetime import timedelta

from app import mailboxes, mailer, merge, settings as app_settings
from app.clock import utcnow
from app.crm import audit, conversations as conv_svc
from app.models import Conversation, ConversationMessage, ScheduledEmail

STATUSES = ("draft", "scheduled", "sending", "sent", "skipped", "failed", "cancelled")
MAX_ATTEMPTS = 3
MAX_AHEAD = timedelta(days=366)
STUCK_AFTER = timedelta(minutes=15)
MAYBE_SENT = "It may or may not have gone out: check the mailbox's Sent folder before sending it again."


# ---------------------------------------------------------------------- create / change / cancel

def _check_time(send_at, now):
    if send_at is None:
        raise ValueError("send_at is required (ISO 8601, e.g. 2026-11-03T09:30 in UTC, or with an offset).")
    if send_at <= now:
        raise ValueError(f"send_at is in the past (it is now {now:%Y-%m-%dT%H:%M} UTC).")
    if send_at > now + MAX_AHEAD:
        raise ValueError("send_at can be at most one year ahead.")


def _check_text(subject, body):
    if not body:
        raise ValueError("Write a message first.")
    if merge.VAR_RE.search(f"{subject or ''} {body}"):
        raise ValueError("Merge fields like {{first_name}} are only filled in for campaigns. Write the final text.")


def _check_mailbox(session, mailbox_id):
    if mailbox_id and mailbox_id not in {m.id for m in mailboxes.usable(session)}:
        raise ValueError("That mailbox is not available: choose an active mailbox with SMTP set up.")


def _check_subject(session, person, subject):
    """Without a subject the email answers the current thread, so there has to be one."""
    if subject:
        return
    q = (session.query(ConversationMessage.id).join(Conversation, Conversation.id == ConversationMessage.conversation_id)
         .filter(Conversation.person_id == person.id, Conversation.channel == "email",
                 ConversationMessage.subject.isnot(None)))
    if q.first() is None:
        raise ValueError("subject is required: there is no earlier email with this person to reply to.")


def create(session, person, *, body, send_at, only_if_no_reply, subject=None, mailbox_id=None, actor=None, draft=False):
    """`draft`: not sent before somebody approved it; `send_at` then only says when it was written."""
    subject, body = (subject or "").strip() or None, (body or "").strip()
    if not draft:
        _check_time(send_at, utcnow())
    _check_text(subject, body)
    conv_svc.check_allowed(session, person, "email")
    _check_mailbox(session, mailbox_id)
    _check_subject(session, person, subject)
    twin = (session.query(ScheduledEmail)
            .filter_by(person_id=person.id, send_at=send_at, body=body, status="scheduled").first())
    if twin:
        raise ValueError(f"This email is already scheduled for that time (id {twin.id}).")
    row = ScheduledEmail(person_id=person.id, mailbox_id=mailbox_id, subject=subject, body=body, send_at=send_at,
                         only_if_no_reply=bool(only_if_no_reply), status="draft" if draft else "scheduled", attempts=0,
                         created_by=(actor.description if actor else "system")[:200])
    session.add(row)
    session.flush()
    audit.record(session, actor, "draft" if draft else "schedule", "scheduled_email", row.id,
                 {"person_id": person.id, "subject": subject, "send_at": send_at})
    return row


def _change(session, row, values, was=("draft", "scheduled")):
    """Change a row only while it is still waiting: the worker may pick it up at any moment."""
    n = (session.query(ScheduledEmail).filter(ScheduledEmail.id == row.id, ScheduledEmail.status.in_(was))
         .update({**values, "updated_at": utcnow()}, synchronize_session=False))
    session.expire(row)
    if not n:
        raise ValueError(f"This email can't be changed any more: it is {row.status}.")


def update(session, row, *, subject=None, body=None, send_at=None, only_if_no_reply=None, mailbox_id=None, actor=None):
    """Only the values given change. subject="" makes the email a reply in the current thread."""
    values = {}
    if send_at is not None:
        _check_time(send_at, utcnow())
        values["send_at"] = send_at
    if subject is not None:
        values["subject"] = subject.strip() or None
        _check_subject(session, row.person, values["subject"])
    if body is not None:
        values["body"] = body.strip()
    if subject is not None or body is not None:
        _check_text(values.get("subject", row.subject), values.get("body", row.body))
    if only_if_no_reply is not None:
        values["only_if_no_reply"] = bool(only_if_no_reply)
    if mailbox_id is not None:
        _check_mailbox(session, mailbox_id)
        values["mailbox_id"] = mailbox_id
    if not values:
        raise ValueError("Nothing to change.")
    _change(session, row, values)
    audit.record(session, actor, "update", "scheduled_email", row.id,
                 {k: ("changed" if k == "body" else v) for k, v in values.items()})
    return row


def approve(session, row, *, subject, body, actor=None):
    """Somebody read the draft, as it is now or with their changes: send it with the worker's next round."""
    subject, body = (subject or "").strip() or None, (body or "").strip()
    _check_text(subject, body)
    _check_subject(session, row.person, subject)
    conv_svc.check_allowed(session, row.person, "email")
    _change(session, row, {"status": "scheduled", "send_at": utcnow(), "subject": subject, "body": body}, was=("draft",))
    audit.record(session, actor, "approve", "scheduled_email", row.id, {"person_id": row.person_id, "subject": subject})
    return row


def rewrite(session, row, old, new):
    """Replace the text of a draft, unless somebody changed, approved or discarded it in the meantime."""
    return bool(session.query(ScheduledEmail).filter(ScheduledEmail.id == row.id, ScheduledEmail.status == "draft",
                                                     ScheduledEmail.body == old)
                .update({"body": new, "updated_at": utcnow()}, synchronize_session=False))


def cancel(session, row, actor=None):
    _change(session, row, {"status": "cancelled"})
    audit.record(session, actor, "cancel", "scheduled_email", row.id, {"person_id": row.person_id})
    return row


# ---------------------------------------------------------------------- reading

def query(session, status=None, person_id=None):
    q = session.query(ScheduledEmail)
    if status and status != "all":
        if status not in STATUSES:
            raise ValueError(f"status must be one of: {', '.join(STATUSES)}, all.")
        q = q.filter(ScheduledEmail.status == status)
    if person_id:
        q = q.filter(ScheduledEmail.person_id == int(person_id))
    return q.order_by(ScheduledEmail.send_at, ScheduledEmail.id)


def drafts(session):
    return session.query(ScheduledEmail).filter(ScheduledEmail.status == "draft").order_by(ScheduledEmail.id).limit(100).all()


def for_panel(session, now=None):
    """What the Outbox shows: everything waiting, plus what failed or was held back in the last week."""
    since = (now or utcnow()) - timedelta(days=7)
    return (session.query(ScheduledEmail)
            .filter(ScheduledEmail.status.in_(("scheduled", "sending"))
                    | (ScheduledEmail.status.in_(("failed", "skipped")) & (ScheduledEmail.updated_at >= since)))
            .order_by(ScheduledEmail.send_at, ScheduledEmail.id).limit(200).all())


# ---------------------------------------------------------------------- sending (worker)

def _replied_since(session, row):
    """Has the person written to us, on any channel, since this email was planned?"""
    return (session.query(ConversationMessage.id)
            .join(Conversation, Conversation.id == ConversationMessage.conversation_id)
            .filter(Conversation.person_id == row.person_id, ConversationMessage.direction == "in",
                    ConversationMessage.created_at >= row.created_at).first()) is not None


def _claim(session, now):
    """Take the next due email. It is marked `sending` and committed first, so it can never go out twice."""
    while True:
        found = (session.query(ScheduledEmail.id)
                 .filter(ScheduledEmail.status == "scheduled", ScheduledEmail.send_at <= now)
                 .order_by(ScheduledEmail.send_at, ScheduledEmail.id).first())
        if found is None:
            return None
        n = (session.query(ScheduledEmail).filter(ScheduledEmail.id == found[0], ScheduledEmail.status == "scheduled")
             .update({"status": "sending", "updated_at": utcnow()}, synchronize_session=False))
        session.commit()
        if n:
            return session.get(ScheduledEmail, found[0], populate_existing=True)


def _send(session, row, s, now):
    if row.only_if_no_reply and _replied_since(session, row):
        row.status, row.error = "skipped", "Not sent: the person has written to us since this was scheduled."
        return
    actor = audit.Actor("system", label=f"scheduled by {row.created_by or 'system'}")
    try:
        m = conv_svc.send(session, row.person, "email", row.body, subject=row.subject, actor=actor, settings=s,
                          mailbox_id=row.mailbox_id)
    except conv_svc.SendBlocked as e:
        row.status, row.error = "failed", str(e)
    except mailer.SendError as e:
        row.attempts = (row.attempts or 0) + 1
        row.error = str(e)[:1000]
        if e.kind == "recipient" or row.attempts >= MAX_ATTEMPTS:
            row.status = "failed"
        else:
            row.status, row.send_at = "scheduled", now + timedelta(minutes=10 * row.attempts)
    else:
        row.status, row.error, row.sent_at, row.conversation_message_id = "sent", None, m.sent_at, m.id


def run_due(session, now=None):
    """Send what is due. The user picked the time, so the campaign send window and daily limits don't apply;
    "Pause all sending" does. Returns how many emails were handled."""
    now = now or utcnow()
    stuck = (session.query(ScheduledEmail)
             .filter(ScheduledEmail.status == "sending", ScheduledEmail.updated_at < now - STUCK_AFTER)
             .update({"status": "failed", "error": f"Sending was interrupted. {MAYBE_SENT}", "updated_at": now},
                     synchronize_session=False))
    session.commit()
    if stuck:
        print(f"scheduled emails: {stuck} interrupted", flush=True)
    done = 0
    while True:
        s = app_settings.load(session)
        if s["sending_paused"]:
            return done
        row = _claim(session, now)
        if row is None:
            return done
        row_id = row.id
        try:
            _send(session, row, s, now)
            session.commit()
        except Exception:
            session.rollback()
            print("scheduled email error:", traceback.format_exc(), flush=True)
            row = session.get(ScheduledEmail, row_id)
            row.status, row.error = "failed", f"Something went wrong while sending. {MAYBE_SENT}"
            session.commit()
        print(f"scheduled email {row.id}: {row.status}{' - ' + row.error if row.error else ''}", flush=True)
        done += 1
