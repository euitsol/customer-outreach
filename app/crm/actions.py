"""Use-case functions behind the REST API and the MCP server (Claude).

Each takes a session and an Actor, validates its input, does the work through the service layer,
and returns plain JSON-able data. They raise:
    NotFound         - a referenced record does not exist        (HTTP 404)
    ValueError       - bad input / rule violation                (HTTP 400)
    PermissionError  - the key lacks the needed scope            (HTTP 403)
The caller commits.
"""
import re
import time
from datetime import datetime, timezone

from sqlalchemy import Text, and_, cast, exists, func, or_
from sqlalchemy.orm import selectinload

from app import importer, mailboxes, mailer, merge, settings as app_settings
from app.channels import whatsapp
from app.clock import utcnow
from app.crm import (
    activities as activities_svc, companies as companies_svc, conversations as conv_svc,
    custom_fields as cf_svc, deals as deals_svc, deliverability as deliv_svc, normalize, people as people_svc,
    scheduled as scheduled_svc, serialize as ser,
)
from app.models import (
    Activity, AgentCall, Call, CallScript, Campaign, Company, Conversation, ConversationMessage, Deal, Enrollment, Mailbox, Person, Pipeline, PlannedCall,
    PipelineStage, ScheduledEmail, Tag, Task, person_tags,
)
from app.queries import campaign_summaries, engagement_stats, stage_stats, status_counts
from app.services import (
    EnrollError, campaign_vars, create_default_steps, enroll, is_suppressed, sample_enrollment, set_campaign_status,
    steps_of,
)

MAX_LIMIT = 200


class NotFound(LookupError):
    pass


def _get(session, model, id_, label):
    try:
        obj = session.get(model, int(id_)) if id_ not in (None, "") else None
    except (TypeError, ValueError):
        raise ValueError(f"{label} id must be a number, got {id_!r}.")
    if obj is None:
        raise NotFound(f"{label} {id_} not found.")
    return obj


def _limit(limit):
    try:
        return max(1, min(MAX_LIMIT, int(limit or 25)))
    except (TypeError, ValueError):
        return 25


def _dt(value):
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value
    v = str(value).strip()
    try:
        d = datetime.fromisoformat(v)
        return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d      # stored as naive UTC
    except ValueError:
        v = v.replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(v[:19], fmt)
        except ValueError:
            continue
    raise ValueError(f"'{value}' is not a date/time (use ISO 8601, e.g. 2026-11-03T09:30).")


def require(scopes, needed):
    if needed not in (scopes or []):
        raise PermissionError(f"This API key lacks the '{needed}' scope.")


# ---------------------------------------------------------------------- search

def search(session, query, limit=10):
    q = (query or "").strip()
    if not q:
        raise ValueError("Give something to search for.")
    n = _limit(limit)
    people = people_svc.search_query(session, q).options(selectinload(Person.company)).limit(n).all()
    like = f"%{q.lower()}%"
    companies = (session.query(Company).filter(or_(func.lower(Company.name).like(like),
                                                   func.lower(func.coalesce(Company.domain, "")).like(like)))
                 .limit(n).all())
    deals = session.query(Deal).filter(func.lower(Deal.title).like(like)).limit(n).all()
    return {"people": [ser.person(p) for p in people], "companies": [ser.company(c) for c in companies],
            "deals": [ser.deal(d) for d in deals]}


# ---------------------------------------------------------------------- people

def list_people(session, query=None, lifecycle_stage=None, tag=None, company_id=None, campaign_id=None,
                owner_id=None, limit=25, offset=0):
    q = people_svc.search_query(session, query).options(selectinload(Person.company), selectinload(Person.tags))
    if lifecycle_stage:
        q = q.filter(Person.lifecycle_stage == lifecycle_stage)
    if tag:
        q = q.filter(exists().where(and_(person_tags.c.person_id == Person.id, person_tags.c.tag_id == Tag.id,
                                         Tag.name == tag.strip().lower())))
    if company_id:
        q = q.filter(Person.company_id == int(company_id))
    if campaign_id:
        q = q.filter(exists().where(and_(Enrollment.person_id == Person.id,
                                         Enrollment.campaign_id == int(campaign_id))))
    if owner_id:
        q = q.filter(Person.owner_id == int(owner_id))
    total = q.order_by(None).count()
    rows = q.order_by(Person.id.desc()).limit(_limit(limit)).offset(max(0, int(offset or 0))).all()
    return {"total": total, "people": [ser.person(p) for p in rows]}


def get_person(session, person_id=None, email=None, timeline_limit=25):
    p = people_svc.find_by_email(session, email) if email else None
    if p is None:
        p = _get(session, Person, person_id, "Person")
    out = ser.person(p, detail=True)
    out["open_tasks"] = [ser.task(t) for t in activities_svc.task_query(session, "open", person_id=p.id).limit(20)]
    out["deals"] = [ser.deal(d) for d in session.query(Deal).filter(
        or_(Deal.person_id == p.id, Deal.people.any(Person.id == p.id))).limit(20)]
    out["timeline"] = [{"when": i["when"].isoformat(), "kind": i["kind"], "title": i["title"],
                        "body": (i.get("body") or "")[:1000] or None}
                       for i in people_svc.timeline(session, p, _limit(timeline_limit))]
    return out


def create_person(session, actor, data):
    email = (data.get("email") or "").strip() or None
    if not (email or data.get("phone") or data.get("first_name")):
        raise ValueError("Give at least a name, an email or a phone number.")
    if email and people_svc.find_by_email(session, email):
        raise ValueError(f"{email} already belongs to person {people_svc.find_by_email(session, email).id}.")
    attrs = cf_svc.values_from_api(session, "person", data.get("custom_fields") or {})
    person, _ = people_svc.upsert(
        session, email=email, phone=data.get("phone"), first_name=data.get("first_name"),
        last_name=data.get("last_name"), job_title=data.get("job_title"), company_name=data.get("company"),
        company_website=data.get("company_website"), source=data.get("source") or actor.type,
        lifecycle_stage=data.get("lifecycle_stage"), owner_id=data.get("owner_id"), attributes=attrs, actor=actor)
    if data.get("lifecycle_stage") in people_svc.LIFECYCLE_KEYS:
        person.lifecycle_stage = data["lifecycle_stage"]
    if data.get("lead_status"):
        people_svc.update(session, person, {"lead_status": data["lead_status"]}, actor)
    if data.get("tags"):
        people_svc.add_tags(session, person, data["tags"])
    session.flush()
    return ser.person(person, detail=True)


# ---- many contacts at once (lists Claude or a script brings in)

MAX_BULK = 500
_CONTACT_KEYS = ("name", "first_name", "last_name", "email", "phone", "job_title", "company", "company_website",
                 "domain", "website")


def _contact(row):
    """One row of a bulk call, tidied: strings trimmed, `name` split into first / last, the business's
    address taken from `domain`, `website` or `company_website`."""
    if not isinstance(row, dict):
        raise ValueError("Each contact must be an object with fields such as name, email, phone, company, domain.")
    c = {k: str(row[k]).strip() for k in _CONTACT_KEYS if row.get(k) not in (None, "")}
    if c.get("name") and not (c.get("first_name") or c.get("last_name")):
        first, last = normalize.split_name(c["name"])
        c.update({k: v for k, v in (("first_name", first), ("last_name", last)) if v})
    c["site"] = c.get("company_website") or c.get("website") or c.get("domain")
    return c


def _rows(items, what):
    if not isinstance(items, list) or not items:
        raise ValueError(f"Give a list of {what}.")
    if len(items) > MAX_BULK:
        raise ValueError(f"At most {MAX_BULK} {what} per call; send the rest in another call.")
    return items


def _brief(p):
    return {"id": p.id, "name": p.full_name or None, "email": p.email, "phone": p.phone,
            "job_title": p.job_title, "company": p.company.name if p.company else None,
            "do_not_contact": bool(p.do_not_contact)}


def _people_named(session, c, company=None, limit=5):
    """People whose name is exactly this (any letter case); within `company` when given."""
    first, last = (c.get("first_name") or "").lower(), (c.get("last_name") or "").lower()
    if not (first or last):
        return []
    q = session.query(Person)
    if first:
        q = q.filter(func.lower(func.coalesce(Person.first_name, "")) == first)
    if last:
        q = q.filter(func.lower(func.coalesce(Person.last_name, "")) == last)
    elif company is None:
        return []                                   # a first name alone matches half the database
    if company is not None:
        q = q.filter(Person.company_id == company.id)
    return q.order_by(Person.id).limit(limit).all()


