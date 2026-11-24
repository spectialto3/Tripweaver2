"""A looping planner must yield a decision, without inventing missing proof."""
import asyncio
from datetime import timedelta
import json

from agents import ModelResponse, Usage, set_tracing_disabled
from openai.types.responses import ResponseFunctionToolCall
import pytest

from app.agents.v2.runtime import SDKRuntime
from app.application.execution import TripExecutionController
from app.application.plan_assembler import revision_intent
from app.config import get_settings
from app.contracts.agent_io import PlanningDecision
from app.contracts.trips import PlanningTask, utcnow
from app.persistence.models import TaskRun
from app.persistence.repository import BudgetExceeded, Conflict
from tests.v2.test_sdk_integration import ScriptedModel


class LoopingPlanner(ScriptedModel):
    def __init__(self, context, plan, normal_usage=10):
        super().__init__(context, plan)
        self.normal_usage = normal_usage
        self.collected = 0
        self.final_calls = 0
        self.final_data = None

    async def get_response(self, system_instructions, input, *args, **kwargs):
        if "当前为最终交付阶段" in system_instructions:
            self.final_calls += 1
            self.final_data = json.loads(input[0]["content"] if isinstance(input, list) else input)
            tools = args[1] if len(args) > 1 else kwargs.get("tools", [])
            assert tools == []
            output = self.message(PlanningDecision(title=self.plan.title, days=self.plan.days,
                                                  missing_facts=self.plan.missing_facts).model_dump_json())
            return ModelResponse(output=[output], usage=Usage(requests=1, input_tokens=20, output_tokens=20), response_id=None)
        self.collected += 1
        from agents.exceptions import MaxTurnsExceeded
        raise MaxTurnsExceeded("未交付完整决定")


def task_and_intent(c, plan):
    task = PlanningTask(trip_id=c.trip_id, report_ids=plan.report_ids, base_plan_id=None,
                        goal="提交完整行程", changed_dates=[str(plan.days[0].date)])
    return task, revision_intent(c.requirements, task.goal)


async def test_real_sdk_loop_exhaustion_yields_one_final_decision_and_publishes(execution):
    c, plan = execution
    model = LoopingPlanner(c, plan)
    set_tracing_disabled(True)
    runtime = SDKRuntime(c, None, model)
    task, intent = task_and_intent(c, plan)
    ref = await runtime.plan(task, intent)
    assert model.collected == 1 and model.final_calls == 1
    assert model.final_data["delivery_mode"] == "FINAL_WITHOUT_TOOLS"
    assert model.final_data["requirements"] == c.requirements.model_dump(mode="json")
    assert {f["id"] for f in model.final_data["facts"]} >= {"baseline-reservation", "r0", "r1"}
    assert all("facts" not in report for report in model.final_data["reports"])
    artifact = c.repository.artifact(ref.artifact_id, c.trip_id, "plan")
    assert TripExecutionController(c, runtime).publish(artifact).verdict == "PASS"
    assert len(c.repository.versions(c.trip_id)) == 1


async def test_token_soft_limit_skips_collection_and_still_uses_final_delivery(execution, monkeypatch):
    c, plan = execution
    monkeypatch.setattr(get_settings(), "model_token_budget", 100000)
    c.repository.record_model_usage(c.task_run_id, c.lease, 26000, 0, 100000, phase="planning")
    model = LoopingPlanner(c, plan)
    runtime = SDKRuntime(c, None, model)
    await runtime.plan(*task_and_intent(c, plan))
    assert model.collected == 0 and model.final_calls == 1
    assert c.repository.run(c.task_run_id)["counters"]["model_input_tokens"] == 26020


async def test_little_time_skips_collection_and_preserves_validation_reserve(execution):
    c, plan = execution
    with c.repository.transaction() as session:
        session.get(TaskRun, c.task_run_id).deadline_at = utcnow() + timedelta(seconds=25)
    model = LoopingPlanner(c, plan)
    runtime = SDKRuntime(c, None, model)
    await runtime.plan(*task_and_intent(c, plan))
    assert model.collected == 0 and model.final_calls == 1
    assert c.remaining_seconds > 20


async def test_missing_reservation_stays_unknown_after_forced_final_delivery(execution):
    c, plan = execution
    expired = c.evidence()["baseline-reservation"].model_copy(update={"expires_at": utcnow() - timedelta(seconds=1)})
    c.repository.observe(c.task_run_id, c.lease, "expired-proof", {"facts": [expired.model_dump(mode="json")]})
    c.projection.invalidate()
    model = LoopingPlanner(c, plan)
    runtime = SDKRuntime(c, None, model)
    ref = await runtime.plan(*task_and_intent(c, plan))
    artifact = c.repository.artifact(ref.artifact_id, c.trip_id, "plan")
    assert TripExecutionController(c, runtime).publish(artifact).verdict == "UNKNOWN"
    assert c.repository.versions(c.trip_id) == []


@pytest.mark.parametrize("error", [BudgetExceeded("budget"), Conflict("lease"), TimeoutError("provider"), asyncio.CancelledError()])
async def test_unsafe_collection_failures_never_enter_final_fallback(execution, error):
    c, plan = execution
    model = LoopingPlanner(c, plan)
    runtime = SDKRuntime(c, None, model)
    task, intent = task_and_intent(c, plan)
    runtime.planning_task, runtime.planning_intent = task, intent

    async def fail(*args):
        raise error

    with pytest.raises(type(error)):
        await runtime.collect_plan(fail, None, task.model_dump_json(), task)
    assert model.final_calls == 0


async def test_collection_timeout_preserves_time_for_final_decision(execution):
    c, plan = execution
    model = LoopingPlanner(c, plan)
    runtime = SDKRuntime(c, None, model)
    task, intent = task_and_intent(c, plan)
    runtime.planning_task, runtime.planning_intent = task, intent
    runtime.invocation_keys["planning"] = "collection-timeout"
    runtime.planning_final_seconds = c.remaining_seconds - 5.05

    async def collect_forever(*args):
        await asyncio.Event().wait()

    output = await runtime.collect_plan(collect_forever, None, task.model_dump_json(), task)
    assert json.loads(output)["artifact_id"]
    assert model.final_calls == 1

