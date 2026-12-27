"""One-to-one emails that go out later: new table `scheduled_emails`."""
from app.db import Base
from app.migrations import ops

VERSION = 9
NAME = "scheduled_emails"


def upgrade(conn):
    ops.create_model_table(conn, Base.metadata.tables["scheduled_emails"])
