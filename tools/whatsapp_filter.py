#!/usr/bin/env python3
"""Filter a leads CSV down to numbers that can plausibly receive WhatsApp.

Pipeline per row:
  1. Parse the phone with libphonenumber (offline) and normalise to E.164.
  2. Drop anything that is not a mobile number (landlines, 1800/818 shared-cost, missing).
  3. Optionally open the click-to-chat link and drop numbers WhatsApp calls invalid.

Step 3 is a weak signal: WhatsApp serves the same page for every well-formed number, so it can
only reject malformed ones. Real "is registered" confirmation only happens when a message is sent
(the CRM then flags failures as whatsapp-invalid). Output column "WhatsApp Status" says which
level of confidence each row reached.

Install:  pip install phonenumbers requests
Run:      python whatsapp_filter.py leads.csv --region IE
Outputs:  <name>_whatsapp.csv (kept rows) and <name>_report.csv (every row + reason)
"""
import argparse
import csv
import sys
import time
from pathlib import Path

import phonenumbers
import requests
from phonenumbers import PhoneNumberType as T

MOBILE_TYPES = {T.MOBILE, T.FIXED_LINE_OR_MOBILE}
LINK = "https://api.whatsapp.com/send/?phone={digits}&text&type=phone_number&app_absent=0"
INVALID_MARKERS = ("phone number shared via url is invalid", "invalid")


def classify(raw: str, region: str):
    """Return (e164, reason). e164 is '' when the number is unusable."""
    if not (raw or "").strip():
        return "", "no phone"
    try:
        num = phonenumbers.parse(raw, region)
    except phonenumbers.NumberParseException:
        return "", "unparseable"
    if not phonenumbers.is_valid_number(num):
        return "", "invalid number"
    if phonenumbers.number_type(num) not in MOBILE_TYPES:
        return "", "not a mobile (landline / shared-cost)"
    return phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164), "mobile"


def link_check(session: requests.Session, e164: str) -> str:
    """'ok', 'invalid' or 'blocked' (rate-limited / unexpected response)."""
    try:
        r = session.get(LINK.format(digits=e164.lstrip("+")), timeout=20)
    except requests.RequestException:
        return "blocked"
    if r.status_code in (403, 429):
        return "blocked"
    if r.status_code != 200:
        return "blocked"
    body = r.text.lower()
    if "phone number shared via url is invalid" in body:
        return "invalid"
    return "ok"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv_file")
    ap.add_argument("--region", default="IE", help="default country for numbers without +CC (default IE)")
    ap.add_argument("--phone-column", default="Phone")
    ap.add_argument("--delay", type=float, default=3.0, help="seconds between link checks")
    ap.add_argument("--skip-link-check", action="store_true", help="only do the offline mobile filter")
    args = ap.parse_args()

    src = Path(args.csv_file)
    with src.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if args.phone_column not in (reader.fieldnames or []):
            sys.exit(f"Column '{args.phone_column}' not found. Columns: {reader.fieldnames}")
        rows = list(reader)

    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"
    cache = {}          # same number appears on several rows (e.g. chain stores)
    blocked = False
    report = []

    for row in rows:
        e164, reason = classify(row[args.phone_column], args.region)
        status = reason
        if e164:
            if args.skip_link_check:
                status = "mobile (link not checked)"
            elif blocked:
                status = "mobile (link check blocked)"
            else:
                if e164 not in cache:
                    cache[e164] = link_check(session, e164)
                    time.sleep(args.delay)
                res = cache[e164]
                if res == "blocked":
                    blocked = True
                    print("WhatsApp is rate-limiting; remaining rows get the offline result only.", file=sys.stderr)
                    status = "mobile (link check blocked)"
                elif res == "invalid":
                    e164, status = "", "link invalid"
                else:
                    status = "mobile + link ok"
        report.append({**row, "Phone E164": e164, "WhatsApp Status": status})

    fields = list(rows[0].keys()) + ["Phone E164", "WhatsApp Status"]
    kept = [r for r in report if r["Phone E164"]]
    for path, data in ((src.with_name(src.stem + "_report.csv"), report),
                       (src.with_name(src.stem + "_whatsapp.csv"), kept)):
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(data)
        print(f"wrote {path} ({len(data)} rows)")


if __name__ == "__main__":
    main()
