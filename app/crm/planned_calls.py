"""Phone calls the AI agent makes later: a list of people, a script and a time.

The worker works through what is due, one call after the other. A website that was not checked yet is checked first,
so the agent knows the report. Everything that decides whether somebody may be called is asked again at the moment
of the call (`claude_calls.approve`).

Somebody who has not agreed to AI calls can be on the list too, as `waiting`: we ask them ourselves, and nobody is rung
before their yes is recorded (`agreed`, or on their page). Their call then becomes `planned`.
"""
import traceback
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import phonenumbers

from app import config
from app import settings as app_settings
from app.clock import utcnow
from app.crm import agent_phone, audit, call_agent, calls, claude_calls, normalize
from app.crm import people as people_svc
from app.models import AgentCall, Consent, Person, PlannedCall

STATUSES = ("waiting", "planned", "calling", "called", "skipped", "failed", "cancelled")
OPEN = ("waiting", "planned", "calling")
MAX_PEOPLE = 50
MAX_AHEAD = timedelta(days=90)
WEBSITE_WAIT = timedelta(minutes=4)      # then the call is made without the report
GIVE_UP_DAYS = 3                         # still not possible (weekend, limit): don't surprise them much later
STUCK_AFTER = timedelta(minutes=5)
RETRY_OUTCOMES = ("voicemail", "no_answer")      # nobody to talk to: try again (settings ai_retry_days / ai_retry_times)
SAID_YES = {"whatsapp": "on WhatsApp", "email": "by email", "phone": "on the phone", "in_person": "in person"}


def create(session, script, people=(), own_phone=None, company=None, call_at=None, actor=None, now=None):
    """Plan one call per person, or one to our own phone. All or nothing: every problem is named at once. Without
    `call_at` they are made as soon as possible. People who have not agreed yet wait for their yes. No commit."""
    now = now or utcnow()
    people = list(dict.fromkeys(people))
    if not call_agent.configured():
        raise ValueError("The AI agent is not set up yet: GEMINI_API_KEY is missing.")
    if bool(people) == bool(own_phone):
        raise ValueError("Choose at least one person, or one of your own phones.")
    if len(people) > MAX_PEOPLE:
        raise ValueError(f"At most {MAX_PEOPLE} people at once.")
    if call_at is not None:
        _check_time(call_at, now)
    when, problems = call_at or now, []
    if own_phone:
        own_phone = normalize.phone(own_phone)
        if own_phone not in claude_calls.own_phones(session):
            raise ValueError("That is not one of your own phones. They are listed under Calls > When someone calls.")
    for person in people:
        try:
            _check(session, person, when if call_at is not None else None)
        except ValueError as e:
            problems.append(f"{person.display_name}: {e}")
    if problems:
        raise ValueError("Nothing was planned. " + " ".join(problems))
    rows = [PlannedCall(script_id=script.id, person_id=person.id if person is not None else None, own_phone=own_phone or None,
                        company_id=company.id if own_phone and company is not None else None, call_at=when,
                        status="planned" if person is None or _has_agreed(session, person) else "waiting",
                        created_by=(actor.description if actor else "system")[:200]) for person in people or [None]]
    session.add_all(rows)
    session.flush()
    for row in rows:
        call_agent.website_ready(session, _company(row), actor)            # start missing checks now: ready in time
        audit.record(session, actor, "plan", "planned_call", row.id, {"person_id": row.person_id, "own_phone": row.own_phone,
                                                                      "script": script.name, "call_at": when})
    return rows


def _check_time(call_at, now):
    if call_at < now - timedelta(minutes=1):
        raise ValueError("That time has passed.")
    if call_at > now + MAX_AHEAD:
        raise ValueError(f"Calls can be planned at most {MAX_AHEAD.days} days ahead.")


def _check(session, person, when):
    number = calls.number_for(person)
    if not number:
        raise ValueError("no phone number.")
    if person.do_not_contact:
        raise ValueError("marked do-not-contact.")
    if not _has_agreed(session, person):
        out = sorted(c.channel for c in person.consents if c.status == "revoked")
        if out:
            raise ValueError(f"opted out ({', '.join(out)}), so don't ask them for a call.")
    if when is not None:
        claude_calls.check_hours(session, normalize.phone(number), when)
    if session.query(PlannedCall.id).filter(PlannedCall.person_id == person.id,
                                            PlannedCall.status.in_(OPEN)).first():
        raise ValueError("already has a planned call.")


