"""AI agent calls with a time, what the agent knows beforehand, and the email afterwards."""
from datetime import datetime, timedelta

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from app import settings as app_settings
from app.clock import utcnow
from app.crm import agent_phone, call_agent, call_email, claude_calls, planned_calls, scheduled
from app.crm import people as people_svc
from app.crm.sitechecks import KIND_KEYS
from app.db import SessionLocal
from app.models import AgentCall, CallScript, Company, PlannedCall, ScheduledEmail, Setting, SiteCheck, Task
from app.voice_agent import gemini
from app.web import app
from tests.test_agent_phone import key  # noqa: F401
from tests.test_claude_calls import MONDAY_NOON, OWN, db, mcp, person, script, twilio  # noqa: F401


@pytest.fixture(autouse=True)
def office_hours(monkeypatch):
    """It is always Monday noon where people are, unless a test says otherwise."""
    monkeypatch.setattr(claude_calls, "local_times", lambda number, when: [MONDAY_NOON])


@pytest.fixture(autouse=True)
def clean(db):  # noqa: F811
    yield
    db.rollback()
    db.query(PlannedCall).delete()
    db.query(ScheduledEmail).delete()
    db.commit()


def customer(s, name, phone, checked=True, consent="granted"):
    domain = f"{name.lower()}.planned.example"
    c = Company(name=f"{name} Bakery", domain=domain, website=f"https://{domain}", industry="Bakery", city="Cork", attributes={})
    s.add(c)
    s.flush()
    p = person(s, f"owner@{domain}", phone, consent)
    p.first_name, p.last_name, p.job_title, p.company_id = name, "Kelly", "Owner", c.id
    if checked:
        report(s, c)
    s.commit()
    return p


def report(s, company):
    s.add(SiteCheck(company_id=company.id, kind="seo", status="done", url=company.website, score=40, finished_at=utcnow(),
                    findings=[{"code": "no_title", "confirmed": True, "evidence": "empty"}]))


# ---------------------------------------------------------------------- what the agent knows

def test_brief_names_the_person_their_business_and_the_last_call(db, script, twilio):  # noqa: F811
    p = customer(db, "Nora", "+35312345801")
    brief = call_agent.build_brief(db, script, p.company, person=p, phone=True)
    assert 'Name: Nora Kelly, Owner' in brief and '"Am I speaking with Nora?"' in brief
    assert "Their business: Nora Bakery (Bakery, Cork)" in brief and "your home page has no title" in brief
    assert "We called them before" not in brief
    row = agent_phone.start(db, script, person=p)
    row.summary = "Asked us to ring back\nin spring."
    db.commit()
    assert "Asked us to ring back in spring." in call_agent.build_brief(db, script, p.company, person=p)


def test_email_is_only_promised_when_the_script_says_so(db, script):  # noqa: F811
    script.email_after = False
    assert "send_email" not in call_agent.build_brief(db, script)
    script.email_after = True
    assert "send_email to yes in end_call" in call_agent.build_brief(db, script)
    assert "send_message" in call_agent.build_brief(db, script, claude=True)


def test_where_the_customer_is_and_what_time(db, monkeypatch):  # noqa: F811
    monkeypatch.undo()                                                    # real time zones
    p = customer(db, "Where", "+35312345861")
    p.company.country = "Ireland"
    winter = datetime(2026, 11, 2, 15, 30)
    assert claude_calls.where(p, at=winter, hours=claude_calls.hours(db)) == {"place": "Cork, Ireland", "time": "Mon 15:30", "open": True}
    p.company.city = p.company.country = None
    texas = customer(db, "Texas", "+18175550199")
    texas.company.city = None
    got = claude_calls.where(texas, at=winter, hours=claude_calls.hours(db))
    assert got["time"] == "Mon 09:30" and got["open"] and "Texas" in got["place"] and "by phone number" in got["place"]
    assert claude_calls.where(texas, at=datetime(2026, 11, 2, 13), hours=claude_calls.hours(db))["open"] is False                 # 7:00 there
    texas.phone, texas.contact_points = None, []
    assert claude_calls.where(texas, hours=claude_calls.hours(db))["time"] is None


# ---------------------------------------------------------------------- planning

