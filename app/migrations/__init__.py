"""Versioned schema migrations.

    schema_migrations(version, name, applied_at) records what has run.

* Fresh database  -> create every table from the models, mark all migrations as applied.
* Existing database without the table (created before versioning) -> run every migration from the
  baseline, which knows how to recognise and upgrade each older shape.
* Otherwise        -> run the migrations that are missing, in order, one transaction each.

Then, every start: idempotent extras (Postgres search / JSONB indexes, partial indexes) and default
rows (sales pipeline, email channel account).

Writing a new migration: add `vNNNN_name.py` with VERSION, NAME and `upgrade(conn)`, append it to
MIGRATIONS, and only use the idempotent helpers in `ops` (add_column, create_model_table, ...).
"""
import sys

from sqlalchemy import inspect, text

from app.clock import utcnow
from app.migrations import (
    ops, v0001_baseline, v0002_crm, v0003_mailboxes, v0004_whatsapp_campaigns, v0005_warmup, v0006_calls,
    v0007_media, v0008_site_checks, v0009_scheduled_emails, v0010_call_agent,
    v0011_claude_calls, v0012_planned_calls, v0013_call_retries,
    v0014_call_prompts,
)

MIGRATIONS = [v0001_baseline, v0002_crm, v0003_mailboxes, v0004_whatsapp_campaigns, v0005_warmup, v0006_calls, v0007_media,
              v0008_site_checks, v0009_scheduled_emails, v0010_call_agent, v0011_claude_calls,
              v0012_planned_calls, v0013_call_retries, v0014_call_prompts]
LOCK_ID = 727301


def migrate(engine):
    pg = engine.dialect.name == "postgresql"
    with engine.connect() as conn:
        if pg:
            conn.execute(text(f"SELECT pg_advisory_lock({LOCK_ID})"))
            conn.commit()
        try:
            _run(conn)
            post_schema(conn)
            conn.commit()
            ensure_defaults(conn)
            conn.commit()
        finally:
            if pg:
                conn.rollback()
                conn.execute(text(f"SELECT pg_advisory_unlock({LOCK_ID})"))
                conn.commit()


def applied_versions(conn):
    if not ops.has_table(conn, "schema_migrations"):
        return set()
    return {v for (v,) in conn.execute(text("SELECT version FROM schema_migrations"))}


def _stamp(conn, m):
    conn.execute(text("INSERT INTO schema_migrations (version, name, applied_at) VALUES (:v, :n, :t)"),
                 {"v": m.VERSION, "n": m.NAME, "t": utcnow().isoformat(sep=" ")})


def _run(conn):
    from app.db import Base
    existing = set(inspect(conn).get_table_names())
    if "schema_migrations" not in existing:
        conn.execute(text("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, "
                          "name VARCHAR(100) NOT NULL, applied_at TIMESTAMP NOT NULL)"))
        conn.commit()
        if "campaigns" not in existing and "enrollments" not in existing:
            Base.metadata.create_all(conn)
            for m in MIGRATIONS:
                _stamp(conn, m)
            conn.commit()
            return
    done = applied_versions(conn)
    for m in MIGRATIONS:
        if m.VERSION in done:
            continue
        print(f"migration {m.VERSION:04d} {m.NAME}: applying", file=sys.stderr, flush=True)
        try:
            m.upgrade(conn)
            _stamp(conn, m)
            conn.commit()
        except Exception:
            conn.rollback()
            print(f"migration {m.VERSION:04d} {m.NAME}: FAILED, rolled back", file=sys.stderr, flush=True)
            raise
        print(f"migration {m.VERSION:04d} {m.NAME}: done", file=sys.stderr, flush=True)
    # Safety net for tables declared in models after the last migration (no-op normally).
    Base.metadata.create_all(conn, checkfirst=True)
    conn.commit()


# ---------------------------------------------------------------------- idempotent extras

PORTABLE_INDEXES = [
    # The worker's hot path: due enrollments that may still be emailed.
    "CREATE INDEX IF NOT EXISTS ix_enrollments_sendable_due ON enrollments (next_due_at) "
    "WHERE send_flag = TRUE AND replied = FALSE AND bounced = FALSE AND unsubscribed = FALSE "
    "AND needs_verification = FALSE",
    "CREATE INDEX IF NOT EXISTS ix_messages_queued_only ON messages (id) WHERE queued = TRUE",
    "CREATE INDEX IF NOT EXISTS ix_companies_lower_name ON companies (lower(name))",
    "CREATE INDEX IF NOT EXISTS ix_people_lower_name ON people (lower(first_name), lower(last_name))",
    "CREATE INDEX IF NOT EXISTS ix_tasks_open_due ON tasks (due_at) WHERE status = 'open'",
]