def _match(session, c):
    """Who in the CRM this contact is. Returns (status, matched_on, person, others, company):
    exists (same email or phone, or same name at the same company), possible (same name only) or new."""
    domain = normalize.domain_from_url(c.get("site")) or normalize.company_domain_from_email(c.get("email"))
    company = companies_svc.find(session, c.get("company"), domain) if (c.get("company") or domain) else None
    person = people_svc.find_by_email(session, c["email"]) if c.get("email") else None
    if person is not None:
        return "exists", ["email"], person, [], company or person.company
    person = people_svc.find_by_phone(session, c["phone"]) if c.get("phone") else None
    if person is not None:
        return "exists", ["phone"], person, [], company or person.company
    if company is not None:
        same = _people_named(session, c, company)
        if same:
            return "exists", ["name", "company"], same[0], same[1:], company
    named = _people_named(session, c)
    if named:
        return "possible", ["name"], named[0], named[1:], company
    if company is not None and not (c.get("email") or c.get("phone") or c.get("first_name") or c.get("last_name")):
        return "exists", ["company"], None, [], company          # the row is just a business
    return "new", [], None, [], company


def check_contacts(session, contacts):
    """For each contact say whether it is already in the CRM, matching on email, phone, person name and
    business name / domain. Read-only."""
    results, counts = [], {"exists": 0, "possible": 0, "new": 0, "invalid": 0}
    for i, row in enumerate(_rows(contacts, "contacts"), start=1):
        try:
            c = _contact(row)
            if not any(c.get(k) for k in ("email", "phone", "first_name", "last_name", "company", "site")):
                raise ValueError("Nothing to match on: give a name, email, phone, company or domain.")
        except ValueError as e:
            counts["invalid"] += 1
            results.append({"row": i, "status": "invalid", "reason": str(e)})
            continue
        status, matched_on, person, others, company = _match(session, c)
        counts[status] += 1
        out = {"row": i, "status": status, "matched_on": matched_on,
               "input": {k: v for k, v in c.items() if k != "site" and v}}
        if person is not None:
            out["person"] = _brief(person)
        if others:
            out["other_matches"] = [_brief(p) for p in others]
        if company is not None:
            out["company"] = {"id": company.id, "name": company.name, "domain": company.domain,
                              "people": session.query(func.count(Person.id))
                              .filter(Person.company_id == company.id).scalar() or 0}
        results.append(out)
    return {"total": len(results), **counts, "results": results}


def create_people_bulk(session, actor, people, update_existing=False, tags=None, source=None, dry_run=False):
    """Create many people in one call. A row that is already in the CRM (same email or phone, or the same
    name with nothing else to tell them apart) is skipped, or with `update_existing` gets its empty fields
    filled in (nothing is overwritten). A bad row is reported and the others still go in."""
    results, counts = [], {"created": 0, "updated": 0, "skipped": 0, "errors": 0}

    def done(i, status, person=None, reason=None, c=None):
        counts["errors" if status == "error" else status.replace("would_create", "created")] += 1
        out = {"row": i, "status": status}
        if person is not None:
            out.update(person_id=person.id, name=person.full_name or None, email=person.email)
        elif c:
            out.update(name=" ".join(filter(None, [c.get("first_name"), c.get("last_name")])) or None,
                       email=c.get("email"))
        if reason:
            out["reason"] = reason
        results.append(out)

    for i, row in enumerate(_rows(people, "people"), start=1):
        try:
            c = _contact(row)
            if not (c.get("email") or c.get("phone") or c.get("first_name") or c.get("last_name")):
                raise ValueError("Give at least a name, an email or a phone number.")
            if c.get("email") and not normalize.email(c["email"]):
                raise ValueError(f"'{c['email']}' is not an email address.")
            status, matched_on, existing, _, _ = _match(session, c)
            if existing is not None and matched_on == ["name"]:
                if c.get("email") or c.get("phone"):
                    existing = None             # same name but their own email / phone: a different person
                else:
                    done(i, "skipped", existing,
                         "someone with this name exists; add an email or phone to tell them apart")
                    continue
            if existing is not None and not update_existing:
                done(i, "skipped", existing, f"already in the CRM (same {' and '.join(matched_on)})")
                continue
            if dry_run:
                done(i, "updated" if existing is not None else "would_create", existing, c=c)
                continue
            with session.begin_nested():        # one bad row must not undo the others
                attrs = cf_svc.values_from_api(session, "person", row.get("custom_fields") or {})
                if existing is not None and "name" in matched_on:
                    # known by name at this company: upsert would not find them, so give them the new identities
                    if c.get("email"):
                        if existing.email:
                            people_svc.add_contact_point(session, existing, "email", c["email"])
                        else:
                            people_svc.set_primary_email(session, existing, c["email"])
                    if c.get("phone") and not existing.phone:
                        try:
                            people_svc.set_primary_phone(session, existing, c["phone"])
                        except people_svc.IdentityTaken:
                            pass
                    if c.get("job_title") and not existing.job_title:
                        existing.job_title = c["job_title"]
                    existing.attributes = {**attrs, **(existing.attributes or {})}
                    person, created = existing, False
                else:
                    person, created = people_svc.upsert(
                        session, email=c.get("email"), phone=c.get("phone"), first_name=c.get("first_name"),
                        last_name=c.get("last_name"), job_title=c.get("job_title"), company_name=c.get("company"),
                        company_website=c.get("site"), source=row.get("source") or source or actor.type,
                        lifecycle_stage=row.get("lifecycle_stage"), attributes=attrs, actor=actor)
                if created and row.get("lead_status"):
                    people_svc.update(session, person, {"lead_status": row["lead_status"]}, actor)
                for value in (row.get("tags"), tags):
                    if value:
                        people_svc.add_tags(session, person, value)
                session.flush()
            done(i, "created" if created else "updated", person)
        except (ValueError, LookupError) as e:
            done(i, "error", reason=str(e), c=row if isinstance(row, dict) else None)
    return {"total": len(results), **counts, "dry_run": bool(dry_run), "results": results}


def update_person(session, actor, person_id, data):
    p = _get(session, Person, person_id, "Person")
    payload = {k: data[k] for k in ("first_name", "last_name", "job_title", "email", "phone", "lifecycle_stage",
                                    "lead_status", "source", "owner_id", "do_not_contact", "company_id")
               if k in data}
    if "company" in data:
        payload["company"] = data["company"]
        payload["company_website"] = data.get("company_website")
    if "custom_fields" in data:
        payload["attributes"] = cf_svc.values_from_api(session, "person", data["custom_fields"])
    changes = people_svc.update(session, p, payload, actor)
    if "tags" in data:
        people_svc.set_tags(session, p, data["tags"])
    if data.get("add_tags"):
        people_svc.add_tags(session, p, data["add_tags"])
    if data.get("remove_tags"):
        people_svc.remove_tags(session, p, data["remove_tags"])
    session.flush()
    return {"person": ser.person(p, detail=True), "changed": sorted(changes)}


def delete_person(session, actor, person_id):
    p = _get(session, Person, person_id, "Person")
    people_svc.delete(session, p, actor)
    return {"deleted": int(person_id)}


def merge_people(session, actor, keep_id, other_id):
    keep = _get(session, Person, keep_id, "Person")
    other = _get(session, Person, other_id, "Person")
    people_svc.merge(session, keep, other, actor)
    return ser.person(keep, detail=True)


# ---------------------------------------------------------------------- companies

def list_companies(session, query=None, limit=25, offset=0):
    q = session.query(Company)
    if query:
        like = f"%{query.strip().lower()}%"
        q = q.filter(or_(func.lower(Company.name).like(like), func.lower(func.coalesce(Company.domain, "")).like(like)))
    total = q.count()
    rows = q.order_by(func.lower(Company.name)).limit(_limit(limit)).offset(max(0, int(offset or 0))).all()
    return {"total": total, "companies": [ser.company(c) for c in rows]}


def get_company(session, company_id):
    c = _get(session, Company, company_id, "Company")
    out = ser.company(c, detail=True)
    out["people"] = [ser.person(p) for p in c.people[:100]]
    out["deals"] = [ser.deal(d) for d in session.query(Deal).filter(Deal.company_id == c.id).limit(50)]
    out["recent_activities"] = [ser.activity(a) for a in activities_svc.company_activities(session, c, 20)]
    return out


