"""Emails planned over MCP: one-to-one emails with a send time (text or designed HTML), follow-up stages and start
time of campaigns, test emails."""
from datetime import timedelta
from email.header import decode_header, make_header

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from app import mailer, settings as app_settings, worker
from app.clock import utcnow
from app.crm import apikeys, conversations as conv_svc, people as people_svc, scheduled
from app.models import AuditLog, CampaignStep, ConversationMessage, Enrollment, ScheduledEmail
from app.services import add_suppression
from tests.test_mailboxes import client, db, new_campaign, new_mailbox, outbox, post, send_one  # noqa: F401
from tests.test_mcp import call

HTML = ('<table width="600"><tr><td><h1>Your proposal</h1><a href="https://e.test/p" style="color:#fff">Open it</a>'
        '</td></tr></table>')


@pytest.fixture
def keys(db):  # noqa: F811
    out = {name: apikeys.create(db, f"sched {name}", scopes)[0] for name, scopes in
           {"send": ["read", "write", "send"], "rw": ["read", "write"]}.items()}
    db.commit()
    return out


@pytest.fixture
def mcp(keys, monkeypatch):
    def use(tool, /, key="send", **args):
        return call(tool, args, keys[key], monkeypatch)
    return use


def person(db, name):  # noqa: F811
    p, _ = people_svc.upsert(db, email=f"{name}-{id(db)}@client.test", first_name=name.title())
    db.commit()
    return p


def at(**delta):
    return (utcnow() + timedelta(**delta)).isoformat(timespec="seconds")


def run_later(db, **delta):  # noqa: F811
    n = scheduled.run_due(db, utcnow() + timedelta(**delta))
    db.expire_all()
    return n


def subject_of(msg):
    return str(make_header(decode_header(msg["Subject"])))


def html_of(msg):
    return next(p for p in msg.walk() if p.get_content_type() == "text/html").get_payload(decode=True).decode()


# ---------------------------------------------------------------------- one-to-one

def test_a_designed_email_goes_out_once_at_its_time(db, outbox, mcp):  # noqa: F811
    p = person(db, "dana")
    r = mcp("schedule_email", person_id=p.id, send_at=at(hours=2), subject="Your proposal", body=HTML,
            only_if_no_reply=False)
    assert r["status"] == "scheduled" and r["designed_html"] and "(" in r["send_at_local"]
    assert run_later(db, hours=1) == 0 and not outbox                       # not yet
    assert run_later(db, hours=3) == 1 and run_later(db, hours=3) == 0      # once
    to, _, msg = outbox[-1]
    assert len(outbox) == 1 and to == p.email and subject_of(msg) == "Your proposal"
    assert html_of(msg).startswith('<table width="600">') and "&lt;table" not in html_of(msg)
    row = db.get(ScheduledEmail, r["id"])
    logged = db.get(ConversationMessage, row.conversation_message_id)
    assert row.status == "sent" and logged.status == "sent" and logged.body == HTML
    who = db.query(AuditLog).filter_by(entity_type="conversation", entity_id=str(logged.conversation_id)).one()
    assert who.actor_label == "scheduled by mcp: sched send"
    assert mcp("list_scheduled_emails", person_id=p.id)["total"] == 0
    assert mcp("list_scheduled_emails", person_id=p.id, status="sent", include_body=True)["emails"][0]["body"] == HTML


def test_follow_up_answers_the_thread_and_stops_when_they_reply(db, outbox, mcp):  # noqa: F811
    p = person(db, "femi")
    mcp("send_message", person_id=p.id, channel="email", subject="Website offer", body=HTML)
    first = outbox[-1][2]
    for days in (3, 7):
        mcp("schedule_email", person_id=p.id, send_at=at(days=days), body="<div>Any thoughts?</div>", only_if_no_reply=True)
    assert run_later(db, days=4) == 1
    follow = outbox[-1][2]
    assert subject_of(follow) == "Re: Website offer" and follow["In-Reply-To"] == first["Message-ID"]
    conv_svc.record_email_inbound(db, p, subject="Re: Website offer", body="Yes please", message_id=f"<r{p.id}@x>")
    db.commit()
    assert run_later(db, days=8) == 1 and len(outbox) == 2                  # the second one is held back
    held = mcp("list_scheduled_emails", person_id=p.id, status="skipped")["emails"][0]
    assert "written to us" in held["error"]


