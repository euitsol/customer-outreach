"""Voice calls: the softphone's token, approving a call, Twilio's instructions and progress webhooks, the log."""
import base64
import hashlib
import hmac
import json
import re

import pytest

from app import config
from app.channels import voice
from app.crm import calls as call_svc, people as people_svc
from app.db import SessionLocal
from app.models import AuditLog, Call, Person
from app.services import add_suppression
from app.web import app


@pytest.fixture(scope="module")
def client():
    app.config["TESTING"] = True
    c = app.test_client()
    assert c.post("/login", data={"username": "admin", "password": "secret"}).status_code == 302
    return c


@pytest.fixture
def twilio(monkeypatch):
    monkeypatch.setattr(config, "TWILIO_ACCOUNT_SID", "ACtest")
    monkeypatch.setattr(config, "TWILIO_AUTH_TOKEN", "authtoken")
    monkeypatch.setattr(config, "TWILIO_VOICE_FROM", "+18175550123")
    monkeypatch.setattr(config, "TWILIO_API_KEY_SID", "SKtest")
    monkeypatch.setattr(config, "TWILIO_API_KEY_SECRET", "keysecret")
    monkeypatch.setattr(config, "TWILIO_TWIML_APP_SID", "APtest")


def csrf(client):
    return re.search(r'name="csrf" content="([^"]+)"', client.get("/people").get_data(as_text=True)).group(1)


def post(client, url, **data):
    return client.post(url, data=data, headers={"X-CSRF-Token": csrf(client)})


def hook(path, form, sign=True):
    """POST a Twilio-style form to a webhook, signed like Twilio does."""
    sig = ""
    if sign:
        signed = config.TRACK_BASE_URL + path + "".join(f"{k}{form[k]}" for k in sorted(form))
        sig = base64.b64encode(hmac.new(b"authtoken", signed.encode(), hashlib.sha1).digest()).decode()
    return app.test_client().post(path, data=form, headers={"X-Twilio-Signature": sig})


def make_person(email, phone, first="Orla"):
    s = SessionLocal()
    p, _ = people_svc.upsert(s, email=email, phone=phone, first_name=first, last_name="Kelly")
    s.commit()
    pid = p.id
    s.close()
    return pid


def test_calls_page_explains_what_is_missing_until_configured(client, monkeypatch):
    for name in voice.SETTINGS:
        monkeypatch.setattr(config, name, "")
    html = client.get("/calls").get_data(as_text=True)
    assert "Calling is not set up yet" in html and "TWILIO_TWIML_APP_SID" in html and "calls.js" not in html
    assert client.get("/calls/token").status_code == 409
    r = post(client, "/calls/start", number="+353871234567")
    assert r.status_code == 400 and "not set up" in r.get_json()["error"]


def test_token_is_a_twilio_access_token(client, twilio):
    token = client.get("/calls/token").get_json()["token"]
    head, body, sig = token.split(".")
    pad = lambda part: part + "=" * (-len(part) % 4)                       # noqa: E731
    payload = json.loads(base64.urlsafe_b64decode(pad(body)))
    assert json.loads(base64.urlsafe_b64decode(pad(head))) == {"typ": "JWT", "alg": "HS256", "cty": "twilio-fpa;v=1"}
    assert payload["iss"] == "SKtest" and payload["sub"] == "ACtest" and payload["exp"] - payload["iat"] == 3600
    assert payload["grants"] == {"identity": "admin", "voice": {"outgoing": {"application_sid": "APtest"},
                                                                "incoming": {"allow": True}}}
    expected = hmac.new(b"keysecret", f"{head}.{body}".encode(), hashlib.sha256).digest()
    assert base64.urlsafe_b64decode(pad(sig)) == expected
    assert app.test_client().get("/calls/token").status_code == 302          # signed-out: to the login page


