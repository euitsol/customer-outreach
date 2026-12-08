"""CRM features: people, companies, deals, tasks, inbox, WhatsApp, REST API, users, custom fields."""
import base64
import hashlib
import hmac
import io
import json
import re
from email import message_from_string

import pytest

from app import config, mailer
from app.channels import whatsapp
from app.crm import apikeys, people as people_svc
from app.db import SessionLocal
from app.models import (
    Activity, AuditLog, Campaign, Company, Consent, ContactPoint, Conversation, ConversationMessage, Deal,
    Enrollment, MediaFile, Person, PipelineStage, Task, Template, User, WebhookEvent,
)
from app.services import create_default_steps
from app.web import app


@pytest.fixture(scope="module")
def client():
    app.config["TESTING"] = True
    c = app.test_client()
    r = c.post("/login", data={"username": "admin", "password": "secret"})
    assert r.status_code == 302
    return c


def token(client):
    html = client.get("/people").get_data(as_text=True)
    return re.search(r'name="csrf" content="([^"]+)"', html).group(1)


def post(client, url, **data):
    data["csrf_token"] = token(client)
    return client.post(url, data=data)


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(mailer, "deliver", lambda msg, to, mailbox=None: out.append((to, message_from_string(msg.as_string()))))
    return out


@pytest.fixture
def wa(monkeypatch):
    calls = []
    monkeypatch.setattr(config, "TWILIO_ACCOUNT_SID", "ACtest")
    monkeypatch.setattr(config, "TWILIO_AUTH_TOKEN", "authtoken")
    monkeypatch.setattr(config, "TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886")

    def fake_post(data, client=None):
        calls.append(data)
        return f"SMOUT{len(calls)}"
    monkeypatch.setattr(whatsapp, "_post", fake_post)
    monkeypatch.setattr(whatsapp, "_TEMPLATE_CACHE", dict(TEMPLATES))      # never call Twilio's Content API
    monkeypatch.setattr(whatsapp, "_content", lambda *a, **k: (_ for _ in ()).throw(whatsapp.WhatsAppError("offline")))
    return calls


TEMPLATES = {"HXtest": {"sid": "HXtest", "name": "email_sent", "language": "en", "variables": {"1": "Kevin", "2": "Sandeep"},
                        "body": "Hi {{1}}, this is {{2}} from EUITSols. Please check your email."}}


def person_by_email(s, email):
    return s.query(Person).filter_by(email=email).one()


# ---------------------------------------------------------------------- people

def test_person_lifecycle(client, sent):
    r = post(client, "/people/new", first_name="Grace", last_name="Hopper", email="Grace@Navy.mil",
             phone="087 765 4321", company="US Navy", company_website="https://www.navy.mil", job_title="Admiral",
             lifecycle_stage="sql", tags="vip, navy")
    assert r.status_code == 302
    s = SessionLocal()
    g = person_by_email(s, "grace@navy.mil")                        # emails are normalised
    assert g.phone == "+353877654321" and g.lifecycle_stage == "sql"
    assert g.company.name == "US Navy" and g.company.domain == "navy.mil"
    assert sorted(t.name for t in g.tags) == ["navy", "vip"]
    assert client.get(f"/people/{g.id}").status_code == 200

    # duplicate email -> opens the existing record instead of creating a second one
    r = post(client, "/people/new", email="grace@navy.mil", first_name="Dupe")
    assert r.status_code == 302 and f"/people/{g.id}" in r.headers["Location"]

    # second identity, then make it primary
    post(client, f"/people/{g.id}/points", action="add", kind="email", value="grace@cobol.org")
    s.expire_all()
    cp = s.query(ContactPoint).filter_by(value="grace@cobol.org").one()
    assert cp.person_id == g.id and not cp.is_primary
    post(client, f"/people/{g.id}/points", action="primary", point_id=str(cp.id))
    s.expire_all()
    assert s.get(Person, g.id).email == "grace@cobol.org"

    # someone else can't take that address
    other, _ = people_svc.upsert(s, email="ada2@example.com")
    with pytest.raises(people_svc.IdentityTaken):
        people_svc.add_contact_point(s, other, "email", "GRACE@cobol.org")
    s.rollback()

    # log a call; it lands on the timeline and touches last_activity_at
    post(client, f"/people/{g.id}/log", kind="call", subject="Intro call", body="Wants a demo", duration="15")
    s.expire_all()
    assert s.query(Activity).filter_by(person_id=g.id, kind="call").one().subject == "Intro call"
    assert s.get(Person, g.id).last_activity_at is not None

    # one-to-one email from the person page -> inbox thread
    r = post(client, f"/people/{g.id}/message", channel="email", subject="Demo", body="Hi Grace, here is the demo link.")
    assert r.status_code == 302 and sent[-1][0] == "grace@cobol.org"
    s.expire_all()
    conv = s.query(Conversation).filter_by(person_id=g.id, channel="email").one()
    out = s.query(ConversationMessage).filter_by(conversation_id=conv.id).one()
    assert out.direction == "out" and out.status == "sent" and out.external_id

    # tasks
    post(client, "/tasks/new", title="Send pricing", person_id=str(g.id), due_at="2030-01-01T09:00")
    s.expire_all()
    t = s.query(Task).filter_by(person_id=g.id).one()
    post(client, f"/tasks/{t.id}/status", status="done")
    s.expire_all()
    assert s.get(Task, t.id).status == "done" and s.get(Task, t.id).completed_at
    for url in ["/tasks?view=done", f"/people/{g.id}", "/people?lifecycle=sql", "/people?tag=vip", "/people?has=phone",
                f"/inbox?c={conv.id}", "/settings/audit?entity=person"]:
        assert client.get(url).status_code == 200, url
    s.close()


