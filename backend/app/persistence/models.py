from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from ..contracts.trips import uid, utcnow

Payload = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


class Trip(Base):
    __tablename__ = "trips"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(100), index=True)
    request_id: Mapped[str] = mapped_column(String(100))
    requirements: Mapped[dict] = mapped_column(Payload)
    revision: Mapped[int] = mapped_column(default=0)
    current_version: Mapped[int] = mapped_column(default=0)
    current_plan_id: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("user_id", "request_id"),)


class TaskRun(Base):
    __tablename__ = "task_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id"), index=True)
    request_id: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default="CREATED", index=True)
    stage: Mapped[str] = mapped_column(String(20), default="REQUIREMENTS")
    base_revision: Mapped[int] = mapped_column(default=0)
    input: Mapped[str] = mapped_column(Text)
    requirements: Mapped[dict] = mapped_column(Payload)
    counters: Mapped[dict] = mapped_column(Payload, default=dict)
    # Business control state is authoritative here; UI events are an audit log.
    workflow_state: Mapped[dict] = mapped_column(Payload, default=dict)
    outcome: Mapped[dict | None] = mapped_column(Payload)
    artifact_id: Mapped[str | None] = mapped_column(String(36))
    error: Mapped[str | None] = mapped_column(Text)
    lease: Mapped[str | None] = mapped_column(String(36))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        UniqueConstraint("trip_id", "request_id"),
        Index("uq_trip_active_run", "trip_id", unique=True,
              postgresql_where=text("status IN ('CREATED', 'RUNNING')"),
              sqlite_where=text("status IN ('CREATED', 'RUNNING')")),
    )


class Artifact(Base):
    __tablename__ = "agent_artifacts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("task_runs.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    idempotency_key: Mapped[str] = mapped_column(String(64))
    schema_version: Mapped[int] = mapped_column(default=1)
    payload: Mapped[dict] = mapped_column(Payload)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("run_id", "kind", "idempotency_key"),)


class ValidationRecord(Base):
    __tablename__ = "validation_reports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("task_runs.id"), index=True)
    artifact_id: Mapped[str] = mapped_column(ForeignKey("agent_artifacts.id"))
    payload: Mapped[dict] = mapped_column(Payload)


class PlanVersion(Base):
    __tablename__ = "plan_versions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("task_runs.id"), unique=True)
    version: Mapped[int] = mapped_column(Integer)
    artifact_id: Mapped[str] = mapped_column(ForeignKey("agent_artifacts.id"))
    validation_id: Mapped[str] = mapped_column(ForeignKey("validation_reports.id"))
    payload: Mapped[dict] = mapped_column(Payload)
    diff: Mapped[dict] = mapped_column(Payload)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("trip_id", "version"),)


class TaskEvent(Base):
    __tablename__ = "task_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("task_runs.id"), index=True)
    type: Mapped[str] = mapped_column(String(50))
    payload: Mapped[dict] = mapped_column(Payload)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserPreferences(Base):
    __tablename__ = "user_preferences"
    user_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    preferences: Mapped[list] = mapped_column(Payload, default=list)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ToolObservation(Base):
    __tablename__ = "tool_observations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("task_runs.id"), index=True)
    cache_key: Mapped[str] = mapped_column(String(64), index=True)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    payload: Mapped[dict] = mapped_column(Payload)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (Index("uq_observation_trip_sequence", "trip_id", "sequence", unique=True),)
