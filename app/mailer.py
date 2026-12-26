import html
import re
import secrets
import smtplib
import ssl
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid
from html.parser import HTMLParser

from app import config
from app.models import ClickLink

DEFAULT_FOOTER = "Don't want further emails from us?"
URL_RE = re.compile(r"https?://[^\s<>\"']+")
# A bare URL, or <a href="https://...">visible text</a> (a link with its own wording, e.g. a phone number).
LINK_RE = re.compile(r"<a\s+href=\"(https?://[^\"\s<>]+)\"\s*>([^<]{1,200})</a>|" + URL_RE.pattern, re.I)
TRAILING = ".,;:!?)]}"
# A body that opens with one of these tags is a designed email: it is sent as HTML instead of being escaped.
HTML_BODY_RE = re.compile(r"\s*<(?:!doctype\s+html|html|body|table|div|center)\b[^>]*>", re.I)
HREF_RE = re.compile(r"""(<a\b[^>]*?\shref\s*=\s*)(["'])(https?://.*?)\2""", re.I | re.S)


class SendError(Exception):
    """kind: 'recipient' (address refused, permanent) | 'system' (SMTP down / auth) | 'message' (retryable)"""

    def __init__(self, message, kind="message"):
        super().__init__(message)
        self.kind = kind


def smtp_creds(mb):
    """(host, port, user, password) of a mailbox, or None while any of them is missing. The mailbox
    flagged from_env uses the SMTP_* values from .env."""
    if mb.from_env:
        host, port, user, pw = config.SMTP_HOST, config.SMTP_PORT, config.SMTP_USER, config.SMTP_PASSWORD
    else:
        host, port, user, pw = mb.smtp_host, mb.smtp_port or 587, mb.smtp_user or mb.email, mb.smtp_password
    return (host, port, user, pw) if host and user and pw else None


def _split_url(raw):
    url, tail = raw, ""
    while url and url[-1] in TRAILING:
        url, tail = url[:-1], url[-1] + tail
    return url, tail


def _link_token(session, enrollment_id, stage, url):
    token = secrets.token_urlsafe(16)
    session.add(ClickLink(token=token, enrollment_id=enrollment_id, stage=stage, target_url=url))
    return f"{config.TRACK_BASE_URL}/t/c/{token}"


def _links(text_body, link):
    """(plain, html) of the body text. Bare URLs and <a href="url">label</a> become links; link(url)
    returns the address to use (the tracked one when click tracking is on). Everything else is escaped."""
    plain, parts, last = [], [], 0
    for m in LINK_RE.finditer(text_body):
        if m.group(1):
            url, label, tail = m.group(1), m.group(2).strip(), ""
        else:
            url, tail = _split_url(m.group(0))
            label = url
        shown = link(url)
        plain.append(text_body[last:m.start()] + (shown if label == url else f"{label} ({shown})") + tail)
        parts.append(html.escape(text_body[last:m.start()]) +
                     f'<a href="{html.escape(shown)}">{html.escape(label)}</a>' + html.escape(tail))
        last = m.end()
    plain.append(text_body[last:])
    parts.append(html.escape(text_body[last:]))
    return "".join(plain), "".join(parts).replace("\r\n", "\n").replace("\n", "<br>\n")


def is_html(body):
    """True when the body is a designed HTML email rather than plain text."""
    return bool(HTML_BODY_RE.match(body or ""))


class _TextOf(HTMLParser):
    """Collects the readable text of an HTML email; links become 'label (url)'."""
    BLOCK = {"p", "div", "tr", "table", "h1", "h2", "h3", "h4", "ul", "ol", "li", "hr"}
    HIDDEN = {"style", "script", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.hidden, self.links = [], 0, []

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.hidden += 1
        elif tag == "br" or tag in self.BLOCK:
            self.out.append("\n")
        elif tag in ("td", "th"):
            self.out.append(" ")
        elif tag == "a":
            self.links.append((dict(attrs).get("href") or "", len(self.out)))

    def handle_endtag(self, tag):
        if tag in self.HIDDEN:
            self.hidden = max(0, self.hidden - 1)
        elif tag in self.BLOCK:
            self.out.append("\n")
        elif tag == "a" and self.links:
            url, start = self.links.pop()
            label = "".join(self.out[start:]).strip()
            if url.lower().startswith(("http://", "https://")) and label and label != url:
                self.out.append(f" ({url})")

    def handle_data(self, data):
        if not self.hidden:
            self.out.append(re.sub(r"\s+", " ", data))


def html_to_text(body_html):
    parser = _TextOf()
    parser.feed(body_html or "")
    parser.close()
    lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in "".join(parser.out).split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def readable(body):
    """The body as text for people to read in the panel."""
    return html_to_text(body) if is_html(body) else (body or "")


def _html_links(body_html, link):
    """(plain, html) of a designed body; link(url) returns the address to use for each web link."""
    out = HREF_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{html.escape(link(html.unescape(m.group(3))))}{m.group(2)}",
                      body_html)
    return html_to_text(out), out


def _append_html(doc, extra):
    """Put `extra` at the end of a designed email, inside <body> when there is one."""
    at = max((m.start() for m in re.finditer(r"</body>", doc, re.I)), default=len(doc))
    return doc[:at] + extra + doc[at:]


