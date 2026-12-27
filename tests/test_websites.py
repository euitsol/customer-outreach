"""Website checks: checkers (no network), safety, confirmation, outreach from findings, pages and API."""
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app import merge, settings as app_settings
from app.clock import utcnow
from app.crm import actions, apikeys, audit, companies as companies_svc, people as people_svc, sitechecks
from app.db import SessionLocal
from app.models import Company, Enrollment, SiteCheck, SiteProfile, SiteScreenshot, Task
from app.sitecheck import NotConfigured, Result, Unknown, browser, checks, net, speed
from app.web import app

ACTOR = audit.Actor("user", "admin", "admin")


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


def new_company(db, people=1):
    tag = uuid4().hex[:10]
    company, _ = companies_svc.get_or_create(db, f"Site {tag}", f"https://{tag}.example-shop.ie")
    for i in range(people):
        person, _ = people_svc.upsert(db, email=f"p{i}@{tag}.example-shop.ie", first_name="Aoife")
        person.company_id = company.id
    db.commit()
    return company


def finish(db, company, kind, findings, score=50, metrics=None, when=None, source="auto"):
    check = SiteCheck(company_id=company.id, kind=kind, status="running", source=source, url=company.website,
                      metrics={}, findings=[])
    db.add(check)
    db.flush()
    result = Result(score=score, metrics=metrics or {})
    for code in findings:
        result.add(code, "proof")
    sitechecks.store(db, check, result, now=when)
    db.commit()
    return check


def csrf(client):
    client.get("/websites")
    with client.session_transaction() as s:
        return s["csrf"]


# ------------------------------------------------------------------ safety and checkers

@pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "0.0.0.0", "::1",
                                  "::ffff:127.0.0.1", "localhost"])
def test_private_addresses_are_refused(host):
    with pytest.raises(net.Forbidden):
        net.public_ip(host)


def test_client_refuses_to_connect_to_the_server_itself():
    with net.client() as http, pytest.raises(Unknown):
        net.get(http, "http://127.0.0.1:8000/")


def pages(monkeypatch, html, headers=None, status=200, others=None):
    monkeypatch.setattr(browser, "available", lambda: False)

    def get(http, url, **kw):
        if url.rstrip("/") == "https://shop.example":
            return net.Response("https://shop.example/", status, {"content-type": "text/html", **(headers or {})},
                                html.encode())
        code = (others or {}).get(url, 404)
        return net.Response(url, code, {}, b"")
    monkeypatch.setattr(net, "get", get)


def codes(result):
    return {f["code"] for f in result.findings}


def test_seo_and_technical_findings(monkeypatch):
    pages(monkeypatch, "<html><body><img src=a><img src=b><img src=c><a href='/gone'>x</a>"
                       "<p>&copy; 2019 Shop</p></body></html>")
    found = codes(checks.seo("shop.example", None))
    assert {"no_title", "no_meta_description", "no_h1", "img_no_alt", "no_sitemap"} <= found
    assert codes(checks.technical("shop.example", None)) == {"no_viewport", "broken_links", "no_contact",
                                                             "old_copyright"}


def test_a_good_page_has_no_findings(monkeypatch):
    pages(monkeypatch, "<title>Shop</title><meta name=description content=d><meta name=viewport content=w>"
                       "<script type='application/ld+json'>{}</script><h1>Shop</h1><a href='tel:+35312345678'>call</a>",
          others={"https://shop.example/sitemap.xml": 200})
    monkeypatch.setattr(checks, "_has_sitemap", lambda http, base: True)
    assert checks.seo("shop.example", None).score == 100
    assert checks.technical("shop.example", None).findings == []


@pytest.mark.parametrize("text,year", [("Copyright © 2009–26 Shop", 2026), ("© 2019 - 2021", 2021),
                                       ("Copyright 2018 Shop", 2018), ("Founded 2009", None)])
def test_footer_year(text, year):
    assert checks.footer_year(text) == year


