"""Mailbox warm-up: volume ramp, what counts toward a mailbox's day, warm-up emails to one or several seed
addresses, the message library, seed replies (never CRM replies), automatic slow-down, the Warm-up page and API."""
import re
from datetime import date, datetime, timedelta
from email import message_from_string
from itertools import count
from types import SimpleNamespace

import pytest

from app import mailboxes, mailer, reply_checker, settings as app_settings, warmup
from app.clock import utcnow
from app.db import SessionLocal
from app.models import (
    AuditLog, Campaign, CampaignStep, ConversationMessage, Enrollment, Event, Mailbox, Message, WarmupEmail,
    WarmupSeed, WarmupText,
)
from app.crm import apikeys, conversations as conv_svc, people as people_svc
from app.services import create_default_steps, enroll
from app.web import app

_n = count(1)


@pytest.fixture
def db():
    s = SessionLocal()
    s.query(WarmupText).delete()               # the library changes what the planner writes
    s.commit()
    yield s
    s.rollback()
    s.query(WarmupEmail).delete()
    s.query(WarmupSeed).delete()
    s.query(WarmupText).delete()
    for k in list(warmup.SETTING_RULES):
        app_settings.put(s, k[0], None)
    for k in ("warmup_hours_start", "warmup_hours_end", "warmup_weekdays_only", "warmup_brake_day",
              "warmup_status", "warmup_last_run"):
        app_settings.put(s, k, None)
    for mb in s.query(Mailbox).filter((Mailbox.warmup_enabled == True) | (Mailbox.warmup_seed == True)):  # noqa: E712
        mb.warmup_enabled = mb.warmup_seed = False
    s.commit()
    s.close()


@pytest.fixture
def outbox(monkeypatch):
    sent = []

    def fake(msg, to_email, mailbox=None):
        to_email = list(to_email) if isinstance(to_email, (list, tuple)) else [to_email]
        sent.append((to_email, SimpleNamespace(id=mailbox.id, email=mailbox.email),
                     message_from_string(msg.as_string())))
    monkeypatch.setattr(mailer, "deliver", fake)
    return sent


def new_mailbox(db, **kw):
    n = next(_n)
    mb = Mailbox(name=kw.pop("name", "Darragh Brennan"), email=f"warm{n}-{id(db)}@wu.test", smtp_host="smtp.wu.test",
                 smtp_port=465, smtp_password="pw", **kw)
    db.add(mb)
    db.commit()
    return mb


def seeds(db, *emails):
    out = []
    for e in emails:
        sd = WarmupSeed(email=e, name="Anna Byrne", is_active=True)
        db.add(sd)
        out.append(sd)
    db.commit()
    return out


def settings_with(db, **values):
    app_settings.save_many(db, values)
    db.commit()
    return app_settings.load(db)


# ---------------------------------------------------------------------- ramp

def test_ramp_grows_daily_up_to_the_target(db):
    mb = new_mailbox(db, warmup_enabled=True, warmup_start_date=date(2026, 12, 1), warmup_start_limit=10,
                     warmup_increase=3, warmup_target=40)
    assert mailboxes.ramp_limit(mb, today=date(2026, 12, 1)) == 10
    assert mailboxes.ramp_limit(mb, today=date(2026, 12, 4)) == 19
    assert mailboxes.ramp_limit(mb, today=date(2027, 1, 30)) == 40
    assert mailboxes.ramp_limit(mb, today=date(2026, 11, 20)) == 10        # before the start date
    assert mailboxes.ramp_day(mb, today=date(2026, 12, 4)) == 3
    assert mailboxes.ramp_days_to_target(mb) == 10
    mb.warmup_enabled = False
    assert mailboxes.ramp_limit(mb) is None and mailboxes.limit_today(mb) is None


