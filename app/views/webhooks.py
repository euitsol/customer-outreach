"""Inbound provider webhooks (public; authenticated by signature)."""
from flask import Blueprint, Response, abort, request

from app import config
from app.channels import voice, whatsapp
from app.crm import agent_phone, calls, claude_calls, conversations
from app.views.common import db

bp = Blueprint("webhooks", __name__)


def _handle(kind):
    form = request.form.to_dict()
    # Twilio signs the public URL; behind the proxy request.url is the internal one.
    url = config.TRACK_BASE_URL + request.path
    if not whatsapp.verify_signature(url, form, request.headers.get("X-Twilio-Signature")):
        print("twilio webhook: bad or missing signature (check TWILIO_AUTH_TOKEN and TRACK_BASE_URL)", flush=True)
        abort(403)
    form["_kind"] = kind
    sess = db()
    conversations.process_whatsapp_webhook(sess, form)
    sess.commit()
    return "", 200


@bp.route("/webhooks/twilio/whatsapp", methods=["POST"])
def whatsapp_receive():
    """Incoming WhatsApp message (the sender's "when a message comes in" URL)."""
    return _handle("message")


@bp.route("/webhooks/twilio/status", methods=["POST"])
def whatsapp_status():
    """Delivery updates for messages we sent (URL is passed with every send)."""
    return _handle("status")


NOBODY = "Sorry, nobody is available to take your call right now. Please try again later."


def _voice_form():
    form = request.form.to_dict()
    if not voice.verify_signature(config.TRACK_BASE_URL + request.path, form, request.headers.get("X-Twilio-Signature")):
        print("twilio voice webhook: bad or missing signature (check TWILIO_AUTH_TOKEN and TRACK_BASE_URL)", flush=True)
        abort(403)
    return form


def _twiml(xml):
    return Response(xml, mimetype="text/xml")


@bp.route(voice.VOICE_PATH, methods=["POST"])
def voice_connect():
    """The softphone connected (this is the TwiML App's Voice URL): ring the number that was approved."""
    form = _voice_form()
    sess = db()
    call = calls.connect(sess, form.get("CallId"), form.get("CallSid"), form.get("To"))
    if call is None:
        return _twiml(voice.reject_twiml("This call was not started from the panel."))
    sess.commit()
    return _twiml(voice.dial_twiml(call.to_number))


@bp.route(voice.INCOMING_PATH, methods=["POST"])
def voice_incoming():
    """Someone rang our number (this is the number's "a call comes in" URL): ring the panel and the phones
    set on the Calls page."""
    from app import settings as app_settings
    form = _voice_form()
    sess = db()
    call = calls.receive(sess, form)
    if call is None:
        return _twiml(voice.reject_twiml(NOBODY))
    s = app_settings.load(sess)
    identities, numbers = calls.ring_targets(sess, s)
    if not (identities or numbers):                        # ringing is switched off everywhere
        calls.record_status(sess, {"CallSid": call.external_id, "CallStatus": "completed"})
        sess.commit()
        return _twiml(voice.reject_twiml(NOBODY))
    sess.commit()
    return _twiml(voice.ring_twiml(call.id, identities, numbers, min(max(s["voice_ring_seconds"], 5), 60)))


@bp.route(voice.STATUS_PATH, methods=["POST"])
def voice_status():
    """Progress of the person's phone (ringing, answered, ended) and the final result of the dial."""
    form = _voice_form()
    sess = db()
    call = calls.record_status(sess, form)
    if call is not None:
        claude_calls.phone_status(sess, call)
        agent_phone.phone_status(sess, call)
    sess.commit()
    if call is not None and call.direction == "in" and form.get("DialCallStatus") and call.status != "completed":
        return _twiml(voice.reject_twiml(NOBODY))          # the caller is still on the line: say why it stops
    return _twiml(voice.EMPTY_TWIML)


@bp.route(voice.AI_PATH + "/<int:conversation_id>", methods=["POST"])
def ai_answered(conversation_id):
    """Somebody picked up a call on which Claude talks: say who is calling and listen."""
    _voice_form()
    sess = db()
    twiml = claude_calls.answered(sess, conversation_id)
    sess.commit()
    return _twiml(twiml)


@bp.route(voice.AI_PATH + "/<int:conversation_id>/heard", methods=["POST"])
def ai_heard(conversation_id):
    """What they said (or silence): keep the line open until Claude answers."""
    form = _voice_form()
    sess = db()
    twiml = claude_calls.heard(sess, conversation_id, form.get("SpeechResult"))
    sess.commit()
    return _twiml(twiml)


@bp.route(voice.AI_PATH + "/<int:conversation_id>/machine", methods=["POST"])
def ai_machine(conversation_id):
    """Twilio's verdict on who picked up."""
    form = _voice_form()
    sess = db()
    claude_calls.picked_up_by(sess, conversation_id, form.get("AnsweredBy"))
    sess.commit()
    return "", 204


@bp.route(voice.AGENT_PATH + "/<int:conversation_id>", methods=["POST"])
def agent_answered(conversation_id):
    """Somebody picked up a call by the AI agent: connect the sound to the caller service."""
    _voice_form()
    sess = db()
    twiml = agent_phone.answered(sess, conversation_id)
    sess.commit()
    return _twiml(twiml)


@bp.route(voice.AGENT_PATH + "/<int:conversation_id>/after", methods=["POST"])
def agent_after(conversation_id):
    """The agent has finished, or its sound never got through."""
    _voice_form()
    sess = db()
    twiml = agent_phone.after(sess, conversation_id)
    sess.commit()
    return _twiml(twiml)