def create_company(session, actor, data):
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Company name is required.")
    c, created = companies_svc.get_or_create(session, name, data.get("website"), actor=actor)
    if not created:
        raise ValueError(f"Company already exists (id {c.id}).")
    payload = {k: data[k] for k in companies_svc.FIELDS if k in data and k != "name"}
    if "custom_fields" in data:
        payload["attributes"] = cf_svc.values_from_api(session, "company", data["custom_fields"])
    companies_svc.update(session, c, payload, actor)
    if data.get("tags"):
        people_svc.add_tags(session, c, data["tags"])
    return ser.company(c, detail=True)


def update_company(session, actor, company_id, data):
    c = _get(session, Company, company_id, "Company")
    payload = {k: data[k] for k in companies_svc.FIELDS if k in data}
    if "custom_fields" in data:
        payload["attributes"] = cf_svc.values_from_api(session, "company", data["custom_fields"])
    changes = companies_svc.update(session, c, payload, actor)
    if "tags" in data:
        people_svc.set_tags(session, c, data["tags"])
    return {"company": ser.company(c, detail=True), "changed": sorted(changes)}


# ---------------------------------------------------------------------- deals

def list_pipelines(session):
    return [{"id": p.id, "name": p.name, "default": p.is_default,
             "stages": [{"id": s.id, "name": s.name, "kind": s.kind, "probability": s.probability}
                        for s in p.stages]}
            for p in session.query(Pipeline).order_by(Pipeline.position, Pipeline.id)]


def list_deals(session, status=None, pipeline_id=None, person_id=None, company_id=None, query=None, limit=25,
               offset=0):
    q = session.query(Deal).options(selectinload(Deal.company), selectinload(Deal.person), selectinload(Deal.stage))
    if status:
        q = q.filter(Deal.status == status)
    if pipeline_id:
        q = q.filter(Deal.pipeline_id == int(pipeline_id))
    if person_id:
        q = q.filter(or_(Deal.person_id == int(person_id), Deal.people.any(Person.id == int(person_id))))
    if company_id:
        q = q.filter(Deal.company_id == int(company_id))
    if query:
        q = q.filter(func.lower(Deal.title).like(f"%{query.strip().lower()}%"))
    total = q.order_by(None).count()
    rows = q.order_by(Deal.updated_at.desc().nullslast(), Deal.id.desc()).limit(_limit(limit)) \
        .offset(max(0, int(offset or 0))).all()
    pipe = deals_svc.default_pipeline(session)
    summary = deals_svc.summary(session, pipe) if pipe else None
    return {"total": total, "deals": [ser.deal(d) for d in rows],
            "pipeline_summary": {k: [v[0], float(v[1])] if isinstance(v, tuple) else float(v)
                                 for k, v in summary.items()} if summary else None}


def _stage_from(session, pipeline, data):
    if data.get("stage_id"):
        return _get(session, PipelineStage, data["stage_id"], "Stage")
    if data.get("stage"):
        pipeline = pipeline or deals_svc.default_pipeline(session)
        st = next((s for s in pipeline.stages if s.name.lower() == str(data["stage"]).strip().lower()), None)
        if st is None:
            raise ValueError(f"No stage called '{data['stage']}' in pipeline '{pipeline.name}'. "
                             f"Stages: {', '.join(s.name for s in pipeline.stages)}.")
        return st
    return None


def create_deal(session, actor, data):
    pipeline = _get(session, Pipeline, data["pipeline_id"], "Pipeline") if data.get("pipeline_id") else None
    stage = _stage_from(session, pipeline, data)
    person = _get(session, Person, data["person_id"], "Person") if data.get("person_id") else None
    company_id = data.get("company_id") or (person.company_id if person else None)
    d = deals_svc.create(
        session, title=data.get("title"), pipeline_id=(pipeline.id if pipeline else (stage.pipeline_id if stage else None)),
        stage_id=stage.id if stage else None, company_id=company_id, person_id=person.id if person else None,
        owner_id=data.get("owner_id") or actor.user_id, amount=data.get("amount"), currency=data.get("currency"),
        expected_close_date=_dt(data.get("expected_close_date")).date() if data.get("expected_close_date") else None,
        source=data.get("source"), attributes=cf_svc.values_from_api(session, "deal", data.get("custom_fields")),
        actor=actor)
    return ser.deal(d, detail=True)


def update_deal(session, actor, deal_id, data):
    d = _get(session, Deal, deal_id, "Deal")
    payload = {k: data[k] for k in ("title", "amount", "currency", "source", "lost_reason", "owner_id",
                                    "company_id", "person_id") if k in data}
    if "expected_close_date" in data:
        payload["expected_close_date"] = _dt(data["expected_close_date"]).date() if data["expected_close_date"] else None
    if "custom_fields" in data:
        payload["attributes"] = cf_svc.values_from_api(session, "deal", data["custom_fields"])
    stage = _stage_from(session, d.pipeline, data)
    changes = deals_svc.update(session, d, payload, actor)
    if stage is not None:
        deals_svc.move(session, d, stage, data.get("lost_reason"), actor)
    session.flush()
    return {"deal": ser.deal(d, detail=True), "changed": sorted(changes) + (["stage"] if stage is not None else [])}


# ---------------------------------------------------------------------- notes & tasks

def log_activity(session, actor, kind="note", body=None, subject=None, person_id=None, company_id=None,
                 deal_id=None, occurred_at=None):
    for model, id_, label in ((Person, person_id, "Person"), (Company, company_id, "Company"), (Deal, deal_id, "Deal")):
        if id_:
            _get(session, model, id_, label)
    a = activities_svc.log(session, kind=kind, body=body, subject=subject, person_id=person_id,
                           company_id=company_id, deal_id=deal_id, user_id=actor.user_id,
                           occurred_at=_dt(occurred_at), meta={"via": actor.type}, actor=actor)
    return ser.activity(a)


def list_tasks(session, view="open", person_id=None, company_id=None, deal_id=None, limit=50):
    q = activities_svc.task_query(session, view, person_id=person_id, company_id=company_id, deal_id=deal_id)
    return {"tasks": [ser.task(t) for t in q.limit(_limit(limit))]}


def create_task(session, actor, title, due_at=None, priority="normal", notes=None, person_id=None,
                company_id=None, deal_id=None, assignee_id=None):
    t = activities_svc.create_task(session, title=title, due_at=_dt(due_at), priority=priority, notes=notes,
                                   assignee_id=assignee_id or actor.user_id, person_id=person_id,
                                   company_id=company_id, deal_id=deal_id, created_by_id=actor.user_id, actor=actor)
    return ser.task(t)


def update_task(session, actor, task_id, data):
    t = _get(session, Task, task_id, "Task")
    if data.get("status"):
        activities_svc.set_task_status(session, t, data["status"], actor)
    payload = {k: data[k] for k in ("title", "notes", "priority", "assignee_id") if k in data}
    if "due_at" in data:
        payload["due_at"] = _dt(data["due_at"])
    activities_svc.update_task(session, t, payload, actor)
    return ser.task(t)


# ---------------------------------------------------------------------- campaigns

def list_campaigns(session, include_archived=False):
    q = session.query(Campaign)
    if not include_archived:
        q = q.filter(Campaign.status != "archived")
    summaries = campaign_summaries(session)
    return [ser.campaign(c, summaries.get(c.id)) for c in q.order_by(Campaign.id.desc())]


def get_campaign(session, campaign_id, include_bodies=False):
    c = _get(session, Campaign, campaign_id, "Campaign")
    steps = steps_of(session, c.id)
    out = ser.campaign(c)
    out["status_counts"] = status_counts(session, c.id)
    out["engagement"] = engagement_stats(session, c.id)
    out["stages"] = [{"position": r["step"].position, "name": r["step"].name, "subject": r["step"].subject,
                      "delay_hours": r["step"].delay_hours, "wa_template": r["step"].wa_template, "sent": r["sent"], "failed": r["failed"],
                      "waiting": r["waiting"], "opened": r["opened"], "replied": r["replied"]}
                     for r in stage_stats(session, c, steps)]
    if include_bodies:
        for stage, st in zip(out["stages"], steps):
            stage["body"] = st.body
    out["daily_limit"], out["mailbox_ids"] = c.daily_limit, list(c.mailbox_ids or [])
    out["start_at_local"] = _local(session, c.start_at)
    text = " ".join(f"{st.subject or ''} {st.body or ''}" for st in steps)
    out["unknown_merge_fields"] = merge.unknown_vars(text, set(merge.BUILTIN_VARS) | set(campaign_vars(session, c.id)))
    return out


