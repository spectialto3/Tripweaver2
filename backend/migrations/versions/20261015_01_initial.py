"""TripWeaver v2 schema plus legacy application tables.

Revision ID: 20261015_01
"""
from alembic import op
from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, MetaData, String, Table, Text, text
from sqlmodel import SQLModel

from app.db import models as legacy_models
from app.persistence.models import Base

revision = "20261015_01"
down_revision = None
branch_labels = None
depends_on = None


def session_metadata():
    metadata = MetaData()
    Table("agent_sessions", metadata, Column("session_id", String, primary_key=True),
          Column("created_at", DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")),
          Column("updated_at", DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")))
    messages = Table("agent_messages", metadata, Column("id", Integer, primary_key=True, autoincrement=True),
                     Column("session_id", String, ForeignKey("agent_sessions.session_id", ondelete="CASCADE"), nullable=False),
                     Column("message_data", Text, nullable=False),
                     Column("created_at", DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")), sqlite_autoincrement=True)
    Index("idx_agent_messages_session_time", messages.c.session_id, messages.c.created_at)
    return metadata


def upgrade():
    bind = op.get_bind()
    SQLModel.metadata.create_all(bind)
    Base.metadata.create_all(bind)
    session_metadata().create_all(bind)


def downgrade():
    # Preserve legacy account/community/history data on downgrade.
    bind = op.get_bind()
    session_metadata().drop_all(bind)
    Base.metadata.drop_all(bind)
