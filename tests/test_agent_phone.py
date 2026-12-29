"""Phone calls by the AI agent: starting and stopping, Twilio's webhooks and sound stream, what happens afterwards."""
import asyncio
import base64
import json
import math
import os
import time
import wave
from array import array

import pytest
from starlette.testclient import TestClient

from app import caller, config, settings as app_settings
from app.channels import voice
from app.crm import agent_phone, call_agent, call_prompts, claude_calls, people as people_svc
from app.crm.calls import CallBlocked
from app.models import AgentCall, AuditLog, Company, Task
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


END = [("tool", "1", "end_call", {"outcome": "other", "summary": "s"}), ("turn_end",)]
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


def test_listening_to_a_call(db, script, twilio, monkeypatch):  # noqa: F811
    app.config["TESTING"] = True
    c = app.test_client()
    row = agent_phone.start(db, script, own_phone=OWN)
    db.commit()
    url = f"/calls/agent/phone/{row.id}/listen"
    assert c.post(url).status_code in (302, 400, 401)                                 # signed out
    c.post("/login", data={"username": "admin", "password": "secret"})
    head = {"X-CSRF-Token": c.get("/calls/agent").get_data(as_text=True).split('name="csrf" content="')[1].split('"')[0]}
    live = c.get("/calls/agent/live.json").get_json()["calls"][0]
    assert live["listen_url"] == url
    seat = c.post(url, headers=head).get_json()
    assert db.query(AuditLog).filter_by(action="listen", entity_id=str(row.id)).count() == 1

    monkeypatch.setattr(caller, "GeminiSession", lambda *a: FakeModel([0.3, ("audio", bytes(480)), ("interrupted",), 0.3, *END]))
    ticket, silence = ticket_of(answer(row)), base64.b64encode(b"\xff" * 800).decode()
    with TestClient(caller.app) as http, http.websocket_connect(caller.PATH) as phone_line:
        phone_line.send_json({"event": "connected", "protocol": "Call"})
        phone_line.send_json({"event": "start", "streamSid": "MZ1", "start": {
            "streamSid": "MZ1", "customParameters": {"id": str(row.id), "ticket": ticket}}})
        while row.id not in caller._listeners:
            time.sleep(0.01)
        for bad in ({"listen": row.id, "ticket": "9999999999.x"}, {"listen": row.id + 1, "ticket": seat["ticket"]}, {"listen": str(row.id)}):
            with http.websocket_connect(caller.PATH) as nosy:
                nosy.send_json(bad)
                assert nosy.receive_json()["type"] == "error"
        with http.websocket_connect(caller.PATH) as listener:
            listener.send_json({"listen": seat["id"], "ticket": seat["ticket"]})
            assert listener.receive_json() == {"type": "listening"}
            phone_line.send_json({"event": "media", "streamSid": "MZ1", "media": {"payload": silence}})
            got = [listener.receive() for _ in range(3)]
            assert {m["bytes"][:2]: len(m["bytes"]) for m in got if m.get("bytes")} == {b"\x00\x00": 1602, b"\x01\x00": 482}
            assert [json.loads(m["text"]) for m in got if m.get("text")] == [{"type": "clear"}]
            while (message := json.loads(phone_line.receive()["text"]))["event"] != "mark":
                pass
            phone_line.send_json({"event": "mark", "streamSid": "MZ1", "mark": message["mark"]})
            assert listener.receive_json() == {"type": "over"}
    assert caller._listeners == {}
    db.expire_all()
    assert c.post(url, headers=head).status_code == 409                               # over


def test_the_recorder_puts_both_sides_where_they_were_heard(tmp_path):
    r = phone.Recorder()
    r.heard(array("h", [1000] * 800))                         # 0.1 s of them
    r.said(phone.ToPhone()(bytes(2 * 4800)))                  # 0.2 s of silence from us, starting at 0.1 s
    assert len(r.us) == 2400
    r.heard(array("h", [1000] * 800))
    r.clear()                                                 # interrupted after 0.2 s: the rest was never played
    assert len(r.us) == 1600
    path = str(tmp_path / "x" / "1.wav")
    assert r.save(path) == 0.2
    with wave.open(path) as w:
        assert (w.getframerate(), w.getnchannels(), w.getnframes()) == (8000, 1, 1600)