def _has_agreed(session, person):
    return people_svc.consent_status(session, person, "phone") == "granted"


def agreed(session, row, how, actor=None, now=None):
    """The person said yes to us: record it as their permission and let the call go ahead. No commit."""
    if how not in SAID_YES:
        raise ValueError("Say how they agreed.")
    if row.status != "waiting":
        raise ValueError(f"This call is not waiting for a yes: it is {row.status}.")
    people_svc.set_consent(session, row.person, "phone", "granted", f"Said yes to an AI call {SAID_YES[how]}", actor)
    session.flush()
    _release(session, now or utcnow())
    session.expire(row)
    return row


def retries(session):
    """{days, times}: when and how often a call that reached nobody is tried again (set on the AI agent page)."""
    s = app_settings.load(session)
    return {"days": max(0, s["ai_retry_days"] or 0), "times": max(0, s["ai_retry_times"] or 0)}


def save_retries(session, days, times, actor=None):
    """No commit."""
    try:
        days, times = int(str(days).strip()), int(str(times).strip())
    except ValueError:
        raise ValueError("Write the days and the number of tries as numbers.") from None
    if not (0 <= days <= 30 and 0 <= times <= 5):
        raise ValueError("Call again after 0 to 30 days (0: never), at most 5 more times.")
    values = {"ai_retry_days": days, "ai_retry_times": times}
    app_settings.save_many(session, values)
    audit.record(session, actor, "update", "settings", "ai_call_retries", values)


def follow_up(session, now=None):
    """Plan the next try for calls that reached an answering machine or nobody. Once per call; not for rehearsals,
    not when another call to them is already on the list. No commit. Returns the new rows."""
    now = now or utcnow()
    rule = retries(session)
    done = (session.query(PlannedCall).join(AgentCall, AgentCall.id == PlannedCall.agent_call_id)
            .filter(PlannedCall.status == "called", PlannedCall.followed_up == False,  # noqa: E712
                    AgentCall.turn == "over", AgentCall.status.notin_(("waiting", "live"))).all())   # outcome is known
    made = []
    for row in done:
        again = (rule["days"] and row.person_id and row.agent_call.outcome in RETRY_OUTCOMES
                 and row.attempt <= rule["times"])
        if again and session.query(PlannedCall).filter(PlannedCall.person_id == row.person_id,
                                                       PlannedCall.status.in_(OPEN)).count():
            again = False                               # somebody planned the next call already
        if not _change(session, row, {"followed_up": True}, was="called"):
            continue
        if not again:
            continue
        was = call_agent.OUTCOMES.get(row.agent_call.outcome, row.agent_call.outcome).lower()
        when = max(row.call_at, row.agent_call.created_at) + timedelta(days=rule["days"])
        new = PlannedCall(script_id=row.script_id, person_id=row.person_id, company_id=row.company_id, call_at=when,
                          status="planned", attempt=row.attempt + 1, created_by="call again",
                          note=f"Try {row.attempt + 1}: {was} on {row.agent_call.created_at:%d %b}.")
        session.add(new)
        made.append(new)
    session.flush()
    for new in made:
        audit.record(session, None, "create", "planned_call", new.id, {"person_id": new.person_id, "retry": new.attempt})
    return made


def change_script(session, row, script, actor=None):
    """Another script for a call that has not started. No commit."""
    if script is None:
        raise ValueError("Choose a script.")
    if row.script_id == script.id:
        return row
    before = row.script_id
    if not any(_change(session, row, {"script_id": script.id}, was=s) for s in ("waiting", "planned")):
        raise ValueError(f"The script can't be changed any more: this call is {row.status}.")
    audit.record(session, actor, "update", "planned_call", row.id, {"script_from": before, "script_to": script.id})
    return row


def bulk(session, rows, action, how=None, actor=None, now=None, script=None):
    """'agreed' or 'remove' for several calls on the list. Calls that are past that step are left alone. Returns
    (done, left). No commit."""
    if action not in ("agreed", "remove", "script"):
        raise ValueError("Choose what to do with the ticked calls.")
    if action == "agreed" and how not in SAID_YES:
        raise ValueError("Say how they agreed.")
    if action == "script" and script is None:
        raise ValueError("Choose a script.")
    done = left = 0
    for row in rows:
        session.refresh(row)                            # one yes moves a person's other calls on too
        try:
            if action == "agreed":
                agreed(session, row, how, actor, now)
            elif action == "script":
                change_script(session, row, script, actor)
            else:
                cancel(session, row, actor)
            done += 1
        except ValueError:
            left += 1
    return done, left


