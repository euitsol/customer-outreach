"""Phone calls by the AI agent: starting and stopping, Twilio's webhooks and sound stream, what happens afterwards."""
import asyncio
import base64
import json
import math
from array import array

import pytest
from starlette.testclient import TestClient

from app import caller, config
from app.channels import voice
from app.crm import agent_phone, call_agent, people as people_svc
from app.crm.calls import CallBlocked
from app.models import AgentCall, Company, Task
from app.voice_agent import phone
from app.web import app
from tests.test_call_agent import FakeModel
from tests.test_claude_calls import MONDAY_NOON, OWN, db, hook, person, script, twilio  # noqa: F401


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "test-key")


def ticket_of(xml):
    return xml.split('name="ticket" value="')[1].split('"')[0]


def answer(row):
    return hook(f"{voice.AGENT_PATH}/{row.id}", CallSid=row.call.external_id).get_data(as_text=True)


# ---------------------------------------------------------------------- sound

def test_phone_sound_both_ways():
    tone = array("h", (int(12000 * math.sin(2 * math.pi * 1000 * i / 24000)) for i in range(24000))).tobytes()
    shrink = phone.ToPhone()
    out = b"".join(shrink(tone[i:i + 1922]) for i in range(0, len(tone), 1922))         # pieces join without a gap
    assert len(out) == 8000
    peak = max(map(abs, phone.from_ulaw(out)[100:]))
    assert 11000 < peak < 12700
    hiss = array("h", (int(12000 * math.sin(2 * math.pi * 7000 * i / 24000)) for i in range(24000))).tobytes()
    assert max(map(abs, phone.from_ulaw(phone.ToPhone()(hiss))[100:])) < 200              # nothing folds back
    assert max(map(abs, phone.from_ulaw(b"\xff" * 10))) == 0


# ---------------------------------------------------------------------- placing and stopping

def test_same_rules_as_every_ai_call(db, script, twilio, monkeypatch):  # noqa: F811
    cold = person(db, "cold@agent.example", "+35312345701")
    with pytest.raises(CallBlocked, match="agreed"):
        agent_phone.start(db, script, person=cold, now=MONDAY_NOON)
    db.rollback()
    row = agent_phone.start(db, script, own_phone=OWN)
    db.commit()
    assert "MachineDetection" not in twilio.placed[0] and f"{voice.AGENT_PATH}/{row.id}" in twilio.placed[0]["Url"]
    assert not row.by_claude and "outcome voicemail" in row.brief and "you will email it" in row.brief
    with pytest.raises(CallBlocked, match="still going on"):
        agent_phone.start(db, script, own_phone=OWN)
    db.rollback()
    agent_phone.hang_up(db, row)
    assert twilio.said == ["hung up"]
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        agent_phone.start(db, script, own_phone=OWN)


def test_answer_connects_the_sound_with_a_fresh_ticket(db, script, twilio, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "CALL_AGENT_WS_URL", "")
    row = agent_phone.start(db, script, own_phone=OWN)
    db.commit()
    assert hook(f"{voice.AGENT_PATH}/{row.id}", sign=False, CallSid="x").status_code == 403
    xml = answer(row)
    assert '<Connect><Stream url="wss://track.example.com/agent-audio">' in xml and f"/{row.id}/after</Redirect>" in xml
    db.expire_all()
    assert call_agent.join(db, row.id, ticket_of(xml)).status == "live"
    db.commit()
    assert "<Stream" not in answer(row)                                   # a call connects once


def test_no_answer_and_lost_sound(db, script, twilio):  # noqa: F811
    row = agent_phone.start(db, script, own_phone=OWN)
    db.commit()
    hook(voice.STATUS_PATH, CallSid=row.call.external_id, CallStatus="no-answer")
    db.expire_all()
    assert (row.turn, row.status, row.outcome) == ("over", "completed", "no_answer")

    row = agent_phone.start(db, script, own_phone=OWN)
    db.commit()
    hook(voice.STATUS_PATH, CallSid=row.call.external_id, CallStatus="in-progress")
    answer(row)
    after = hook(f"{voice.AGENT_PATH}/{row.id}/after", CallSid="x").get_data(as_text=True)      # Twilio never reached us
    assert "technical problem" in after and "<Hangup/>" in after
    db.expire_all()
    assert row.status == "failed" and "/agent-audio" in row.error


# ---------------------------------------------------------------------- a whole call through the audio service