def test_opt_out_blocks_email_everywhere(client, sent):
    s = SessionLocal()
    camp = Campaign(name="Opt-out camp", status="active")
    s.add(camp)
    s.flush()
    create_default_steps(s, camp)
    p, _ = people_svc.upsert(s, email="optout@example.com", first_name="Olive")
    from app.services import enroll
    e, _ = enroll(s, camp, p)
    s.commit()
    post(client, f"/people/{p.id}/consent", channel="email", status="revoked")
    s.expire_all()
    assert s.get(Enrollment, e.id).unsubscribed is True
    assert s.query(Consent).filter_by(person_id=p.id, channel="email").one().status == "revoked"
    r = post(client, f"/people/{p.id}/message", channel="email", body="Still there?")
    assert r.status_code == 302 and not [x for x in sent if x[0] == "optout@example.com"]
    s.close()


def test_merge_people(client):
    s = SessionLocal()
    camp = Campaign(name="Merge camp", status="draft")
    s.add(camp)
    s.flush()
    create_default_steps(s, camp)
    a, _ = people_svc.upsert(s, email="sam@acme.io", first_name="Sam")
    b, _ = people_svc.upsert(s, email="samuel.k@gmail.com", last_name="Kerr", phone="+353 86 111 2222")
    from app.services import enroll
    enroll(s, camp, a)
    eb, _ = enroll(s, camp, b)
    eb.stage = 2                                        # b got further in the same campaign
    people_svc.add_tags(s, b, "warm")
    s.add(Activity(kind="note", body="met at expo", person_id=b.id))
    s.commit()
    a_id, b_id = a.id, b.id
    assert client.get(f"/people/{a_id}/merge").status_code == 200
    assert client.get(f"/people/{a_id}/merge?other={b_id}").status_code == 200
    r = post(client, f"/people/{a_id}/merge", other=str(b_id))
    assert r.status_code == 302
    s.close()
    s = SessionLocal()
    keep = s.get(Person, a_id)
    assert s.get(Person, b_id) is None
    assert (keep.first_name, keep.last_name, keep.phone) == ("Sam", "Kerr", "+353861112222")
    assert {cp.value for cp in keep.contact_points} >= {"sam@acme.io", "samuel.k@gmail.com"}
    assert [e.stage for e in keep.enrollments] == [2]                   # the further enrollment won
    assert [t.name for t in keep.tags] == ["warm"]
    assert s.query(Activity).filter_by(person_id=keep.id, body="met at expo").count() == 1
    assert s.query(AuditLog).filter_by(action="merge", entity_id=str(keep.id)).count() == 1
    s.close()


# ---------------------------------------------------------------------- companies, deals

