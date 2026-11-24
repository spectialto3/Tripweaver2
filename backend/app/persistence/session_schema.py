"""Pinned SQLAlchemySession schema, kept in sync with openai-agents 0.24.0."""
from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, MetaData, String, Table, Text, text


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
