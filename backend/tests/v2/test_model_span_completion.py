"""A rejected provider result must finish its original span before recovery."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from agents import ModelResponse, Usage, set_tracing_disabled
import pytest

from app.adapters.model_provider import UsageAwareResponses
from app.agents.v2.runtime import CollectionEnded, SDKRuntime
from app.agents.v2.telemetry import LocalRunHooks
from app.application.model_budget import IncompleteModelOutput
from app.contracts.trips import ResearchTask
from app.persistence.repository import Conflict
from tests.v2.test_research_recovery import decision
from tests.v2.test_sdk_integration import ScriptedModel


def terminal_response(status="incomplete"):
    return SimpleNamespace(status=status, incomplete_details=SimpleNamespace(reason="max_output_tokens"),
        usage=SimpleNamespace(input_tokens=120, output_tokens=500,
            input_tokens_details=SimpleNamespace(cached_tokens=80),
            output_tokens_details=SimpleNamespace(reasoning_tokens=450)))


def spans(context):
    return [event["payload"] for event in context.repository.events(context.task_run_id)
            if event["type"] == "execution_span"]


@pytest.mark.parametrize("provider_status, expected_state", [("incomplete", "INCOMPLETE"), ("failed", "ERROR")])
async def test_terminal_result_closes_only_its_model_span_and_charges_usage_once(execution, provider_status, expected_state):
    c, _ = execution
    hooks = LocalRunHooks(c)
    agent = SimpleNamespace(name="Research")
    await hooks.on_llm_start(None, agent, "当前处于最终评估阶段", [])
    hooks.start("tool", agent, "search_pois", "parallel-a")
    hooks.start("tool", agent, "search_pois", "parallel-b")
    original = SimpleNamespace(create=AsyncMock(return_value=terminal_response(provider_status)))

    with pytest.raises(IncompleteModelOutput):
        await UsageAwareResponses(original, c).create(stream=False)

    events = spans(c)
    ended = next(event for event in events if event["state"] == expected_state)
    assert ended["span_id"] == events[0]["span_id"]
    assert ended["usage"] == {"requests": 1, "input_tokens": 120, "output_tokens": 500,
                              "cached_tokens": 80, "reasoning_tokens": 450}
    assert c.model_request_span is None
    assert set(hooks.pending) == {("tool", "Research", "search_pois", "parallel-a"),
                                  ("tool", "Research", "search_pois", "parallel-b")}

    # The retry has its own span and uses the ordinary SDK accounting path.
    await hooks.on_llm_start(None, agent, "当前处于最终评估阶段", [])
    await hooks.on_llm_end(None, agent, ModelResponse(output=[], usage=Usage(requests=1, input_tokens=10, output_tokens=5), response_id=None))
    counters = c.repository.run(c.task_run_id)["counters"]
    assert counters["model_input_tokens"] == 130
    assert counters["model_output_tokens"] == 505
    model_spans = [event for event in spans(c) if event["kind"] == "model"]
    assert [event["state"] for event in model_spans] == ["STARTED", expected_state, "STARTED", "COMPLETED"]
    assert model_spans[0]["span_id"] != model_spans[2]["span_id"]
    assert c.model_request_span is None


async def test_old_callback_cannot_close_the_next_model_attempt(execution):
    c, _ = execution
    hooks = LocalRunHooks(c)
    agent = SimpleNamespace(name="Research")
    await hooks.on_llm_start(None, agent, "当前处于最终评估阶段", [])
    old_span = c.model_request_span
    await hooks.on_llm_start(None, agent, "当前处于最终评估阶段", [])
    next_span = c.model_request_span

    old_span["finish"]("INCOMPLETE", terminal_response().usage)
    assert c.model_request_span is next_span
    assert hooks.pending[("model", "Research", "response", "")][0] == next_span["span_id"]
    hooks.abort("CANCELLED")
    assert c.model_request_span is None
    assert [event["state"] for event in spans(c)] == ["STARTED", "STOPPED", "STARTED", "CANCELLED"]


async def test_provider_cancellation_propagates_without_false_usage(execution):
    c, _ = execution
    hooks = LocalRunHooks(c)
    await hooks.on_llm_start(None, SimpleNamespace(name="Research"), "当前处于最终评估阶段", [])
    original = SimpleNamespace(create=AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await UsageAwareResponses(original, c).create(stream=False)
    hooks.abort("CANCELLED")
    assert c.repository.run(c.task_run_id)["counters"].get("model_input_tokens", 0) == 0
    assert spans(c)[-1]["state"] == "CANCELLED"
    assert c.model_request_span is None


async def test_span_callback_does_not_swallow_lease_conflicts(execution):
    c, _ = execution
    def fenced(*_):
        raise Conflict("lease changed")
    c.model_request_span = {"span_id": "old-owner", "finish": fenced}
    original = SimpleNamespace(create=AsyncMock(return_value=terminal_response()))
    with pytest.raises(Conflict, match="lease changed"):
        await UsageAwareResponses(original, c).create(stream=False)


async def test_real_sdk_closes_truncated_assessment_before_successful_recovery(execution):
    c, plan = execution
    set_tracing_disabled(True)
    original = SimpleNamespace(create=AsyncMock(return_value=terminal_response()))
    responses = UsageAwareResponses(original, c)

    class TruncatedAssessment(ScriptedModel):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            if "专业旅行研究 Agent" not in system_instructions:
                return await super().get_response(system_instructions, input, *args, **kwargs)
            if c.research_phase == "COLLECT":
                raise CollectionEnded()
            if not original.create.await_count:
                return await responses.create(stream=False)
            return ModelResponse(output=[self.message(decision(c).model_dump_json())],
                                 usage=Usage(requests=1, input_tokens=10, output_tokens=5), response_id=None)

    await SDKRuntime(c, None, TruncatedAssessment(c, plan)).research(ResearchTask(trip_id=c.trip_id, goal="研究杭州"))
    model_spans = [event for event in spans(c) if event["kind"] == "model"]
    starts = {event["span_id"] for event in model_spans if event["state"] == "STARTED"}
    ends = [event for event in model_spans if event["state"] != "STARTED"]
    assert len(ends) == len(starts)
    assert {event["span_id"] for event in ends} == starts
    assert [event["state"] for event in ends] == ["STOPPED", "INCOMPLETE", "COMPLETED"]
    run = c.repository.run(c.task_run_id)
    assert run["workflow_state"]["research_recovery"]["status"] == "CORRECTED"
    assert run["counters"]["model_input_tokens"] == 130
    assert run["counters"]["model_output_tokens"] == 505
    assert c.model_request_span is None
