"""WhatsApp through Twilio (Programmable Messaging API).

Sending:   POST https://api.twilio.com/2010-04-01/Accounts/<SID>/Messages.json  (To=whatsapp:+<number>)
Receiving: Twilio POSTs form data to /webhooks/twilio/whatsapp (set it as "incoming messages" URL on the
           WhatsApp sender); delivery updates go to /webhooks/twilio/status, which we pass per message.
           Every request is signed with the auth token (X-Twilio-Signature).

Free-form text can only be sent within 24 hours of the person's last message to you; outside that
window WhatsApp requires an approved template (a Twilio Content SID, HX...).
"""
import base64
import hashlib
import hmac
import json
import re

import httpx

from app import config
from app.clock import utcnow

API = "https://api.twilio.com/2010-04-01"
SERVICE_WINDOW_HOURS = 24
STATUS_PATH = "/webhooks/twilio/status"


class WhatsAppError(Exception):
    def __init__(self, message, code=None, permanent=False):
        super().__init__(message)
        self.code = code
        self.permanent = permanent


def configured():
    return bool(config.TWILIO_ACCOUNT_SID and config.TWILIO_AUTH_TOKEN
                and (config.TWILIO_WHATSAPP_FROM or config.TWILIO_MESSAGING_SERVICE_SID))


def _post(data, client=None):
    if not configured():
        raise WhatsAppError("WhatsApp is not configured (TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN / "
                            "TWILIO_WHATSAPP_FROM).")
    if config.TWILIO_MESSAGING_SERVICE_SID:
        data["MessagingServiceSid"] = config.TWILIO_MESSAGING_SERVICE_SID
    else:
        data["From"] = config.TWILIO_WHATSAPP_FROM
    data["StatusCallback"] = config.TRACK_BASE_URL + STATUS_PATH
    url = f"{API}/Accounts/{config.TWILIO_ACCOUNT_SID}/Messages.json"
    auth = (config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN)
    try:
        if client is not None:
            resp = client.post(url, data=data, auth=auth)
        else:
            with httpx.Client(timeout=20) as c:
                resp = c.post(url, data=data, auth=auth)
    except httpx.HTTPError as e:
        raise WhatsAppError(f"Could not reach Twilio: {e}")
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code >= 400 or body.get("error_code"):
        code = body.get("code") or body.get("error_code")
        msg = body.get("message") or body.get("error_message") or f"HTTP {resp.status_code}"
        raise WhatsAppError(f"Twilio error {code}: {msg}", code=code,
                            permanent=resp.status_code in (400, 401, 403, 404))
    if not body.get("sid"):
        raise WhatsAppError(f"Unexpected Twilio response: {json.dumps(body)[:300]}")
    return body["sid"]


def _to(wa_id):
    return f"whatsapp:+{wa_id}"


def send_text(to_wa_id, body, client=None):
    return _post({"To": _to(to_wa_id), "Body": body[:1600]}, client=client)


def send_media(to_wa_id, media_url, body=None, client=None):
    """One file (image, video, audio, document) that Twilio downloads from `media_url`; `body` is the caption.
    Like free text, only inside the 24-hour window."""
    data = {"To": _to(to_wa_id), "MediaUrl": media_url}
    if body:
        data["Body"] = body[:1600]
    return _post(data, client=client)


def send_template(to_wa_id, name, language=None, body_params=None, client=None):
    """`name` is the template's Content SID (HX...); `language` is unused (a Content SID is one language)."""
    data = {"To": _to(to_wa_id), "ContentSid": name}
    if body_params:
        data["ContentVariables"] = json.dumps({str(i): str(p) for i, p in enumerate(body_params, 1)})
    return _post(data, client=client)


# ---------------------------------------------------------------------- webhooks