def test_lower_of_fixed_limit_and_ramp_applies(db):
    today = app_settings.local_today(app_settings.load(db))
    mb = new_mailbox(db, daily_limit=12, warmup_enabled=True, warmup_start_date=today - timedelta(days=5),
                     warmup_start_limit=10, warmup_increase=2, warmup_target=40)
    s = app_settings.load(db)
    assert mailboxes.ramp_limit(mb, s) == 20 and mailboxes.limit_today(mb, s) == 12
    mb.daily_limit = 50
    assert mailboxes.limit_today(mb, s) == 20


def test_ramp_full_mailbox_is_not_chosen(db):
    s = app_settings.load(db)
    mb = new_mailbox(db, warmup_enabled=True, warmup_start_date=app_settings.local_today(s), warmup_start_limit=1,
                     warmup_increase=0, warmup_target=1)
    camp = Campaign(name=f"WU camp {next(_n)}", status="active", is_active=True, mailbox_ids=[mb.id])
    db.add(camp)
    db.commit()
    assert mailboxes.choose(db, camp, None, s).id == mb.id
    db.add(WarmupEmail(mailbox_id=mb.id, seed_email="x@seed.test", direction="out", kind="new", status="sent",
                       sent_at=utcnow()))
    db.commit()
    assert mailboxes.choose(db, camp, None, s).id == mb.id                  # warm-up emails don't use up the limit
    p, _ = people_svc.upsert(db, email=f"full{next(_n)}@lead.test")
    conv_svc.add_message(db, conv_svc.get_or_create(db, p, "email"), direction="out", body="hi", sender=mb.email,
                         status="sent")
    db.commit()
    assert mailboxes.choose(db, camp, None, s) is None
    assert mb.id in mailboxes.full_today(db, s) and camp.id in mailboxes.campaigns_without_room(db, s)
    assert mailboxes.choose(db, camp, None, s, enforce_limit=False).id == mb.id     # send now still works


def test_one_to_one_counts_toward_today_but_warmup_does_not(db):
    s = app_settings.load(db)
    mb = new_mailbox(db)
    p, _ = people_svc.upsert(db, email=f"one{next(_n)}@lead.test", first_name="One")
    conv = conv_svc.get_or_create(db, p, "email")
    conv_svc.add_message(db, conv, direction="out", body="hi", sender=mb.email.upper(), status="sent")
    conv_svc.add_message(db, conv, direction="out", body="hi", sender=mb.email, status="failed")
    db.add(WarmupEmail(mailbox_id=mb.id, seed_email="x@seed.test", direction="out", status="sent", sent_at=utcnow()))
    db.add(WarmupEmail(mailbox_id=mb.id, seed_email="x@seed.test", direction="in", kind="inbound",
                         status="received", sent_at=utcnow()))
    db.commit()
    assert mailboxes.sent_today(db, s)[mb.id] == 1


# ---------------------------------------------------------------------- planning and sending

MONDAY_6AM = datetime(2026, 12, 7, 6, 0)          # 06:00 in Dublin (winter = UTC)


def test_plan_day_picks_a_random_number_within_the_hours(db):
    s = settings_with(db, warmup_min_per_day=3, warmup_max_per_day=5, warmup_hours_start="09:00",
                      warmup_hours_end="17:00", warmup_multi_pct=0)
    mb = new_mailbox(db, warmup_seed=True)
    assert warmup.plan_day(db, mb, s, MONDAY_6AM) == 0                 # no seed addresses yet: try later
    assert mb.warmup_planned_on is None
    seeds(db, "a@seed.test", "b@seed.test", "c@seed.test", "d@seed.test", "e@seed.test", "f@seed.test")
    n = warmup.plan_day(db, mb, s, MONDAY_6AM)
    db.commit()
    rows = db.query(WarmupEmail).filter_by(mailbox_id=mb.id).all()
    assert 3 <= n <= 5 and len(rows) == n
    assert all(datetime(2026, 12, 7, 9) <= r.scheduled_at <= datetime(2026, 12, 7, 17) for r in rows)
    assert len({r.seed_email for r in rows}) == n                     # different seed each time when possible
    assert all(r.status == "planned" and r.subject and "Darragh" in r.body for r in rows)
    assert all(r.recipient_count == 1 and r.recipients == r.seed_email and r.text_id is None for r in rows)
    assert warmup.plan_day(db, mb, s, MONDAY_6AM + timedelta(hours=1)) == 0       # once a day


