"""Deliverability: domain and content checks (no network), and inbox tests read back from our own mailboxes."""
from datetime import timedelta

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from app import spamcheck
from app.clock import utcnow
from app.crm import deliverability as deliv
from app.models import AuditLog, ConversationMessage
from app.services import add_suppression
from app.sitecheck.checks import Unknown
from tests.test_mailboxes import client, db, new_campaign, new_mailbox, outbox, post  # noqa: F401
from tests.test_scheduled import at, keys, mcp, person, subject_of  # noqa: F401

GOOD_DNS = {"ours.test": ["v=spf1 include:_spf.google.com ~all"], "_spf.google.com": ["v=spf1 ip4:1.2.3.0/24 ~all"],
            "google._domainkey.ours.test": ["v=DKIM1; k=rsa; p=MIIBIjAN"], "_dmarc.ours.test": ["v=DMARC1; p=none"]}
TEXT = "We looked at your website and found three pages that load slowly on phones. " * 4


def levels(findings):
    return {f["title"].split(" (")[0]: f["level"] for f in findings}


def domain(records, google=True, address="me@ours.test"):
    return levels(spamcheck.domain_checks(address, google, lambda name: records.get(name, [])))


def content(html, subject="Your website", **kw):
    return [(f["level"], f["title"], f["detail"]) for f in spamcheck.content_checks(subject, html, **kw) if f["level"] != "ok"]


@pytest.fixture(autouse=True)
def no_dns(monkeypatch):
    monkeypatch.setattr(spamcheck, "txt_records", lambda http, name: GOOD_DNS.get(name, []))


# ---------------------------------------------------------------------- domain

def test_domain_records():
    assert domain(GOOD_DNS) == {"SPF": "ok", "DKIM": "ok", "DMARC": "ok"}
    assert domain({}) == {"SPF": "bad", "DKIM": "warn", "DMARC": "bad"}
    for spf in (["v=spf1 include:other.test ~all"], ["v=spf1 +all"], ["v=spf1 a ~all", "v=spf1 mx ~all"],
                ["v=spf1 " + " ".join(f"include:x{i}.test" for i in range(11)) + " ~all"]):
        assert domain({**GOOD_DNS, "ours.test": spf})["SPF"] == "bad", spf
    assert domain({**GOOD_DNS, "ours.test": ["v=spf1 include:other.test ~all"]}, google=False)["SPF"] == "ok"
    assert domain({**GOOD_DNS, "ours.test": ["v=spf1 include:_netblocks.google.com ~all"]})["SPF"] == "ok"
    assert domain(GOOD_DNS, address="me@news.ours.test")["DMARC"] == "ok"           # the main domain's record counts
    assert domain({**GOOD_DNS, "google._domainkey.ours.test": ["v=DKIM1; p="]})["DKIM"] == "warn"      # revoked key
    assert domain(GOOD_DNS, address="me@gmail.com") == {"From address": "warn"}


def test_a_failed_lookup_is_unknown_not_a_fault():
    def down(name):
        raise Unknown("DNS lookup failed")
    found = spamcheck.domain_checks("me@ours.test", True, down)
    assert set(levels(found).values()) == {"unknown"} and spamcheck.verdict(found) == "Could not be fully checked"


# ---------------------------------------------------------------------- content

def test_a_clean_email_has_no_findings():
    html = f'<div>{TEXT}<a href="https://ours.test/x">See them</a><img src="https://ours.test/a.png" alt="Chart"></div>'
    assert content(html, campaign=True) == []


@pytest.mark.parametrize("html, subject, level, title, says", [
    ("<p>Hi</p>", "", "bad", "Subject", "empty"),
    (TEXT, "BIG NEWS FOR YOU", "warn", "Subject", "capitals"),
    (TEXT, "Re: our call", "bad", "Subject", "pretends"),
    (TEXT + "Act now, this is risk free", "Hello", "warn", "Wording", "act now, risk free"),
    (TEXT + "{{first_name}}", "Hello", "bad", "Merge fields", "{{first_name}}"),
    (f"<p>{TEXT}</p><!--{'x' * 110_000}-->", "Hello", "bad", "Size", "102 KB"),
    ('<img src="https://a.test/a.png" alt="x">Hi', "Hello", "bad", "Images", "mostly picture"),
    (TEXT + '<img src="data:image/png;base64,xx" alt="x">', "Hello", "bad", "Images", "embedded"),
    (TEXT + '<img src="https://a.test/a.png">', "Hello", "warn", "Images", "alt text"),
    (TEXT + '<a href="https://bit.ly/x">Offer</a>', "Hello", "bad", "Links", "bit.ly"),
    (TEXT + '<a href="https://evil.test/x">www.bank.com</a>', "Hello", "bad", "Links", "phishing"),
    (TEXT + "<form></form>", "Hello", "bad", "Blocked elements", "<form>"),
    ("", "Hello", "bad", "Text", "empty"),
])
def test_content_findings(html, subject, level, title, says):
    found = content(html, subject)
    assert any(f[:2] == (level, title) and says in f[2] for f in found), found


