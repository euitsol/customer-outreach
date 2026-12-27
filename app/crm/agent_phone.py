"""Phone calls by the AI agent itself (Gemini): the same agent as in the browser test, on a real phone.

Twilio rings the number and, once answered, streams the sound to the `caller` container (`app/caller.py`), which
joins it to the model. Who may be called is decided by `claude_calls.approve`, the same rules as for Claude.
On one of our own phones it is a rehearsal: what the agent promises is only written down. For anybody else it
becomes work for the team (a task) or an opt-out; the agent never emails by itself.
"""
import secrets

from app import config
from app.channels import voice
from app.clock import utcnow
from app.crm import activities, audit, call_agent, calls, claude_calls, people as people_svc
from app.models import AgentCall

AGENT = audit.Actor("system", label="AI agent")
NO_SOUND = ("The call was answered, but its sound did not reach the AI agent. Check that the caller container runs and "
            "that /agent-audio is published (docs/OPERATIONS.md).")
SORRY = "Sorry, I have a technical problem and have to end this call. Goodbye."


def _rows(session):
    return session.query(AgentCall).filter(AgentCall.call_id.isnot(None), AgentCall.ticket_hash != "")


def get(session, conversation_id):
    return _rows(session).filter(AgentCall.id == conversation_id).first()


def stream_url():
    """Where Twilio sends the sound: the same WebSocket the browser test uses."""
    return config.CALL_AGENT_WS_URL or config.TRACK_BASE_URL.replace("http", "ws", 1) + "/agent-audio"


def start(session, script, person=None, own_phone=None, company=None, actor=None, now=None):
    """Ring a person, or one of our own phones (then `company` is the customer we play). No commit."""
    if not call_agent.configured():
        raise ValueError("The AI agent is not set up yet: GEMINI_API_KEY is missing.")
    call, person, company = claude_calls.approve(session, person, own_phone, company, actor, now)
    row = AgentCall(script_id=script.id, company_id=company.id if company is not None else None,
                    user_id=actor.user_id if actor is not None else None, call_id=call.id, turn="dialling", status="waiting",
                    ticket_hash=call_agent.hash_ticket(secrets.token_urlsafe(32)),       # the real one is made on answer
                    brief=call_agent.build_brief(session, script, company, person=person, phone=True), voice=script.voice,
                    language=script.language, max_minutes=script.max_minutes, transcript=[], actions=[])
    session.add(row)
    session.flush()
    try:
        # the agent ends the call itself at its time limit; Twilio's is the safety net
        call.external_id = voice.place_call(call.to_number, f"{voice.AGENT_PATH}/{row.id}", script.max_minutes * 60 + 20)
    except voice.VoiceError as e:
        raise ValueError(f"The call could not be placed. {e}") from None
    audit.record(session, actor, "ai_call", "call", call.id, {"to": call.to_number, "script": script.name,
                                                              "agent_call": row.id, "by": "gemini"})
    return row


def hang_up(session, row):
    """Stop a call from the panel. The conversation is stored when Twilio reports the end."""
    if row.turn != "over":
        try:
            voice.hang_up(row.call.external_id)
        except voice.VoiceError as e:
            raise ValueError(str(e)) from None


# ---------------------------------------------------------------------- Twilio's side

def answered(session, conversation_id):
    """Somebody picked up: connect the sound, with a ticket only this signed answer contains. No commit."""
    row = get(session, conversation_id)
    if row is None or row.status != "waiting" or row.turn != "dialling":
        return claude_calls.NOT_OURS
    ticket = secrets.token_urlsafe(32)
    row.ticket_hash = call_agent.hash_ticket(ticket)
    return voice.stream_twiml(stream_url(), row.id, ticket, f"{voice.AGENT_PATH}/{row.id}/after")


def after(session, conversation_id):
    """The sound connection is over and they are still there: hang up, with an apology when something broke."""
    row = get(session, conversation_id)
    if row is None:
        return voice.say_goodbye("", "en-GB")
    if row.status == "waiting":
        _fail(row, NO_SOUND)
    return voice.say_goodbye(SORRY if row.error else "", row.language, row.voice == "Puck")


def _fail(row, error):
    row.status, row.outcome, row.error, row.ended_at, row.turn = "failed", "error", error, utcnow(), "over"


def phone_status(session, call):
    """The phone call itself changed (`calls.record_status`). A running conversation is stored by the caller process."""
    if call.status not in calls.FINAL:
        return
    row = _rows(session).filter(AgentCall.call_id == call.id).first()
    if row is None:
        return
    row.turn = "over"
    if row.status != "waiting":
        return
    if call.answered_at:
        _fail(row, NO_SOUND)
    elif call.status == "failed":
        _fail(row, call.error or "The call could not be connected.")
    else:
        row.status, row.outcome, row.ended_at = "completed", "no_answer", utcnow()


# ---------------------------------------------------------------------- the end

def finish(session, conversation_id, **result):
    """Store the conversation, then do what the agent promised. No commit."""
    if result.get("outcome") == "hung_up":
        result["outcome"] = "they_hung_up"
    row = call_agent.finish(session, conversation_id, **result)
    if row is None:
        return None
    row.turn = "over"
    calls.set_note(session, row.call, row.summary, AGENT)
    if row.call.to_number not in claude_calls.own_phones(session):
        _keep_promises(session, row)
    return row


def _keep_promises(session, row):
    person = row.call.person
    who = {"person_id": person.id if person is not None else None, "company_id": row.company_id}
    name = person.display_name if person is not None else row.call.to_number
    done = []
    for action in row.actions:
        args, text = action["args"], action["text"]
        if action["name"] == "send_report":
            text = f"Task for the team: email the website report to {args.get('email') or 'them'}"
            activities.create_task(session, title=f"Email {name} the website report", due_at=utcnow(), priority="high",
                                   notes=f"Promised by the AI agent on the phone. Address: {args.get('email') or 'ask them'}",
                                   actor=AGENT, **who)
        elif action["name"] == "book_callback":
            text = f"Task for the team: call back, {args.get('when') or 'no time given'}"
            activities.create_task(session, title=f"Call {name} back: {args.get('when') or 'no time given'}", due_at=utcnow(),
                                   priority="high", notes=args.get("about") or row.summary, actor=AGENT, **who)
        elif action["name"] == "mark_do_not_call":
            text = "Will not be called again"
        done.append({**action, "text": text})
    row.actions = done
    asked = row.outcome == "do_not_call" or any(a["name"] == "mark_do_not_call" for a in done)
    if asked and person is not None:
        people_svc.set_consent(session, person, "phone", "revoked", "Asked during an AI call", AGENT)