def test_plan_day_ignores_the_ramp_and_respects_weekdays(db):
    s = settings_with(db, warmup_min_per_day=6, warmup_max_per_day=6, warmup_weekdays_only=True, warmup_multi_pct=0)
    seeds(db, "a@seed.test", "b@seed.test")
    mb = new_mailbox(db, warmup_seed=True, warmup_enabled=True, warmup_start_date=date(2026, 12, 7),
                     warmup_start_limit=2, warmup_increase=1, warmup_target=10)
    assert warmup.plan_day(db, mb, s, MONDAY_6AM) == 6                  # the ramp limit (2) doesn't cap warm-up
    other = new_mailbox(db, warmup_seed=True)
    assert warmup.plan_day(db, other, s, datetime(2026, 12, 12, 6, 0)) == 0   # Saturday


def test_due_warmup_emails_are_sent_plain_and_threaded(db, outbox):
    s = app_settings.load(db)
    mb = new_mailbox(db, warmup_seed=True)
    sd, = seeds(db, "anna@seed.test")
    db.add(WarmupEmail(mailbox_id=mb.id, seed_id=sd.id, seed_email=sd.email, direction="out", kind="new",
                         status="planned", subject="Quick question", body="Hi Anna,\n\nAre you free Tuesday?",
                         scheduled_at=utcnow() - timedelta(minutes=1)))
    db.add(WarmupEmail(mailbox_id=mb.id, seed_id=sd.id, seed_email=sd.email, direction="out", kind="new",
                         status="planned", subject="Later", body="later", scheduled_at=utcnow() + timedelta(hours=1)))
    db.commit()
    assert warmup.send_due(db, s) == 1
    (to, box, msg), = outbox
    assert to == ["anna@seed.test"] and box.id == mb.id and msg["Subject"] == "Quick question"
    assert msg["From"].startswith("Darragh Brennan") and "List-Unsubscribe" not in msg
    raw = msg.as_string()
    assert "/t/o/" not in raw and "Unsubscribe" not in raw
    row = db.query(WarmupEmail).filter_by(mailbox_id=mb.id, status="sent").one()
    assert row.message_id == msg["Message-ID"] and row.thread_id == row.message_id


def test_switched_off_or_stale_warmup_emails_are_skipped(db, outbox):
    s = app_settings.load(db)
    mb = new_mailbox(db, warmup_seed=False)
    db.add(WarmupEmail(mailbox_id=mb.id, seed_email="a@seed.test", direction="out", status="planned",
                         subject="x", body="x", scheduled_at=utcnow() - timedelta(minutes=1)))
    on = new_mailbox(db, warmup_seed=True)
    db.add(WarmupEmail(mailbox_id=on.id, seed_email="a@seed.test", direction="out", status="planned",
                         subject="x", body="x", scheduled_at=utcnow() - timedelta(hours=13)))
    db.commit()
    assert warmup.send_due(db, s) == 0 and not outbox
    assert {r.status for r in db.query(WarmupEmail).filter(WarmupEmail.mailbox_id.in_([mb.id, on.id]))} == {"skipped"}


# ---------------------------------------------------------------------- several recipients

def test_plan_day_sometimes_writes_to_several_seeds(db):
    s = settings_with(db, warmup_min_per_day=5, warmup_max_per_day=5, warmup_multi_pct=100,
                      warmup_max_recipients=3)
    seeds(db, "a@seed.test", "b@seed.test", "c@seed.test", "d@seed.test")
    mb = new_mailbox(db, warmup_seed=True, warmup_enabled=True, warmup_start_date=date(2026, 12, 7),
                     warmup_start_limit=7, warmup_increase=0, warmup_target=7)
    n = warmup.plan_day(db, mb, s, MONDAY_6AM)
    db.commit()
    rows = db.query(WarmupEmail).filter_by(mailbox_id=mb.id).order_by(WarmupEmail.id).all()
    assert len(rows) == n == 5                                          # not cut down by the limit of 7
    assert all(r.recipient_count >= 2 for r in rows)
    for r in rows:
        addrs = r.recipient_list
        assert len(addrs) == r.recipient_count == len(set(addrs)) <= 3 and addrs[0] == r.seed_email
        if r.recipient_count > 1:
            assert r.body.split("\n")[0].endswith("all,")             # "Hi all," for a group


