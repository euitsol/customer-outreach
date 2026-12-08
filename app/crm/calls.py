"""Phone calls placed from the panel's softphone: who may be called, the call log, progress from Twilio.

A call is approved here first (`start`): the number is normalised, do-not-contact rules are applied and a
`calls` row is written. Only then does the browser dial, and Twilio's request for instructions is answered
(`connect`) only for a row that is waiting, so a browser can never ring a number that wasn't approved.
"""
from datetime import timedelta

from sqlalchemy import func, or_

from app import config
from app.channels import voice
from app.clock import utcnow
from app.crm import audit, normalize, people as people_svc
from app.models import Call, Person, User

# Twilio's words for how a call ended -> what the call log shows.
OUTCOMES = {"initiated": "Dialling", "ringing": "Ringing", "in-progress": "In call", "completed": "Answered",
            "busy": "Busy", "no-answer": "No answer", "failed": "Failed", "canceled": "Cancelled"}
MISSED = {"no-answer", "busy", "canceled"}      # an incoming call nobody picked up
FINAL = {"completed", "busy", "no-answer", "failed", "canceled"}
_RANK = {"initiated": 0, "ringing": 1, "in-progress": 2}
CONNECT_WITHIN = timedelta(minutes=2)      # the browser dials right after `start`; older rows are stale
STALE_AFTER = timedelta(hours=4)           # no call lasts this long: Twilio's final update never arrived


class CallBlocked(ValueError):
    """The call may not be placed (not set up, bad number, do-not-contact)."""


def outcome_label(call):
    label = OUTCOMES.get(call.status, call.status)
    if call.direction == "in" and call.status in MISSED:
        label = "Missed"
    if call.status == "completed" and call.duration_seconds:
        label += f" ({duration_text(call.duration_seconds)})"
    return label


def duration_text(seconds):
    m, s = divmod(int(seconds or 0), 60)
    return f"{m}:{s:02d}"


def number_for(person):
    """The number to ring for a person: their primary phone, else any phone / WhatsApp number on file."""
    if person.phone:
        return person.phone
    return next((cp.value for cp in person.contact_points
                 if cp.kind in ("phone", "whatsapp") and cp.status != "invalid"), None)


def start(session, *, number=None, person=None, user=None, actor=None):
    """Approve one outgoing call and log it. Returns the Call the browser may now dial. No commit."""
    if not voice.configured():
        raise CallBlocked("Calling is not set up yet (see Workspace > Integrations).")
    raw = (number or "").strip() or (number_for(person) if person is not None else "")
    if not raw:
        raise CallBlocked(f"{person.display_name} has no phone number." if person is not None
                          else "Enter a phone number.")
    to = normalize.phone(raw)
    if not (to and to.startswith("+") and to[1:].isdigit()):
        raise CallBlocked(f"'{raw}' is not a phone number we can dial. "
                          "Write it in international format, e.g. +353 87 123 4567.")
    if person is None:
        person = people_svc.find_by_phone(session, to)
    if person is not None:
        if person.do_not_contact:
            raise CallBlocked(f"{person.display_name} is marked do-not-contact.")
        if people_svc.consent_status(session, person, "phone") == "revoked":
            raise CallBlocked(f"{person.display_name} has opted out of phone calls.")
    from app.services import is_phone_blocked_for_calls
    if is_phone_blocked_for_calls(session, to):
        raise CallBlocked(f"{to} is on the do-not-contact list.")
    call = Call(direction="out", person_id=person.id if person is not None else None,
                user_id=user.id if user is not None else None, to_number=to,
                from_number=normalize.phone(config.TWILIO_VOICE_FROM), status="initiated",
                started_at=utcnow())
    session.add(call)
    session.flush()
    audit.record(session, actor, "call", "call", call.id, {"to": to, "person_id": call.person_id})
    return call


def connect(session, call_id, call_sid, to=None):
    """Twilio asks what to do with the browser's connection: the approved, still waiting Call it belongs
    to (now tied to Twilio's CallSid), or None when there is nothing to dial."""
    try:
        call = session.get(Call, int(call_id))
    except (TypeError, ValueError):
        return None
    if call is None or call.status != "initiated" or call.external_id or not call_sid:
        return None
    if utcnow() - call.started_at > CONNECT_WITHIN:
        return None
    if to and normalize.phone(to) != call.to_number:
        return None
    call.external_id = call_sid[:64]
    return call


