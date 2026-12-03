"""Exercise request admission and actual usage without external model requests."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

from agents import ModelResponse, ModelSettings, Usage, set_tracing_disabled
import pytest

from app.adapters.model_provider import ProviderModel, UsageAwareResponses
from app.agents.v2.runtime import PLANNING, RESEARCH_DISCOVERY, SDKRuntime
from app.agents.v2.telemetry import LocalRunHooks
from app.application.model_budget import (
    IncompleteModelOutput, ModelRequestBudgetExceeded, admit_request, assert_paid_work,
    phase_for, phase_remaining, request_phase, token_estimate,
)
from app.config import get_settings
from tests.v2.test_planning_final_delivery import task_and_intent
from tests.v2.test_sdk_integration import ScriptedModel


def configure(monkeypatch, **changes):
    values = {"model_token_budget": 100000, "model_final_reserve": 10000,
              "model_additional_day_budget": 0, "model_constraint_budget": 0,
              "model_phase_borrowing": False, "model_manager_reserve": 0,
              "model_planning_final_output_tokens": 10000, "model_repair_output_tokens": 5000,
              "model_planning_output_tokens": 10000, "model_assessment_output_tokens": 5000,
              "model_tool_output_tokens": 3000,
              "model_discovery_budget": 18000, "model_assessment_budget": 10000,
              "model_verification_budget": 25000, "model_planning_budget": 27000,
              "model_repair_budget": 10000, **changes}
    for name, value in values.items():
        monkeypatch.setattr(get_settings(), name, value)


def test_real_agent_prompts_charge_their_own_phase(execution, monkeypatch):
    configure(monkeypatch)
    c, plan = execution
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    assert phase_for(RESEARCH_DISCOVERY) == "discovery"
    assert phase_for(runtime.assessor.instructions) == "assessment"
    assert phase_for(runtime.verifier.instructions) == "verification"
    assert phase_for(runtime.fact_reviewer.instructions) == "verification"
    assert phase_for(PLANNING) == "planning"
    assert phase_for(runtime.final_planner.instructions) == "planning_final"
    assert phase_for(runtime.manager.instructions) == "manager"


def test_repair_or_quality_fallback_cannot_bypass_its_phase_allowance(execution, monkeypatch):
    configure(monkeypatch)
    c, plan = execution
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    for override in ("repair", "quality"):
        c.model_phase_override = override
        assert request_phase(c, PLANNING) == override
        assert request_phase(c, runtime.final_planner.instructions) == override + "_final"
        assert request_phase(c, runtime.verifier.instructions) == "verification"
    c.repository.record_model_usage(c.task_run_id, c.lease, 10000, 0, 100000, phase="repair")
    c.model_phase_override = "repair"
    with pytest.raises(ModelRequestBudgetExceeded):
        admit_request(c, "修订资料", phase=request_phase(c, runtime.final_planner.instructions))


def test_stage_usage_and_global_reserve_are_independent(execution, monkeypatch):
    configure(monkeypatch)
    c, _ = execution
    c.repository.record_model_usage(c.task_run_id, c.lease, 17000, 0, 100000, phase="discovery")
    assert phase_remaining(c, "discovery") == 1000
    with pytest.raises(ModelRequestBudgetExceeded):
        admit_request(c, {"input": "候选索引" * 1000}, phase="discovery")
    admitted = admit_request(c, {"input": "已选候选"}, phase="assessment", requested_output=5000)
    assert admitted.phase == "assessment" and admitted.max_output_tokens == 5000
    assert admitted.remaining_tokens == 83000 and admitted.reserved_tokens == 30000


def test_final_manager_review_is_not_blocked_by_research_assessment_cap(execution, monkeypatch):
    configure(monkeypatch)
    c, _ = execution
    c.repository.record_model_usage(c.task_run_id, c.lease, 3949, 80, 100000, phase="manager")
    c.repository.record_model_usage(c.task_run_id, c.lease, 20000, 9814, 100000, phase="discovery")
    admitted = admit_request(c, "审查修订后的实际行程" * 400, phase="manager", requested_output=1500)
    assert admitted.max_output_tokens == 1500
    assert admitted.remaining_tokens == 66157
    assert admitted.reserved_tokens == 10000


def test_verification_input_rebuilds_saved_state_instead_of_history(execution):
    import json
    from agents.run import CallModelData, ModelInputData
    from app.contracts.trips import ResearchTask
    c, plan = execution
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    original = ModelInputData(instructions=runtime.verifier.instructions, input=[
        {"role": "user", "content": "obsolete-growing-search-history" * 5000},
        {"type": "function_call_output", "call_id": "bad", "output": '{"provider_code":"INVALID_TOOL_ARGUMENTS"}'}])
    refreshed = runtime.verification_input_filter(ResearchTask(trip_id=c.trip_id, goal="补齐营业事实"))(
        CallModelData(model_data=original, agent=runtime.verifier, context=c))
    raw = refreshed.input[0]["content"]
    assert "obsolete-growing-search-history" not in raw
    assert refreshed.instructions == runtime.verifier.instructions
    payload = json.loads(raw)
    assert payload["requirements"] == c.requirements.model_dump(mode="json")
    assert payload["tool_parameter_feedback"] == ['{"provider_code":"INVALID_TOOL_ARGUMENTS"}']
    assert payload["source_body_chars"] <= 6000


def test_final_delivery_and_validation_repair_do_not_inherit_tool_reasoning(execution, monkeypatch):
    configure(monkeypatch)
    monkeypatch.setattr(get_settings(), "model_tool_reasoning_effort", "max")
    monkeypatch.setattr(get_settings(), "model_assessment_reasoning_effort", "high")
    monkeypatch.setattr(get_settings(), "model_planning_final_reasoning_effort", "high")
    monkeypatch.setattr(get_settings(), "model_fact_review_reasoning_effort", "low")
    monkeypatch.setattr(get_settings(), "model_repair_reasoning_effort", "high")
    monkeypatch.setattr(get_settings(), "model_repair_output_tokens", 12000)
    monkeypatch.setattr(get_settings(), "model_repair_budget", 20000)
    c, plan = execution
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    assert runtime.assessor.model_settings.reasoning.effort == "high"
    assert runtime.final_planner.model_settings.reasoning.effort == "high"
    assert runtime.fact_reviewer.model_settings.reasoning.effort == "low"
    c.model_phase_override = "repair"
    provider = ProviderModel(ScriptedModel(c, plan), context=c)
    args, kwargs = provider.admit([PLANNING, "具体失败交通边", runtime.final_planner.model_settings, [], None], {})
    assert args[2].max_tokens == 12000 and args[2].reasoning.effort == "high"


async def test_fact_review_executes_and_persists_tool_before_sdk_turn_limit(execution):
    import json
    from datetime import timedelta
    from agents import function_tool
    from openai.types.responses import ResponseFunctionToolCall
    from app.contracts.trips import ToolResult, ResearchTask, utcnow
    c, plan = execution
    now = utcnow()
    c.save("web_extract", "https://travel.example.gov.cn/source", ToolResult(status="OK", source="https://travel.example.gov.cn/source",
        observed_at=now, expires_at=now+timedelta(hours=1), data={"url":"https://travel.example.gov.cn/source", "content":"西湖开放时间09:00至18:00。", "content_truncated":False}))
    class ReviewModel(ScriptedModel):
        async def get_response(self, *args, **kwargs):
            self.calls["review"] += 1
            return ModelResponse(output=[ResponseFunctionToolCall(type="function_call", name="save_checked_fact", arguments='{}', call_id="review")],
                usage=Usage(requests=1, input_tokens=100, output_tokens=50), response_id=None)
    @function_tool(failure_error_function=None)
    async def save_checked_fact() -> str:
        fact = c.evidence()["baseline-reservation"].model_copy(update={"id":"reviewed-fact"})
        c.repository.observe(c.task_run_id, c.lease, "checked-fact", {"facts":[fact.model_dump(mode="json")]})
        return "saved"
    model = ReviewModel(c, plan)
    set_tracing_disabled(True)
    runtime = SDKRuntime(c, None, model)
    runtime.fact_reviewer.tools = [save_checked_fact]
    c.research_phase = "VERIFY"
    await runtime.review_facts(ResearchTask(trip_id=c.trip_id, goal="核验已读原文"))
    assert model.calls["review"] == 1
    assert any(fact["id"] == "reviewed-fact" for row in c.repository.observations(c.trip_id) for fact in row["payload"].get("facts", []))
    assert c.repository.workflow_state(c.task_run_id)["model_usage_by_phase"]["verification"]["total_tokens"] == 150


def test_final_delivery_can_use_reserved_capacity_after_planning_phase_spent(execution, monkeypatch):
    configure(monkeypatch)
    c, _ = execution
    c.repository.record_model_usage(c.task_run_id, c.lease, 27000, 0, 100000, phase="planning")
    assert phase_remaining(c, "planning") == 0
    with pytest.raises(ModelRequestBudgetExceeded):
        admit_request(c, "完整行程", phase="planning", requested_output=2000)
    final = admit_request(c, "完整行程", phase="planning_final", requested_output=2000)
    assert final.max_output_tokens == 2000 and final.reserved_tokens == 0
    c.repository.record_model_usage(c.task_run_id, c.lease, 500, 500, 100000, phase="planning_final")
    assert phase_remaining(c, "planning_final") == 0


def test_source_collection_cannot_spend_fact_review_reserve(execution, monkeypatch):
    configure(monkeypatch, model_verification_budget=40000)
    c, _ = execution
    c.repository.record_model_usage(c.task_run_id, c.lease, 24000, 0, 100000, phase="verification")
    c.verification_collecting = True
    with pytest.raises(ModelRequestBudgetExceeded):
        admit_request(c, "已有来源索引", phase="verification", requested_output=3000)
    c.verification_collecting = False
    assert admit_request(c, "已有正文现在提交字段核验", phase="verification", requested_output=5000).max_output_tokens == 5000


@pytest.mark.parametrize("positional", [False, True])
async def test_insufficient_global_capacity_never_calls_provider(execution, monkeypatch, positional):
    configure(monkeypatch)
    c, plan = execution
    c.repository.record_model_usage(c.task_run_id, c.lease, 99000, 0, 100000, phase="verification")
    inner = ScriptedModel(c, plan)
    inner.get_response = AsyncMock()
    provider = ProviderModel(inner, context=c)
    settings = ModelSettings(max_tokens=5000)
    with pytest.raises(ModelRequestBudgetExceeded):
        if positional:
            await provider.get_response(PLANNING, "行程输入", settings, [], None)
        else:
            await provider.get_response(system_instructions=PLANNING, input="行程输入", model_settings=settings, tools=[], output_schema=None)
    assert inner.get_response.await_count == 0
    assert settings.max_tokens == 5000


def test_exhausted_global_budget_blocks_new_paid_tools(execution, monkeypatch):
    configure(monkeypatch)
    c, _ = execution
    c.repository.record_model_usage(c.task_run_id, c.lease, 99999, 1, 100000, phase="verification")
    with pytest.raises(ModelRequestBudgetExceeded):
        assert_paid_work(c)
    with pytest.raises(ModelRequestBudgetExceeded):
        admit_request(c, "请求", phase="planning_final")


async def test_provider_balance_failure_is_actionable_and_never_logs_response_body(execution):
    import httpx
    from openai import APIStatusError
    from app.adapters.model_provider import ModelBalanceError
    c, plan = execution
    inner = ScriptedModel(c, plan)
    inner.get_response = AsyncMock(side_effect=APIStatusError("private-provider-body", response=httpx.Response(402,
        request=httpx.Request("POST", "https://provider.example/responses")), body={"private":"do-not-echo"}))
    with pytest.raises(ModelBalanceError) as caught:
        await ProviderModel(inner, context=c).get_response(PLANNING, "任务", ModelSettings(max_tokens=2000), [], None)
    assert caught.value.code == "MODEL_BALANCE_INSUFFICIENT"
    assert caught.value.diagnostic == {"http_status":402}
    assert "private" not in str(caught.value)


async def test_balance_error_preserves_saved_draft_and_records_clear_diagnostic(execution):
    from app.adapters.model_provider import ModelBalanceError
    from app.application.execution import TripExecutionController
    c, plan = execution
    saved = c.repository.save_artifact(c.task_run_id,c.lease,"plan","before-balance-error",plan.model_dump(mode="json"))
    class Unfunded:
        async def run_manager(self, controller, intent):
            raise ModelBalanceError()
    await TripExecutionController(c, Unfunded()).execute()
    result = c.repository.run(c.task_run_id)
    assert result["outcome"]["plan_id"] == saved["id"]
    assert result["status"] == "COMPLETED"
    failure=c.repository.events(c.task_run_id)[-1]["payload"]["failure"]
    assert failure["code"] == "MODEL_BALANCE_INSUFFICIENT"


async def test_returned_complete_response_records_usage_even_when_it_crosses_cap(execution, monkeypatch):
    configure(monkeypatch)
    c, _ = execution
    c.repository.record_model_usage(c.task_run_id, c.lease, 99950, 0, 100000, phase="verification")
    hooks = LocalRunHooks(c)
    agent = SimpleNamespace(name="Planning")
    await hooks.on_llm_start(None, agent, PLANNING, [])
    usage = Usage(requests=1, input_tokens=100, output_tokens=50)
    usage.input_tokens_details.cached_tokens = 70
    usage.output_tokens_details.reasoning_tokens = 20
    await hooks.on_llm_end(None, agent, ModelResponse(output=[], usage=usage, response_id=None))
    run = c.repository.run(c.task_run_id)
    assert run["counters"]["model_input_tokens"] == 100050
    assert run["counters"]["model_output_tokens"] == 50
    phase = run["workflow_state"]["model_usage_by_phase"]["planning"]
    assert phase == {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150, "cached_tokens": 70, "reasoning_tokens": 20}
    assert run["workflow_state"]["model_budget_exceeded"] is True
    with pytest.raises(ModelRequestBudgetExceeded):
        assert_paid_work(c)


def terminal_response(status="incomplete"):
    return SimpleNamespace(status=status, incomplete_details=SimpleNamespace(reason="max_output_tokens"),
                           usage=SimpleNamespace(input_tokens=120, output_tokens=500,
                                                 input_tokens_details=SimpleNamespace(cached_tokens=80),
                                                 output_tokens_details=SimpleNamespace(reasoning_tokens=450)),
                           output=[{"type": "message", "content": [{"type": "output_text", "text": '{"days":['}]}])


@pytest.mark.parametrize("status", ["incomplete", "failed"])
async def test_terminal_response_usage_is_captured_before_any_parse_or_save(execution, monkeypatch, status):
    configure(monkeypatch)
    c, _ = execution
    c.model_phase = "planning_final"
    c.repository.record_model_usage(c.task_run_id, c.lease, 99990, 0, 100000, phase="verification")
    original = SimpleNamespace(create=AsyncMock(return_value=terminal_response(status)))
    responses = UsageAwareResponses(original, c)
    with pytest.raises(IncompleteModelOutput):
        await responses.create(stream=False)
    run = c.repository.run(c.task_run_id)
    assert run["counters"]["model_input_tokens"] == 100110 and run["counters"]["model_output_tokens"] == 500
    phase = run["workflow_state"]["model_usage_by_phase"]["planning_final"]
    assert phase["cached_tokens"] == 80 and phase["reasoning_tokens"] == 450
    assert c.repository.artifacts(c.trip_id, "plan") == []
    event = next(event for event in c.repository.events(c.task_run_id) if event["type"] == "model_output_incomplete")
    assert event["payload"]["status"] == status
    assert event["payload"]["reason"] == "max_output_tokens"


async def test_incomplete_sdk_planning_never_saves_partial_json(execution, monkeypatch):
    configure(monkeypatch)
    set_tracing_disabled(True)
    c, plan = execution
    original = SimpleNamespace(create=AsyncMock(return_value=terminal_response()))
    responses = UsageAwareResponses(original, c)

    class IncompleteModel(ScriptedModel):
        async def get_response(self, *args, **kwargs):
            return await responses.create(stream=False)

    runtime = SDKRuntime(c, None, IncompleteModel(c, plan))
    with pytest.raises(IncompleteModelOutput):
        await runtime.plan(*task_and_intent(c, plan))
    assert original.create.await_count >= 1
    assert c.repository.artifacts(c.trip_id, "plan") == []
    assert c.repository.run(c.task_run_id)["counters"]["model_input_tokens"] == 120 * original.create.await_count


async def test_complete_wire_response_is_not_double_charged_by_terminal_interceptor(execution):
    c, _ = execution
    response = terminal_response("completed")
    original = SimpleNamespace(create=AsyncMock(return_value=response))
    assert await UsageAwareResponses(original, c).create(stream=False) is response
    assert c.repository.run(c.task_run_id)["counters"].get("model_input_tokens", 0) == 0
    assert not [event for event in c.repository.events(c.task_run_id) if event["type"] == "model_output_incomplete"]


def test_non_latin_input_estimate_accounts_for_input_and_protocol_overhead():
    assert token_estimate("杭州" * 1000) > 2000
    assert token_estimate({"input": "杭州", "schema": "x" * 10000}) > token_estimate({"input": "杭州"}) + 2000