def test_link_text_rules():
    link = TEXT + '<a href="https://ours.test/x">ours.test</a>'
    assert content(link) == [] and "Click tracking" in content(link, track_clicks=True)[0][2]
    assert content(TEXT + '<a href="https://ours.test/x">Node.js</a>') == []         # a file or product name, no address
    assert content(TEXT, campaign=True, footer=False)[0][:2] == ("bad", "Unsubscribe link")


# ---------------------------------------------------------------------- which email

def test_every_kind_of_email_can_be_checked(db, mcp):  # noqa: F811
    camp, steps, (e,) = new_campaign(db, people=1)
    steps[0].subject, steps[0].body = "Hi {{first_name}}", f"<div>{TEXT} {{{{oops}}}}</div>"
    db.commit()
    r = mcp("check_deliverability", key="rw", campaign_id=camp.id)
    assert r["subject"] == f"Hi {e.person.first_name}" and r["verdict"] in ("Could be better", "Fix before sending")
    assert any(f["title"] == "Merge fields" and "oops" in f["detail"] for f in r["content"])
    assert any(f["title"] == "Unsubscribe link" and f["level"] == "ok" for f in r["content"])
    plan = mcp("schedule_email", person_id=person(db, "dee").id, send_at=at(hours=1), subject="Plan", body=TEXT, only_if_no_reply=False)
    assert mcp("check_deliverability", scheduled_id=plan["id"])["email"].startswith("Scheduled email to Dee")
    mcp("cancel_scheduled_email", scheduled_id=plan["id"])
    assert mcp("check_deliverability", subject="Hello", body=TEXT)["email"] == "One-to-one email"
    for args, why in (({}, "Give a campaign stage"), ({"campaign_id": 987654}, "not found"),
                      ({"campaign_id": camp.id, "stage": 9}, "Stage 9 not found"),
                      ({"subject": "x", "body": "y", "mailbox_id": 987654}, "not available")):
        with pytest.raises(ToolError, match=why):
            mcp("check_deliverability", **args)


# ---------------------------------------------------------------------- inbox test

class FakeImap:
    """Folders per login: {user: {folder: [raw header bytes]}}."""
    boxes, listing = {}, [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All) "/" "[Gmail]/All Mail"', b'(\\Junk) "/" "[Gmail]/Spam"']

    def __init__(self, host, port, timeout=None):
        self.host = host

    def login(self, user, pw):
        if user not in self.boxes:
            raise deliv.imaplib.IMAP4.error("login failed")
        self.folders = self.boxes[user]

    def list(self):
        return "OK", self.listing

    def select(self, folder, readonly=False):
        assert readonly                                 # a test must not mark anything as read
        self.now = self.folders.get(folder.strip('"'), [])
        return "OK", [b"1"]

    def uid(self, cmd, *args):
        if cmd == "FETCH":
            return "OK", [x for i in args[0].split(",") for x in ((b"h", self.now[int(i) - 1]), b")")]
        if "X-GM-RAW" in args:
            return "OK", [b"1" if "promotions" in args[-1] and self.boxes.get("tab") else b""]
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.now)))]

    def logout(self):
        pass


@pytest.fixture
def imap(monkeypatch):
    monkeypatch.setattr(FakeImap, "boxes", {})
    monkeypatch.setattr(deliv.imaplib, "IMAP4_SSL", FakeImap)
    return FakeImap


def arrived(msg, keep_id=True):
    mid = msg["Message-ID"] if keep_id else "<rewritten@provider>"
    return (f"Authentication-Results: mx.test; dkim=pass header.i=@ours; spf=softfail; dmarc=pass\r\nMessage-ID: {mid}\r\n"
            f"X-CRM-Test: {msg['X-CRM-Test']}\r\nX-Spam-Status: No, score=1.4 required=5\r\n\r\n").encode()