def test_plan_names_every_problem_and_plans_nothing(db, script, twilio, monkeypatch):  # noqa: F811
    good, cold = customer(db, "Good", "+35312345802"), customer(db, "Cold", "+35312345803", consent="revoked")
    with pytest.raises(ValueError, match="Nothing was planned. Cold Kelly: .*opted out"):
        planned_calls.create(db, script, [good, cold])
    monkeypatch.setattr(claude_calls, "local_times", lambda number, when: [datetime(2026, 11, 1, 12)])
    with pytest.raises(ValueError, match="would be Sunday 12:00"):
        planned_calls.create(db, script, [good], call_at=utcnow() + timedelta(days=1))
    with pytest.raises(ValueError, match="has passed"):
        planned_calls.create(db, script, [good], call_at=utcnow() - timedelta(hours=1))
    assert db.query(PlannedCall).count() == 0
    planned_calls.create(db, script, [good])
    with pytest.raises(ValueError, match="already has a planned call"):
        planned_calls.create(db, script, [good])


def test_people_are_called_one_after_the_other(db, script, twilio):  # noqa: F811
    first, second = customer(db, "One", "+35312345804"), customer(db, "Two", "+35312345805")
    planned_calls.create(db, script, [first, second])
    later, = planned_calls.create(db, script, [customer(db, "Later", "+35312345806")], call_at=utcnow() + timedelta(hours=1))
    db.commit()
    assert planned_calls.run_due(db).person_id == first.id
    assert planned_calls.run_due(db) is None and len(twilio.placed) == 1             # the first is still on the phone
    db.query(AgentCall).update({"turn": "over"})
    db.commit()
    assert planned_calls.run_due(db).person_id == second.id
    db.query(AgentCall).update({"turn": "over"})
    db.commit()
    assert planned_calls.run_due(db) is None and later.status == "planned"
    assert [r.status for r in db.query(PlannedCall).order_by(PlannedCall.id)] == ["called", "called", "planned"]


def test_nobody_is_called_before_their_yes(db, script, twilio):  # noqa: F811
    asked, silent = customer(db, "Asked", "+353871234501", consent=None), customer(db, "Silent", "+353871234502", consent=None)
    first, second = planned_calls.create(db, script, [asked, silent], call_at=utcnow() + timedelta(minutes=1))
    db.commit()
    later = utcnow() + timedelta(days=5)
    assert (first.status, second.status) == ("waiting", "waiting")
    assert planned_calls.run_due(db, now=later) is None and twilio.placed == []            # however long it takes
    with pytest.raises(ValueError, match="already has"):
        planned_calls.create(db, script, [asked])
    with pytest.raises(ValueError, match="how they agreed"):
        planned_calls.agreed(db, first, "")
    planned_calls.agreed(db, first, "whatsapp", now=later)
    db.commit()
    consent, = asked.consents
    assert (consent.status, consent.source) == ("granted", "Said yes to an AI call on WhatsApp")
    assert first.status == "planned" and first.call_at == later                             # not too old to be made
    with pytest.raises(ValueError, match="not waiting"):
        planned_calls.agreed(db, first, "whatsapp")
    assert planned_calls.run_due(db, now=later).person_id == asked.id and len(twilio.placed) == 1
    planned_calls.cancel(db, second)
    assert second.status == "cancelled"


def test_another_time(db, script, twilio, monkeypatch):  # noqa: F811
    cold, sure = customer(db, "Shy", "+353871234511", consent=None), customer(db, "Sure", "+353871234512")
    waiting, planned = planned_calls.create(db, script, [cold, sure])
    later = utcnow().replace(microsecond=0) + timedelta(days=2)
    for row, status in ((waiting, "waiting"), (planned, "planned")):
        planned_calls.reschedule(db, row, later)
        assert (row.call_at, row.status) == (later, status)
    db.commit()
    assert planned_calls.run_due(db) is None and twilio.placed == []
    for when, why in ((None, "date and hour"), (utcnow() - timedelta(hours=1), "has passed"), (utcnow() + timedelta(days=99), "days ahead")):
        with pytest.raises(ValueError, match=why):
            planned_calls.reschedule(db, planned, when)
    monkeypatch.setattr(claude_calls, "local_times", lambda number, when: [datetime(2026, 11, 2, 22)])
    with pytest.raises(ValueError, match="Monday to Friday"):
        planned_calls.reschedule(db, planned, later)
    monkeypatch.setattr(claude_calls, "local_times", lambda number, when: [MONDAY_NOON])
    planned_calls.cancel(db, planned)
    with pytest.raises(ValueError, match="cancelled"):
        planned_calls.reschedule(db, planned, later)


