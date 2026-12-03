"""Research keeps decisions and failures while avoiding duplicate paid work."""
import json
from unittest.mock import AsyncMock
from types import SimpleNamespace

import httpx
import pytest
from agents import ModelSettings
from openai import BadRequestError
from openai.types.shared import Reasoning

from app.adapters.model_provider import ModelConfigurationError, ProviderModel
from app.agents.v2.runtime import SDKRuntime
from app.application.diagnostics import exception_diagnostics
from app.application.research_context import build_verification_input
from app.application.source_acquisition import ensure_verification_bodies
from app.contracts.trips import ResearchTask
from app.tools.web_research import extract_source, read_source_pages
from tests.v2.test_research_source_context import select_fixture_candidates
from tests.v2.test_sdk_integration import ScriptedModel
from tests.v2.test_source_acquisition import lead
from tests.v2.test_web_research import OFFICIAL, Retrieval, invoke


def bad_request():
    return BadRequestError("private-message", response=httpx.Response(400,
        request=httpx.Request("POST", "https://provider.example/responses?private-token=secret")),
        body={"error": {"message": "tool_choice required is not supported with reasoning; sk-private-secret",
                        "param": "tool_choice", "type": "invalid_request_error"}})


def test_assessment_uses_candidate_snapshot_and_specialists_use_auto(execution):
    c, plan = execution
    select_fixture_candidates(c)
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    data = runtime.assessment_input()
    assert "facts" not in data and "request_history" not in data
    assert data["research_state"]["selected_places"]
    assert "selected_evidence" not in data["research_state"]
    assert runtime.fact_reviewer.model_settings.tool_choice == "auto"
    assert runtime.verifier.model_settings.tool_choice == "auto"
    assert {tool.name for tool in runtime.verifier.tools} == {"search_official_pages", "read_source_pages", "get_poi_details"}
    assert runtime.verifier.output_type is None


async def test_failed_url_is_not_read_again_by_single_batch_or_recovery(execution):
    c, _ = execution
    select_fixture_candidates(c)
    lead(c, "p0", OFFICIAL, "西湖开放时间官方说明")
    c.tavily = Retrieval(status="UNKNOWN")
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    result = await extract_source(c, OFFICIAL)
    await ensure_verification_bodies(c)
    assert result["provider_code"] == "SOURCE_READ_ALREADY_FAILED"
    assert c.tavily.extract_calls == [[OFFICIAL]]
    assert len([row for row in c.projection.observations() if row["payload"].get("operation") == "web_extract"]) == 1


async def test_mixed_batch_still_reads_new_urls_after_a_failure(execution):
    c, _ = execution
    c.tavily = Retrieval(status="UNKNOWN")
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    c.tavily = Retrieval()
    second = "https://travel.example.gov.cn/new-page"
    result = await invoke(read_source_pages, c, {"source_urls": [OFFICIAL, second]})
    assert c.tavily.extract_calls == [[second]]
    assert result["status"] == "OK" and result["failed_pages"][0]["url"] == OFFICIAL


async def test_collection_omits_bodies_and_review_keeps_only_target_entities(execution):
    c, _ = execution
    select_fixture_candidates(c)
    c.tavily = Retrieval({OFFICIAL: "西湖门票免费，无需预约。"})
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    task = ResearchTask(trip_id=c.trip_id, goal="仅核实西湖门票", purpose="verify",
                        targets=[{"place_id": "p0", "field": "cost"}])
    collection = build_verification_input(c, task, include_bodies=False)
    review = build_verification_input(c, task)
    assert collection["source_body_chars"] == 0
    assert review["source_body_chars"] > 0
    assert [p["id"] for p in review["research_state"]["selected_places"]] == ["p0"]
    assert "selected_evidence" not in review["research_state"]
    assert "budgets" not in review["research_state"]
    assert review["unresolved_targets"] == [{"place_id": "p0", "field": "cost"}]


async def test_safe_400_diagnostic_identifies_settings_without_private_payload(execution):
    c, plan = execution
    inner = ScriptedModel(c, plan)
    inner.get_response = AsyncMock(side_effect=bad_request())
    settings = ModelSettings(tool_choice="auto", max_tokens=4000, reasoning=Reasoning(effort="low"))
    with pytest.raises(ModelConfigurationError) as caught:
        await ProviderModel(inner, context=c).get_response("private-prompt", "private-input", settings, [], None)
    diagnostic = caught.value.diagnostic
    assert diagnostic["param"] == "tool_choice"
    assert diagnostic["reason"] == "REQUIRED_TOOL_WITH_REASONING"
    assert diagnostic["request_settings"]["tool_choice"] == "auto"
    assert exception_diagnostics(caught.value)["provider"] == diagnostic
    events = c.repository.events(c.task_run_id)
    assert any(row["type"] == "model_request_error" for row in events)
    serialized = json.dumps(events, default=str) + json.dumps(diagnostic)
    assert all(secret not in serialized for secret in ("sk-private-secret", "private-token", "private-prompt", "private-input"))