def test_companies_and_deals(client):
    r = post(client, "/companies/new", name="Initech", website="initech.com", industry="Software", city="Austin")
    assert r.status_code == 302
    s = SessionLocal()
    co = s.query(Company).filter_by(name="Initech").one()
    assert co.domain == "initech.com" and co.website == "initech.com"
    peter, _ = people_svc.upsert(s, email="peter@initech.com", first_name="Peter")
    s.commit()
    assert s.get(Person, peter.id).company_id is None     # an email domain alone doesn't attach people...
    post(client, f"/companies/{co.id}/people", person_id=str(peter.id), action="attach")   # ...you attach them
    s.expire_all()
    assert s.get(Person, peter.id).company_id == co.id

    r = post(client, "/deals/new", title="Initech - TPS reports", person_id=str(peter.id), amount="12,500", currency="usd")
    assert r.status_code == 302
    s.expire_all()
    deal = s.query(Deal).filter_by(title="Initech - TPS reports").one()
    assert deal.company_id == co.id and float(deal.amount) == 12500 and deal.currency == "USD"
    assert deal.status == "open" and [p.id for p in deal.people] == [peter.id]

    won = s.query(PipelineStage).filter_by(pipeline_id=deal.pipeline_id, kind="won").one()
    r = client.post(f"/deals/{deal.id}/move", data={"stage_id": str(won.id), "csrf_token": token(client)},
                    headers={"X-Requested-With": "fetch"})
    assert r.get_json() == {"ok": True, "status": "won", "stage": "Won"}
    s.expire_all()
    assert s.get(Deal, deal.id).status == "won" and s.get(Deal, deal.id).closed_at is not None
    for url in ["/deals", "/deals?view=list&status=won", f"/deals/{deal.id}", f"/companies/{co.id}", "/companies",
                "/"]:
        assert client.get(url).status_code == 200, url

    # deleting the company keeps its people and deals
    co_id, peter_id, deal_id = co.id, peter.id, deal.id
    post(client, f"/companies/{co_id}/delete")
    s.close()
    s = SessionLocal()
    assert s.get(Company, co_id) is None and s.get(Person, peter_id).company_id is None
    assert s.get(Deal, deal_id).company_id is None
    s.close()


def test_custom_fields_flow_into_records_and_emails(client):
    r = post(client, "/settings/fields", action="create", entity="person", label="Booking engine",
             field_type="select", options="Cloudbeds\nMews\nNone")
    assert r.status_code == 302
    post(client, "/settings/fields", action="create", entity="company", label="Rooms", field_type="number")
    s = SessionLocal()
    p, _ = people_svc.upsert(s, email="hotelier@example.ie", first_name="Hugh", company_name="Seaview Hotel")
    s.commit()
    post(client, f"/people/{p.id}/edit", first_name="Hugh", cf_booking_engine="Mews")
    s.expire_all()
    assert s.get(Person, p.id).attributes == {"booking_engine": "Mews"}
    r = post(client, f"/people/{p.id}/edit", first_name="Hugh", cf_booking_engine="Opera")   # not an option
    s.expire_all()
    assert s.get(Person, p.id).attributes == {"booking_engine": "Mews"}
    post(client, f"/companies/{p.company_id}/edit", name="Seaview Hotel", cf_rooms="42")
    s.expire_all()
    assert s.get(Company, p.company_id).attributes == {"rooms": 42}

    from app import merge
    camp = Campaign(name="Merge fields", status="draft")
    s.add(camp)
    s.flush()
    from app.services import enroll
    e, _ = enroll(s, camp, s.get(Person, p.id), variables={"angle": "direct bookings"})
    ctx = merge.context_for(e)
    assert merge.render("{{first_name}} at {{company}} ({{rooms}} rooms) uses {{booking_engine}}: {{angle}}", ctx) \
        == "Hugh at Seaview Hotel (42 rooms) uses Mews: direct bookings"
    s.rollback()
    s.close()


# ---------------------------------------------------------------------- WhatsApp

def _twilio(client, path, form, sign=True):
    """POST a Twilio-style form, signed like Twilio does (public URL + sorted fields, HMAC-SHA1)."""
    sig = ""
    if sign:
        signed = config.TRACK_BASE_URL + path + "".join(f"{k}{form[k]}" for k in sorted(form))
        sig = base64.b64encode(hmac.new(b"authtoken", signed.encode(), hashlib.sha1).digest()).decode()
    return client.post(path, data=form, headers={"X-Twilio-Signature": sig})


