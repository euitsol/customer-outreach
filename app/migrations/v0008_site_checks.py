"""Website checks: new tables `site_profiles`, `site_checks`, `site_screenshots`."""
from app.db import Base
from app.migrations import ops

VERSION = 8
NAME = "site_checks"


def upgrade(conn):
    for name in ("site_profiles", "site_checks", "site_screenshots"):
        ops.create_model_table(conn, Base.metadata.tables[name])