POSTGRES_INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_people_attributes_gin ON people USING gin (attributes jsonb_path_ops)",
    "CREATE INDEX IF NOT EXISTS ix_companies_attributes_gin ON companies USING gin (attributes jsonb_path_ops)",
    "CREATE INDEX IF NOT EXISTS ix_deals_attributes_gin ON deals USING gin (attributes jsonb_path_ops)",
    "CREATE INDEX IF NOT EXISTS ix_enrollments_variables_gin ON enrollments USING gin (variables jsonb_path_ops)",
]

TRIGRAM_INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_people_search_trgm ON people USING gin ("
    "(lower(coalesce(first_name, '') || ' ' || coalesce(last_name, '') || ' ' || coalesce(email, '') "
    "|| ' ' || coalesce(phone, ''))) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_companies_search_trgm ON companies USING gin ("
    "(lower(name || ' ' || coalesce(domain, ''))) gin_trgm_ops)",
]


def post_schema(conn):
    for sql in PORTABLE_INDEXES:
        conn.execute(text(sql))
    if ops.is_pg(conn):
        for sql in POSTGRES_INDEXES:
            conn.execute(text(sql))
        if ops.pg_try(conn, "CREATE EXTENSION IF NOT EXISTS pg_trgm"):
            for sql in TRIGRAM_INDEXES:
                ops.pg_try(conn, sql)


# ---------------------------------------------------------------------- default rows

DEFAULT_STAGES = [("New lead", 10, "open"), ("Contacted", 20, "open"), ("Qualified", 40, "open"),
                  ("Proposal sent", 60, "open"), ("Negotiation", 80, "open"), ("Won", 100, "won"),
                  ("Lost", 0, "lost")]


def ensure_defaults(conn):
    from app import config
    from app.db import Base
    t = Base.metadata.tables
    now = utcnow()
    if not conn.execute(text("SELECT 1 FROM pipelines")).first():
        pid = conn.execute(t["pipelines"].insert().values(
            name="Sales pipeline", is_default=True, position=0, created_at=now)).inserted_primary_key[0]
        for i, (name, prob, kind) in enumerate(DEFAULT_STAGES, start=1):
            conn.execute(t["pipeline_stages"].insert().values(
                pipeline_id=pid, name=name, position=i, probability=prob, kind=kind))
    ch = t["channel_accounts"]
    if not conn.execute(text("SELECT 1 FROM channel_accounts WHERE kind = 'email'")).first():
        conn.execute(ch.insert().values(
            kind="email", name="Email (SMTP)", address=config.SENDER_EMAIL or None, external_id=None,
            config={"smtp_host": config.SMTP_HOST, "imap_host": config.IMAP_HOST or ""},
            status="active" if config.SMTP_HOST else "disabled", is_default=True, created_at=now, updated_at=now))
    _ensure_env_mailbox(conn, t["mailboxes"], now)
    wa_from = (config.TWILIO_WHATSAPP_FROM or "").replace("whatsapp:", "")
    if wa_from and not conn.execute(
            text("SELECT 1 FROM channel_accounts WHERE kind = 'whatsapp' AND external_id = :e"),
            {"e": wa_from}).first():
        conn.execute(ch.insert().values(
            kind="whatsapp", name="WhatsApp (Twilio)", address=wa_from, external_id=wa_from,
            config={"provider": "twilio"},
            status="active" if config.TWILIO_AUTH_TOKEN else "disabled",
            is_default=not conn.execute(text("SELECT 1 FROM channel_accounts WHERE kind = 'whatsapp'")).first(),
            created_at=now, updated_at=now))


def _ensure_env_mailbox(conn, mb, now):
    """The SMTP/IMAP account from .env is a mailbox row too (flagged from_env; its passwords stay in .env)."""
    from sqlalchemy import select, update
    from app import config
    if not config.SMTP_HOST:
        return
    email = (config.SENDER_EMAIL or config.SMTP_USER or "").strip().lower()
    if not email:
        return
    row = conn.execute(select(mb.c.id, mb.c.email).where(mb.c.from_env == True)).first()  # noqa: E712
    taken = conn.execute(select(mb.c.id).where(mb.c.email == email)).first()
    if row is None:
        if taken:
            return
        state = {k: conn.execute(text("SELECT value FROM settings WHERE key = :k"), {"k": k}).scalar()
                 for k in ("imap_last_uid", "imap_uidvalidity")}        # keep the reply checker's position
        conn.execute(mb.insert().values(
            name="Default mailbox", email=email, status="active", from_env=True,
            imap_last_uid=state["imap_last_uid"], imap_uidvalidity=state["imap_uidvalidity"],
            created_at=now, updated_at=now))
    elif row.email != email and not taken:
        conn.execute(update(mb).where(mb.c.id == row.id).values(email=email, updated_at=now))
