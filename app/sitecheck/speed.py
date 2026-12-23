"""Google PageSpeed Insights (free API): scores, load timings and Google's own screenshot."""
import base64

import httpx

from app import config
from app.sitecheck import NotConfigured, Result, Unknown, net

URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
SLOW_BELOW = 50                       # Google's "poor" band
METRICS = {"first-contentful-paint": "fcp_ms", "largest-contentful-paint": "lcp_ms",
           "total-blocking-time": "tbt_ms", "cumulative-layout-shift": "cls", "speed-index": "speed_index_ms"}


def configured():
    return bool(config.PAGESPEED_API_KEY)


def _run(api, url, strategy):
    params = [("url", url), ("strategy", strategy), ("key", config.PAGESPEED_API_KEY)]
    params += [("category", c) for c in ("performance", "seo", "accessibility", "best-practices")]
    try:
        resp = api.get(URL, params=params)
        data = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        raise Unknown(f"PageSpeed did not answer: {e.__class__.__name__}")
    if resp.status_code != 200:
        message = (data.get("error") or {}).get("message", "")
        if resp.status_code in (403, 429) or "API key" in message:
            raise NotConfigured(f"PageSpeed refused the request: {message}"[:300])
        raise Unknown(f"PageSpeed could not test the page: {message}"[:300])
    return data.get("lighthouseResult") or {}


def speed(url, http, api=None):
    """`http` is unused (Google fetches the page); `api` is for tests."""
    if not configured():
        raise NotConfigured("Add PAGESPEED_API_KEY to .env to get speed scores.")
    url = net.normalize_url(url)
    net.public_ip(net.urlsplit(url).hostname or "")
    own = api is None
    api = api or httpx.Client(timeout=90)
    r = Result()
    try:
        for strategy in ("mobile", "desktop"):
            lh = _run(api, url, strategy)
            categories = lh.get("categories") or {}
            score = (categories.get("performance") or {}).get("score")
            if score is None or lh.get("runtimeError"):
                raise Unknown("PageSpeed could not measure the page.")
            score = round(score * 100)
            audits = lh.get("audits") or {}
            r.final_url = lh.get("finalDisplayedUrl") or lh.get("finalUrl") or url
            m = {"score": score}
            for key, name in METRICS.items():
                value = (audits.get(key) or {}).get("numericValue")
                if value is not None:
                    m[name] = round(value, 3)
            for key, cat in categories.items():
                if key != "performance" and cat.get("score") is not None:
                    m[key.replace("-", "_")] = round(cat["score"] * 100)
            r.metrics[strategy] = m
            if score < SLOW_BELOW:
                lcp = m.get("lcp_ms")
                r.add(f"slow_{strategy}", f"Google PageSpeed {strategy} score {score}/100"
                      + (f", main content after {lcp / 1000:.1f}s" if lcp else ""))
            shot = _picture((audits.get("final-screenshot") or {}).get("details", {}).get("data"))
            if shot:
                r.screenshots[strategy] = shot
    finally:
        if own:
            api.close()
    r.score = r.metrics["mobile"]["score"]
    return r


def _picture(data_url):
    if not data_url or not data_url.startswith("data:image/") or "," not in data_url:
        return None
    head, payload = data_url.split(",", 1)
    try:
        return head[5:].split(";")[0], base64.b64decode(payload)
    except ValueError:
        return None
