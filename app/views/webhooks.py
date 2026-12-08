"""Inbound provider webhooks (public; authenticated by signature)."""
from flask import Blueprint, Response, abort, request

from app import config
from app.channels import voice, whatsapp
from app.crm import calls, conversations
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


@bp.route(voice.STATUS_PATH, methods=["POST"])
def voice_status():
    """Progress of the person's phone (ringing, answered, ended) and the final result of the dial."""
    form = _voice_form()
    sess = db()
    calls.record_status(sess, form)
    sess.commit()
    return _twiml(voice.EMPTY_TWIML)
