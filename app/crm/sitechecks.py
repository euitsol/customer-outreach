"""Website checks: the queue, storing results, ranking companies, and turning findings into outreach.

Nothing here sends anything. Campaigns are only ever created as drafts.
"""
import secrets
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import and_, exists, func, or_

from app import config, settings as app_settings
from app.clock import utcnow
from app.crm import activities, audit
from app.models import (
    Campaign, CampaignStep, Company, Enrollment, Event, Person, SiteCheck, SiteProfile, SiteScreenshot,
    Task,
)
from app.services import EnrollError, enroll, is_suppressed, steps_of
from app.sitecheck import NotConfigured, Unknown, browser, checks, net, speed
from app.sitecheck.catalog import CATALOG, SEVERITY_POINTS, describe

KINDS = [("speed", "Page speed"), ("seo", "SEO"), ("technical", "Technical"), ("security", "Security & email"),
         ("browser", "On screen")]
KIND_KEYS = [k for k, _ in KINDS]
CONFIRM_AFTER = timedelta(hours=1)          # measurements must be seen again at least this much later
CONFIRM_DELAY = timedelta(hours=6)          # when the automatic second look happens
FRESH_DAYS = 7                              # older results are not quoted in an email
STALE_RUNNING = timedelta(minutes=15)
FIELD_KEYS = ("finding_short", "site_finding", "customer_impact")
# websites that are really a page on somebody else's platform: there is nothing to sell a fix for
NOT_OWN_SITE = ("facebook.com", "instagram.com", "linkedin.com", "twitter.com", "x.com", "tiktok.com", "youtube.com",
                "tripadvisor.", "yelp.", "google.com", "goo.gl", "linktr.ee", "business.site", "booking.com",
                "justeat.", "just-eat.", "deliveroo.", "ubereats.com", "opentable.", "wa.me", "yell.com",
                "goldenpages.ie")


def _queue_filter():
    return SiteCheck.status.in_(("queued", "running"))


def website_of(company):
    return net.normalize_url(company.website or company.domain or "")


def skip_reason(company):
    """Why this company's website should not be checked (None = check it)."""
    url = website_of(company)
    if not url:
        return "No website."
    host = (urlsplit(url).hostname or "").lower()
    if not host or "." not in host:
        return "The website address is not valid."
    for other in NOT_OWN_SITE:
        if (other.endswith(".") and (host.startswith(other) or f".{other}" in host)) or host == other \
                or host.endswith("." + other):
            return f"A page on {host}, not the company's own website."
    if company.size in ("501-1000", "1000+"):
        return "A large company (over 500 staff)."
    return None


def profile_of(session, company):
    p = session.get(SiteProfile, company.id)
    if p is None:
        p = SiteProfile(company_id=company.id, url=website_of(company)[:500], state="pending", issue_count=0,
                        opportunity=0, views=0, finding_codes=[])
        session.add(p)
        session.flush()
    return p


# ---------------------------------------------------------------------- queue

def request_checks(session, company, kinds=None, source="manual", actor=None, user_id=None, force=False):
    """Queue checks for one company. Returns the number queued. No commit."""
    kinds = list(kinds or KIND_KEYS)
    unknown = [k for k in kinds if k not in KIND_KEYS]
    if unknown:
        raise ValueError(f"Unknown check '{unknown[0]}'. Use: {', '.join(KIND_KEYS)}.")
    reason = skip_reason(company)
    profile = profile_of(session, company)
    if reason and not (force and website_of(company)):
        profile.state, profile.note = "excluded", reason
        if source == "manual":
            raise ValueError(f"{company.name}: {reason}")
        return 0
    profile.url = website_of(company)[:500]
    if profile.state == "excluded":
        profile.state, profile.note = "pending", None
    waiting = {c.kind: c for c in session.query(SiteCheck).filter(SiteCheck.company_id == company.id,
                                                                  _queue_filter())}
    added = 0
    for kind in kinds:
        if kind in waiting:
            if source == "manual" and waiting[kind].status == "queued":
                waiting[kind].source, waiting[kind].not_before = "manual", None
            continue
        session.add(SiteCheck(company_id=company.id, kind=kind, status="queued", source=source,
                              url=profile.url, requested_by_id=user_id, metrics={}, findings=[]))
        added += 1
    session.flush()
    if added and actor is not None and source == "manual":
        audit.record(session, actor, "site_check", "company", company.id, {"checks": kinds})
    return added