def test_whatsapp_inbound_reply_and_status(client, wa):
    anon = app.test_client()
    inbound = {"MessageSid": "SMIN1", "From": "whatsapp:+353871112233", "To": "whatsapp:+14155238886",
               "ProfileName": "Maeve Byrne", "Body": "Hi, is the offer still on?", "NumMedia": "0"}
    assert _twilio(anon, "/webhooks/twilio/whatsapp", inbound, sign=False).status_code == 403
    assert _twilio(anon, "/webhooks/twilio/whatsapp", inbound).status_code == 200
    _twilio(anon, "/webhooks/twilio/whatsapp", inbound)                    # Twilio retries are no-ops

    s = SessionLocal()
    maeve = s.query(Person).filter_by(phone="+353871112233").one()
    assert (maeve.first_name, maeve.last_name, maeve.source) == ("Maeve", "Byrne", "whatsapp")
    conv = s.query(Conversation).filter_by(person_id=maeve.id, channel="whatsapp").one()
    assert conv.unread_count == 1 and conv.last_inbound_at is not None
    assert s.query(ConversationMessage).filter_by(conversation_id=conv.id).one().body == "Hi, is the offer still on?"

    # reply within the 24h window: free text goes out through Twilio
    r = post(client, f"/inbox/{conv.id}/reply", body="Yes! Until Friday.")
    assert r.status_code == 302 and wa[-1]["Body"] == "Yes! Until Friday." and wa[-1]["To"] == "whatsapp:+353871112233"
    s.expire_all()
    out = s.query(ConversationMessage).filter_by(conversation_id=conv.id, direction="out").one()
    assert out.external_id == "SMOUT1" and out.status == "sent"

    _twilio(anon, "/webhooks/twilio/status", {"MessageSid": "SMOUT1", "MessageStatus": "delivered"})
    _twilio(anon, "/webhooks/twilio/status", {"MessageSid": "SMOUT1", "MessageStatus": "read"})
    s.expire_all()
    out = s.get(ConversationMessage, out.id)
    assert out.status == "read" and out.read_at and out.delivered_at
    assert s.query(WebhookEvent).filter_by(provider="whatsapp").count() == 3

    # outside the 24h window free text is refused; a template (Content SID) is allowed
    conv = s.get(Conversation, conv.id)
    conv.last_inbound_at = conv.last_inbound_at.replace(year=2020)
    s.commit()
    post(client, f"/inbox/{conv.id}/reply", body="Are you there?")
    assert len(wa) == 1
    post(client, f"/inbox/{conv.id}/reply", wa_template="HX123", wa_params="Maeve | Friday")
    assert wa[-1]["ContentSid"] == "HX123" and json.loads(wa[-1]["ContentVariables"]) == {"1": "Maeve", "2": "Friday"}

    # STOP opts the person out of WhatsApp
    _twilio(anon, "/webhooks/twilio/whatsapp", dict(inbound, MessageSid="SMIN2", Body="STOP"))
    s.expire_all()
    assert s.query(Consent).filter_by(person_id=maeve.id, channel="whatsapp").one().status == "revoked"
    s.close()


