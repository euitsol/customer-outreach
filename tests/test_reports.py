"""The email report: totals, per mailbox / campaign / day, filters and CSV (SQLite)."""
from datetime import timedelta
from uuid import uuid4

import pytest

from app import reports, settings as app_settings
from app.clock import utcnow
from app.crm import people as people_svc
from app.db import SessionLocal
from app.models import Campaign, CampaignStep, Event, Mailbox, Message
from app.services import create_default_steps, enroll
from app.web import app


@pytest.fixture(scope="module")
def client():
    app.config["TESTING"] = True
    c = app.test_client()
    assert c.post("/login", data={"username": "admin", "password": "secret"}).status_code == 302
    return c


@pytest.fixture
def db():
    s = SessionLocal()
    yield s
    s.close()


def new_mailbox(db, name):
    mb = Mailbox(name=name, email=f"{uuid4().hex[:10]}@report.test", smtp_host="smtp.report.test", smtp_password="pw")
    db.add(mb)
    db.commit()
    return mb


def new_campaign(db, people):
    tag = uuid4().hex[:10]
    camp = Campaign(name=f"Report camp {tag}", status="active", is_active=True, mailbox_ids=[])
    db.add(camp)
    db.flush()
    create_default_steps(db, camp)
    steps = list(db.query(CampaignStep).filter_by(campaign_id=camp.id).order_by(CampaignStep.position))
    enrolled = []
    for i in range(people):
        person, _ = people_svc.upsert(db, email=f"r{i}-{tag}@lead.test", first_name=f"R{i}")
        enrolled.append(enroll(db, camp, person)[0])
    db.commit()
    return camp, steps, enrolled


def sent(db, enrollment, step, mailbox, when):
    db.add(Message(enrollment_id=enrollment.id, step_id=step.id, position=step.position, status="sent",
                   sent_at=when, mailbox_id=mailbox.id, sent_subject="Hello"))
    event(db, enrollment, "sent", when, stage=step.position)


def event(db, enrollment, kind, when, stage=1):
    db.add(Event(enrollment_id=enrollment.id, stage=stage, type=kind, created_at=when))


def test_report_counts_by_mailbox_campaign_and_day(client, db):
    s = app_settings.load(db)
    now = utcnow().replace(hour=12, minute=0, second=0, microsecond=0)
    old = now - timedelta(days=10)
    a, b = new_mailbox(db, name="Report A"), new_mailbox(db, name="Report B")
    camp1, steps1, (p1, p2, p3) = new_campaign(db, people=3)
    camp2, steps2, (q1,) = new_campaign(db, people=1)

    sent(db, p1, steps1[0], a, now)
    sent(db, p2, steps1[0], a, now)
    sent(db, p3, steps1[0], b, now)
    sent(db, q1, steps2[0], b, old)
    event(db, p1, "opened", now)
    event(db, p1, "opened", now + timedelta(minutes=5))      # a second open of the same email counts once
    event(db, p1, "replied", now)
    event(db, p2, "bounced", now)
    event(db, p3, "unsubscribed", now)
    event(db, q1, "replied", old)
    db.commit()

    today = app_settings.local_today(s, now)
    ids = {camp1.id, camp2.id}

    def mine(rows):
        return {r["name"]: r for r in rows if r["name"] in ("Report A", "Report B")}

    # one day, both campaigns (other tests' campaigns may be in the totals, so look at our mailboxes)
    r = reports.build(db, s, start=today, end=today)
    boxes = mine(r["mailboxes"])
    assert boxes["Report A"]["sent"] == 2 and boxes["Report A"]["opened"] == 1
    assert boxes["Report A"]["replied"] == 1 and boxes["Report A"]["replied_rate"] == 50.0
    assert boxes["Report A"]["bounced"] == 1 and boxes["Report A"]["bounced_rate"] == 50.0
    assert boxes["Report B"]["sent"] == 1 and boxes["Report B"]["unsubscribed_rate"] == 100.0
    assert camp2.id not in [c["id"] for c in r["campaigns"]]             # sent ten days ago
    assert [d["date"] for d in r["days"]] == [today]

    # all time, one mailbox, regardless of campaign
    r = reports.build(db, s, mailbox_id=b.id)
    assert r["total"]["sent"] == 2 and r["total"]["replied"] == 1 and r["total"]["unsubscribed"] == 1
    assert {c["id"] for c in r["campaigns"]} == ids
    assert len(r["days"]) == 2 and r["days"][0]["date"] == today         # newest first

    # one mailbox within one campaign
    r = reports.build(db, s, mailbox_id=b.id, campaign_id=camp2.id)
    assert r["total"]["sent"] == 1 and r["total"]["replied_rate"] == 100.0 and r["total"]["unsubscribed"] == 0

    # nothing sent: rates are empty, not a division error
    r = reports.build(db, s, start=today + timedelta(days=5), end=today + timedelta(days=6), campaign_id=camp1.id)
    assert r["total"]["sent"] == 0 and r["total"]["replied_rate"] is None and r["mailboxes"] == []

    # the list of emails honours the status filter
    rows = reports.emails_query(db, s, campaign_id=camp1.id, status="bounced").all()
    assert [(x.type, x.email, x.mailbox) for x in rows] == [("bounced", p2.email, a.email)]
    assert reports.emails_query(db, s, campaign_id=camp1.id).count() == 7   # 3 sent, 1 opened and 3 outcomes

    # the page and its exports
    day = today.isoformat()
    html = client.get(f"/reports?from={day}&to={day}&campaign={camp1.id}").get_data(as_text=True)
    assert "Report A" in html and "Report B" in html and "By mailbox" in html and p2.email in html
    assert client.get("/reports?all=1").status_code == 200
    assert client.get("/reports?from=nonsense&status=nope&mailbox=x").status_code == 200
    csv_text = client.get(f"/reports/export?campaign={camp1.id}&all=1").get_data(as_text=True)
    assert csv_text.splitlines()[0].startswith("mailbox,email,sent,failed,opened")
    assert any(line.startswith(f"Report A,{a.email},2,0,1,50.0") for line in csv_text.splitlines())
    emails = client.get(f"/reports/export?what=emails&status=replied&campaign={camp1.id}&all=1").get_data(as_text=True)
    assert p1.email in emails and p2.email not in emails
    for what in ("campaigns", "days"):
        assert client.get(f"/reports/export?what={what}").status_code == 200


def test_report_needs_sign_in():
    app.config["TESTING"] = True
    assert app.test_client().get("/reports").status_code == 302