def test_a_script_built_page_is_unknown_without_a_browser(monkeypatch):
    monkeypatch.setattr(browser, "available", lambda: False)
    pages(monkeypatch, "<div id=app></div><script src=app.js></script>")
    with pytest.raises(Unknown):
        checks.seo("shop.example", None)


@pytest.mark.parametrize("status", [403, 429, 500])
def test_a_blocked_site_is_unknown_not_broken(monkeypatch, status):
    pages(monkeypatch, "no", status=status)
    with pytest.raises(Unknown):
        checks.seo("shop.example", None)


def test_security_findings(monkeypatch):
    pages(monkeypatch, "<title>x</title>")
    expires = utcnow().replace(tzinfo=__import__("datetime").timezone.utc) + timedelta(days=90)
    r = checks.security("shop.example", None, cert=lambda host: ("ok", expires),
                        dns=lambda name: ["v=spf1 -all"] if name == "shop.example" else [])
    assert codes(r) == {"no_dmarc", "no_security_headers"}
    r = checks.security("shop.example", None, cert=lambda host: ("invalid", "expired"), dns=lambda name: [])
    assert {"cert_expired", "no_spf", "no_dmarc"} == codes(r)


def test_speed_needs_a_key(monkeypatch):
    monkeypatch.setattr(speed.config, "PAGESPEED_API_KEY", "")
    with pytest.raises(NotConfigured):
        speed.speed("shop.example", None)


def test_speed_reads_scores_and_screenshot(monkeypatch):
    monkeypatch.setattr(speed.config, "PAGESPEED_API_KEY", "k")
    monkeypatch.setattr(net, "public_ip", lambda host, port=443: "93.184.216.34")

    def get(url, params):
        score = 0.3 if ("strategy", "mobile") in params else 0.95
        lh = {"categories": {"performance": {"score": score}, "seo": {"score": 0.8}},
              "audits": {"largest-contentful-paint": {"numericValue": 6200},
                         "final-screenshot": {"details": {"data": "data:image/jpeg;base64,aGk="}}}}
        return SimpleNamespace(status_code=200, json=lambda: {"lighthouseResult": lh})

    r = speed.speed("shop.example", None, api=SimpleNamespace(get=get))
    assert codes(r) == {"slow_mobile"} and r.score == 30
    assert r.metrics["desktop"]["score"] == 95 and r.screenshots["mobile"] == ("image/jpeg", b"hi")


def test_browser_judgement():
    r = browser.judge({"viewport": True, "overflow": 120, "broken": [], "tel": 0, "small": 2,
                       "text": "Call us on 01 234 5678"}, [], 1000)
    assert codes(r) == {"horizontal_scroll", "phone_not_tappable"}


# ------------------------------------------------------------------ storing and ranking

def test_measurements_need_a_second_run_an_hour_later(db):
    company = new_company(db)
    now = utcnow()
    finish(db, company, "speed", ["slow_mobile"], metrics={"mobile": {"score": 20}}, when=now - timedelta(hours=8))
    profile = db.get(SiteProfile, company.id)
    assert profile.issue_count == 0 and profile.speed_mobile == 20
    second = db.query(SiteCheck).filter_by(company_id=company.id, source="confirm").one()
    assert second.status == "queued" and second.not_before > now - timedelta(hours=3)
    db.delete(second)
    db.commit()
    finish(db, company, "speed", ["slow_mobile"], metrics={"mobile": {"score": 25}}, when=now, source="confirm")
    db.refresh(profile)
    assert profile.finding_codes == ["slow_mobile"] and profile.opportunity == 30


def test_judgements_are_never_confirmed(db):
    company = new_company(db)
    finish(db, company, "technical", ["old_copyright"])
    assert db.get(SiteProfile, company.id).issue_count == 0
    assert sitechecks.merge_values(sitechecks.current_findings(db, company.id)) == {}


