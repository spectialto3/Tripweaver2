from datetime import timedelta

import pytest
from sqlalchemy import select

from app.application.execution import TripExecutionController, needs_web_verification
from app.contracts.trips import BudgetLimit, CreateTrip, ManagerOutcome, TripMessage
from app.persistence.models import TaskRun, ToolObservation, Trip, ValidationRecord
from app.persistence.repository import Conflict, NotFound


def test_web_verification_requires_a_user_request_or_a_fact_blocker(execution):
    context, _ = execution
    ordinary = context.requirements
    route_gap = {"blockers": [{"rule": "research_gap", "verdict": "UNKNOWN"}]}
    assert not needs_web_verification(ordinary, "安排杭州普通一日游，包含午餐。", route_gap)
    assert not needs_web_verification(ordinary, "不用查门票价格。", None)
    assert needs_web_verification(ordinary, "请查一下灵隐寺是否需要预约。", route_gap)
    fixed_budget = ordinary.model_copy(update={"budget": BudgetLimit(amount=300)})
    assert needs_web_verification(fixed_budget, "按确认预算规划。",
                                  {"blockers": [{"rule": "budget", "verdict": "UNKNOWN"}]})
    controller = TripExecutionController(context, None)
    assert "没有须网页核验" in controller.refinement_rejection("research", ["核实餐厅价格"], purpose="verify")


class Runtime:
    def __init__(self, c, plan, status="PLAN_READY"):
        self.c, self.plan, self.status = c, plan, status
        self.receipts = []
        self.plan_ids = []

    def save_draft(self, controller, plan):
        c = self.c
        saved = c.repository.save_artifact(c.task_run_id, c.lease, "plan", f"test-plan-{len(self.receipts)}", plan.model_dump(mode="json"))
        receipt = controller.register_draft(saved["id"])
        self.plan_ids.append(saved["id"])
        self.receipts.append(receipt)
        return saved["id"], receipt

    async def run_manager(self, controller, intent):
        if self.status == "ASK_USER":
            return ManagerOutcome(status=self.status, summary="需要补充资料。", questions=["请补齐日期"])
        plan_id, _ = self.save_draft(controller, self.plan)
        return ManagerOutcome(status=self.status, summary="行程安排完整，可交付。", plan_id=plan_id, questions=[])


async def test_publish_is_atomic_and_independent_of_legacy(execution):
    c, plan = execution
    await TripExecutionController(c, Runtime(c, plan)).execute()
    run = c.repository.run(c.task_run_id)
    trip = c.repository.trip(c.trip_id, c.user_id)
    assert run["status"] == "COMPLETED"
    assert trip["current_version"] == 1
    versions = c.repository.versions(c.trip_id)
    assert versions[0]["validation_id"]
    assert versions[0]["artifact_id"] == trip["current_plan_id"]
    from app.db.models import TripHistory
    from sqlalchemy import select
    with c.repository.transaction() as s:
        history = s.scalar(select(TripHistory))
        assert history is None


async def test_failed_validation_never_publishes(execution):
    c, plan = execution
    plan.days[0].routes = []
    runtime = Runtime(c, plan)
    await TripExecutionController(c, runtime).execute()
    assert c.repository.run(c.task_run_id)["status"] == "PARTIAL"
    assert c.repository.versions(c.trip_id) == []
    receipt = runtime.receipts[0]
    assert not receipt["eligible"]
    assert receipt["validation"]["verdict"] == "UNKNOWN"
    assert any(issue["rule"] == "route" for issue in receipt["validation"]["issues"])


async def test_manager_delivers_suggestion_with_opening_hours_unknown(execution):
    c, plan = execution
    with c.repository.transaction() as session:
        observation = session.scalar(select(ToolObservation).where(ToolObservation.run_id == c.task_run_id))
        observation.payload = {
            **observation.payload,
            "facts": [fact for fact in observation.payload["facts"] if fact["field"] != "opening_hours"],
        }
    runtime = Runtime(c, plan)
    await TripExecutionController(c, runtime).execute()

    run = c.repository.run(c.task_run_id)
    assert run["status"] == "COMPLETED"
    assert run["workflow_state"]["delivery_level"] == "SUGGESTED"
    assert run["artifact_id"] == run["outcome"]["plan_id"]
    assert c.repository.artifact(run["artifact_id"], c.trip_id, "plan")["payload"]["days"]
    assert not c.repository.versions(c.trip_id)
    assert len(runtime.receipts) == 1
    assert runtime.receipts[0]["eligible"]
    with c.repository.transaction() as session:
        validation = session.scalar(select(ValidationRecord).where(ValidationRecord.run_id == c.task_run_id))
        assert validation.payload["verdict"] == "UNKNOWN"
        assert any(issue["rule"] == "opening_hours" for issue in validation.payload["issues"])


async def test_manager_can_select_improved_draft_after_route_quality_feedback(execution):
    c, plan = execution
    initial = plan.model_copy(deep=True)
    initial.days[0].routes[0].duration_minutes = 90

    class RevisingRuntime(Runtime):
        async def run_manager(self, controller, intent):
            _, receipt = self.save_draft(controller, initial)
            assert any(issue["rule"] == "long_transfer" for issue in receipt["quality"]["issues"])
            c.repository.update_workflow(c.task_run_id, c.lease, report_ids=initial.report_ids)
            assert controller.refinement_rejection("planning", ["使用备选路线缩短转场。"]) is None
            new_id, receipt = self.save_draft(controller, plan)
            assert receipt["best_deliverable_id"] == new_id
            return ManagerOutcome(status="PLAN_READY", summary="交通安排已修正。", plan_id=new_id, questions=[])

    runtime = RevisingRuntime(c, initial)
    await TripExecutionController(c, runtime).execute()

    assert c.repository.run(c.task_run_id)["status"] == "COMPLETED"
    assert c.repository.versions(c.trip_id)[0]["payload"]["days"][0]["routes"][0]["duration_minutes"] == 30


