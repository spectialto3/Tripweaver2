"""Persist workflow control state and deterministic observation sequence.

Revision ID: 20261116_02
"""
from alembic import op
from sqlalchemy import Column, Integer, JSON, inspect, text
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261116_02"
down_revision = "20261015_01"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {c["name"] for c in inspect(bind).get_columns("task_runs")}
    if "workflow_state" not in columns:
        op.add_column("task_runs", Column("workflow_state", JSON().with_variant(JSONB(), "postgresql"),
                                          nullable=False, server_default=text("'{}'")))
    columns = {c["name"] for c in inspect(bind).get_columns("tool_observations")}
    if "sequence" not in columns:
        op.add_column("tool_observations", Column("sequence", Integer, nullable=False, server_default="0"))
        bind.execute(text("""UPDATE tool_observations SET sequence = ranked.seq
            FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY trip_id ORDER BY created_at, id) AS seq
                  FROM tool_observations) AS ranked WHERE tool_observations.id = ranked.id"""))
    indexes = {i["name"] for i in inspect(bind).get_indexes("tool_observations")}
    if "uq_observation_trip_sequence" not in indexes:
        op.create_index("uq_observation_trip_sequence", "tool_observations", ["trip_id", "sequence"], unique=True)


def downgrade():
    op.drop_index("uq_observation_trip_sequence", table_name="tool_observations")
    with op.batch_alter_table("tool_observations") as batch:
        batch.drop_column("sequence")
    with op.batch_alter_table("task_runs") as batch:
        batch.drop_column("workflow_state")
