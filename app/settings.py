"""Runtime settings stored in the database (editable from the panel).

Defaults come from environment variables so an existing deployment keeps behaving
exactly as before until the user changes something in the UI.
"""
from datetime import datetime, timedelta, timezone as _tz
from app.clock import utcnow
from zoneinfo import ZoneInfo

from app import config
from app.models import Setting

DEFAULTS = {
    "sending_paused": False,          # global kill switch
    "min_delay": config.MIN_DELAY_SECONDS,
    "max_delay": config.MAX_DELAY_SECONDS,
    "daily_limit": config.MAX_PER_DAY,
    "poll_interval": config.CHECK_INTERVAL_SECONDS,
    "lookup_daily_limit": config.TWILIO_LOOKUP_DAILY_LIMIT,   # Twilio Lookup number checks per day (0 = off)
    "lookup_paid": config.TWILIO_LOOKUP_PAID,                 # also fetch line type (paid data package)
    "window_enabled": False,
    "window_start": "08:00",
    "window_end": "18:00",
    "weekdays_only": False,
    "timezone": config.TIMEZONE,
    "retry_max": 3,                   # total attempts per email before it needs a manual retry
    "retry_backoff": 30,              # minutes, multiplied by the attempt number
    "sender_name": config.SENDER_NAME,
    "reply_to": "",
    "signature": "",
    "track_opens": True,
    "track_clicks": True,
    "footer_enabled": True,
    "footer_text": "Don't want further emails from us?",
    "footer_address": "",
    # ---- incoming phone calls (Calls page)
    "voice_ring_browser": True,       # ring every open panel tab
    "voice_forward_numbers": "",      # also ring these phones (E.164, comma separated)
    "voice_ring_seconds": 25,         # how long everything rings before the caller is told nobody is free
    # ---- phone calls on which an AI talks (AI agent page), on the clock of the person called
    "ai_call_days": "0,1,2,3,4",      # weekdays, Monday = 0
    "ai_call_start": "09:00",
    "ai_call_end": "18:00",
    "ai_retry_days": 3,               # answering machine / no answer: call again after this many days (0: never)
    "ai_retry_times": 2,              # ... at most this many times more
    "ai_calls_per_day": None,         # AI phone calls in 24 hours (agent + Claude); None: CLAUDE_CALLS_PER_DAY
    "ai_call_record": False,          # Twilio records the AI agent's phone calls; the agent says so first
    # ---- website checks (Websites page)
    "site_auto_enabled": True,        # check websites that have not been checked yet
    "site_daily_limit": 30,           # websites checked automatically per day
    "site_recheck_days": 90,          # check a website again after this many days
    "site_fill_fields": False,        # write findings into company fields used by email templates
    "site_cta_url": "https://euitsols.com/contact",   # button on the shared report
    # ---- warm-up (Workspace > Warm-up)
    "warmup_min_per_day": 2,          # warm-up emails per mailbox per day: a random number in this range
    "warmup_max_per_day": 6,
    "warmup_hours_start": "08:30",    # warm-up emails go out at random times between these (local time)
    "warmup_hours_end": "18:30",
    "warmup_weekdays_only": False,
    "warmup_reply_pct": 50,           # chance (%) that a mailbox answers a seed's reply, keeping the thread going
    "warmup_max_thread": 4,           # stop answering once a thread has this many emails
    "warmup_multi_pct": 30,           # chance (%) that a warm-up email goes to several seed addresses at once
    "warmup_max_recipients": 3,       # most seed addresses on one warm-up email
    "ramp_start_limit": 10,           # defaults offered when a mailbox's ramp is switched on
    "ramp_increase": 2,
    "ramp_target": 40,
    "brake_bounce_pct": 3,            # slow a ramping mailbox down when, over 7 days, bounces or
    "brake_unsub_pct": 2,             # unsubscribes reach these rates ...
    "brake_min_sent": 20,             # ... and it sent at least this many campaign emails
    "brake_step_days": 3,             # how many days of growth one slow-down takes back
}