def test_a_time_typed_in_their_time(db, script, twilio, monkeypatch):  # noqa: F811
    abroad = customer(db, "Denver", "+13037757811", consent=None)
    row, = planned_calls.create(db, script, [abroad])
    row.call_at = datetime(2027, 1, 5, 18, 30)
    monkeypatch.undo()                                                    # real time zones
    dublin = {"timezone": "Europe/Dublin"}
    assert planned_calls.time_field(row, dublin) == {"value": "2027-01-05T11:30", "theirs": True}
    assert planned_calls.from_their_time(row, "2027-01-06T14:00") == datetime(2027, 1, 6, 21)
    assert planned_calls.from_their_time(row, "2027-07-06T14:00") == datetime(2027, 7, 6, 20)       # summer time
    assert planned_calls.from_their_time(row, "soon") is None
    abroad.phone = "+353871234513"
    abroad.contact_points = []
    assert planned_calls.time_field(row, dublin) == {"value": "2027-01-05T18:30", "theirs": False}


def test_an_answer_recorded_elsewhere_counts_too(db, script, twilio):  # noqa: F811
    yes, no = customer(db, "Yes", "+353871234503", consent=None), customer(db, "No", "+353871234504", consent=None)
    rows = planned_calls.create(db, script, [yes, no], call_at=utcnow() + timedelta(hours=1))
    people_svc.set_consent(db, yes, "phone", "granted")
    people_svc.set_consent(db, no, "phone", "revoked")
    db.commit()
    planned_calls.run_due(db)
    db.expire_all()
    assert [r.status for r in rows] == ["planned", "cancelled"] and twilio.placed == []


def test_who_opted_out_anywhere_is_not_asked_and_what_we_send(db, script, twilio):  # noqa: F811
    out = customer(db, "Out", "+353871234505", consent=None)
    people_svc.set_consent(db, out, "email", "revoked")
    db.commit()
    with pytest.raises(ValueError, match=r"opted out \(email\)"):
        planned_calls.create(db, script, [out])
    mobile, office = customer(db, "Mobile", "+353871234506", consent=None), customer(db, "Office", "+35312345871", consent=None)
    first, second = planned_calls.create(db, script, [mobile, office])
    got = planned_calls.ask(first)
    assert got["whatsapp"].startswith("https://wa.me/353871234506?text=Hi%20Mobile")
    assert "AI assistant" in got["text"] and "Mobile Bakery" in got["text"] and "+18175550123" in got["text"]
    assert planned_calls.ask(second)["whatsapp"] is None                                    # a landline


def test_a_missing_report_is_made_before_the_call(db, script, twilio):  # noqa: F811
    p = customer(db, "Fresh", "+35312345807", checked=False)
    row, = planned_calls.create(db, script, [p])
    db.commit()
    checks = db.query(SiteCheck).filter_by(company_id=p.company_id)
    assert {c.kind for c in checks} == set(KIND_KEYS) and planned_calls.run_due(db) is None
    db.expire_all()
    assert row.status == "planned" and "website" in row.note and twilio.placed == []
    checks.update({"status": "done", "finished_at": utcnow()})
    checks.filter(SiteCheck.kind == "seo").update({"findings": [{"code": "no_title", "confirmed": True, "evidence": "x"}]})
    db.commit()
    assert planned_calls.run_due(db).status == "called"
    assert "your home page has no title" in row.agent_call.brief


def test_a_check_that_hangs_does_not_block_the_call(db, script, twilio):  # noqa: F811
    p = customer(db, "Slow", "+35312345808", checked=False)
    planned_calls.create(db, script, [p])
    db.commit()
    assert planned_calls.run_due(db, now=utcnow() + timedelta(minutes=5)).status == "called"


def test_waiting_giving_up_and_refusals(db, script, twilio, monkeypatch):  # noqa: F811
    p = customer(db, "Night", "+35312345809")
    row, = planned_calls.create(db, script, [p])
    db.commit()
    monkeypatch.setattr(claude_calls, "local_times", lambda number, when: [datetime(2026, 11, 2, 22)])
    assert planned_calls.run_due(db) is None
    db.expire_all()
    assert row.status == "planned" and "Monday to Friday" in row.note
    planned_calls.run_due(db, now=utcnow() + timedelta(days=4))
    db.expire_all()
    assert row.status == "skipped"

    monkeypatch.setattr(claude_calls, "local_times", lambda number, when: [MONDAY_NOON])
    row, = planned_calls.create(db, script, [p])
    p.do_not_contact = True
    db.commit()
    planned_calls.run_due(db)
    db.expire_all()
    assert row.status == "skipped" and "do-not-contact" in row.note and twilio.placed == []