def test_group_email_goes_to_everyone(db, outbox):
    s = app_settings.load(db)
    mb = new_mailbox(db, warmup_seed=True)
    a, b = seeds(db, "anna@seed.test", "bob@seed.test")
    db.add(WarmupEmail(mailbox_id=mb.id, seed_id=a.id, seed_email=a.email, recipients="anna@seed.test, bob@seed.test",
                       recipient_count=2, direction="out", kind="new", status="planned", subject="Friday",
                       body="Hi all,\n\nPizza on Friday?", scheduled_at=utcnow() - timedelta(minutes=1)))
    db.commit()
    assert warmup.send_due(db, s) == 1
    (to, _, msg), = outbox
    assert to == ["anna@seed.test", "bob@seed.test"]
    assert "anna@seed.test" in msg["To"] and "bob@seed.test" in msg["To"]
    assert mailboxes.sent_today(db, s).get(mb.id, 0) == 0             # warm-up never uses up the limit


def test_warmup_emails_go_out_even_when_the_mailbox_is_full(db, outbox):
    s = app_settings.load(db)
    mb = new_mailbox(db, warmup_seed=True, daily_limit=1)
    p, _ = people_svc.upsert(db, email=f"limit{next(_n)}@lead.test")
    conv_svc.add_message(db, conv_svc.get_or_create(db, p, "email"), direction="out", body="hi", sender=mb.email,
                         status="sent")
    db.add(WarmupEmail(mailbox_id=mb.id, seed_email="a@seed.test", recipients="a@seed.test, b@seed.test",
                       recipient_count=2, direction="out", status="planned", subject="x", body="x",
                       scheduled_at=utcnow() - timedelta(minutes=1)))
    db.commit()
    assert not mailboxes.has_room(mb, mailboxes.sent_today(db, s), s)
    assert warmup.send_due(db, s) == 1 and len(outbox) == 1


# ---------------------------------------------------------------------- re-planning and the status line

def test_changing_the_settings_plans_today_again(db):
    s = settings_with(db, warmup_min_per_day=3, warmup_max_per_day=3, warmup_weekdays_only=True, warmup_multi_pct=0)
    seeds(db, "a@seed.test", "b@seed.test")
    mb = new_mailbox(db, warmup_seed=True)
    saturday = datetime(2026, 12, 12, 9, 0)
    assert warmup.plan_day(db, mb, s, saturday) == 0 and mb.warmup_planned_on == date(2026, 12, 12)
    assert "Weekend" in warmup._status(db, s, saturday)
    warmup.save_settings(db, {"warmup_min_per_day": "3", "warmup_max_per_day": "3", "warmup_multi_pct": "0"})
    db.commit()                                                        # weekdays only switched off
    db.refresh(mb)
    assert mb.warmup_planned_on is None
    s = app_settings.load(db)
    assert warmup.plan_day(db, mb, s, saturday) == 3


