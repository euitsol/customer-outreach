"""The AI calling agent: scripts, the brief it gets before a conversation, its tools, and the test log.

In a test a panel user talks to the agent in the browser. Nobody is phoned, and what the agent decides to do
(send a report, book a callback...) is written down, never carried out. Real phone calls are in `agent_phone.py`
(this agent) and `claude_calls.py` (Claude talks).
"""
import hashlib
import hmac
import secrets
import statistics
from datetime import timedelta

from sqlalchemy import and_, func, or_, update

from app import config, settings as app_settings
from app.clock import utcnow
from app.crm import audit, call_prompts, sitechecks
from app.models import AgentCall, Call, CallScript, Company, Person, SiteCheck, SiteProfile
from app.services import is_suppressed

VOICES = ["Kore", "Puck", "Zephyr"]
LANGUAGES = [("en-GB", "English (UK / Ireland)"), ("en-US", "English (US)")]
MAX_MINUTES = 10                             # Gemini ends an audio session after 15
JOIN_WITHIN = timedelta(minutes=2)           # the browser connects right after `start_test`
STALE_AFTER = timedelta(minutes=30)          # a conversation still open then lost its container
MAX_FINDINGS = 8
REPORT_FRESH = timedelta(days=30)          # an older website check is repeated before a call
TEXT_FIELDS = ("name", "caller_company", "goal", "opening", "talking_points", "questions", "objections", "never_say")
REQUIRED = {"name": "a name", "caller_company": "the company you call for", "goal": "a goal", "opening": "an opening line"}

EXAMPLE = {
    "name": "Free website review",
    "caller_company": "",
    "goal": "Find out whether they want the free website report, and if so agree a time for a short call with our team.",
    "opening": "We looked at your website and found a couple of things that may be costing you customers. "
               "Do you have one minute?",
    "talking_points": "- Mention the most serious website problem first and what it means for their customers\n"
                      "- The report is free and there is no obligation\n"
                      "- Our team can fix the problems or explain them to their own developer",
    "questions": "- Are you the right person to talk to about the website?\n"
                 "- Do customers mostly find you through the website?\n"
                 "- Is somebody looking after the website at the moment?",
    "objections": "- \"We already have a developer\": the report is still useful, they can pass it on\n"
                  "- \"How much is it?\": the report is free; a price for the work depends on what they need, so offer a callback\n"
                  "- \"I'm busy\": ask for a better time and book a callback",
    "never_say": "- Prices or discounts\n- Promises about Google rankings\n- Anything bad about their current developer",
    "voice": "Kore", "language": "en-GB", "max_minutes": 5, "email_after": True,
}


def configured():
    return bool(config.GEMINI_API_KEY)


# ---------------------------------------------------------------------- scripts

def script_values(data):
    """What was typed, checked and ready to store. Raises ValueError with a message for the user."""
    values = {f: (data.get(f) or "").strip() or None for f in TEXT_FIELDS}
    for field, label in REQUIRED.items():
        if not values[field]:
            raise ValueError(f"Give the script {label}.")
    values["name"], values["caller_company"] = values["name"][:200], values["caller_company"][:200]
    values["voice"] = data.get("voice") if data.get("voice") in VOICES else VOICES[0]
    codes = [code for code, _ in LANGUAGES]
    values["language"] = data.get("language") if data.get("language") in codes else codes[0]
    try:
        values["max_minutes"] = min(max(int(data.get("max_minutes") or 5), 1), MAX_MINUTES)
    except (TypeError, ValueError):
        raise ValueError("Write the longest call in whole minutes.") from None
    values["email_after"] = bool(data.get("email_after"))
    if data.get("prompts") is not None:                   # not given: a script keeps the wording it has
        values["prompts"] = call_prompts.clean(data["prompts"])
    return values


def save_script(session, data, script=None, user=None, actor=None):
    """Create or change a script. Raises ValueError with a message for the user. No commit."""
    values = script_values(data)
    taken = session.query(CallScript.id).filter(func.lower(CallScript.name) == values["name"].lower())
    if script is not None:
        taken = taken.filter(CallScript.id != script.id)
    if taken.first():
        raise ValueError("A script with that name already exists.")
    if script is None:
        script = CallScript(created_by_id=user.id if user is not None else None, **values)
        session.add(script)
        session.flush()
        audit.record(session, actor, "create", "call_script", script.id, {"name": script.name})
        return script
    before = audit.diff(script, values)
    for field, value in values.items():
        setattr(script, field, value)
    changed = audit.changes(before, audit.diff(script, values))
    if changed:
        audit.record(session, actor, "update", "call_script", script.id, changed)
    return script