def test_pause_cancel_and_interrupted(db, script, twilio):  # noqa: F811
    row, = planned_calls.create(db, script, own_phone=OWN)
    app_settings.save_many(db, {"sending_paused": True})
    db.commit()
    assert planned_calls.run_due(db) is None
    app_settings.save_many(db, {"sending_paused": False})
    planned_calls.cancel(db, row)
    db.commit()
    assert planned_calls.run_due(db) is None and row.status == "cancelled"
    with pytest.raises(ValueError, match="cancelled"):
        planned_calls.cancel(db, row)
    row, = planned_calls.create(db, script, own_phone=OWN)
    row.status, row.updated_at = "calling", utcnow() - timedelta(minutes=10)
    db.commit()
    assert planned_calls.run_due(db) is None and twilio.placed == []                 # never rung twice
    db.expire_all()
    assert row.status == "failed" and "Interrupted" in row.note


# ---------------------------------------------------------------------- the email afterwards

def after_call(s, script, p, *actions, said=()):  # noqa: F811
    row = agent_phone.start(s, script, person=p)
    s.commit()
    agent_phone.finish(s, row.id, transcript=said, actions=[{"name": n, "args": a, "text": "Would"} for n, a in actions], outcome="ended")
    s.commit()
    return row


END = ("end_call", {"outcome": "interested", "summary": "Wants it.", "send_email": "yes"})
NICE = "Thank you for talking to our assistant today. We spoke about your home page, which has no title.\n\nYour report is below."


def in_session(work):
    """Like the caller process: its own session and commit."""
    s = SessionLocal()
    try:
        result = work(s)
        s.commit()
        return result
    finally:
        s.close()


def test_the_email_waits_for_approval(db, script, twilio, monkeypatch):  # noqa: F811
    p = customer(db, "Mail", "+35312345810")
    row = after_call(db, script, p, ("send_report", {"email": p.email.upper()}), END)
    mail = db.query(ScheduledEmail).one()
    assert (mail.person_id, mail.status) == (p.id, "draft") and row.actions[-1]["email_id"] == mail.id
    assert mail.body.startswith("Hi Mail,\n\nThank you for taking the time") and "/t/r/" in mail.body and "EUITSols" in mail.body
    assert "waits for your approval" in row.actions[-1]["text"] and db.query(Task).filter_by(person_id=p.id).count() == 0
    sent = []
    monkeypatch.setattr(scheduled.conv_svc, "send", lambda *a, **k: sent.append(a))
    assert scheduled.run_due(db, now=utcnow() + timedelta(days=30)) == 0 and sent == []      # however long it takes
    scheduled.approve(db, mail, subject=mail.subject, body=mail.body)
    db.commit()
    assert mail.status == "scheduled" and mail.send_at <= utcnow()
    with pytest.raises(ValueError, match="can't be changed"):
        scheduled.approve(db, mail, subject="x", body="Too late")


def test_the_email_is_written_from_the_conversation(db, script, twilio, monkeypatch):  # noqa: F811
    p, asked, answers = customer(db, "Words", "+35312345811"), [], ["Hi Words,\n\n" + NICE]

    def write(*prompt):
        asked.append(prompt)
        if len(asked) == 1:
            raise gemini.ModelError("overloaded")                                            # tried again
        return answers[-1]
    monkeypatch.setattr(gemini, "write", write)
    row = after_call(db, script, p, ("send_report", {"email": p.email}), END, said=[{"who": "person", "text": "Send me the report"}])
    assert call_email.improve(in_session, row.id) == "email written"
    db.expire_all()
    mail = db.query(ScheduledEmail).one()
    assert mail.body.startswith(f"Hi Words,\n\n{NICE}\n\nHere is your free website report:") and "taking the time" not in mail.body
    assert "Customer: Send me the report" in asked[0][1] and "Words Bakery" in asked[0][1]
    mail.body = "Mine"
    db.commit()
    assert "left alone" in call_email.improve(in_session, row.id)                            # the user's words win