def enroll_in_campaign(session, actor, campaign_id, person_ids=None, emails=None):
    camp = _get(session, Campaign, campaign_id, "Campaign")
    people = []
    for pid in person_ids or []:
        people.append(_get(session, Person, pid, "Person"))
    missing = []
    for e in emails or []:
        p = people_svc.find_by_email(session, e)
        if p is None:
            missing.append(e)
        else:
            people.append(p)
    results = []
    steps = steps_of(session, camp.id)
    for p in people:
        try:
            e, created = enroll(session, camp, p, actor=actor, steps=steps)
            results.append({"person_id": p.id, "enrollment_id": e.id, "status": "enrolled" if created else "already"})
        except EnrollError as ex:
            results.append({"person_id": p.id, "status": "skipped", "reason": str(ex)})
    return {"campaign": camp.name, "campaign_status": camp.status, "results": results,
            "unknown_emails": missing,
            "note": None if camp.status == "active" else "Campaign is not active, so nothing is sent until it is started."}


def import_campaign(session, actor, name, csv_text, mapping=None, dry_run=False):
    """Create (or fill) a draft campaign from CSV text, exactly like the Import page: people are upserted
    by email and enrolled, and per-person stage subject / body / date columns become overrides.
    `mapping` maps a column header to an import target (e.g. {"Website": "company_website"}) on top of the
    automatic guess. Nothing is sent: the campaign stays a draft until `set_campaign_state`."""
    from app.crm import audit
    name = (name or "").strip()
    if not name:
        raise ValueError("name is required.")
    if not (csv_text or "").strip():
        raise ValueError("csv is required: the text of the CSV file, header row included.")
    headers, rows = importer.read_table("import.csv", csv_text.encode("utf-8"))
    columns = importer.guess_mapping(headers)
    valid = {k for k, _ in importer.BASE_TARGETS + importer.step_targets(3)}
    for header, target in (mapping or {}).items():
        if header not in headers:
            raise ValueError(f"mapping: there is no column called '{header}'.")
        if target not in valid:
            raise ValueError(f"mapping: '{target}' is not an import target.")
        columns[headers.index(header)] = target
    if "email" not in columns:
        raise ValueError("No column maps to Email.")
    parsed, errors = importer.parse_rows(rows, headers, columns)
    camp = session.query(Campaign).filter(func.lower(Campaign.name) == name.lower()).first()
    created = camp is None
    if created:
        camp = Campaign(name=name, status="draft", is_active=False)
    plan, stats = importer.analyse(session, parsed, camp)
    result = {"campaign": name, "new_campaign": created, "stats": stats, "rows": len(rows),
              "errors": errors[:100], "error_count": len(errors),
              "mapping": {h: columns[i] for i, h in enumerate(headers) if columns[i] != "ignore"}}
    if dry_run:
        return dict(result, dry_run=True)
    if not plan:
        raise ValueError("Nothing to import with these settings.")
    if created:
        session.add(camp)
        session.flush()
        create_default_steps(session, camp)
        audit.record(session, actor, "create", "campaign", camp.id, {"name": name, "via": "import"})
    n_new, n_upd, locked = importer.apply_plan(session, camp, plan, app_settings.load(session))
    audit.record(session, actor, "import", "campaign", camp.id, {"created": n_new, "updated": n_upd})
    return dict(result, dry_run=False, created=n_new, updated=n_upd, locked=locked, campaign_id=camp.id,
                campaign_status=camp.status)


def _stage_template(channel, value, position):
    """The Twilio Content SID of a WhatsApp stage (a template name is looked up); None for an email stage."""
    if channel != "whatsapp":
        return None
    sid = (value or "").strip()
    if sid and not sid.startswith("HX"):
        sid = resolve_template_sid(sid)
    if not (sid and sid.startswith("HX")):
        raise ValueError(f"Stage {position}: a WhatsApp stage needs a Twilio Content SID starting with HX.")
    return sid


def _stage_delay(delay_days, delay_hours):
    try:
        hours = int(delay_hours if delay_hours is not None else (delay_days or 0) * 24)
    except (TypeError, ValueError):
        raise ValueError("delay_days / delay_hours must be numbers.")
    if hours < 0:
        raise ValueError("The delay can't be negative.")
    return hours


def _set_campaign_options(session, camp, daily_limit=None, start_at=None, mailbox_ids=None):
    """Only the options given change. start_at="now" and daily_limit=0 clear the value."""
    if daily_limit is not None:
        camp.daily_limit = int(daily_limit) or None
    if start_at is not None:
        camp.start_at = None if str(start_at).strip().lower() == "now" else _dt(start_at)
    if mailbox_ids is not None:
        unknown = set(mailbox_ids) - {m.id for m in mailboxes.usable(session)}
        if unknown:
            raise ValueError(f"Not an active mailbox: {', '.join(map(str, sorted(unknown)))} (see list_mailboxes).")
        camp.mailbox_ids = sorted(set(mailbox_ids))


def create_campaign(session, actor, name, channel="email", description=None, daily_limit=None, steps=None,
                    start_at=None, mailbox_ids=None):
    """Create a draft campaign with its stages. `steps`: [{name, delay_hours | delay_days, subject, body,
    wa_template}]. A WhatsApp stage needs a Twilio Content SID (HX...) and keeps its template values in `body`."""
    from app.crm import audit
    from app.models import CampaignStep
    name = (name or "").strip()
    if not name:
        raise ValueError("name is required.")
    if channel not in ("email", "whatsapp"):
        raise ValueError("channel must be email or whatsapp.")
    if session.query(Campaign).filter(func.lower(Campaign.name) == name.lower()).first():
        raise ValueError("A campaign with that name already exists.")
    camp = Campaign(name=name, description=(description or "").strip() or None, channel=channel,
                    status="draft", is_active=False)
    _set_campaign_options(session, camp, daily_limit, start_at, mailbox_ids)
    session.add(camp)
    session.flush()
    if not steps:
        create_default_steps(session, camp)
    for i, st in enumerate(steps or [], start=1):
        session.add(CampaignStep(campaign_id=camp.id, position=i, name=(st.get("name") or f"Stage {i}")[:200],
                                 subject=(st.get("subject") or None), body=(st.get("body") or None),
                                 delay_hours=_stage_delay(st.get("delay_days"), st.get("delay_hours")),
                                 wa_template=_stage_template(channel, st.get("wa_template"), i)))
    session.flush()
    audit.record(session, actor, "create", "campaign", camp.id, {"name": name, "channel": channel, "via": "api"})
    return get_campaign(session, camp.id)


def campaign_edit_scope(session, campaign_id):
    """Changing a running campaign changes what real people receive, so it needs `send`; otherwise `write`."""
    return "send" if _get(session, Campaign, campaign_id, "Campaign").status == "active" else "write"


def update_campaign(session, actor, campaign_id, name=None, description=None, daily_limit=None, start_at=None,
                    mailbox_ids=None):
    """Change a campaign's settings; only the fields given change."""
    from app.crm import audit
    from app.services import recompute_campaign
    camp = _get(session, Campaign, campaign_id, "Campaign")
    fields = ("name", "description", "daily_limit", "start_at", "mailbox_ids")
    before = audit.diff(camp, fields)
    if name is not None:
        name = name.strip()
        if not name:
            raise ValueError("name is required.")
        if session.query(Campaign).filter(func.lower(Campaign.name) == name.lower(), Campaign.id != camp.id).first():
            raise ValueError("A campaign with that name already exists.")
        camp.name = name
    if description is not None:
        camp.description = description.strip() or None
    _set_campaign_options(session, camp, daily_limit, start_at, mailbox_ids)
    session.flush()
    if start_at is not None:
        recompute_campaign(session, camp)
    audit.record(session, actor, "update", "campaign", camp.id, audit.changes(before, audit.diff(camp, fields)))
    return get_campaign(session, camp.id)