def test_whatsapp_pictures_and_files_both_ways(client, wa, monkeypatch):
    anon = app.test_client()
    # they send a photo: the thread keeps where Twilio stores it and shows it through the panel
    _twilio(anon, "/webhooks/twilio/whatsapp", {
        "MessageSid": "SMPIC1", "From": "whatsapp:+353872223344", "To": "whatsapp:+14155238886", "ProfileName": "Pia Photo",
        "Body": "our shop front", "NumMedia": "1", "MediaContentType0": "image/jpeg",
        "MediaUrl0": "https://api.twilio.com/2010-04-01/Accounts/ACtest/Messages/SMPIC1/Media/ME1"})
    s = SessionLocal()
    pia = s.query(Person).filter_by(phone="+353872223344").one()
    conv = s.query(Conversation).filter_by(person_id=pia.id, channel="whatsapp").one()
    inbound = s.query(ConversationMessage).filter_by(conversation_id=conv.id).one()
    assert inbound.meta["media"] == [{"url": "https://api.twilio.com/2010-04-01/Accounts/ACtest/Messages/SMPIC1/Media/ME1",
                                      "type": "image/jpeg"}]
    fetched = []
    monkeypatch.setattr(whatsapp, "fetch_media", lambda url, client=None: (fetched.append(url) or b"JPEGDATA", "image/jpeg"))
    thread = client.get(f"/inbox?c={conv.id}").get_data(as_text=True)
    assert f'<img src="/inbox/media/{inbound.id}/0"' in thread and 'name="attachment"' in thread
    shown = client.get(f"/inbox/media/{inbound.id}/0")
    assert shown.data == b"JPEGDATA" and shown.mimetype == "image/jpeg" and fetched[0].endswith("/Media/ME1")
    assert client.get(f"/inbox/media/{inbound.id}/5").status_code == 404
    assert anon.get(f"/inbox/media/{inbound.id}/0").status_code == 302            # panel users only

    def reply(**fields):
        fields["csrf_token"] = token(client)
        return client.post(f"/inbox/{conv.id}/reply", data=fields, content_type="multipart/form-data")

    # we answer with a picture and a caption: Twilio gets a public address it can download from
    reply(body="Here is the mock-up", attachment=(io.BytesIO(b"\x89PNG fake"), "mock up (v2).png"))
    assert wa[-1]["Body"] == "Here is the mock-up" and wa[-1]["To"] == "whatsapp:+353872223344"
    url = wa[-1]["MediaUrl"]
    assert url.startswith("https://track.example.com/t/m/") and url.endswith("/mock%20up%20_v2_.png")
    public = anon.get(url.replace("https://track.example.com", ""))              # no login: Twilio fetches it
    assert public.status_code == 200 and public.data == b"\x89PNG fake" and public.mimetype == "image/png"
    s.expire_all()
    out = s.query(ConversationMessage).filter_by(conversation_id=conv.id, direction="out").one()
    f = s.query(MediaFile).one()
    assert out.meta["media"][0]["name"] == "mock up _v2_.png" and f.conversation_message_id == out.id and f.size == 9
    assert f'/t/m/{f.token}/' in client.get(f"/inbox?c={conv.id}").get_data(as_text=True)

    # a document without a caption
    reply(attachment=(io.BytesIO(b"%PDF-1.4"), "quote.pdf"))
    assert "Body" not in wa[-1] and wa[-1]["MediaUrl"].endswith("/quote.pdf")
    s.expire_all()
    assert s.query(ConversationMessage).filter_by(conversation_id=conv.id, direction="out").count() == 2
    assert "[document] quote.pdf" in client.get(f"/inbox?c={conv.id}").get_data(as_text=True)

    # refused before anything reaches Twilio: a kind WhatsApp can't deliver, a template with a file, a closed window
    sent = len(wa)
    reply(body="run this", attachment=(io.BytesIO(b"MZ"), "tool.exe"))
    reply(wa_template="HXtest", wa_param=["Pia", "Sam"], attachment=(io.BytesIO(b"x"), "a.png"))
    conv = s.get(Conversation, conv.id)
    conv.last_inbound_at = conv.last_inbound_at.replace(year=2020)
    s.commit()
    reply(body="late", attachment=(io.BytesIO(b"x"), "late.png"))
    assert len(wa) == sent and s.query(MediaFile).count() == 2
    assert anon.get("/t/m/nope/x.png").status_code == 404
    s.close()


def test_whatsapp_reply_stops_email_sequence(client, wa):
    s = SessionLocal()
    camp = Campaign(name="WA stop", status="active")
    s.add(camp)
    s.flush()
    create_default_steps(s, camp)
    p, _ = people_svc.upsert(s, email="liam@pub.ie", phone="+353 85 999 0000", first_name="Liam")
    from app.services import enroll
    e, _ = enroll(s, camp, p)
    e.stage = 1
    s.commit()
    _twilio(app.test_client(), "/webhooks/twilio/whatsapp",
            {"MessageSid": "SMLIAM", "From": "whatsapp:+353859990000", "ProfileName": "Liam",
             "Body": "Interested, call me", "NumMedia": "0"})
    s.expire_all()
    assert s.get(Enrollment, e.id).replied is True                       # matched by phone to the same person
    assert s.query(Person).filter_by(phone="+353859990000").count() == 1
    s.close()


# ---------------------------------------------------------------------- REST API

