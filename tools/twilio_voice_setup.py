"""One-time setup for calling from the panel (the Calls page).

Usage:  docker compose exec web python tools/twilio_voice_setup.py
   or:  .venv/bin/python tools/twilio_voice_setup.py          (reads .env next to the repo)

Uses TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN / TRACK_BASE_URL. In your Twilio account it
  * creates (or re-points) a TwiML App named "Outreach CRM softphone" whose Voice URL is
    <TRACK_BASE_URL>/webhooks/twilio/voice,
  * creates an API key named "Outreach CRM softphone" unless TWILIO_API_KEY_SID is already set,
  * points incoming calls on the caller ID number at <TRACK_BASE_URL>/webhooks/twilio/voice/incoming
    (only its voice settings; WhatsApp and SMS on the number are untouched),
and prints the lines to add to .env. The API key secret is shown once only. Places no calls.
Safe to run again: it keeps what already exists.
"""
import os
import sys
from pathlib import Path

import httpx

NAME = "Outreach CRM softphone"
env_file = Path(__file__).resolve().parent.parent / ".env"
if env_file.is_file():
    for line in env_file.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.split(" #")[0].strip().strip("'\""))

sid, token = os.environ.get("TWILIO_ACCOUNT_SID"), os.environ.get("TWILIO_AUTH_TOKEN")
base = (os.environ.get("TRACK_BASE_URL") or "").rstrip("/")
if not (sid and token):
    sys.exit("Set TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN in .env first.")
if not base.startswith("https://"):
    sys.exit(f"TRACK_BASE_URL must be the public https address of the panel (now: {base or 'empty'}).")
voice_url = base + "/webhooks/twilio/voice"
api = f"https://api.twilio.com/2010-04-01/Accounts/{sid}"


def call(method, path, **data):
    r = client.request(method, api + path, data=data or None)
    if r.status_code >= 400:
        try:
            detail = r.json().get("message")
        except ValueError:
            detail = r.text[:200]
        sys.exit(f"Twilio refused {method} {path}: {r.status_code} {detail}")
    return r.json()


with httpx.Client(auth=(sid, token), timeout=30) as client:
    apps = call("GET", "/Applications.json?FriendlyName=" + NAME.replace(" ", "%20"))["applications"]
    if apps:
        app = call("POST", f"/Applications/{apps[0]['sid']}.json", VoiceUrl=voice_url, VoiceMethod="POST")
        print(f"TwiML App {app['sid']} already existed; its Voice URL now is {voice_url}", file=sys.stderr)
    else:
        app = call("POST", "/Applications.json", FriendlyName=NAME, VoiceUrl=voice_url, VoiceMethod="POST")
        print(f"Created TwiML App {app['sid']} -> {voice_url}", file=sys.stderr)

    key_sid, key_secret = os.environ.get("TWILIO_API_KEY_SID"), os.environ.get("TWILIO_API_KEY_SECRET")
    if key_sid and key_secret:
        print(f"Keeping the API key already in .env ({key_sid[:6]}...).", file=sys.stderr)
    else:
        key = call("POST", "/Keys.json", FriendlyName=NAME)
        key_sid, key_secret = key["sid"], key["secret"]
        print(f"Created API key {key_sid}. Its secret is printed below and cannot be shown again.", file=sys.stderr)

    numbers = [n for n in call("GET", "/IncomingPhoneNumbers.json?PageSize=100")["incoming_phone_numbers"]
               if (n.get("capabilities") or {}).get("voice")]

wa = (os.environ.get("TWILIO_WHATSAPP_FROM") or "").replace("whatsapp:", "")
voice_numbers = [n["phone_number"] for n in numbers]
caller = os.environ.get("TWILIO_VOICE_FROM") or (wa if wa in voice_numbers else "") or (
    voice_numbers[0] if len(voice_numbers) == 1 else "")
if caller:
    match = [n for n in numbers if n["phone_number"] == caller]
    if match:
        with httpx.Client(auth=(sid, token), timeout=30) as client:
            call("POST", f"/IncomingPhoneNumbers/{match[0]['sid']}.json", VoiceUrl=base + "/webhooks/twilio/voice/incoming",
                 VoiceMethod="POST", StatusCallback=base + "/webhooks/twilio/voice/status", StatusCallbackMethod="POST")
        print(f"Incoming calls to {caller} now go to {base}/webhooks/twilio/voice/incoming", file=sys.stderr)
    else:
        print(f"{caller} is not a voice number in this Twilio account: incoming calls were not set up.", file=sys.stderr)

print("\n# --- .env needs these lines (redeploy after adding or changing any) ---")
print(f"TWILIO_VOICE_FROM={caller}")
print(f"TWILIO_API_KEY_SID={key_sid}")
print(f"TWILIO_API_KEY_SECRET={key_secret}")
print(f"TWILIO_TWIML_APP_SID={app['sid']}")
if not numbers:
    print("\nThis account has no phone number that can make voice calls. Buy one in Twilio (Phone Numbers > "
          "Buy a number, with Voice ticked) and put it in TWILIO_VOICE_FROM.", file=sys.stderr)
elif not caller:
    print("\nPick the caller ID for TWILIO_VOICE_FROM. Voice-capable numbers in this account:", file=sys.stderr)
    for n in numbers:
        print(f"  {n['phone_number']}  {n.get('friendly_name') or ''}", file=sys.stderr)
