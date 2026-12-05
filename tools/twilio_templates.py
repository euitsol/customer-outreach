"""Read-only: list Twilio Content templates with their WhatsApp approval status.

Usage: .venv/bin/python tools/twilio_templates.py [status ...]   (e.g. pending approved)
Reads TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN from .env. Sends nothing.
"""
import os, sys, requests
from pathlib import Path

for line in (Path(__file__).resolve().parent.parent / ".env").read_text().splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip("'\""))

auth = (os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_AUTH_TOKEN"])
url, rows = "https://content.twilio.com/v1/ContentAndApprovals?PageSize=100", []
while url:
    r = requests.get(url, auth=auth, timeout=30)
    r.raise_for_status()
    d = r.json()
    rows += d["contents"]
    url = d["meta"].get("next_page_url")

want = {a.lower() for a in sys.argv[1:]}
out = []
for c in rows:
    wa = (c.get("approval_requests") or {})
    status = wa.get("status") or "unsubmitted"
    if want and status not in want:
        continue
    out.append((c["date_created"], c["friendly_name"], c["sid"], status, wa.get("category") or "",
                wa.get("rejection_reason") or "", ",".join(c.get("types", {}).keys())))
out.sort(reverse=True)
print(f"{len(out)} of {len(rows)} templates")
for d, name, sid, st, cat, rej, types in out:
    print(f"{d[:10]}  {st:<11} {cat:<10} {name}  {sid}" + (f"  REJECTED: {rej}" if rej else ""))
