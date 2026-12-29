"""Phone calls on which Claude talks: who may be called, the turns between Twilio and the MCP tools, the ending."""
import base64
import hashlib
import hmac
import itertools
import json
from datetime import datetime

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from app import config, mcp_server, settings as app_settings
from app.channels import voice
from app.crm import apikeys, call_agent, claude_calls, people as people_svc
from app.crm.calls import CallBlocked
from app.db import SessionLocal
from app.models import AgentCall, Call, CallScript, Company, Setting, SiteCheck
from app.web import app

OWN = "+353870000001"
MONDAY_NOON = datetime(2026, 11, 2, 12, 0)


_SIDS = itertools.count(1)          # the calls stay in the database, and their ids are unique


@pytest.fixture
def twilio(monkeypatch):
    """Twilio's REST API: remembers what it was asked; `ended` answers like Twilio does after a hang-up."""
    for name, value in (("TWILIO_ACCOUNT_SID", "ACtest"), ("TWILIO_AUTH_TOKEN", "authtoken"), ("TWILIO_VOICE_FROM", "+18175550123"),
                        ("TWILIO_API_KEY_SID", "SKtest"), ("TWILIO_API_KEY_SECRET", "s"), ("TWILIO_TWIML_APP_SID", "APtest")):
        monkeypatch.setattr(config, name, value)

    class Fake:
        placed, said, ended = [], [], False

        def api(self, path, data):
            if not path:
                self.placed.append(data)
                return {"sid": f"CAai{next(_SIDS)}"}
            if self.ended:
                raise voice.VoiceError("Twilio: Call is not in-progress.", code=21220)
            self.said.append(data.get("Twiml") or {"completed": "hung up"}[data["Status"]])
            return {}
    fake = Fake()
    fake.placed, fake.said = [], []
    monkeypatch.setattr(voice, "_calls_api", fake.api)
    return fake


@pytest.fixture
def db():
    s = SessionLocal()
    app_settings.save_many(s, {"voice_forward_numbers": OWN})
    s.commit()
    yield s
    s.rollback()
    s.query(AgentCall).delete()
    s.query(CallScript).delete()
    s.query(Setting).filter_by(key="voice_forward_numbers").delete()
    s.commit()
    s.close()


@pytest.fixture
def script(db):
    row = call_agent.save_script(db, {"name": "Review", "caller_company": "EUITSols", "goal": "Offer the report",
                                      "opening": "Got a minute?", "max_minutes": 4})
    db.commit()
    return row


@pytest.fixture
def mcp(monkeypatch, db):
    keys = {scopes: apikeys.create(db, "claude calls", scopes.split(","))[0] for scopes in ("read,write,send", "read,write")}
    db.commit()

    def call(tool, scopes="read,write,send", **args):
        monkeypatch.setenv("OUTREACH_API_KEY", keys[scopes])

        async def go():
            return json.loads((await mcp_server.server.call_tool(tool, args)).content[0].text)
        return anyio.run(go)
    return call


def hook(path, sign=True, **form):
    signed = config.TRACK_BASE_URL + path + "".join(f"{k}{form[k]}" for k in sorted(form))
    sig = base64.b64encode(hmac.new(b"authtoken", signed.encode(), hashlib.sha1).digest()).decode() if sign else ""
    return app.test_client().post(path, data=form, headers={"X-Twilio-Signature": sig})


def ai(i, step="", **form):
    return hook(f"{voice.AI_PATH}/{i}{step}", **form).get_data(as_text=True)


def person(s, email, phone, consent=None):
    p, _ = people_svc.upsert(s, email=email, phone=phone, first_name="Orla")
    if consent:
        people_svc.set_consent(s, p, "phone", consent)
    s.commit()
    return p


# ---------------------------------------------------------------------- who may be called

def test_only_people_who_agreed_and_only_in_working_hours(db, script, twilio):
    stranger = person(db, "stranger@ai.example", "+35312345601")
    with pytest.raises(CallBlocked, match="agreed"):
        claude_calls.start(db, script, person=stranger, now=MONDAY_NOON)
    db.rollback()
    friend = person(db, "friend@ai.example", "+35312345602", "granted")
    for closed in (datetime(2026, 11, 2, 7, 30), datetime(2026, 11, 2, 18, 5), datetime(2026, 11, 1, 12, 0)):
        with pytest.raises(CallBlocked, match="Monday to Friday"):
            claude_calls.start(db, script, person=friend, now=closed)
        db.rollback()
    assert claude_calls.start(db, script, person=friend, now=MONDAY_NOON).turn == "dialling"
    friend.do_not_contact = True
    db.commit()
    with pytest.raises(CallBlocked, match="do-not-contact"):
        claude_calls.start(db, script, person=friend, now=MONDAY_NOON)
    db.rollback()
    with pytest.raises(CallBlocked, match="your own phones"):
        claude_calls.start(db, script, own_phone="+353871112223")
    assert len(twilio.placed) == 1