def call_through(row, events, monkeypatch):
    """Play Twilio's side of the stream: returns what it was sent."""
    model = FakeModel(events)
    monkeypatch.setattr(caller, "GeminiSession", lambda *a: model)
    ticket, got = ticket_of(answer(row)), []
    with TestClient(caller.app).websocket_connect(caller.PATH) as ws:
        ws.send_json({"event": "connected", "protocol": "Call"})
        ws.send_json({"event": "start", "streamSid": "MZ1",
                      "start": {"streamSid": "MZ1", "customParameters": {"id": str(row.id), "ticket": ticket}}})
        ws.send_json({"event": "media", "streamSid": "MZ1", "media": {"payload": base64.b64encode(b"\xff" * 160).decode()}})
        while True:
            message = json.loads(ws.receive()["text"])
            got.append(message)
            if message["event"] == "mark":
                ws.send_json({"event": "mark", "streamSid": "MZ1", "mark": message["mark"]})
                break
    return model, got


PROMISES = [("said", "Hello"), ("audio", bytes(4800)), ("turn_end",), ("interrupted",), ("heard", "Yes"), 0.1,
            ("tool", "1", "send_report", {"email": "owner@agent.example"}), ("tool", "2", "book_callback", {"when": "Tuesday"}),
            ("tool", "3", "end_call", {"outcome": "interested", "summary": "Wants it."}), ("turn_end",)]


def test_nothing_waits_for_the_email_text(db, script, twilio, monkeypatch):  # noqa: F811
    done = []
    monkeypatch.setattr(caller.call_email, "improve", lambda in_session, call_id: done.append(call_id))
    row = agent_phone.start(db, script, own_phone=OWN)
    db.commit()
    call_through(row, PROMISES, monkeypatch)
    assert done == [row.id]


def test_call_to_a_person_leaves_tasks(db, script, twilio, monkeypatch):  # noqa: F811
    p = person(db, "owner@agent.example", "+35312345702", "granted")
    row = agent_phone.start(db, script, person=p, now=MONDAY_NOON)
    db.commit()
    before = db.query(Task).count()
    model, got = call_through(row, PROMISES, monkeypatch)
    assert [m["event"] for m in got] == ["media", "clear", "mark"] and all(m["streamSid"] == "MZ1" for m in got)
    assert model.sound == [bytes(320)]                                    # 20 ms of phone sound, as 16-bit samples
    db.expire_all()
    assert (row.status, row.turn, row.outcome, row.call.note) == ("completed", "over", "interested", "Wants it.")
    tasks = db.query(Task).filter(Task.person_id == p.id).order_by(Task.id).all()
    assert db.query(Task).count() == before + 2 and "website report" in tasks[0].title and "Tuesday" in tasks[1].title
    assert "owner@agent.example" in tasks[0].notes and "Would" not in " ".join(a["text"] for a in row.actions)
    after = hook(f"{voice.AGENT_PATH}/{row.id}/after", CallSid="x").get_data(as_text=True)
    assert "<Say" not in after and "<Hangup/>" in after


def test_our_own_phone_is_a_rehearsal(db, script, twilio, monkeypatch):  # noqa: F811
    company = Company(name="Played by us", domain="playedbyus.example", attributes={})
    db.add(company)
    db.commit()
    row = agent_phone.start(db, script, own_phone=OWN, company=company)
    db.commit()
    before = db.query(Task).count()
    call_through(row, PROMISES, monkeypatch)
    db.expire_all()
    assert db.query(Task).count() == before and row.actions[0]["text"].startswith("Would email")


def test_do_not_call_is_recorded(db, script, twilio, monkeypatch):  # noqa: F811
    p = person(db, "stop@agent.example", "+35312345703", "granted")
    row = agent_phone.start(db, script, person=p, now=MONDAY_NOON)
    db.commit()
    call_through(row, [("tool", "1", "mark_do_not_call", {}), ("tool", "2", "end_call", {"outcome": "do_not_call", "summary": "s"}),
                       ("turn_end",)], monkeypatch)
    db.expire_all()
    assert people_svc.consent_status(db, p, "phone") == "revoked"


def test_last_words_are_awaited_but_not_forever(monkeypatch):
    monkeypatch.setattr(phone, "FINISH_SECONDS", 0.1)

    class Quiet:
        sent = []

        async def receive(self):
            await asyncio.sleep(60)

        async def send_json(self, message):
            self.sent.append(message)
    line = phone.PhoneLine(Quiet())
    asyncio.run(line.finish())
    assert Quiet.sent[0]["mark"] == {"name": "end"}


# ---------------------------------------------------------------------- the page