def enqueue_due(session, now=None):
    """Queue websites never checked, or checked too long ago, up to today's limit. Commits.
    Returns the number of companies queued."""
    s = app_settings.load(session)
    if not s["site_auto_enabled"] or s["site_daily_limit"] <= 0:
        return 0
    now = now or utcnow()
    today = app_settings.to_local(now, s).date().isoformat()
    done = int(app_settings.get_raw(session, "site_auto_count", 0) or 0) \
        if app_settings.get_raw(session, "site_auto_day") == today else 0
    room = s["site_daily_limit"] - done
    if room <= 0 or session.query(SiteCheck.id).filter(SiteCheck.status == "queued",
                                                       SiteCheck.source == "auto").first():
        return 0
    old = now - timedelta(days=max(1, s["site_recheck_days"]))
    has_site = or_(func.coalesce(Company.website, "") != "", func.coalesce(Company.domain, "") != "")
    due = (session.query(Company).outerjoin(SiteProfile, SiteProfile.company_id == Company.id)
           .filter(has_site,
                   or_(SiteProfile.company_id.is_(None),
                       and_(SiteProfile.state != "excluded", SiteProfile.checked_at < old),
                       and_(SiteProfile.state == "pending", SiteProfile.checked_at.is_(None))),
                   ~exists().where(and_(SiteCheck.company_id == Company.id, _queue_filter())))
           .order_by(SiteProfile.checked_at.isnot(None), Company.id))
    kinds = [k for k in KIND_KEYS if _available(k)]
    queued = 0
    for company in due.limit(room * 3):
        if queued >= room:
            break
        queued += bool(request_checks(session, company, kinds, source="auto"))
    if queued < room and speed.configured():
        queued += _backfill_speed(session, room - queued)
    app_settings.put(session, "site_auto_day", today)
    app_settings.put(session, "site_auto_count", done + queued)
    session.commit()
    return queued


def _backfill_speed(session, room):
    """Companies checked while there was no PageSpeed key still need their speed test."""
    had = exists().where(and_(SiteCheck.company_id == SiteProfile.company_id, SiteCheck.kind == "speed",
                              ~func.coalesce(SiteCheck.error, "").like("Add PAGESPEED%")))
    q = (session.query(Company).join(SiteProfile, SiteProfile.company_id == Company.id)
         .filter(SiteProfile.state == "ok", ~had).order_by(Company.id))
    return sum(bool(request_checks(session, c, ["speed"], source="auto")) for c in q.limit(room))


def _available(kind):
    if kind == "speed":
        return speed.configured()
    if kind == "browser":
        return browser.available()
    return True


def claim(session, now=None):
    """Take the next queued check (manual ones first) and mark it running. Commits. Returns its id."""
    now = now or utcnow()
    session.query(SiteCheck).filter(SiteCheck.status == "running", SiteCheck.started_at < now - STALE_RUNNING) \
        .update({SiteCheck.status: "queued"}, synchronize_session=False)
    session.commit()
    kinds = list(KIND_KEYS)
    if not browser.available():
        kinds.remove("browser")             # leave them for the site_checker container
    q = session.query(SiteCheck.id).filter(SiteCheck.status == "queued", SiteCheck.kind.in_(kinds),
                                           or_(SiteCheck.not_before.is_(None), SiteCheck.not_before <= now))
    for (check_id,) in q.order_by(SiteCheck.source != "manual", SiteCheck.id).limit(20):
        won = session.query(SiteCheck).filter(SiteCheck.id == check_id, SiteCheck.status == "queued") \
            .update({SiteCheck.status: "running", SiteCheck.started_at: now}, synchronize_session=False)
        session.commit()
        if won:
            return check_id
    return None


RUNNERS = {"speed": speed.speed, "seo": checks.seo, "technical": checks.technical, "security": checks.security,
           "browser": browser.browser}