def simple_bodies(body_text, signature=""):
    """(plain, html) for a one-to-one email: no tracking, no unsubscribe footer.
    A designed HTML body is sent as it is and brings its own sign-off, so the signature is left out."""
    if is_html(body_text):
        return _html_links(body_text.strip(), lambda url: url)
    text_body = (body_text or "").rstrip()
    sig = (signature or "").strip()
    if sig:
        text_body += ("\n" if text_body.endswith(",") else "\n\n") + sig
    plain, body_html = _links(text_body, lambda url: url)
    return plain, ('<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.55;'
                   f'color:#222">{body_html}</div>')


def prepare_bodies(session, body_text, enrollment_id, stage, open_token, unsub_token, opts):
    """Return (plain, html) versions of the email, with tracking applied per opts.
    A designed HTML body keeps its own layout and sign-off (no signature); the unsubscribe footer still follows it."""
    track_clicks = opts.get("track_clicks", True)
    sig = (opts.get("signature") or "").strip()
    text_body = body_text.rstrip()
    designed = is_html(text_body)
    if sig and not designed:
        # directly under a sign-off such as "Best regards," otherwise after a blank line
        text_body += ("\n" if text_body.endswith(",") else "\n\n") + sig

    plain, html_body = (_html_links if designed else _links)(
        text_body, lambda url: _link_token(session, enrollment_id, stage, url) if track_clicks else url)

    unsub_url = f"{config.TRACK_BASE_URL}/t/u/{unsub_token}"
    footer_html = footer_plain = ""
    if opts.get("footer_enabled", True):
        label = html.escape(opts.get("footer_text") or DEFAULT_FOOTER)
        addr = (opts.get("footer_address") or "").strip()
        footer_html = (
            '<p style="font-size:11px;color:#888;margin-top:24px;line-height:1.5">'
            f'{label} <a href="{unsub_url}" style="color:#888">Unsubscribe here</a>.'
            + (f"<br>{html.escape(addr)}" if addr else "") + "</p>"
        )
        footer_plain = f"\n\n--\n{opts.get('footer_text') or DEFAULT_FOOTER} Unsubscribe: {unsub_url}"
        if addr:
            footer_plain += f"\n{addr}"
    pixel = ""
    if opts.get("track_opens", True):
        pixel = (f'<img src="{config.TRACK_BASE_URL}/t/o/{open_token}.gif" width="1" height="1" '
                 'alt="" style="display:none">')
    if designed:
        if footer_html:
            footer_html = f'<div style="text-align:center;font-family:Arial,Helvetica,sans-serif">{footer_html}</div>'
        return plain + footer_plain, _append_html(html_body, footer_html + pixel)
    html_doc = ('<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.55;color:#222">'
                f"{html_body}</div>{footer_html}{pixel}")
    return plain + footer_plain, html_doc


def build_message(*, to_email, to_name, subject, plain, html_doc, sender_name, reply_to, from_email,
                  in_reply_to=None, unsub_token=None):
    msg = MIMEMultipart("alternative")
    msg["From"] = formataddr((sender_name or "", from_email))
    msg["To"] = formataddr((to_name or "", to_email)) if to_name else to_email
    msg["Subject"] = Header(subject, "utf-8") if subject else ""
    msg["Date"] = formatdate(localtime=False)
    domain = from_email.split("@")[-1] if "@" in from_email else None
    new_id = make_msgid(domain=domain)
    msg["Message-ID"] = new_id
    if reply_to:
        msg["Reply-To"] = reply_to
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    if unsub_token:
        msg["List-Unsubscribe"] = (f"<{config.TRACK_BASE_URL}/t/u/{unsub_token}>, "
                                   f"<mailto:{from_email}?subject=unsubscribe>")
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.attach(MIMEText(plain, "plain", "utf-8"))
    msg.attach(MIMEText(html_doc, "html", "utf-8"))
    return msg, new_id


def deliver(msg, to_email, mailbox):
    """Send over the mailbox's SMTP account to one address or a list of addresses. Raises SendError."""
    rcpts = list(to_email) if isinstance(to_email, (list, tuple)) else [to_email]
    creds = smtp_creds(mailbox)
    if not creds:
        raise SendError(f"SMTP is not set up for {mailbox.email} (server, user and password are needed)", "system")
    host, port, user, password = creds
    context = ssl.create_default_context()
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, context=context, timeout=45)
        else:
            server = smtplib.SMTP(host, port, timeout=45)
        with server:
            if port != 465:
                server.starttls(context=context)
            server.login(user, password)
            server.sendmail(mailbox.email, rcpts, msg.as_string())
    except smtplib.SMTPRecipientsRefused as e:
        permanent = any(code >= 500 for code, _ in e.recipients.values())
        raise SendError(f"Recipient refused: {e}", "recipient" if permanent else "message")
    except smtplib.SMTPAuthenticationError as e:
        raise SendError(f"SMTP login failed: {e}", "system")
    except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected) as e:
        raise SendError(f"SMTP connection problem: {e}", "system")
    except smtplib.SMTPSenderRefused as e:
        raise SendError(f"Sender refused: {e}", "system")
    except smtplib.SMTPResponseException as e:
        raise SendError(f"SMTP {e.smtp_code}: {e.smtp_error!r}", "message")
    except smtplib.SMTPException as e:
        raise SendError(str(e), "message")
    except OSError as e:  # DNS failure, refused connection, timeout ...
        raise SendError(f"SMTP connection problem: {e}", "system")
