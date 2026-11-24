"""Explicit time repairs restore durable research without spending on discovery."""
from datetime import timedelta

import pytest

from app.application.planning_workflow import PlanningWorkflow, research_reuse_intent
from app.config import get_settings
from app.contracts.trips import ArtifactRef, CandidateChoice, CandidateCoverage, ResearchReport, ResearchSelection, TripMessage, utcnow
from app.tools.travel import RunContext


def prior_draft(execution, message, *, stale=False, changed_requirements=False, missing_selection=False):
    old, plan = execution
    payload = old.repository.artifact(plan.report_ids[0], old.trip_id, "research")["payload"]
    report = ResearchReport.model_validate(payload)
    selection = ResearchSelection(candidates=[CandidateChoice(place_id=place.id, reason="已有真实研究候选") for place in report.places],
        coverage=[CandidateCoverage(category=role, status="SUFFICIENT", reason="已有足够真实候选") for role in ("activity", "meal", "hotel")],
        rationale="保留已有真实地点，修复时段")
    if not missing_selection:
        report.candidate_selection = selection
    saved_report = old.repository.save_artifact(old.task_run_id, old.lease, "research", "selected-prior", report.model_dump(mode="json"))
    plan.report_ids = [saved_report["id"]]
    saved_plan = old.repository.save_artifact(old.task_run_id, old.lease, "plan", "prior-draft", plan.model_dump(mode="json"))
    if stale:
        expired = [fact.model_copy(update={"expires_at": utcnow() - timedelta(seconds=1)}).model_dump(mode="json")
                   for fact in old.evidence().values() if fact.field == "poi"]
        old.repository.observe(old.task_run_id, old.lease, "expire-poi", {"facts": expired})
    old.repository.finish(old.task_run_id, old.lease, "PARTIAL")
    requirements = old.requirements.model_copy(update={"travelers": 3}) if changed_requirements else None
    run = old.repository.message(old.trip_id, old.user_id, TripMessage(content=message, requirements=requirements,
                                                                     confirm_constraint_changes=changed_requirements))
    assert old.repository.claim(run["id"], "repair-lease")
    c = RunContext(old.trip_id, run["id"], old.user_id, "repair-lease", old.repository, None, None)
    return c, plan, saved_plan, saved_report, selection


class Runtime:
    def __init__(self, c, plan):
        self.context, self.draft, self.plans, self.researches = c, plan, [], []

    async def plan(self, task, intent, feedback):
        self.plans.append((task, intent, feedback))
        draft = self.draft.model_copy(deep=True)
        draft.report_ids, draft.changed_dates, draft.base_plan_id = task.report_ids, task.changed_dates, task.base_plan_id
        saved = self.context.repository.save_artifact(self.context.task_run_id, self.context.lease, "plan", "repair", draft.model_dump(mode="json"))
        return ArtifactRef(artifact_id=saved["id"], status="READY", summary="仅修时段", missing_facts=[])

    async def research(self, task):
        self.researches.append(task)
        return None


@pytest.mark.parametrize("message", [
    "复用已有研究，只调整时段，不更换地点，修复交通衔接", "只修时段，不重新研究", "修复交通衔接，地点保持不变",
])
async def test_time_only_repair_reuses_report_and_restores_real_selection(execution, message):
    c, plan, base, report, selection = prior_draft(execution, message)
    assert c.candidate_pool()["selection"] is None
    runtime = Runtime(c, plan)
    result = await PlanningWorkflow(runtime).advance()
    assert result.status == "PLAN_READY" and len(runtime.plans) == 1
    assert runtime.plans[0][0].report_ids == [report["id"]]
    assert runtime.plans[0][1]["base_draft_id"] == base["id"]
    assert c.candidate_pool()["selection"] == selection.model_dump(mode="json")
    state = c.repository.workflow_state(c.task_run_id)
    assert state["research_reused"] and state["reuse_reports_only"]
    assert runtime.researches == []


async def test_time_only_unknown_feedback_preserves_validation_without_web_research(execution, monkeypatch):
    c, plan, _, _, _ = prior_draft(execution, "复用已有研究，只调整时段，不重新研究")
    monkeypatch.setattr(get_settings(), "tavily_api_key", "offline-only")
    monkeypatch.setattr(get_settings(), "auto_trust_government_sources", True)
    runtime = Runtime(c, plan)
    first = await PlanningWorkflow(runtime).advance()
    feedback = {"verdict": "UNKNOWN", "issues": [{"rule": "opening_hours", "verdict": "UNKNOWN", "message": "营业字段仍待核实"}]}
    result = await PlanningWorkflow(runtime).advance(feedback)
    assert result.status == "PARTIAL" and result.plan_id == first.plan_id
    assert len(runtime.plans) == 1 and runtime.researches == []


async def test_explicit_fact_supplement_is_not_disabled_by_report_reuse(execution, monkeypatch):
    c, plan, _, _, _ = prior_draft(execution, "复用已有研究，只调整时段，同时需要补查营业字段")
    monkeypatch.setattr(get_settings(), "tavily_api_key", "offline-only")
    monkeypatch.setattr(get_settings(), "auto_trust_government_sources", True)
    runtime = Runtime(c, plan)
    await PlanningWorkflow(runtime).advance()
    assert not c.repository.workflow_state(c.task_run_id)["reuse_reports_only"]
    await PlanningWorkflow(runtime).advance({"verdict": "UNKNOWN", "issues": [
        {"rule": "opening_hours", "verdict": "UNKNOWN", "message": "营业字段仍待核实"}]})
    assert len(runtime.researches) == 1


@pytest.mark.parametrize("failure", ["stale", "scope", "selection"])
async def test_explicit_no_research_never_reuses_stale_or_wrong_scope_evidence(execution, failure):
    c, plan, _, _, _ = prior_draft(execution, "复用已有研究，只修时段，不重新研究", stale=failure == "stale",
        changed_requirements=failure == "scope", missing_selection=failure == "selection")
    runtime = Runtime(c, plan)
    result = await PlanningWorkflow(runtime).advance()
    assert result.status == "PARTIAL"
    assert runtime.researches == [] and runtime.plans == []
    assert c.candidate_pool()["selection"] is None


@pytest.mark.parametrize("message,expected", [
    ("复用已有研究，不更换地点", (True, False)),
    ("复用已有研究，但换成其他餐厅", (False, False)),
    ("只调整时段，不换原有景点", (True, True)),
    ("复用已有研究，需要补查预约字段", (True, False)),
])
def test_positive_place_change_is_distinct_from_a_negated_change(message, expected):
    assert research_reuse_intent(message) == expected
