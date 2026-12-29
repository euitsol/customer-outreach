"""Phone calls by the AI agent itself (Gemini): the same agent as in the browser test, on a real phone.

Twilio rings the number and, once answered, streams the sound to the `caller` container (`app/caller.py`), which
joins it to the model. Who may be called is decided by `claude_calls.approve`, the same rules as for Claude.
On one of our own phones it is a rehearsal: what the agent promises is only written down. For anybody else it
is done afterwards: the summary email is drafted (`call_email`; it waits in the Outbox for approval), a
callback becomes a task, "don't call again" an opt-out.
"""
import hashlib
import hmac
import os
import secrets
import time

from app import config, settings as app_settings
from app.channels import voice
from app.clock import utcnow
from app.crm import activities, audit, call_agent, call_email, call_prompts, calls, claude_calls, people as people_svc, scheduled, sitechecks
from app.models import AgentCall

AGENT = audit.Actor("system", label="AI agent")
NO_SOUND = ("The call was answered, but its sound did not reach the AI agent. Check that the caller container runs and "
            "that /agent-audio is published (docs/OPERATIONS.md).")
LISTEN_SECONDS = 60          # a listening ticket is used at once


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
    record = app_settings.load(session)["ai_call_record"] and own_phone is None      # our own phones: silently, always
    row = AgentCall(script_id=script.id, company_id=company.id if company is not None else None,
                    user_id=actor.user_id if actor is not None else None, call_id=call.id, turn="dialling", status="waiting",
                    ticket_hash=call_agent.hash_ticket(secrets.token_urlsafe(32)),       # the real one is made on answer
                    brief=call_agent.build_brief(session, script, company, person=person, phone=True, record=record), voice=script.voice,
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


# ---------------------------------------------------------------------- recording

def records(session, row):
    """Is this call recorded on our server? Our own phones always are (for rehearsals); customers when the setting
    `ai_call_record` is on (the script's own wording tells them). Never Claude's calls: Twilio does their talking."""
    if row.call is None or row.by_claude:
        return False
    return app_settings.load(session)["ai_call_record"] or row.call.to_number in claude_calls.own_phones(session)


def recording_path(conversation_id):
    return os.path.join(config.RECORDINGS_DIR, f"{int(conversation_id)}.wav")


def recording(conversation_id):
    """The recording's file, or None (not recorded, not ready yet, or deleted after RECORDING_DAYS)."""
    path = recording_path(conversation_id)
    return path if os.path.isfile(path) else None


# ---------------------------------------------------------------------- listening in

def _seal(conversation_id, until):
    return hmac.new(config.SECRET_KEY.encode(), f"listen:{conversation_id}:{until}".encode(), hashlib.sha256).hexdigest()


def can_listen(row):
    """Only the agent's own phone calls have sound here: on Claude's calls Twilio does the talking."""
    return row.call_id is not None and not row.by_claude and row.turn != "over"


def listen(session, row, actor=None):
    """A ticket with which the panel hears this call from the caller process. Nothing is recorded, but who listened is
    noted. No commit."""
    if not can_listen(row):
        raise ValueError("This call can't be listened to: it is over, or Claude is the one talking.")
    until = int(time.time()) + LISTEN_SECONDS
    audit.record(session, actor, "listen", "agent_call", row.id, {"to": row.call.to_number})
    return f"{until}.{_seal(row.id, until)}"


def may_listen(conversation_id, ticket):
    """Is this a ticket `listen` gave out for this call, less than a minute ago?"""
    until, _, seal = str(ticket or "").partition(".")
    return (isinstance(conversation_id, int) and until.isascii() and until.isdigit() and int(until) >= time.time()
            and hmac.compare_digest(seal.encode(), _seal(conversation_id, until).encode()))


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
    sorry = call_prompts.text(row.script.prompts if row.script else None, "say_sorry")
    return voice.say_goodbye(sorry if row.error else "", row.language, row.voice == "Puck")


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
    else:
        call_email.rehearsed(session, row)
    return row


def _keep_promises(session, row):
    """Email, tasks and opt-out for what was agreed. The email waits in the Outbox until somebody approves it."""
    person, args = row.call.person, {a["name"]: a["args"] for a in row.actions}
    who = {"person_id": person.id if person is not None else None, "company_id": row.company_id}
    name = person.display_name if person is not None else row.call.to_number
    texts, mail = {}, None
    if "mark_do_not_call" in args or row.outcome == "do_not_call":
        texts["mark_do_not_call"] = "Will not be called again"
        if person is not None:
            people_svc.set_consent(session, person, "phone", "revoked", "Asked during an AI call", AGENT)
    elif call_email.wanted(row):
        done, mail = _email(session, row, person, name, who, "send_report" in args, args.get("send_report", {}).get("email"))
        texts["send_report"] = done
        texts["end_call"] = f"Ended the call. {done}"
    if "book_callback" in args:
        when = args["book_callback"].get("when") or "no time given"
        texts["book_callback"] = f"Task for the team: call back, {when}"
        activities.create_task(session, title=f"Call {name} back: {when}", due_at=utcnow(), priority="high",
                               notes=args["book_callback"].get("about") or row.summary, actor=AGENT, **who)
    link = {"email_id": mail.id} if mail is not None else {}
    row.actions = [{**a, **(link if a["name"] in ("send_report", "end_call") else {}),
                    "text": texts.get(a["name"]) or ("Ended the call" if a["name"] == "end_call" else a["text"])}
                   for a in row.actions]


def _email(session, row, person, name, who, wants_report, address):
    """Draft the promised email, or leave it to the team when it can't be written or addressed safely: a new address was
    only heard over the phone, and a wrong one would send their conversation to a stranger. (what was done, the draft)"""
    on_file = call_agent.email_on_file(session, person)
    report = None
    if wants_report and row.company is not None and call_agent.website_facts(session, row.company):
        report = sitechecks.report_url(sitechecks.share(session, row.company))
    same = not address or (on_file or "").lower() == address.strip().lower()
    problem = None
    if not on_file or on_file != person.email or not same:
        problem = f"new address, heard on the phone: {address}" if address else "no email address"
    elif wants_report and not report:
        problem = "there is no website report yet"
    if problem is None:
        body = call_email.compose(session, person.first_name, call_email.standard_text(row), report,
                                  row.script.caller_company if row.script else "")
        try:
            mail = scheduled.create(session, person, body=body, send_at=utcnow(), only_if_no_reply=False,
                                    subject=call_email.SUBJECT, actor=AGENT, draft=True)
            return (f"Email to {person.email}{' with the website report' if report else ''} written; it waits for your approval "
                    "in the Outbox"), mail
        except ValueError as e:
            problem = str(e)
    activities.create_task(session, title=f"Email {name}{' the website report' if wants_report else ' about the call'}",
                           due_at=utcnow(), priority="high", actor=AGENT, **who,
                           notes=f"Promised by the AI agent on the phone; not sent by itself: {problem}.\n"
                                 f"Address: {address or on_file or 'ask them'}\n\n{row.summary or ''}".strip())
    return f"Task for the team: email {name} ({problem})", None
