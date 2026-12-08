import csv
import io
from datetime import timedelta

from flask import Blueprint, Response, render_template, request

from app import reports, settings as app_settings
from app.models import Campaign, Mailbox
from app.views.common import db, form_date, int_arg, paginate, settings_now

bp = Blueprint("reports", __name__)

DEFAULT_DAYS = 30


def _filters(s):
    """Filters from the query string. Without dates the report covers the last 30 days; ?all=1 = all time."""
    today = app_settings.local_today(s)
    start, end = form_date("from", request.args), form_date("to", request.args)
    everything = bool(request.args.get("all")) and not (start or end)
    if not (start or end or everything):
        start, end = today - timedelta(days=DEFAULT_DAYS - 1), today
    if start and end and start > end:
        start, end = end, start
    status = request.args.get("status")
    return {"start": start, "end": end, "campaign_id": int_arg("campaign"), "mailbox_id": int_arg("mailbox"),
            "status": status if status in reports.TYPES else None}


def _presets(s):
    today = app_settings.local_today(s)
    return [("Today", today, today), ("Last 7 days", today - timedelta(days=6), today),
            ("Last 30 days", today - timedelta(days=29), today), ("This month", today.replace(day=1), today)]


def _core(f):
    return {k: f[k] for k in ("start", "end", "campaign_id", "mailbox_id")}


@bp.route("/reports")
def index():
    sess, s = db(), settings_now()
    f = _filters(s)
    return render_template(
        "reports/index.html", f=f, report=reports.build(sess, s, **_core(f)),
        page=paginate(reports.emails_query(sess, s, **f), 50), statuses=reports.STATUSES, presets=_presets(s),
        campaigns=sess.query(Campaign).filter(Campaign.channel != "whatsapp").order_by(Campaign.name).all(),
        mailboxes=sess.query(Mailbox).order_by(Mailbox.name).all())


def _pct(v):
    return "" if v is None else v


@bp.route("/reports/export")
def export():
    """CSV of one part of the report: ?what=mailboxes (default) | campaigns | days | emails."""
    sess, s = db(), settings_now()
    f = _filters(s)
    what = request.args.get("what") or "mailboxes"
    buf = io.StringIO()
    w = csv.writer(buf)
    if what == "emails":
        w.writerow(["time", "status", "recipient", "campaign", "stage", "mailbox", "subject"])
        for r in reports.emails_query(sess, s, **f).limit(50000):
            w.writerow([app_settings.to_local(r.at, s).strftime("%Y-%m-%d %H:%M:%S"), r.type, r.email, r.campaign,
                        r.stage or "", r.mailbox or "", r.subject or ""])
    else:
        what = what if what in ("campaigns", "days") else "mailboxes"
        report = reports.build(sess, s, **_core(f))
        first = {"mailboxes": ["mailbox", "email"], "campaigns": ["campaign"], "days": ["date"]}[what]
        w.writerow(first + ["sent", "failed", "opened", "open %", "clicked", "click %", "replied", "reply %",
                            "bounced", "bounce %", "unsubscribed", "unsubscribe %"])
        for r in report[what]:
            lead = {"mailboxes": [r.get("name"), r.get("email")], "campaigns": [r.get("name")],
                    "days": [r.get("date")]}[what]
            w.writerow(lead + [r["sent"], r["failed"], r["opened"], _pct(r["opened_rate"]), r["clicked"],
                               _pct(r["clicked_rate"]), r["replied"], _pct(r["replied_rate"]), r["bounced"],
                               _pct(r["bounced_rate"]), r["unsubscribed"], _pct(r["unsubscribed_rate"])])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=report-{what}.csv"})