def save_campaign_stage(session, actor, campaign_id, stage=None, subject=None, body=None, delay_days=None,
                        delay_hours=None, name=None, wa_template=None):
    """Add a follow-up at the end of the sequence, or (with `stage`) change that stage. Only the fields given
    change; people who already received the stage are not emailed again."""
    from app.crm import audit
    from app.models import CampaignStep
    from app.services import MAX_STAGES, recompute_campaign
    camp = _get(session, Campaign, campaign_id, "Campaign")
    steps = steps_of(session, camp.id)
    has_delay = delay_days is not None or delay_hours is not None
    if stage is None:
        if len(steps) >= MAX_STAGES:
            raise ValueError(f"A campaign can have at most {MAX_STAGES} stages.")
        if camp.channel != "whatsapp" and not (body or "").strip():
            raise ValueError("body is required for a new stage.")
        if steps and not has_delay:
            raise ValueError("Give delay_days or delay_hours: the wait after the previous stage.")
        n = len(steps) + 1
        st = CampaignStep(campaign_id=camp.id, position=n, name="Email 1" if n == 1 else f"Follow-up {n - 1}",
                          wa_template=_stage_template(camp.channel, wa_template, n))
        session.add(st)
    else:
        st = next((x for x in steps if x.position == stage), None)
        if st is None:
            raise NotFound(f"Stage {stage} not found: this campaign has {len(steps)} stage(s).")
        if wa_template is not None:
            st.wa_template = _stage_template(camp.channel, wa_template, stage)
    if name is not None:
        st.name = name.strip()[:200] or f"Stage {st.position}"
    if subject is not None:
        st.subject = subject.strip() or None
    if body is not None:
        st.body = body.rstrip() or None
    if has_delay:
        st.delay_hours = _stage_delay(delay_days, delay_hours)
    session.flush()
    session.expire(camp, ["steps"])
    if stage is None or has_delay:
        recompute_campaign(session, camp)
    audit.record(session, actor, "create" if stage is None else "update", "campaign_stage", st.id,
                 {"campaign_id": camp.id, "stage": st.position})
    return get_campaign(session, camp.id)


def set_campaign_state(session, actor, campaign_id, status):
    from app.crm import audit
    camp = _get(session, Campaign, campaign_id, "Campaign")
    if status not in ("active", "paused", "archived"):
        raise ValueError("status must be active, paused or archived.")
    if status == "active" and not steps_of(session, camp.id):
        raise ValueError("Add at least one stage before starting.")
    if status == "active" and camp.channel == "whatsapp":
        if not whatsapp.configured():
            raise ValueError("WhatsApp isn't connected (TWILIO_* settings).")
        if any(not (x.wa_template or "").strip() for x in steps_of(session, camp.id)):
            raise ValueError("Every WhatsApp stage needs a Twilio Content SID before the campaign can start.")
    old = camp.status
    set_campaign_status(camp, status)
    if status == "active":
        from app.services import recompute_campaign
        recompute_campaign(session, camp)
    audit.record(session, actor, "status", "campaign", camp.id, {"status": [old, status]})
    return ser.campaign(camp)


# ---------------------------------------------------------------------- conversations

def list_conversations(session, status="open", channel=None, person_id=None, limit=25):
    q = conv_svc.inbox_query(session, status, channel).options(selectinload(Conversation.person))
    if person_id:
        q = q.filter(Conversation.person_id == int(person_id))
    return {"conversations": [ser.conversation(c) for c in q.limit(_limit(limit))]}


def get_conversation(session, conversation_id, limit=50, mark_read=False):
    c = _get(session, Conversation, conversation_id, "Conversation")
    msgs = (session.query(ConversationMessage).filter(ConversationMessage.conversation_id == c.id)
            .options(selectinload(ConversationMessage.sequence_message))
            .order_by(ConversationMessage.id.desc()).limit(_limit(limit)).all())[::-1]
    if mark_read:
        conv_svc.mark_read(c)
    out = ser.conversation(c, msgs)
    if c.channel == "whatsapp":
        out["whatsapp_window_open"] = conv_svc.whatsapp_window_open(c)
    return out


def list_mailboxes(session):
    """Sending mailboxes (never their passwords) and how many emails each sent today."""
    s = app_settings.load(session)
    counts = mailboxes.sent_today(session, s)
    return [mailboxes.public(m, counts, s) for m in session.query(Mailbox).order_by(Mailbox.from_env.desc(), Mailbox.id)]


def send_message(session, actor, person_id, channel, body=None, subject=None, conversation_id=None,
                 template=None, template_language="en_US", template_params=None, mailbox_id=None):
    p = _get(session, Person, person_id, "Person")
    conv = _get(session, Conversation, conversation_id, "Conversation") if conversation_id else None
    mailbox_id = _mailbox_id(mailbox_id)
    try:
        m = conv_svc.send(session, p, channel, body, subject=subject, conversation=conv, actor=actor,
                          template=template, template_language=template_language,
                          template_params=template_params, settings=app_settings.load(session),
                          mailbox_id=mailbox_id)
    except conv_svc.SendBlocked as e:
        raise ValueError(str(e))
    except (mailer.SendError, whatsapp.WhatsAppError) as e:
        session.commit()                      # keep the failed attempt in the thread
        raise ValueError(f"Delivery failed: {e}")
    return {"sent": True, "conversation_id": m.conversation_id, "message": ser.conversation_message(m)}


# ---------------------------------------------------------------------- emails with a send time, test emails

def _local(session, dt):
    """A UTC time in the CRM's timezone, to read back to the user."""
    if dt is None:
        return None
    s = app_settings.load(session)
    return f"{app_settings.to_local(dt, s):%a %d %b %Y, %H:%M} ({s['timezone']})"


def _mailbox_id(value):
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        raise ValueError("mailbox_id must be the number of a mailbox (see list_mailboxes).")


def _scheduled_view(session, r, include_body=False):
    out = {"id": r.id, "person": {"id": r.person.id, "name": r.person.display_name, "email": r.person.email},
           "subject": r.subject or "(reply in the current thread)", "status": r.status,
           "send_at": r.send_at.isoformat(), "send_at_local": _local(session, r.send_at),
           "only_if_no_reply": r.only_if_no_reply, "mailbox_id": r.mailbox_id, "designed_html": mailer.is_html(r.body),
           "sent_at": r.sent_at.isoformat() if r.sent_at else None, "error": r.error, "created_by": r.created_by}
    out["body" if include_body else "preview"] = r.body if include_body else mailer.readable(r.body)[:200]
    return out


def schedule_email(session, actor, person_id, send_at, body, only_if_no_reply, subject=None, mailbox_id=None):
    p = _get(session, Person, person_id, "Person")
    row = scheduled_svc.create(session, p, body=body, send_at=_dt(send_at), only_if_no_reply=only_if_no_reply,
                               subject=subject, mailbox_id=_mailbox_id(mailbox_id), actor=actor)
    return _scheduled_view(session, row)


def list_scheduled_emails(session, status="scheduled", person_id=None, include_body=False, limit=50):
    q = scheduled_svc.query(session, status, person_id)
    return {"total": q.count(), "now": utcnow().isoformat(timespec="minutes"),
            "emails": [_scheduled_view(session, r, include_body) for r in q.limit(_limit(limit))]}


def update_scheduled_email(session, actor, scheduled_id, send_at=None, subject=None, body=None, only_if_no_reply=None,
                           mailbox_id=None):
    row = _get(session, ScheduledEmail, scheduled_id, "Scheduled email")
    scheduled_svc.update(session, row, send_at=_dt(send_at), subject=subject, body=body,
                         only_if_no_reply=only_if_no_reply, mailbox_id=_mailbox_id(mailbox_id), actor=actor)
    return _scheduled_view(session, row)


def cancel_scheduled_email(session, actor, scheduled_id):
    row = _get(session, ScheduledEmail, scheduled_id, "Scheduled email")
    return _scheduled_view(session, scheduled_svc.cancel(session, row, actor=actor))