def test_change_and_cancel_only_while_waiting(db, outbox, mcp):  # noqa: F811
    p = person(db, "cleo")
    r = mcp("schedule_email", person_id=p.id, send_at=at(hours=1), subject="A", body="Old", only_if_no_reply=False)
    with pytest.raises(ToolError, match="already scheduled"):               # a repeated call doesn't double it
        mcp("schedule_email", person_id=p.id, send_at=r["send_at"], subject="A", body="Old", only_if_no_reply=False)
    u = mcp("update_scheduled_email", scheduled_id=r["id"], send_at=at(hours=5), body=HTML)
    assert u["designed_html"] and u["subject"] == "A"
    assert run_later(db, hours=2) == 0
    assert mcp("cancel_scheduled_email", key="rw", scheduled_id=r["id"])["status"] == "cancelled"
    assert run_later(db, hours=9) == 0 and not outbox
    with pytest.raises(ToolError, match="can't be changed any more: it is cancelled"):
        mcp("update_scheduled_email", scheduled_id=r["id"], body="x")


def test_what_may_not_be_scheduled(db, mcp):  # noqa: F811
    p = person(db, "omar")
    ok = dict(person_id=p.id, send_at=at(hours=1), subject="S", body="B", only_if_no_reply=False)
    with pytest.raises(ToolError, match="'send' permission"):
        mcp("schedule_email", key="rw", **ok)
    for change, why in (({"send_at": at(hours=-1)}, "in the past"), ({"send_at": "tomorrow"}, "not a date/time"),
                        ({"body": "Hi {{first_name}}"}, "only filled in for campaigns"), ({"body": " "}, "Write a message"),
                        ({"subject": None}, "subject is required"), ({"mailbox_id": 987654}, "not available")):
        with pytest.raises(ToolError, match=why):
            mcp("schedule_email", **{**ok, **change})
    add_suppression(db, p.email, "test")
    db.commit()
    with pytest.raises(ToolError, match="do-not-contact"):
        mcp("schedule_email", **ok)


def test_opt_out_after_scheduling_is_respected(db, outbox, mcp):  # noqa: F811
    p = person(db, "ivy")
    r = mcp("schedule_email", person_id=p.id, send_at=at(hours=1), subject="S", body="B", only_if_no_reply=False)
    people_svc.set_consent(db, p, "email", "revoked", "test")
    db.commit()
    run_later(db, hours=2)
    assert not outbox and "opted out" in db.get(ScheduledEmail, r["id"]).error


def test_offset_times_are_converted_to_utc(db, mcp):  # noqa: F811
    p = person(db, "tara")
    day = (utcnow() + timedelta(days=2)).strftime("%Y-%m-%d")
    r = mcp("schedule_email", person_id=p.id, send_at=f"{day}T15:30:00+06:00", subject="S", body="B", only_if_no_reply=False)
    assert r["send_at"] == f"{day}T09:30:00"
    assert db.get(ScheduledEmail, r["id"]).send_at.hour == 9
    mcp("cancel_scheduled_email", scheduled_id=r["id"])


def test_pause_retry_and_interrupted_sends(db, outbox, mcp, monkeypatch):  # noqa: F811
    p = person(db, "rory")
    r = mcp("schedule_email", person_id=p.id, send_at=at(hours=1), subject="S", body="B", only_if_no_reply=False)
    app_settings.put(db, "sending_paused", "1")
    db.commit()
    assert run_later(db, hours=2) == 0
    app_settings.put(db, "sending_paused", "0")
    db.commit()

    def down(*a, **k):
        raise mailer.SendError("server down", "system")
    monkeypatch.setattr(mailer, "deliver", down)
    row = db.get(ScheduledEmail, r["id"])
    for attempt in (1, 2, 3):
        run_later(db, hours=1 + attempt)
        assert row.attempts == attempt and row.status == ("failed" if attempt == 3 else "scheduled")
    assert run_later(db, hours=9) == 0                                      # no endless retries

    row.status, row.updated_at = "sending", utcnow() - timedelta(hours=1)    # the worker died half-way
    db.commit()
    assert run_later(db, hours=0) == 0
    assert row.status == "failed" and "may or may not have gone out" in row.error


def test_outbox_page_lists_and_cancels(client, db, mcp):  # noqa: F811
    p = person(db, "peg")
    r = mcp("schedule_email", person_id=p.id, send_at=at(hours=1), subject="Panel subject", body=HTML, only_if_no_reply=True)
    page = client.get("/outbox").get_data(as_text=True)
    assert "Panel subject" in page and "Your proposal" in page and "&lt;table" not in page
    assert "will not be sent" in post(client, f"/outbox/scheduled/{r['id']}/cancel").get_data(as_text=True)
    db.expire_all()
    assert db.get(ScheduledEmail, r["id"]).status == "cancelled"


def test_merge_and_delete_people_keep_the_plan_consistent(db, mcp):  # noqa: F811
    keep, other = person(db, "una"), person(db, "una2")
    r = mcp("schedule_email", person_id=other.id, send_at=at(hours=1), subject="S", body="B", only_if_no_reply=False)
    people_svc.merge(db, keep, other)
    db.commit()
    assert db.get(ScheduledEmail, r["id"]).person_id == keep.id
    people_svc.delete(db, keep)
    db.commit()
    assert db.query(ScheduledEmail).filter_by(id=r["id"]).count() == 0


