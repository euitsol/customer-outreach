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

import httpx

from app import config
from app.channels.whatsapp import verify_signature  # noqa: F401  (same signing scheme for every Twilio webhook)

VOICE_PATH = "/webhooks/twilio/voice"
INCOMING_PATH = "/webhooks/twilio/voice/incoming"   # the phone number's "a call comes in" URL
MAX_RING_TARGETS = 10                               # Twilio rings at most ten parties at once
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


def access_token(identity, ttl=TOKEN_TTL_SECONDS, now=None, incoming=False):
    """A Twilio access token (JWT, HS256 with the API key secret) that lets one browser place calls through
    our TwiML App and, with `incoming`, be rung as `identity`. Expires after `ttl` seconds."""
    now = int(now or time.time())
    header = {"typ": "JWT", "alg": "HS256", "cty": "twilio-fpa;v=1"}
    payload = {
        "jti": f"{config.TWILIO_API_KEY_SID}-{now}", "iss": config.TWILIO_API_KEY_SID,
        "sub": config.TWILIO_ACCOUNT_SID, "iat": now, "exp": now + ttl,
        "grants": {"identity": identity,
                   "voice": {"outgoing": {"application_sid": config.TWILIO_TWIML_APP_SID}}},
    }
    if incoming:
        payload["grants"]["voice"]["incoming"] = {"allow": True}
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


def ring_twiml(call_id, identities, numbers, seconds):
    """An incoming call: ring these panel browsers and phones together; the first to answer gets the caller
    (who hears ringing until then). The browsers learn which `calls` row it is from the CallId parameter."""
    status_url = quoteattr(config.TRACK_BASE_URL + STATUS_PATH)
    targets = [f'<Client><Identity>{escape(i)}</Identity><Parameter name="CallId" value="{int(call_id)}"/></Client>'
               for i in identities]
    targets += [f"<Number>{escape(n)}</Number>" for n in numbers]
    return ('<?xml version="1.0" encoding="UTF-8"?><Response>'
            f'<Dial answerOnBridge="true" timeout="{int(seconds)}" action={status_url} method="POST">'
            + "".join(targets[:MAX_RING_TARGETS]) + "</Dial></Response>")


def reject_twiml(reason):
    return f'<?xml version="1.0" encoding="UTF-8"?><Response><Say>{escape(reason)}</Say><Hangup/></Response>'


EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response/>'


# ---------------------------------------------------------------------- calls the server places itself (an AI talks)

API = "https://api.twilio.com/2010-04-01"
AI_PATH = "/webhooks/twilio/voice/ai"        # Claude talks: + /<agent_calls id>, /heard, /machine
AGENT_PATH = "/webhooks/twilio/voice/agent"  # the AI agent talks: + /<agent_calls id>, /after
RING_SECONDS = 30
BALANCE_SECONDS = 300
# (language, sounds like a man) -> Twilio's name for a natural voice
SPEAKERS = {("en-GB", False): "Polly.Amy-Neural", ("en-GB", True): "Polly.Brian-Neural",
            ("en-US", False): "Polly.Danielle-Neural", ("en-US", True): "Polly.Stephen-Neural"}