async def test_manager_failure_during_revision_preserves_first_deliverable(execution):
    c, plan = execution
    worse = plan.model_copy(deep=True)
    worse.days[0].routes = []

    class FailingRuntime(Runtime):
        async def run_manager(self, controller, intent):
            first_id, _ = self.save_draft(controller, plan)
            last_id, receipt = self.save_draft(controller, worse)
            assert last_id != first_id
            assert not receipt["eligible"]
            assert receipt["best_deliverable_id"] == first_id
            raise RuntimeError("revision failed before manager returned")

    runtime = FailingRuntime(c, plan)
    await TripExecutionController(c, runtime).execute()

    run = c.repository.run(c.task_run_id)
    assert run["status"] == "COMPLETED"
    assert run["artifact_id"] == run["outcome"]["plan_id"] == runtime.plan_ids[0]
    assert c.repository.versions(c.trip_id)[0]["artifact_id"] == runtime.plan_ids[0]


async def test_cancel_cannot_publish(execution):
    c, plan = execution
    c.repository.cancel(c.task_run_id, c.user_id)
    await TripExecutionController(c, Runtime(c, plan)).execute()
    assert c.repository.run(c.task_run_id)["status"] == "CANCELLED"
    assert not c.repository.versions(c.trip_id)


async def test_stale_revision_cannot_publish(execution):
    c, plan = execution
    with c.repository.transaction() as s:
        s.get(Trip, c.trip_id).revision += 1
    await TripExecutionController(c, Runtime(c, plan)).execute()
    assert c.repository.run(c.task_run_id)["status"] == "PARTIAL"
    assert not c.repository.versions(c.trip_id)


async def test_waiting_user_resumes_with_new_run(execution):
    c, plan = execution
    await TripExecutionController(c, Runtime(c, plan, "ASK_USER")).execute()
    assert c.repository.run(c.task_run_id)["status"] == "WAITING_USER"
    followup = c.repository.message(c.trip_id, c.user_id, TripMessage(content="补充日期"))
    assert followup["id"] != c.task_run_id
    assert followup["status"] == "CREATED"


def test_resource_ownership(execution):
    c, _ = execution
    with pytest.raises(NotFound): c.repository.trip(c.trip_id, "intruder")
    with pytest.raises(NotFound): c.repository.run(c.task_run_id, "intruder")
    with pytest.raises(NotFound): c.repository.cancel(c.task_run_id, "intruder")


def test_idempotent_creation(repo, sample):
    payload = CreateTrip(requirements=sample[0], request_id="same")
    first = repo.create("owner", payload)
    second = repo.create("owner", payload)
    assert first[0]["id"] == second[0]["id"]
    assert first[1]["id"] == second[1]["id"]


def test_active_run_prevents_new_message(execution):
    c, _ = execution
    with pytest.raises(Conflict): c.repository.message(c.trip_id, c.user_id, TripMessage(content="同时修改"))


def test_constraints_require_confirmation(execution):
    c, plan = execution
    c.repository.cancel(c.task_run_id, c.user_id)
    changed = plan.requirements.model_copy(deep=True)
    changed.travelers = 5
    with pytest.raises(Conflict):
        c.repository.message(c.trip_id, c.user_id, TripMessage(content="修改人数", requirements=changed))
    new = c.repository.message(c.trip_id, c.user_id, TripMessage(content="确认修改人数", requirements=changed, confirm_constraint_changes=True))
    assert new["requirements"]["travelers"] == 5


def test_budget_counters_survive_recovery(execution):
    c, _ = execution
    for _ in range(4): c.repository.consume(c.task_run_id, c.lease, "research", 4)
    with c.repository.transaction() as s:
        run = s.get(TaskRun, c.task_run_id)
        run.heartbeat_at -= timedelta(seconds=70)
    assert c.repository.claim(c.task_run_id, "new-lease")
    with pytest.raises(RuntimeError): c.repository.consume(c.task_run_id, "new-lease", "research", 4)
    with pytest.raises(Conflict): c.repository.check(c.task_run_id, c.lease)


def test_artifacts_idempotent_and_scoped(execution, repo, sample):
    c, plan = execution
    a = repo.save_artifact(c.task_run_id, c.lease, "plan", "same", plan.model_dump(mode="json"))
    b = repo.save_artifact(c.task_run_id, c.lease, "plan", "same", plan.model_dump(mode="json"))
    assert a["id"] == b["id"]
    other, _ = repo.create("other", CreateTrip(requirements=sample[0]))
    with pytest.raises(NotFound): repo.artifact(a["id"], other["id"])


def test_event_replay(execution):
    c, _ = execution
    events = c.repository.events(c.task_run_id)
    after = events[1]["id"]
    assert c.repository.events(c.task_run_id, after) == [e for e in events if e["id"] > after]


def test_sdk_schemas_and_tool_boundaries(execution, offline_sdk_model):
    from app.agents.v2.runtime import SDKRuntime
    c, _ = execution
    runtime = SDKRuntime(c, None, offline_sdk_model)
    assert {tool.name for tool in runtime.manager.tools} >= {"research_trip", "create_or_revise_plan", "inspect_trip"}
    assert not runtime.manager.handoffs
    assert runtime.manager.model_settings.parallel_tool_calls is False
    schema = next(tool.params_json_schema for tool in runtime.manager.tools if tool.name == "research_trip")
    assert schema["properties"]["purpose"]["type"] == "string"
    assert "trip_id" not in schema["properties"]
    assert schema["additionalProperties"] is False
