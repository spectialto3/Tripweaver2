"""Synchronous publication unit tests, independent of the async runtime."""
import pytest
from sqlalchemy import select
from app.application.execution import TripExecutionController
from app.contracts.trips import Verdict
from app.db.models import TripHistory
from app.models.schemas import TripPlan
from app.persistence.models import ValidationRecord
from app.persistence.repository import Conflict


def save(c, plan):
    return c.repository.save_artifact(c.task_run_id, c.lease, "plan", "published-test", plan.model_dump(mode="json"))


def test_publication_commits_all_records(execution):
    c, plan = execution
    controller = TripExecutionController(c, None)
    assert controller.publish(save(c, plan)).verdict == Verdict.PASS
    assert c.repository.trip(c.trip_id, c.user_id)["current_version"] == 1
    assert c.repository.run(c.task_run_id)["status"] == "COMPLETED"
    with c.repository.transaction() as s:
        assert s.scalar(select(ValidationRecord)).payload["verdict"] == "PASS"
        assert s.scalar(select(TripHistory)) is None


def test_cancellation_rejects_publish(execution):
    c, plan = execution
    artifact = save(c, plan)
    c.repository.cancel(c.task_run_id, c.user_id)
    with pytest.raises(Conflict): TripExecutionController(c, None).publish(artifact)
    assert not c.repository.versions(c.trip_id)


def test_expired_evidence_is_rechecked_at_publication(execution):
    c, plan = execution
    plan.days[0].routes[0].evidence_ids = ["nonexistent"]
    assert TripExecutionController(c, None).publish(save(c, plan)).verdict == Verdict.UNKNOWN
    assert not c.repository.versions(c.trip_id)
