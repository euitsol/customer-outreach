"""Calls > AI agent: the scripts, a test conversation in the browser, phone calls by the agent, and what was said."""
import hashlib

from flask import Blueprint, abort, jsonify, redirect, render_template, request, send_file, url_for
from sqlalchemy import func
from sqlalchemy.orm import selectinload

from app import config, settings as app_settings
from app.channels import voice
from app.clock import utcnow
from app.crm import agent_phone, call_agent, call_prompts, claude_calls, planned_calls, scheduled
from app.models import AgentCall, Call, CallScript, Company, Person, PlannedCall
from app.views.common import actor, current_user, db, err, form_ids, get_or_404, int_arg, ok, paginate, settings_now

bp = Blueprint("call_agent", __name__)

PLAN_PER_PAGE = 25

# Past conversations by what happened: (key, label, outcomes)
RESULTS = [("talked", "Spoke with someone", ("interested", "callback", "not_interested", "wrong_person", "do_not_call", "other",
                                             "time_limit", "hung_up")),
           ("machine", "Answering machine", ("voicemail",)), ("no_answer", "No answer", ("no_answer",)),
           ("they_hung_up", "They hung up", ("they_hung_up",)), ("error", "Errors", ("error",))]


@bp.route("/calls/agent")
def index():
    sess = db()
    if call_agent.close_stale(sess):
        sess.commit()
    hours = claude_calls.hours(sess)
    tests = (sess.query(AgentCall).options(selectinload(AgentCall.script), selectinload(AgentCall.company),
                                           selectinload(AgentCall.user),
                                           selectinload(AgentCall.call).selectinload(Call.person)).order_by(AgentCall.id.desc()))
    counts = dict(sess.query(AgentCall.outcome, func.count(AgentCall.id)).group_by(AgentCall.outcome).all())
    results = [{"key": k, "label": label, "count": sum(counts.get(o, 0) for o in outs)} for k, label, outs in RESULTS]
    result = request.args.get("result")
    if chosen := next((outs for k, _, outs in RESULTS if k == result), None):
        tests = tests.filter(AgentCall.outcome.in_(chosen))
    else:
        result = None
    planned = planned_calls.for_panel(sess)
    upcoming = [p for p in planned if p.status in planned_calls.OPEN]
    plan_page = max(1, int_arg("plan_page", 1))
    plan_pages = max(1, -(-len(upcoming) // PLAN_PER_PAGE))
    plan_page = min(plan_page, plan_pages)
    return render_template("calls/agent.html", scripts=sess.query(CallScript).order_by(CallScript.name).all(),
                           page=paginate(tests, 25), results=results, result=result, all_count=sum(counts.values()),
                           upcoming=upcoming[(plan_page - 1) * PLAN_PER_PAGE:plan_page * PLAN_PER_PAGE], upcoming_total=len(upcoming),
                           waiting_total=sum(p.status == "waiting" for p in upcoming), plan_page=plan_page, plan_pages=plan_pages,
                           done=[p for p in planned if p not in upcoming], retry=planned_calls.retries(sess), ready=call_agent.configured(), outcomes=call_agent.OUTCOMES,
                           model=config.GEMINI_LIVE_MODEL, script_id=int_arg("script_id"),
                           ws_url=config.CALL_AGENT_WS_URL, ws_port=config.CALL_AGENT_PORT,
                           voice_ready=voice.configured(), own_phones=claude_calls.own_phones(sess), hours=hours, days=claude_calls.DAYS,
                           record_calls=app_settings.load(sess)["ai_call_record"], keep_days=config.RECORDING_DAYS,
                           caller_id=config.TWILIO_VOICE_FROM, planned=planned, ask=planned_calls.ask, now=utcnow(),
                           our_zone=settings_now()["timezone"],
                           time_field=lambda p: planned_calls.time_field(p, settings_now()), said_yes=planned_calls.SAID_YES,
                           there=lambda p: claude_calls.where(p.person, at=p.call_at, hours=hours) if p.person else None)


@bp.route("/calls/agent/balance.json")
def balance():
    """The Twilio balance; asked for by the page once it is shown, so a slow Twilio never holds the page up."""
    if not voice.configured():
        return jsonify(error="Phone calls are not set up yet."), 409
    try:
        amount, currency = voice.balance()
    except voice.VoiceError as e:
        return jsonify(error=str(e)), 502
    return jsonify(text=f"{amount:,.2f} {currency}".strip(), low=amount < config.TWILIO_LOW_BALANCE)


@bp.route("/calls/agent/companies.json")
def companies():
    """Companies with a website matching what is typed in the test panel."""
    term = (request.args.get("q") or "").strip()
    if len(term) < 2:
        return jsonify(companies=[])
    hours = claude_calls.hours(db())
    return jsonify(companies=[{"id": c.id, "name": c.name, "site": c.domain or c.website,
                               "email": call_agent.email_on_file(db(), company=c),
                               "where": claude_calls.where(call_agent.contact(db(), company=c), c, hours=hours),
                               "problems": p.issue_count if p is not None and p.checked_at else None}
                              for c, p in call_agent.company_search(db(), term)])


@bp.route("/calls/agent/website", methods=["POST"])
def website():
    """Is the website of this company checked? If not, the check starts; the page asks again until it is done."""
    company = db().get(Company, int_arg("company_id", 0, request.form))
    ready = call_agent.website_ready(db(), company, actor())
    db().commit()
    return jsonify(ready=ready)


def _check_first(company):
    """The answer that makes the page wait for a missing website report (it then asks again with anyway=1)."""
    if company is None or request.form.get("anyway") == "1":
        return None
    ready = call_agent.website_ready(db(), company, actor())
    db().commit()
    return None if ready else jsonify(checking=company.id)


@bp.route("/calls/agent/start", methods=["POST"])
def start():
    """Approve a test conversation; the browser then takes the ticket to the caller service."""
    sess = db()
    script = sess.get(CallScript, int_arg("script_id", 0, request.form))
    if script is None:
        return jsonify(error="Choose a script first."), 400
    company = sess.get(Company, int_arg("company_id", 0, request.form))
    if wait := _check_first(company):
        return wait
    try:
        call, ticket = call_agent.start_test(sess, script, company, user=current_user(), actor=actor())
    except ValueError as e:
        sess.rollback()
        return jsonify(error=str(e)), 400
    sess.commit()
    return jsonify(id=call.id, ticket=ticket, url=url_for("call_agent.test", call_id=call.id))


@bp.route("/calls/agent/phone", methods=["POST"])
def phone():
    """The agent rings one of our own phones, or a person who agreed to phone calls."""
    sess, form = db(), request.form
    script = sess.get(CallScript, int_arg("script_id", 0, form))
    if script is None:
        return jsonify(error="Choose a script first."), 400
    person = sess.get(Person, int_arg("person_id", 0, form))
    own = None if person is not None else (form.get("own_phone") or "").strip()
    company = sess.get(Company, int_arg("company_id", 0, form)) if own else None
    try:
        if person is None and not own:
            raise ValueError("Choose whom to phone.")
        if person is not None:
            claude_calls.check_agreed(sess, person)
        if wait := _check_first(person.company if person is not None else company):
            return wait
        row = agent_phone.start(sess, script, person=person, own_phone=own, company=company, actor=actor())
    except ValueError as e:
        sess.rollback()
        return jsonify(error=str(e)), 400
    sess.commit()
    return jsonify(id=row.id, to=row.call.to_number, url=url_for("call_agent.test", call_id=row.id),
                   status_url=url_for("calls.status", call_id=row.call_id),
                   hangup_url=url_for("call_agent.hang_up", call_id=row.id))


def _live_view(row):
    """One conversation for the live view: who is on the line, and the words so far."""
    call, person = row.call, row.call.person if row.call else None
    ringing = call is not None and row.turn == "dialling" and row.status != "live"
    over = row.turn == "over" if call is not None else row.status not in ("waiting", "live")
    who = person.display_name if person else call.to_number if call else "Browser test"
    return {"id": row.id, "who": who, "phone": call.to_number if call else None,
            "company": row.company.name if row.company else None, "script": row.script.name if row.script else None,
            "talker": "Claude" if row.by_claude else "The agent",
            "own_phone": call is not None and call.to_number in claude_calls.own_phones(db()),
            "started_by": row.user.label if row.user else None,
            "state": "over" if over else "ringing" if ringing else "talking",
            "seconds": int(((row.ended_at or utcnow()) - row.started_at).total_seconds()) if row.started_at else None,
            "transcript": [] if ringing else list(row.transcript or []), "did": [a["text"] for a in row.actions or []],
            "outcome": call_agent.OUTCOMES.get(row.outcome, row.outcome) if over else None, "error": row.error,
            "url": url_for("call_agent.test", call_id=row.id),
            "listen_url": url_for("call_agent.listen", call_id=row.id) if agent_phone.can_listen(row) else None,
            "hangup_url": url_for("call_agent.hang_up", call_id=row.id) if call is not None and not over else None}


@bp.route("/calls/agent/live.json")
def live():
    """What is being said right now, asked for by the page every few seconds. `also`: a conversation the page was
    showing, so it can show how that ended. `stamp` changes when the lists on the page are out of date."""
    sess = db()
    rows = call_agent.in_progress(sess)
    also = sess.get(AgentCall, int_arg("also", 0))
    if also is not None and also not in rows:
        rows.append(also)
    recent = sess.query(AgentCall.id, AgentCall.status, AgentCall.outcome).order_by(AgentCall.id.desc()).limit(25).all()
    plans = sess.query(PlannedCall.id, PlannedCall.status, PlannedCall.note, PlannedCall.call_at).order_by(PlannedCall.id.desc()).limit(100).all()
    drafts = [e.id for e in scheduled.drafts(sess)]
    stamp = hashlib.sha256(repr((recent, plans, drafts)).encode()).hexdigest()[:16]
    return jsonify(calls=[_live_view(r) for r in rows], stamp=stamp)


@bp.route("/calls/agent/phone/<int:call_id>/listen", methods=["POST"])
def listen(call_id):
    """A ticket to hear a call that is going on; the browser takes it to the caller service."""
    row = db().get(AgentCall, call_id)
    if row is None or row.call is None:
        return jsonify(error="No such call."), 404
    try:
        ticket = agent_phone.listen(db(), row, actor())
    except ValueError as e:
        db().rollback()
        return jsonify(error=str(e)), 409
    db().commit()
    return jsonify(id=row.id, ticket=ticket, ws_url=config.CALL_AGENT_WS_URL, ws_port=config.CALL_AGENT_PORT)


@bp.route("/calls/agent/phone/<int:call_id>/hangup", methods=["POST"])
def hang_up(call_id):
    row = db().get(AgentCall, call_id)
    if row is None or row.call is None:
        return jsonify(error="No such call."), 404
    try:
        agent_phone.hang_up(db(), row)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True)


@bp.route("/calls/agent/plan", methods=["POST"])
def plan():
    """Plan calls to several people, one after the other."""
    sess, form = db(), request.form
    script = sess.get(CallScript, int_arg("script_id", 0, form))
    people = sess.query(Person).filter(Person.id.in_(form_ids("person_ids"))).order_by(Person.id).all()
    typed = (form.get("call_at") or "").strip()
    call_at = app_settings.parse_local_input(typed, settings_now())
    try:
        if script is None:
            raise ValueError("Choose a script first.")
        if typed and call_at is None:
            raise ValueError("Write the time as date and hour.")
        rows = planned_calls.create(sess, script, people, call_at=call_at, actor=actor())
        sess.commit()
        ready = sum(r.status == "planned" for r in rows)
        if ready:
            ok(f"{ready} call{'s' if ready != 1 else ''} planned" + ("." if typed else ": the first one starts in a moment."))
        if ready < len(rows):
            ok(f"{len(rows) - ready} on the list, waiting for a yes: ask them, then press \"They said yes\".")
    except ValueError as e:
        sess.rollback()
        err(str(e))
    return redirect(url_for("call_agent.index") + "#planned")


@bp.route("/calls/agent/plan/<int:row_id>/agreed", methods=["POST"])
def agreed(row_id):
    """Somebody on the list told us they are fine with the call."""
    sess = db()
    row = get_or_404(PlannedCall, row_id)
    try:
        planned_calls.agreed(sess, row, request.form.get("how"), actor())
        sess.commit()
        ok(f"Saved. The AI agent will call {row.person.display_name}, within your calling hours, on their clock.")
    except ValueError as e:
        sess.rollback()
        err(str(e))
    return redirect(url_for("call_agent.index") + "#planned")


@bp.route("/calls/agent/plan/bulk", methods=["POST"])
def bulk_plan():
    """The ticked calls on the list: they all said yes, or take them off."""
    sess, form = db(), request.form
    ids = form_ids("ids")
    rows = sess.query(PlannedCall).filter(PlannedCall.id.in_(ids)).order_by(PlannedCall.call_at).all() if ids else []
    if not rows:
        err("Tick at least one call first.")
        return redirect(url_for("call_agent.index") + "#planned")
    action = form.get("action")
    try:
        script = sess.get(CallScript, int_arg("script_id", 0, form)) if action == "script" else None
        done, left = planned_calls.bulk(sess, rows, action, form.get("how"), actor(), script=script)
        sess.commit()
    except ValueError as e:
        sess.rollback()
        err(str(e))
        return redirect(url_for("call_agent.index") + "#planned")
    what = {"agreed": f"Saved: {done} said yes. The AI calls them within your calling hours, on their clock.",
            "remove": f"Taken {done} off the list.",
            "script": f"{done} will use the script {script.name if script else ''}."}[action]
    ok(what + (f" {left} could not be changed any more (already called, planned or removed)." if left else ""))
    return redirect(url_for("call_agent.index") + "#planned")


@bp.route("/calls/agent/plan/<int:row_id>/time", methods=["POST"])
def change_time(row_id):
    """Another time for a call on the list, typed in their time or in ours."""
    sess, form = db(), request.form
    row = get_or_404(PlannedCall, row_id)
    try:
        when = (planned_calls.from_their_time(row, form.get("call_at")) if form.get("clock") == "theirs"
                else app_settings.parse_local_input(form.get("call_at"), settings_now()))
        planned_calls.reschedule(sess, row, when, actor())
        sess.commit()
        ok("Time changed." + (" The call still waits for their yes." if row.status == "waiting" else ""))
    except ValueError as e:
        sess.rollback()
        err(str(e))
    return redirect(url_for("call_agent.index") + "#planned")


@bp.route("/calls/agent/plan/<int:row_id>/script", methods=["POST"])
def change_script(row_id):
    """Another script for one call on the list."""
    sess = db()
    row = get_or_404(PlannedCall, row_id)
    try:
        planned_calls.change_script(sess, row, sess.get(CallScript, int_arg("script_id", 0, request.form)), actor())
        sess.commit()
        ok(f"The call will use the script {row.script.name}.")
    except ValueError as e:
        sess.rollback()
        err(str(e))
    return redirect(url_for("call_agent.index") + "#planned")


@bp.route("/calls/agent/plan/<int:row_id>/cancel", methods=["POST"])
def cancel_plan(row_id):
    sess = db()
    try:
        planned_calls.cancel(sess, get_or_404(PlannedCall, row_id), actor())
        sess.commit()
        ok("Taken off the list.")
    except ValueError as e:
        sess.rollback()
        err(str(e))
    return redirect(url_for("call_agent.index") + "#planned")


@bp.route("/calls/agent/hours", methods=["POST"])
def save_hours():
    """The days and times at which an AI may call people, on their clock."""
    sess, form = db(), request.form
    try:
        claude_calls.save_hours(sess, form.getlist("days"), form.get("start"), form.get("end"), actor(),
                                record=form.get("record") == "1", per_day=form.get("per_day"))
        if "retry_days" in form:
            planned_calls.save_retries(sess, form.get("retry_days"), form.get("retry_times"), actor())
        sess.commit()
        ok(f"Saved. The AI calls people {claude_calls.hours(sess)['text']}, on their clock.")
    except ValueError as e:
        sess.rollback()
        err(str(e))
    return redirect(url_for("call_agent.index") + "#hours")


@bp.route("/calls/agent/tests/<int:call_id>")
def test(call_id):
    row = get_or_404(AgentCall, call_id)
    return render_template("calls/agent_test.html", call=row, outcomes=call_agent.OUTCOMES,
                           recorded=agent_phone.recording(row.id) is not None, keep_days=config.RECORDING_DAYS)


@bp.route("/calls/agent/tests/<int:call_id>/recording.wav")
def recording(call_id):
    """The recording of a phone call, from our own server (the caller service writes it when the call ends)."""
    get_or_404(AgentCall, call_id)
    path = agent_phone.recording(call_id)
    if path is None:
        abort(404)
    return send_file(path, mimetype="audio/wav", conditional=True, max_age=0)


def _typed_script():
    """The script form, with the prompts under their own keys. A page without them leaves a script's prompts alone."""
    data = request.form.to_dict()
    data["prompts"] = {k: data[f"prompt_{k}"] for k in call_prompts.PROMPTS if f"prompt_{k}" in data} or None
    return data


@bp.route("/calls/agent/scripts/preview", methods=["POST"])
def preview_script():
    """Everything the agent would be told, with the script as it is typed now."""
    try:
        brief, example = call_agent.preview(db(), _typed_script())
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(brief=brief, example=example)


@bp.route("/calls/agent/scripts/new", methods=["GET", "POST"])
@bp.route("/calls/agent/scripts/<int:script_id>", methods=["GET", "POST"])
def script(script_id=None):
    sess = db()
    row = get_or_404(CallScript, script_id) if script_id else None
    values, own = row or call_agent.EXAMPLE, row.prompts if row else None
    if request.method == "POST":
        typed = _typed_script()
        try:
            row = call_agent.save_script(sess, typed, script=row, user=current_user(), actor=actor())
            sess.commit()
            ok("Script saved.")
            for warning in call_prompts.warnings(row.prompts):
                err(warning)
            return redirect(url_for("call_agent.index", script_id=row.id))
        except ValueError as e:
            sess.rollback()
            err(str(e))
            values, own = typed, typed["prompts"]       # keep what was typed
    return render_template("calls/agent_script.html", script_id=script_id, v=values, voices=call_agent.VOICES,
                           languages=call_agent.LANGUAGES, max_minutes=call_agent.MAX_MINUTES,
                           prompt_groups=call_prompts.form(own), prompt_words=call_prompts.WORDS)


@bp.route("/calls/agent/scripts/<int:script_id>/delete", methods=["POST"])
def delete_script(script_id):
    sess = db()
    call_agent.delete_script(sess, get_or_404(CallScript, script_id), actor())
    sess.commit()
    ok("Script deleted. Past tests stay in the list.")
    return redirect(url_for("call_agent.index"))