def test_who_is_recorded(db, script, twilio, monkeypatch):  # noqa: F811
    cust = person(db, "rec@agent.example", "+35312345799")
    monkeypatch.setattr(claude_calls, "check_agreed", lambda *a: None)
    monkeypatch.setattr(claude_calls, "check_hours", lambda *a: None)
    rehearsal = agent_phone.start(db, script, own_phone=OWN)
    db.commit()
    assert agent_phone.records(db, rehearsal) and call_prompts.RECORDED not in rehearsal.brief  # silently
    assert "Record" not in twilio.placed[-1]                                                   # Twilio does not record
    rehearsal.turn = "over"
    db.commit()
    quiet = agent_phone.start(db, script, person=cust, now=MONDAY_NOON)
    db.commit()
    assert not agent_phone.records(db, quiet) and "sound is not recorded" in quiet.brief
    quiet.turn = "over"
    app_settings.save_many(db, {"ai_call_record": True})
    db.commit()
    try:
        told = agent_phone.start(db, script, person=cust, now=MONDAY_NOON)
        db.commit()
        assert agent_phone.records(db, told) and "this call is recorded" in told.brief
    finally:
        app_settings.save_many(db, {"ai_call_record": False})
        db.commit()


def test_a_recorded_call_plays_on_its_page(db, script, twilio, monkeypatch):  # noqa: F811
    monkeypatch.setattr(caller, "GeminiSession", lambda *a: FakeModel([0.3, ("audio", bytes(4800)), 0.3, *END]))
    row = agent_phone.start(db, script, own_phone=OWN)
    db.commit()
    ticket, sound = ticket_of(answer(row)), base64.b64encode(b"\xff" * 160).decode()
    with TestClient(caller.app) as http, http.websocket_connect(caller.PATH) as line:
        line.send_json({"event": "connected", "protocol": "Call"})
        line.send_json({"event": "start", "streamSid": "MZ1", "start": {
            "streamSid": "MZ1", "customParameters": {"id": str(row.id), "ticket": ticket}}})
        for _ in range(20):
            line.send_json({"event": "media", "streamSid": "MZ1", "media": {"payload": sound}})
        while (message := json.loads(line.receive()["text"]))["event"] != "mark":
            pass
        line.send_json({"event": "mark", "streamSid": "MZ1", "mark": message["mark"]})
        while True:
            try:
                line.receive()
            except Exception:
                break
    path = agent_phone.recording(row.id)
    assert path and path.endswith(f"/{row.id}.wav")
    app.config["TESTING"] = True
    c = app.test_client()
    c.post("/login", data={"username": "admin", "password": "secret"})
    got = c.get(f"/calls/agent/tests/{row.id}/recording.wav")
    assert got.status_code == 200 and got.mimetype == "audio/wav" and got.data[:4] == b"RIFF"
    assert "recording.wav" in c.get(f"/calls/agent/tests/{row.id}").get_data(as_text=True)
    assert c.get(f"/calls/agent/tests/{row.id + 1}/recording.wav").status_code == 404


def test_old_recordings_are_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RECORDINGS_DIR", str(tmp_path))
    old = tmp_path / "1.wav"
    old.write_bytes(b"x")
    os.utime(old, (0, 0))
    r = phone.Recorder()
    r.heard(array("h", [0] * 80))
    caller._save_recording(r, 2)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["2.wav"]


def test_past_conversations_by_result(db, script):  # noqa: F811
    for outcome in ("voicemail", "voicemail", "interested"):
        db.add(AgentCall(script_id=script.id, ticket_hash="x", brief="b", voice="Kore", language="en-GB", max_minutes=5,
                         outcome=outcome, status="completed", summary=f"summary {outcome}", transcript=[], actions=[]))
    db.commit()
    app.config["TESTING"] = True
    c = app.test_client()
    c.post("/login", data={"username": "admin", "password": "secret"})
    page = c.get("/calls/agent?result=machine").get_data(as_text=True)
    assert "summary voicemail" in page and "summary interested" not in page and "Answering machine<span" in page
    assert "summary interested" in c.get("/calls/agent?result=nonsense").get_data(as_text=True)          # all


def test_a_listening_ticket_expires(monkeypatch):
    until = int(time.time()) + 30
    ticket = f"{until}.{agent_phone._seal(7, until)}"
    assert agent_phone.may_listen(7, ticket) and not agent_phone.may_listen(8, ticket) and not agent_phone.may_listen(7, None)
    assert not agent_phone.may_listen(7, f"{until + 60}.{ticket.split('.')[1]}")      # a longer life is not signed
    monkeypatch.setattr(agent_phone.time, "time", lambda: until + 1)
    assert not agent_phone.may_listen(7, ticket)


def test_a_slow_listener_is_dropped_and_never_waited_for(monkeypatch):
    monkeypatch.setattr(caller, "LISTEN_BEHIND", 2)
    queue = asyncio.Queue()
    monkeypatch.setitem(caller._listeners, 1, {queue})
    share = caller._share(1)
    for _ in range(9):
        share("agent", b"xx")
    assert queue.qsize() == 3 and caller._listeners[1] == set()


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