def _release(session, now):
    """Move waiting calls on once the person decided, wherever that was recorded."""
    waiting = (session.query(PlannedCall, Consent.status, Person.do_not_contact).join(Person, Person.id == PlannedCall.person_id)
               .outerjoin(Consent, (Consent.person_id == Person.id) & (Consent.channel == "phone"))
               .filter(PlannedCall.status == "waiting", Consent.status.isnot(None) | (Person.do_not_contact == True)))  # noqa: E712
    for row, consent, blocked in waiting.all():
        if blocked or consent == "revoked":
            _change(session, row, {"status": "cancelled", "note": "They don't want to be called."}, was="waiting")
        elif consent == "granted":
            _change(session, row, {"status": "planned", "note": None, "call_at": max(row.call_at, now)}, was="waiting")


def ask(row):
    """What we send somebody to ask for their yes: {text, whatsapp}. whatsapp: a link that opens the chat with the text
    in it, None for a landline and when their number is known not to be on WhatsApp."""
    from app.services import WA_STATUS_TAGS
    p, minutes = row.person, min(row.script.max_minutes, 3)
    about = f"the {p.company.name} website" if p.company else "your website"
    number = f" It would ring from {config.TWILIO_VOICE_FROM}." if config.TWILIO_VOICE_FROM else ""
    text = (f"Hi {p.first_name or 'there'}, this is {row.script.caller_company}. Can our AI assistant call you for about {minutes} "
            f"minutes about {about}?{number} Please reply YES or NO.")
    phone = normalize.phone(calls.number_for(p))
    off = {t.name for t in p.tags} & {WA_STATUS_TAGS["invalid"], WA_STATUS_TAGS["none"]} or _landline(phone)
    return {"text": text, "whatsapp": f"https://wa.me/{phone.lstrip('+')}?text={quote(text)}" if phone and not off else None}


def _landline(phone):
    try:
        return phonenumbers.number_type(phonenumbers.parse(phone or "")) == phonenumbers.PhoneNumberType.FIXED_LINE
    except phonenumbers.NumberParseException:
        return False


def _company(row):
    return row.person.company if row.person is not None else row.company


def _change(session, row, values, was="planned"):
    """Change a row only while it is still in the state we saw. False when somebody was faster."""
    n = (session.query(PlannedCall).filter(PlannedCall.id == row.id, PlannedCall.status == was)
         .update({**values, "updated_at": utcnow()}, synchronize_session=False))
    session.expire(row)
    return bool(n)


def cancel(session, row, actor=None):
    if not any(_change(session, row, {"status": "cancelled", "note": None}, was=s) for s in ("waiting", "planned")):
        raise ValueError(f"This call can't be cancelled any more: it is {row.status}.")
    audit.record(session, actor, "cancel", "planned_call", row.id, {"person_id": row.person_id})
    return row


def reschedule(session, row, call_at, actor=None, now=None):
    """Another time for a call that has not started; one that waits for a yes keeps waiting. No commit."""
    if call_at is None:
        raise ValueError("Write the new time as date and hour.")
    _check_time(call_at, now or utcnow())
    if row.person is not None:
        claude_calls.check_hours(session, normalize.phone(calls.number_for(row.person)), call_at)
    before = row.call_at
    if not any(_change(session, row, {"call_at": call_at, "note": None}, was=s) for s in ("waiting", "planned")):
        raise ValueError(f"The time can't be changed any more: this call is {row.status}.")
    audit.record(session, actor, "reschedule", "planned_call", row.id, {"person_id": row.person_id, "from": before, "to": call_at})
    return row


def their_zone(row, at=None):
    """The time zone of the person to call, None for our own phone and when their number doesn't tell."""
    number = normalize.phone(calls.number_for(row.person)) if row.person is not None else None
    return claude_calls.zone(number, at or row.call_at) if number else None


def from_their_time(row, typed):
    """What was typed in a date and time field, as the clock shows it where the person is -> naive UTC, or None."""
    try:
        local = datetime.strptime((typed or "").strip(), "%Y-%m-%dT%H:%M")
    except ValueError:
        return None
    tz = their_zone(row, local)
    if tz is None:
        raise ValueError("Their time zone is not known: give the time in yours.")
    return local.replace(tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)