@pytest.mark.parametrize("bad", ["We will send you an email soon about everything we discussed on the phone today.",
                                 "It is only €99 for the whole website, thank you for talking to us today.",
                                 "Thank you! See https://else.example for more about what we talked about.",
                                 "Thank you for the talk today, [Name], it was good to hear about your bakery.", "Thanks."])
def test_a_bad_text_is_never_used(db, script, twilio, monkeypatch, bad):  # noqa: F811
    p = customer(db, "Bad", "+35312345812")
    monkeypatch.setattr(gemini, "write", lambda *prompt: bad)
    row = after_call(db, script, p, END, said=[{"who": "person", "text": "Yes"}])
    assert "standard email kept" in call_email.improve(in_session, row.id)
    db.expire_all()
    assert "Thank you for taking the time" in db.query(ScheduledEmail).one().body


def test_a_rehearsal_shows_the_email(db, script, twilio, monkeypatch):  # noqa: F811
    p = customer(db, "Played", "+35312345813")
    monkeypatch.setattr(gemini, "write", lambda *prompt: NICE)
    row = agent_phone.start(db, script, own_phone=OWN, company=p.company)
    db.commit()
    agent_phone.finish(db, row.id, transcript=[{"who": "person", "text": "Yes"}], outcome="ended",
                       actions=[{"name": n, "args": a, "text": "Would"} for n, a in (("send_report", {"email": p.email}), END)])
    db.commit()
    assert call_email.improve(in_session, row.id) == "email written"
    db.expire_all()
    assert "Hi Played," in row.actions[-1]["text"] and NICE in row.actions[-1]["text"] and db.query(ScheduledEmail).count() == 0


def test_a_new_address_becomes_a_task(db, script, twilio):  # noqa: F811
    p = customer(db, "Task", "+35312345820")
    row = after_call(db, script, p, ("send_report", {"email": "else@where.example"}), END, said=[{"who": "person", "text": "Yes"}])
    task = db.query(Task).filter_by(person_id=p.id).one()
    assert db.query(ScheduledEmail).count() == 0 and "Email" in task.title and "Address: else@where.example" in task.notes
    assert call_email.improve(in_session, row.id) is None


@pytest.mark.parametrize("change", [{"outcome": "do_not_call"}, {"outcome": "voicemail"}, {"outcome": "wrong_person"},
                                    {"outcome": "not_interested", "send_email": "no"}])
def test_no_email_when_it_would_be_wrong(db, script, twilio, change):  # noqa: F811
    name = change["outcome"].replace("_", "")
    p = customer(db, name, f"+3531234583{len(name) % 10}")
    after_call(db, script, p, ("end_call", {**END[1], **change}))
    assert db.query(ScheduledEmail).count() == 0 and db.query(Task).filter_by(person_id=p.id).count() == 0


def test_approving_on_the_page(db, script, twilio):  # noqa: F811
    p = customer(db, "Reader", "+35312345814")
    after_call(db, script, p, END)
    mail = db.query(ScheduledEmail).one()
    app.config["TESTING"] = True
    c = app.test_client()
    c.post("/login", data={"username": "admin", "password": "secret"})
    html = c.get("/outbox").get_data(as_text=True)
    assert "Waiting for your approval" in html and "Hi Reader," in html
    assert "1 email</b> written after a call" in c.get("/calls/agent").get_data(as_text=True)
    head = {"X-CSRF-Token": html.split('name="csrf" content="')[1].split('"')[0]}
    def send(**data):
        page = c.post(f"/outbox/drafts/{mail.id}", data=data, headers=head, follow_redirects=True).get_data(as_text=True)
        db.expire_all()
        return page
    assert "still waits" in send(action="save", subject="Hello", body="Mine\r\nhere") and (mail.status, mail.body) == ("draft", "Mine\nhere")
    assert "Write a message first" in send(action="send", subject="Hello", body=" ") and mail.status == "draft"
    assert "Approved" in send(action="send", subject="Hello", body="Mine") and (mail.status, mail.body) == ("scheduled", "Mine")
    after_call(db, script, customer(db, "Other", "+35312345815"), END)
    other = db.query(ScheduledEmail).filter_by(status="draft").one()
    c.post(f"/outbox/scheduled/{other.id}/cancel", headers=head)
    db.expire_all()
    assert other.status == "cancelled"


# ---------------------------------------------------------------------- calling hours

