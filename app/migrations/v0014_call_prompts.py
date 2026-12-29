"""Call scripts can have their own wording of the AI's instructions: only the changed texts, {key: text}."""
from app.db import JSONType
from app.migrations import ops

VERSION = 14
NAME = "call_prompts"


def upgrade(conn):
    ops.add_column(conn, "call_scripts", "prompts", ops.type_ddl(conn, JSONType))
