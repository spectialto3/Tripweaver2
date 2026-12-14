from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta, timezone
import hashlib
import json

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..contracts.trips import ACTIVE, CreateTrip, RunStatus, Stage, TripMessage, uid, utcnow
from .models import Artifact, PlanVersion, TaskEvent, TaskRun, ToolObservation, Trip, UserPreferences


class Conflict(ValueError):
    pass


class NotFound(LookupError):
    pass


class BudgetExceeded(RuntimeError):
    pass


def aware(value):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def record(row) -> dict:
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


class Repository:
    def __init__(self, engine, *, require_account=False):
        self.engine = engine
        self.require_account = require_account

    def _account_guard(self, session, user_id):
        if self.require_account:
            from ..db.models import User
            user = session.scalar(select(User).where(User.id == user_id).with_for_update())
            if user is None or not user.is_active:
                raise NotFound("账号不存在或已停用")

    @contextmanager
    def transaction(self):
        with Session(self.engine, expire_on_commit=False) as session, session.begin():
            yield session

    @staticmethod
    def event(session, run_id, event_type, payload):
        session.add(TaskEvent(run_id=run_id, type=event_type, payload=payload))

    def trip(self, trip_id, user_id):
        with self.transaction() as s:
            trip = s.get(Trip, trip_id)
            if trip is None or trip.user_id != user_id:
                raise NotFound("旅行不存在")
            return record(trip)

    def run(self, run_id, user_id=None):
        with self.transaction() as s:
            run = s.get(TaskRun, run_id)
            if run is None or (user_id is not None and s.get(Trip, run.trip_id).user_id != user_id):
                raise NotFound("任务不存在")
            return record(run)

    def request_history(self, run_id, user_id, offset=0, limit=5):
        """Earlier user requests in this trip only; never replay assistant tool history."""
        run = self.run(run_id, user_id)
        with self.transaction() as session:
            rows = session.scalars(select(TaskRun).where(
                TaskRun.trip_id == run["trip_id"], TaskRun.id != run_id,
                TaskRun.created_at <= run["created_at"]
            ).order_by(TaskRun.created_at.desc(), TaskRun.id.desc()).offset(offset).limit(limit + 1)).all()
            return {"requests": [{"run_id": row.id, "message": row.input} for row in rows[:limit]],
                    "next_offset": offset + limit if len(rows) > limit else None}

    def create(self, user_id, payload: CreateTrip):
        with self.transaction() as s:
            self._account_guard(s, user_id)
            existing = s.scalar(select(Trip).where(Trip.user_id == user_id, Trip.request_id == payload.request_id))
            if existing:
                run = s.scalar(select(TaskRun).where(TaskRun.trip_id == existing.id).order_by(TaskRun.created_at))
                if run.requirements != payload.requirements.model_dump(mode="json") or run.input != payload.message:
                    raise Conflict("request_id 已用于不同的创建请求")
                return record(existing), record(run)
            trip = Trip(user_id=user_id, request_id=payload.request_id, requirements=payload.requirements.model_dump(mode="json"))
            s.add(trip)
            s.flush()
            run = TaskRun(trip_id=trip.id, request_id=payload.request_id, input=payload.message, requirements=trip.requirements)
            s.add(run)
            s.flush()
            self.event(s, run.id, "created", {"status": "CREATED"})
            return record(trip), record(run)

    def message(self, trip_id, user_id, payload: TripMessage):
        with self.transaction() as s:
            self._account_guard(s, user_id)
            trip = s.scalar(select(Trip).where(Trip.id == trip_id, Trip.user_id == user_id).with_for_update())
            if trip is None:
                raise NotFound("旅行不存在")
            existing = s.scalar(select(TaskRun).where(TaskRun.trip_id == trip_id, TaskRun.request_id == payload.request_id))
            incoming_edits = payload.card_edits.model_dump(mode="json") if payload.card_edits else None
            if existing:
                if (existing.input != payload.content
                        or (payload.requirements and existing.requirements != payload.requirements.model_dump(mode="json"))
                        or (existing.workflow_state or {}).get("card_edits") != incoming_edits):
                    raise Conflict("request_id 已用于不同的消息")
                return record(existing)
            if s.scalar(select(TaskRun.id).where(TaskRun.trip_id == trip_id, TaskRun.status.in_(ACTIVE))):
                raise Conflict("此旅行已有活动任务，请先等待或取消")
            requirements = payload.requirements.model_dump(mode="json") if payload.requirements else trip.requirements
            old = trip.requirements
            protected = ("destination", "start_date", "end_date", "days", "travelers", "rooms", "budget", "hard_constraints",
                         "transportation", "daily_start", "daily_end", "meals", "overnight", "activity_required")
            changes = any(old.get(k) != requirements.get(k) for k in protected if old.get(k) not in (None, [], ""))
            if changes and not payload.confirm_constraint_changes:
                raise Conflict("修改已确认的日期、人数、预算或硬约束需要明确确认")
            trip.requirements = requirements
            trip.revision += 1
            initial_state = {"card_edits": incoming_edits} if incoming_edits else {}
            run = TaskRun(trip_id=trip_id, request_id=payload.request_id, input=payload.content,
                          base_revision=trip.revision, requirements=requirements, workflow_state=initial_state)
            s.add(run)
            s.flush()
            self.event(s, run.id, "created", {"status": "CREATED", "constraint_changes_confirmed": changes})
            return record(run)

    def claim(self, run_id, lease):
        now = utcnow()
        with self.transaction() as s:
            run = s.scalar(select(TaskRun).where(TaskRun.id == run_id).with_for_update())
            if not run or run.status not in ACTIVE:
                return False
            if run.deadline_at and aware(run.deadline_at) <= now:
                self._expire_locked(s, run)
                return False
            if run.lease and run.heartbeat_at and aware(run.heartbeat_at) > now - timedelta(seconds=60):
                return False
            run.status, run.lease, run.heartbeat_at = "RUNNING", lease, now
            if run.started_at is None:
                from ..config import get_settings
                timeout = get_settings().run_timeout_seconds
                run.started_at = now
                if run.deadline_at is None and timeout > 0:
                    run.deadline_at = now + timedelta(seconds=timeout)
            self.event(s, run_id, "running", {"status": "RUNNING"})
            return True

    def guard(self, s, run_id, lease):
        run = s.scalar(select(TaskRun).where(TaskRun.id == run_id).with_for_update())
        if not run or run.status != "RUNNING" or run.lease != lease:
            raise Conflict("任务已取消或执行租约已失效")
        if run.deadline_at is not None and aware(run.deadline_at) <= utcnow():
            raise TimeoutError("任务已达到配置的运行时间上限")
        return run

    def check(self, run_id, lease):
        with self.transaction() as s:
            return record(self.guard(s, run_id, lease))

    def heartbeat(self, run_id, lease):
        with self.transaction() as s:
            # Deadline termination belongs to the controller/recovery scanner.
            # Raising TimeoutError here used to cancel the controller first.
            run = s.scalar(select(TaskRun).where(TaskRun.id == run_id).with_for_update())
            if not run or run.status != "RUNNING" or run.lease != lease:
                raise Conflict("任务执行租约已失效")
            run.heartbeat_at = utcnow()

    def workflow_state(self, run_id):
        return dict(self.run(run_id).get("workflow_state") or {})

    def update_workflow(self, run_id, lease, **changes):
        """Persist fenced business state independently of event pagination."""
        with self.transaction() as s:
            run = self.guard(s, run_id, lease)
            run.workflow_state = {**(run.workflow_state or {}), **changes}
            return dict(run.workflow_state)

    def research_closed(self, run_id):
        return bool(self.workflow_state(run_id).get("research_closed"))

    def _expire_locked(self, session, run):
        partial_ids = list(session.scalars(select(Artifact.id).where(Artifact.run_id == run.id)
                                          .order_by(Artifact.created_at.desc(), Artifact.id.desc()).limit(12)))
        run.status = "PARTIAL" if partial_ids else "FAILED"
        run.lease = None
        run.error = "任务达到运行时间上限，已停止执行；已保存资料仍可查看。"
        run.workflow_state = {**(run.workflow_state or {}), "phase": "TERMINAL", "stop_reason": "RUN_TIMEOUT"}
        self.event(session, run.id, "finished", {"status": run.status, "error": run.error,
                   "failure": {"code": "RUN_TIMEOUT", "stage": run.stage, "message": run.error,
                               "recoverable": True, "elapsed_seconds": round((utcnow() - aware(run.started_at)).total_seconds(), 1) if run.started_at else 0,
                               "partial_artifact_ids": partial_ids}})

    def expire(self, run_id):
        """Atomically fence an expired owner; never extends its original budget."""
        with self.transaction() as s:
            run = s.scalar(select(TaskRun).where(TaskRun.id == run_id).with_for_update())
            if not run or run.status not in ACTIVE or not run.deadline_at or aware(run.deadline_at) > utcnow():
                return False
            self._expire_locked(s, run)
            return True

    def consume(self, run_id, lease, kind, limit):
        with self.transaction() as s:
            run = self.guard(s, run_id, lease)
            counters = dict(run.counters)
            if counters.get(kind, 0) >= limit:
                raise BudgetExceeded(f"{kind} 调用预算已耗尽")
            counters[kind] = counters.get(kind, 0) + 1
            run.counters = counters
            if kind in ("research", "planning"):
                run.stage = "RESEARCH" if kind == "research" else "PLANNING"
                self.event(s, run_id, "stage", {"stage": run.stage, "calls": counters[kind]})
            return counters[kind]

    def record_model_usage(self, run_id, lease, input_tokens, output_tokens, limit, *, phase=None, cached_tokens=0,
                           reasoning_tokens=0, enforce_limit=True):
        """Commit actual usage before rejecting further model work at the cap."""
        if any(not isinstance(value, int) or isinstance(value, bool) or value < 0
               for value in (input_tokens, output_tokens)) or limit <= 0:
            raise ValueError("模型用量或预算格式无效")
        with self.transaction() as session:
            run = self.guard(session, run_id, lease)
            counters = dict(run.counters)
            counters["model_input_tokens"] = counters.get("model_input_tokens", 0) + input_tokens
            counters["model_output_tokens"] = counters.get("model_output_tokens", 0) + output_tokens
            run.counters = counters
            total = counters["model_input_tokens"] + counters["model_output_tokens"]
            if phase:
                state = dict(run.workflow_state or {})
                usage = dict(state.get("model_usage_by_phase", {}))
                previous = usage.get(phase, {})
                usage[phase] = {"input_tokens": previous.get("input_tokens", 0) + input_tokens,
                                "output_tokens": previous.get("output_tokens", 0) + output_tokens,
                                "total_tokens": previous.get("total_tokens", 0) + input_tokens + output_tokens,
                                "cached_tokens": previous.get("cached_tokens", 0) + max(0, int(cached_tokens or 0)),
                                "reasoning_tokens": previous.get("reasoning_tokens", 0) + max(0, int(reasoning_tokens or 0))}
                state["model_usage_by_phase"] = usage
                if total > limit:
                    state["model_budget_exceeded"] = True
                run.workflow_state = state
        # Raise after commit: an exception inside transaction() would erase the
        # very usage that caused the budget to be exceeded.
        if total > limit and enforce_limit:
            raise BudgetExceeded("模型 token 总预算已耗尽")
        return total

    def stage(self, run_id, lease, stage):
        with self.transaction() as s:
            run = self.guard(s, run_id, lease)
            run.stage = stage
            run.workflow_state = {**(run.workflow_state or {}), "phase": stage}
            self.event(s, run_id, "stage", {"stage": stage})

    def save_artifact(self, run_id, lease, kind, key, payload):
        with self.transaction() as s:
            run = self.guard(s, run_id, lease)
            previous = s.scalar(select(Artifact).where(Artifact.run_id == run_id, Artifact.kind == kind, Artifact.idempotency_key == key))
            if previous:
                return record(previous)
            artifact = Artifact(trip_id=run.trip_id, run_id=run_id, kind=kind, idempotency_key=key, payload=payload)
            s.add(artifact)
            s.flush()
            if kind == "plan" and not (run.workflow_state or {}).get("best_deliverable"):
                run.artifact_id = artifact.id
            self.event(s, run_id, f"{kind}_ready", {"artifact_id": artifact.id})
            return record(artifact)

    def artifact(self, artifact_id, trip_id, kind=None):
        with self.transaction() as s:
            a = s.get(Artifact, artifact_id)
            if a is None or a.trip_id != trip_id or (kind and a.kind != kind):
                raise NotFound("产物不存在或不属于当前旅行")
            return record(a)

    def reusable_artifact(self, run_id, kind, key):
        with self.transaction() as s:
            artifact = s.scalar(select(Artifact).where(Artifact.run_id == run_id, Artifact.kind == kind, Artifact.idempotency_key == key))
            return record(artifact) if artifact else None

    def artifacts(self, trip_id, kind=None):
        with self.transaction() as s:
            q = select(Artifact).where(Artifact.trip_id == trip_id)
            if kind:
                q = q.where(Artifact.kind == kind)
            return [record(a) for a in s.scalars(q.order_by(Artifact.created_at))]

    def observe(self, run_id, lease, key, payload, checkpoint=None, *, return_reference=False):
        with self.transaction() as s:
            run = self.guard(s, run_id, lease)
            # Serialize sequence assignment per trip. This also makes history
            # replay deterministic when concurrent batch queries complete.
            s.scalar(select(Trip).where(Trip.id == run.trip_id).with_for_update())
            sequence = (s.scalar(select(func.max(ToolObservation.sequence)).where(ToolObservation.trip_id == run.trip_id)) or 0) + 1
            observation = ToolObservation(trip_id=run.trip_id, run_id=run_id, cache_key=key, payload=payload, sequence=sequence)
            s.add(observation)
            s.flush()
            self.event(s, run_id, "tool_observation", {"observation_id": observation.id, "status": payload.get("status"),
                       "operation": payload.get("operation"), "query": payload.get("query"), "purpose": payload.get("purpose"),
                       "source": payload.get("source", "").split("?")[0], "provider_code": payload.get("provider_code"),
                       "retryable": payload.get("retryable", False), "attempts": payload.get("attempts", 0), "error": payload.get("error")})
            reference = {"observation_id": observation.id, "observation_sequence": sequence}
            if checkpoint:
                artifact = Artifact(trip_id=run.trip_id, run_id=run_id, kind="research", idempotency_key="checkpoint:" + observation.id, payload=checkpoint)
                s.add(artifact)
                s.flush()
                reference.update(artifact_id=artifact.id, report_id=artifact.id, report_status="PARTIAL")
                self.event(s, run_id, "research_ready", {"artifact_id": artifact.id, "partial": True, "summary": checkpoint["summary"]})
            # Commit the exact reference alongside the observation and checkpoint.
            # Cached responses must return the same ID, not a later checkpoint.
            observation.payload = {**payload, **reference}
            return reference if return_reference else observation.id

    def observations(self, trip_id, *, run_id=None, requirements=None, after_sequence=0):
        with self.transaction() as s:
            query = select(ToolObservation).where(ToolObservation.trip_id == trip_id,
                                                 ToolObservation.sequence > after_sequence)
            if run_id is not None:
                query = query.where(ToolObservation.run_id == run_id)
            rows = list(s.scalars(query.order_by(ToolObservation.sequence, ToolObservation.id)))
            if requirements is not None:
                req = requirements.model_dump(mode="json") if hasattr(requirements, "model_dump") else requirements
                destination = str(req.get("destination") or "").strip().casefold()
                # Reuse same-city historical evidence, never silently mix a
                # previous destination after confirmed requirement changes.
                sources = {r.id: r.requirements for r in s.scalars(select(TaskRun).where(TaskRun.trip_id == trip_id))}
                rows = [r for r in rows if str(sources.get(r.run_id, {}).get("destination") or "").strip().casefold() == destination]
            return [record(a) for a in rows]

    def observation_version(self, trip_id):
        with self.transaction() as s:
            return s.scalar(select(func.max(ToolObservation.sequence)).where(ToolObservation.trip_id == trip_id)) or 0

    def finish(self, run_id, lease, status, outcome=None, error=None, failure=None):
        with self.transaction() as s:
            run = s.scalar(select(TaskRun).where(TaskRun.id == run_id).with_for_update())
            if not run or run.status != "RUNNING" or run.lease != lease:
                return
            run.status, run.outcome, run.error = str(status), outcome, error
            run.lease = None
            run.workflow_state = {**(run.workflow_state or {}), "phase": "TERMINAL", "terminal_status": run.status}
            self.event(s, run_id, "finished", {"status": run.status, "outcome": outcome, "error": error, "failure": failure})

    def telemetry(self, run_id, lease, event_type, payload):
        # Deadline telemetry cannot change artifacts or bypass a lost lease.
        with self.transaction() as s:
            run = s.scalar(select(TaskRun).where(TaskRun.id == run_id).with_for_update())
            if run and run.status == "RUNNING" and run.lease == lease:
                self.event(s, run_id, event_type, payload)

    def cancel(self, run_id, user_id):
        self.run(run_id, user_id)
        with self.transaction() as s:
            run = s.scalar(select(TaskRun).where(TaskRun.id == run_id).with_for_update())
            if run.status in ACTIVE:
                run.status, run.lease = "CANCELLED", None
                run.workflow_state = {**(run.workflow_state or {}), "phase": "TERMINAL", "stop_reason": "USER_CANCELLED"}
                self.event(s, run_id, "finished", {"status": "CANCELLED"})
            return record(run)

    def events(self, run_id, after=0):
        with self.transaction() as s:
            return [record(e) for e in s.scalars(select(TaskEvent).where(TaskEvent.run_id == run_id, TaskEvent.id > after).order_by(TaskEvent.id).limit(200))]

    def versions(self, trip_id):
        with self.transaction() as s:
            return [record(v) for v in s.scalars(select(PlanVersion).where(PlanVersion.trip_id == trip_id).order_by(PlanVersion.version))]

    def pending(self):
        with self.transaction() as s:
            return [record(r) for r in s.scalars(select(TaskRun).where(TaskRun.status.in_(ACTIVE)).order_by(TaskRun.created_at).limit(100))]

    def snapshot(self, trip_id, user_id):
        trip = self.trip(trip_id, user_id)
        with self.transaction() as s:
            run = s.scalar(select(TaskRun).where(TaskRun.trip_id == trip_id).order_by(TaskRun.created_at.desc()))
            trip["latest_run"] = record(run) if run else None
            if trip["latest_run"]:
                trip["latest_run"].pop("lease", None)
        trip["versions"] = [{"version": v["version"], "artifact_id": v["artifact_id"], "created_at": v["created_at"]} for v in self.versions(trip_id)]
        research = self.artifacts(trip_id, "research")
        latest_checkpoints = {a["run_id"]: a["id"] for a in research if a["idempotency_key"].startswith("checkpoint:")}
        trip["research"] = [{"artifact_id": a["id"], "summary": a["payload"].get("summary", ""),
                            "partial": bool(a["payload"].get("missing_facts"))} for a in research
                           if not a["idempotency_key"].startswith("checkpoint:") or latest_checkpoints[a["run_id"]] == a["id"]][-12:]
        return trip