def send_test_email(session, actor, to_email, campaign_id=None, stage=1, subject=None, body=None, mailbox_id=None):
    """Email a campaign stage, or a one-to-one text, to an address of the user's own to check how it looks."""
    from app import sender
    from app.crm import audit
    to = normalize.email(to_email)
    if not to:
        raise ValueError(f"'{to_email}' is not an email address.")
    if is_suppressed(session, to):
        raise ValueError(f"{to} is on the do-not-contact list.")
    s = app_settings.load(session)
    try:
        if campaign_id:
            camp = _get(session, Campaign, campaign_id, "Campaign")
            if camp.channel == "whatsapp":
                raise ValueError("This is a WhatsApp campaign: test emails are for email campaigns.")
            steps = steps_of(session, camp.id)
            step = next((x for x in steps if x.position == stage), None)
            if step is None or not (step.body or "").strip():
                raise ValueError(f"Stage {stage} has no text yet.")
            first = session.query(Enrollment.id).filter_by(campaign_id=camp.id).order_by(Enrollment.id).first()
            sample = sample_enrollment(session, camp.id, first[0] if first else None)
            sender.send_test(session, step, steps, camp, sample, to, s)
            filled_with = sample.person.display_name
        else:
            if not (subject or "").strip() or not (body or "").strip():
                raise ValueError("Give campaign_id (and stage), or a subject and a body.")
            conv_svc.send_test(session, to, subject.strip(), body, settings=s, mailbox_id=_mailbox_id(mailbox_id))
            filled_with = None
    except mailer.SendError as e:
        raise ValueError(f"Delivery failed: {e}")
    audit.record(session, actor, "send_test", "campaign" if campaign_id else "email", campaign_id, {"to": to})
    return {"sent": True, "to": to, "merge_fields_filled_with": filled_with}


# ---------------------------------------------------------------------- deliverability

def _email_to_check(session, campaign_id, stage, scheduled_id, subject, body, mailbox_id):
    try:
        return deliv_svc.load_email(session, app_settings.load(session), campaign_id=campaign_id, stage=stage,
                                    scheduled_id=scheduled_id, subject=subject, body=body,
                                    mailbox_id=_mailbox_id(mailbox_id))
    except deliv_svc.NotFound as e:
        raise NotFound(str(e))


def check_deliverability(session, campaign_id=None, stage=1, scheduled_id=None, subject=None, body=None, mailbox_id=None):
    """Sending domain (SPF, DKIM, DMARC, bounces) and content of one email. Nothing is sent."""
    return deliv_svc.check(session, _email_to_check(session, campaign_id, stage, scheduled_id, subject, body, mailbox_id))


def send_inbox_test(session, actor, campaign_id=None, stage=1, scheduled_id=None, subject=None, body=None,
                    mailbox_id=None, to_mailbox_ids=None):
    """Send the email to our own mailboxes to see where it lands."""
    mail = _email_to_check(session, campaign_id, stage, scheduled_id, subject, body, mailbox_id)
    token = deliv_svc.start(session, mail, to_mailbox_ids, actor)
    return {"test_id": token, "email": mail["label"], "from": mail["mailbox"].email,
            "next": "Call get_inbox_test with this test_id in about 20 seconds."}


def get_inbox_test(session, test_id, wait_seconds=25):
    """Where the test emails landed; waits a little while some are still on their way."""
    end = time.monotonic() + wait_seconds
    while True:
        try:
            out = deliv_svc.result(session, test_id)
        except deliv_svc.NotFound as e:
            raise NotFound(str(e))
        if not out["waiting"] or time.monotonic() + 5 > end:
            return out
        session.rollback()                    # don't hold a database transaction while waiting
        time.sleep(5)


# ---------------------------------------------------------------------- phone calls on which Claude talks

def _script_view(s):
    return {"id": s.id, "name": s.name, "caller_company": s.caller_company, "goal": s.goal, "opening": s.opening,
            "talking_points": s.talking_points, "questions": s.questions, "objections": s.objections,
            "never_say": s.never_say, "voice": s.voice, "language": s.language, "max_minutes": s.max_minutes,
            "email_after": s.email_after, "prompts": dict(s.prompts or {})}


def list_call_scripts(session, include_prompts=False):
    from app.crm import call_prompts, claude_calls
    rows = session.query(CallScript).order_by(CallScript.name).all()
    out = {"scripts": [_script_view(s) for s in rows], "own_phones": claude_calls.own_phones(session)}
    if include_prompts:
        out["built_in_prompts"] = {p.key: {"title": p.title, "hint": p.hint, "text": p.text, "fields": list(p.fields)}
                                   for p in call_prompts.PROMPTS.values()}
    return out


def save_call_script(session, actor, script_id=None, **fields):
    """Create a script, or change the given fields of one."""
    from app.crm import call_agent, call_prompts
    script = _get(session, CallScript, script_id, "Call script") if script_id else None
    if fields.get("prompts") is not None:                 # change the given texts, keep the script's others
        fields["prompts"] = {**((script.prompts if script is not None else None) or {}), **fields["prompts"]}
    names = (*call_agent.TEXT_FIELDS, "voice", "language", "max_minutes", "email_after")
    data = {k: getattr(script, k) for k in names} if script is not None else {"email_after": True}
    data.update({k: v for k, v in fields.items() if v is not None})
    script = call_agent.save_script(session, data, script=script, actor=actor)
    return {**_script_view(script), "warnings": call_prompts.warnings(script.prompts)}


def delete_call_script(session, actor, script_id):
    from app.crm import call_agent
    script = _get(session, CallScript, script_id, "Call script")
    call_agent.delete_script(session, script, actor)
    return {"deleted": script_id, "note": "Conversations held with it stay; its planned calls are gone."}


def _conversation_view(session, r):
    kind = "claude_call" if r.by_claude else "agent_call" if r.call_id else "browser_test"
    person = r.call.person if r.call else None
    return {"id": r.id, "kind": kind, "script": {"id": r.script.id, "name": r.script.name} if r.script else None,
            "person": {"id": person.id, "name": person.display_name} if person else None,
            "phone": r.call.to_number if r.call else None,
            "company": {"id": r.company.id, "name": r.company.name} if r.company else None, "status": r.status,
            "outcome": r.outcome, "summary": r.summary, "error": r.error, "seconds": r.seconds, "reply_wait_ms": r.reply_ms,
            "at": r.created_at.isoformat(), "at_local": _local(session, r.created_at)}


def list_ai_conversations(session, script_id=None, person_id=None, outcome=None, kind=None, query=None, limit=25, offset=0):
    """What the AI agent and Claude said on calls and in tests, newest first."""
    q = session.query(AgentCall).outerjoin(Call, Call.id == AgentCall.call_id)
    if script_id:
        q = q.filter(AgentCall.script_id == int(script_id))
    if person_id:
        q = q.filter(Call.person_id == int(person_id))
    if outcome:
        q = q.filter(AgentCall.outcome == outcome)
    kinds = {"browser_test": AgentCall.call_id.is_(None), "claude_call": and_(AgentCall.call_id.isnot(None), AgentCall.ticket_hash == ""),
             "agent_call": and_(AgentCall.call_id.isnot(None), AgentCall.ticket_hash != "")}
    if kind:
        if kind not in kinds:
            raise ValueError(f"kind must be one of: {', '.join(kinds)}.")
        q = q.filter(kinds[kind])
    if (query or "").strip():
        like = f"%{query.strip().lower()}%"
        q = q.filter(or_(func.lower(func.coalesce(AgentCall.summary, "")).like(like),
                         func.lower(cast(AgentCall.transcript, Text)).like(like)))
    total = q.count()
    rows = q.order_by(AgentCall.id.desc()).limit(_limit(limit)).offset(max(0, int(offset or 0))).all()
    return {"total": total, "conversations": [_conversation_view(session, r) for r in rows]}


def get_ai_conversation(session, conversation_id, include_brief=False):
    r = _get(session, AgentCall, conversation_id, "Conversation")
    out = {**_conversation_view(session, r), "transcript": list(r.transcript or []),
           "actions": [{"name": a["name"], "args": a["args"], "what_happened": a["text"]} for a in r.actions or []]}
    if include_brief:
        out["brief"] = r.brief
    return out


def _planned_view(session, r):
    from app.crm import claude_calls
    there = claude_calls.where(r.person, at=r.call_at, hours=claude_calls.hours(session)) if r.person else {}
    return {"id": r.id, "person": {"id": r.person.id, "name": r.person.display_name} if r.person else None,
            "their_place": there.get("place"), "their_time": there.get("time"), "own_phone": r.own_phone, "script": {"id": r.script.id, "name": r.script.name}, "status": r.status, "note": r.note,
            "call_at": r.call_at.isoformat(), "call_at_local": _local(session, r.call_at), "created_by": r.created_by,
            "conversation_id": r.agent_call_id, "outcome": r.agent_call.outcome if r.agent_call else None}


def plan_ai_calls(session, actor, script_id, person_ids=None, call_at=None, own_phone=None, company_id=None):
    from app.crm import planned_calls
    script = _get(session, CallScript, script_id, "Call script")
    people = [_get(session, Person, i, "Person") for i in person_ids or []]
    company = _get(session, Company, company_id, "Company") if company_id else None
    rows = planned_calls.create(session, script, people, own_phone=own_phone, company=company, call_at=_dt(call_at), actor=actor)
    return {"planned": [_planned_view(session, r) for r in rows],
            "note": "Called one after the other. A website without a report is checked first. status `waiting`: not called until "
                    "they agreed; the user asks them and records the yes in the panel. See list_planned_calls."}