def test_a_failed_run_keeps_earlier_results_and_new_screenshot_replaces_old(db):
    company = new_company(db)
    for data in (b"one", b"two"):
        check = SiteCheck(company_id=company.id, kind="browser", status="running", url=company.website,
                          metrics={}, findings=[])
        db.add(check)
        db.flush()
        sitechecks.store(db, check, Result(score=100, screenshots={"mobile": ("image/jpeg", data)}))
        db.commit()
    shots = (db.query(SiteScreenshot).join(SiteCheck, SiteCheck.id == SiteScreenshot.check_id)
             .filter(SiteCheck.company_id == company.id).all())
    assert [s.data for s in shots] == [b"two"]
    check = SiteCheck(company_id=company.id, kind="browser", status="running", url=company.website,
                      metrics={}, findings=[])
    db.add(check)
    db.flush()
    sitechecks.store(db, check, None, "unknown", "blocked")
    db.commit()
    profile = db.get(SiteProfile, company.id)
    assert profile.browser == 100 and profile.state == "ok"


def test_queue_claim_run_and_auto_limit(db):
    db.query(SiteCheck).delete()
    company = new_company(db)
    assert sitechecks.request_checks(db, company, ["seo"], actor=ACTOR) == 1
    assert sitechecks.request_checks(db, company, ["seo"], actor=ACTOR) == 0
    db.commit()
    check_id = sitechecks.claim(db)
    assert sitechecks.claim(db) is None
    assert sitechecks.run_check(db, check_id, runners={"seo": lambda url, http: Result(score=100)}) == "done"
    other = new_company(db)
    app_settings.save_many(db, {"site_daily_limit": 1, "site_auto_enabled": True})
    db.commit()
    assert sitechecks.enqueue_due(db) == 1
    assert sitechecks.enqueue_due(db) == 0
    assert other.id


def test_social_pages_are_skipped(db):
    company, _ = companies_svc.get_or_create(db, f"Fb {uuid4().hex[:8]}")
    company.website = "https://www.facebook.com/somecafe"
    db.commit()
    with pytest.raises(ValueError, match="not the company's own"):
        sitechecks.request_checks(db, company)


# ------------------------------------------------------------------ outreach

def test_fields_only_when_allowed_and_never_over_typed_text(db):
    company = new_company(db)
    app_settings.save_many(db, {"site_fill_fields": False})
    finish(db, company, "security", ["no_dmarc"])
    db.refresh(company)
    assert "finding_short" not in (company.attributes or {})
    sitechecks.apply_fields(db, company)
    db.commit()
    assert company.attributes["finding_short"] == "missing email protection (DMARC)"
    finish(db, company, "security", [])                 # fixed: the filled text is cleared again
    db.refresh(company)
    assert "finding_short" not in company.attributes
    company.attributes = {"finding_short": "typed by hand"}
    db.commit()
    finish(db, company, "security", ["no_spf"])
    db.refresh(company)
    assert company.attributes == {"finding_short": "typed by hand"}


def test_draft_campaign_and_withdrawal(db):
    company, clean = new_company(db), new_company(db)
    finish(db, company, "security", ["no_dmarc"])
    camp, enrolled, skipped = sitechecks.draft_campaign(db, f"Sites {uuid4().hex[:6]}", [company.id, clean.id], ACTOR)
    db.commit()
    assert camp.status == "draft" and enrolled == 1 and len(skipped) == 1
    e = db.query(Enrollment).filter_by(campaign_id=camp.id).one()
    ctx = merge.context_for(e, "Sam")
    assert ctx["site_finding"] == "your domain has no DMARC record" and "/t/r/" in ctx["site_report_url"]
    assert ctx["site_name"] == company.domain
    finish(db, company, "security", [])
    db.refresh(e)
    assert e.send_flag is False


def test_stale_results_are_not_quoted(db):
    company = new_company(db)
    finish(db, company, "security", ["no_dmarc"], when=utcnow() - timedelta(days=30))
    with pytest.raises(ValueError, match="Nobody could be added"):
        sitechecks.draft_campaign(db, f"Old {uuid4().hex[:6]}", [company.id], ACTOR)
    db.rollback()