def delete_script(session, script, actor=None):
    """Past tests stay in the log. No commit."""
    audit.record(session, actor, "delete", "call_script", script.id, {"name": script.name})
    session.delete(script)


# ---------------------------------------------------------------------- what the agent is told

def company_search(session, term, limit=8):
    """Companies with a website matching what is typed: [(Company, SiteProfile or None)], checked ones first."""
    like = f"%{(term or '').strip().lower()}%"
    return (session.query(Company, SiteProfile).outerjoin(SiteProfile, SiteProfile.company_id == Company.id)
            .filter(or_(func.coalesce(Company.website, "") != "", func.coalesce(Company.domain, "") != ""),
                    or_(func.lower(Company.name).like(like), func.lower(func.coalesce(Company.domain, "")).like(like),
                        func.lower(func.coalesce(Company.website, "")).like(like)))
            .order_by(func.coalesce(SiteProfile.issue_count, 0).desc(), Company.name).limit(limit).all())


def website_facts(session, company):
    """The confirmed problems the agent may mention, worst first. Opinions ("check by eye") are left out."""
    return [f for f in sitechecks.current_findings(session, company.id) if f["confirmed"]][:MAX_FINDINGS]


def website_ready(session, company, actor=None, now=None):
    """True when the agent can be told how their website is doing. If it was never checked, or not for a month, the
    check is started and this is False until it is done (a minute or two). No commit."""
    if company is None or sitechecks.skip_reason(company):
        return True
    now = now or utcnow()
    checks = session.query(SiteCheck).filter(SiteCheck.company_id == company.id)
    if checks.filter(SiteCheck.status.in_(("queued", "running")), SiteCheck.not_before.is_(None)).first():
        return False
    if checks.filter(SiteCheck.finished_at >= now - REPORT_FRESH).first():
        return True
    sitechecks.request_checks(session, company, source="manual", actor=actor)
    return False


def _one_line(text, limit=160):
    """Text that came from somebody's website, made safe to put in a list."""
    return " ".join(str(text or "").split())[:limit]


def _problems(facts):
    """The numbered list of problems for the brief."""
    lines = []
    for i, f in enumerate(facts, start=1):
        proof = _one_line(f["evidence"])
        lines.append(f"{i}. {f['finding']}. Why it matters: {f['impact']}. Checked {f['checked_at']:%d %B %Y}."
                     + (f" Proof: {proof}" if proof else ""))
    return "\n".join(lines)


def email_on_file(session, person=None, company=None):
    """The address the CRM already has: this person's, else the first usable one at the company. Addresses that
    bounced or are on the do-not-contact list are no use, so they count as not having one."""
    people = [person] if person is not None else [] if company is None else (
        session.query(Person).filter(Person.company_id == company.id).order_by(Person.id).limit(20).all())
    for p in people:
        points = sorted((cp for cp in p.contact_points if cp.kind == "email"), key=lambda cp: not cp.is_primary)
        for cp in points:
            if cp.status not in ("bounced", "invalid") and not is_suppressed(session, cp.value):
                return cp.value
    return None


def contact(session, person=None, company=None):
    """Whom the agent expects on the line: this person, else somebody at the company, one with a usable address first."""
    if person is not None or company is None:
        return person
    people = session.query(Person).filter(Person.company_id == company.id).order_by(Person.id).limit(20).all()
    return next((p for p in people if email_on_file(session, p)), people[0] if people else None)


def _last_time(session, person):
    """The result of the previous phone call by an AI with this person."""
    if person is None:
        return None
    last = (session.query(AgentCall).join(Call, Call.id == AgentCall.call_id)
            .filter(Call.person_id == person.id, AgentCall.summary.isnot(None)).order_by(AgentCall.id.desc()).first())
    return last and f"{last.created_at:%d %B %Y}: {_one_line(last.summary, 500)}"


RECORDED = call_prompts.RECORDED


def recorded(row):
    """Was the person told that this call is recorded (and did Twilio record it)?"""
    return RECORDED in (row.brief or "")


def _brief_values(session, script, person, company, facts):
    """What we know, for the {words} in the prompts (`call_prompts.BRIEF_FIELDS`)."""
    who = contact(session, person, company)
    named = who is not None and who.full_name
    about = [_one_line(v, 100) for v in (company.industry, company.city, company.country) if v] if company is not None else []
    return {
        "company": script.caller_company, "language": dict(LANGUAGES).get(script.language, script.language),
        **{f: getattr(script, f) for f in ("goal", "opening", "talking_points", "questions", "objections", "never_say")},
        "person": _one_line(who.full_name, 100) + (f", {_one_line(who.job_title, 100)}" if who.job_title else "") if named else "",
        "first_name": _one_line(who.first_name or who.full_name, 60) if named else "",
        "business": _one_line(company.name, 150) + (f" ({', '.join(about)})" if about else "") if company is not None else "",
        "email": email_on_file(session, person, company), "last_call": _last_time(session, person),
        "site": _one_line(company.domain or company.website) if company is not None else "", "problems": _problems(facts)}


