"""Saved drafts and checks survive Manager-directed revisions and failures."""
import asyncio
from datetime import timedelta

from sqlalchemy import select
import pytest

from app.application.execution import TripExecutionController
from app.application.model_budget import ModelRequestBudgetExceeded
from app.contracts.trips import ManagerOutcome, utcnow
from app.persistence.models import ValidationRecord
from app.persistence.repository import BudgetExceeded, Conflict


def validations(c):
    with c.repository.transaction() as session:
        return [row.payload for row in session.scalars(select(ValidationRecord).where(ValidationRecord.run_id == c.task_run_id))]


def quality(monkeypatch, rule):
    monkeypatch.setattr("app.domain.itinerary_quality.assess_quality", lambda *args: {
        "issues": [{"rule": rule, "severity": "warning", "message": "质量建议"}],
        "status": "NEEDS_REVIEW",
    })


class Runtime:
    def __init__(self, c, plan, second=None):
        self.c, self.plan, self.second, self.receipts = c, plan, second, []

    def save(self, controller, plan, key):
        c = self.c
        artifact = c.repository.save_artifact(c.task_run_id, c.lease, "plan", key, plan.model_dump(mode="json"))
        self.receipts.append(controller.register_draft(artifact["id"]))
        return artifact

    async def refine(self, controller):
        assert validations(self.c), "The first draft must be audited before any retry."
        if isinstance(self.second, BaseException):
            raise self.second
        self.revised = self.save(controller, self.second, "manager-revision")
        return self.revised["id"]

    async def run_manager(self, controller, intent):
        self.saved = self.save(controller, self.plan, "first")
        selected_id = self.saved["id"] if self.second is None else await self.refine(controller)
        return ManagerOutcome(status="PLAN_READY", summary="建议", plan_id=selected_id, questions=[])


async def test_manager_accepts_scenic_family_advice_without_regenerating(execution, monkeypatch):
    c, plan = execution
    quality(monkeypatch, "scenic_family")
    runtime = Runtime(c, plan)
    await TripExecutionController(c, runtime).execute()
    assert len(runtime.receipts) == 1
    assert c.repository.run(c.task_run_id)["status"] == "COMPLETED"
    assert validations(c)[0]["verdict"] == "PASS"
    assert c.repository.workflow_state(c.task_run_id)["best_deliverable"]["artifact_id"] == runtime.saved["id"]


@pytest.mark.parametrize("rule", ["scenic_family", "travel_ratio"])
async def test_unknown_routes_are_included_in_manager_tool_receipt(execution, monkeypatch, rule):
    c, plan = execution
    plan.days[0].routes = []
    quality(monkeypatch, rule)
    runtime = Runtime(c, plan)
    await TripExecutionController(c, runtime).execute()
    assert validations(c)[0]["verdict"] == "UNKNOWN"
    assert not runtime.receipts[0]["eligible"]
    assert any(issue["rule"] == "route" and issue["verdict"] == "UNKNOWN"
               for issue in runtime.receipts[0]["validation"]["issues"])
    assert c.repository.run(c.task_run_id)["outcome"]["plan_id"] == runtime.saved["id"]
    assert c.repository.versions(c.trip_id) == []


async def test_budget_error_after_saved_unknown_keeps_plan_and_validation(execution, monkeypatch):
    c, plan = execution
    plan.days[0].routes = []
    quality(monkeypatch, "scenic_family")
    runtime = Runtime(c, plan, BudgetExceeded("stop"))
    await TripExecutionController(c, runtime).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "PARTIAL"
    assert run["outcome"]["status"] == "PARTIAL"
    assert run["outcome"]["plan_id"] == runtime.saved["id"]
    assert validations(c)[-1]["verdict"] == "UNKNOWN"
    assert run["workflow_state"]["delivery_level"] == "BLOCKED"
    assert not c.repository.versions(c.trip_id)


async def test_manager_revision_failure_preserves_saved_draft_and_validation(execution, monkeypatch):
    c, plan = execution
    quality(monkeypatch, "travel_ratio")
    runtime = Runtime(c, plan, RuntimeError("optional failure"))
    await TripExecutionController(c, runtime).execute()
    run = c.repository.run(c.task_run_id)
    assert len(runtime.receipts) == 1
    assert run["outcome"]["plan_id"] == runtime.saved["id"]
    assert validations(c)[-1]["verdict"] == "PASS"
    assert run["status"] == "COMPLETED" and run["workflow_state"]["delivery_level"] == "VERIFIED"
    assert c.repository.events(c.task_run_id)[-1]["payload"]["failure"]["code"] == "EXECUTION_ERROR"
    assert c.repository.versions(c.trip_id)[0]["artifact_id"] == runtime.saved["id"]