def list_planned_calls(session, status="planned", limit=50):
    from app.crm import planned_calls
    q = planned_calls.query(session, status)
    return {"total": q.count(), "calls": [_planned_view(session, r) for r in q.limit(_limit(limit))]}


def cancel_planned_call(session, actor, planned_call_id):
    from app.crm import planned_calls
    return _planned_view(session, planned_calls.cancel(session, _get(session, PlannedCall, planned_call_id, "Planned call"), actor))


def reschedule_planned_call(session, actor, planned_call_id, call_at):
    from app.crm import planned_calls
    row = _get(session, PlannedCall, planned_call_id, "Planned call")
    return _planned_view(session, planned_calls.reschedule(session, row, _dt(call_at), actor))


def _ai_call(fn, *args, **kwargs):
    from app.crm import claude_calls
    try:
        return getattr(claude_calls, fn)(*args, **kwargs)
    except claude_calls.NotFound as e:
        raise NotFound(str(e)) from None


def start_ai_call(session, actor, script_id, person_id=None, own_phone=None, opening=None, company_id=None,
                  without_report=False):
    """Ring somebody and let Claude talk. What to say and what never to say comes back as `brief`."""
    script = _get(session, CallScript, script_id, "Call script")
    person = _get(session, Person, person_id, "Person") if person_id else None
    company = _get(session, Company, company_id, "Company") if company_id else None
    if person is not None:
        _ai_call("check_agreed", session, person)
    from app.crm import call_agent
    if not without_report and not call_agent.website_ready(session, person.company if person else company, actor):
        return {"state": "checking_website", "next": "Nobody was called yet: their website has no report, so it is being checked "
                                                     "now. Call start_ai_call again in about a minute (without_report=true: call "
                                                     "without it)."}
    row = _ai_call("start", session, script, person=person, own_phone=own_phone, opening=opening, company=company,
                   actor=actor)
    return {"ai_call_id": row.id, "state": "ringing", "calling": row.call.to_number, "max_minutes": row.max_minutes,
            "already_said": row.transcript[0]["text"], "brief": row.brief,
            "next": "Call ai_call_turn without `say` now: it waits until they pick up and answer the opening."}


def say_on_ai_call(session, actor, ai_call_id, text):
    from app.crm import claude_calls
    return claude_calls.state(_ai_call("say", session, ai_call_id, text))


def wait_on_ai_call(session, actor, ai_call_id, wait_seconds=20):
    """Until it is Claude's turn or the call is over; at most 25 seconds, then the caller asks again."""
    from app.crm import claude_calls
    until = time.monotonic() + min(max(int(wait_seconds or 0), 0), 25)
    while True:
        row = _ai_call("_get", session, ai_call_id)
        if row.turn in ("agent", "over") or time.monotonic() >= until:
            return claude_calls.state(row)
        session.rollback()                    # end the read, so the next one sees what Twilio reported
        time.sleep(0.3)


def end_ai_call(session, actor, ai_call_id, outcome, summary, goodbye=None):
    row = _ai_call("end", session, ai_call_id, goodbye, outcome, summary, actor=actor)
    return {"ai_call_id": row.id, "state": "over", "outcome": row.outcome, "summary": row.summary,
            "person_id": row.call.person_id, "transcript": list(row.transcript)}


# ---------------------------------------------------------------------- WhatsApp templates (Twilio)

_TEMPLATE_NAME = re.compile(r"^[a-z0-9_]{1,200}$")


def list_whatsapp_templates(session, status=None):
    """Twilio WhatsApp templates with their approval status. `status` filters (approved, pending, rejected...)."""
    try:
        rows = whatsapp.list_templates(status)
    except whatsapp.WhatsAppError as e:
        raise ValueError(str(e))
    return {"count": len(rows), "templates": rows}


def create_whatsapp_template(session, actor, name, body, language="en", variable_examples=None):
    """Create an (unsubmitted) Twilio text template. Use {{1}}, {{2}}... in `body`, one example per variable."""
    from app.crm import audit
    name, body = (name or "").strip(), (body or "").strip()
    if not _TEMPLATE_NAME.match(name):
        raise ValueError("name must use only lowercase letters, numbers and underscores (e.g. generic_follow_up).")
    if not body:
        raise ValueError("body is required.")
    examples = [str(v).strip() for v in (variable_examples or [])]
    used = sorted({int(n) for n in re.findall(r"\{\{\s*(\d+)\s*\}\}", body)})
    if used != list(range(1, len(used) + 1)):
        raise ValueError("Variables in body must be numbered {{1}}, {{2}}, ... with no gaps.")
    if len(examples) != len(used) or not all(examples):
        raise ValueError(f"body has {len(used)} variable(s): give exactly that many non-empty variable_examples.")
    if re.match(r"\{\{\s*\d+\s*\}\}", body) or re.search(r"\{\{\s*\d+\s*\}\}$", body):
        raise ValueError("WhatsApp rejects a body that starts or ends with a variable: add some text around it.")
    try:
        sid = whatsapp.create_template(name, body, (language or "en").strip(), examples)
    except whatsapp.WhatsAppError as e:
        raise ValueError(str(e))
    audit.record(session, actor, "create", "whatsapp_template", sid, {"name": name, "language": language})
    return {"sid": sid, "name": name, "status": "unsubmitted",
            "next": "Show the user the text, then submit it for WhatsApp approval with submit_whatsapp_template."}


def submit_whatsapp_template(session, actor, sid, category, whatsapp_name=None):
    """Submit a template to WhatsApp for approval (category MARKETING or UTILITY). Outward: needs `send`."""
    from app.crm import audit
    sid, category = (sid or "").strip(), (category or "").upper()
    if not sid.startswith("HX"):
        raise ValueError("sid must be a Twilio Content SID starting with HX.")
    if category not in whatsapp.TEMPLATE_CATEGORIES:
        raise ValueError("category must be MARKETING or UTILITY.")
    try:
        tpl = next((t for t in whatsapp.list_templates() if t["sid"] == sid), None)
    except whatsapp.WhatsAppError as e:
        raise ValueError(str(e))
    if tpl is None:
        raise ValueError(f"Template {sid} not found in Twilio.")
    if tpl["status"] != "unsubmitted":
        raise ValueError(f"Template {tpl['name']} was already submitted (status: {tpl['status']}).")
    wa_name = (whatsapp_name or tpl["name"] or "").strip()
    if not _TEMPLATE_NAME.match(wa_name):
        raise ValueError("whatsapp_name must use only lowercase letters, numbers and underscores.")
    try:
        res = whatsapp.submit_template(sid, wa_name, category)
    except whatsapp.WhatsAppError as e:
        raise ValueError(str(e))
    audit.record(session, actor, "submit", "whatsapp_template", sid, {"name": wa_name, "category": category})
    return {"sid": sid, **res}


def resolve_template_sid(value):
    """A Content SID as given, or look a template up by its friendly name (so people don't need the SID)."""
    value = (value or "").strip()
    if not value or value.startswith("HX"):
        return value or None
    try:
        hits = [t for t in whatsapp.list_templates() if (t["name"] or "").lower() == value.lower()]
    except whatsapp.WhatsAppError as e:
        raise ValueError(str(e))
    if len(hits) != 1:
        raise ValueError(f"No single Twilio template is named {value!r}; use list_whatsapp_templates for the SID."
                         if not hits else f"{len(hits)} Twilio templates are named {value!r}; use its SID (HX...).")
    return hits[0]["sid"]


# ---------------------------------------------------------------------- saved templates (Templates page)

def _template_view(t):
    meta = t.meta or {}
    return {"id": t.id, "name": t.name, "channel": t.channel, "subject": t.subject, "body": t.body,
            "wa_template": meta.get("wa_template") or None, "language": meta.get("language") or None,
            "updated_at": t.updated_at.isoformat() if t.updated_at else None}


