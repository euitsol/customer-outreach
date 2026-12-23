"""What a visitor on a phone and on a computer actually sees (headless Chromium through Playwright).

Playwright is only installed in the site_checker image; elsewhere the check reports NotConfigured."""
import os
import re
from contextlib import contextmanager

from app.sitecheck import NotConfigured, Result, Unknown, guardproxy, net
from app.sitecheck.page import PHONE_RE

PHONE = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 1, "is_mobile": True, "has_touch": True,
         "user_agent": ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/128.0 Mobile Safari/537.36 SiteCheck/1.0")}
DESKTOP = {"viewport": {"width": 1366, "height": 850}, "user_agent": net.USER_AGENT}
HEAVY_BYTES = 5 * 1024 * 1024
PHONE_WORD = re.compile(r"(phone|call|tel\b|tel:|mobile|☎|📞)", re.I)
CHECKS = 6

# Runs in the page: facts about what is on screen.
PROBE = """() => {
  const seen = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0; };
  const root = document.documentElement;
  const small = [...document.querySelectorAll('a[href], button, input[type=submit]')].filter(el => {
    if (!seen(el) || getComputedStyle(el).display === 'inline') return false;   // links inside text are fine
    const r = el.getBoundingClientRect(); return r.width < 24 || r.height < 24; });
  return {
    overflow: Math.round(root.scrollWidth - window.innerWidth),
    broken: [...document.images].filter(i => i.complete && i.naturalWidth === 0 && i.getAttribute('src')
              && !i.src.startsWith('data:') && seen(i)).map(i => i.src),
    tel: document.querySelectorAll('a[href^="tel:"], a[href*="wa.me"]').length,
    text: document.body ? document.body.innerText : '',
    small: small.length,
    viewport: !!document.querySelector('meta[name=viewport]'),
    lcp: Math.round(window.__lcp || 0),
  };
}"""
LCP = ("new PerformanceObserver(l => { for (const e of l.getEntries()) window.__lcp = e.startTime; })"
       ".observe({type: 'largest-contentful-paint', buffered: true});")


def available():
    try:
        import playwright.sync_api  # noqa: F401 (availability probe)
    except ImportError:
        return False
    return True


def _visit(browser, settings, url):
    context = browser.new_context(ignore_https_errors=True, **settings)
    try:
        context.add_init_script(LCP)
        page = context.new_page()
        errors, sizes = [], []
        page.on("pageerror", lambda e: errors.append(str(e)[:200]))
        page.on("requestfinished", lambda req: sizes.append(_size(req)))
        response = page.goto(url, wait_until="load", timeout=45000)
        if response is None or response.status >= 400 or response.status in net.BLOCKED_STATUS:
            raise Unknown(f"The browser got HTTP {response.status if response else 'no answer'}.")
        page.wait_for_timeout(2500)
        title = (page.title() or "").lower()
        if any(mark in title for mark in net.CHALLENGE_MARKS):
            raise Unknown("The site shows a bot check, so it can't be judged automatically.")
        picture = page.screenshot(type="jpeg", quality=60)
        for _ in range(8):                       # scroll so lazy pictures load
            page.mouse.wheel(0, 900)
            page.wait_for_timeout(200)
        page.wait_for_timeout(1500)
        return page.url, page.evaluate(PROBE), errors, sum(sizes), picture
    finally:
        context.close()


def _size(request):
    try:
        return request.sizes()["responseBodySize"]
    except Exception:  # noqa: BLE001 - a size is nice to have, never worth failing a check
        return 0


@contextmanager
def _chromium():
    """A headless browser whose every connection goes through the guard proxy."""
    if not available():
        raise NotConfigured("Browser checks need the site_checker container (Playwright is not installed here).")
    from playwright.sync_api import Error as BrowserError, sync_playwright

    proxy, address = guardproxy.start()
    try:
        with sync_playwright() as p:
            # the browser loads strangers' pages: it gets none of our environment (database password, keys)
            chrome = p.chromium.launch(proxy={"server": address},
                                       env={k: os.environ[k] for k in ("HOME", "PATH", "PLAYWRIGHT_BROWSERS_PATH")
                                            if k in os.environ},
                                       args=["--proxy-bypass-list=<-loopback>", "--disable-dev-shm-usage",
                                             "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"])
            try:
                yield chrome
            finally:
                chrome.close()
    except BrowserError as e:
        raise Unknown(f"The browser could not load the page: {str(e).splitlines()[0]}"[:300])
    finally:
        proxy.shutdown()
        proxy.server_close()


def rendered_html(url):
    """The page's HTML after its scripts have run."""
    with _chromium() as chrome:
        context = chrome.new_context(ignore_https_errors=True, **DESKTOP)
        page = context.new_page()
        response = page.goto(url, wait_until="load", timeout=45000)
        if response is None or response.status >= 400:
            raise Unknown(f"The browser got HTTP {response.status if response else 'no answer'}.")
        page.wait_for_timeout(2500)
        return page.content()


def browser(url, http):
    """`http` is unused: the browser does its own loading, through the guard proxy."""
    url = net.normalize_url(url)
    with _chromium() as chrome:
        final, phone, errors, weight, phone_shot = _visit(chrome, PHONE, url)
        _, desktop, _, _, desktop_shot = _visit(chrome, DESKTOP, url)
    result = judge(phone, errors, weight)
    result.final_url = final
    result.metrics["desktop_lcp_ms"] = desktop.get("lcp")
    result.screenshots = {"mobile": ("image/jpeg", phone_shot), "desktop": ("image/jpeg", desktop_shot)}
    return result


def judge(phone, errors, weight):
    """Findings from what the phone visit saw."""
    r = Result()
    # without a viewport tag the page is laid out wide and shrunk: that is its own finding (technical)
    if phone.get("viewport") and phone.get("overflow", 0) > 10:
        r.add("horizontal_scroll", f"page is {phone['overflow']}px wider than a 390px screen")
    if phone.get("broken"):
        r.add("broken_images", f"{len(phone['broken'])} image(s), e.g. {phone['broken'][0][:200]}")
    text = phone.get("text", "")
    numbers = [m.group(1) for m in PHONE_RE.finditer(text)
               if 9 <= sum(c.isdigit() for c in m.group(1)) <= 14
               and PHONE_WORD.search(text[max(0, m.start() - 30):m.start()])]
    if numbers and not phone.get("tel"):
        r.add("phone_not_tappable", f"{numbers[0].strip()} is shown, with no tel: link")
    if phone.get("small", 0) >= 8:
        r.add("small_tap_targets", f"{phone['small']} buttons or links under 24px")
    if errors:
        r.add("js_errors", f"{len(errors)} error(s): {errors[0]}")
    if weight > HEAVY_BYTES:
        r.add("heavy_page", f"{weight / 1048576:.1f} MB downloaded on the first visit")
    r.metrics = {"mobile_lcp_ms": phone.get("lcp"), "page_bytes": weight, "overflow_px": phone.get("overflow")}
    r.score = round(100 * (CHECKS - len(r.findings)) / CHECKS)
    return r
