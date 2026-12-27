"""Calls: the browser softphone (dial any number or a person) and the call log."""
from flask import Blueprint, jsonify, redirect, render_template, request, url_for
from sqlalchemy.orm import selectinload

from app import config, settings as app_settings
from app.channels import voice
from app.crm import audit, calls as call_svc, claude_calls, people as people_svc
from app.models import Call, Person
from app.views.common import actor, current_user, db, err, form_bool, get_or_404, int_arg, ok, paginate, settings_now

bp = Blueprint("calls", __name__)


@bp.route("/calls")
def index():
    sess = db()
    if call_svc.close_stale(sess):
        sess.commit()
    me = current_user()
    mine = request.args.get("mine") == "1" and me is not None
    q = call_svc.log_query(sess, request.args.get("q"), me.id if mine else None)
    page = paginate(q.options(selectinload(Call.person), selectinload(Call.user)), 50)
    person = sess.get(Person, int_arg("person_id", 0) or 0)
    number = (request.args.get("number") or "").strip() or (call_svc.number_for(person) if person else "") or ""
    return render_template("calls/index.html", page=page, mine=mine, person=person, number=number,
                           ready=voice.configured(), missing=voice.missing(), outcome=call_svc.outcome_label,
                           caller_id=config.TWILIO_VOICE_FROM, final=call_svc.FINAL, s=settings_now(),
                           incoming_url=config.TRACK_BASE_URL + voice.INCOMING_PATH)


@bp.route("/calls/token")
def token():
    """A short-lived Twilio access token for this browser: place calls and, when the panel is set to ring,
    receive them."""
    if not voice.configured():
        return jsonify(error="Calling is not set up yet (see Workspace > Integrations)."), 409
    ring = bool(settings_now()["voice_ring_browser"])
    return jsonify(token=voice.access_token(call_svc.browser_identity(current_user()), incoming=ring),
                   ttl=voice.TOKEN_TTL_SECONDS, incoming=ring)


@bp.route("/calls/people.json")
def people():
    """People with a phone number matching what is typed in the dialler."""
    term = (request.args.get("q") or "").strip()
    if len(term) < 2:
        return jsonify(people=[])
    rows = (people_svc.search_query(db(), term).filter(Person.phone.isnot(None), Person.phone != "")
            .order_by(Person.last_activity_at.desc().nullslast(), Person.id.desc()).limit(8).all())
    hours = claude_calls.hours(db())
    return jsonify(people=[{"id": p.id, "name": p.display_name, "phone": p.phone,
                            "company": p.company.name if p.company else None,
                            "blocked": bool(p.do_not_contact) or any(c.channel == "phone" and c.status == "revoked" for c in p.consents),
                            "where": claude_calls.where(p, hours=hours),
                            "ai_ok": any(c.channel == "phone" and c.status == "granted" for c in p.consents)}
                           for p in rows])


@bp.route("/calls/start", methods=["POST"])
def start():
    """Approve and log a call; the browser dials only after this says yes."""
    sess = db()
    person = sess.get(Person, int_arg("person_id", 0, request.form) or 0)
    try:
        call = call_svc.start(sess, number=request.form.get("number"), person=person, user=current_user(),
                              actor=actor())
    except call_svc.CallBlocked as e:
        sess.rollback()
        return jsonify(error=str(e)), 400
    sess.commit()
    who = call.person
    return jsonify(id=call.id, to=call.to_number,
                   person={"id": who.id, "name": who.display_name} if who is not None else None,
                   end_url=url_for("calls.end", call_id=call.id), note_url=url_for("calls.note", call_id=call.id),
                   status_url=url_for("calls.status", call_id=call.id))


@bp.route("/calls/<int:call_id>.json")
def status(call_id):
    """How the call stands in the log (the softphone shows Twilio's result: busy, no answer, ...)."""
    call = get_or_404(Call, call_id)
    who = call.person
    return jsonify(id=call.id, direction=call.direction, number=call.number, status=call.status,
                   outcome=call_svc.outcome_label(call), error=call.error, final=call.status in call_svc.FINAL,
                   person={"id": who.id, "name": who.display_name} if who is not None else None,
                   answered_url=url_for("calls.answered", call_id=call.id),
                   end_url=url_for("calls.end", call_id=call.id))


@bp.route("/calls/<int:call_id>/answered", methods=["POST"])
def answered(call_id):
    """This browser picked up an incoming call."""
    sess = db()
    call = get_or_404(Call, call_id)
    call_svc.answered_in_browser(sess, call, current_user())
    sess.commit()
    return jsonify(id=call.id, status=call.status)


@bp.route("/calls/incoming", methods=["POST"])
def incoming():
    """Who gets rung when someone calls our number."""
    sess = db()
    numbers, bad = call_svc.forward_numbers(request.form.get("voice_forward_numbers"))
    if bad:
        err(f"Not saved: {', '.join(bad)} is not a phone number. Write numbers in international format, "
            "e.g. +880 1712 345678.")
        return redirect(url_for("calls.index"))
    if len(numbers) > voice.MAX_RING_TARGETS:
        err(f"At most {voice.MAX_RING_TARGETS} phones can ring at once.")
        return redirect(url_for("calls.index"))
    values = {"voice_ring_browser": form_bool("voice_ring_browser"), "voice_forward_numbers": ", ".join(numbers),
              "voice_ring_seconds": min(max(int_arg("voice_ring_seconds", 25, request.form), 5), 60)}
    app_settings.save_many(sess, values)
    audit.record(sess, actor(), "update", "settings", "incoming_calls", values)
    sess.commit()
    ok("Incoming call settings saved.")
    return redirect(url_for("calls.index"))


@bp.route("/calls/<int:call_id>/end", methods=["POST"])
def end(call_id):
    sess = db()
    call = get_or_404(Call, call_id)
    call_svc.finish_from_browser(sess, call, answered=request.form.get("answered") == "1",
                                 seconds=int_arg("seconds", None, request.form),
                                 reason=(request.form.get("reason") or "").strip() or None)
    sess.commit()
    return jsonify(id=call.id, status=call.status, outcome=call_svc.outcome_label(call))


@bp.route("/calls/<int:call_id>/note", methods=["POST"])
def note(call_id):
    sess = db()
    call = get_or_404(Call, call_id)
    call_svc.set_note(sess, call, request.form.get("note"), actor())
    sess.commit()
    ok("Note saved.")
    return redirect(url_for("calls.index"))