def build_brief(session, script, company=None, claude=False, person=None, phone=False, record=False):
    """The agent's instructions for one conversation: the script, the person, their website. All wording comes from
    `call_prompts`, where the script may have its own version of every text."""
    own, facts = script.prompts, website_facts(session, company) if company is not None else []
    values = _brief_values(session, script, person, company, facts)

    def fill(key, **more):
        return call_prompts.fill(own, key, **values, **more)

    rules = fill("rules", stop=fill("claude_stop" if claude else "stop"), recording=fill("recording") if record else "")
    record = record and RECORDED in rules                 # not told, not recorded (`recorded`)
    known = [key for key, wanted in (
        ("known_person", values["person"]), ("known_business", values["business"]),
        ("known_email" if values["email"] else "known_no_email", True), ("known_phone", True),
        ("known_before", values["last_call"]), ("known_wrong", True)) if wanted]
    known = "\n".join(filter(None, map(fill, known)))
    website = fill("site_unknown" if company is None else "site_problems" if facts else "site_clean")
    sections = [fill("role"), rules, fill("style"), call_prompts.fill_parts(own, "script", **values),
                known and f"# What we already know about them\n{known}", website and f"# Their website\n{website}"]
    if facts and not claude:
        sections.append(fill("report"))
    if phone:
        sections.append("\n".join(filter(None, (fill("phone"), fill("phone_recorded" if record else "phone_not_recorded")))))
    if script.email_after:
        sections.append(fill("claude_email" if claude else "email"))
    sections += [fill("extra"), fill("claude_ending" if claude else "ending")]
    return "\n\n".join(filter(None, sections))


def preview(session, data):
    """(brief, name of the company used as example) for a script as typed, saved or not: a phone call to a company with
    website problems when there is one, so that most texts are in it. Nothing is stored."""
    script = CallScript(**script_values(data))
    found = (session.query(Company).join(SiteProfile, SiteProfile.company_id == Company.id)
             .filter(SiteProfile.issue_count > 0).order_by(SiteProfile.issue_count.desc(), Company.id).limit(5).all())
    company = next((c for c in found if website_facts(session, c)), None)
    brief = build_brief(session, script, company, phone=True, record=app_settings.load(session)["ai_call_record"])
    return brief, company.name if company is not None else None


# ---------------------------------------------------------------------- what the agent can do

OUTCOMES = {"interested": "Interested", "callback": "Callback agreed", "not_interested": "Not interested",
            "wrong_person": "Wrong person", "do_not_call": "Asked not to be called", "other": "Other",
            "no_answer": "No answer", "voicemail": "Answering machine", "they_hung_up": "They hung up",
            "hung_up": "You hung up", "time_limit": "Time limit reached", "error": "Stopped by an error"}
AGENT_OUTCOMES = ["interested", "callback", "not_interested", "wrong_person", "do_not_call", "voicemail", "other"]


def _tool(name, description, required=(), **properties):
    return {"name": name, "description": description, "behavior": "BLOCKING",
            "parameters": {"type": "OBJECT", "properties": properties, "required": list(required)}}


def _text(description):
    return {"type": "STRING", "description": description}


def tools(own=None):
    """What the agent can do on a call; when it should is in the prompts (`own`: a script's changes)."""
    def when(name):
        return call_prompts.text(own, f"tool_{name}")
    return [
        _tool("send_report", when("send_report"),
              ["email"], email=_text("The address they confirmed, or the new one they gave you")),
        _tool("book_callback", when("book_callback"), ["when"],
              when=_text("Day and time in their words, for example 'Tuesday after 2 pm'"),
              about=_text("What they want to talk about")),
        _tool("mark_do_not_call", when("mark_do_not_call"), reason=_text("What they said")),
        _tool("end_call", when("end_call"), ["outcome", "summary"],
              outcome={"type": "STRING", "enum": AGENT_OUTCOMES, "description": "How the call went"},
              summary=_text("Two or three sentences for the team: what was said and what happens next"),
              send_email={"type": "STRING", "enum": ["yes", "no"], "description": "Did you tell them they get an email from us?"}),
    ]


TOOLS = tools()


