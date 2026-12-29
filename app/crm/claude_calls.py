"""Phone calls on which Claude does the talking, over MCP.

The server rings the number through Twilio; Twilio speaks Claude's words and writes down the answers. The two sides
meet in one `agent_calls` row: `turn` is dialling (ringing), person (we spoke, they may answer), agent (they spoke,
Claude's move) or over. Twilio's webhooks change it on one side, the MCP tools on the other.

Who may be called is decided here, on top of the do-not-contact rules in `calls.start`: a synthetic voice may
not cold-call everybody. Only our own phones and people who agreed to phone calls are rung.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import phonenumbers
from phonenumbers import geocoder, timezone as number_timezone
from sqlalchemy import func

from app import config, settings as app_settings
from app.channels import voice
from app.clock import utcnow
from app.crm import audit, call_agent, call_prompts, calls, normalize, people as people_svc
from app.crm.calls import CallBlocked
from app.models import AgentCall, Person

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
STUCK_AFTER = timedelta(minutes=15)      # longer than any call: its last update never arrived
MAX_SILENCES = 3
SILENCE = "(silence)"
MAX_SAY = 800                            # characters in one turn: about 50 seconds of speech
_ENDED = {21220}                         # Twilio: the call is not in progress


class NotFound(LookupError):
    pass


class NotNow(CallBlocked):
    """Not allowed at this moment, but later it can be: outside the calling hours, another call, today's limit."""


def _get(session, conversation_id, lock=False):
    q = session.query(AgentCall).filter(AgentCall.id == conversation_id, AgentCall.call_id.isnot(None),
                                        AgentCall.ticket_hash == "")      # not one of the agent's own calls
    row = (q.with_for_update() if lock else q).first()
    if row is None:
        raise NotFound(f"AI call {conversation_id} not found.")
    return row


def _man(row):
    return row.voice == "Puck"


def _add(row, who, text):
    row.transcript = [*(row.transcript or []), {"who": who, "text": text}]


# ---------------------------------------------------------------------- who may be called

def own_phones(session):
    """The team's phones (Calls > When someone calls): Claude may always ring these, to try a script."""
    return calls.forward_numbers(app_settings.load(session)["voice_forward_numbers"])[0]


def local_times(number, now):
    """What time it can be where this phone is (a big country has several time zones)."""
    zones = [z for z in number_timezone.time_zones_for_number(phonenumbers.parse(number)) if "/" in z and z != "Etc/Unknown"]
    return [now.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(z)) for z in zones]


def zone(number, at):
    """The time zone where this phone is, None when the number leaves several times possible."""
    times = local_times(number, at)
    return times[0].tzinfo if times and len({t.utcoffset() for t in times}) == 1 else None


def _clock(times):
    """"Mon 09:15", or the range when the number's country or area has several times ("Mon 09:15 to 12:15")."""
    shown = list(dict.fromkeys(f"{t:%a %H:%M}" for t in sorted(times, key=lambda t: t.replace(tzinfo=None))))
    return shown[0] if len(shown) == 1 else f"{shown[0]} to {shown[-1][4:] if shown[-1][:3] == shown[0][:3] else shown[-1]}"


def hours(session):
    """When an AI may call, on the clock of the person called (set on the AI agent page): {days, start, end, text}."""
    s = app_settings.load(session)
    days = sorted({int(d) for d in (s["ai_call_days"] or "").split(",") if d.strip() in set("0123456")})
    return {"days": days, "start": s["ai_call_start"], "end": s["ai_call_end"], "per_day": per_day(session),
            "text": f"{_days_text(days)}, {s['ai_call_start']} to {s['ai_call_end']}"}


def per_day(session):
    """How many phone calls an AI may place in 24 hours, the agent and Claude together (set on the AI agent page)."""
    return app_settings.load(session)["ai_calls_per_day"] or config.CLAUDE_CALLS_PER_DAY


def _days_text(days):
    if len(days) == 7:
        return "every day"
    if len(days) > 2 and days[-1] - days[0] == len(days) - 1:
        return f"{DAYS[days[0]]} to {DAYS[days[-1]]}"
    names = [DAYS[d] for d in days]
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]])) if names else "never"


