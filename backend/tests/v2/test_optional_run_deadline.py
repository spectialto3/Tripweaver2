"""Wall-clock policy is optional and never reinterpreted during recovery."""
from datetime import timedelta

from pydantic import ValidationError
import pytest

from app.application.execution import TripExecutionController
from app.config import Settings, get_settings
from app.contracts.trips import CreateTrip, ManagerOutcome, utcnow
from app.persistence.models import TaskRun
from app.persistence.repository import Conflict, aware
from app.tools.travel import RunContext


TIMEOUT_FIELDS = ("run_timeout_seconds", "research_timeout_seconds",
                  "research_assessment_timeout_seconds", "planning_final_timeout_seconds")


def test_wall_clock_configuration_defaults_are_disabled():
    assert all(Settings.model_fields[name].default == 0 for name in TIMEOUT_FIELDS)


@pytest.mark.parametrize("field", TIMEOUT_FIELDS)
@pytest.mark.parametrize("value", [-1, float("inf"), float("nan")])
def test_timeouts_reject_negative_or_nonfinite_values(field, value):
    with pytest.raises(ValidationError):
        Settings(**{field: value})


def claimed(repo, sample):
    trip, run = repo.create("owner", CreateTrip(requirements=sample[0]))
    assert repo.claim(run["id"], "lease")
    return trip, repo.run(run["id"])


def stale_owner(repo, run_id):
    with repo.transaction() as session:
        session.get(TaskRun, run_id).heartbeat_at = utcnow() - timedelta(seconds=90)


def test_disabled_deadline_survives_old_three_minute_boundary(repo, sample, monkeypatch):
    monkeypatch.setattr(get_settings(), "run_timeout_seconds", 0)
    _, run = claimed(repo, sample)
    assert run["started_at"] is not None and run["deadline_at"] is None
    with repo.transaction() as session:
        session.get(TaskRun, run["id"]).started_at = utcnow() - timedelta(hours=2)
    assert repo.check(run["id"], "lease")["status"] == "RUNNING"
    assert not repo.expire(run["id"])
    assert repo.consume(run["id"], "lease", "planning", 3) == 1


def test_recovery_does_not_add_new_deadline_to_previously_unlimited_run(repo, sample, monkeypatch):
    monkeypatch.setattr(get_settings(), "run_timeout_seconds", 0)
    _, run = claimed(repo, sample)
    started = run["started_at"]
    stale_owner(repo, run["id"])
    monkeypatch.setattr(get_settings(), "run_timeout_seconds", 60)
    assert repo.claim(run["id"], "recovered")
    recovered = repo.run(run["id"])
    assert recovered["deadline_at"] is None and recovered["started_at"] == started
    with pytest.raises(Conflict):
        repo.check(run["id"], "lease")
    assert repo.check(run["id"], "recovered")["status"] == "RUNNING"


def test_finite_deadline_is_created_once_and_not_extended_by_recovery(repo, sample, monkeypatch):
    monkeypatch.setattr(get_settings(), "run_timeout_seconds", 600)
    _, run = claimed(repo, sample)
    assert (aware(run["deadline_at"]) - aware(run["started_at"])).total_seconds() == 600
    stale_owner(repo, run["id"])
    monkeypatch.setattr(get_settings(), "run_timeout_seconds", 0)
    assert repo.claim(run["id"], "recovered")
    assert repo.run(run["id"])["deadline_at"] == run["deadline_at"]


def test_finite_expiry_still_fences_owner_and_finishes_once(repo, sample, monkeypatch):
    monkeypatch.setattr(get_settings(), "run_timeout_seconds", 600)
    _, run = claimed(repo, sample)
    with repo.transaction() as session:
        session.get(TaskRun, run["id"]).deadline_at = utcnow() - timedelta(seconds=1)
    with pytest.raises(TimeoutError, match="配置的运行时间上限"):
        repo.check(run["id"], "lease")
    assert repo.expire(run["id"])
    assert not repo.expire(run["id"])
    assert repo.run(run["id"])["status"] == "FAILED"
    assert len([e for e in repo.events(run["id"]) if e["type"] == "finished"]) == 1


def test_cancel_remains_effective_without_a_deadline(repo, sample, monkeypatch):
    monkeypatch.setattr(get_settings(), "run_timeout_seconds", 0)
    _, run = claimed(repo, sample)
    repo.cancel(run["id"], "owner")
    with pytest.raises(Conflict):
        repo.check(run["id"], "lease")
    assert not repo.claim(run["id"], "new-owner")


async def test_controller_executes_unlimited_run_started_more_than_180_seconds_ago(repo, sample, monkeypatch):
    monkeypatch.setattr(get_settings(), "run_timeout_seconds", 0)
    trip, run = claimed(repo, sample)
    with repo.transaction() as session:
        session.get(TaskRun, run["id"]).started_at = utcnow() - timedelta(minutes=20)
    context = RunContext(trip["id"], run["id"], "owner", "lease", repo, None, None)

    class Runtime:
        called = False

        async def run_manager(self, controller, intent):
            self.called = True
            context.check()
            return ManagerOutcome(status="PARTIAL", summary="已有资料已交付", questions=[])

    runtime = Runtime()
    await TripExecutionController(context, runtime).execute()
    assert runtime.called
    assert repo.run(run["id"])["status"] == "PARTIAL"
    finished = [e for e in repo.events(run["id"]) if e["type"] == "finished"]
    assert finished and finished[-1]["payload"].get("failure") is None