@pytest.mark.parametrize("verdict", ["UNKNOWN", "FAIL"])
async def test_invalid_manager_revision_keeps_both_drafts_and_delivers_first(execution, monkeypatch, verdict):
    c, plan = execution
    quality(monkeypatch, "travel_ratio")
    revised = plan.model_copy(deep=True)
    if verdict == "UNKNOWN":
        revised.days[0].routes = []
    else:
        revised.days[0].activities[1].start = revised.days[0].activities[0].start
    runtime = Runtime(c, plan, revised)
    await TripExecutionController(c, runtime).execute()
    run = c.repository.run(c.task_run_id)
    assert len(runtime.receipts) == 2
    assert run["status"] == "COMPLETED" and run["outcome"]["plan_id"] == runtime.saved["id"]
    assert any(record["verdict"] == verdict for record in validations(c))
    assert c.repository.artifact(runtime.saved["id"], c.trip_id, "plan")
    assert c.repository.artifact(runtime.revised["id"], c.trip_id, "plan")
    assert c.repository.versions(c.trip_id)[0]["artifact_id"] == runtime.saved["id"]


async def test_request_admission_error_has_distinct_diagnostics_and_keeps_plan(execution, monkeypatch):
    c, plan = execution
    plan.days[0].routes = []
    quality(monkeypatch, "scenic_family")
    runtime = Runtime(c, plan, ModelRequestBudgetExceeded("repair", estimated_input=4200, remaining=3000))
    await TripExecutionController(c, runtime).execute()
    failure = c.repository.events(c.task_run_id)[-1]["payload"]["failure"]
    assert failure["code"] == "MODEL_REQUEST_BUDGET_INSUFFICIENT"
    assert failure["diagnostics"]["phase"] == "repair"
    assert failure["diagnostics"]["estimated_input_tokens"] == 4200
    assert c.repository.run(c.task_run_id)["outcome"]["plan_id"] == runtime.saved["id"]


async def test_expired_draft_evidence_is_rechecked_after_manager_revision_failure(execution, monkeypatch):
    c, plan = execution
    quality(monkeypatch, "travel_ratio")

    class ExpiringRuntime(Runtime):
        async def refine(self, controller):
            expired = [fact.model_copy(update={"expires_at": utcnow() - timedelta(seconds=1)}).model_dump(mode="json")
                       for fact in c.evidence().values() if fact.field == "poi"]
            c.repository.observe(c.task_run_id, c.lease, "expire-poi", {"facts": expired})
            c.projection.invalidate()
            raise RuntimeError("optional failure")

    runtime = ExpiringRuntime(c, plan, RuntimeError("revision failure"))
    await TripExecutionController(c, runtime).execute()
    assert c.repository.run(c.task_run_id)["status"] == "PARTIAL"
    artifact = c.repository.artifact(runtime.saved["id"], c.trip_id, "plan")
    assert TripExecutionController(c, runtime).validate(artifact)[1].verdict == "UNKNOWN"
    assert not c.repository.versions(c.trip_id)


async def test_manager_revision_cancellation_does_not_publish_saved_draft(execution, monkeypatch):
    c, plan = execution
    quality(monkeypatch, "travel_ratio")

    class CancelledRuntime(Runtime):
        async def refine(self, controller):
            c.repository.cancel(c.task_run_id, c.user_id)
            raise Conflict("cancelled")

    await TripExecutionController(c, CancelledRuntime(c, plan, RuntimeError("revision failure"))).execute()
    assert c.repository.run(c.task_run_id)["status"] == "CANCELLED"
    assert not c.repository.versions(c.trip_id)


async def test_refinement_is_rejected_before_it_can_spend_the_delivery_budget(execution, monkeypatch):
    from app.config import get_settings

    c, plan = execution
    quality(monkeypatch, "travel_ratio")

    class UnavailableManager(Runtime):
        async def run_manager(self, controller, intent):
            self.saved = self.save(controller, self.plan, "first")
            repo = c.repository
            repo.update_workflow(c.task_run_id, c.lease, report_ids=plan.report_ids)
            limit = get_settings().model_token_budget
            repo.record_model_usage(c.task_run_id, c.lease, limit - 1000, 0, limit, phase="manager")
            reason = controller.refinement_rejection("planning", ["缩短转场耗时。"])
            assert reason and "额度不足" in reason
            assert not repo.workflow_state(c.task_run_id).get("refinement")
            return ManagerOutcome(status="PLAN_READY", summary="保留初稿。", plan_id=self.saved["id"], questions=[])

    runtime = UnavailableManager(c, plan)
    await TripExecutionController(c, runtime).execute()
    assert len(runtime.receipts) == 1
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "COMPLETED"
    assert run["outcome"]["plan_id"] == runtime.saved["id"]
    assert validations(c)[-1]["verdict"] == "PASS"


async def test_manager_may_accept_an_advisory_quality_warning(execution, monkeypatch):
    c, plan = execution
    quality(monkeypatch, "travel_ratio")
    runtime = Runtime(c, plan)
    await TripExecutionController(c, runtime).execute()
    assert len(runtime.receipts) == 1
    assert runtime.receipts[0]["quality"]["issues"][0]["rule"] == "travel_ratio"
    assert c.repository.run(c.task_run_id)["status"] == "COMPLETED"


async def test_worker_cancellation_is_not_converted_to_partial_completion(execution, monkeypatch):
    c, plan = execution
    quality(monkeypatch, "travel_ratio")
    runtime = Runtime(c, plan, asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await TripExecutionController(c, runtime).execute()
    assert c.repository.run(c.task_run_id)["status"] == "RUNNING"
    assert validations(c)[0]["verdict"] == "PASS"
    assert not c.repository.versions(c.trip_id)