def forward_numbers(value):
    """The phones that ring on an incoming call, from what was typed in the panel (commas / new lines):
    (numbers in E.164 without repeats, entries that are not phone numbers)."""
    good, bad = [], []
    for raw in (value or "").replace(";", ",").replace("\n", ",").split(","):
        raw = raw.strip()
        if not raw:
            continue
        number = normalize.phone(raw)
        if number and number.startswith("+") and number[1:].isdigit():
            if number not in good and number != normalize.phone(config.TWILIO_VOICE_FROM):
                good.append(number)
        else:
            bad.append(raw)
    return good, bad


def browser_identity(user):
    """The name a signed-in panel browser registers under with Twilio (the built-in admin login has no user)."""
    return f"user_{user.id}" if user is not None else "admin"


def ring_targets(session, settings):
    """(browser identities, phone numbers) an incoming call rings, at most ten in all; phones come first in
    the cut because they are the ones named explicitly."""
    numbers, _ = forward_numbers(settings["voice_forward_numbers"])
    numbers = numbers[:voice.MAX_RING_TARGETS]
    identities = []
    if settings["voice_ring_browser"]:
        identities = ["admin"] + [browser_identity(u) for u in
                                  session.query(User).filter(User.is_active == True).order_by(User.id)]  # noqa: E712
    return identities[:voice.MAX_RING_TARGETS - len(numbers)], numbers


def receive(session, form):
    """Someone rang our number: log the call (once; Twilio may ask again) and link it to the person whose
    phone it is. Returns the Call, or None when Twilio sent nothing usable."""
    sid = (form.get("CallSid") or "")[:64]
    if not sid:
        return None
    call = session.query(Call).filter(Call.external_id == sid).first()
    if call is not None:
        return call
    caller = (form.get("From") or "").strip()
    number = normalize.phone(caller) if caller.lstrip("+").isdigit() else None      # withheld: "anonymous"
    person = people_svc.find_by_phone(session, number) if number else None
    call = Call(direction="in", person_id=person.id if person is not None else None,
                from_number=number or (caller[:50] or "Unknown"),
                to_number=normalize.phone(form.get("To") or config.TWILIO_VOICE_FROM) or "Unknown",
                status="ringing", external_id=sid, started_at=utcnow())
    session.add(call)
    session.flush()
    return call


def answered_in_browser(session, call, user=None):
    """A panel user picked up an incoming call."""
    if call.direction != "in" or call.status in FINAL:
        return call
    call.status = "in-progress"
    call.answered_at = call.answered_at or utcnow()
    call.user_id = user.id if user is not None else call.user_id
    return call


def _record_incoming(session, call, form):
    """Progress of an incoming call. The dial's result says whether anyone (a browser or a forwarded phone)
    picked up; the caller's own leg ending without one means they gave up."""
    now = utcnow()
    dial = (form.get("DialCallStatus") or "").lower()
    if dial in ("completed", "answered"):
        seconds = form.get("DialCallDuration")
        call.status = "completed"
        if str(seconds or "").isdigit():
            call.duration_seconds = int(seconds)
            call.answered_at = call.answered_at or now - timedelta(seconds=int(seconds))
        call.answered_at = call.answered_at or now
        call.ended_at = call.ended_at or now
    elif dial:
        call.status = "failed" if dial == "failed" and not call.answered_at else (
            "completed" if call.answered_at else "no-answer")
        call.ended_at = call.ended_at or now
    elif (form.get("CallStatus") or "").lower() in FINAL and call.status not in FINAL:
        call.status = "completed" if call.answered_at else "no-answer"
        call.ended_at = now
        if call.answered_at and not call.duration_seconds:
            call.duration_seconds = max(0, int((now - call.answered_at).total_seconds()))
    if call.person_id:
        person = session.get(Person, call.person_id)
        if person is not None:
            people_svc.touch(person, call.started_at, contacted=call.status == "completed")
    return call


