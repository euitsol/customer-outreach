"""Phone calls on which Claude does the talking: an `agent_calls` row can belong to a real call and knows whose turn it is."""
from app.db import Base
from app.migrations import ops

VERSION = 11
NAME = "claude_calls"


def upgrade(conn):
    pg = ops.is_pg(conn)
    if ops.add_column(conn, "agent_calls", "call_id",
                      "INTEGER" if pg else "INTEGER REFERENCES calls (id) ON DELETE SET NULL") and pg:
        ops.pg_replace_fk(conn, "agent_calls", "call_id", "calls", "SET NULL")
    ops.add_column(conn, "agent_calls", "turn", "VARCHAR(10)")
    ops.create_model_indexes(conn, Base.metadata.tables["agent_calls"])
