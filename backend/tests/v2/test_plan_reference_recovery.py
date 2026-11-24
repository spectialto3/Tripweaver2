"""Invalid plan references are recoverable data, never a cross-trip read."""
import ast
import json

from agents import ModelResponse, Usage, set_tracing_disabled
from agents.tool_context import ToolContext
from openai.types.responses import ResponseFunctionToolCall
import pytest

from app.agents.v2.runtime import SDKRuntime
from app.application.execution import TripExecutionController
from app.application.plan_assembler import revision_intent
from app.contracts.agent_io import PlanningDecision
from app.contracts.trips import CreateTrip, PlanningTask, TripMessage
from app.tools.travel import RunContext, load_plan_version
from tests.v2.test_research_recovery import decision
from tests.v2.test_sdk_integration import ScriptedModel


SECRET = "secret-invalid-plan-reference-do-not-echo"


async def load(c, reference):
    raw = json.dumps({"plan_id": reference})
    output = await load_plan_version.on_invoke_tool(ToolContext(context=c, tool_name=load_plan_version.name,
                                                               tool_call_id="plan-ref", tool_arguments=raw), raw)
    if isinstance(output, str):
        try:
            return json.loads(output)
        except json.JSONDecodeError:
            return ast.literal_eval(output)
    return output


@pytest.mark.parametrize("kind", ["missing", "empty", "secret", "foreign", "observation", "research", "corrupt"])
async def test_bad_plan_reference_returns_only_current_trip_plans(execution, kind):
    c, plan = execution
    valid = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "known-plan", plan.model_dump(mode="json"))
    if kind == "foreign":
        trip, run = c.repository.create("other-owner", CreateTrip(requirements=c.requirements))
        c.repository.claim(run["id"], "other")
        value = plan.model_dump(mode="json") | {"title": SECRET}
        ref = c.repository.save_artifact(run["id"], "other", "plan", "private", value)["id"]
    elif kind == "observation":
        ref = c.repository.observations(c.trip_id)[0]["id"]
    elif kind == "research":
        ref = plan.report_ids[0]
    elif kind == "corrupt":
        ref = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "corrupt", {"title": SECRET})["id"]
    else:
        ref = {"missing": "11111111-1111-4111-8111-111111111111", "empty": "", "secret": SECRET}[kind]
    result = await load(c, ref)
    assert result["status"] == "UNKNOWN" and result["code"] == "PLAN_REFERENCE_INVALID"
    ids = [row["artifact_id"] for row in result["available_plans"]]
    assert valid["id"] in ids and ref not in ids
    assert SECRET not in json.dumps(result)
    for key in ids:
        assert c.repository.artifact(key, c.trip_id, "plan")
    event = c.repository.events(c.task_run_id)[-1]
    assert event["type"] == "tool_diagnostic"
    assert event["payload"] == {"tool": "load_plan_version", "code": "PLAN_REFERENCE_INVALID", "recoverable": True}
    assert SECRET not in json.dumps(event, default=str)
    assert c.repository.run(c.task_run_id)["status"] == "RUNNING"


async def test_first_plan_unknown_reference_has_empty_safe_recovery_list(execution):
    c, _ = execution
    result = await load(c, "")
    assert result["status"] == "UNKNOWN" and result["available_plans"] == []
    assert "首次规划" in result["error"]


async def test_first_planning_request_does_not_expose_load_plan_version(execution):
    c, plan = execution
    exposed = []

    class CaptureTools(ScriptedModel):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            tools = kwargs.get("tools", args[1] if len(args) > 1 else [])
            exposed.extend(tool.name for tool in tools)
            return ModelResponse(output=[self.message(PlanningDecision(title=plan.title, days=plan.days).model_dump_json())],
                                 usage=Usage(requests=1), response_id=None)

    set_tracing_disabled(True)
    runtime = SDKRuntime(c, None, CaptureTools(c, plan))
    intent = revision_intent(c.requirements, "首次规划")
    task = PlanningTask(trip_id=c.trip_id, report_ids=plan.report_ids, goal=intent["goal"], changed_dates=intent["changed_dates"])
    ref = await runtime.plan(task, intent)
    assert ref.artifact_id
    assert exposed == ["compare_routes"]
    assert "load_plan_version" not in exposed


async def test_revision_receives_authoritative_prior_version_without_lookup_loop(execution):
    old, plan = execution
    saved = old.repository.save_artifact(old.task_run_id, old.lease, "plan", "first-version", plan.model_dump(mode="json"))
    assert TripExecutionController(old, None).publish(saved).verdict == "PASS"
    followup = old.repository.message(old.trip_id, old.user_id, TripMessage(content="根据当前方案重新整理行程说明"))
    assert old.repository.claim(followup["id"], "followup-owner")
    c = RunContext(old.trip_id, followup["id"], old.user_id, "followup-owner", old.repository, old.gaode, old.weather)

    class RecoverPlanModel(ScriptedModel):
        def __init__(self):
            super().__init__(c, plan)
            self.saw_valid = False

        async def get_response(self, system_instructions, input, *args, **kwargs):
            if "唯一的 Manager" in system_instructions:
                return await super().get_response(system_instructions, input, *args, **kwargs)
            if "专业旅行研究 Agent" in system_instructions:
                self.calls["research"] += 1
                output = self.research_message(decision(c))
            else:
                tools = kwargs.get("tools", args[1] if len(args) > 1 else [])
                assert [tool.name for tool in tools] == ["compare_routes"]
                self.calls["planning"] += 1
                data = json.loads(next(item["content"] for item in input if item.get("role") == "user"))
                assert data["task"]["base_plan_id"] == saved["id"]
                assert data["base_plan"]["title"] == plan.title
                self.saw_valid = True
                output = self.message(PlanningDecision(title=plan.title, days=plan.days).model_dump_json())
            return ModelResponse(output=[output], usage=Usage(requests=1), response_id=None)

    set_tracing_disabled(True)
    model = RecoverPlanModel()
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    assert c.repository.run(c.task_run_id)["status"] == "COMPLETED"
    assert model.saw_valid and model.calls["planning"] == 1
    assert len(c.repository.versions(c.trip_id)) == 2
    assert SECRET not in json.dumps(c.repository.events(c.task_run_id), default=str)
