"""The checks that need no external service beyond the site itself and public DNS:
seo, technical and security. Each takes `(url, http)` and returns a Result."""
import re
import socket
import ssl
from datetime import datetime, timezone
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx

from app.sitecheck import Result, Unknown, browser, net
from app.sitecheck.page import Page

MAX_LINKS = 25
DNS_RESOLVERS = ("https://cloudflare-dns.com/dns-query", "https://dns.google/resolve")
SECURITY_HEADERS = ("content-security-policy", "x-frame-options", "x-content-type-options",
                    "strict-transport-security", "referrer-policy")


def _score(found, checked):
    """Share of the checks that passed, as 0-100."""
    return round(100 * (checked - found) / checked)


def _done(result, checked):
    result.score = _score(len(result.findings), checked)
    return result


def footer_year(text):
    """The latest year in a copyright line ("© 2009–26" is 2026), or None."""
    years = []
    for start, end in re.findall(r"(?:©|copyright)\D{0,20}(20\d\d)(?:\s*[-–—]\s*(\d{4}|\d{2}))?", text, re.I):
        years.append(int(start))
        if end:
            years.append(int(end) if len(end) == 4 else 2000 + int(end))
    return max(years, default=None)


def _home(url, http):
    """(response, Page) of the home page as a visitor ends up seeing it. Scripts are run when a browser is
    installed; without one, a page that is only built by scripts can't be judged."""
    resp = net.fetch_home(http, url)
    if browser.available():
        return resp, Page(browser.rendered_html(resp.url))
    page = Page(resp.text)
    if re.search(r"<script(?![^>]*ld\+json)", resp.text, re.I) and len(page.text.split()) < 30:
        raise Unknown("The page is built by scripts, so it needs the browser to be judged.")
    return resp, page


def seo(url, http):
    resp, page = _home(url, http)
    r = Result(final_url=resp.url)
    title = " ".join(page.title.split())
    description = page.meta.get("description", "").strip()
    if not title:
        r.add("no_title", resp.url)
    if not description:
        r.add("no_meta_description", resp.url)
    if not any(h.strip() for h in page.h1):
        r.add("no_h1", resp.url)
    robots = (page.meta.get("robots", "") + " " + resp.headers.get("x-robots-tag", "")).lower()
    if "noindex" in robots:
        r.add("noindex", f"robots: {robots.strip()}")
    missing = [src for src, alt in page.images if alt is None]
    if len(missing) >= 3 and len(missing) > len(page.images) / 3:
        r.add("img_no_alt", f"{len(missing)} of {len(page.images)} images, e.g. {missing[0][:150]}")
    if not page.structured:
        r.add("no_structured_data", "no JSON-LD or microdata on the home page")
    has_map = _has_sitemap(http, resp.url)
    if has_map is False:
        r.add("no_sitemap", "neither robots.txt nor /sitemap.xml lists one")
    r.metrics = {"title": title[:300], "description": description[:500], "images": len(page.images),
                 "words": len(page.text.split())}
    return _done(r, 7)


def _has_sitemap(http, base):
    """True / False, or None when it can't be told."""
    try:
        robots = net.get(http, urljoin(base, "/robots.txt"), limit=200_000)
        if robots.status == 200 and re.search(r"(?im)^\s*sitemap:", robots.text):
            return True
        for path in ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml"):
            found = net.get(http, urljoin(base, path), limit=200_000)
            if found.status == 200 and ("<urlset" in found.text or "<sitemapindex" in found.text):
                return True
            if found.status not in (200, 404, 410):
                return None
        return False
    except Unknown:
        return None


def _link_status(http, url):
    try:
        return net.get(http, url, limit=2000).status
    except Unknown:
        return None


def technical(url, http):
    resp, page = _home(url, http)
    r = Result(final_url=resp.url)
    host = urlsplit(resp.url).hostname
    if not page.viewport:
        r.add("no_viewport", "no <meta name=viewport>")
    if resp.url.startswith("https://"):
        insecure = [a for a in page.assets if a.startswith("http://")]
        if insecure:
            r.add("mixed_content", f"{len(insecure)} file(s), e.g. {insecure[0][:200]}")

    internal = []
    for href in page.links:
        full = urldefrag(urljoin(resp.url, href))[0]
        parts = urlsplit(full)
        if (parts.scheme in ("http", "https") and parts.hostname == host and full not in internal
                and full != resp.url and "/cdn-cgi/" not in full):
            internal.append(full)
    broken = []
    for link in internal[:MAX_LINKS]:
        # only a definite "not there", twice; blocks and timeouts say nothing
        if _link_status(http, link) in (404, 410) and _link_status(http, link) in (404, 410):
            broken.append(link)
    if broken:
        r.add("broken_links", f"{len(broken)} broken: " + " , ".join(broken[:5]))

    lower = [h.lower() for h in page.links]
    if not (page.forms or any(h.startswith(("mailto:", "tel:")) or "contact" in h or "wa.me" in h for h in lower)):
        r.add("no_contact", "no form, mailto:, tel: or contact link on the home page")
    year = footer_year(page.text)
    if year and year < datetime.now(timezone.utc).year - 1:
        r.add("old_copyright", f"footer says {year}")
    r.metrics = {"links_checked": min(len(internal), MAX_LINKS), "links_found": len(internal),
                 "broken": broken[:20]}
    return _done(r, 5)