def run_check(session, check_id, runners=None):
    """Run one claimed check and store the outcome. Commits."""
    check = session.get(SiteCheck, check_id)
    if check is None:
        return None
    kind, url = check.kind, check.url
    session.commit()                       # no open transaction while the network is slow
    result, status, error = None, "done", None
    http = net.client()
    try:
        result = (runners or RUNNERS)[kind](url, http)
    except (Unknown, NotConfigured) as e:
        status, error = "unknown", str(e)
    except Exception as e:  # noqa: BLE001 - one odd website must not stop the queue
        status, error = "failed", f"{e.__class__.__name__}: {e}"
        print(f"site check {check_id} ({kind} {url}) failed: {error}", flush=True)
    finally:
        http.close()
    check = session.get(SiteCheck, check_id)
    if check is None:                      # the company was deleted meanwhile
        return None
    store(session, check, result, status, error)
    session.commit()
    return check.status


def store(session, check, result, status="done", error=None, now=None):
    """Put a result on its check row, confirm findings, keep screenshots, refresh the profile. No commit."""
    now = now or utcnow()
    # two checks of one company may finish together: take turns, so the profile counts both
    session.query(SiteProfile).filter(SiteProfile.company_id == check.company_id).with_for_update() \
        .populate_existing().first()
    check.status, check.error, check.finished_at = status, (error or None) and error[:500], now
    if result is not None:
        earlier = _last_done(session, check.company_id, check.kind, before=check.id)
        seen = {}
        if earlier is not None:
            seen = {f["code"]: f.get("first_seen") or earlier.finished_at.isoformat() for f in earlier.findings}
        findings = []
        for f in result.findings:
            meta = CATALOG.get(f["code"])
            if meta is None:
                continue
            first = seen.get(f["code"]) or now.isoformat()
            repeated = f["code"] in seen and first <= (now - CONFIRM_AFTER).isoformat()
            findings.append({**f, "first_seen": first,
                             "confirmed": meta["level"] == "fact" or (meta["level"] == "measurement" and repeated)})
        check.findings = findings
        check.score, check.metrics = result.score, result.metrics
        check.final_url = (result.final_url or None) and result.final_url[:500]
        _keep_screenshots(session, check, result.screenshots)
        unconfirmed = any(CATALOG[f["code"]]["level"] == "measurement" and not f["confirmed"] for f in findings)
        waiting = session.query(SiteCheck.id).filter(SiteCheck.company_id == check.company_id,
                                                     SiteCheck.kind == check.kind, SiteCheck.status == "queued")
        if unconfirmed and check.source != "confirm" and not waiting.first():
            session.add(SiteCheck(company_id=check.company_id, kind=check.kind, status="queued", source="confirm",
                                  url=check.url, not_before=now + CONFIRM_DELAY, metrics={}, findings=[]))
    session.flush()
    refresh_profile(session, check.company_id, now=now)


def _keep_screenshots(session, check, shots):
    for screen, (content_type, data) in shots.items():
        older = (session.query(SiteScreenshot.id).join(SiteCheck, SiteCheck.id == SiteScreenshot.check_id)
                 .filter(SiteCheck.company_id == check.company_id, SiteCheck.kind == check.kind,
                         SiteScreenshot.screen == screen))
        ids = [i for (i,) in older]
        if ids:
            session.query(SiteScreenshot).filter(SiteScreenshot.id.in_(ids)).delete(synchronize_session="fetch")
        session.add(SiteScreenshot(check_id=check.id, screen=screen, content_type=content_type[:50], data=data))


def _last_done(session, company_id, kind, before=None):
    q = session.query(SiteCheck).filter(SiteCheck.company_id == company_id, SiteCheck.kind == kind,
                                        SiteCheck.status == "done")
    if before:
        q = q.filter(SiteCheck.id < before)
    return q.order_by(SiteCheck.id.desc()).first()


def latest(session, company_id):
    """{kind: newest finished check (any outcome)}."""
    out = {}
    q = session.query(SiteCheck).filter(SiteCheck.company_id == company_id, SiteCheck.finished_at.isnot(None))
    for c in q.order_by(SiteCheck.id):
        out[c.kind] = c
    return out


def current_findings(session, company_id):
    """Findings of the newest successful check of each kind, worst and most certain first."""
    out = []
    for kind in KIND_KEYS:
        check = _last_done(session, company_id, kind)
        if check is None:
            continue
        for f in check.findings:
            if f["code"] in CATALOG:
                out.append({**describe(f), "checked_at": check.finished_at})
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(out, key=lambda f: (not f["confirmed"], order[f["severity"]], f["code"]))


