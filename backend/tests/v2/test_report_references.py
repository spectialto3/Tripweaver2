"""Save/read handoff regression for run 93a70692, without live model calls."""
import json
import asyncio
from datetime import timedelta

from agents import ModelResponse, Usage, set_tracing_disabled
from agents.tool_context import ToolContext
from openai.types.responses import ResponseFunctionToolCall
import pytest

from app.agents.v2.runtime import SDKRuntime
from app.application.execution import TripExecutionController
from app.contracts.agent_io import PlanningDecision
from app.contracts.trips import CreateTrip, ToolResult, utcnow
from app.persistence.repository import Conflict, NotFound
from app.tools.travel import load_research_report, set_research_candidates
from tests.v2.test_research_recovery import decision
from tests.v2.test_sdk_integration import ScriptedModel


async def invoke(tool, c, data):
    raw = json.dumps(data)
    return await tool.on_invoke_tool(ToolContext(context=c, tool_name=tool.name, tool_call_id="reference-test", tool_arguments=raw), raw)


async def test_saved_selection_returns_exact_loadable_checkpoint(execution):
    c, _ = execution
    chosen = decision(c).candidate_selection.model_dump(mode="json")
    saved = await invoke(set_research_candidates, c, {"selection": chosen})
    assert saved["report_id"] == saved["artifact_id"] != saved["observation_id"]
    report = await invoke(load_research_report, c, {"report_id": saved["report_id"]})
    assert report["status"] == "OK" and report["report_status"] == "PARTIAL"
    assert report["candidate_selection"] == chosen
    assert {p["id"] for p in report["places"]} == {x["place_id"] for x in chosen["candidates"]}
    observation = c.repository.observations(c.trip_id)[-1]
    assert observation["payload"]["report_id"] == saved["report_id"]


def test_cache_keeps_original_report_reference(execution):
    c, _ = execution
    now = utcnow()
    result = ToolResult(status="UNKNOWN", source="internal://test", observed_at=now, expires_at=now + timedelta(hours=1))
    first = c.save("weather", ["first"], result)
    later = c.save("weather", ["later"], result)
    assert first["report_id"] != later["report_id"]
    assert c.cached("weather", ["first"])["report_id"] == first["report_id"]


@pytest.mark.parametrize("kind", ["missing", "observation", "foreign", "plan", "corrupt", "secret-string"])
async def test_bad_report_reference_returns_safe_current_trip_recovery(execution, kind):
    c, _ = execution
    marker = "must-not-leak-secret-123"
    if kind == "observation":
        ref = c.repository.observations(c.trip_id)[0]["id"]
    elif kind == "foreign":
        trip, run = c.repository.create("other-owner", CreateTrip(requirements=c.requirements))
        c.repository.claim(run["id"], "other-lease")
        ref = c.repository.save_artifact(run["id"], "other-lease", "research", "foreign", {"summary": marker})["id"]
    elif kind in ("plan", "corrupt"):
        ref = c.repository.save_artifact(c.task_run_id, c.lease, "plan" if kind == "plan" else "research", kind, {"summary": marker})["id"]
    else:
        ref = marker if kind == "secret-string" else "11111111-1111-4111-8111-111111111111"
    result = await invoke(load_research_report, c, {"report_id": ref})
    assert result["status"] == "UNKNOWN" and result["recoverable"]
    assert result["code"] == ("REPORT_INVALID" if kind == "corrupt" else "REPORT_NOT_FOUND")
    assert result["available_reports"]
    assert ref not in {r["artifact_id"] for r in result["available_reports"]}
    assert marker not in json.dumps(result)
    for report in result["available_reports"]:
        assert c.repository.artifact(report["artifact_id"], c.trip_id, "research")
    diagnostic = c.repository.events(c.task_run_id)[-1]
    assert diagnostic["type"] == "tool_diagnostic"
    assert marker not in json.dumps(diagnostic["payload"])
    assert c.repository.run(c.task_run_id)["status"] == "RUNNING"