class VoiceError(Exception):
    """Twilio refused or could not be reached; the text can be shown to the user."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def _calls_api(path, data):
    return _request("POST", f"/Calls{path}.json", data)


def _request(method, path, data=None, timeout=15):
    url = f"{API}/Accounts/{config.TWILIO_ACCOUNT_SID}{path}"
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.request(method, url, data=data, auth=(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN))
    except httpx.HTTPError as e:
        raise VoiceError(f"Could not reach Twilio: {e}") from None
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code >= 400:
        raise VoiceError(f"Twilio: {body.get('message') or f'HTTP {resp.status_code}'}", code=body.get("code"))
    return body


_balance = {"at": 0, "value": None}


def balance():
    """What is left on the Twilio account, for calls and WhatsApp: (amount, currency). Remembered for a few minutes
    (Twilio itself is a little behind). Raises VoiceError, also for a subaccount: only the main account has one."""
    if _balance["value"] is None or time.monotonic() - _balance["at"] > BALANCE_SECONDS:
        body = _request("GET", "/Balance.json", timeout=8)
        try:
            _balance["value"] = float(body["balance"]), body.get("currency") or ""
        except (KeyError, TypeError, ValueError):
            raise VoiceError("Twilio gave no balance for this account.") from None
        _balance["at"] = time.monotonic()
    return _balance["value"]


def place_call(number, path, max_seconds, detect_machine=False, record=False):
    """Ring `number`; when it is answered Twilio asks `path` on our address what to do. Returns the CallSid. With
    `detect_machine` Twilio reports to `path`/machine who picked up, in the background, so a person is greeted at once."""
    ours = config.TRACK_BASE_URL + path
    data = {"To": number, "From": config.TWILIO_VOICE_FROM, "Url": ours, "Method": "POST", "Timeout": str(RING_SECONDS),
            "TimeLimit": str(int(max_seconds)), "StatusCallback": config.TRACK_BASE_URL + STATUS_PATH,
            "StatusCallbackEvent": ["initiated", "ringing", "answered", "completed"]}
    if detect_machine:
        # businesses answer with a longer greeting than people at home: don't mistake it for a machine
        data |= {"MachineDetection": "Enable", "AsyncAmd": "true", "AsyncAmdStatusCallback": ours + "/machine",
                 "MachineDetectionSpeechThreshold": "3500"}
    if record:
        data |= {"Record": "true", "RecordingChannels": "dual"}       # both sides, each on its own channel
    body = _calls_api("", data)
    if not body.get("sid"):
        raise VoiceError("Twilio gave an unexpected answer.")
    return body["sid"]


def recording(call_sid):
    """The sound of a recorded call as MP3 bytes, or None when Twilio has none (yet). Raises VoiceError."""
    found = _request("GET", f"/Calls/{call_sid}/Recordings.json").get("recordings") or []
    done = [r for r in found if r.get("status") == "completed" and r.get("sid")]
    if not done:
        return None
    url = f"{API}/Accounts/{config.TWILIO_ACCOUNT_SID}/Recordings/{done[0]['sid']}.mp3"
    try:
        with httpx.Client(timeout=60) as client:
            resp = client.get(url, auth=(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN))
    except httpx.HTTPError as e:
        raise VoiceError(f"Could not reach Twilio: {e}") from None
    if resp.status_code >= 400:
        raise VoiceError(f"Twilio: HTTP {resp.status_code}")
    return resp.content


def change_call(call_sid, twiml):
    """Replace what a running call is doing."""
    _calls_api(f"/{call_sid}", {"Twiml": twiml})


def hang_up(call_sid):
    """End a call, ringing or answered."""
    try:
        _calls_api(f"/{call_sid}", {"Status": "completed"})
    except VoiceError as e:
        if e.code != 21220:                         # already over
            raise


def stream_twiml(url, conversation_id, ticket, after_path):
    """Connect the call's sound, both ways, to our WebSocket; when that ends Twilio asks `after_path`."""
    return _document(f'<Connect><Stream url={quoteattr(url)}><Parameter name="id" value="{int(conversation_id)}"/>'
                     f'<Parameter name="ticket" value={quoteattr(ticket)}/></Stream></Connect>'
                     f'<Redirect method="POST">{escape(config.TRACK_BASE_URL + after_path)}</Redirect>')


def _say(text, language, man=False):
    voice = SPEAKERS.get((language, man), SPEAKERS[("en-GB", man)])
    return f'<Say voice="{voice}" language={quoteattr(language)}>{escape(text)}</Say>'


def _document(content):
    return f'<?xml version="1.0" encoding="UTF-8"?><Response>{content}</Response>'


def say_and_listen(text, conversation_id, language, man=False):
    """Speak, then write down what they answer (they may interrupt). Their words, or an empty text after 8 seconds
    of silence, go to AI_PATH/<id>/heard."""
    heard = quoteattr(f"{config.TRACK_BASE_URL}{AI_PATH}/{int(conversation_id)}/heard")
    return _document(f'<Gather input="speech" action={heard} method="POST" language={quoteattr(language)} timeout="8" '
                     f'speechTimeout="1" actionOnEmptyResult="true">{_say(text, language, man)}</Gather>')


def hold(language, man=False):
    """While Claude thinks of an answer. If none comes, apologise and hang up instead of leaving them in silence."""
    return _document('<Pause length="7"/>' + _say("One moment, please.", language, man) + '<Pause length="20"/>'
                     + _say("Sorry, I have a technical problem and have to end this call. Goodbye.", language, man)
                     + "<Hangup/>")


def say_goodbye(text, language, man=False):
    return _document((_say(text, language, man) if text else "") + "<Hangup/>")
