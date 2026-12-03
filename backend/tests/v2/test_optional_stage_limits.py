"""No wall-clock limit must not leak Infinity or leave hidden agent timers."""
import asyncio
import json
import math

from agents import ModelResponse, Usage, set_tracing_disabled
import pytest

from app.agents.v2.runtime import SDKRuntime
from app.application.execution import TripExecutionController
from app.application.time_limits import visible_seconds, timeout_delay
from app.config import get_settings
from app.contracts.trips import ResearchTask
from app.persistence.models import TaskRun
from tests.v2.test_planning_final_delivery import LoopingPlanner, task_and_intent
from tests.v2.test_research_recovery import decision
from tests.v2.test_sdk_integration import ScriptedModel


@pytest.fixture
def unlimited(execution, monkeypatch):
    set_tracing_disabled(True)
    c, plan = execution
    for name in ("run_timeout_seconds", "research_timeout_seconds", "research_assessment_timeout_seconds", "planning_final_timeout_seconds"):
        monkeypatch.setattr(get_settings(), name, 0)
    with c.repository.transaction() as session:
        session.get(TaskRun, c.task_run_id).deadline_at = None
    return c, plan


def record_timeouts(monkeypatch):
    delays = []
    original = asyncio.timeout

    def timeout(delay):
        delays.append(delay)
        return original(delay)
    monkeypatch.setattr(asyncio, "timeout", timeout)
    return delays


def test_unlimited_time_is_explicit_null_in_json(unlimited):
    c, _ = unlimited
    assert math.isinf(c.remaining_seconds)
    state = c.budget_state()
    assert state["run_remaining_seconds"] is None and state["run_time_limit_enabled"] is False
    assert state["stage_remaining_seconds"] is None
    assert c.present({"status": "UNKNOWN"})["remaining_seconds"] is None
    json.dumps(c.snapshot(), allow_nan=False, default=str)
    assert timeout_delay(math.inf) is None and visible_seconds(math.inf) is None


async def test_unlimited_research_and_normal_planning_have_no_hidden_timer(unlimited, monkeypatch):
    c, plan = unlimited
    delays = record_timeouts(monkeypatch)
    class ExistingResearch(ScriptedModel):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            if "专业旅行研究 Agent" in system_instructions:
                return ModelResponse(output=[self.research_message(decision(c))], usage=Usage(requests=1), response_id=None)
            return await super().get_response(system_instructions, input, *args, **kwargs)
    runtime = SDKRuntime(c, None, ExistingResearch(c, plan))
    await TripExecutionController(c, runtime).execute()
    assert c.repository.run(c.task_run_id)["status"] == "COMPLETED"
    assert delays and all(delay is None for delay in delays)
    assert c.research_deadline is None


async def test_token_based_assessment_is_not_limited_to_twenty_five_seconds(unlimited, monkeypatch):
    c, plan = unlimited
    monkeypatch.setattr(get_settings(), "model_phase_borrowing", False)
    monkeypatch.setattr(get_settings(), "model_discovery_budget", 18000)
    c.repository.record_model_usage(c.task_run_id, c.lease, 17000, 0, 100000, phase="discovery")
    delays = record_timeouts(monkeypatch)

    class Assessor(ScriptedModel):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            assert c.research_phase == "ASSESS"
            assert c.research_deadline is None
            return ModelResponse(output=[self.research_message(decision(c))],
                                 usage=Usage(requests=1, input_tokens=10, output_tokens=10), response_id=None)
    runtime = SDKRuntime(c, None, Assessor(c, plan))
    ref = await runtime.research(ResearchTask(trip_id=c.trip_id, goal="评估已有真实资料"))
    assert ref and delays and all(delay is None for delay in delays)


async def test_token_based_final_delivery_is_not_limited_to_thirty_seconds(unlimited, monkeypatch):
    c, plan = unlimited
    monkeypatch.setattr(get_settings(), "model_phase_borrowing", False)
    monkeypatch.setattr(get_settings(), "model_planning_budget", 27000)
    c.repository.record_model_usage(c.task_run_id, c.lease, 26000, 0, 100000, phase="planning")
    model = LoopingPlanner(c, plan)
    delays = record_timeouts(monkeypatch)
    runtime = SDKRuntime(c, None, model)
    ref = await runtime.plan(*task_and_intent(c, plan))
    assert ref.artifact_id and model.collected == 0 and model.final_calls == 1
    assert delays and all(delay is None for delay in delays)
    json.dumps(model.final_data, allow_nan=False)


async def test_explicit_research_timeout_remains_available(unlimited):
    c, plan = unlimited

    class SlowCollection(ScriptedModel):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            if c.research_phase == "COLLECT":
                await asyncio.sleep(10)
            return ModelResponse(output=[self.research_message(decision(c))], usage=Usage(requests=1), response_id=None)
    runtime = SDKRuntime(c, None, SlowCollection(c, plan))
    runtime.research_seconds, runtime.assessment_seconds, runtime.minimum_research_seconds = .1, .05, .001
    ref = await runtime.research(ResearchTask(trip_id=c.trip_id, goal="有限配置仍可收尾"))
    assert ref and c.research_phase == "DELIVERED"
