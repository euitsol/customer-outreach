"""Websites: check results per company, the report, and turning findings into follow-up."""
import re

from flask import Blueprint, Response, abort, redirect, render_template, request, session as flask_session, url_for
from sqlalchemy import func, or_

from app import settings as app_settings
from app.crm import audit, sitechecks
from app.models import Company, SiteCheck, SiteProfile, SiteScreenshot
from app.sitecheck.catalog import CATALOG
from app.views.common import (
    actor, back, current_user, db, err, form_bool, form_ids, get_or_404, int_arg, ok, paginate, settings_now, warn,
)

bp = Blueprint("websites", __name__)
BOTS = re.compile(r"bot|crawl|spider|preview|scan|proofpoint|mimecast|barracuda|curl|wget|python|headless", re.I)


def _uid():
    u = current_user()
    return u.id if u else None


@bp.route("/websites")
def index():
    sess = db()
    args = request.args
    sort = args.get("sort") or "opportunity"
    q = sitechecks.list_query(sess, args.get("q"), args.get("problem"), args.get("state"), int_arg("slow"), sort)
    return render_template("websites/index.html", page=paginate(q), sort=sort, summary=sitechecks.summary(sess),
                           catalog=CATALOG, settings=settings_now())


@bp.route("/websites/actions", methods=["POST"])
def actions():
    """Bulk actions on ticked websites: check again, draft a campaign, create call tasks."""
    sess = db()
    ids = form_ids("ids")
    action = request.form.get("action")
    if not ids:
        warn("Tick at least one website first.")
        return back("websites.index")
    try:
        if action == "check":
            n = 0
            for c in sess.query(Company).filter(Company.id.in_(ids)):
                n += sitechecks.request_checks(sess, c, source="auto", user_id=_uid(), force=True)
            sess.commit()
            ok(f"{n} check(s) queued.")
        elif action == "campaign":
            camp, enrolled, skipped = sitechecks.draft_campaign(sess, request.form.get("campaign_name"), ids, actor())
            sess.commit()
            ok(f"Draft campaign created with {enrolled} recipient(s). Read it before you start it."
               + (f" Skipped {len(skipped)}: " + "; ".join(f"{n}: {r}" for n, r in skipped[:3]) if skipped else ""))
            return redirect(url_for("campaigns.overview", cid=camp.id))
        elif action == "tasks":
            n = sitechecks.follow_up_tasks(sess, ids, actor(), _uid())
            sess.commit()
            ok(f"{n} task(s) created.")
        else:
            abort(400)
    except ValueError as e:
        sess.rollback()
        err(str(e))
    return back("websites.index")


@bp.route("/websites/check-unchecked", methods=["POST"])
def check_unchecked():
    """Queue the next batch of websites that have never been checked."""
    sess = db()
    limit = max(1, min(500, int_arg("count", 25, request.form)))
    q = (sess.query(Company).outerjoin(SiteProfile, SiteProfile.company_id == Company.id)
         .filter(SiteProfile.company_id.is_(None),
                 or_(func.coalesce(Company.website, "") != "", func.coalesce(Company.domain, "") != ""))
         .order_by(Company.id).limit(limit))
    n = 0
    for c in q:
        n += bool(sitechecks.request_checks(sess, c, source="auto", user_id=_uid()))
    sess.commit()
    ok(f"{n} website(s) queued." if n else "Every website has been checked or queued.")
    return back("websites.index")


@bp.route("/websites/settings", methods=["POST"])
def save_settings():
    sess = db()
    cta = (request.form.get("site_cta_url") or "").strip()
    if cta and not cta.lower().startswith(("https://", "http://", "mailto:", "tel:")):
        err("The button link must start with https://, mailto: or tel:")
        return redirect(url_for("websites.index"))
    values = {"site_auto_enabled": form_bool("site_auto_enabled"), "site_fill_fields": form_bool("site_fill_fields"),
              "site_daily_limit": max(0, int_arg("site_daily_limit", 30, request.form)),
              "site_recheck_days": max(1, int_arg("site_recheck_days", 90, request.form)), "site_cta_url": cta}
    app_settings.save_many(sess, values)
    audit.record(sess, actor(), "update", "setting", "website_checks", values)
    sess.commit()
    ok("Website check settings saved.")
    return redirect(url_for("websites.index"))