def test_replan_keeps_what_was_sent_and_drops_the_rest(db):
    s = settings_with(db, warmup_min_per_day=4, warmup_max_per_day=4, warmup_multi_pct=0)
    seeds(db, "a@seed.test")
    mb = new_mailbox(db, warmup_seed=True)
    now = datetime(2026, 12, 7, 12, 0)
    db.add(WarmupEmail(mailbox_id=mb.id, seed_email="a@seed.test", direction="out", kind="new", status="sent",
                       subject="x", body="x", sent_at=now - timedelta(hours=1)))
    db.add(WarmupEmail(mailbox_id=mb.id, seed_email="a@seed.test", direction="out", kind="new", status="planned",
                       subject="y", body="y", scheduled_at=now + timedelta(hours=1)))
    db.add(WarmupEmail(mailbox_id=mb.id, seed_email="a@seed.test", direction="out", kind="reply", status="planned",
                       subject="Re: z", body="z", scheduled_at=now + timedelta(hours=1)))
    mb.warmup_planned_on = date(2026, 12, 7)
    db.commit()
    assert warmup.replan(db) == 1
    db.commit()
    db.refresh(mb)
    assert warmup.plan_day(db, mb, s, now) == 3                       # 4 a day, 1 already sent
    assert db.query(WarmupEmail).filter_by(mailbox_id=mb.id, kind="reply", status="planned").count() == 1


def test_run_writes_a_status_line(db):
    settings_with(db, sending_paused=True)
    try:
        warmup.run(db)
        last, status, running = warmup.worker_state(db)
        assert running and "Pause all sending" in status
    finally:
        settings_with(db, sending_paused=False)


# ---------------------------------------------------------------------- message library

def test_library_messages_are_checked(db):
    with pytest.raises(ValueError, match="needs a subject"):
        warmup.add_texts(db, [{"kind": "new", "body": "Hi"}])
    with pytest.raises(ValueError, match="links"):
        warmup.add_texts(db, [{"kind": "new", "subject": "See", "body": "Look at https://example.com"}])
    with pytest.raises(ValueError, match="Unknown field"):
        warmup.add_texts(db, [{"kind": "reply", "body": "Hi {{company}}"}])
    with pytest.raises(ValueError, match="Message 2"):
        warmup.add_texts(db, [{"kind": "reply", "body": "ok"}, {"kind": "other", "body": "x"}])
    assert db.query(WarmupText).count() == 0                            # all or nothing
    reply, = warmup.add_texts(db, [{"kind": "reply", "subject": "ignored", "body": "  Sounds good!  "}])
    assert reply.subject is None and reply.body == "Sounds good!"


def test_planner_uses_library_messages_with_fields_filled_in(db):
    s = settings_with(db, warmup_min_per_day=3, warmup_max_per_day=3, warmup_multi_pct=0)
    sd, = seeds(db, "anna@seed.test")
    text, = warmup.add_texts(db, [{"kind": "new", "subject": "Lunch {{first_name}}?",
                                   "body": "Hi {{first_name|there}},\n\nLunch on Thursday?\n\n{{sender_first_name}}"}])
    db.commit()
    mb = new_mailbox(db, warmup_seed=True)
    assert warmup.plan_day(db, mb, s, MONDAY_6AM) == 3
    db.commit()
    rows = db.query(WarmupEmail).filter_by(mailbox_id=mb.id).all()
    assert {r.text_id for r in rows} == {text.id}
    assert rows[0].subject == "Lunch Anna?" and rows[0].body == "Hi Anna,\n\nLunch on Thursday?\n\nDarragh"
    db.refresh(text)
    assert text.times_used == 3 and text.last_used_at is not None


def test_compose_without_a_name_and_least_used_first(db):
    a, b = warmup.add_texts(db, [{"kind": "reply", "body": "Hi {{first_name}},\n\nThanks!"},
                                 {"kind": "reply", "body": "Great, thanks."}])
    a.times_used = 5
    db.flush()
    _, body, text_id = warmup.compose(db, "reply", "Darragh", "")
    assert text_id == b.id                                             # the less used half
    b.times_used = 9
    db.flush()
    _, body, text_id = warmup.compose(db, "reply", "Darragh", "")
    assert text_id == a.id and body == "Hi,\n\nThanks!"