def test_inbox_test_shows_where_the_email_landed(db, outbox, mcp, imap):  # noqa: F811
    sender = new_mailbox(db)
    gmail, junk, late = (new_mailbox(db, imap_host=h, status="disabled") for h in ("imap.gmail.com", "imap.b.test", "imap.c.test"))
    before = db.query(ConversationMessage).count()
    with pytest.raises(ToolError, match="'send' permission"):
        mcp("send_inbox_test", key="rw", subject="Hello", body=TEXT)
    r = mcp("send_inbox_test", subject="Hello there", body=f"<div>{TEXT}</div>", mailbox_id=sender.id,
            to_mailbox_ids=[gmail.id, junk.id, late.id])
    assert [to for to, _, _ in outbox] == [gmail.email, junk.email, late.email] and r["from"] == sender.email
    assert all(subject_of(m) == "Hello there" for *_, m in outbox)            # the exact email: no [TEST] prefix
    msgs = {to: m for to, _, m in outbox}
    other = b"Message-ID: <someone@else>\r\n\r\n"
    imap.boxes = {"tab": True, gmail.email: {"INBOX": [other, arrived(msgs[gmail.email])]},
                  junk.email: {"INBOX": [other], "[Gmail]/Spam": [arrived(msgs[junk.email], keep_id=False)]},
                  late.email: {"INBOX": []}}
    out = deliv.result(db, r["test_id"])
    got = {x["mailbox"]: x for x in out["results"]}
    assert got[gmail.email]["placement"] == "promotions" and got[junk.email]["placement"] == "spam" and out["waiting"]
    assert (got[junk.email]["spf"], got[junk.email]["dkim"], got[junk.email]["dmarc"]) == ("softfail", "pass", "pass")
    assert got[junk.email]["spam_score"] == "1.4" and got[late.email]["placement"] == "waiting"
    assert got[gmail.email]["same_domain"] is True                             # all test mailboxes are @mb.test
    late_on = deliv.result(db, r["test_id"], now=utcnow() + timedelta(hours=1))
    assert {x["placement"] for x in late_on["results"]} == {"promotions", "spam", "missing"} and not late_on["waiting"]
    del imap.boxes[late.email]
    assert "could not be read" in deliv.result(db, r["test_id"])["results"][2]["error"]
    assert mcp("get_inbox_test", test_id=r["test_id"])["summary"]["spam"] == 1
    assert db.query(ConversationMessage).count() == before                     # nothing in anybody's thread
    assert db.query(AuditLog).filter_by(entity_type="inbox_test", entity_id=r["test_id"]).one().actor_label == "mcp: sched send"
    with pytest.raises(ToolError, match="not found"):
        mcp("get_inbox_test", test_id="nope")


def test_inbox_test_only_goes_to_our_own_readable_mailboxes(db, outbox, mcp, imap):  # noqa: F811
    sender, no_imap, blocked = new_mailbox(db), new_mailbox(db), new_mailbox(db, imap_host="imap.x.test")
    for ids in ([sender.id], [no_imap.id], [987654]):
        with pytest.raises(ToolError, match="Can't be used as a test inbox"):
            mcp("send_inbox_test", subject="S", body=TEXT, mailbox_id=sender.id, to_mailbox_ids=ids)
    add_suppression(db, blocked.email, "test")
    db.commit()
    with pytest.raises(ToolError, match="do-not-contact"):
        mcp("send_inbox_test", subject="S", body=TEXT, mailbox_id=sender.id, to_mailbox_ids=[blocked.id])
    assert not outbox


# ---------------------------------------------------------------------- panel

def test_pages(client, db, outbox, imap):  # noqa: F811
    inbox = new_mailbox(db, imap_host="imap.p.test")
    camp, steps, (e,) = new_campaign(db, people=1)
    steps[0].subject, steps[0].body = "Panel check", f"<table><tr><td>{TEXT}</td></tr></table>"
    db.commit()
    cid = camp.id
    assert f"/deliverability?campaign={cid}&amp;stage=1" in client.get(f"/campaigns/{cid}/sequence").get_data(as_text=True)
    page = client.get(f"/deliverability?campaign={cid}&stage=1").get_data(as_text=True)
    assert "Panel check" in page and "Inbox test" in page and inbox.email in page
    assert "Give a campaign stage" in post(client, "/deliverability", action="check").get_data(as_text=True)
    page = post(client, "/deliverability", action="check", subject="FREE GIFT WINNER", body="Hi").get_data(as_text=True)
    assert "Phrases typical of spam" in page and "capitals" in page
    assert "Tick at least one" in post(client, "/deliverability", action="test", campaign=cid, stage=1).get_data(as_text=True)
    assert not outbox
    page = post(client, "/deliverability", action="test", campaign=cid, stage=1, to=inbox.id).get_data(as_text=True)
    assert outbox[-1][0] == inbox.email and "could not be read" in page
    assert "Panel check" in client.get("/deliverability").get_data(as_text=True)      # listed under recent tests
    assert client.get("/deliverability/nope").status_code == 404