INT_KEYS = {"ai_retry_days", "ai_retry_times", "ai_calls_per_day", "voice_ring_seconds", "min_delay", "max_delay", "daily_limit", "poll_interval", "lookup_daily_limit", "retry_max", "retry_backoff",
            "warmup_min_per_day", "warmup_max_per_day", "warmup_reply_pct", "warmup_max_thread", "warmup_multi_pct",
            "warmup_max_recipients", "ramp_start_limit",
            "ramp_increase", "ramp_target", "brake_bounce_pct", "brake_unsub_pct", "brake_min_sent", "brake_step_days",
            "site_daily_limit", "site_recheck_days"}
BOOL_KEYS = {"ai_call_record", "voice_ring_browser", "sending_paused", "window_enabled", "weekdays_only", "track_opens",
             "track_clicks", "footer_enabled", "lookup_paid", "warmup_weekdays_only",
             "site_auto_enabled", "site_fill_fields"}


def _cast(key, raw):
    if raw is None:
        return DEFAULTS.get(key)
    if key in INT_KEYS:
        try:
            return int(raw)
        except (TypeError, ValueError):
            return DEFAULTS[key]
    if key in BOOL_KEYS:
        return str(raw).lower() in ("1", "true", "yes", "on")
    return raw


def load(session):
    rows = {r.key: r.value for r in session.query(Setting).all()}
    out = {k: _cast(k, rows[k]) if k in rows else v for k, v in DEFAULTS.items()}
    out["max_delay"] = max(out["max_delay"], out["min_delay"])
    return out


def get_raw(session, key, default=None):
    row = session.get(Setting, key)
    return row.value if row and row.value is not None else default


def put(session, key, value):
    """Store a value (also used for internal state like heartbeats). Caller commits."""
    if isinstance(value, bool):
        value = "1" if value else "0"
    row = session.get(Setting, key)
    if row:
        row.value = None if value is None else str(value)
    else:
        session.add(Setting(key=key, value=None if value is None else str(value)))


def save_many(session, values):
    for k, v in values.items():
        if k in DEFAULTS:
            put(session, k, v)


# ---- time helpers (DB stores naive UTC) ----

def tz_of(s):
    try:
        return ZoneInfo(s["timezone"])
    except Exception:
        return ZoneInfo("UTC")


def to_local(dt, s):
    if dt is None:
        return None
    return dt.replace(tzinfo=_tz.utc).astimezone(tz_of(s))


def local_today(s=None, now=None):
    """Today's date in the configured timezone (UTC without settings)."""
    now = now or utcnow()
    return to_local(now, s).date() if s else now.date()


def local_midnight_utc(s, now=None):
    """Start of the current local day as naive UTC."""
    now = now or utcnow()
    local = to_local(now, s)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(_tz.utc).replace(tzinfo=None)


def _hhmm(v, fallback):
    try:
        h, m = str(v).split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return fallback


def in_send_window(s, now=None):
    """(allowed, next_open_utc_or_None)"""
    if not s["window_enabled"] and not s["weekdays_only"]:
        return True, None
    now = now or utcnow()
    local = to_local(now, s)
    start = _hhmm(s["window_start"], 8 * 60)
    end = _hhmm(s["window_end"], 18 * 60)
    if not s["window_enabled"]:
        start, end = 0, 24 * 60
    minutes = local.hour * 60 + local.minute
    weekday_ok = (not s["weekdays_only"]) or local.weekday() < 5
    if weekday_ok and start <= minutes < end:
        return True, None
    # find the next opening
    probe = local.replace(second=0, microsecond=0)
    for _ in range(8 * 24 * 60 // 15):
        probe += timedelta(minutes=15)
        m = probe.hour * 60 + probe.minute
        if ((not s["weekdays_only"]) or probe.weekday() < 5) and start <= m < end:
            return False, probe.astimezone(_tz.utc).replace(tzinfo=None)
    return False, None


def local_to_utc(naive_local, s):
    """Interpret a naive datetime as local (settings timezone) and return naive UTC."""
    if naive_local is None:
        return None
    return naive_local.replace(tzinfo=tz_of(s)).astimezone(_tz.utc).replace(tzinfo=None)


def parse_local_input(value, s):
    """Value of an <input type=datetime-local> (or date) -> naive UTC, or None."""
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return local_to_utc(datetime.strptime(value, fmt), s)
        except ValueError:
            continue
    return None


def to_local_input(dt, s):
    local = to_local(dt, s)
    return local.strftime("%Y-%m-%dT%H:%M") if local else ""
