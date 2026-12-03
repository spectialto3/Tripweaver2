"""Keep discovery light without changing saved reports or model autonomy."""
import json

from agents import AgentOutputSchema, ModelResponse, Usage, set_tracing_disabled
from pydantic import ValidationError
import pytest

from app.agents.v2.runtime import SDKRuntime
from app.adapters.model_provider import provider_schema
from app.application.model_budget import token_estimate
from app.config import get_settings
from app.contracts.agent_io import DiscoveryDecision
from app.contracts.trips import ResearchDecision, ResearchTask
from app.tools.travel import search_poi, search_pois, list_research_candidates, set_research_candidates
from tests.v2.test_planning_final_delivery import LoopingPlanner, task_and_intent
from tests.v2.test_research_recovery import decision
from tests.v2.test_sdk_integration import Gaode, ScriptedModel


def discovery_schema_estimates():
    def request_shape(output, tools):
        return {"output_schema": AgentOutputSchema(output).json_schema(),
                "tools": [{"name": tool.name, "description": tool.description,
                           "parameters": tool.params_json_schema} for tool in tools]}
    old = request_shape(ResearchDecision, [search_pois, search_poi, list_research_candidates, set_research_candidates])
    new = provider_schema(request_shape(DiscoveryDecision, [search_pois, list_research_candidates, set_research_candidates]))
    return token_estimate(old), token_estimate(new)


def test_wire_schema_removes_annotations_but_keeps_title_fields_and_validation():
    original = {"title": "Decision", "type": "object", "required": ["title"], "additionalProperties": False,
                "properties": {"title": {"title": "Title", "type": "string", "minLength": 1}},
                "$defs": {"title": {"title": "Nested", "type": "integer", "minimum": 0}},
                "examples": [{"title": "keep example data"}]}
    wire = provider_schema(original)
    assert "title" not in wire
    assert wire["properties"]["title"] == {"type": "string", "minLength": 1}
    assert wire["$defs"]["title"] == {"type": "integer", "minimum": 0}
    assert wire["required"] == ["title"] and wire["additionalProperties"] is False
    assert wire["examples"] == original["examples"]
    assert original["properties"]["title"]["title"] == "Title"


def test_discovery_schema_shrinks_without_allowing_authoritative_task_fields(execution):
    c, _ = execution
    payload = decision(c).model_dump(include={"summary", "candidate_selection", "missing_facts"})
    parsed = DiscoveryDecision.model_validate(payload)
    assert parsed.candidate_selection == decision(c).candidate_selection
    with pytest.raises(ValidationError):
        DiscoveryDecision.model_validate({**payload, "goal": "silently replace user goal"})
    schema = AgentOutputSchema(DiscoveryDecision).json_schema()
    assert "EvidenceGap" not in schema.get("$defs", {})
    old, new = discovery_schema_estimates()
    assert new < old * .85


async def test_compact_discovery_keeps_original_goal_and_saved_candidate_contract(execution):
    c, plan = execution
    c.gaode = Gaode()
    set_tracing_disabled(True)
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    task = ResearchTask(trip_id=c.trip_id, goal="按原始需求选候选，保留本次目标")
    ref = await runtime.research(task)
    report = c.repository.artifact(ref.artifact_id, c.trip_id, "research")["payload"]
    assert report["goal"] == task.goal
    assert report["candidate_selection"]
    assert {p["id"] for p in report["places"]} == set(c.places())
    assert report["facts"] and report["gaps"] == []
    assert c.repository.run(c.task_run_id)["counters"]["poi_search"] == 1


async def test_assessment_sends_independent_reasoning_setting_on_the_wire(execution, monkeypatch):
    c, plan = execution
    monkeypatch.setattr(get_settings(), "model_tool_reasoning_effort", "high")
    class Assessor(ScriptedModel):
        async def get_response(self, system_instructions, input, model_settings, *args, **kwargs):
            assert model_settings.reasoning.effort == get_settings().model_assessment_reasoning_effort
            return ModelResponse(output=[self.message(decision(c).model_dump_json())],
                                 usage=Usage(requests=1, input_tokens=10, output_tokens=10), response_id=None)
    runtime = SDKRuntime(c, None, Assessor(c, plan))
    runtime.research_task = ResearchTask(trip_id=c.trip_id, goal="评估已有候选")
    runtime.invocation_keys["research"] = "assessment-none"
    assert json.loads(await runtime.assess())["artifact_id"]


async def test_final_delivery_sends_independent_reasoning_setting_on_the_wire(execution, monkeypatch):
    c, plan = execution
    monkeypatch.setattr(get_settings(), "model_tool_reasoning_effort", "high")
    class FinalProbe(LoopingPlanner):
        async def get_response(self, system_instructions, input, model_settings, *args, **kwargs):
            if "当前为最终交付阶段" in system_instructions:
                assert model_settings.reasoning.effort == get_settings().model_planning_final_reasoning_effort
            return await super().get_response(system_instructions, input, model_settings, *args, **kwargs)
    model = FinalProbe(c, plan)
    runtime = SDKRuntime(c, None, model)
    assert await runtime.plan(*task_and_intent(c, plan))
    assert model.final_calls == 1