# ---------------------------------------------------------------------- security

def certificate(host, port=443, timeout=10):
    """("ok", expiry) | ("invalid", reason) | ("none", reason). Raises Unknown when it can't be told."""
    ip = net.public_ip(host, port)
    context = ssl.create_default_context()
    try:
        with socket.create_connection((ip, port), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=host) as tls:
                expires = ssl.cert_time_to_seconds(tls.getpeercert()["notAfter"])
                return "ok", datetime.fromtimestamp(expires, timezone.utc)
    except ssl.SSLCertVerificationError as e:
        # a missing intermediate certificate is repaired by browsers: not something we can claim
        if e.verify_code in (10, 18, 19, 62):
            return "invalid", e.verify_message
        raise Unknown(f"Certificate could not be verified: {e.verify_message}")
    except ConnectionRefusedError:
        return "none", "nothing answers on port 443"
    except OSError as e:
        raise Unknown(f"Secure connection failed: {e}"[:300])


def txt_records(http, name):
    """TXT records of `name`, agreed by two resolvers. Raises Unknown if either can't answer."""
    answers = []
    for resolver in DNS_RESOLVERS:
        try:
            data = http.get(resolver, params={"name": name, "type": "TXT"},
                            headers={"Accept": "application/dns-json"}).json()
        except (httpx.HTTPError, ValueError) as e:
            raise Unknown(f"DNS lookup failed: {e.__class__.__name__}")
        if data.get("Status") not in (0, 3):          # 0 = answered, 3 = no such name
            raise Unknown(f"DNS lookup for {name} failed (status {data.get('Status')}).")
        answers.append(sorted(a.get("data", "").replace('" "', "").strip('"')
                              for a in data.get("Answer", []) if a.get("type") == 16))
    return answers[0] + [x for x in answers[1] if x not in answers[0]]


def _mail_domain(host):
    """The registrable domain to look email records up on (www. and simple subdomains removed)."""
    parts = host.lower().split(".")
    if parts and parts[0] == "www":
        parts = parts[1:]
    keep = 3 if len(parts) > 2 and len(parts[-1]) == 2 and len(parts[-2]) <= 3 else 2
    return ".".join(parts[-keep:])


def security(url, http, cert=certificate, dns=None):
    url = net.normalize_url(url)
    host = urlsplit(url).hostname
    if not host:
        raise Unknown("Not a web address.")
    r = Result()
    state, detail = cert(host)
    if state == "invalid":
        r.add("cert_expired", f"{host}: {detail}")
    elif state == "none":
        r.add("no_https", f"{host}: {detail}")
    else:
        days = (detail - datetime.now(timezone.utc)).days
        r.metrics["certificate_expires"] = detail.date().isoformat()
        if days <= 14:
            r.add("cert_expiring", f"expires {detail.date().isoformat()}")
    if state != "invalid":
        resp = net.fetch_home(http, url)
        r.final_url = resp.url
        if state == "ok" and resp.url.startswith("http://"):
            r.add("no_https", f"the home page is served at {resp.url}")
        absent = [h for h in SECURITY_HEADERS if h not in resp.headers]
        r.metrics["missing_headers"] = absent
        if len(absent) >= 3:
            r.add("no_security_headers", "missing: " + ", ".join(absent))
    domain = _mail_domain(host)
    lookup = dns or (lambda name: txt_records(http, name))
    if not any(t.lower().startswith("v=spf1") for t in lookup(domain)):
        r.add("no_spf", f"no v=spf1 TXT record on {domain}")
    if not any(t.lower().startswith("v=dmarc1") for t in lookup("_dmarc." + domain)):
        r.add("no_dmarc", f"no v=DMARC1 TXT record on _dmarc.{domain}")
    r.metrics["domain"] = domain
    return _done(r, 6)
