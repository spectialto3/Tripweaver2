"""Supplementary research cannot consume the capacity reserved for delivery."""
import pytest

from app.application.planning_workflow import PlanningWorkflow
from app.config import get_settings
from app.contracts.trips import ArtifactRef
from tests.v2.test_workflow_feedback_recovery import runtime_with_pending


def with_resources(sample, monkeypatch, *, rule="opening_hours", proof_field=None, **changes):
    settings = get_settings()
    monkeypatch.setattr(settings, "tavily_api_key", "offline-key-only")
    monkeypatch.setattr(settings, "model_token_budget", 100000)
    monkeypatch.setattr(settings, "auto_trust_government_sources", True)
    feedback = {"verdict": "UNKNOWN", "issues": [{"rule": rule, "verdict": "UNKNOWN", "message": "需要补充真实证据"}]}
    runtime, repo, _ = runtime_with_pending(sample, feedback)
    budgets = {"web_remaining": 3, "search_remaining": 2, "http_remaining": 4,
               "collection_remaining_tokens": 1000, "model_remaining_tokens": 30000, **changes}
    runtime.context.budget_state = lambda: budgets
    facts = {}
    runtime.context.evidence = lambda: facts
    calls = []

    async def research(task):
        calls.append(task)
        field = proof_field or ("poi" if rule in {"poi", "evidence"} else "opening_hours")
        original = sample[3]["f0" if field == "poi" else "baseline-hours-0"]
        proof = original.model_copy(update={"id": "new-real-supplement", "field": field})
        facts[proof.id] = proof
        return ArtifactRef(artifact_id="supplement-report", status="PARTIAL", summary="补查完成", missing_facts=[])

    runtime.research = research
    return runtime, repo, calls


@pytest.mark.parametrize("changes", [
    {"collection_remaining_tokens": 0},
    {"model_remaining_tokens": 24999},
    {"web_remaining": 0},
])
async def test_exhausted_resource_retains_existing_suggestion_without_new_research(sample, monkeypatch, changes):
    runtime, repo, calls = with_resources(sample, monkeypatch, **changes)
    result = await PlanningWorkflow(runtime).advance()
    assert result.status == "PARTIAL" and result.plan_id == "old-draft"
    assert calls == [] and runtime.calls == []
    assert not repo.state.get("supplemented")


@pytest.mark.parametrize("rule", ["poi", "evidence"])
async def test_poi_supplement_can_progress_without_remaining_web_calls(sample, monkeypatch, rule):
    runtime, _, calls = with_resources(sample, monkeypatch, rule=rule, web_remaining=0)
    result = await PlanningWorkflow(runtime).advance()
    assert result.status == "PLAN_READY"
    assert len(calls) == 1 and runtime.calls


async def test_empty_web_and_poi_capacity_returns_existing_suggestion(sample, monkeypatch):
    runtime, _, calls = with_resources(sample, monkeypatch, rule="poi", web_remaining=0, http_remaining=0)
    result = await PlanningWorkflow(runtime).advance()
    assert result.status == "PARTIAL" and calls == []


async def test_valid_token_reserve_and_web_capacity_allow_targeted_supplement(sample, monkeypatch):
    runtime, _, calls = with_resources(sample, monkeypatch, model_remaining_tokens=25000)
    result = await PlanningWorkflow(runtime).advance()
    assert result.status == "PLAN_READY"
    assert len(calls) == 1 and calls[0].questions == ["需要补充真实证据"]


async def test_unrelated_poi_refresh_does_not_trigger_replan_for_opening_gap(sample, monkeypatch):
    runtime, _, calls = with_resources(sample, monkeypatch, proof_field="poi")
    result = await PlanningWorkflow(runtime).advance()
    assert len(calls) == 1
    assert result.status == "PARTIAL" and result.plan_id == "old-draft"
    assert runtime.calls == []
