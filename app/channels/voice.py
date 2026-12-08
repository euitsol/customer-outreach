"""Voice calls through Twilio (Programmable Voice + the Voice JavaScript SDK in the browser).

The panel is a softphone: the browser gets a short-lived access token (`access_token`), connects to Twilio
over WebRTC, and Twilio asks our TwiML App URL (/webhooks/twilio/voice) what to do with that connection.
We answer with `dial_twiml`: ring the number, showing TWILIO_VOICE_FROM as caller ID. Progress arrives at
/webhooks/twilio/voice/status. Every request from Twilio is signed like the WhatsApp ones.

Needs, on top of the account SID / auth token: an API key (signs the access tokens), a TwiML App (points
at our URL) and a voice-capable number. `tools/twilio_voice_setup.py` creates the first two.
"""
import base64
import hashlib
import hmac
import json
import time
from xml.sax.saxutils import escape, quoteattr

from app import config
from app.channels.whatsapp import verify_signature  # noqa: F401  (same signing scheme for every Twilio webhook)

VOICE_PATH = "/webhooks/twilio/voice"
STATUS_PATH = "/webhooks/twilio/voice/status"
TOKEN_TTL_SECONDS = 3600

SETTINGS = ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_VOICE_FROM", "TWILIO_API_KEY_SID",
            "TWILIO_API_KEY_SECRET", "TWILIO_TWIML_APP_SID")


def missing():
    """Names of the .env settings that are still empty (none: calls can be placed)."""
    return [name for name in SETTINGS if not getattr(config, name)]


def configured():
    return not missing()


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def access_token(identity, ttl=TOKEN_TTL_SECONDS, now=None):
    """A Twilio access token (JWT, HS256 with the API key secret) that lets one browser place calls through
    our TwiML App. It cannot receive calls and expires after `ttl` seconds."""
    now = int(now or time.time())
    header = {"typ": "JWT", "alg": "HS256", "cty": "twilio-fpa;v=1"}
    payload = {
        "jti": f"{config.TWILIO_API_KEY_SID}-{now}", "iss": config.TWILIO_API_KEY_SID,
        "sub": config.TWILIO_ACCOUNT_SID, "iat": now, "exp": now + ttl,
        "grants": {"identity": identity,
                   "voice": {"outgoing": {"application_sid": config.TWILIO_TWIML_APP_SID}}},
    }
    signed = b".".join(_b64(json.dumps(part, separators=(",", ":")).encode()) for part in (header, payload))
    signature = hmac.new(config.TWILIO_API_KEY_SECRET.encode(), signed, hashlib.sha256).digest()
    return (signed + b"." + _b64(signature)).decode()


def dial_twiml(number):
    """Ring `number` and connect it to the browser. The person only hears ringing stop when they pick up
    (answerOnBridge), and each stage of their phone ringing is reported to STATUS_PATH."""
    status_url = config.TRACK_BASE_URL + STATUS_PATH
    return ('<?xml version="1.0" encoding="UTF-8"?><Response>'
            f'<Dial callerId={quoteattr(config.TWILIO_VOICE_FROM)} answerOnBridge="true" '
            f'action={quoteattr(status_url)} method="POST">'
            f'<Number statusCallback={quoteattr(status_url)} statusCallbackMethod="POST" '
            f'statusCallbackEvent="initiated ringing answered completed">{escape(number)}</Number>'
            '</Dial></Response>')


def reject_twiml(reason):
    return f'<?xml version="1.0" encoding="UTF-8"?><Response><Say>{escape(reason)}</Say><Hangup/></Response>'


EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response/>'
