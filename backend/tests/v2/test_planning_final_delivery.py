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
    monkeypatch.setattr(get_settings(), "model_phase_borrowing", False)
    monkeypatch.setattr(get_settings(), "model_planning_budget", 27000)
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


async def test_invalid_optional_lunch_alternative_preserves_checked_itinerary(execution):
    c, plan = execution
    set_tracing_disabled(True)
    lunch = next(activity for activity in plan.days[0].activities if activity.kind == "meal")
    lunch.alternative_place_id = plan.days[0].activities[0].place_id
    lunch.alternative_reason = "下雨时切换"
    model = ScriptedModel(c, plan)
    runtime = SDKRuntime(c, None, model)
    result = await runtime.plan(*task_and_intent(c, plan))
    artifact = c.repository.artifact(result.artifact_id, c.trip_id, "plan")
    saved = artifact["payload"]["days"][0]["activities"]
    assert [a["title"] for a in saved] == [a.title for a in plan.days[0].activities]
    assert next(a for a in saved if a["kind"] == "meal")["alternative_place_id"] is None
    assert model.calls["planning"] == 1
    assert TripExecutionController(c, runtime).publish(artifact).verdict == "PASS"
    assert any(e["type"] == "optional_alternatives_omitted" for e in c.repository.events(c.task_run_id))

@pytest.mark.parametrize("scope, user_limited", [("times_only", False), ("arrange", True)])
async def test_manager_delegates_time_edits_to_planning_and_keeps_original(execution, scope, user_limited):
    from agents import RunContextWrapper
    from app.domain.transfer_time import timing_conflict, transfer_minutes

    c, plan = execution
    day = plan.days[0]
    left, lunch = day.activities[:2]
    raw = 601 / 60
    assert transfer_minutes(raw) == 26
    end = left.end
    assert timing_conflict(left, lunch.model_copy(update={"start": end + timedelta(minutes=25)}),
                           day.routes[0].model_copy(update={"duration_minutes": raw}), "Asia/Shanghai")
    assert not timing_conflict(left, lunch.model_copy(update={"start": end + timedelta(minutes=26)}),
                               day.routes[0].model_copy(update={"duration_minutes": raw}), "Asia/Shanghai")
    # Leave one minute too little for the fixture's real transfer and buffer.
    target = lunch.start
    left.end = target - timedelta(minutes=transfer_minutes(day.routes[0].duration_minutes))
    lunch.start = target - timedelta(minutes=1)
    original = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "base", plan.model_dump(mode="json"))

    class TimeOnly(ScriptedModel):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            data = json.loads(input[0]["content"] if isinstance(input, list) else input)
            assert "connections" in data["days"][0] and "reports" not in data
            assert data["issues"] and "最早" in data["issues"][0]["message"]
            edit = {"activity_id": lunch.id, "start": target.isoformat(), "end": lunch.end.isoformat()}
            return ModelResponse(output=[self.message(json.dumps({"edits": [edit]}))],
                                 usage=Usage(requests=1, input_tokens=20, output_tokens=20), response_id=None)
    runtime = SDKRuntime(c, None, TimeOnly(c, plan))
    controller = TripExecutionController(c, runtime)
    runtime.manager_controller = controller
    runtime.manager_intent = revision_intent(c.requirements, "仅修复交通衔接")
    c.repository.update_workflow(c.task_run_id, c.lease, report_ids=plan.report_ids, time_edits_only=user_limited)
    assert not controller.register_draft(original["id"])["eligible"]
    receipt = json.loads(await runtime.delegate_planning(RunContextWrapper(context=c),
        json.dumps({"scope": scope, "report_ids": [], "instructions": ["仅修正时间"]})))
    assert receipt["eligible"], receipt
    fixed = c.repository.artifact(receipt["best_deliverable_id"], c.trip_id, "plan")["payload"]
    assert fixed["days"][0]["routes"] == original["payload"]["days"][0]["routes"]
    assert fixed["days"][0]["activities"][1]["start"] != original["payload"]["days"][0]["activities"][1]["start"]
    assert c.repository.artifact(original["id"], c.trip_id)["payload"] == original["payload"]

async def test_single_run_can_repair_minutes_and_finish_without_a_followup(execution):
    from tests.v2.test_sdk_integration import Gaode
    c, original = execution
    c.gaode = Gaode()
    plan = original.model_copy(deep=True)
    left, lunch = plan.days[0].activities[:2]
    left.end = lunch.start - timedelta(minutes=44)
    left_title = left.title

    class ManagerAndPlanner(ScriptedModel):
        def manager_response(self, input, step, tool):
            if step <= 1:
                return super().manager_response(input, step, tool)
            if step == 2:
                self.manager_calls.append("create_or_revise_plan")
                return tool("create_or_revise_plan", {"report_ids": [], "scope": "times_only",
                                                       "instructions": ["修正午餐前交通缓冲，保留原地点"]})
            return super().manager_response(input, step, tool)

        async def get_response(self, system_instructions, input, *args, **kwargs):
            if "本次仅调整已有活动时段" in system_instructions:
                data = json.loads(input[0]["content"] if isinstance(input, list) else input)
                stop = next(a for a in data["days"][0]["activities"] if a["title"] == left_title)
                edit = {"activity_id": stop["id"], "start": stop["start"],
                        "end": (left.end - timedelta(minutes=2)).isoformat()}
                return ModelResponse(output=[self.message(json.dumps({"edits": [edit]}))],
                    usage=Usage(requests=1, input_tokens=20, output_tokens=20), response_id=None)
            return await super().get_response(system_instructions, input, *args, **kwargs)

    model = ManagerAndPlanner(c, plan)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    run = c.repository.run(c.task_run_id)
    assert model.manager_calls == ["research_trip", "create_or_revise_plan", "create_or_revise_plan", "finish_trip"]
    assert run["status"] == "COMPLETED" and run["workflow_state"]["delivery_level"] == "VERIFIED"
    assert len(c.repository.artifacts(c.trip_id, "plan")) == 2
