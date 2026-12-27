"""The AI calling agent: new tables `call_scripts` (what to talk about) and `agent_calls` (test conversations)."""
from app.db import Base
from app.migrations import ops

VERSION = 10
NAME = "call_agent"


def upgrade(conn):
    for name in ("call_scripts", "agent_calls"):
        ops.create_model_table(conn, Base.metadata.tables[name])