def save_hours(session, days, start, end, actor=None, record=None, per_day=None):
    """No commit."""
    days = sorted({int(d) for d in days if str(d) in set("0123456")})
    if not days:
        raise ValueError("Choose at least one day.")
    try:
        start, end = (datetime.strptime((t or "").strip()[:5], "%H:%M").strftime("%H:%M") for t in (start, end))
    except ValueError:
        raise ValueError("Write the times as hours and minutes, for example 09:00.") from None
    if start >= end:
        raise ValueError("The end time must be later than the start time.")
    values = {"ai_call_days": ",".join(map(str, days)), "ai_call_start": start, "ai_call_end": end}
    if record is not None:
        values["ai_call_record"] = bool(record)
    if per_day is not None:
        try:
            per_day = int(str(per_day).strip())
        except ValueError:
            raise ValueError("Write the calls per day as a number.") from None
        if not 1 <= per_day <= 1000:
            raise ValueError("Calls per day must be between 1 and 1000.")
        values["ai_calls_per_day"] = per_day
    app_settings.save_many(session, values)
    audit.record(session, actor, "update", "settings", "ai_calls", values)


def longest_break(open_hours):
    """Most days in a row without calls."""
    days = open_hours["days"] or [0]
    return max((b - a - 1) for a, b in zip(days, [*days[1:], days[0] + 7]))


def where(person=None, company=None, at=None, *, hours):
    """Where the customer is and what time it is there: {place, time, open}. The place is the one in the CRM, else what
    the phone number tells; the time always comes from the number. `open`: an AI may ring at that time (`hours(session)`)."""
    company = company or (person.company if person is not None else None)
    number = normalize.phone(calls.number_for(person) if person is not None else getattr(company, "phone", None))
    place = ", ".join(v for v in (getattr(company, "city", None), getattr(company, "country", None)) if v)
    try:
        parsed = phonenumbers.parse(number or "")
    except phonenumbers.NumberParseException:
        return {"place": place or None, "time": None, "open": None}
    if not place:
        found = geocoder.description_for_number(parsed, "en") or geocoder.country_name_for_number(parsed, "en")
        place = f"{found} (by phone number)" if found else ""
    times = local_times(number, at or utcnow())
    return {"place": place or None, "time": _clock(times) if times else None, "open": bool(times) and all(_open(t, hours) for t in times)}


def _open(t, hours):
    return t.weekday() in hours["days"] and hours["start"] <= t.strftime("%H:%M") < hours["end"]


def busy(session, now=None):
    """Is an AI on the phone right now?"""
    return session.query(AgentCall.id).filter(AgentCall.call_id.isnot(None), AgentCall.turn != "over",
                                              AgentCall.created_at > (now or utcnow()) - STUCK_AFTER).first() is not None


def check_agreed(session, person):
    if person is None or people_svc.consent_status(session, person, "phone") != "granted":
        raise CallBlocked(
            "An AI may only phone people who agreed to it. Record their permission on the person's page (Consent > "
            "Phone calls > grant), or try the call on one of your own phones (Calls > When someone calls).")


def check_hours(session, number, when, now=None):
    """Within our calling hours at the time of the call, where the phone is."""
    times, allowed = local_times(number, when), hours(session)
    if not times or not all(_open(t, allowed) for t in times):
        clock = times[0].strftime("%A %H:%M") if times else "unknown"
        raise NotNow(f"AI calls go out {allowed['text']} where the person is (AI agent page, Calling hours). "
                     f"It {'is' if when == now else 'would be'} {clock} there{' now' if when == now else ''}.")


def check_allowed(session, person, number, now=None):
    """Raise CallBlocked with the reason when an AI may not ring this number."""
    now = now or utcnow()
    if number not in own_phones(session):
        check_agreed(session, person)
        check_hours(session, number, now, now)
    recent = session.query(AgentCall).filter(AgentCall.call_id.isnot(None))
    if busy(session, now):
        raise NotNow("Another AI call is still going on. Wait until it is over, or end it first.")
    today = recent.filter(AgentCall.created_at > now - timedelta(days=1)).with_entities(func.count(AgentCall.id)).scalar()
    if today >= (limit := per_day(session)):
        raise NotNow(f"The limit of {limit} AI calls in 24 hours is reached. Raise it under Calls > AI agent > Calling hours.")