def test_call_to_a_person_from_start_to_hang_up(client, twilio):
    pid = make_person("orla@calls.example", "+353871234567")
    page = client.get(f"/calls?person_id={pid}").get_data(as_text=True)
    assert 'value="+353871234567"' in page and "Orla Kelly" in page and "twilio-voice" in page

    r = post(client, "/calls/start", person_id=pid)
    assert r.status_code == 200
    started = r.get_json()
    assert started["to"] == "+353871234567" and started["person"] == {"id": pid, "name": "Orla Kelly"}
    cid = started["id"]

    # Twilio asks what to do with the browser's connection: only a signed request for this call gets a <Dial>
    ask = {"CallSid": "CAparent1", "From": "client:admin", "To": "+353871234567", "CallId": str(cid)}
    assert hook("/webhooks/twilio/voice", ask, sign=False).status_code == 403
    twiml = hook("/webhooks/twilio/voice", ask)
    xml = twiml.get_data(as_text=True)
    assert twiml.mimetype == "text/xml" and 'callerId="+18175550123"' in xml and ">+353871234567</Number>" in xml
    assert "https://track.example.com/webhooks/twilio/voice/status" in xml
    assert "<Hangup/>" in hook("/webhooks/twilio/voice", ask).get_data(as_text=True)      # a call connects once

    child = {"CallSid": "CAchild1", "ParentCallSid": "CAparent1"}
    hook("/webhooks/twilio/voice/status", dict(child, CallStatus="ringing"))
    hook("/webhooks/twilio/voice/status", dict(child, CallStatus="in-progress"))
    hook("/webhooks/twilio/voice/status", dict(child, CallStatus="ringing"))              # late, out of order
    s = SessionLocal()
    call = s.get(Call, cid)
    assert call.status == "in-progress" and call.answered_at and call.external_id == "CAparent1"
    s.close()

    hook("/webhooks/twilio/voice/status", dict(child, CallStatus="completed", CallDuration="83"))
    done = hook("/webhooks/twilio/voice/status", {"CallSid": "CAparent1", "CallStatus": "in-progress",
                                                  "DialCallStatus": "completed", "DialCallDuration": "84"})
    assert done.mimetype == "text/xml" and "<Response/>" in done.get_data(as_text=True)
    post(client, f"/calls/{cid}/end", answered="1", seconds="80")        # the browser's view never overrides Twilio's
    s = SessionLocal()
    call = s.get(Call, cid)
    assert (call.status, call.duration_seconds, call.person_id, call.from_number) == ("completed", 84, pid, "+18175550123")
    assert call_svc.outcome_label(call) == "Answered (1:24)"
    assert s.get(Person, pid).last_contacted_at is not None
    audit = s.query(AuditLog).filter_by(entity_type="call", entity_id=str(cid), action="call").one()
    assert audit.actor_type == "user" and audit.changes["to"] == "+353871234567"
    s.close()

    assert post(client, f"/calls/{cid}/note", note="Wants a quote by Friday.").status_code == 302
    log = client.get("/calls").get_data(as_text=True)
    assert "Answered (1:24)" in log and "Wants a quote by Friday." in log and "Orla Kelly" in log
    timeline = client.get(f"/people/{pid}").get_data(as_text=True)
    assert "Call to +353871234567: Answered (1:24)" in timeline and "Wants a quote by Friday." in timeline
    assert f'href="/calls?person_id={pid}"' in timeline                    # the Call button


def test_any_number_can_be_called_and_is_matched_to_a_person(client, twilio):
    r = post(client, "/calls/start", number="00353 1 555 0199")            # nobody in the CRM
    unknown = r.get_json()
    assert r.status_code == 200 and unknown["to"] == "+35315550199" and unknown["person"] is None

    pid = make_person("niall@calls.example", "+353861110000", first="Niall")
    known = post(client, "/calls/start", number="+353 86 111 0000").get_json()
    assert known["person"]["id"] == pid

    for bad in ("", "hello", "12"):
        r = post(client, "/calls/start", number=bad)
        assert r.status_code == 400 and r.get_json()["error"]
    assert "Unknown number" in client.get("/calls?q=5550199").get_data(as_text=True)


def test_unanswered_and_failed_calls(client, twilio):
    cid = post(client, "/calls/start", number="+353871239999").get_json()["id"]
    hook("/webhooks/twilio/voice", {"CallSid": "CAparent2", "To": "+353871239999", "CallId": str(cid)})
    hook("/webhooks/twilio/voice/status", {"CallSid": "CAparent2", "DialCallStatus": "no-answer"})
    hook("/webhooks/twilio/voice/status", {"CallSid": "CAc2", "ParentCallSid": "CAparent2", "CallStatus": "ringing"})
    s = SessionLocal()
    assert (s.get(Call, cid).status, s.get(Call, cid).duration_seconds) == ("no-answer", None)   # stays finished
    s.close()

    # the number Twilio is asked to ring must be the approved one
    cid = post(client, "/calls/start", number="+353871238888").get_json()["id"]
    wrong = hook("/webhooks/twilio/voice", {"CallSid": "CAparent3", "To": "+19005550000", "CallId": str(cid)})
    assert "<Dial" not in wrong.get_data(as_text=True)
    assert "<Dial" not in hook("/webhooks/twilio/voice", {"CallSid": "CAparent4", "To": "+1", "CallId": "999999"}).get_data(as_text=True)

    # the browser could not dial at all (no microphone): the row is closed with the reason
    r = post(client, f"/calls/{cid}/end", reason="The browser blocked the microphone.")
    assert r.get_json()["status"] == "failed"
    assert "The browser blocked the microphone." in client.get("/calls").get_data(as_text=True)

    # hung up before anyone answered, and Twilio never reported back
    cid = post(client, "/calls/start", number="+353871237777").get_json()["id"]
    assert post(client, f"/calls/{cid}/end").get_json()["status"] == "canceled"

    # the line dropped (the browser can only guess "cancelled"); Twilio then says the number was busy
    started = post(client, "/calls/start", number="+8801700000000").get_json()
    cid = started["id"]
    hook("/webhooks/twilio/voice", {"CallSid": "CAparent5", "To": "+8801700000000", "CallId": str(cid)})
    post(client, f"/calls/{cid}/end")
    hook("/webhooks/twilio/voice/status", {"CallSid": "CAc5", "ParentCallSid": "CAparent5", "CallStatus": "busy",
                                           "CallDuration": "0", "SipResponseCode": "486"})
    now = client.get(started["status_url"]).get_json()
    assert (now["status"], now["outcome"], now["final"], now["error"]) == ("busy", "Busy", True, None)


