"""Voice calls: new table `calls` (one row per call placed from the panel's softphone)."""
from app.db import Base
from app.migrations import ops

VERSION = 6
NAME = "calls"


def upgrade(conn):
    ops.create_model_table(conn, Base.metadata.tables["calls"])