def test_seed_reply_is_answered_from_the_library(db):
    settings_with(db, warmup_reply_pct=100, warmup_max_thread=4)
    mb = new_mailbox(db, warmup_seed=True)
    seeds(db, "anna@seed.test")
    text, = warmup.add_texts(db, [{"kind": "reply", "body": "Perfect, see you then {{first_name}}."}])
    db.add(WarmupEmail(mailbox_id=mb.id, seed_email="anna@seed.test", direction="out", status="sent",
                       message_id="<wu5@wu.test>", thread_id="<wu5@wu.test>", subject="Plan", sent_at=utcnow()))
    db.commit()
    msg = message_from_string("From: anna@seed.test\nSubject: Re: Plan\nMessage-ID: <r5@seed.test>\n"
                              "In-Reply-To: <wu5@wu.test>\n\nThursday?\n")
    assert reply_checker.handle_message(db, msg, set(), mb) == "warmup"
    answer = db.query(WarmupEmail).filter_by(mailbox_id=mb.id, kind="reply").one()
    assert answer.text_id == text.id and answer.body == "Perfect, see you then Anna."
    assert answer.recipients == "anna@seed.test" and answer.recipient_count == 1


def test_deleting_library_messages_keeps_planned_emails(db):
    texts = warmup.add_texts(db, [{"kind": "new", "subject": "A", "body": "a"},
                                  {"kind": "new", "subject": "B", "body": "b"},
                                  {"kind": "reply", "body": "c"}])
    mb = new_mailbox(db)
    db.add(WarmupEmail(mailbox_id=mb.id, seed_email="a@seed.test", direction="out", status="planned",
                       subject="A", body="a", text_id=texts[0].id, scheduled_at=utcnow()))
    db.commit()
    assert warmup.delete_texts(db, ids=[texts[2].id]) == 1
    assert warmup.delete_texts(db, everything=True, kind="new") == 2
    db.commit()
    assert db.query(WarmupText).count() == 0
    row = db.query(WarmupEmail).filter_by(mailbox_id=mb.id).one()
    assert row.text_id is None and row.body == "a"
    with pytest.raises(ValueError):
        warmup.delete_texts(db)
    assert warmup.delete_texts(db, everything=True) == 0
    subject, body, text_id = warmup.compose(db, "new", "Darragh", "Anna")   # empty library: built-in text
    assert text_id is None and subject and "Anna" in body


def test_library_api(db):
    s = SessionLocal()
    key, _ = apikeys.create(s, "warm-up api", ["read", "write"])
    ro, _ = apikeys.create(s, "warm-up ro", ["read"])
    s.commit()
    s.close()
    api = app.test_client()
    h = {"Authorization": f"Bearer {key}"}
    r = api.post("/api/v1/warmup-messages", headers=h, json={"messages": [
        {"kind": "new", "subject": "Coffee?", "body": "Hi {{first_name}}, coffee later?"},
        {"kind": "reply", "body": "Sounds good."}]})
    assert r.status_code == 201 and r.get_json()["created"] == 2
    assert api.post("/api/v1/warmup-messages", headers=h, json={"kind": "new", "body": "no subject"}).status_code == 400
    assert api.post("/api/v1/warmup-messages", headers={"Authorization": f"Bearer {ro}"},
                    json={"kind": "reply", "body": "x"}).status_code == 403
    listed = api.get("/api/v1/warmup-messages?kind=new", headers=h).get_json()
    assert listed["count"] == 1 and listed["messages"][0]["subject"] == "Coffee?"
    r = api.post("/api/v1/warmup-messages/delete", headers=h, json={"all": True})
    assert r.get_json() == {"deleted": 2, "remaining": 0}
    assert db.query(AuditLog).filter_by(entity_type="warmup_text").count() >= 2


# ---------------------------------------------------------------------- seed replies