def test_calling_hours_are_a_setting(db, script, twilio, monkeypatch):  # noqa: F811
    assert claude_calls.hours(db)["text"] == "Monday to Friday, 09:00 to 18:00"
    p = customer(db, "Hours", "+35312345816")
    clock = [datetime(2026, 11, 7, 20, 15)]                                                  # a Saturday evening
    monkeypatch.setattr(claude_calls, "local_times", lambda number, when: clock)
    with pytest.raises(ValueError, match="Monday to Friday"):
        planned_calls.create(db, script, [p], call_at=utcnow() + timedelta(hours=1))
    claude_calls.save_hours(db, ["5", "0", "2"], "10:30", "20:30")
    db.commit()
    try:
        assert claude_calls.hours(db)["text"] == "Monday, Wednesday and Saturday, 10:30 to 20:30"
        planned_calls.create(db, script, [p], call_at=utcnow() + timedelta(hours=1))
        for closed in (datetime(2026, 11, 7, 10, 29), datetime(2026, 11, 7, 20, 30), datetime(2026, 11, 3, 12)):
            clock[0] = closed
            with pytest.raises(claude_calls.NotNow, match="Monday, Wednesday and Saturday"):
                claude_calls.check_hours(db, p.phone, utcnow())
        for days, start, end, why in (([], "09:00", "18:00", "one day"), (["1"], "18:00", "09:00", "later than"), (["1"], "x", "18:00", "hours and minutes")):
            with pytest.raises(ValueError, match=why):
                claude_calls.save_hours(db, days, start, end)
        assert claude_calls.longest_break({"days": [0, 1, 2, 3, 4]}) == 2 and claude_calls.longest_break({"days": [0]}) == 6
        assert claude_calls.longest_break({"days": list(range(7))}) == 0
    finally:
        db.query(Setting).filter(Setting.key.like("ai_call_%")).delete()
        db.commit()


def test_calling_hours_on_the_page(db, script, twilio):  # noqa: F811
    app.config["TESTING"] = True
    c = app.test_client()
    c.post("/login", data={"username": "admin", "password": "secret"})
    html = c.get("/calls/agent").get_data(as_text=True)
    head = {"X-CSRF-Token": html.split('name="csrf" content="')[1].split('"')[0]}
    try:
        page = c.post("/calls/agent/hours", data={"days": ["0", "1", "2", "3", "4", "5", "6"], "start": "08:00", "end": "21:00"},
                      headers=head, follow_redirects=True).get_data(as_text=True)
        assert "every day, 08:00 to 21:00" in page
        assert "Choose at least one day" in c.post("/calls/agent/hours", data={"start": "08:00", "end": "21:00"}, headers=head,
                                                   follow_redirects=True).get_data(as_text=True)
    finally:
        db.query(Setting).filter(Setting.key.like("ai_call_%")).delete()
        db.commit()


# ---------------------------------------------------------------------- Claude and the page

def test_claude_plans_reviews_and_improves(db, script, twilio, mcp):  # noqa: F811
    p, q = customer(db, "Ann", "+35312345841"), customer(db, "Ben", "+35312345842")
    with pytest.raises(ToolError, match="'send' permission"):
        mcp("plan_ai_calls", scopes="read,write", script_id=script.id, person_ids=[p.id])
    planned = mcp("plan_ai_calls", script_id=script.id, person_ids=[p.id, q.id])["planned"]
    assert [x["person"]["name"] for x in planned] == ["Ann Kelly", "Ben Kelly"]
    assert mcp("cancel_planned_call", scopes="read,write", planned_call_id=planned[1]["id"])["status"] == "cancelled"
    planned_calls.run_due(db)
    row = db.query(AgentCall).one()
    agent_phone.finish(db, row.id, transcript=[{"who": "person", "text": "Too expensive"}], outcome="hung_up",
                       actions=[{"name": "end_call", "args": {"outcome": "not_interested", "summary": "Price."}, "text": "x"}])
    db.commit()
    done = mcp("list_planned_calls", scopes="read,write", status="called")["calls"][0]
    assert done["outcome"] == "not_interested" and done["conversation_id"] == row.id
    found = mcp("list_ai_conversations", scopes="read,write", query="expensive", kind="agent_call")
    assert found["total"] == 1 and found["conversations"][0]["person"]["name"] == "Ann Kelly"
    assert mcp("list_ai_conversations", kind="browser_test")["total"] == 0
    full = mcp("get_ai_conversation", conversation_id=row.id, include_brief=True)
    assert full["transcript"] == [{"who": "person", "text": "Too expensive"}] and "Ann Kelly" in full["brief"]
    assert mcp("save_call_script", script_id=script.id, opening="It is free.", email_after=False)["email_after"] is False
    changed = mcp("save_call_script", script_id=script.id, prompts={"style": "Slowly.", "extra": "Smile."})
    assert changed["prompts"] == {"style": "Slowly.", "extra": "Smile."} and changed["warnings"] == []
    assert mcp("save_call_script", script_id=script.id, prompts={"style": None})["prompts"] == {"extra": "Smile."}
    assert "text" in mcp("list_call_scripts", include_prompts=True)["built_in_prompts"]["style"]
    assert mcp("delete_call_script", script_id=script.id)["deleted"] == script.id
    assert mcp("get_ai_conversation", conversation_id=row.id)["script"] is None