@bp.route("/websites/<int:company_id>")
def detail(company_id):
    sess = db()
    company = get_or_404(Company, company_id)
    profile = sess.get(SiteProfile, company_id)
    newest = sitechecks.latest(sess, company_id)
    shots = (sess.query(SiteScreenshot, SiteCheck.kind).join(SiteCheck, SiteCheck.id == SiteScreenshot.check_id)
             .filter(SiteCheck.company_id == company_id).order_by(SiteScreenshot.screen.desc()).all())
    queued = sess.query(SiteCheck).filter(SiteCheck.company_id == company_id,
                                          SiteCheck.status.in_(("queued", "running"))).all()
    findings = sitechecks.current_findings(sess, company_id)
    return render_template(
        "websites/detail.html", c=company, profile=profile, newest=newest, kinds=sitechecks.KINDS,
        findings=findings, shots=_pick(shots), queued=queued, skip=sitechecks.skip_reason(company),
        values=sitechecks.merge_values(findings),
        share_url=sitechecks.report_url(profile) if profile and profile.share_token else None)


def _pick(rows):
    """One screenshot per screen; our own browser picture is preferred over Google's thumbnail."""
    out = {}
    for shot, kind in rows:
        if shot.screen not in out or kind == "browser":
            out[shot.screen] = shot
    return [out[k] for k in ("mobile", "desktop") if k in out]


@bp.route("/websites/<int:company_id>/check", methods=["POST"])
def check(company_id):
    sess = db()
    company = get_or_404(Company, company_id)
    kind = request.form.get("kind")
    try:
        n = sitechecks.request_checks(sess, company, [kind] if kind else None, source="manual", actor=actor(),
                                      user_id=_uid(), force=form_bool("force"))
        sess.commit()
        ok(f"{n} check(s) queued. Reload in a minute or two." if n else "Those checks are already queued.")
    except ValueError as e:
        sess.commit()              # keep the "excluded" note
        err(str(e))
    return redirect(url_for("websites.detail", company_id=company_id))


@bp.route("/websites/<int:company_id>/share", methods=["POST"])
def share(company_id):
    sess = db()
    company = get_or_404(Company, company_id)
    sitechecks.share(sess, company)
    audit.record(sess, actor(), "share", "company", company.id, {"report": "website"})
    sess.commit()
    ok("Public report link created.")
    return redirect(url_for("websites.detail", company_id=company_id))


@bp.route("/websites/<int:company_id>/fields", methods=["POST"])
def fields(company_id):
    sess = db()
    company = get_or_404(Company, company_id)
    values = sitechecks.apply_fields(sess, company, actor=actor())
    sess.commit()
    if not values:
        warn("No confirmed problem yet, so nothing was filled in.")
    elif (company.attributes or {}).get("site_fields_auto"):
        ok("Email fields filled: finding_short, site_finding, customer_impact.")
    else:
        warn("This company already has its own finding text, so it was left alone.")
    return redirect(url_for("websites.detail", company_id=company_id))


def _image(shot):
    return Response(shot.data, mimetype=shot.content_type, headers={"Cache-Control": "private, max-age=3600"})


@bp.route("/websites/screenshot/<int:shot_id>")
def screenshot(shot_id):
    return _image(get_or_404(SiteScreenshot, shot_id))


# ------------------------------------------------------------------ public report (no sign-in)

def _shared(token):
    profile = db().query(SiteProfile).filter(SiteProfile.share_token == token).first()
    if profile is None:
        abort(404)
    return profile


@bp.route("/t/r/<token>")
def public_report(token):
    sess = db()
    profile = _shared(token)
    findings = [f for f in sitechecks.current_findings(sess, profile.company_id) if f["confirmed"]]
    shots = (sess.query(SiteScreenshot, SiteCheck.kind).join(SiteCheck, SiteCheck.id == SiteScreenshot.check_id)
             .filter(SiteCheck.company_id == profile.company_id).all())
    agent = request.headers.get("User-Agent", "")
    # link scanners and our own team don't count as the recipient looking
    if request.method == "GET" and agent and not BOTS.search(agent) and not flask_session.get("auth"):
        sitechecks.record_view(sess, profile)
        sess.commit()
    return render_template("websites/public.html", c=profile.company, profile=profile, findings=findings,
                           shots=_pick(shots), cta=settings_now()["site_cta_url"], token=token)


@bp.route("/t/r/<token>/screenshot/<int:shot_id>")
def public_screenshot(token, shot_id):
    profile = _shared(token)
    shot = get_or_404(SiteScreenshot, shot_id)
    check = db().get(SiteCheck, shot.check_id)
    if check.company_id != profile.company_id:
        abort(404)
    return _image(shot)