@pytest.mark.parametrize("wrong_reference", [False, True])
async def test_real_sdk_save_read_recover_and_publish(execution, wrong_reference):
    c, plan = execution
    # Keep this reference regression free of the independent 40% travel-ratio
    # warning, whose bounded quality repair is tested separately.
    plan.days[0].activities[0].end += timedelta(hours=1)
    selected = decision(c).candidate_selection.model_dump(mode="json")
    saved = await invoke(set_research_candidates, c, {"selection": selected})
    if wrong_reference:
        error = await invoke(load_research_report, c, {"report_id": saved["observation_id"]})
        assert error["code"] == "REPORT_NOT_FOUND"
        assert saved["report_id"] in {item["artifact_id"] for item in error["available_reports"]}
    report = await invoke(load_research_report, c, {"report_id": saved["report_id"]})
    assert report["candidate_selection"] == selected
    class SaveReadModel(ScriptedModel):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            if "唯一的 Manager" in system_instructions:
                return await super().get_response(system_instructions, input, *args, **kwargs)
            if "专业旅行研究 Agent" in system_instructions:
                self.calls["research"] += 1
                output = self.research_message(decision(c))
            else:
                self.calls["planning"] += 1
                tools = args[1] if len(args) > 1 else kwargs.get("tools", [])
                assert [tool.name for tool in tools] == ["compare_routes"]
                data = json.loads(next(item["content"] for item in input if item.get("role") == "user"))
                # The application loads authoritative references before this
                # planning request. No model lookup loop is needed.
                assert data["reports"][-1]["candidate_selection"] == selected
                assert {p["id"] for p in data["reports"][-1]["places"]} == {x["place_id"] for x in selected["candidates"]}
                self.plan.report_ids = data["task"]["report_ids"]
                output = self.message(PlanningDecision(title=plan.title, days=plan.days, missing_facts=[]).model_dump_json())
            return ModelResponse(output=[output], usage=Usage(requests=1, input_tokens=10, output_tokens=10), response_id=None)
    set_tracing_disabled(True)
    model = SaveReadModel(c, plan)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "COMPLETED", json.dumps(c.repository.events(c.task_run_id)[-1]["payload"].get("failure"))
    assert model.calls["planning"] == 1
    assert len(c.repository.versions(c.trip_id)) == 1


async def test_fatal_error_records_structure_without_exception_text(execution):
    c, _ = execution
    marker = "https://example.invalid/?api_key=must-not-leak"
    class FailingRuntime:
        async def run_manager(self, controller, intent):
            try:
                raise NotFound(marker)
            except NotFound as exc:
                raise ValueError(marker) from exc
    await TripExecutionController(c, FailingRuntime()).execute()
    failure = c.repository.events(c.task_run_id)[-1]["payload"]["failure"]
    chain = failure["diagnostics"]["exception_chain"]
    assert [item["error_type"] for item in chain] == ["ValueError", "NotFound"]
    assert chain[-1]["frames"][-1]["function"] == "run_manager"
    assert marker not in json.dumps(failure)


async def test_saved_selection_survives_failed_read_and_interrupted_final_response(execution):
    c, plan = execution
    plan.days[0].activities[0].end += timedelta(hours=1)
    failed = await invoke(load_research_report, c, {"report_id": "invalid-reference"})
    assert failed["status"] == "UNKNOWN" and failed["available_reports"]
    class InterruptedModel(ScriptedModel):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            if "唯一的 Manager" in system_instructions:
                return await super().get_response(system_instructions, input, *args, **kwargs)
            if "专业旅行研究 Agent" not in system_instructions:
                self.calls["planning"] += 1
                self.plan.report_ids = [c.repository.artifacts(c.trip_id, "research")[-1]["id"]]
                output = self.message(PlanningDecision(title=plan.title, days=plan.days, missing_facts=[]).model_dump_json())
                return ModelResponse(output=[output], usage=Usage(requests=1), response_id=None)
            step = self.calls["research"]
            self.calls["research"] += 1
            if step == 0:
                name, args = "set_research_candidates", {"selection": decision(c).candidate_selection.model_dump(mode="json")}
            else:
                await asyncio.sleep(10)
                raise AssertionError("model should be cancelled")
            output = ResponseFunctionToolCall(type="function_call", name=name, arguments=json.dumps(args), call_id=f"research-{step}")
            return ModelResponse(output=[output], usage=Usage(requests=1), response_id=None)
    set_tracing_disabled(True)
    model = InterruptedModel(c, plan)
    runtime = SDKRuntime(c, None, model)
    runtime.research_seconds, runtime.assessment_seconds, runtime.minimum_research_seconds = 1.5, .5, .01
    await TripExecutionController(c, runtime).execute()
    assert c.repository.run(c.task_run_id)["status"] == "COMPLETED"
    assert model.calls["manager"] > 0 and model.calls["planning"] == 1
    report = c.repository.artifacts(c.trip_id, "research")[-1]["payload"]
    assert report["candidate_selection"] == decision(c).candidate_selection.model_dump(mode="json")
    assert any(e["type"] == "stage_budget" and e["payload"].get("code") == "RESEARCH_ASSESSMENT" for e in c.repository.events(c.task_run_id))  # deadline is telemetry; facts are independently checked


async def test_recoverable_lookup_does_not_bypass_cancelled_lease(execution):
    c, _ = execution
    c.repository.cancel(c.task_run_id, c.user_id)
    with pytest.raises(Conflict):
        await invoke(load_research_report, c, {"report_id": "invalid-reference"})


def test_checkpoint_failure_rolls_back_observation_and_reference(execution):
    c, _ = execution
    before = c.repository.observations(c.trip_id)
    reports = c.repository.artifacts(c.trip_id, "research")
    with pytest.raises(KeyError):
        c.repository.observe(c.task_run_id, c.lease, "bad-checkpoint", {}, {"missing_summary": True}, return_reference=True)
    assert c.repository.observations(c.trip_id) == before
    assert c.repository.artifacts(c.trip_id, "research") == reports
