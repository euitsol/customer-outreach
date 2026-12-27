"""What makes an email land in spam, checked without sending it: the sending domain's DNS records and the text itself.
No database and no invented score: every finding names the fact it is based on. Where an email really lands is
measured by sending it (crm/deliverability.py)."""
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

from app.crm import normalize
from app.sitecheck import net
from app.sitecheck.checks import Unknown, _mail_domain as base_domain, txt_records

LEVELS = ("bad", "warn", "unknown", "ok")            # worst first
GMAIL_CLIP = 102 * 1024                              # Gmail hides the rest of a longer email
DKIM_SELECTORS = ("google", "default", "selector1", "selector2", "k1", "s1", "s2", "mail", "dkim")
SHORTENERS = {"bit.ly", "tinyurl.com", "goo.gl", "t.co", "ow.ly", "is.gd", "buff.ly", "rebrand.ly", "cutt.ly", "shorturl.at"}
PHRASES = (
    "100% free", "act now", "buy now", "cash bonus", "click here", "congratulations", "double your", "earn extra",
    "exclusive deal", "free gift", "guaranteed", "increase your sales", "limited time", "lowest price", "make money",
    "no cost", "no obligation", "offer expires", "once in a lifetime", "order now", "risk free", "risk-free",
    "satisfaction guaranteed", "special promotion", "this is not spam", "urgent", "winner", "you have been selected",
)
UNSAFE_TAGS = {"script", "form", "input", "iframe", "object", "embed", "video", "audio"}
FILE_ENDINGS = {"js", "pdf", "html", "doc", "docx", "xls", "xlsx", "png", "jpg", "zip", "txt", "py"}     # "Node.js" is no address
_URL_TEXT = re.compile(r"^\s*(?:https?://)?((?:[\w-]+\.)+[a-z]{2,})(?:[/?#]\S*)?\s*$", re.I)


def finding(level, title, detail="", fix=""):
    return {"level": level, "title": title, "detail": detail, "fix": fix}


def verdict(findings):
    levels = {f["level"] for f in findings}
    if "bad" in levels:
        return "Fix before sending"
    if "warn" in levels:
        return "Could be better"
    return "Could not be fully checked" if "unknown" in levels else "Looks good"


# ---------------------------------------------------------------------- the sending domain

def _spf(name, lookup, seen):
    """Follow a domain's SPF record: how many DNS lookups it needs and which domains it includes."""
    records = list(dict.fromkeys(" ".join(t.split()) for t in lookup(name) if t.lower().split(" ")[0] == "v=spf1"))
    if not records:
        return None
    seen.add(name)
    lookups, included = 0, set()
    for term in records[0].lower().split()[1:]:
        kind, _, value = term.lstrip("+-~?").replace("redirect=", "redirect:").partition(":")
        if kind.split("/")[0] in ("a", "mx", "ptr", "exists", "include", "redirect"):
            lookups += 1
        if kind in ("include", "redirect") and value:
            included.add(value)
            if value not in seen and len(seen) < 15:
                inner = _spf(value, lookup, seen)
                if inner:
                    lookups += inner[1]
                    included |= inner[2]
    return records, lookups, included


def _check_spf(domain, google, lookup):
    title = "SPF (who may send for your domain)"
    found = _spf(domain, lookup, set())
    if found is None:
        want = "v=spf1 include:_spf.google.com ~all" if google else "v=spf1 include:<your mail provider> ~all"
        return finding("bad", title, f"{domain} has no SPF record.", f"Add a TXT record on {domain}: {want}")
    records, lookups, included = found
    if len(records) > 1:
        return finding("bad", title, f"{domain} has {len(records)} SPF records; receivers then ignore all of them.",
                       "Merge them into one TXT record. (Just changed it? Check again in an hour.)")
    if re.search(r"(^|\s)\+?all(\s|$)", records[0], re.I):
        return finding("bad", title, f"{records[0]} lets anyone send as {domain}.", "End the record with ~all or -all.")
    if lookups > 10:
        return finding("bad", title, f"It needs {lookups} DNS lookups; the limit is 10, so the check fails.",
                       "Remove services you no longer use from the record.")
    if google and not any(d.endswith(".google.com") for d in included):          # or its _netblocks directly
        return finding("bad", title, f"This mailbox sends through Google, but {records[0]} does not include Google.",
                       "Add include:_spf.google.com to the record.")
    return finding("ok", title, records[0])