def test_hours_are_those_of_every_time_zone_the_number_can_be_in():
    times = claude_calls.local_times("+18175550123", datetime(2026, 11, 2, 15, 30))        # Texas: 9:30
    assert [t.hour for t in times] == [9]
    assert claude_calls.local_times("+35312345678", MONDAY_NOON)[0].hour == 12


def test_one_call_at_a_time_and_a_daily_limit(db, script, twilio, monkeypatch):
    first = claude_calls.start(db, script, own_phone=OWN)
    db.commit()
    with pytest.raises(CallBlocked, match="still going on"):
        claude_calls.start(db, script, own_phone=OWN)
    db.rollback()
    first.turn = "over"
    db.commit()
    monkeypatch.setattr(config, "CLAUDE_CALLS_PER_DAY", 1)
    with pytest.raises(CallBlocked, match="limit of 1"):
        claude_calls.start(db, script, own_phone=OWN)
    db.rollback()
    claude_calls.save_hours(db, [0, 1], "09:00", "18:00", per_day="5")                     # set on the AI agent page
    db.commit()
    try:
        assert claude_calls.per_day(db) == 5 and claude_calls.hours(db)["per_day"] == 5
        claude_calls.start(db, script, own_phone=OWN)
        with pytest.raises(ValueError, match="between 1 and 1000"):
            claude_calls.save_hours(db, [0], "09:00", "18:00", per_day="0")
    finally:
        db.rollback()
        app_settings.save_many(db, {"ai_calls_per_day": None, "ai_call_days": "0,1,2,3,4"})
        db.commit()


def test_a_refused_call_leaves_no_trace(db, script, mcp, twilio, monkeypatch):
    def refuse(path, data):
        raise voice.VoiceError("Twilio: Geo permissions", code=21215)
    monkeypatch.setattr(voice, "_calls_api", refuse)
    before = db.query(Call).count()
    with pytest.raises(ToolError, match="could not be placed. Twilio: Geo permissions"):
        mcp("start_ai_call", script_id=script.id, own_phone=OWN)
    db.rollback()
    assert db.query(Call).count() == before and db.query(AgentCall).count() == 0


# ---------------------------------------------------------------------- a conversation

def test_conversation_from_ringing_to_goodbye(db, script, mcp, twilio):
    with pytest.raises(ToolError, match="'send' permission"):
        mcp("start_ai_call", scopes="read,write", script_id=script.id, own_phone=OWN)
    started = mcp("start_ai_call", script_id=script.id, own_phone=OWN)
    i = started["ai_call_id"]
    assert started["already_said"] == "Hello, this is an AI assistant calling for EUITSols. Got a minute?"
    assert "end_ai_call" in started["brief"] and "end_call." not in started["brief"].replace("end_ai_call", "")
    placed = twilio.placed[0]
    assert placed["To"] == OWN and placed["TimeLimit"] == "240" and placed["AsyncAmd"] == "true"
    assert mcp("ai_call_turn", ai_call_id=i, wait_seconds=0)["state"] == "ringing"
    with pytest.raises(ToolError, match="picked up"):
        mcp("ai_call_turn", ai_call_id=i, say="Hi")

    path = f"{voice.AI_PATH}/{i}"
    assert hook(path, sign=False, CallSid="x").status_code == 403
    xml = ai(i, CallSid="x")
    assert "an AI assistant calling for EUITSols" in xml and f'action="https://track.example.com{path}/heard"' in xml
    assert mcp("ai_call_turn", ai_call_id=i, wait_seconds=0)["state"] == "their_turn"
    with pytest.raises(ToolError, match="their turn"):
        mcp("ai_call_turn", ai_call_id=i, say="Hi")

    waiting = ai(i, "/heard", CallSid="x", SpeechResult="Yes, go on")
    assert "One moment, please." in waiting and "<Hangup/>" in waiting
    heard = mcp("ai_call_turn", ai_call_id=i, wait_seconds=0)
    assert heard["state"] == "your_turn" and heard["they_said"] == "Yes, go on"
    assert mcp("ai_call_turn", ai_call_id=i, say="Free & <quick>?", wait_seconds=0)["state"] == "their_turn"
    assert "Free &amp; &lt;quick&gt;?" in twilio.said[-1] and "<Gather" in twilio.said[-1]

    end = mcp("end_ai_call", ai_call_id=i, goodbye="Thanks, bye.", outcome="interested", summary="Wants it.")
    assert "Thanks, bye." in twilio.said[-1] and "<Gather" not in twilio.said[-1]
    assert [t["who"] for t in end["transcript"]] == ["agent", "person", "agent", "agent"]
    db.expire_all()
    row = db.get(AgentCall, i)
    assert (row.turn, row.status, row.outcome, row.call.note) == ("over", "completed", "interested", "Wants it.")