def verify_signature(url, form, header):
    """Twilio signs the full public URL followed by the POST fields sorted by name."""
    if not config.TWILIO_AUTH_TOKEN:
        return False
    signed = url + "".join(f"{k}{form[k]}" for k in sorted(form))
    digest = hmac.new(config.TWILIO_AUTH_TOKEN.encode(), signed.encode(), hashlib.sha1).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode(), header or "")


def parse_webhook(payload):
    """Flatten a Twilio form (plus `_kind`: 'message' | 'status') into ('message'|'status', dict) items."""
    p = payload or {}
    sid = p.get("MessageSid") or p.get("SmsMessageSid")
    if not sid:
        return []
    if p.get("_kind") == "status":
        status = (p.get("MessageStatus") or "").lower()
        status = "failed" if status == "undelivered" else status
        err = p.get("ErrorCode")
        return [("status", {"id": sid, "status": status, "timestamp": utcnow(), "recipient": p.get("To"),
                            "error": f"{err}: {p.get('ErrorMessage') or 'delivery failed'}" if err else None})]
    text = p.get("Body") or ""
    if int(p.get("NumMedia") or 0) > 0:
        text = f"[{p.get('MediaContentType0') or 'media'}] {text}".strip()
    elif p.get("Latitude"):
        text = f"[location] {p.get('Latitude')},{p.get('Longitude')}"
    media = [{"url": p[f"MediaUrl{i}"], "type": p.get(f"MediaContentType{i}") or ""}
             for i in range(int(p.get("NumMedia") or 0)) if p.get(f"MediaUrl{i}")]
    return [("message", {"id": sid, "from": (p.get("From") or "").replace("whatsapp:", ""), "media": media,
                         "name": p.get("ProfileName"), "timestamp": utcnow(), "text": text,
                         "type": "media" if int(p.get("NumMedia") or 0) > 0 else "text",
                         "context_id": p.get("OriginalRepliedMessageSid"), "raw": dict(p)})]


def fetch_media(url, client=None):
    """Download a file a person sent us (Twilio keeps it; the address needs our credentials).
    Returns (bytes, content type)."""
    if not url.startswith("https://api.twilio.com/"):
        raise WhatsAppError("That is not a Twilio media address.")
    auth = (config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN)
    try:
        if client is not None:
            resp = client.get(url, auth=auth, follow_redirects=True)
        else:
            with httpx.Client(timeout=30) as c:
                resp = c.get(url, auth=auth, follow_redirects=True)
    except httpx.HTTPError as e:
        raise WhatsAppError(f"Could not reach Twilio: {e}")
    if resp.status_code >= 400:
        raise WhatsAppError(f"Twilio no longer has this file (HTTP {resp.status_code}).")
    return resp.content, resp.headers.get("content-type", "application/octet-stream").split(";")[0]


# ---------------------------------------------------------------------- templates (Twilio Content API)
#
# List:   GET  https://content.twilio.com/v1/ContentAndApprovals   (templates + their WhatsApp approval)
# Create: POST https://content.twilio.com/v1/Content               (JSON; a draft, not yet shown to Meta)
# Submit: POST https://content.twilio.com/v1/Content/<HX...>/ApprovalRequests/whatsapp   (JSON; Meta reviews it)

CONTENT_API = "https://content.twilio.com/v1"
TEMPLATE_CATEGORIES = ("MARKETING", "UTILITY")


def _content(method, path, json_body=None, client=None, timeout=30):
    if not (config.TWILIO_ACCOUNT_SID and config.TWILIO_AUTH_TOKEN):
        raise WhatsAppError("Twilio is not configured (TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN).")
    url = path if path.startswith("http") else f"{CONTENT_API}{path}"
    auth = (config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN)
    try:
        if client is not None:
            resp = client.request(method, url, json=json_body, auth=auth)
        else:
            with httpx.Client(timeout=timeout) as c:
                resp = c.request(method, url, json=json_body, auth=auth)
    except httpx.HTTPError as e:
        raise WhatsAppError(f"Could not reach Twilio: {e}")
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code >= 400:
        raise WhatsAppError(f"Twilio error {body.get('code') or resp.status_code}: "
                            f"{body.get('message') or 'request failed'}",
                            code=body.get("code"), permanent=resp.status_code in (400, 401, 403, 404))
    return body