def _check_dkim(domain, google, lookup):
    title = "DKIM (signature on your emails)"
    for selector in DKIM_SELECTORS:
        for t in lookup(f"{selector}._domainkey.{domain}"):
            if re.search(r"\bp=[A-Za-z0-9+/]", t.replace(" ", "")):
                return finding("ok", title, f"Key found: {selector}._domainkey.{domain}")
    fix = ("Google Admin > Apps > Google Workspace > Gmail > Authenticate email: create the key, add it to your DNS and "
           "click Start authentication." if google else "Switch on DKIM at your mail provider and add its DNS record.")
    return finding("warn", title, f"No key found on {domain} under the usual names. It may use another name: the inbox "
                                  "test shows whether your emails are really signed.", fix)


def _check_dmarc(domain, lookup):
    title = "DMARC (what to do with fakes)"
    for name in dict.fromkeys((domain, base_domain(domain))):
        for t in lookup("_dmarc." + name):
            if t.lower().startswith("v=dmarc1"):
                return finding("ok", title, t)
    return finding("bad", title, f"{domain} has no DMARC record. Gmail and Yahoo require one from bulk senders.",
                   f"Add a TXT record on _dmarc.{domain}: v=DMARC1; p=none; rua=mailto:postmaster@{domain}")


def domain_checks(address, google=False, lookup=None):
    """SPF, DKIM and DMARC of the From address's domain. A lookup that fails is reported as unknown, never as a fault."""
    domain = normalize.email_domain(address)
    if not domain:
        return [finding("bad", "From address", f"'{address}' is not an email address.")]
    if domain in normalize.FREEMAIL:
        return [finding("warn", "From address", f"{address} is a free address. Its provider signs the emails, but business "
                                                "emails from a free address are filtered more often.",
                        "Send from an address on your own domain.")]
    http = None
    if lookup is None:
        http = net.client(timeout=6)
        cache = {}

        def lookup(name):
            if name not in cache:
                cache[name] = txt_records(http, name)
            return cache[name]
    out = []
    try:
        for title, check in (("SPF", lambda: _check_spf(domain, google, lookup)),
                             ("DKIM", lambda: _check_dkim(domain, google, lookup)),
                             ("DMARC", lambda: _check_dmarc(domain, lookup))):
            try:
                out.append(check())
            except Unknown as e:
                out.append(finding("unknown", title, f"Could not be checked right now: {e}"))
    finally:
        if http is not None:
            http.close()
    return out


# ---------------------------------------------------------------------- the email itself