# ---------------------------------------------------------------------- profile, score, fields

def engagement_points(session, profile):
    """(points, replied): interest the company's people have already shown."""
    types = {t for (t,) in session.query(Event.type).join(Enrollment, Enrollment.id == Event.enrollment_id)
             .join(Person, Person.id == Enrollment.person_id)
             .filter(Person.company_id == profile.company_id).distinct()}
    points = 20 if "clicked" in types else 10 if "opened" in types else 0
    return points + (30 if profile.views else 0), "replied" in types


def refresh_profile(session, company_id, now=None):
    now = now or utcnow()
    company = session.get(Company, company_id)
    if company is None:
        return None
    p = profile_of(session, company)
    newest = latest(session, company_id)
    done = {k: _last_done(session, company_id, k) for k in KIND_KEYS}
    speed_check = done["speed"]
    p.speed_mobile = (speed_check.metrics.get("mobile") or {}).get("score") if speed_check else None
    p.speed_desktop = (speed_check.metrics.get("desktop") or {}).get("score") if speed_check else None
    for kind in ("seo", "technical", "security", "browser"):
        setattr(p, kind, done[kind].score if done[kind] else None)
    if p.state != "excluded":
        if any(done.values()):              # an older good result still stands
            p.state, p.note = "ok", None
        elif newest:
            p.state, p.note = "unknown", (next(iter(newest.values())).error or "")[:300]
    if newest:
        p.checked_at = max(c.finished_at for c in newest.values())
    findings = current_findings(session, company_id)
    confirmed = [f for f in findings if f["confirmed"]]
    p.finding_codes = [f["code"] for f in confirmed]
    p.issue_count = len(confirmed)
    p.opportunity = opportunity(session, p, confirmed)
    session.flush()
    if app_settings.load(session)["site_fill_fields"] or (company.attributes or {}).get("site_fields_auto"):
        apply_fields(session, company, findings)
    withdraw_outdated(session, company_id, {f["code"] for f in findings})
    return p


def opportunity(session, profile, confirmed):
    if profile.state == "excluded" or not confirmed:
        return 0
    problems = min(70, sum(SEVERITY_POINTS[f["severity"]] for f in confirmed))
    interest, replied = engagement_points(session, profile)
    if replied:                     # already talking to us: not a cold opportunity
        return 0
    return min(100, problems + interest)


def merge_values(findings):
    """The three email fields for the most serious confirmed problem ({} when there is none)."""
    for f in findings:
        if f["confirmed"]:
            return {"finding_short": f["short"], "site_finding": f["finding"], "customer_impact": f["impact"]}
    return {}


def apply_fields(session, company, findings=None, actor=None):
    """Write (or clear) the email fields on the company. Only confirmed findings get in. No commit."""
    findings = current_findings(session, company.id) if findings is None else findings
    values = merge_values(findings)
    before = dict(company.attributes or {})
    attrs = {k: v for k, v in before.items() if not (k in FIELD_KEYS and before.get("site_fields_auto"))}
    attrs.pop("site_fields_auto", None)
    if values:
        # never overwrite text a person typed or imported
        if not any(attrs.get(k) for k in FIELD_KEYS):
            attrs.update(values, site_fields_auto=True)
    if attrs != before:
        company.attributes = attrs
        audit.record(session, actor or audit.Actor("system", label="website check"), "update", "company", company.id,
                     {"site_fields": values or "cleared"})
    return values


def withdraw_outdated(session, company_id, current_codes):
    """Stop draft-campaign emails that quote a problem the latest check no longer sees."""
    rows = (session.query(Enrollment).join(Person, Person.id == Enrollment.person_id)
            .filter(Person.company_id == company_id, Enrollment.send_flag == True,  # noqa: E712
                    Enrollment.stage == 0))
    stopped = 0
    for e in rows:
        code = (e.variables or {}).get("site_check_code")
        if code and code not in current_codes:
            e.send_flag = False
            stopped += 1
            audit.record(session, audit.Actor("system", label="website check"), "update", "enrollment", e.id,
                         {"send_flag": False, "reason": f"'{code}' is no longer found on the website"})
    return stopped