async def test_field_review_400_returns_failure_and_keeps_report(execution):
    c, plan = execution
    select_fixture_candidates(c)
    c.tavily = Retrieval()
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    inner = ScriptedModel(c, plan)
    inner.get_response = AsyncMock(side_effect=bad_request())
    runtime = SDKRuntime(c, None, inner)
    task = ResearchTask(trip_id=c.trip_id, purpose="verify", goal="核实西湖费用",
                        targets=[{"place_id": "p0", "field": "cost"}])
    result = await runtime.review_facts(task)
    assert result["stop_reason"] == "ModelConfigurationError"
    failure = c.repository.workflow_state(c.task_run_id)["research_verification_failure"]
    assert failure["step"] == "field_review" and failure["diagnostic"]["param"] == "tool_choice"
    assert c.repository.artifact(plan.report_ids[0], c.trip_id, "research")
    assert inner.get_response.await_count == 1  # A rejected configuration is not blindly retried.


async def test_invalid_typed_batch_gets_safe_paths_and_stays_in_retry_scope(execution):
    c, plan = execution
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    c.field_review_argument_errors = []
    tool = next(tool for tool in runtime.fact_reviewer.tools if tool.name == "submit_research_fields")
    result = await invoke(tool, c, {"opening_hours": [{"place_id": "p0", "source_url": OFFICIAL,
        "quote": "西湖开放时间说明", "value": {"private-secret-unexpected": "sk-private-secret"}}],
        "reservation_rules": [], "unknowns": []})
    assert result["provider_code"] == "INVALID_TOOL_ARGUMENTS"
    assert result["issues"] and all(set(issue) == {"path", "type"} for issue in result["issues"])
    assert c.field_review_argument_errors[0]["entity_id"] == "p0"
    assert c.field_review_argument_errors[0]["field"] == "opening_hours"
    assert "private-secret" not in json.dumps(result)


async def test_tiny_high_reasoning_request_yields_without_calling_provider(execution, monkeypatch):
    from app.agents.v2.runtime import PLANNING
    from app.application.model_budget import ModelRequestBudgetExceeded
    c, plan = execution
    inner = ScriptedModel(c, plan)
    inner.get_response = AsyncMock()
    monkeypatch.setattr("app.adapters.model_provider.admit_request", lambda *args, **kwargs: SimpleNamespace(
        estimated_input=16861, remaining_tokens=69009, max_output_tokens=1722, reserved_tokens=50426, borrowed_tokens=0))
    with pytest.raises(ModelRequestBudgetExceeded):
        await ProviderModel(inner, context=c).get_response(PLANNING, "已有路线结果",
            ModelSettings(max_tokens=32000, reasoning=Reasoning(effort="high")), [], None)
    inner.get_response.assert_not_awaited()


async def test_repeated_invalid_plan_keeps_rejected_attempt_and_returns_control(execution):
    from agents import ModelResponse, Usage
    from app.agents.v2.planning_recovery import PlanningOutputRejected
    from app.contracts.agent_io import PlanningDecision
    from tests.v2.test_planning_final_delivery import task_and_intent
    c, plan = execution
    plan.days[0].activities[1].place_id = "outside-research-pool"
    class InvalidPlan(ScriptedModel):
        async def get_response(self, *args, **kwargs):
            return ModelResponse(output=[self.message(PlanningDecision(title=plan.title, days=plan.days).model_dump_json())],
                                 usage=Usage(requests=1, input_tokens=10, output_tokens=10), response_id=None)
    runtime = SDKRuntime(c, None, InvalidPlan(c, plan))
    task, intent = task_and_intent(c, plan)
    with pytest.raises(PlanningOutputRejected) as caught:
        await runtime.plan(task, intent)
    assert caught.value.feedback["issues"][0]["code"] == "UNKNOWN_PRIMARY_PLACE"
    attempts = c.repository.artifacts(c.trip_id, "planning_attempt")
    assert attempts and attempts[0]["payload"]["decision"]["days"]
    assert not c.repository.artifacts(c.trip_id, "plan")


async def test_manager_receives_invalid_plan_receipt_instead_of_exception(execution, monkeypatch):
    from agents import RunContextWrapper
    from app.agents.v2.planning_recovery import PlanningOutputRejected
    from app.application.execution import TripExecutionController
    from app.application.plan_assembler import revision_intent
    c, plan = execution
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    runtime.manager_controller = TripExecutionController(c, runtime)
    runtime.manager_intent = revision_intent(c.requirements, "普通一日游")
    c.repository.update_workflow(c.task_run_id, c.lease, report_ids=plan.report_ids)
    runtime.plan = AsyncMock(side_effect=PlanningOutputRejected({"issues": [{"code": "UNKNOWN_PRIMARY_PLACE"}]}))
    monkeypatch.setattr("app.application.weather_context.collect_weather", AsyncMock())
    receipt = json.loads(await runtime.delegate_planning(RunContextWrapper(context=c), json.dumps({"report_ids": [], "instructions": []})))
    assert receipt["status"] == "PLANNING_OUTPUT_INVALID"
    assert receipt["issues"][0]["code"] == "UNKNOWN_PRIMARY_PLACE"