class _Scan(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text, self.links, self.images, self.unsafe = [], [], [], set()
        self._hidden, self._link = 0, None

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag in ("style", "script", "title"):
            self._hidden += 1
        if tag in UNSAFE_TAGS:
            self.unsafe.add(tag)
        if tag == "img":
            self.images.append(a)
        if tag == "a" and a.get("href"):
            self._link = [a["href"].strip(), ""]
            self.links.append(self._link)

    def handle_endtag(self, tag):
        if tag in ("style", "script", "title"):
            self._hidden = max(0, self._hidden - 1)
        if tag == "a":
            self._link = None

    def handle_data(self, data):
        if self._hidden:
            return
        self.text.append(data)
        if self._link is not None:
            self._link[1] += data


def _host(url):
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _some(items, n=3):
    items = list(dict.fromkeys(items))
    return ", ".join(items[:n]) + (f" and {len(items) - n} more" if len(items) > n else "")


def _subject_checks(subject, first):
    subject = (subject or "").strip()
    if not subject:
        return [finding("bad", "Subject", "The subject is empty.", "Write a short subject.")]
    out = []
    letters = [c for c in subject if c.isalpha()]
    if len(letters) > 5 and sum(c.isupper() for c in letters) > 0.7 * len(letters):
        out.append(finding("warn", "Subject", "It is written in capitals.", "Use normal sentence case."))
    if subject.count("!") > 1 or re.search(r"[!?$€£]{2,}", subject):
        out.append(finding("warn", "Subject", "It has repeated ! ? or currency signs.", "Use one at most."))
    if first and re.match(r"\s*(re|fwd?)\s*:", subject, re.I):
        out.append(finding("bad", "Subject", "A first email that starts with Re: or Fwd: pretends to be a reply.",
                           "Remove it. Follow-ups get Re: automatically."))
    if len(subject) > 80:
        out.append(finding("warn", "Subject", f"{len(subject)} characters: phones cut it off.", "Aim for under 60."))
    return out or [finding("ok", "Subject", subject)]


def content_checks(subject, html, *, campaign=False, first=True, footer=True, track_clicks=False, unknown_fields=()):
    """Findings about the finished email (`html` is what the recipient gets, without tracking)."""
    out = _subject_checks(subject, first)
    scan = _Scan()
    scan.feed(html or "")
    scan.close()
    text = re.sub(r"\s+", " ", " ".join(scan.text)).strip()
    if not text and not scan.images:
        return out + [finding("bad", "Text", "The email is empty.", "Write the email first.")]

    low = f"{subject or ''} {text}".lower()
    phrases = [p for p in PHRASES if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", low)]
    in_subject = [p for p in phrases if p in (subject or "").lower()]
    if in_subject or len(phrases) >= 2:
        out.append(finding("warn", "Wording", f"Phrases typical of spam: {_some(phrases, 6)}.", "Say it in plain words."))
    else:
        out.append(finding("ok", "Wording", "No pile-up of typical spam phrases."))
    left = re.findall(r"\{\{[^}]*\}\}", f"{subject or ''} {text}")
    if left:
        out.append(finding("bad", "Merge fields", f"Not filled in: {_some(left)}.", "Write the final text."))
    if unknown_fields:
        out.append(finding("warn", "Merge fields", f"These would be blank: {_some(unknown_fields)}.",
                           "Correct the name or give a fallback, e.g. {{first_name|there}}."))

    size = len((html or "").encode("utf-8"))
    if size > GMAIL_CLIP:
        out.append(finding("bad", "Size", f"{size // 1024} KB: Gmail cuts emails at 102 KB and hides the rest, including "
                                          "the unsubscribe link.", "Shorten the HTML."))
    else:
        out.append(finding("ok", "Size", f"{max(1, size // 1024)} KB"))

    out += _image_checks(scan.images, text)
    out += _link_checks(scan.links, track_clicks)
    if scan.unsafe:
        out.append(finding("bad", "Blocked elements", f"Contains <{'>, <'.join(sorted(scan.unsafe))}>: mail apps remove "
                                                      "these and filters distrust them.", "Use text, images and links only."))
    if campaign:
        out.append(finding("ok", "Unsubscribe link", "In the footer, plus the one-click header Gmail and Yahoo ask for.")
                   if footer else
                   finding("bad", "Unsubscribe link", "The unsubscribe footer is switched off.",
                           "Switch it on in Settings: people without it click 'Report spam'."))
    return out


def _image_checks(images, text):
    if not images:
        return [finding("ok", "Images", "None.")]
    out = []
    if len(text) < 200:
        out.append(finding("bad", "Images", f"{len(images)} image(s) with only {len(text)} characters of text. Emails that "
                                            "are mostly picture are a classic spam sign.", "Put the message in real text."))
    if any(i.get("src", "").lower().startswith("data:") for i in images):
        out.append(finding("bad", "Images", "A picture is embedded in the HTML (data:). Gmail does not show it.",
                           "Host it and use its https address."))
    if any(i.get("src", "").lower().startswith("http://") for i in images):
        out.append(finding("warn", "Images", "A picture uses http://.", "Use https://."))
    no_alt = sum(1 for i in images if not i.get("alt", "").strip())
    if no_alt:
        out.append(finding("warn", "Images", f"{no_alt} of {len(images)} have no description (alt text), so nothing shows "
                                             "while pictures are blocked.", 'Add alt="..." to each.'))
    return out or [finding("ok", "Images", f"{len(images)}, with enough text and descriptions.")]


def _link_checks(links, track_clicks):
    web = [(url, label.strip()) for url, label in links if url.lower().startswith(("http://", "https://"))]
    if not web:
        return [finding("ok", "Links", "None.")]
    out = []
    short = [_host(u) for u, _ in web if _host(u).removeprefix("www.") in SHORTENERS]
    if short:
        out.append(finding("bad", "Links", f"Short links ({_some(short)}) hide where they go and are often blocked.",
                           "Link to the full address."))
    if any(re.fullmatch(r"[\d.]+", _host(u)) for u, _ in web):
        out.append(finding("bad", "Links", "A link goes to a bare IP address.", "Use a domain name."))
    if any(u.lower().startswith("http://") for u, _ in web):
        out.append(finding("warn", "Links", "A link uses http://.", "Use https://."))
    shown = [(m.group(1), u) for u, label in web
             if (m := _URL_TEXT.match(label)) and m.group(1).rsplit(".", 1)[-1].lower() not in FILE_ENDINGS]
    fake = [f"{name} goes to {_host(u)}" for name, u in shown if base_domain(name) != base_domain(_host(u))]
    if fake:
        out.append(finding("bad", "Links", f"A link shows one address and opens another: {_some(fake)}. This looks like "
                                           "phishing.", "Make them match, or use words as the link text."))
    elif shown and track_clicks:
        out.append(finding("warn", "Links", f"Click tracking is on and the text shows a web address ({_some(n for n, _ in shown)}), "
                                            "so the shown and the real address differ.",
                           "Use words as the link text, or switch click tracking off for this campaign."))
    if len(web) > 10:
        out.append(finding("warn", "Links", f"{len(web)} links are a lot for one email.", "Keep the ones that matter."))
    return out or [finding("ok", "Links", f"{len(web)}, all clear.")]