def test_do_not_contact_rules_block_calls(client, twilio):
    pid = make_person("dnc@calls.example", "+353851112222", first="Dara")
    s = SessionLocal()
    s.get(Person, pid).do_not_contact = True
    s.commit()
    before = s.query(Call).count()
    r = post(client, "/calls/start", person_id=pid)
    assert r.status_code == 400 and "do-not-contact" in r.get_json()["error"]
    assert post(client, "/calls/start", number="+353 85 111 2222").status_code == 400     # same person, typed

    opted = make_person("optout@calls.example", "+353851113333", first="Una")
    people_svc.set_consent(s, s.get(Person, opted), "phone", "revoked")
    add_suppression(s, "+353851114444", "Asked not to be called")
    add_suppression(s, "+353851115555", "Twilio Lookup: landline line, can't use WhatsApp")
    s.commit()
    assert "opted out" in post(client, "/calls/start", person_id=opted).get_json()["error"]
    assert "do-not-contact list" in post(client, "/calls/start", number="+353851114444").get_json()["error"]
    assert s.query(Call).count() == before                                  # nothing was logged or dialled
    # a landline that merely can't get WhatsApp may still be phoned
    assert post(client, "/calls/start", number="+353851115555").status_code == 200
    s.close()


def test_calls_follow_a_merge_and_survive_deleting_the_person(client, twilio):
    keep = make_person("keep@calls.example", "+353831110001", first="Keep")
    other = make_person("other@calls.example", "+353831110002", first="Other")
    cid = post(client, "/calls/start", person_id=other).get_json()["id"]
    s = SessionLocal()
    people_svc.merge(s, s.get(Person, keep), s.get(Person, other))
    s.commit()
    assert s.get(Call, cid).person_id == keep
    people_svc.delete(s, s.get(Person, keep))
    s.commit()
    s.expire_all()
    call = s.get(Call, cid)
    assert call.person_id is None and call.to_number == "+353831110002"     # the log keeps the call
    s.close()


def test_people_lookup_for_the_dialler(client, twilio):
    pid = make_person("lookup@calls.example", "+353841110009", first="Zebedee")
    make_person("nophone@calls.example", None, first="Zebedeeless")
    found = client.get("/calls/people.json?q=zebedee").get_json()["people"]
    assert [p["id"] for p in found] == [pid] and found[0]["phone"] == "+353841110009"
    assert client.get("/calls/people.json?q=z").get_json()["people"] == []


def test_start_needs_the_csrf_token(client, twilio):
    assert client.post("/calls/start", data={"number": "+353871234567"}).status_code == 400


# ---------------------------------------------------------------------- incoming calls