def test_rest_api(client, sent):
    s = SessionLocal()
    raw_rw, _ = apikeys.create(s, "rw", ["read", "write"])
    raw_ro, _ = apikeys.create(s, "ro", ["read"])
    s.commit()
    api = app.test_client()
    h = {"Authorization": f"Bearer {raw_rw}"}

    assert api.get("/api/v1/people").status_code == 401
    assert api.get("/api/v1/people", headers={"Authorization": "Bearer oc_nope_nope"}).status_code == 401
    assert api.get("/api/v1/me", headers=h).get_json()["scopes"] == ["read", "write"]

    r = api.post("/api/v1/people", headers=h, json={"first_name": "Api", "email": "api@zap.io", "company": "Zap",
                                                     "tags": ["inbound"]})
    assert r.status_code == 201
    pid = r.get_json()["id"]
    assert api.post("/api/v1/people", headers=h, json={"email": "API@zap.io"}).status_code == 400   # duplicate
    assert api.post("/api/v1/people", headers={"Authorization": f"Bearer {raw_ro}"},
                    json={"email": "x@zap.io"}).status_code == 403                                # read-only key
    r = api.patch(f"/api/v1/people/{pid}", headers=h, json={"lifecycle_stage": "customer", "add_tags": ["won"]})
    assert r.status_code == 200 and r.get_json()["person"]["lifecycle_stage"] == "customer"
    assert sorted(r.get_json()["person"]["tags"]) == ["inbound", "won"]
    assert api.get("/api/v1/people/999999", headers=h).status_code == 404
    assert api.get("/api/v1/people?q=zap", headers=h).get_json()["total"] == 1

    r = api.post("/api/v1/deals", headers=h, json={"title": "Zap renewal", "person_id": pid, "amount": 900,
                                                    "stage": "Proposal sent"})
    assert r.status_code == 201 and r.get_json()["stage"] == "Proposal sent" and r.get_json()["company"]["name"] == "Zap"
    did = r.get_json()["id"]
    assert api.patch(f"/api/v1/deals/{did}", headers=h, json={"stage": "Lost", "lost_reason": "budget"}) \
        .get_json()["deal"]["status"] == "lost"
    assert api.post("/api/v1/activities", headers=h, json={"person_id": pid, "body": "Synced from Zapier"}).status_code == 201
    r = api.post("/api/v1/tasks", headers=h, json={"title": "Renewal call", "person_id": pid, "due_at": "2030-02-01"})
    assert r.status_code == 201
    assert api.patch(f"/api/v1/tasks/{r.get_json()['id']}", headers=h, json={"status": "done"}).get_json()["status"] == "done"

    camp_id = api.get("/api/v1/campaigns", headers=h).get_json()["campaigns"][0]["id"]
    r = api.post(f"/api/v1/campaigns/{camp_id}/enrollments", headers=h, json={"person_ids": [pid],
                                                                               "emails": ["nobody@nowhere.io"]})
    assert r.get_json()["results"][0]["status"] == "enrolled" and r.get_json()["unknown_emails"] == ["nobody@nowhere.io"]

    # sending needs the send scope
    assert api.post(f"/api/v1/people/{pid}/messages", headers=h, json={"channel": "email", "body": "hi"}).status_code == 403
    raw_send, _ = apikeys.create(s, "sender", ["read", "send"])
    s.commit()
    r = api.post(f"/api/v1/people/{pid}/messages", headers={"Authorization": f"Bearer {raw_send}"},
                 json={"channel": "email", "subject": "Hello", "body": "Thanks for signing up"})
    assert r.status_code == 201 and sent[-1][0] == "api@zap.io"
    assert api.get("/api/v1/search?q=zap", headers=h).get_json()["deals"][0]["title"] == "Zap renewal"
    assert api.get("/api/v1/overview", headers=h).status_code == 200
    s.expire_all()
    assert s.query(AuditLog).filter(AuditLog.actor_label == "api: rw").count() >= 5
    s.close()


# ---------------------------------------------------------------------- users

def test_users_and_login(client):
    r = post(client, "/settings/users", action="create", email="owner@example.com", name="Owner",
             password="correct horse battery", role="member")
    assert r.status_code == 302
    s = SessionLocal()
    u = s.query(User).filter_by(email="owner@example.com").one()
    assert u.role == "owner"                                       # the first user always becomes owner
    s.close()
    fresh = app.test_client()
    assert fresh.post("/login", data={"username": "owner@example.com", "password": "wrong-password"}).status_code == 200
    r = fresh.post("/login", data={"username": "OWNER@example.com", "password": "correct horse battery"})
    assert r.status_code == 302
    html = fresh.get("/").get_data(as_text=True)
    assert "Owner" in html
    # records created by this user are owned by them
    t = re.search(r'name="csrf" content="([^"]+)"', html).group(1)
    fresh.post("/people/new", data={"csrf_token": t, "email": "mine@example.com", "first_name": "Mine"})
    s = SessionLocal()
    assert s.query(Person).filter_by(email="mine@example.com").one().owner_id == u.id
    assert s.query(AuditLog).filter_by(actor_label="Owner", entity_type="person", action="create").count() == 1
    s.close()