def rehearse_action(name, args, own=None):
    """What a tool would do on a real call: ({name, args, text} for the log, the answer for the agent).
    In a test nothing is sent, booked or changed. `own`: the script's changes to the prompts."""
    known = {t["name"]: t["parameters"]["properties"] for t in TOOLS}
    if name not in known:
        return None, {"error": f"There is no tool called {name}."}
    args = {k: _one_line(v, 2000) for k, v in (args or {}).items() if k in known[name]}
    text = {
        "send_report": f"Would email the website report to {args.get('email') or 'the address they gave'}",
        "book_callback": f"Would create a callback task: {args.get('when') or 'no time given'}"
                         + (f" ({args['about']})" if args.get("about") else ""),
        "mark_do_not_call": "Would mark them as not to be called again"
                            + (f" ({args['reason']})" if args.get("reason") else ""),
        "end_call": "Ended the call",
    }[name]
    return {"name": name, "args": args, "text": text}, {"result": call_prompts.text(own, f"after_{name}")}


# ---------------------------------------------------------------------- test conversations

def hash_ticket(ticket):
    return hashlib.sha256((ticket or "").encode()).hexdigest()


def start_test(session, script, company=None, user=None, actor=None):
    """Prepare one test conversation: (AgentCall, ticket). The ticket lets the browser join it once, within
    two minutes; only its hash is stored. No commit."""
    if not configured():
        raise ValueError("The AI agent is not set up yet: GEMINI_API_KEY is missing.")
    ticket = secrets.token_urlsafe(32)
    call = AgentCall(script_id=script.id, company_id=company.id if company is not None else None,
                     user_id=user.id if user is not None else None, status="waiting", ticket_hash=hash_ticket(ticket),
                     brief=build_brief(session, script, company), voice=script.voice, language=script.language,
                     max_minutes=script.max_minutes, transcript=[], actions=[])
    session.add(call)
    session.flush()
    audit.record(session, actor, "test", "call_script", script.id, {"agent_call": call.id, "company_id": call.company_id})
    return call, ticket


def join(session, call_id, ticket, now=None):
    """The browser presents its ticket: the AgentCall, now live, or None. One ticket works once, even when two
    connections try it together. No commit."""
    now = now or utcnow()
    try:
        call = session.get(AgentCall, int(call_id))
    except (TypeError, ValueError):
        return None
    if call is None or not hmac.compare_digest(call.ticket_hash, hash_ticket(str(ticket or ""))) \
            or now - call.created_at > JOIN_WITHIN:
        return None
    won = session.execute(update(AgentCall).where(AgentCall.id == call.id, AgentCall.status == "waiting")
                          .values(status="live", started_at=now)).rowcount
    if not won:
        return None
    session.refresh(call)
    return call


def progress(session, call_id, transcript, actions):
    """What was said so far, for the live view. Only while the conversation runs: `finish` has the last word."""
    session.execute(update(AgentCall).where(AgentCall.id == call_id, AgentCall.status == "live")
                    .values(transcript=transcript, actions=actions), execution_options={"synchronize_session": False})


def in_progress(session, now=None):
    """Conversations going on right now: phone calls (from the first ring) and browser tests."""
    now = now or utcnow()
    return (session.query(AgentCall)
            .filter(AgentCall.created_at > now - STALE_AFTER,
                    or_(and_(AgentCall.call_id.isnot(None), AgentCall.turn != "over"),
                        and_(AgentCall.call_id.is_(None), AgentCall.status == "live")))
            .order_by(AgentCall.id.desc()).limit(5).all())


def finish(session, call_id, *, transcript=(), actions=(), outcome=None, delays=(), error=None, now=None):
    """Store how a conversation went. `outcome` is how it stopped; the agent's own report wins. No commit."""
    call = session.get(AgentCall, call_id)
    if call is None:
        return None
    report = next((a["args"] for a in reversed(list(actions)) if a["name"] == "end_call"), {})
    call.status = "failed" if error else "completed"
    call.transcript, call.actions = list(transcript), list(actions)
    call.outcome = report.get("outcome") if report.get("outcome") in AGENT_OUTCOMES else outcome
    call.summary = report.get("summary") or None
    call.reply_ms = int(statistics.median(delays)) if delays else None
    call.error = str(error)[:500] if error else None
    call.ended_at = now or utcnow()
    return call


def close_stale(session, now=None):
    """Conversations that never got an end (container restarted, browser never joined). Returns how many."""
    now = now or utcnow()
    n = 0
    for call in session.query(AgentCall).filter(AgentCall.status.in_(("waiting", "live")),
                                                AgentCall.created_at < now - STALE_AFTER):
        call.error = "The conversation never started." if call.status == "waiting" else "The connection was lost."
        call.status, call.ended_at = "failed", now
        call.turn = "over" if call.turn else None
        n += 1
    return n