def list_templates(session, channel=None, q=None):
    """Saved templates from the Templates page (email snippets and WhatsApp templates by Content SID)."""
    from app.models import Template
    if channel and channel not in ("email", "whatsapp"):
        raise ValueError("channel must be email or whatsapp.")
    query = session.query(Template)
    if channel:
        query = query.filter(Template.channel == channel)
    if q:
        like = f"%{q.strip().lower()}%"
        query = query.filter(or_(func.lower(Template.name).like(like), func.lower(Template.body).like(like)))
    rows = [_template_view(t) for t in query.order_by(Template.name)]
    return {"count": len(rows), "templates": rows}


def _template_fields(t, name, subject, body, wa_template, language):
    """Apply the given fields (None = leave unchanged) and validate the result."""
    if name is not None:
        t.name = name.strip()
    if not t.name:
        raise ValueError("name is required.")
    if subject is not None:
        t.subject = subject.strip() or None
    if body is not None:
        t.body = body.rstrip() or None
    meta = dict(t.meta or {})
    if t.channel == "whatsapp":
        if wa_template is not None:
            meta["wa_template"] = resolve_template_sid(wa_template) or ""
        if language is not None:
            meta["language"] = language.strip() or "en_US"
        meta.setdefault("language", "en_US")
        if not meta.get("wa_template"):
            raise ValueError("A WhatsApp template needs wa_template: its Twilio Content SID (HX...) or its name "
                             "(see list_whatsapp_templates).")
        if not meta["wa_template"].startswith("HX"):
            raise ValueError("wa_template must be a Twilio Content SID starting with HX.")
        t.meta = meta
    else:
        if not (t.body or "").strip():
            raise ValueError("An email template needs a body.")
        t.meta = None


def create_template(session, actor, name, channel="email", subject=None, body=None, wa_template=None,
                    language=None):
    """Save a template on the Templates page. Email: subject + body (merge fields like {{first_name|there}}).
    WhatsApp: wa_template (Twilio Content SID or name) and optional body (the values, separated by |)."""
    from app.crm import audit
    from app.models import Template
    if channel not in ("email", "whatsapp"):
        raise ValueError("channel must be email or whatsapp.")
    if not (name or "").strip():
        raise ValueError("name is required.")
    if session.query(Template).filter(func.lower(Template.name) == name.strip().lower(),
                                      Template.channel == channel).first():
        raise ValueError(f"A {channel} template named {name.strip()!r} already exists: use update_template.")
    t = Template(channel=channel)
    _template_fields(t, name, subject, body, wa_template, language)
    session.add(t)
    session.flush()
    audit.record(session, actor, "create", "template", t.id, {"name": t.name, "channel": channel, "via": "api"})
    return _template_view(t)


def update_template(session, actor, template_id, name=None, subject=None, body=None, wa_template=None,
                    language=None):
    """Change a saved template; only the fields you pass change. Campaign stages that already loaded it keep
    their copy."""
    from app.crm import audit
    from app.models import Template
    t = _get(session, Template, template_id, "Template")
    before = _template_view(t)
    _template_fields(t, name, subject, body, wa_template, language)
    after = _template_view(t)
    changed = {k: [before[k], after[k]] for k in after if k != "updated_at" and before[k] != after[k]}
    audit.record(session, actor, "update", "template", t.id, changed or None)
    return after


# ---------------------------------------------------------------------- overview

# ---------------------------------------------------------------------- warm-up message library

def list_warmup_messages(session, kind=None):
    """The warm-up message library the planner picks from (Workspace > Warm-up). kind: new | reply."""
    from app import warmup
    if kind and kind not in warmup.TEXT_KINDS:
        raise ValueError("kind must be new or reply.")
    rows = [warmup.public_text(t) for t in warmup.list_texts(session, kind)]
    return {"count": len(rows), "new": sum(r["kind"] == "new" for r in rows),
            "reply": sum(r["kind"] == "reply" for r in rows), "fields": list(warmup.TEXT_VARS), "messages": rows}


def create_warmup_messages(session, actor, messages):
    """Add warm-up messages: [{kind: new|reply, subject, body}]. All or nothing. Nothing is sent."""
    from app import warmup
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        raise ValueError("messages must be a list of {kind, subject, body} objects.")
    rows = warmup.add_texts(session, messages, actor)
    return {"created": len(rows), "messages": [warmup.public_text(t) for t in rows]}


def delete_warmup_messages(session, actor, ids=None, delete_all=False, kind=None):
    """Delete warm-up messages by id, or all of them (optionally only one kind)."""
    from app import warmup
    try:
        ids = [int(i) for i in (ids or [])]
    except (TypeError, ValueError):
        raise ValueError("ids must be message ids (numbers).")
    n = warmup.delete_texts(session, ids=ids, everything=bool(delete_all), kind=kind or None, actor=actor)
    left = len(warmup.list_texts(session))
    return {"deleted": n, "remaining": left}


def overview(session):
    now = utcnow()
    summary = deals_svc.summary(session)
    return {
        "now": now.isoformat(timespec="minutes"), "now_local": _local(session, now),
        "people": session.query(func.count(Person.id)).scalar() or 0,
        "companies": session.query(func.count(Company.id)).scalar() or 0,
        "open_deals": {"count": summary["open"][0], "value": float(summary["open"][1]),
                       "weighted": float(summary["weighted"])},
        "won_value": float(summary["won"][1]),
        "tasks": {"overdue": activities_svc.task_query(session, "overdue", now=now).count(),
                  "due_today": activities_svc.task_query(session, "today", now=now).count()},
        "inbox_unread": conv_svc.unread_total(session),
        "email": engagement_stats(session),
        "campaigns": [{"id": c.id, "name": c.name, "status": c.status}
                      for c in session.query(Campaign).filter(Campaign.status == "active")],
        "recent_notes": [ser.activity(a) for a in
                         session.query(Activity).order_by(Activity.occurred_at.desc()).limit(5)],
    }


# ---------------------------------------------------------------------- website checks

def _site_row(profile, company):
    return {"company_id": company.id, "company": company.name, "url": profile.url, "state": profile.state,
            "note": profile.note, "opportunity": profile.opportunity, "speed_mobile": profile.speed_mobile,
            "speed_desktop": profile.speed_desktop, "seo": profile.seo, "technical": profile.technical,
            "security": profile.security, "on_screen": profile.browser, "problems": list(profile.finding_codes or []),
            "report_views": profile.views,
            "checked_at": profile.checked_at.isoformat() if profile.checked_at else None}


def list_website_checks(session, query=None, problem=None, slow_below=None, state=None, sort="opportunity",
                        limit=25, offset=0):
    from app.crm import sitechecks
    from app.sitecheck.catalog import CATALOG
    if problem and problem not in CATALOG:
        raise ValueError(f"Unknown problem '{problem}'. Use one of: {', '.join(CATALOG)}.")
    if sort not in sitechecks.SORTS:
        raise ValueError(f"sort must be one of: {', '.join(sitechecks.SORTS)}.")
    q = sitechecks.list_query(session, query, problem, state, slow_below, sort)
    total = q.order_by(None).count()
    rows = q.limit(_limit(limit)).offset(max(0, int(offset or 0))).all()
    return {"total": total, "summary": sitechecks.summary(session), "websites": [_site_row(p, c) for p, c in rows]}


def get_website_report(session, company_id):
    from app.crm import sitechecks
    from app.models import SiteProfile
    company = _get(session, Company, company_id, "Company")
    profile = session.get(SiteProfile, company.id)
    findings = sitechecks.current_findings(session, company.id)
    return {
        "company": company.name, "company_id": company.id,
        "summary": _site_row(profile, company) if profile else None,
        "problems": [{"code": f["code"], "problem": f["finding"], "impact": f["impact"], "severity": f["severity"],
                      "confirmed": f["confirmed"], "type": f["level"], "proof": f["evidence"],
                      "checked_at": f["checked_at"].isoformat()} for f in findings],
        "checks": {k: {"status": c.status, "score": c.score, "error": c.error, "metrics": dict(c.metrics or {}),
                       "finished_at": c.finished_at.isoformat()}
                   for k, c in sitechecks.latest(session, company.id).items()},
        "email_fields": sitechecks.merge_values(findings),
        "report_url": sitechecks.report_url(profile) if profile and profile.share_token else None,
        "note": "Only quote problems marked confirmed. 'judgement' items need a person to look first.",
    }


def run_website_check(session, actor, company_id, kinds=None):
    from app.crm import sitechecks
    company = _get(session, Company, company_id, "Company")
    queued = sitechecks.request_checks(session, company, kinds, source="manual", actor=actor)
    return {"company": company.name, "queued": queued,
            "note": "Results take a minute or two; read them with get_website_report."}