def approve(session, person=None, own_phone=None, company=None, actor=None, now=None):
    """Every AI call starts here: (Call, person, company) when it may be placed, else CallBlocked / ValueError.
    `company` goes with one of our own phones: the customer we play. No commit."""
    if (person is None) == (not own_phone):
        raise ValueError("Give either a person or one of your own phones.")
    if company is not None and person is not None:
        raise ValueError("Give a company only with own_phone, to play that customer. A person brings their own company.")
    number = normalize.phone(own_phone) if own_phone else None
    if own_phone and number not in own_phones(session):
        raise CallBlocked("That is not one of your own phones. They are listed under Calls > When someone calls.")
    call = calls.start(session, number=number, person=person, actor=actor)
    person = session.get(Person, call.person_id) if call.person_id else None
    check_allowed(session, person, call.to_number, now)
    if company is not None:
        person = None                                   # we play this customer: not whoever owns the phone
    elif person is not None:
        company = person.company
    return call, person, company


# ---------------------------------------------------------------------- Claude's side

def start(session, script, person=None, own_phone=None, opening=None, company=None, actor=None, now=None):
    """Ring a person, or one of our own phones. Returns the AgentCall. No commit."""
    call, person, company = approve(session, person, own_phone, company, actor, now)
    row = AgentCall(script_id=script.id, company_id=company.id if company is not None else None,
                    user_id=actor.user_id if actor is not None else None, call_id=call.id, turn="dialling", status="live",
                    ticket_hash="", brief=call_agent.build_brief(session, script, company, claude=True, person=person),
                    voice=script.voice, language=script.language, max_minutes=script.max_minutes, transcript=[], actions=[])
    # who is calling, and that it is an AI, is said by the server: Claude can't forget it or talk it away
    hello = call_prompts.fill(script.prompts, "claude_hello", company=script.caller_company)
    _add(row, "agent", " ".join(f"{hello} {' '.join((opening or script.opening).split())[:MAX_SAY]}".split()))
    session.add(row)
    session.flush()
    try:
        call.external_id = voice.place_call(call.to_number, f"{voice.AI_PATH}/{row.id}", script.max_minutes * 60,
                                            detect_machine=True)
    except voice.VoiceError as e:
        raise ValueError(f"The call could not be placed. {e}") from None
    audit.record(session, actor, "ai_call", "call", call.id, {"to": call.to_number, "script": script.name,
                                                              "agent_call": row.id})
    return row


def say(session, conversation_id, text):
    """Speak on the call and start listening. No commit; commit before waiting for the answer."""
    row = _get(session, conversation_id, lock=True)
    text = " ".join((text or "").split())
    if not text:
        raise ValueError("Write what to say.")
    if len(text) > MAX_SAY:
        raise ValueError(f"That is too long for one turn ({len(text)} characters). Say one or two short sentences.")
    if row.turn == "dialling":
        raise ValueError("Nobody has picked up yet. Wait: call ai_call_turn without `say`.")
    if row.turn == "person":
        raise ValueError("It is their turn: they are listening to you or speaking. Call ai_call_turn without `say` to "
                         "hear their answer.")
    if row.turn == "over":
        return row
    if _change(row, voice.say_and_listen(text, row.id, row.language, _man(row))):
        _add(row, "agent", text)
        row.turn = "person"
    return row


def _change(row, twiml):
    """Give a running call new instructions; False when it has just ended."""
    try:
        voice.change_call(row.call.external_id, twiml)
        return True
    except voice.VoiceError as e:
        if e.code not in _ENDED:
            raise ValueError(str(e)) from None
        _over(row, "they_hung_up")
        return False


def end(session, conversation_id, goodbye, outcome, summary, actor=None):
    """Say goodbye and hang up (when they are still there), and keep the result. No commit."""
    row = _get(session, conversation_id, lock=True)
    if outcome not in call_agent.AGENT_OUTCOMES:
        raise ValueError(f"outcome must be one of: {', '.join(call_agent.AGENT_OUTCOMES)}.")
    if row.turn != "over":
        goodbye = " ".join((goodbye or "").split())[:MAX_SAY]
        if row.turn == "dialling":                      # still ringing: there is nobody to say goodbye to
            row.transcript = []
            try:
                voice.hang_up(row.call.external_id)
            except voice.VoiceError as e:
                raise ValueError(str(e)) from None
        elif _change(row, voice.say_goodbye(goodbye, row.language, _man(row))) and goodbye:
            _add(row, "agent", goodbye)
        _over(row, outcome)
    row.outcome, row.summary = outcome, (summary or "").strip() or None
    calls.set_note(session, row.call, row.summary, actor)
    if outcome == "do_not_call" and row.call.person is not None:
        people_svc.set_consent(session, row.call.person, "phone", "revoked", "Asked during an AI call", actor)
    return row


