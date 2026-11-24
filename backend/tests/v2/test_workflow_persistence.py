"""Business state, fencing and deterministic replay independent of model calls."""
from datetime import timedelta
import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
from sqlalchemy import create_engine, inspect, select, text

from app.contracts.trips import CreateTrip, TripMessage, utcnow
from app.persistence.models import TaskEvent, TaskRun, ToolObservation
from app.persistence.repository import BudgetExceeded, Conflict
from app.workers.worker import recover


def expired(repo, run_id):
    with repo.transaction() as session:
        row = session.get(TaskRun, run_id)
        row.deadline_at = utcnow() - timedelta(seconds=5)
        row.heartbeat_at = utcnow() - timedelta(seconds=90)


def test_workflow_state_survives_event_pagination_and_owner_recovery(execution):
    c, _ = execution
    repo = c.repository
    with repo.transaction() as session:
        for i in range(220):
            repo.event(session, c.task_run_id, "diagnostic", {"index": i})
    intent = {"goal": "只改第二天午餐", "changed_dates": ["2026-11-02"]}
    repo.update_workflow(c.task_run_id, c.lease, phase="RESEARCH", research_closed=True, revision_intent=intent)
    assert len(repo.events(c.task_run_id)) == 200
    assert repo.research_closed(c.task_run_id)
    with repo.transaction() as session:
        session.get(TaskRun, c.task_run_id).heartbeat_at -= timedelta(seconds=70)
    assert repo.claim(c.task_run_id, "replacement")
    assert repo.workflow_state(c.task_run_id)["revision_intent"] == intent
    with pytest.raises(Conflict):
        repo.update_workflow(c.task_run_id, c.lease, research_closed=False)


def test_expired_claim_terminal_is_atomic_and_idempotent(repo, sample):
    _, run = repo.create("owner", CreateTrip(requirements=sample[0]))
    assert repo.claim(run["id"], "old")
    expired(repo, run["id"])
    old_deadline = repo.run(run["id"])["deadline_at"]
    assert not repo.claim(run["id"], "replacement")
    assert not repo.expire(run["id"])
    row = repo.run(run["id"])
    assert row["status"] == "FAILED"
    assert row["lease"] is None
    assert row["deadline_at"] == old_deadline
    assert row["workflow_state"]["stop_reason"] == "RUN_TIMEOUT"
    assert len([e for e in repo.events(run["id"]) if e["type"] == "finished"]) == 1
    with pytest.raises(Conflict):
        repo.save_artifact(run["id"], "old", "plan", "late", {})


def test_expired_run_with_checkpoint_becomes_partial(execution):
    c, _ = execution
    expired(c.repository, c.task_run_id)
    assert c.repository.expire(c.task_run_id)
    assert c.repository.run(c.task_run_id)["status"] == "PARTIAL"


def test_heartbeat_does_not_steal_deadline_termination(execution):
    c, _ = execution
    expired(c.repository, c.task_run_id)
    c.repository.heartbeat(c.task_run_id, c.lease)
    assert c.repository.run(c.task_run_id)["status"] == "RUNNING"
    with pytest.raises(TimeoutError):
        c.repository.check(c.task_run_id, c.lease)
    assert c.repository.expire(c.task_run_id)
    with pytest.raises(Conflict):
        c.repository.heartbeat(c.task_run_id, c.lease)


def test_model_usage_is_fenced_persisted_and_not_rolled_back_at_cap(execution):
    c, _ = execution
    repo = c.repository
    assert repo.record_model_usage(c.task_run_id, c.lease, 10, 5, 20) == 15
    assert repo.record_model_usage(c.task_run_id, c.lease, 3, 2, 20) == 20
    with pytest.raises(BudgetExceeded):
        repo.record_model_usage(c.task_run_id, c.lease, 0, 1, 20)
    counts = repo.run(c.task_run_id)["counters"]
    assert counts["model_input_tokens"] == 13
    assert counts["model_output_tokens"] == 8
    with pytest.raises(ValueError):
        repo.record_model_usage(c.task_run_id, c.lease, -1, 0, 20)
    repo.cancel(c.task_run_id, c.user_id)
    with pytest.raises(Conflict):
        repo.record_model_usage(c.task_run_id, c.lease, 1, 0, 20)


def test_observation_sequence_and_destination_scope(execution):
    c, plan = execution
    repo = c.repository
    initial = repo.observations(c.trip_id)
    first = repo.observe(c.task_run_id, c.lease, "one", {"status": "OK"}, return_reference=True)
    second = repo.observe(c.task_run_id, c.lease, "two", {"status": "OK"}, return_reference=True)
    assert second["observation_sequence"] == first["observation_sequence"] + 1
    assert repo.observation_version(c.trip_id) == second["observation_sequence"]
    assert [r["id"] for r in repo.observations(c.trip_id, after_sequence=first["observation_sequence"])] == [second["observation_id"]]
    repo.finish(c.task_run_id, c.lease, "PARTIAL")
    changed = plan.requirements.model_copy(update={"destination": "苏州"})
    next_run = repo.message(c.trip_id, c.user_id, TripMessage(content="更改目的地", requirements=changed, confirm_constraint_changes=True))
    assert repo.claim(next_run["id"], "new")
    latest = repo.observe(next_run["id"], "new", "suzhou", {"status": "OK"}, return_reference=True)
    filtered = repo.observations(c.trip_id, requirements=changed)
    assert [r["id"] for r in filtered] == [latest["observation_id"]]
    assert len(repo.observations(c.trip_id, requirements=plan.requirements)) == len(initial) + 2


class RedisRecorder:
    def __init__(self):
        self.queued = []
        self.released = []

    async def enqueue_job(self, *args, **kwargs):
        self.queued.append((args, kwargs))

    async def eval(self, script, count, key, lease):
        self.released.append((key, lease))
        return 1


async def test_recovery_does_not_enqueue_expired_runs(execution):
    c, _ = execution
    expired(c.repository, c.task_run_id)
    redis = RedisRecorder()
    await recover({"repository": c.repository, "redis": redis})
    await recover({"repository": c.repository, "redis": redis})
    assert redis.queued == []
    assert redis.released == [(f"tripweaver:trip:{c.trip_id}", c.lease)]
    assert c.repository.run(c.task_run_id)["status"] == "PARTIAL"


def test_migration_preserves_old_observations_and_assigns_order():
    engine = create_engine("sqlite://")
    migration_file = Path(__file__).parents[2] / "migrations/versions/20261116_02_workflow_state.py"
    spec = importlib.util.spec_from_file_location("workflow_migration", migration_file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE task_runs (id TEXT PRIMARY KEY)"))
        connection.execute(text("CREATE TABLE tool_observations (id TEXT PRIMARY KEY, trip_id TEXT, created_at TEXT)"))
        connection.execute(text("INSERT INTO task_runs(id) VALUES ('r')"))
        connection.execute(text("INSERT INTO tool_observations VALUES ('b','t','2026-11-16T00:02'),('a','t','2026-11-16T00:01')"))
        with Operations.context(MigrationContext.configure(connection)):
            module.upgrade()
            module.upgrade()  # The initial migration imports current metadata.
        assert connection.execute(text("SELECT id, sequence FROM tool_observations ORDER BY sequence")).all() == [("a", 1), ("b", 2)]
        assert connection.execute(text("SELECT workflow_state FROM task_runs")).scalar_one() == "{}"
        assert "uq_observation_trip_sequence" in {i["name"] for i in inspect(connection).get_indexes("tool_observations")}
    engine.dispose()