def test_crm_only_import(client):
    import io
    csv_data = ("Email,First name,Company,Website,Job title,Tags,Rooms\n"
                "anna@castlehotel.ie,Anna,Castle Hotel,castlehotel.ie,GM,hotel,40\n"
                "ANNA@castlehotel.ie,Dup,,,,,\n"
                "grace@cobol.org,Grace H,,,,navy,\n")                 # already a person from an earlier test
    up = client.post("/import", data={"csrf_token": token(client), "campaign_id": "crm",
                                      "file": (io.BytesIO(csv_data.encode()), "people.csv")},
                     content_type="multipart/form-data")
    assert up.status_code == 302 and "campaign_id=crm" in up.headers["Location"]
    page = client.get(up.headers["Location"]).get_data(as_text=True)
    assert "stage1_body" not in page                                      # no campaign stage targets
    tok = re.search(r"/import/([0-9a-f]{24})", up.headers["Location"]).group(1)
    sels = re.findall(r'<select name="(map_\d+)">(.*?)</select>', page, re.S)
    data = {"csrf_token": token(client), "campaign_id": "crm", "mode": "upsert", "extra_custom": "1", "confirm": "1"}
    for name, body in sels:
        data[name] = re.search(r'<option value="([^"]+)" selected', body).group(1)
    s = SessionLocal()
    before = s.query(Enrollment).count()
    r = client.post(f"/import/{tok}", data=data)
    assert r.status_code == 302 and "/people" in r.headers["Location"]
    s.expire_all()
    anna = s.query(Person).filter_by(email="anna@castlehotel.ie").one()
    assert anna.first_name == "Anna" and anna.job_title == "GM" and anna.company.domain == "castlehotel.ie"
    assert anna.attributes == {"rooms": "40"} and [t.name for t in anna.tags] == ["hotel"]
    grace = s.query(ContactPoint).filter_by(value="grace@cobol.org").one().person
    assert grace.first_name == "Grace H" and "navy" in [t.name for t in grace.tags]   # updated in place
    assert s.query(Person).join(ContactPoint).filter(ContactPoint.value == "grace@cobol.org").count() == 1
    assert s.query(Enrollment).count() == before                          # nobody enrolled
    s.close()


