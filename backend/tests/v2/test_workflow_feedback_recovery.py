"""Restarts restore repair intent, rather than regenerating the original plan."""
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.application.planning_workflow import PlanningWorkflow
from app.config import get_settings
from app.contracts.trips import ArtifactRef, utcnow


class Repository:
    def __init__(self, state):
        self.state = state
        self.rounds = 0

    def workflow_state(self, run_id):
        return deepcopy(self.state)

    def update_workflow(self, run_id, lease, **changes):
        self.state.update(changes)
        return deepcopy(self.state)

    def consume(self, *args):
        self.rounds += 1

    def run(self, run_id):
        return {"counters": {}}


def runtime_with_pending(sample, feedback):
    req = sample[0]
    intent = {"goal": "只改第一天午餐", "changed_dates": [str(req.start_date)], "base_plan_id": None,
              "target_activity_ids": ["a1"]}
    repo = Repository({"phase": "REVISION", "revision_intent": intent, "report_ids": ["report"],
                       "plan_id": "old-draft", "pending_feedback": feedback,
                       "pending_feedback_plan_id": "old-draft", "quality_attempted": feedback.get("kind") == "quality"})
    context = SimpleNamespace(repository=repo, task_run_id="run", lease="lease", trip_id="trip", user_id="owner",
                              requirements=req, remaining_seconds=120, check=lambda: None, evidence=lambda: {})

    class Runtime:
        def __init__(self):
            self.context = context
            self.calls = []

        async def plan(self, task, received_intent, received_feedback):
            self.calls.append((task, received_intent, received_feedback))
            return ArtifactRef(artifact_id="repaired-draft", status="READY", summary="repaired", missing_facts=[])

        async def research(self, task):
            raise AssertionError("No research is needed for this repair")

    return Runtime(), repo, intent


@pytest.mark.parametrize("feedback", [
    {"kind": "quality", "suggestions": ["减少折返"]},
    {"verdict": "FAIL", "issues": [{"rule": "schedule", "verdict": "FAIL", "message": "活动重叠"}]},
    {"kind": "manager", "manager_action": "REVISE_PLAN", "instructions": ["用现有候选减少午餐往返"],
     "issues": [{"rule": "opening_hours", "verdict": "UNKNOWN", "message": "营业时间未确认"}]},
])
async def test_resume_uses_pending_feedback_and_clears_after_saved_plan(sample, monkeypatch, feedback):
    monkeypatch.setattr(get_settings(), "verified_source_domains", "")
    runtime, repo, intent = runtime_with_pending(sample, feedback)
    result = await PlanningWorkflow(runtime).advance()
    assert result.plan_id == "repaired-draft"
    task, received_intent, received_feedback = runtime.calls[0]
    assert received_feedback == feedback
    assert received_intent == intent
    assert task.changed_dates == [sample[0].start_date]
    assert repo.state["pending_feedback"] is None
    assert repo.state["pending_feedback_plan_id"] is None
    assert repo.state["phase"] == "VALIDATION"


async def test_unavailable_official_evidence_returns_existing_suggestion(sample, monkeypatch):
    monkeypatch.setattr(get_settings(), "verified_source_domains", "")
    feedback = {"verdict": "UNKNOWN", "issues": [{"rule": "opening_hours", "verdict": "UNKNOWN", "message": "营业时间未确认"}]}
    runtime, repo, _ = runtime_with_pending(sample, feedback)
    result = await PlanningWorkflow(runtime).advance()
    assert result.status == "PARTIAL"
    assert result.plan_id == "old-draft"
    assert runtime.calls == []


async def test_route_unknown_without_new_data_does_not_regenerate_plan(sample, monkeypatch):
    monkeypatch.setattr(get_settings(), "verified_source_domains", "")
    feedback = {"verdict": "UNKNOWN", "issues": [{"rule": "route", "verdict": "UNKNOWN", "message": "缺交通证据"}]}
    runtime, repo, _ = runtime_with_pending(sample, feedback)
    result = await PlanningWorkflow(runtime).advance()
    assert result.status == "PARTIAL" and result.plan_id == "old-draft"
    assert runtime.calls == []
    assert repo.state["pending_feedback"] == feedback


