"""Calls > AI agent: the scripts, a test conversation in the browser, phone calls by the agent, and what was said."""
from flask import Blueprint, jsonify, redirect, render_template, request, url_for
from sqlalchemy.orm import selectinload

from app import config
from app.channels import voice
from app.crm import agent_phone, call_agent, claude_calls
from app.models import AgentCall, Call, CallScript, Company, Person
from app.views.common import actor, current_user, db, err, get_or_404, int_arg, ok, paginate

bp = Blueprint("call_agent", __name__)


@bp.route("/calls/agent")
def index():
    sess = db()
    if call_agent.close_stale(sess):
        sess.commit()
    tests = (sess.query(AgentCall).options(selectinload(AgentCall.script), selectinload(AgentCall.company),
                                           selectinload(AgentCall.user),
                                           selectinload(AgentCall.call).selectinload(Call.person)).order_by(AgentCall.id.desc()))
    return render_template("calls/agent.html", scripts=sess.query(CallScript).order_by(CallScript.name).all(),
                           page=paginate(tests, 25), ready=call_agent.configured(), outcomes=call_agent.OUTCOMES,
                           model=config.GEMINI_LIVE_MODEL, script_id=int_arg("script_id"),
                           ws_url=config.CALL_AGENT_WS_URL, ws_port=config.CALL_AGENT_PORT,
                           voice_ready=voice.configured(), own_phones=claude_calls.own_phones(sess), hours=claude_calls.HOURS)


@bp.route("/calls/agent/companies.json")
def companies():
    """Companies with a website matching what is typed in the test panel."""
    term = (request.args.get("q") or "").strip()
    if len(term) < 2:
        return jsonify(companies=[])
    return jsonify(companies=[{"id": c.id, "name": c.name, "site": c.domain or c.website,
                               "email": call_agent.email_on_file(db(), company=c),
                               "problems": p.issue_count if p is not None and p.checked_at else None}
                              for c, p in call_agent.company_search(db(), term)])


@bp.route("/calls/agent/start", methods=["POST"])
def start():
    """Approve a test conversation; the browser then takes the ticket to the caller service."""
    sess = db()
    script = sess.get(CallScript, int_arg("script_id", 0, request.form))
    if script is None:
        return jsonify(error="Choose a script first."), 400
    company = sess.get(Company, int_arg("company_id", 0, request.form))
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
        row = agent_phone.start(sess, script, person=person, own_phone=own, company=company, actor=actor())
    except ValueError as e:
        sess.rollback()
        return jsonify(error=str(e)), 400
    sess.commit()
    return jsonify(id=row.id, to=row.call.to_number, url=url_for("call_agent.test", call_id=row.id),
                   status_url=url_for("calls.status", call_id=row.call_id),
                   hangup_url=url_for("call_agent.hang_up", call_id=row.id))


@bp.route("/calls/agent/phone/<int:call_id>/hangup", methods=["POST"])
def hang_up(call_id):
    row = agent_phone.get(db(), call_id)
    if row is None:
        return jsonify(error="No such call."), 404
    try:
        agent_phone.hang_up(db(), row)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True)


@bp.route("/calls/agent/tests/<int:call_id>")
def test(call_id):
    return render_template("calls/agent_test.html", call=get_or_404(AgentCall, call_id), outcomes=call_agent.OUTCOMES)


@bp.route("/calls/agent/scripts/new", methods=["GET", "POST"])
@bp.route("/calls/agent/scripts/<int:script_id>", methods=["GET", "POST"])
def script(script_id=None):
    sess = db()
    row = get_or_404(CallScript, script_id) if script_id else None
    values = row or call_agent.EXAMPLE
    if request.method == "POST":
        try:
            row = call_agent.save_script(sess, request.form, script=row, user=current_user(), actor=actor())
            sess.commit()
            ok("Script saved.")
            return redirect(url_for("call_agent.index", script_id=row.id))
        except ValueError as e:
            sess.rollback()
            err(str(e))
            values = request.form                       # keep what was typed
    return render_template("calls/agent_script.html", script_id=script_id, v=values, voices=call_agent.VOICES,
                           languages=call_agent.LANGUAGES, max_minutes=call_agent.MAX_MINUTES)


@bp.route("/calls/agent/scripts/<int:script_id>/delete", methods=["POST"])
def delete_script(script_id):
    sess = db()
    call_agent.delete_script(sess, get_or_404(CallScript, script_id), actor())
    sess.commit()
    ok("Script deleted. Past tests stay in the list.")
    return redirect(url_for("call_agent.index"))