def _over(row, outcome, now=None):
    if row.turn != "over":
        row.turn, row.status, row.ended_at = "over", "completed", now or utcnow()
        row.outcome = row.outcome or outcome


def state(row):
    """What Claude needs to know for its next move."""
    said = []
    for line in reversed(row.transcript):
        if line["who"] != "person":
            break
        said.insert(0, line["text"])
    out = {"ai_call_id": row.id, "state": {"dialling": "ringing", "person": "their_turn", "agent": "your_turn",
                                           "over": "over"}[row.turn]}
    if row.turn == "dialling":
        out["next"] = "Not answered yet. Call ai_call_turn again without `say`."
    elif row.turn == "person":
        out["next"] = "They have not answered yet. Call ai_call_turn again without `say`."
    elif row.turn == "agent":
        out["they_said"] = " ".join(said)
        out["next"] = "They are waiting on the line: answer at once with ai_call_turn(say=...), or end_ai_call."
    else:
        out["they_said"] = " ".join(said) or None
        out["how"] = call_agent.OUTCOMES.get(row.outcome, row.outcome)
        out["next"] = "The call has ended. Save the result with end_ai_call (outcome and summary) if you have not."
    return out


# ---------------------------------------------------------------------- Twilio's side

NOT_OURS = voice.reject_twiml("This call was not started from the panel.")


def _live(session, conversation_id):
    try:
        row = _get(session, conversation_id, lock=True)
    except NotFound:
        return None
    return row if row.turn != "over" else None


def answered(session, conversation_id):
    row = _live(session, conversation_id)
    if row is None:
        return NOT_OURS
    if row.turn == "dialling":                          # Twilio may ask twice
        row.turn, row.started_at = "person", utcnow()
    return voice.say_and_listen(row.transcript[0]["text"], row.id, row.language, _man(row))


def heard(session, conversation_id, text):
    row = _live(session, conversation_id)
    if row is None:
        return voice.say_goodbye("", "en-GB")
    text = " ".join((text or "").split())[:2000]
    _add(row, "person", text or SILENCE)
    silent = [line["text"] for line in row.transcript if line["who"] == "person"][-MAX_SILENCES:]
    if silent == [SILENCE] * MAX_SILENCES:
        goodbye = call_prompts.text(row.script.prompts if row.script else None, "claude_silence")
        _add(row, "agent", goodbye)
        _over(row, "other")
        return voice.say_goodbye(goodbye, row.language, _man(row))
    row.turn = "agent"
    return voice.hold(row.language, _man(row))


def picked_up_by(session, conversation_id, answered_by):
    """An answering machine or fax: hang up without a message, unless somebody has already spoken to us."""
    row = _live(session, conversation_id)
    if row is None or not (answered_by or "").startswith(("machine", "fax")):
        return
    if any(line["who"] == "person" and line["text"] != SILENCE for line in row.transcript):
        return
    try:
        voice.change_call(row.call.external_id, voice.say_goodbye("", row.language))
    except voice.VoiceError as e:
        print(f"ai call {row.id}: could not hang up on an answering machine: {e}", flush=True)
    _over(row, "voicemail")


def phone_status(session, call):
    """The phone call itself changed (`calls.record_status`): close the conversation when it is finished."""
    if call.status not in calls.FINAL or call.direction == "in":
        return
    row = session.query(AgentCall).filter(AgentCall.call_id == call.id, AgentCall.ticket_hash == "").with_for_update().first()
    if row is None:
        return
    if call.status == "failed" and row.turn != "over":
        row.error = call.error
        _over(row, "error")
        row.status = "failed"
    if not row.started_at:
        row.transcript = []                             # the opening was never heard
    _over(row, "they_hung_up" if row.started_at else "no_answer")