async def test_second_failed_validation_preserves_latest_draft(sample):
    feedback = {"verdict": "FAIL", "issues": [{"rule": "schedule", "verdict": "FAIL", "message": "活动重叠"}]}
    runtime, repo, _ = runtime_with_pending(sample, feedback)
    repo.state["validation_repair_source"] = "original-draft"
    result = await PlanningWorkflow(runtime).advance()
    assert result.status == "PARTIAL" and result.plan_id == "old-draft"
    assert runtime.calls == []


async def test_fail_repair_waits_for_actual_resource_room(sample, monkeypatch):
    feedback = {"verdict": "FAIL", "issues": [{"rule": "schedule", "verdict": "FAIL", "message": "活动重叠"}]}
    runtime, repo, _ = runtime_with_pending(sample, feedback)
    monkeypatch.setattr("app.application.model_budget.can_afford_request", lambda *args, **kwargs: False)
    result = await PlanningWorkflow(runtime).advance()
    assert result.status == "PARTIAL" and result.plan_id == "old-draft"
    assert runtime.calls == []


@pytest.mark.parametrize("new_report,verification_left,change,expect_replan", [
    ("new-evidence", 10000, "new", True),
    ("report", 10000, "none", False),
    ("new-evidence", 0, "new", False),
    ("new-report-only", 10000, "none", False),
    ("new-id-same-value", 10000, "same-value", False),
    ("refreshed-proof", 10000, "refreshed", True),
    ("irrelevant-date", 10000, "other-date", False),
])
async def test_fact_repair_uses_reserved_verification_budget_and_actual_new_reports(
        sample, monkeypatch, new_report, verification_left, change, expect_replan):
    monkeypatch.setattr(get_settings(), "model_token_budget", 100000)
    monkeypatch.setattr(get_settings(), "tavily_api_key", "offline-test-placeholder")
    monkeypatch.setattr(get_settings(), "auto_trust_government_sources", True)
    feedback = {"verdict": "UNKNOWN", "issues": [{"rule": "opening_hours", "verdict": "UNKNOWN", "message": "营业时间未确认"}]}
    runtime, repo, _ = runtime_with_pending(sample, feedback)
    fact = sample[3]["baseline-hours-0"].model_copy(deep=True)
    evidence = {}
    if change == "same-value":
        evidence[fact.id] = fact
    if change == "refreshed":
        evidence[fact.id] = fact.model_copy(update={"expires_at": utcnow() - timedelta(seconds=1)})
    runtime.context.evidence = lambda: evidence
    # Collection has closed and the cumulative 55% line was crossed, but
    # verification owns its own remaining allowance.
    runtime.context.budget_state = lambda: {"research_remaining_tokens": verification_left,
                                          "collection_remaining_tokens": 0,
                                          "model_remaining_tokens": 40000,
                                          "web_remaining": 2, "search_remaining": 0, "http_remaining": 2}
    researched = []
    async def research(task):
        researched.append(task)
        # A failed web observation and a new report ID are not proof.
        repo.state["failed_web_observation"] = "search-returned-no-proof"
        if change in {"new", "refreshed"}:
            evidence[fact.id] = fact
        elif change == "same-value":
            evidence["replacement-id"] = fact.model_copy(update={"id": "replacement-id"})
        elif change == "other-date":
            evidence[fact.id] = fact.model_copy(update={"applies_on": [fact.observed_at.date()]})
        return ArtifactRef(artifact_id=new_report, status="READY", summary="补齐事实", missing_facts=[])
    runtime.research = research
    result = await PlanningWorkflow(runtime).advance()
    assert bool(runtime.calls) is expect_replan
    assert bool(researched) is (verification_left > 0)
    assert result.plan_id == ("repaired-draft" if expect_replan else "old-draft")


async def test_interrupted_repair_does_not_clear_pending_feedback(sample):
    feedback = {"kind": "quality", "suggestions": ["减少折返"]}
    runtime, repo, _ = runtime_with_pending(sample, feedback)

    async def interrupted(*args):
        raise TimeoutError()

    runtime.plan = interrupted
    with pytest.raises(TimeoutError):
        await PlanningWorkflow(runtime).advance()
    assert repo.state["pending_feedback"] == feedback
    assert repo.state["pending_feedback_plan_id"] == "old-draft"
