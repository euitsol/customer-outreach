"""Planned AI calls are tried again after an answering machine or no answer: which try a call is, and whether the
next one was planned."""
from app.migrations import ops

VERSION = 13
NAME = "call_retries"


def upgrade(conn):
    ops.add_column(conn, "planned_calls", "attempt", "INTEGER DEFAULT 1 NOT NULL")
    ops.add_column(conn, "planned_calls", "followed_up", "BOOLEAN DEFAULT FALSE NOT NULL")