def test_claude_gets_the_email_of_the_person_or_the_customer_played(db, script, mcp, twilio):
    c = Company(name="Played", domain="played.example", attributes={})
    db.add(c)
    db.flush()
    people_svc.upsert(db, email="owner@played.example", first_name="Ina")[0].company_id = c.id
    db.commit()
    first = mcp("start_ai_call", script_id=script.id, own_phone=OWN, company_id=c.id)
    assert first["state"] == "checking_website" and twilio.placed == []            # no report yet: made first
    assert db.query(SiteCheck).filter_by(company_id=c.id, status="queued").count() == 5
    started = mcp("start_ai_call", script_id=script.id, own_phone=OWN, company_id=c.id, without_report=True)
    assert "I have owner@played.example here" in started["brief"] and "played.example" in started["brief"]
    db.query(AgentCall).update({"turn": "over"})
    db.commit()
    friend = person(db, "mine@ai.example", "+35312345609", "granted")
    row = claude_calls.start(db, script, person=friend, now=MONDAY_NOON)
    assert "I have mine@ai.example here" in row.brief
    with pytest.raises(ValueError, match="own company"):
        claude_calls.start(db, script, person=friend, company=c, now=MONDAY_NOON)


def ring(db, script, *said):
    row = claude_calls.start(db, script, own_phone=OWN)
    db.commit()
    ai(row.id, CallSid="x")
    for text in said:
        ai(row.id, "/heard", CallSid="x", SpeechResult=text)
    db.refresh(row)
    return row


def test_they_hang_up_first(db, script, mcp, twilio):
    row = ring(db, script, "Hello?")
    twilio.ended = True
    got = mcp("ai_call_turn", ai_call_id=row.id, say="It is about your website.")
    assert got["state"] == "over" and got["how"] == "They hung up"
    mcp("end_ai_call", ai_call_id=row.id, outcome="other", summary="Hung up at once.")
    db.expire_all()
    assert row.outcome == "other" and row.summary == "Hung up at once."


def test_no_answer(db, script, twilio):
    row = claude_calls.start(db, script, own_phone=OWN)
    db.commit()
    hook(voice.STATUS_PATH, CallSid=row.call.external_id, CallStatus="no-answer")
    db.expire_all()
    assert (row.turn, row.outcome, row.transcript) == ("over", "no_answer", [])


def test_answering_machine_is_hung_up_but_a_talking_person_is_not(db, script, twilio):
    machine = ring(db, script)
    ai(machine.id, "/machine", CallSid="x", AnsweredBy="machine_start")
    db.expire_all()
    assert machine.outcome == "voicemail" and "<Hangup/>" in twilio.said[-1] and "<Say" not in twilio.said[-1]
    human = ring(db, script, "Acme Bakery, Mary speaking")
    ai(human.id, "/machine", CallSid="x", AnsweredBy="machine_start")
    db.expire_all()
    assert human.turn == "agent"


def test_ending_while_it_still_rings_stops_the_ringing(db, script, mcp, twilio):
    row = claude_calls.start(db, script, own_phone=OWN)
    db.commit()
    mcp("end_ai_call", ai_call_id=row.id, outcome="other", summary="Changed my mind.", goodbye="Bye")
    db.expire_all()
    assert twilio.said == ["hung up"] and row.turn == "over" and row.transcript == []


def test_three_silences_end_the_call(db, script, twilio):
    row = ring(db, script)
    for _ in range(2):
        assert "<Pause" in ai(row.id, "/heard", CallSid="x")
    assert "hear you" in ai(row.id, "/heard", CallSid="x")
    db.expire_all()
    assert row.turn == "over"


def test_do_not_call_blocks_the_person(db, script, mcp, twilio):
    p = person(db, "angry@ai.example", OWN, "granted")
    row = ring(db, script, "Stop calling me")
    assert row.call.person_id == p.id
    mcp("end_ai_call", ai_call_id=row.id, goodbye="Sorry. Goodbye.", outcome="do_not_call", summary="Asked to stop.")
    db.expire_all()
    assert people_svc.consent_status(db, p, "phone") == "revoked"
    with pytest.raises(ToolError, match="opted out"):
        mcp("start_ai_call", script_id=script.id, own_phone=OWN)


def test_scripts_over_mcp(db, mcp, twilio):
    new = mcp("save_call_script", name="Hosting", caller_company="EUITSols", goal="Offer hosting", opening="Hello")
    assert mcp("save_call_script", script_id=new["id"], goal="Offer a move")["opening"] == "Hello"
    listed = mcp("list_call_scripts", scopes="read,write")
    assert [(s["name"], s["goal"]) for s in listed["scripts"]] == [("Hosting", "Offer a move")] and listed["own_phones"] == [OWN]
    with pytest.raises(ToolError, match="Give the script"):
        mcp("save_call_script", name="Empty")


def test_page_shows_the_phone_call(db, script, twilio):
    row = ring(db, script, "Who is this?")
    app.config["TESTING"] = True
    c = app.test_client()
    c.post("/login", data={"username": "admin", "password": "secret"})
    page = c.get(f"/calls/agent/tests/{row.id}").get_data(as_text=True)
    assert "Phone call by Claude" in page and "Who is this?" in page and OWN in page
    assert "Phone call by Claude" in c.get("/calls/agent").get_data(as_text=True)