def test_seed_reply_is_logged_answered_and_never_a_crm_reply(db):
    settings_with(db, warmup_reply_pct=100, warmup_max_thread=4)
    mb = new_mailbox(db, warmup_seed=True)
    sd, = seeds(db, "anna@seed.test")
    db.add(WarmupEmail(mailbox_id=mb.id, seed_id=sd.id, seed_email=sd.email, direction="out", kind="new",
                         status="sent", subject="Quick question", body="hi", sent_at=utcnow(),
                         message_id="<wu1@wu.test>", thread_id="<wu1@wu.test>"))
    # the same address is also a person in a running campaign: the reply must not stop that sequence
    camp = Campaign(name=f"WU reply {next(_n)}", status="active", is_active=True)
    db.add(camp)
    db.flush()
    create_default_steps(db, camp)
    p, _ = people_svc.upsert(db, email="anna@seed.test", first_name="Anna")
    e, _ = enroll(db, camp, p)
    e.stage = 1
    db.commit()

    msg = message_from_string(
        "From: Anna Byrne <Anna@seed.test>\nTo: " + mb.email + "\nSubject: Re: Quick question\n"
        "Message-ID: <reply1@seed.test>\nIn-Reply-To: <wu1@wu.test>\nReferences: <wu1@wu.test>\n\n"
        "Tuesday works for me.\n\nOn Mon someone wrote:\n> hi\n")
    assert reply_checker.handle_message(db, msg, set(), mb) == "warmup"
    assert reply_checker.handle_message(db, msg, set(), mb) == "warmup"          # read twice: logged once
    db.commit()
    inbound = db.query(WarmupEmail).filter_by(mailbox_id=mb.id, direction="in").one()
    assert inbound.body == "Tuesday works for me." and inbound.thread_id == "<wu1@wu.test>"
    answer = db.query(WarmupEmail).filter_by(mailbox_id=mb.id, kind="reply").one()
    assert answer.status == "planned" and answer.subject == "Re: Quick question"
    assert answer.in_reply_to == "<reply1@seed.test>" and answer.thread_id == "<wu1@wu.test>"
    assert db.get(Enrollment, e.id).replied is False
    assert db.query(ConversationMessage).filter_by(external_id="<reply1@seed.test>").count() == 0


def test_long_threads_stop_being_answered(db):
    settings_with(db, warmup_reply_pct=100, warmup_max_thread=2)
    mb = new_mailbox(db, warmup_seed=True)
    seeds(db, "anna@seed.test")
    db.add(WarmupEmail(mailbox_id=mb.id, seed_email="anna@seed.test", direction="out", status="sent",
                         message_id="<wu2@wu.test>", thread_id="<wu2@wu.test>", sent_at=utcnow()))
    db.commit()
    msg = message_from_string("From: anna@seed.test\nSubject: Re: x\nMessage-ID: <r2@seed.test>\n"
                              "In-Reply-To: <wu2@wu.test>\n\nok\n")
    assert reply_checker.handle_message(db, msg, set(), mb) == "warmup"
    assert db.query(WarmupEmail).filter_by(mailbox_id=mb.id, kind="reply").count() == 0


# ---------------------------------------------------------------------- automatic slow-down

def test_high_bounce_rate_takes_days_of_growth_back(db):
    s = settings_with(db, brake_bounce_pct=3, brake_min_sent=20, brake_step_days=3)
    app_settings.put(db, "warmup_brake_day", None)
    today = app_settings.local_today(s)
    mb = new_mailbox(db, warmup_enabled=True, warmup_start_date=today - timedelta(days=10), warmup_start_limit=10,
                     warmup_increase=2, warmup_target=40)
    camp = Campaign(name=f"WU brake {next(_n)}", status="active", is_active=True)
    db.add(camp)
    db.flush()
    create_default_steps(db, camp)
    step = db.query(CampaignStep).filter_by(campaign_id=camp.id, position=1).one()
    for i in range(20):
        p, _ = people_svc.upsert(db, email=f"brake{i}-{camp.id}@lead.test")
        e, _ = enroll(db, camp, p)
        db.add(Message(enrollment_id=e.id, step_id=step.id, position=1, status="sent", mailbox_id=mb.id,
                       sent_at=utcnow() - timedelta(days=1)))
        if i < 2:
            db.add(Event(enrollment_id=e.id, stage=1, type="bounced", detail="550"))
    db.commit()
    assert mailboxes.ramp_limit(mb, s) == 30
    assert mb.id in warmup.brake(db, s)
    db.commit()
    assert mailboxes.ramp_limit(mb, s) == 24 and "Slowed down" in mb.warmup_note
    assert warmup.brake(db, s) == []                                            # once a day


