"""Designed HTML email bodies: sent as HTML, with a text version, tracking, footer and safe merge values."""
from app import mailer, merge, sender, settings as app_settings
from app.crm import conversations as conv_svc
from app.models import ClickLink
from tests.test_mailboxes import client, db, new_campaign, new_mailbox, outbox, post  # noqa: F401

DESIGN = ('<table width="600" style="background:#fff"><tr><td><img src="https://e.test/logo.png" alt="Logo">'
          '<h1>Hi {{first_name|there}}, 3 things on {{company|your site}}</h1>'
          '<p style="color:#222">Mobile speed is 88.</p>'
          '<a href="https://wa.me/1?a=1&amp;b=2" style="background:#0b9444;color:#fff">WhatsApp us</a>'
          '</td></tr></table>')


def parts(msg):
    return {p.get_content_type(): p.get_payload(decode=True).decode() for p in msg.walk() if not p.is_multipart()}


def test_only_bodies_that_open_with_layout_html_are_designed():
    assert all(mailer.is_html(b) for b in (DESIGN, "\n <!DOCTYPE html><html>", "<div>x</div>", "<HTML lang='en'>"))
    assert not any(mailer.is_html(b) for b in ("Hi <table>", '<a href="https://x.test">x</a> hi', "<b>x</b>",
                                               "<tableau> is a tool", "", None))


def test_campaign_sends_the_design_with_tracking_footer_and_text_version(db, outbox):  # noqa: F811
    box = new_mailbox(db)
    camp, steps, (e, *_) = new_campaign(db, [box.id], people=1)
    steps[0].body = DESIGN
    e.person.first_name = "Al <b>&"
    db.commit()
    s = {**app_settings.load(db), "signature": "Sig Name", "footer_enabled": True, "track_clicks": True,
         "track_opens": True}
    assert sender.send_stage(db, e, steps[0], s=s, campaign=camp, steps=steps)[0] == "sent"
    db.commit()
    got = parts(outbox[-1][2])
    page, text = got["text/html"], got["text/plain"]
    assert '<table width="600"' in page and '<img src="https://e.test/logo.png"' in page and "&lt;table" not in page
    assert "Al &lt;b&gt;&amp;" in page and "Hi Al <b>&" in text                 # a value can't inject markup
    assert 'style="background:#0b9444;color:#fff"' in page and "wa.me" not in page     # tracked, style kept
    assert db.query(ClickLink).filter_by(enrollment_id=e.id).one().target_url == "https://wa.me/1?a=1&b=2"
    assert "Unsubscribe here" in page and "Unsubscribe:" in text and "/t/o/" in page
    assert "Sig Name" not in page and "<table" not in text and "WhatsApp us (http" in text


def test_stage_test_and_one_to_one_send_the_design(db, outbox):  # noqa: F811
    box = new_mailbox(db)
    camp, steps, (e, *_) = new_campaign(db, [box.id], people=1)
    steps[0].body = DESIGN
    db.commit()
    s = app_settings.load(db)
    sender.send_test(db, steps[0], steps, camp, e, "me@me.test", s)
    assert 'href="https://wa.me/1?a=1&amp;b=2"' in parts(outbox[-1][2])["text/html"]
    conv_svc.send(db, e.person, "email", merge.render(DESIGN, {}), subject="Hi", mailbox_id=box.id)
    assert parts(outbox[-1][2])["text/html"].startswith('<table width="600"')


def test_text_after_body_tag_and_plain_emails_unchanged():
    assert mailer._append_html("<html><body>x</body></html>", "F") == "<html><body>xF</body></html>"
    assert mailer._append_html("<body>\u0130</BODY>", "F") == "<body>\u0130F</BODY>"   # lower() would shift the position
    text = mailer.html_to_text("<html><head><style>p{}</style></head><body><p>A&amp;B</p><p>C</p></body></html>")
    assert text == "A&B\n\nC"
    assert "&lt;b&gt;" in mailer.simple_bodies("Hi <b>Ann</b>")[1]


def test_preview_accepts_a_long_design(client, db):  # noqa: F811
    camp, steps, (e, *_) = new_campaign(db, people=1)
    cid, sid = camp.id, steps[0].id
    r = post(client, f"/campaigns/{cid}/steps/{sid}/preview", subject="S", body=DESIGN + "<p>x</p>" * 2000)
    assert r.status_code == 200 and r.get_json()["is_html"] is True
    assert client.get(f"/campaigns/{cid}/steps/{sid}/preview").get_json()["is_html"] is False