def _template_view(c):
    """One Content record (from ContentAndApprovals) as plain data."""
    wa = (c.get("approval_requests") or {})
    types = c.get("types") or {}
    body = next((t.get("body") for t in types.values() if isinstance(t, dict) and t.get("body")), None)
    return {"sid": c.get("sid"), "name": c.get("friendly_name"), "language": c.get("language"),
            "status": wa.get("status") or "unsubmitted", "category": wa.get("category"),
            "whatsapp_name": wa.get("name"), "rejection_reason": wa.get("rejection_reason") or None,
            "body": body, "variables": c.get("variables") or {}, "created": c.get("date_created")}


def list_templates(status=None, client=None):
    """Every Twilio Content template with its WhatsApp approval status (approved | pending | received |
    rejected | paused | disabled | unsubmitted), newest first."""
    out, url = [], f"{CONTENT_API}/ContentAndApprovals?PageSize=100"
    while url and len(out) < 1000:
        data = _content("GET", url, client=client)
        out += [_template_view(c) for c in data.get("contents", [])]
        url = (data.get("meta") or {}).get("next_page_url")
    if status:
        out = [t for t in out if t["status"] == status.lower()]
    return sorted(out, key=lambda t: t["created"] or "", reverse=True)


def create_template(name, body, language="en", variable_examples=None, client=None):
    """Create a text template (a draft: WhatsApp has not seen it yet). `body` uses {{1}}, {{2}}... and every
    variable needs an example value (Meta reviews those). Returns the new Content SID."""
    payload = {"friendly_name": name, "language": language,
               "variables": {str(i): str(v) for i, v in enumerate(variable_examples or [], 1)},
               "types": {"twilio/text": {"body": body}}}
    return _content("POST", "/Content", payload, client=client)["sid"]


def submit_template(sid, whatsapp_name, category, client=None):
    """Send a template to WhatsApp for approval. It can't be edited afterwards; approval takes minutes to days."""
    body = _content("POST", f"/Content/{sid}/ApprovalRequests/whatsapp",
                    {"name": whatsapp_name, "category": category}, client=client)
    return {"status": body.get("status") or "received", "category": body.get("category") or category,
            "name": body.get("name") or whatsapp_name}


_VAR = re.compile(r"\{\{\s*(\d+)\s*\}\}")
_TEMPLATE_CACHE = {}


def template_variables(body):
    """The variable numbers a template body uses, in order: [1, 2, 3]."""
    return sorted({int(n) for n in _VAR.findall(body or "")})


def render_text(body, params):
    """The template body with {{1}}, {{2}}... replaced by `params` (a missing value stays as {{n}})."""
    def repl(m):
        i = int(m.group(1)) - 1
        return str(params[i]) if 0 <= i < len(params or []) else m.group(0)
    return _VAR.sub(repl, body or "")


def fetch_template(sid, client=None, timeout=8):
    """One template's text and variable examples: {sid, name, language, body, variables}. A template can't be
    edited once submitted, so a successful lookup is remembered for the life of the process."""
    if sid in _TEMPLATE_CACHE:
        return _TEMPLATE_CACHE[sid]
    c = _content("GET", f"/Content/{sid}", client=client, timeout=timeout)
    types = c.get("types") or {}
    body = next((t.get("body") for t in types.values() if isinstance(t, dict) and t.get("body")), None)
    info = {"sid": c.get("sid") or sid, "name": c.get("friendly_name"), "language": c.get("language"),
            "body": body, "variables": c.get("variables") or {}}
    _TEMPLATE_CACHE[sid] = info
    return info