# ---------------------------------------------------------------------- queries

SORTS = {
    "opportunity": (SiteProfile.opportunity.desc(), SiteProfile.company_id),
    "mobile": (SiteProfile.speed_mobile.is_(None), SiteProfile.speed_mobile, SiteProfile.company_id),
    "desktop": (SiteProfile.speed_desktop.is_(None), SiteProfile.speed_desktop, SiteProfile.company_id),
    "seo": (SiteProfile.seo.is_(None), SiteProfile.seo, SiteProfile.company_id),
    "technical": (SiteProfile.technical.is_(None), SiteProfile.technical, SiteProfile.company_id),
    "security": (SiteProfile.security.is_(None), SiteProfile.security, SiteProfile.company_id),
    "recent": (SiteProfile.checked_at.is_(None), SiteProfile.checked_at.desc(), SiteProfile.company_id),
    "views": (SiteProfile.views.desc(), SiteProfile.company_id),
}


def list_query(session, term=None, problem=None, state=None, slow_below=None, sort="opportunity"):
    q = session.query(SiteProfile, Company).join(Company, Company.id == SiteProfile.company_id)
    if term:
        like = f"%{term.strip().lower()}%"
        q = q.filter(or_(func.lower(Company.name).like(like), func.lower(func.coalesce(SiteProfile.url, "")).like(like)))
    if state in ("ok", "unknown", "excluded", "pending"):
        q = q.filter(SiteProfile.state == state)
    if problem in CATALOG:
        from sqlalchemy import String, cast
        q = q.filter(cast(SiteProfile.finding_codes, String).like(f'%"{problem}"%'))
    if slow_below:
        q = q.filter(SiteProfile.speed_mobile < int(slow_below))
    return q.order_by(*SORTS.get(sort, SORTS["opportunity"]))


def summary(session):
    has_site = or_(func.coalesce(Company.website, "") != "", func.coalesce(Company.domain, "") != "")
    return {
        "websites": session.query(func.count(Company.id)).filter(has_site).scalar() or 0,
        "checked": session.query(func.count(SiteProfile.company_id))
        .filter(SiteProfile.checked_at.isnot(None)).scalar() or 0,
        "with_problems": session.query(func.count(SiteProfile.company_id))
        .filter(SiteProfile.issue_count > 0).scalar() or 0,
        "queued": session.query(func.count(SiteCheck.id)).filter(SiteCheck.status.in_(("queued", "running")),
                                                                 SiteCheck.source != "confirm").scalar() or 0,
        "speed_ready": speed.configured(),
    }


# ---------------------------------------------------------------------- shareable report

def share(session, company):
    p = profile_of(session, company)
    if not p.share_token:
        p.share_token = secrets.token_urlsafe(18)
        session.flush()
    return p


def report_url(profile):
    base = config.TRACK_BASE_URL          # the public address recipients already see in tracking links
    return f"{base}/t/r/{profile.share_token}"


def record_view(session, profile, now=None):
    """Somebody outside opened the report: count it, and on the first time leave a follow-up task. No commit."""
    now = now or utcnow()
    first = not profile.views
    profile.views = (profile.views or 0) + 1
    profile.last_viewed_at = now
    if first:
        company = profile.company
        person = session.query(Person).filter(Person.company_id == company.id).order_by(Person.id).first()
        title = f"{company.name} opened their website report: follow up"
        if not session.query(Task.id).filter(Task.company_id == company.id, Task.status == "open",
                                             Task.title == title[:300]).first():
            activities.create_task(session, title=title, due_at=now, priority="high", company_id=company.id,
                                   person_id=person.id if person else None,
                                   actor=audit.Actor("system", label="website report"))
        profile.opportunity = min(100, profile.opportunity + 30)
    session.flush()


# ---------------------------------------------------------------------- draft campaigns and tasks

# no person or company names on purpose (imported ones are often wrong): only the website's own address
STEPS = [
    ("Email 1", 0, "Is this meant to happen on {{site_name|your website}}?",
     "Hi there,\n\nI had a look at {{site_name|your website}} and noticed that {{site_finding}}. "
     "That means {{customer_impact}}.\n\nWould you like me to send you the short report?\n\nBest regards"),
    ("Follow-up 1", 72, "Your report for {{site_name|your website}} is ready",
     "Hi there,\n\nHere is what we found on {{site_name|your website}}, with a screenshot:\n{{site_report_url}}\n\n"
     "It is free and there is no obligation. Shall we talk it through?\n\nBest regards"),
]