def record_status(session, form):
    """Apply one progress update from Twilio (the person's phone ringing / answered / ended, or the final
    result of the dial). Updates can arrive late or twice; a finished call never goes back to ringing. Returns the
    Call."""
    sid = form.get("ParentCallSid") or form.get("CallSid")
    call = session.query(Call).filter(Call.external_id == sid).first() if sid else None
    if call is None:
        return None
    if call.direction == "in":
        return _record_incoming(session, call, form)
    dial = (form.get("DialCallStatus") or "").lower()                 # final word on the whole dial
    status = "completed" if dial == "answered" else dial or (form.get("CallStatus") or "").lower()
    status = "initiated" if status == "queued" else status
    now = utcnow()
    if status in FINAL:
        # Twilio's result replaces whatever the browser guessed when it closed the row (it only sees a hang-up).
        # The caller hanging up after the person answered ends the dial as "canceled" on some routes.
        call.status = "completed" if call.answered_at and status == "canceled" else status
        call.ended_at = call.ended_at or now
        if call.status != "failed":
            call.error = None
        seconds = form.get("DialCallDuration") or form.get("CallDuration")
        if call.status == "completed" and str(seconds or "").isdigit():
            call.duration_seconds = int(seconds)
        code = form.get("ErrorCode") or (form.get("SipResponseCode") and f"SIP {form['SipResponseCode']}")
        if call.status == "failed" and code:
            call.error = f"{code}: {form.get('ErrorMessage') or 'the call could not be connected'}"[:500]
    elif call.status not in FINAL and _RANK.get(status, -1) > _RANK.get(call.status, -1):
        call.status = status
    if status == "in-progress" and call.answered_at is None and call.status in ("in-progress", "completed"):
        call.answered_at = now
    if call.status == "completed" and call.person_id:
        person = session.get(Person, call.person_id)
        if person is not None:
            people_svc.touch(person, call.started_at, contacted=True)
    return call


def finish_from_browser(session, call, *, answered=False, seconds=None, reason=None):
    """What the softphone saw when the call ended. Twilio's own updates are the record when they arrive (and
    overwrite the duration); this closes the row when they don't, or when the browser never got to dial
    (no microphone, no network)."""
    if call.status in FINAL:
        return call
    if call.direction == "in" and not (answered or call.answered_at):
        return call                        # declined here; it may still be ringing somewhere else
    now = utcnow()
    if answered and call.answered_at is None:
        call.answered_at = now - timedelta(seconds=seconds or 0)
    if call.answered_at:
        call.status = "completed"
        if seconds and not call.duration_seconds:
            call.duration_seconds = int(seconds)
    else:
        call.status = "failed" if reason else "canceled"
        call.error = (str(reason)[:500] or None) if reason else None
    call.ended_at = now
    return call


def close_stale(session, now=None):
    """Calls still shown as dialling / in call long after they must have ended."""
    now = now or utcnow()
    n = 0
    for call in session.query(Call).filter(Call.status.notin_(FINAL), Call.started_at < now - STALE_AFTER):
        call.status = "completed" if call.answered_at else "failed"
        call.ended_at = call.ended_at or now
        if not call.answered_at:
            call.error = call.error or "No final update from Twilio."
        n += 1
    return n


def set_note(session, call, note, actor=None):
    note = (note or "").strip() or None
    if note != call.note:
        call.note = note
        audit.record(session, actor, "update", "call", call.id, {"note": "changed" if note else "removed"})
    return call


def log_query(session, term=None, user_id=None):
    q = session.query(Call).outerjoin(Person, Person.id == Call.person_id)
    term = (term or "").strip().lower()
    if term:
        like = f"%{term}%"
        q = q.filter(or_(
            Call.to_number.like(like), func.coalesce(Call.from_number, "").like(like),
            func.lower(func.coalesce(Person.first_name, "") + " " + func.coalesce(Person.last_name, "")).like(like),
            func.lower(func.coalesce(Person.email, "")).like(like)))
    if user_id:
        q = q.filter(Call.user_id == user_id)
    return q.order_by(Call.id.desc())