def test_api_campaign_import(client):
    from app.models import Message
    s = SessionLocal()
    raw_rw, _ = apikeys.create(s, "importer", ["read", "write"])
    raw_ro, _ = apikeys.create(s, "viewer", ["read"])
    s.commit()
    api = app.test_client()
    h = {"Authorization": f"Bearer {raw_rw}"}
    csv_text = (
        "Leads sheet,,,,,,\n"
        "No,Send?,Email 1 date,First name,Company,Website (sheet),Email,Subject line,Email 1,Follow-up 1 date,Follow-up 1,Location\n"
        '1,Send,Mon 2 Nov,Dave,Tri-Village,https://trivillage.test,dave@trivillage.test,Your form,"Hi Dave,\n\nFirst",Mon 9 Nov,"Hi Dave, again",Columbus\n'
        "2,Verify first,Tue 3 Nov,Kay,Shehan Legal,https://shehan.test,kay@shehan.test,Your site,Hi Kay,Tue 10 Nov,Hi Kay again,NYC\n"
    )
    url = "/api/v1/campaigns/import"
    assert api.post(url, json={"name": "X", "csv": csv_text}).status_code == 401
    assert api.post(url, headers={"Authorization": f"Bearer {raw_ro}"}, json={"name": "X", "csv": csv_text}).status_code == 403
    assert api.post(url, headers=h, json={"csv": csv_text}).status_code == 400
    assert api.post(url, headers=h, json={"name": "X", "csv": csv_text, "mapping": {"Nope": "email"}}).status_code == 400

    name = "API import campaign"
    mapping = {"Website (sheet)": "company_website"}
    dry = api.post(url, headers=h, json={"name": name, "csv": csv_text, "mapping": mapping, "dry_run": True})
    assert dry.status_code == 201 and dry.get_json()["stats"]["creates"] == 2 and dry.get_json()["error_count"] == 0
    s.expire_all()
    assert s.query(Campaign).filter(Campaign.name == name).count() == 0         # dry run writes nothing

    r = api.post(url, headers=h, json={"name": name, "csv": csv_text, "mapping": mapping})
    out = r.get_json()
    assert r.status_code == 201 and out["created"] == 2 and out["campaign_status"] == "draft", out
    s.expire_all()
    camp = s.get(Campaign, out["campaign_id"])
    assert camp.status == "draft" and not camp.is_active
    dave = s.query(Enrollment).filter(Enrollment.campaign_id == camp.id, Enrollment.email == "dave@trivillage.test").one()
    kay = s.query(Enrollment).filter(Enrollment.campaign_id == camp.id, Enrollment.email == "kay@shehan.test").one()
    assert dave.person.company.website == "https://trivillage.test" and not dave.needs_verification
    assert kay.needs_verification
    msgs = {m.step.position: m for m in s.query(Message).filter(Message.enrollment_id == dave.id)}
    assert msgs[1].subject == "Your form" and msgs[1].body.startswith("Hi Dave,") and msgs[1].due_at.day in (1, 2)
    assert msgs[2].body == "Hi Dave, again" and msgs[2].due_at.month == 11
    assert s.query(AuditLog).filter(AuditLog.actor_label == "api: importer", AuditLog.action == "import").count() == 1

    again = api.post(url, headers=h, json={"name": name, "csv": csv_text, "mapping": mapping}).get_json()
    assert again["created"] == 0 and again["updated"] == 2 and again["new_campaign"] is False   # re-run is safe
    s.expire_all()
    assert s.query(Enrollment).filter(Enrollment.campaign_id == camp.id).count() == 2


def test_whatsapp_template_shows_real_text_and_one_field_per_value(client, wa):
    s = SessionLocal()
    p, _ = people_svc.upsert(s, email="jim@4e.example", phone="+15403085726", first_name="Jim")
    s.add(Template(name="email_sent", channel="whatsapp", body="{{first_name|there}} | {{sender_name}}",
                   meta={"wa_template": "HXtest", "language": "en"}))
    s.commit()
    pid = p.id

    info = client.get(f"/inbox/wa-template/HXtest.json?person_id={pid}").get_json()
    assert [f["n"] for f in info["fields"]] == [1, 2]
    assert info["fields"][0]["default"] == "Jim" and info["fields"][0]["example"] == "Kevin"
    assert info["fields"][0]["after"].startswith(", this is [2]") and info["fields"][1]["before"].endswith("[1], this is ")
    assert client.get("/inbox/wa-template/nope.json").status_code == 400
    assert client.get("/inbox/wa-template/HXmissing.json").status_code == 502

    # an empty value is refused and nothing is sent
    post(client, f"/people/{pid}/message", channel="whatsapp", wa_template="HXtest", wa_param=["Jim", ""])
    assert wa == []
    # one field per value: the thread stores the text the person received, with the template underneath
    r = post(client, f"/people/{pid}/message", channel="whatsapp", wa_template="HXtest", wa_param=["Jim", "Sandeep"])
    assert r.status_code == 302 and json.loads(wa[-1]["ContentVariables"]) == {"1": "Jim", "2": "Sandeep"}
    s.expire_all()
    m = s.query(ConversationMessage).filter_by(recipient="+15403085726").one()
    assert m.body == "Hi Jim, this is Sandeep from EUITSols. Please check your email."
    assert m.meta["template"] == "HXtest" and m.meta["template_name"] == "email_sent"
    html = client.get(f"/inbox?c={m.conversation_id}&status=all").get_data(as_text=True)
    assert "Hi Jim, this is Sandeep from EUITSols." in html and "HXtest" in html and "tpl-ref" in html

    # a message stored the old way ("[template HX..] a | b") is shown as the real text too
    old = ConversationMessage(conversation_id=m.conversation_id, direction="out", channel="whatsapp",
                              body="[template HXtest] Liam | Al", status="sent", meta={"template": "HXtest"})
    s.add(old)
    s.commit()
    html = client.get(f"/inbox?c={m.conversation_id}&status=all").get_data(as_text=True)
    assert "Hi Liam, this is Al from EUITSols." in html
    s.close()