def test_incoming_call_rings_browsers_and_phones_and_is_logged(client, twilio):
    pid = make_person("caller@calls.example", "+353861234500", first="Cara")
    r = post(client, "/calls/incoming", voice_ring_browser="1", voice_ring_seconds="20",
             voice_forward_numbers="+880 1712 345678\n00353 87 111 2233, +8801712345678")
    assert r.status_code == 302
    page = client.get("/calls").get_data(as_text=True)
    assert "+8801712345678\n+353871112233</textarea>" in page                # normalised, no repeats
    assert "https://track.example.com/webhooks/twilio/voice/incoming" in page and "phone.js" in page

    ringing = {"CallSid": "CAin1", "From": "+353861234500", "To": "+18175550123", "CallStatus": "ringing"}
    assert hook("/webhooks/twilio/voice/incoming", ringing, sign=False).status_code == 403
    xml = hook("/webhooks/twilio/voice/incoming", ringing).get_data(as_text=True)
    hook("/webhooks/twilio/voice/incoming", ringing)                          # Twilio asking twice logs one call
    s = SessionLocal()
    call = s.query(Call).filter_by(external_id="CAin1").one()
    cid = call.id
    assert (call.direction, call.status, call.person_id, call.number) == ("in", "ringing", pid, "+353861234500")
    s.close()
    assert 'timeout="20"' in xml and "callerId" not in xml                    # phones see who is really calling
    assert f'<Client><Identity>admin</Identity><Parameter name="CallId" value="{cid}"/></Client>' in xml
    assert "<Number>+8801712345678</Number><Number>+353871112233</Number>" in xml

    info = client.get(f"/calls/{cid}.json").get_json()
    assert info["direction"] == "in" and info["person"]["name"] == "Cara Kelly" and info["number"] == "+353861234500"
    # declining in one browser leaves the call ringing elsewhere
    assert post(client, info["end_url"]).get_json()["status"] == "ringing"
    assert post(client, info["answered_url"]).get_json()["status"] == "in-progress"
    done = hook("/webhooks/twilio/voice/status", {"CallSid": "CAin1", "CallStatus": "in-progress",
                                                  "DialCallStatus": "completed", "DialCallDuration": "65"})
    assert "<Say>" not in done.get_data(as_text=True)
    hook("/webhooks/twilio/voice/status", {"CallSid": "CAin1", "CallStatus": "completed", "CallDuration": "80"})
    s = SessionLocal()
    call = s.get(Call, cid)
    assert (call.status, call.duration_seconds) == ("completed", 65) and call.answered_at
    s.close()
    log = client.get("/calls").get_data(as_text=True)
    assert "Incoming · +353861234500" in log and "Answered (1:05)" in log
    assert "Call from +353861234500: Answered (1:05)" in client.get(f"/people/{pid}").get_data(as_text=True)


def test_missed_and_forwarded_incoming_calls(client, twilio):
    post(client, "/calls/incoming", voice_ring_browser="1", voice_forward_numbers="+8801712345678")
    # nobody picks up: the caller is told so, and the log says Missed
    hook("/webhooks/twilio/voice/incoming", {"CallSid": "CAin2", "From": "+14155550100", "To": "+18175550123"})
    said = hook("/webhooks/twilio/voice/status", {"CallSid": "CAin2", "DialCallStatus": "no-answer"})
    assert "nobody is available" in said.get_data(as_text=True)
    # the caller hangs up while it rings: only the end of their own leg is reported
    hook("/webhooks/twilio/voice/incoming", {"CallSid": "CAin3", "From": "anonymous", "To": "+18175550123"})
    hook("/webhooks/twilio/voice/status", {"CallSid": "CAin3", "CallStatus": "completed", "CallDuration": "7"})
    # answered on a forwarded phone: no browser ever said so
    hook("/webhooks/twilio/voice/incoming", {"CallSid": "CAin4", "From": "+14155550101", "To": "+18175550123"})
    hook("/webhooks/twilio/voice/status", {"CallSid": "CAin4", "DialCallStatus": "completed", "DialCallDuration": "30"})
    s = SessionLocal()
    by_sid = {c.external_id: c for c in s.query(Call).filter(Call.external_id.in_(("CAin2", "CAin3", "CAin4")))}
    assert [call_svc.outcome_label(by_sid[k]) for k in ("CAin2", "CAin3", "CAin4")] == ["Missed", "Missed", "Answered (0:30)"]
    assert by_sid["CAin3"].from_number == "anonymous" and by_sid["CAin3"].person_id is None
    assert by_sid["CAin4"].answered_at is not None and by_sid["CAin4"].user_id is None
    s.close()


def test_incoming_settings_are_checked_and_can_switch_everything_off(client, twilio):
    r = post(client, "/calls/incoming", voice_ring_browser="1", voice_forward_numbers="+8801712345678, not a number")
    assert "is not a phone number" in client.get("/calls").get_data(as_text=True) and r.status_code == 302
    post(client, "/calls/incoming", voice_forward_numbers="")                  # browser off, no phones
    assert client.get("/calls/token").get_json()["incoming"] is False
    xml = hook("/webhooks/twilio/voice/incoming", {"CallSid": "CAin5", "From": "+14155550102", "To": "+18175550123"})
    assert "<Dial" not in xml.get_data(as_text=True) and "nobody is available" in xml.get_data(as_text=True)
    s = SessionLocal()
    assert call_svc.outcome_label(s.query(Call).filter_by(external_id="CAin5").one()) == "Missed"
    s.close()
    post(client, "/calls/incoming", voice_ring_browser="1", voice_forward_numbers="")
