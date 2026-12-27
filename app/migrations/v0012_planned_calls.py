"""AI agent calls with a time (`planned_calls`), and whether a script promises a summary email."""
from app.db import Base
from app.migrations import ops

VERSION = 12
NAME = "planned_calls"


def upgrade(conn):
    ops.add_column(conn, "call_scripts", "email_after", "BOOLEAN DEFAULT TRUE NOT NULL")
    ops.create_model_table(conn, Base.metadata.tables["planned_calls"])