def test_claude_can_list_people_but_not_record_their_yes(db, script, twilio, mcp):  # noqa: F811
    p = customer(db, "Listed", "+353871234508", consent=None)
    row, = mcp("plan_ai_calls", script_id=script.id, person_ids=[p.id])["planned"]
    assert row["status"] == "waiting" and mcp("list_planned_calls", status="waiting")["total"] == 1
    later = (utcnow() + timedelta(days=1)).isoformat(timespec="minutes")
    with pytest.raises(ToolError, match="'send' permission"):
        mcp("reschedule_planned_call", scopes="read,write", planned_call_id=row["id"], call_at=later)
    moved = mcp("reschedule_planned_call", planned_call_id=row["id"], call_at=later)
    assert moved["call_at"].startswith(later) and moved["status"] == "waiting"
    planned_calls.run_due(db)
    assert twilio.placed == [] and mcp("cancel_planned_call", planned_call_id=row["id"])["status"] == "cancelled"


def test_planning_on_the_page(db, script, twilio):  # noqa: F811
    p = customer(db, "Page", "+35312345851")
    app.config["TESTING"] = True
    c = app.test_client()
    c.post("/login", data={"username": "admin", "password": "secret"})
    html = c.get("/calls/agent").get_data(as_text=True)
    assert "Planned calls" in html and "+18175550123" in html
    head = {"X-CSRF-Token": html.split('name="csrf" content="')[1].split('"')[0]}
    found = c.get("/calls/people.json?q=Page Kelly").get_json()["people"][0]
    assert found["ai_ok"] is True
    page = c.post("/calls/agent/plan", data={"script_id": script.id, "person_ids": [p.id]}, headers=head, follow_redirects=True)
    assert "1 call planned" in page.get_data(as_text=True) and "Page Kelly" in page.get_data(as_text=True)
    row = db.query(PlannedCall).one()
    assert "Taken off the list" in c.post(f"/calls/agent/plan/{row.id}/cancel", headers=head, follow_redirects=True).get_data(as_text=True)

    cold = customer(db, "Cold", "+353871234507", consent=None)
    page = c.post("/calls/agent/plan", data={"script_id": script.id, "person_ids": [cold.id]}, headers=head, follow_redirects=True)
    html = page.get_data(as_text=True)
    assert "waiting for a yes" in html and "They said yes" in html and "wa.me/353871234507" in html
    row = db.query(PlannedCall).filter_by(person_id=cold.id).one()
    new_time = (utcnow() + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")
    page = c.post(f"/calls/agent/plan/{row.id}/time", data={"call_at": new_time}, headers=head, follow_redirects=True)
    db.expire_all()
    assert "still waits for their yes" in page.get_data(as_text=True) and row.call_at > utcnow() + timedelta(days=2)
    page = c.post(f"/calls/agent/plan/{row.id}/agreed", data={"how": "whatsapp"}, headers=head, follow_redirects=True)
    db.expire_all()
    assert "will call Cold Kelly" in page.get_data(as_text=True) and row.status == "planned"

    new = customer(db, "Unchecked", "+35312345852", checked=False)
    first = c.post("/calls/agent/phone", data={"script_id": script.id, "person_id": new.id}, headers=head).get_json()
    assert first == {"checking": new.company_id} and twilio.placed == []
    assert c.post("/calls/agent/website", data={"company_id": new.company_id}, headers=head).get_json() == {"ready": False}
    assert "status_url" in c.post("/calls/agent/phone", data={"script_id": script.id, "person_id": new.id, "anyway": "1"},
                                  headers=head).get_json()


def test_bulk_yes_and_remove(db, script):  # noqa: F811
    people = [customer(db, f"Bulk{i}", f"+35387123460{i}", consent=None) for i in range(3)]
    rows = planned_calls.create(db, script, people, call_at=utcnow() + timedelta(minutes=1))
    later = utcnow() + timedelta(days=1)
    db.commit()
    assert [r.status for r in rows] == ["waiting"] * 3
    with pytest.raises(ValueError, match="how they agreed"):
        planned_calls.bulk(db, rows, "agreed")
    with pytest.raises(ValueError, match="Choose what to do"):
        planned_calls.bulk(db, rows, "delete_everything")
    assert planned_calls.bulk(db, rows[:2], "agreed", "whatsapp", now=later) == (2, 0)
    assert [r.status for r in rows] == ["planned", "planned", "waiting"]
    assert planned_calls.bulk(db, rows, "agreed", "phone", now=later) == (1, 2)       # two had said yes already
    assert planned_calls.bulk(db, rows, "remove") == (3, 0) and {r.status for r in rows} == {"cancelled"}
    assert planned_calls.bulk(db, rows, "remove") == (0, 3)
    db.commit()


def _reached_nobody(db, row, outcome):
    """The worker placed `row` and the call ended with `outcome`."""
    call = AgentCall(script_id=row.script_id, ticket_hash="x", brief="b", voice="Kore", language="en-GB", max_minutes=5,
                     status="completed", outcome=outcome, turn="over", transcript=[], actions=[])
    db.add(call)
    db.flush()
    row.status, row.agent_call_id = "called", call.id
    db.commit()


def test_answering_machines_are_called_again(db, script):  # noqa: F811
    first = planned_calls.create(db, script, [customer(db, "Machine", "+353871234511")],
                                 call_at=utcnow() + timedelta(minutes=1))[0]
    db.commit()
    _reached_nobody(db, first, "voicemail")
    again, = planned_calls.follow_up(db)
    db.commit()
    assert (again.status, again.attempt, again.script_id) == ("planned", 2, first.script_id)
    assert again.call_at - first.call_at == timedelta(days=3) and "answering machine" in again.note
    assert planned_calls.follow_up(db) == []                                              # once per call
    _reached_nobody(db, again, "no_answer")
    third, = planned_calls.follow_up(db)
    db.commit()
    _reached_nobody(db, third, "voicemail")
    assert planned_calls.follow_up(db) == [] and third.attempt == 3                        # two more tries, then stop


def test_no_retry_after_a_conversation_or_when_switched_off(db, script):  # noqa: F811
    talked, other = (planned_calls.create(db, script, [customer(db, n, f"+35387123452{i}")], call_at=utcnow() + timedelta(minutes=1))[0]
                     for i, n in enumerate(("Talked", "Off")))
    db.commit()
    _reached_nobody(db, talked, "not_interested")
    planned_calls.save_retries(db, 0, 2)
    _reached_nobody(db, other, "voicemail")
    try:
        assert planned_calls.follow_up(db) == [] and talked.followed_up and other.followed_up
        with pytest.raises(ValueError, match="0 to 30 days"):
            planned_calls.save_retries(db, 40, 2)
    finally:
        db.rollback()
        planned_calls.save_retries(db, 3, 2)
        db.commit()


def test_another_script_for_planned_calls(db, script):  # noqa: F811
    other = CallScript(name="Follow-up", caller_company="E", goal="g", opening="o", voice="Kore", language="en-GB", max_minutes=3)
    db.add(other)
    db.flush()
    a, b = planned_calls.create(db, script, [customer(db, "Scr1", "+353871234531"), customer(db, "Scr2", "+353871234532")],
                                call_at=utcnow() + timedelta(minutes=1))
    db.commit()
    planned_calls.change_script(db, a, other)
    assert a.script_id == other.id
    assert planned_calls.bulk(db, [a, b], "script", script=other) == (2, 0) and b.script_id == other.id
    with pytest.raises(ValueError, match="Choose a script"):
        planned_calls.bulk(db, [a], "script")
    planned_calls.cancel(db, a)
    with pytest.raises(ValueError, match="can't be changed"):
        planned_calls.change_script(db, a, script)
    db.commit()
