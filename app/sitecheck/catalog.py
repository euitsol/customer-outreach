"""Every problem a checker can report, in plain English.

level    fact        provable directly (a DNS record, a certificate); usable in email when found
         measurement speed / layout; usable only after a second run an hour or more later agrees
         judgement   an opinion; shown to the user, never written into emails automatically
severity high | medium | low
"""
LEVELS = ("fact", "measurement", "judgement")
SEVERITY_POINTS = {"high": 30, "medium": 15, "low": 5}

# code: (kind, severity, level, short, finding, impact)
_F = {
    "slow_mobile": ("speed", "high", "measurement", "a slow website on phones",
                    "your website was slow to load in a mobile speed test",
                    "visitors on phones may leave before the page appears"),
    "slow_desktop": ("speed", "medium", "measurement", "a slow website on computers",
                     "your website was slow to load in a desktop speed test",
                     "visitors may leave before they see what you offer"),
    "no_https": ("security", "high", "fact", "no secure connection",
                 "your website does not use a secure (HTTPS) connection",
                 "browsers warn visitors that the site is not secure"),
    "cert_expired": ("security", "high", "fact", "an invalid security certificate",
                     "your website's security certificate is not valid",
                     "visitors see a warning page instead of your website"),
    "cert_expiring": ("security", "medium", "fact", "a certificate about to expire",
                      "your website's security certificate expires within days",
                      "if it is not renewed, visitors will see a warning page"),
    "no_spf": ("security", "medium", "fact", "missing email protection (SPF)",
               "your domain has no SPF record",
               "your emails may land in spam and others can more easily send mail in your name"),
    "no_dmarc": ("security", "medium", "fact", "missing email protection (DMARC)",
                 "your domain has no DMARC record",
                 "others can more easily send fake emails that look like yours"),
    "no_security_headers": ("security", "low", "fact", "missing security settings",
                            "some standard browser security settings are not switched on",
                            "visitors have less protection than they could"),
    "no_title": ("seo", "high", "fact", "a missing page title",
                 "your home page has no title", "Google has no headline to show for your business"),
    "no_meta_description": ("seo", "medium", "fact", "a missing search description",
                            "your home page has no description for search results",
                            "Google picks its own text, which may not win the click"),
    "no_h1": ("seo", "medium", "fact", "a missing main heading",
              "your home page has no main heading", "it is harder for Google to tell what the page is about"),
    "noindex": ("seo", "high", "fact", "a page hidden from Google",
                "your home page tells search engines not to list it",
                "people searching for you may not find your website"),
    "img_no_alt": ("seo", "low", "fact", "pictures with no description",
                   "many of your pictures have no text description",
                   "Google and screen readers can't tell what they show"),
    "no_sitemap": ("seo", "low", "fact", "no sitemap", "your website has no sitemap",
                   "Google may take longer to find your pages"),
    "no_structured_data": ("seo", "low", "fact", "no business details for Google",
                           "your home page gives Google no structured business details",
                           "your listing in search results can look plainer than competitors'"),
    "broken_links": ("technical", "high", "measurement", "broken links",
                     "some links on your website lead to a missing page",
                     "visitors hit a dead end and may give up"),
    "no_viewport": ("technical", "high", "fact", "a site not set up for phones",
                    "your website is not set up to fit phone screens",
                    "phone visitors have to pinch and zoom"),
    "mixed_content": ("technical", "medium", "fact", "insecure files on a secure page",
                      "your secure page loads some files over an insecure connection",
                      "browsers may block them or warn visitors"),
    "no_contact": ("technical", "medium", "judgement", "no clear way to make contact",
                   "we could not find a contact page, form, email or phone number on your home page",
                   "interested visitors may not get in touch"),
    "old_copyright": ("technical", "low", "judgement", "an old year in the footer",
                      "your footer shows an old copyright year", "the site can look unmaintained"),
    "horizontal_scroll": ("browser", "high", "measurement", "a page that scrolls sideways on phones",
                          "on a phone-sized screen your page scrolls sideways",
                          "it looks broken and is awkward to use on a phone"),
    "broken_images": ("browser", "medium", "measurement", "broken pictures",
                      "some pictures on your home page did not load", "the page looks unfinished"),
    "phone_not_tappable": ("browser", "medium", "fact", "a phone number you can't tap",
                           "your phone number can't be tapped to call from a mobile",
                           "people who want to call you have to copy the number by hand"),
    "small_tap_targets": ("browser", "low", "judgement", "buttons too small for fingers",
                          "several buttons or links are very small on a phone screen",
                          "visitors can tap the wrong thing"),
    "js_errors": ("browser", "low", "judgement", "errors running in the background",
                  "your home page reports script errors", "some features may not work"),
    "heavy_page": ("browser", "medium", "measurement", "very large pictures and files",
                   "your home page downloads an unusually large amount of data",
                   "it is slow and costly to open on mobile data"),
}

CATALOG = {code: dict(zip(("kind", "severity", "level", "short", "finding", "impact"), v), code=code)
           for code, v in _F.items()}


def describe(finding):
    """A stored finding plus its catalogue text (unknown codes are dropped by callers)."""
    return {**CATALOG[finding["code"]], **finding}