# ---------------------------------------------------------------------- settings and the page

def test_settings_are_validated(db):
    with pytest.raises(ValueError):
        warmup.save_settings(db, {"warmup_min_per_day": "8", "warmup_max_per_day": "3"})
    with pytest.raises(ValueError):
        warmup.save_settings(db, {"warmup_hours_start": "18:00", "warmup_hours_end": "09:00"})
    warmup.save_settings(db, {"warmup_min_per_day": "1", "warmup_max_per_day": "4", "warmup_hours_start": "9:15",
                              "warmup_hours_end": "17:00", "warmup_reply_pct": "70"})
    db.commit()
    s = app_settings.load(db)
    assert (s["warmup_min_per_day"], s["warmup_max_per_day"], s["warmup_hours_start"], s["warmup_reply_pct"]) == \
        (1, 4, "09:15", 70)


def test_seed_lines_are_parsed():
    rows = warmup.parse_seed_lines("Anna Byrne <Anna@Gmail.com>\nmark@outlook.com, Mark\n\nnot-an-email")
    assert [(a, n) for a, n, _ in rows] == [("anna@gmail.com", "Anna Byrne"), ("mark@outlook.com", "Mark"), (None, None)]


@pytest.fixture
def client():
    app.config["TESTING"] = True
    c = app.test_client()
    assert c.post("/login", data={"username": "admin", "password": "secret"}).status_code == 302
    return c


def _post(client, **data):
    html = client.get("/settings/warmup").get_data(as_text=True)
    data["csrf_token"] = re.search(r'name="csrf" content="([^"]+)"', html).group(1)
    return client.post("/settings/warmup", data=data, follow_redirects=True)


def test_warmup_page_seeds_and_mailbox_setup(client, db):
    mb = new_mailbox(db)
    mb_id = mb.id
    page = _post(client, action="add_seeds", seeds=f"Anna <anna@seed.test>\n{mb.email}\nbad").get_data(as_text=True)
    assert "1 address added" in page and "anna@seed.test" in page and "is one of your sending mailboxes" in page
    page = _post(client, action="mailbox", mailbox_id=str(mb_id), warmup_enabled="1", warmup_seed="1",
                 warmup_start_limit="8", warmup_increase="2", warmup_target="30").get_data(as_text=True)
    assert "Warm-up for" in page and "Day 1" in page
    s = SessionLocal()
    box = s.get(Mailbox, mb_id)
    assert box.warmup_enabled and box.warmup_seed and box.warmup_start_limit == 8 and box.warmup_target == 30
    assert box.warmup_start_date == app_settings.local_today(app_settings.load(s))
    s.close()
    page = _post(client, action="mailbox", mailbox_id=str(mb_id), warmup_enabled="1", warmup_start_limit="50",
                 warmup_target="20").get_data(as_text=True)
    assert "at least the starting limit" in page


def test_warmup_page_message_library(client, db):
    page = _post(client, action="add_text", kind="new", subject="Thursday", body="Hi {{first_name}},\n\nStill on?")
    assert "Message added" in page.get_data(as_text=True)
    page = _post(client, action="add_text", kind="new", subject="Link", body="www.example.com")
    assert "Leave links out" in page.get_data(as_text=True)
    page = _post(client, action="add_text", kind="reply", body="Great, thanks!").get_data(as_text=True)
    assert "Message library" in page and "1 new, 1 replies" in page
    s = SessionLocal()
    tid = s.query(WarmupText).filter_by(kind="reply").one().id
    s.close()
    assert "Message deleted" in _post(client, action="delete_text", text_id=str(tid)).get_data(as_text=True)
    page = _post(client, action="delete_all_texts", kind="").get_data(as_text=True)
    assert "1 message deleted" in page
    s = SessionLocal()
    assert s.query(WarmupText).count() == 0
    s.close()