def test_phoning_from_the_page(db, script, twilio):  # noqa: F811
    app.config["TESTING"] = True
    c = app.test_client()
    c.post("/login", data={"username": "admin", "password": "secret"})
    html = c.get("/calls/agent").get_data(as_text=True)
    assert "Let it phone" in html and OWN in html
    head = {"X-CSRF-Token": html.split('name="csrf" content="')[1].split('"')[0]}
    assert c.post("/calls/agent/phone", data={"script_id": script.id}, headers=head).get_json()["error"] == "Choose whom to phone."
    started = c.post("/calls/agent/phone", data={"script_id": script.id, "own_phone": OWN}, headers=head).get_json()
    assert started["to"] == OWN and c.get(started["status_url"]).get_json()["final"] is False
    assert c.post(started["hangup_url"], headers=head).get_json() == {"ok": True}
    assert "Phone call by the agent" in c.get(started["url"]).get_data(as_text=True)
    assert db.query(AgentCall).count() == 1


def test_twilio_balance(db, twilio, monkeypatch):  # noqa: F811
    app.config["TESTING"] = True
    c = app.test_client()
    assert c.get("/calls/agent/balance.json").status_code == 302                    # signed out
    c.post("/login", data={"username": "admin", "password": "secret"})
    answers, asked = [{"balance": "23.456", "currency": "USD"}], []

    def twilio_says(method, path, data=None, timeout=15):
        asked.append((method, path))
        return answers[-1]
    monkeypatch.setattr(voice, "_request", twilio_says)
    monkeypatch.setattr(voice, "_balance", {"at": 0, "value": None})
    assert c.get("/calls/agent/balance.json").get_json() == {"text": "23.46 USD", "low": False}
    c.get("/calls/agent/balance.json")
    assert asked == [("GET", "/Balance.json")]                                      # remembered for a while
    monkeypatch.setattr(voice, "_balance", {"at": 0, "value": None})
    answers.append({"balance": "3.10", "currency": "USD"})
    assert c.get("/calls/agent/balance.json").get_json()["low"] is True
    monkeypatch.setattr(voice, "_balance", {"at": 0, "value": None})
    answers.append({"balance": None})                                               # a subaccount
    assert c.get("/calls/agent/balance.json").status_code == 502
    assert "Twilio balance" in c.get("/calls/agent").get_data(as_text=True)


def test_live_view_follows_a_call(db, script, twilio, monkeypatch):  # noqa: F811
    app.config["TESTING"] = True
    c = app.test_client()
    assert c.get("/calls/agent/live.json").status_code == 302                        # signed out
    c.post("/login", data={"username": "admin", "password": "secret"})
    quiet = c.get("/calls/agent/live.json").get_json()
    assert quiet["calls"] == []
    row = agent_phone.start(db, script, own_phone=OWN)
    db.commit()
    ringing = c.get("/calls/agent/live.json").get_json()
    assert ringing["stamp"] != quiet["stamp"] and ringing["calls"][0]["state"] == "ringing" and ringing["calls"][0]["phone"] == OWN
    call_agent.progress(db, row.id, [{"who": "agent", "text": "Too early"}], [])                 # nobody has answered
    db.commit()
    assert call_agent.join(db, row.id, ticket_of(answer(row))).status == "live"
    db.commit()
    call_agent.progress(db, row.id, [{"who": "agent", "text": "Hello"}], [])
    db.commit()
    now = c.get("/calls/agent/live.json").get_json()["calls"][0]
    assert now["state"] == "talking" and now["transcript"] == [{"who": "agent", "text": "Hello"}] and now["own_phone"] is True
    assert 'data-only="%d"' % row.id in c.get(now["url"]).get_data(as_text=True)
    agent_phone.finish(db, row.id, transcript=[{"who": "agent", "text": "Hello, bye"}], outcome="hung_up")
    db.commit()
    call_agent.progress(db, row.id, [{"who": "agent", "text": "late"}], [])                      # never after the end
    db.commit()
    assert c.get("/calls/agent/live.json").get_json()["calls"] == []
    ended = c.get(f"/calls/agent/live.json?also={row.id}").get_json()["calls"][0]
    assert ended["state"] == "over" and ended["outcome"] == "They hung up" and ended["transcript"][0]["text"] == "Hello, bye"
    assert ended["hangup_url"] is None


def test_words_are_saved_while_the_call_runs(db, script, twilio, monkeypatch):  # noqa: F811
    saved = []
    real = call_agent.progress
    monkeypatch.setattr(caller.call_agent, "progress", lambda s, i, said, did: (saved.append(said), real(s, i, said, did)))
    row = agent_phone.start(db, script, own_phone=OWN)
    db.commit()
    call_through(row, [("said", "Hel"), 1.2, ("said", "lo"), 1.2, ("tool", "1", "end_call", {"outcome": "other", "summary": "s"}),
                       ("turn_end",)], monkeypatch)
    assert [s[0]["text"] for s in saved][:2] == ["Hel", "Hello"]
    db.expire_all()
    assert row.transcript == [{"who": "agent", "text": "Hello"}]
