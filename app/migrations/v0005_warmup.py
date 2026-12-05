"""Mailbox warm-up.

* `mailboxes`: volume ramp (warmup_enabled, warmup_start_date, warmup_start_limit, warmup_increase,
  warmup_target), warm-up emails to seed addresses (warmup_seed, warmup_planned_on) and warmup_note.
* New tables `warmup_seeds` (the team's own addresses), `warmup_texts` (the message library the planner
  picks from) and `warmup_emails` (warm-up emails both ways, one or more recipients each).
"""
from app.db import Base
from app.migrations import ops

VERSION = 5
NAME = "warmup"


def upgrade(conn):
    md = Base.metadata
    ops.add_column(conn, "mailboxes", "warmup_enabled", "BOOLEAN DEFAULT FALSE NOT NULL")
    ops.add_column(conn, "mailboxes", "warmup_start_date", "DATE")
    ops.add_column(conn, "mailboxes", "warmup_start_limit", "INTEGER")
    ops.add_column(conn, "mailboxes", "warmup_increase", "INTEGER")
    ops.add_column(conn, "mailboxes", "warmup_target", "INTEGER")
    ops.add_column(conn, "mailboxes", "warmup_seed", "BOOLEAN DEFAULT FALSE NOT NULL")
    ops.add_column(conn, "mailboxes", "warmup_planned_on", "DATE")
    ops.add_column(conn, "mailboxes", "warmup_note", "VARCHAR(300)")
    ops.create_model_table(conn, md.tables["warmup_seeds"])
    ops.create_model_table(conn, md.tables["warmup_texts"])
    ops.create_model_table(conn, md.tables["warmup_emails"])
    # databases that ran an early copy of this migration
    ops.add_column(conn, "warmup_emails", "recipients", "TEXT")
    ops.add_column(conn, "warmup_emails", "recipient_count", "INTEGER DEFAULT 1 NOT NULL")
    ops.add_column(conn, "warmup_emails", "text_id", "INTEGER REFERENCES warmup_texts(id) ON DELETE SET NULL")