def time_field(row, settings):
    """How the page asks for another time: {value, theirs}. theirs: their clock differs from ours, so both are offered."""
    tz, ours = their_zone(row), app_settings.to_local(row.call_at, settings)
    there = row.call_at.replace(tzinfo=timezone.utc).astimezone(tz) if tz else ours
    theirs = there.utcoffset() != ours.utcoffset()
    return {"value": (there if theirs else ours).strftime("%Y-%m-%dT%H:%M"), "theirs": theirs}


def query(session, status=None):
    q = session.query(PlannedCall)
    if status and status != "all":
        if status not in STATUSES:
            raise ValueError(f"status must be one of: {', '.join(STATUSES)}, all.")
        q = q.filter(PlannedCall.status == status)
    return q.order_by(PlannedCall.call_at.desc(), PlannedCall.id.desc())


def for_panel(session, now=None):
    """Everything still to come, then what happened in the last week."""
    since = (now or utcnow()) - timedelta(days=7)
    rows = query(session).filter((PlannedCall.status.in_(OPEN)) | (PlannedCall.updated_at >= since)
                                 | (PlannedCall.created_at >= since)).limit(100).all()
    waiting = [r for r in rows if r.status in OPEN]
    return sorted(waiting, key=lambda r: (r.call_at, r.id)) + [r for r in rows if r not in waiting]


# ---------------------------------------------------------------------- the worker

def run_due(session, now=None):
    """Place the next call that is due and possible. Commits. Returns the PlannedCall that was tried, or None."""
    now = now or utcnow()
    session.query(PlannedCall).filter(PlannedCall.status == "calling", PlannedCall.updated_at < now - STUCK_AFTER).update(
        {"status": "failed", "note": "Interrupted while calling: look at the call log before you call again."},
        synchronize_session=False)
    _release(session, now)
    follow_up(session, now)
    session.commit()
    if app_settings.load(session)["sending_paused"] or claude_calls.busy(session, now):
        return None
    due = (session.query(PlannedCall).filter(PlannedCall.status == "planned", PlannedCall.call_at <= now)
           .order_by(PlannedCall.call_at, PlannedCall.id).limit(50).all())
    patience = max(GIVE_UP_DAYS, claude_calls.longest_break(claude_calls.hours(session)) + 1)     # at least until the next open day
    for row in due:
        if now - row.call_at > timedelta(days=patience):
            _change(session, row, {"status": "skipped", "note": f"Not possible for {patience} days. {row.note or ''}".strip()})
            session.commit()
            continue
        ready = call_agent.website_ready(session, _company(row))
        session.commit()
        if not ready and now - max(row.call_at, row.created_at) < WEBSITE_WAIT:
            _note(session, row, "Checking their website first.")
            continue                                    # somebody else's website may be ready
        if _place(session, row, now):
            return row
    return None


def _note(session, row, text):
    if row.note != text:
        _change(session, row, {"note": text})
        session.commit()


def _place(session, row, now):
    """True when the call was tried; False when it has to wait."""
    if not _change(session, row, {"status": "calling", "note": None}):
        session.rollback()
        return False
    session.commit()
    row_id = row.id
    actor = audit.Actor("system", label=f"planned by {row.created_by or 'system'}")
    try:
        call = agent_phone.start(session, row.script, person=row.person, own_phone=row.own_phone, company=row.company, actor=actor,
                                 now=now)
        values = {"status": "called", "agent_call_id": call.id, "note": None}
    except claude_calls.NotNow as e:
        session.rollback()
        values = {"status": "planned", "note": str(e)}
    except calls.CallBlocked as e:
        session.rollback()
        values = {"status": "skipped", "note": str(e)}
    except ValueError as e:
        session.rollback()
        values = {"status": "failed", "note": str(e)}
    except Exception:  # noqa: BLE001 - one bad row must not stop the others
        session.rollback()
        print("planned call error:", traceback.format_exc(), flush=True)
        values = {"status": "failed", "note": "Something went wrong; the worker log has the details."}
    row = session.get(PlannedCall, row_id)
    _change(session, row, values, was="calling")
    session.commit()
    if values["status"] != "planned":
        print(f"planned call {row_id}: {values['status']}{' - ' + values['note'] if values['note'] else ''}", flush=True)
    return values["status"] != "planned"
