"""Message attachments: new table `media_files` (files sent over WhatsApp, served to Twilio by token)."""
from app.db import Base
from app.migrations import ops

VERSION = 7
NAME = "media"


def upgrade(conn):
    ops.create_model_table(conn, Base.metadata.tables["media_files"])