def site_name(url):
    """The website as people say it: "https://www.acme.ie/menu" -> "acme.ie"."""
    return (urlsplit(net.normalize_url(url)).hostname or "").removeprefix("www.")


def recipients(session, company_id):
    """People of a company who may be emailed."""
    people = (session.query(Person).filter(Person.company_id == company_id, Person.email.isnot(None),
                                           Person.do_not_contact == False)  # noqa: E712
              .order_by(Person.id).all())
    out = []
    for person in people:
        if is_suppressed(session, person.email):
            continue
        revoked = any(c.channel == "email" and c.status == "revoked" for c in person.consents)
        busy = (session.query(Enrollment.id).join(Campaign, Campaign.id == Enrollment.campaign_id)
                .filter(Enrollment.person_id == person.id,
                        or_(Campaign.status == "active", Enrollment.replied == True,  # noqa: E712
                            Enrollment.unsubscribed == True, Enrollment.bounced == True)).first())  # noqa: E712
        if not (revoked or busy):
            out.append(person)
    return out


def draft_campaign(session, name, company_ids, actor, now=None):
    """A DRAFT campaign for companies with a fresh, confirmed problem. Nothing is sent until a person
    starts it. Returns (campaign, enrolled, skipped [(company name, reason)])."""
    now = now or utcnow()
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the campaign a name.")
    if session.query(Campaign).filter(func.lower(Campaign.name) == name.lower()).first():
        raise ValueError("A campaign with that name already exists.")
    if not company_ids:
        raise ValueError("Choose at least one website.")
    camp = Campaign(name=name[:200], description="Website check findings. Read every finding before starting.",
                    channel="email", status="draft", is_active=False)
    session.add(camp)
    session.flush()
    for i, (title, hours, subject, body) in enumerate(STEPS, start=1):
        session.add(CampaignStep(campaign_id=camp.id, position=i, name=title, delay_hours=hours,
                                 subject=subject, body=body))
    session.flush()
    steps = steps_of(session, camp.id)
    enrolled, skipped = 0, []
    for company in session.query(Company).filter(Company.id.in_(company_ids)).order_by(Company.id):
        findings = [f for f in current_findings(session, company.id)
                    if f["confirmed"] and f["checked_at"] >= now - timedelta(days=FRESH_DAYS)]
        if not findings:
            skipped.append((company.name, f"no confirmed problem checked in the last {FRESH_DAYS} days"))
            continue
        people = recipients(session, company.id)
        if not people:
            skipped.append((company.name, "nobody who can be emailed (or already in a running campaign)"))
            continue
        variables = {**merge_values(findings), "site_check_code": findings[0]["code"],
                     "site_name": site_name(website_of(company)), "site_report_url": report_url(share(session, company))}
        try:
            enroll(session, camp, people[0], variables=variables, actor=actor, steps=steps)
            enrolled += 1
        except EnrollError as e:
            skipped.append((company.name, str(e)))
    if not enrolled:
        raise ValueError("Nobody could be added: " + "; ".join(f"{n}: {r}" for n, r in skipped[:5]))
    audit.record(session, actor, "create", "campaign", camp.id,
                 {"name": camp.name, "via": "website checks", "enrolled": enrolled})
    return camp, enrolled, skipped


def follow_up_tasks(session, company_ids, actor, user_id=None):
    """One "call them about their website" task per company that has confirmed problems. No commit."""
    made = 0
    for company in session.query(Company).filter(Company.id.in_(company_ids)):
        findings = [f for f in current_findings(session, company.id) if f["confirmed"]]
        if not findings:
            continue
        title = f"Call {company.name} about their website"[:300]
        if session.query(Task.id).filter(Task.company_id == company.id, Task.status == "open",
                                         Task.title == title).first():
            continue
        activities.create_task(session, title=title, due_at=utcnow(), company_id=company.id, assignee_id=user_id,
                               created_by_id=user_id, actor=actor,
                               notes="\n".join(f"- {f['finding']} ({f['evidence']})" for f in findings[:8]))
        made += 1
    return made