# ---------------------------------------------------------------------- campaigns

def test_html_sequence_built_scheduled_and_extended_over_mcp(db, outbox, mcp):  # noqa: F811
    box, p = new_mailbox(db), person(db, "zoe")
    c = mcp("create_campaign", key="rw", name=f"HTML seq {id(db)}", start_at=at(days=1), mailbox_ids=[box.id], steps=[
        {"subject": "Hello {{first_name}}", "body": HTML}, {"delay_days": 3, "body": "<div>Hi {{first_name}} {{oops}}</div>"}])
    assert c["unknown_merge_fields"] == ["oops"] and c["start_at_local"] and c["mailbox_ids"] == [box.id]
    c = mcp("save_campaign_stage", key="rw", campaign_id=c["id"], stage=2, body="<div>Hi {{first_name}}</div>")
    assert c["unknown_merge_fields"] == [] and c["stages"][1]["delay_hours"] == 72
    full = mcp("get_campaign", campaign_id=c["id"], include_bodies=True)
    assert full["stages"][0]["body"] == HTML and "body" not in c["stages"][0]
    mcp("enroll_in_campaign", campaign_id=c["id"], person_ids=[p.id])
    mcp("set_campaign_status", campaign_id=c["id"], status="active")
    s = app_settings.load(db)
    mine = lambda now: (e := worker.pick_auto(db, s, now)) is not None and e.campaign_id == c["id"]  # noqa: E731
    assert not mine(utcnow())                                                # waits for start_at

    with pytest.raises(ToolError, match="'send' permission"):                # a running campaign needs `send`
        mcp("save_campaign_stage", key="rw", campaign_id=c["id"], body="x", delay_days=1)
    with pytest.raises(ToolError, match="'send' permission"):
        mcp("update_campaign", key="rw", campaign_id=c["id"], start_at="now")
    mcp("update_campaign", campaign_id=c["id"], start_at="now")
    db.expire_all()
    e = db.query(Enrollment).filter_by(campaign_id=c["id"]).one()
    steps = db.query(CampaignStep).filter_by(campaign_id=c["id"]).order_by(CampaignStep.position).all()
    assert e.next_due_at is None                                             # due right away
    send_one(db, e, steps[0], e.campaign, steps)
    assert subject_of(outbox[-1][2]) == "Hello Zoe" and html_of(outbox[-1][2]).startswith("<table")
    send_one(db, e, steps[1], e.campaign, steps)
    assert "<div>Hi Zoe</div>" in html_of(outbox[-1][2]) and subject_of(outbox[-1][2]) == "Re: Hello Zoe"
    assert e.next_due_at is None and e.stage == 2                            # finished ...
    c = mcp("save_campaign_stage", campaign_id=c["id"], body="<div>Last one</div>", delay_days=5)
    db.expire_all()
    assert len(c["stages"]) == 3 and e.next_due_at > utcnow() + timedelta(days=4)      # ... until a follow-up is added


def test_stage_rules(db, mcp):  # noqa: F811
    camp, *_ = new_campaign(db, people=1, status="draft")
    for args, why in (({"body": "x"}, "Give delay_days"), ({"delay_days": 1}, "body is required"),
                      ({"stage": 9, "body": "x"}, "Stage 9 not found"), ({"body": "x", "delay_days": -1}, "negative")):
        with pytest.raises(ToolError, match=why):
            mcp("save_campaign_stage", campaign_id=camp.id, **args)
    with pytest.raises(ToolError, match="Not an active mailbox"):
        mcp("update_campaign", campaign_id=camp.id, mailbox_ids=[987654])


def test_test_emails_touch_nobody(db, outbox, mcp):  # noqa: F811
    camp, steps, (e,) = new_campaign(db, people=1)
    steps[0].subject, steps[0].body = "Hi {{first_name}}", HTML
    db.commit()
    before = db.query(ConversationMessage).count()
    r = mcp("send_test_email", to_email="me@ours.test", campaign_id=camp.id)
    assert r["merge_fields_filled_with"] == e.person.display_name
    mcp("send_test_email", to_email="me@ours.test", subject="Proposal", body=HTML)
    assert [(to, subject_of(m).startswith("[TEST] ")) for to, _, m in outbox] == [("me@ours.test", True)] * 2
    assert all('href="https://e.test/p"' in html_of(m) for _, _, m in outbox)
    assert db.query(ConversationMessage).count() == before
    with pytest.raises(ToolError, match="'send' permission"):
        mcp("send_test_email", key="rw", to_email="me@ours.test", subject="x", body="y")
    with pytest.raises(ToolError, match="Stage 7 has no text"):
        mcp("send_test_email", to_email="me@ours.test", campaign_id=camp.id, stage=7)
