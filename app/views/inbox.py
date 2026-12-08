"""Shared inbox: every email / WhatsApp thread with a person, in one place."""
import re
from types import SimpleNamespace

from flask import Blueprint, Response, abort, jsonify, redirect, render_template, request, url_for
from sqlalchemy.orm import selectinload

from app import mailboxes, mailer, merge
from app.channels import whatsapp
from app.crm import conversations as conv_svc, media as media_svc
from app.models import Conversation, ConversationMessage, Person, Template, User
from app.views.common import (
    actor, current_user, db, err, form_attachment, get_or_404, int_arg, ok, paginate, settings_now, wa_values,
)

bp = Blueprint("inbox", __name__)

FILTERS = [("open", "Open"), ("unread", "Unread"), ("pending", "Pending"), ("closed", "Closed"), ("all", "All")]


@bp.route("/inbox")
def index():
    sess = db()
    status = request.args.get("status", "open")
    channel = request.args.get("channel") or None
    me = current_user()
    mine = request.args.get("mine") == "1" and me is not None
    q = conv_svc.inbox_query(sess, status, channel, me.id if mine else None, (request.args.get("q") or "").strip())
    q = q.options(selectinload(Conversation.person), selectinload(Conversation.assignee))
    page = paginate(q, 50)
    current = sess.get(Conversation, int_arg("c", 0) or 0)
    if current is None and page.items:
        current = page.items[0]
    thread = []
    if current is not None:
        thread = (sess.query(ConversationMessage).filter(ConversationMessage.conversation_id == current.id)
                  .options(selectinload(ConversationMessage.sequence_message), selectinload(ConversationMessage.user))
                  .order_by(ConversationMessage.id).all())
        if current.unread_count:
            conv_svc.mark_read(current)
            sess.commit()
    last = {}
    ids = [c.id for c in page.items]
    if ids:
        sub = (sess.query(ConversationMessage.conversation_id, ConversationMessage.id)
               .filter(ConversationMessage.conversation_id.in_(ids)).order_by(ConversationMessage.id.desc()))
        seen = set()
        for cid, mid in sub:
            if cid not in seen:
                seen.add(cid)
                last[cid] = mid
        msgs = {m.id: m for m in sess.query(ConversationMessage).filter(ConversationMessage.id.in_(list(last.values())))}
        last = {cid: msgs.get(mid) for cid, mid in last.items()}
    boxes = mailboxes.usable(sess)
    return render_template(
        "inbox/index.html", page=page, current=current, thread=thread, last=last, status=status, channel=channel,
        filters=FILTERS, mine=mine, users=sess.query(User).filter(User.is_active == True).all(),  # noqa: E712
        wa_window=conv_svc.whatsapp_window_open(current) if current is not None and current.channel == "whatsapp" else None,
        channels={"email": bool(boxes), "whatsapp": whatsapp.configured()}, mailboxes=boxes,
        templates=sess.query(Template).order_by(Template.name).all(), media_accept=media_svc.ACCEPT)


@bp.route("/inbox/<int:conversation_id>/reply", methods=["POST"])
def reply(conversation_id):
    sess = db()
    conv = get_or_404(Conversation, conversation_id)
    template = (request.form.get("wa_sid") or request.form.get("wa_template") or "").strip() or None
    params = wa_values(request.form)
    try:
        conv_svc.send(sess, conv.person, conv.channel, request.form.get("body"), subject=request.form.get("subject"),
                      conversation=conv, user=current_user(), actor=actor(), template=template,
                      template_language=(request.form.get("wa_language") or "en_US").strip(),
                      template_params=params, settings=settings_now(),
                      mailbox_id=int_arg("mailbox_id", None, request.form), attachment=form_attachment())
        if request.form.get("close") == "1":
            conv_svc.set_status(sess, conv, "closed", actor())
        sess.commit()
        ok("Sent.")
    except (conv_svc.SendBlocked, media_svc.BadFile) as e:
        sess.rollback()
        err(str(e))
    except (mailer.SendError, whatsapp.WhatsAppError) as e:
        sess.commit()
        err(f"Not sent: {e}")
    return redirect(url_for("inbox.index", c=conversation_id, status=request.form.get("status") or "open"))


@bp.route("/inbox/media/<int:message_id>/<int:n>")
def media(message_id, n):
    """A picture or file a person sent on WhatsApp, fetched from Twilio for the signed-in reader."""
    m = get_or_404(ConversationMessage, message_id)
    files = (m.meta or {}).get("media") or []
    if m.direction != "in" or n >= len(files) or not files[n].get("url"):
        abort(404)
    try:
        data, content_type = whatsapp.fetch_media(files[n]["url"])
    except whatsapp.WhatsAppError:
        abort(404)
    resp = Response(data, mimetype=files[n].get("type") or content_type)
    resp.headers["Cache-Control"] = "private, max-age=86400"
    if media_svc.kind(resp.mimetype) == "document":
        resp.headers["Content-Disposition"] = "attachment"
    return resp


@bp.route("/inbox/<int:conversation_id>/status", methods=["POST"])
def set_status(conversation_id):
    sess = db()
    conv = get_or_404(Conversation, conversation_id)
    if "assignee_id" in request.form:
        conv.assignee_id = int_arg("assignee_id", None, request.form)
        ok("Assigned.")
    if request.form.get("status"):
        conv_svc.set_status(sess, conv, request.form["status"], actor())
        ok(f"Marked {request.form['status']}.")
    sess.commit()
    return redirect(url_for("inbox.index", c=conversation_id, status=request.args.get("back", "open")))


@bp.route("/inbox/wa-template/<sid>.json")
def wa_template_info(sid):
    """What the composer needs to show one input per template variable: the text around each variable, Twilio's
    example value and, when `person_id` is given, a suggested value from the person's record and the saved
    template's merge fields."""
    if not sid.startswith("HX"):
        return jsonify(error="That is not a Twilio Content SID (HX...)."), 400
    info = conv_svc.template_info(sid)
    if not info or not info["body"]:
        return jsonify(error="Could not load this template from Twilio."), 502
    text = info["body"]
    person = db().get(Person, int_arg("person_id", 0) or 0)
    saved = next((t for t in db().query(Template).filter(Template.channel == "whatsapp")
                  if (t.meta or {}).get("wa_template") == sid), None)
    defaults = []
    if saved and saved.body:
        ctx = {}
        if person is not None:
            ctx = merge.context_for(SimpleNamespace(person=person, email=person.email, custom_fields={}),
                                    sender_name=settings_now()["sender_name"])
        defaults = [merge.render(v.strip(), ctx).strip() for v in saved.body.split("|")]
    fields = []
    for n in whatsapp.template_variables(text):
        # the text around this variable, with the other variables shown as [1], [2]...
        marked = re.sub(r"\{\{\s*(\d+)\s*\}\}", lambda m: "\x00" if int(m.group(1)) == n else f"[{m.group(1)}]", text)
        i = marked.index("\x00")
        fields.append({"n": n, "example": str(info["variables"].get(str(n)) or ""),
                       "before": marked[max(0, i - 28):i].replace("\x00", ""),
                       "after": marked[i + 1:i + 29].replace("\x00", ""),
                       "default": defaults[n - 1] if n <= len(defaults) else ""})
    return jsonify(sid=sid, name=info["name"], language=info["language"], body=text, fields=fields)