def test_report_view_makes_one_task(client, db):
    company = new_company(db)
    finish(db, company, "security", ["no_dmarc"])
    finish(db, company, "technical", ["old_copyright"])
    token = sitechecks.share(db, company).share_token
    db.commit()
    visitor = app.test_client()
    page = visitor.get(f"/t/r/{token}", headers={"User-Agent": "Mozilla/5.0 Safari"})
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "no DMARC record" in html and "copyright" not in html
    visitor.get(f"/t/r/{token}", headers={"User-Agent": "Mozilla/5.0 Safari"})
    visitor.get(f"/t/r/{token}", headers={"User-Agent": "LinkScanner bot"})
    client.get(f"/t/r/{token}", headers={"User-Agent": "Mozilla/5.0 Safari"})          # signed in: not counted
    db.expire_all()
    assert db.get(SiteProfile, company.id).views == 2
    assert db.query(Task).filter_by(company_id=company.id).count() == 1
    assert visitor.get("/t/r/nope").status_code == 404


# ------------------------------------------------------------------ pages, API

def test_pages_and_actions(client, db):
    company = new_company(db)
    finish(db, company, "security", ["no_dmarc"])
    cid = company.id
    assert company.name in client.get("/websites?problem=no_dmarc&sort=mobile").get_data(as_text=True)
    assert "DMARC" in client.get(f"/websites/{cid}").get_data(as_text=True)
    token = csrf(client)
    assert client.post(f"/websites/{cid}/check", data={"csrf_token": token, "kind": "seo"}).status_code == 302
    for action in ("tasks", "check"):
        assert client.post("/websites/actions", data={"csrf_token": token, "ids": cid, "action": action}).status_code == 302
    assert client.post("/websites/check-unchecked", data={"csrf_token": token, "count": 1}).status_code == 302
    r = client.post("/websites/actions", data={"csrf_token": token, "ids": cid, "action": "campaign",
                                               "campaign_name": f"Web {uuid4().hex[:6]}"})
    assert "/campaigns/" in r.headers["Location"]
    assert client.post(f"/websites/{cid}/share", data={"csrf_token": token}).status_code == 302
    assert client.post(f"/websites/{cid}/fields", data={"csrf_token": token}).status_code == 302
    assert client.post("/websites/settings", data={"csrf_token": token, "site_daily_limit": "5",
                                                   "site_recheck_days": "30",
                                                   "site_cta_url": "javascript:alert(1)"}).status_code == 302
    assert app_settings.load(db)["site_cta_url"] != "javascript:alert(1)"
    assert client.get("/websites/999999").status_code == 404


def test_api_and_actions(client, db):
    company = new_company(db)
    finish(db, company, "security", ["no_dmarc"])
    raw, _ = apikeys.create(db, f"sites-{uuid4().hex[:6]}", ["read"])
    db.commit()
    headers = {"Authorization": f"Bearer {raw}"}
    anon = app.test_client()
    body = anon.get(f"/api/v1/websites/{company.id}", headers=headers).get_json()
    assert body["problems"][0]["code"] == "no_dmarc"
    assert anon.get("/api/v1/websites?problem=no_dmarc", headers=headers).get_json()["total"] >= 1
    assert anon.post(f"/api/v1/websites/{company.id}/check", headers=headers, json={}).status_code == 403
    with pytest.raises(ValueError):
        actions.list_website_checks(db, problem="nonsense")
    assert db.get(Company, company.id)


def test_deleting_a_company_removes_its_checks(db):
    company = new_company(db)
    finish(db, company, "security", ["no_dmarc"])
    cid = company.id
    companies_svc.delete(db, company)
    db.commit()
    assert db.query(SiteCheck).filter_by(company_id=cid).count() == 0 and db.get(SiteProfile, cid) is None
