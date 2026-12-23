"""Fetching websites safely. The addresses come from imported data, so nothing here may reach the
server's own network: every connection is made to an address that was checked to be public."""
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

from app.sitecheck import Unknown

USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/128.0 Safari/537.36 SiteCheck/1.0")
MAX_BYTES = 3 * 1024 * 1024
BLOCKED_STATUS = {401, 403, 405, 406, 418, 429, 451, 999}
CHALLENGE_MARKS = ("just a moment...", "cf-browser-verification", "cf-challenge", "attention required!",
                   "verify you are human", "captcha-delivery")


class Forbidden(Unknown):
    """The address points somewhere we refuse to connect to."""


def public_ip(host, port=443):
    """One public address for `host`. Raises Forbidden if any address is private, Unknown if none."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise Unknown(f"The domain {host} does not resolve.")
    ips = [i[4][0] for i in infos]
    for ip in ips:
        addr = ipaddress.ip_address(ip.split("%")[0])
        addr = getattr(addr, "ipv4_mapped", None) or addr
        if not addr.is_global or addr.is_multicast:
            raise Forbidden(f"{host} points to a private or reserved address.")
    if not ips:
        raise Unknown(f"The domain {host} does not resolve.")
    return sorted(ips, key=lambda i: ":" in i)[0]          # IPv4 first: containers often lack IPv6


class _GuardedBackend(httpcore.SyncBackend):
    def connect_tcp(self, host, port, *args, **kwargs):
        return super().connect_tcp(public_ip(host, port), port, *args, **kwargs)


def client(timeout=15, verify=True):
    """An httpx client that only connects to public addresses (also after redirects)."""
    transport = httpx.HTTPTransport(verify=verify)
    transport._pool._network_backend = _GuardedBackend()
    return httpx.Client(transport=transport, timeout=timeout, follow_redirects=False,
                        headers={"User-Agent": USER_AGENT, "Accept-Language": "en"})


class Response:
    def __init__(self, url, status, headers, body):
        self.url, self.status, self.headers, self.body = url, status, headers, body

    @property
    def text(self):
        ctype = self.headers.get("content-type", "")
        enc = ctype.split("charset=")[-1].split(";")[0].strip() if "charset=" in ctype else "utf-8"
        try:
            return self.body.decode(enc, "replace")
        except LookupError:
            return self.body.decode("utf-8", "replace")


def get(http, url, limit=MAX_BYTES, redirects=8):
    """GET following redirects, reading at most `limit` bytes. Raises Unknown on network trouble."""
    for _ in range(redirects + 1):
        if urlsplit(url).scheme not in ("http", "https"):
            raise Forbidden(f"Not a web address: {url[:200]}")
        try:
            with http.stream("GET", url) as resp:
                location = resp.headers.get("location")
                if resp.status_code in (301, 302, 303, 307, 308) and location:
                    url = urljoin(url, location)
                    continue
                body = b""
                for chunk in resp.iter_bytes():
                    body += chunk
                    if len(body) >= limit:
                        break
                return Response(url, resp.status_code, resp.headers, body[:limit])
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as e:
            raise Unknown(f"Could not load {url[:150]}: {e.__class__.__name__}: {e}"[:400])
    raise Unknown("Too many redirects.")


def normalize_url(url):
    url = (url or "").strip()
    if url and "://" not in url:
        url = "https://" + url
    return url


def fetch_home(http, url):
    """The home page as a visitor gets it. Raises Unknown when it can't honestly be judged."""
    url = normalize_url(url)
    try:
        resp = get(http, url)
    except Forbidden:
        raise
    except Unknown:
        if not url.startswith("https://"):
            raise
        resp = get(http, "http://" + url[len("https://"):])
    if resp.status in BLOCKED_STATUS:
        raise Unknown(f"The site blocked the checker (HTTP {resp.status}).")
    if resp.status >= 400:
        raise Unknown(f"The home page answered HTTP {resp.status}.")
    head = resp.text[:5000].lower()
    if any(mark in head for mark in CHALLENGE_MARKS):
        raise Unknown("The site shows a bot check, so it can't be judged automatically.")
    if "text/html" not in resp.headers.get("content-type", "text/html"):
        raise Unknown("The address is not a web page.")
    return resp
