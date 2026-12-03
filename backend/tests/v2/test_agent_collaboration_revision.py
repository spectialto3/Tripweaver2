"""Offline regressions for candidate ownership, compact context and refinement."""
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agents import Runner

from app.agents.v2.context_views import snapshot_filter
from app.agents.v2.runtime import SDKRuntime, ResearchHooks, VerificationCollectionEnded
from app.application.execution import TripExecutionController
from app.application.discovery_context import index_places
from app.application.plan_assembler import assemble_plan
from app.application.route_acquisition import RouteComparison, compare_candidate_routes
from app.application.verification_targets import unresolved_targets
from app.contracts.agent_io import PlanningDecision
from app.contracts.trips import CandidateChoice, CandidateCoverage, ResearchSelection, ResearchTask, ResearchDecision
from app.domain.research import apply_selection
from app.persistence.models import TaskRun
from tests.v2.test_planning_final_delivery import task_and_intent
from tests.v2.test_required_route_acquisition import Gaode, without_route_proof
from tests.v2.test_sdk_integration import ScriptedModel


def selection(c):
    return ResearchSelection(candidates=[CandidateChoice(place_id=p.id, reason="本场景适用") for p in c.places().values()],
        coverage=[CandidateCoverage(category=kind, status="SUFFICIENT", reason="有适用候选")
                  for kind in ("activity", "meal", "hotel")], rationale="本次完整候选快照")


def save_plan(c, controller, plan, key):
    artifact = c.repository.save_artifact(c.task_run_id, c.lease, "plan", key, plan.model_dump(mode="json"))
    controller.register_draft(artifact["id"])
    return artifact["id"]


def test_removed_candidates_cannot_return_through_old_report(execution):
    c, plan = execution
    old_id = plan.report_ids[0]
    payload = c.repository.artifact(old_id, c.trip_id, "research")["payload"]
    payload["places"] = [p for p in payload["places"] if p["id"] != "p1"]
    new = c.repository.save_artifact(c.task_run_id, c.lease, "research", "new-current", payload)
    c.repository.update_workflow(c.task_run_id, c.lease, report_ids=[old_id, new["id"]], current_research_report_id=new["id"])
    task, intent = task_and_intent(c, plan)
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    view = json.loads(runtime._planning_input({"params": task.model_dump(mode="json"), "intent": intent}))
    assert len(view["reports"]) == 1
    assert "p1" not in {p["id"] for p in view["reports"][0]["places"]}
    with pytest.raises(ValueError, match="未获允许"):
        assemble_plan(c, PlanningDecision(title=plan.title, days=plan.days), task, intent)
    assert c.repository.artifact(old_id, c.trip_id, "research")["payload"]["places"][1]["id"] == "p1"


def test_region_anchor_is_neither_sufficient_coverage_nor_an_activity(execution):
    c, plan = execution
    chosen = selection(c)
    chosen.candidates[0].usage = "region_anchor"
    with pytest.raises(ValueError, match="SUFFICIENT"):
        apply_selection(c.requirements, c.candidate_pool(), chosen)
    chosen.coverage[0].status = "NEEDS_MORE"
    c.record_selection(chosen)
    payload = c.repository.artifact(plan.report_ids[0], c.trip_id, "research")["payload"]
    payload["candidate_selection"] = chosen.model_dump(mode="json")
    report = c.repository.save_artifact(c.task_run_id, c.lease, "research", "anchors", payload)
    c.repository.update_workflow(c.task_run_id, c.lease, current_research_report_id=report["id"])
    task, intent = task_and_intent(c, plan)
    with pytest.raises(ValueError, match="未获允许"):
        assemble_plan(c, PlanningDecision(title=plan.title, days=plan.days), task, intent)


def test_context_keeps_latest_parallel_calls_and_error_but_drops_old_history():
    old = [{"type": "function_call", "call_id": "old", "arguments": "huge" * 1000},
           {"type": "function_call_output", "call_id": "old", "output": "huge" * 1000}]
    new = [{"type": "function_call", "call_id": key, "arguments": "{}"} for key in ("a", "b")]
    new += [{"type": "function_call_output", "call_id": key, "output": "INVALID_TOOL_ARGUMENTS"} for key in ("a", "b")]
    data = SimpleNamespace(model_data=SimpleNamespace(input=[{"role": "user", "content": "original"}, *old, *new], instructions="system"))
    result = snapshot_filter(lambda: {"task": "周边午餐", "best_plan": "saved"})(data)
    assert result.instructions == "system"
    assert result.input[1:] == new
    assert json.loads(result.input[0]["content"])["task"] == "周边午餐"
    assert "huge" not in json.dumps(result.input)


async def test_forced_assessment_keeps_delegation_and_all_unselected_coordinates(execution, monkeypatch):
    c, plan = execution
    extra = [c.places()["p1"].model_copy(update={"id": f"meal-{i}", "name": f"独立餐厅{i}"}) for i in range(10)]
    c.repository.observe(c.task_run_id, c.lease, "more-meals", {"places": [p.model_dump(mode="json") for p in extra]})
    c.projection.invalidate()
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    runtime.research_task = ResearchTask(trip_id=c.trip_id, goal="保持原要求", questions=["只补西湖附近午餐"])
    decision = ResearchDecision(goal="test", summary="test", candidate_selection=selection(c), missing_facts=[])
    run = AsyncMock(return_value=SimpleNamespace(final_output=decision))
    monkeypatch.setattr(Runner, "run", run)
    monkeypatch.setattr(runtime, "save_decision", lambda value: "saved")
    await runtime.assess()
    data = json.loads(run.call_args.args[1])
    assert data["task"]["questions"] == ["只补西湖附近午餐"]
    index = index_places(data["research_state"]["available_index"])
    assert {p["id"] for p in index} >= {p.id for p in extra}
    assert all("longitude" in p and "latitude" in p for p in index)


async def test_route_comparison_supports_multiday_far_candidates_and_reuses_proof(execution):
    c, plan = execution
    with c.repository.transaction() as session:
        run = session.get(TaskRun, c.task_run_id)
        run.requirements = {**run.requirements, "days": 2, "end_date": "2026-11-02"}
    # A different requirement snapshot needs its own authorized observations.
    c.repository.observe(c.task_run_id, c.lease, "two-day-places", {"places": [p.model_dump(mode="json") for p in c.places().values()]})
    c.projection.invalidate()
    without_route_proof(c)
    c.gaode = Gaode()
    requests = [RouteComparison(from_place_id=a, to_place_id=b, mode="transit", on="2026-11-02")
                for a, b in [("p0", "p1"), ("p1", "p2"), ("p2", "p0")]]
    result = await compare_candidate_routes(c, requests, {"p0", "p1", "p2"})
    assert all(row["status"] == "VERIFIED" for row in result["routes"])
    assert c.gaode.peak == 3
    count = len(c.gaode.calls)
    assert await compare_candidate_routes(c, requests, {"p0", "p1", "p2"}) == result
    assert len(c.gaode.calls) == count
    requests[0].to_place_id = "foreign-trip"
    assert (await compare_candidate_routes(c, requests, {"p0", "p1", "p2"}))["status"] == "REJECTED"
    assert len(c.gaode.calls) == count


def test_multiple_refinements_require_progress_and_keep_original(execution):
    c, plan = execution
    controller = TripExecutionController(c, None)
    c.repository.update_workflow(c.task_run_id, c.lease, report_ids=plan.report_ids)
    first = save_plan(c, controller, plan, "original")
    for index in range(2):
        instructions = [f"改进动线尝试 {index}"]
        assert controller.refinement_rejection("planning", instructions) is None
        draft = save_plan(c, controller, plan, f"same-{index}")
        controller.record_refinement("planning", instructions, draft)
    assert "连续两次" in controller.refinement_rejection("planning", ["再改一次"])
    state = c.repository.workflow_state(c.task_run_id)
    assert state["best_deliverable"]["artifact_id"] == first
    assert len(state["refinement"]["history"]) == 2
    assert controller.refinement_rejection("research", ["补充西湖附近餐厅"]) is None


def test_improved_draft_allows_next_refinement_and_rejects_exact_repeat(execution):
    c, plan = execution
    controller = TripExecutionController(c, None)
    c.repository.update_workflow(c.task_run_id, c.lease, report_ids=plan.report_ids)
    slow = plan.model_copy(deep=True)
    slow.days[0].routes[0].duration_minutes = 90
    save_plan(c, controller, slow, "slow")
    instructions = ["缩短长转场"]
    assert controller.refinement_rejection("planning", instructions) is None
    draft = save_plan(c, controller, plan, "faster")
    controller.record_refinement("planning", instructions, draft)
    assert controller.refinement_rejection("planning", ["进一步改善区域衔接"]) is None
    assert c.repository.workflow_state(c.task_run_id)["refinement"]["history"][0]["improved"]


async def test_cost_goal_is_not_finished_by_existing_hours_and_reservation(execution):
    c, _ = execution
    c.record_selection(selection(c))
    task = ResearchTask(trip_id=c.trip_id, goal="核实费用", purpose="verify",
                        targets=[{"place_id": "p0", "field": "cost"}])
    assert unresolved_targets(c, task) == [{"place_id": "p0", "field": "cost"}]
    c.verification_task = task
    c.research_phase, c.verification_collecting = "VERIFY", True
    # No relevant price body: the collector must stay active despite other facts.
    await ResearchHooks(c).on_llm_start(None, SimpleNamespace(name="Research"), "当前是事实核验阶段", [])


async def test_fact_tool_rejects_unrequested_fields_before_invocation(execution):
    from app.agents.v2.tool_scope import verification_scope
    c, _ = execution
    c.verification_task = ResearchTask(trip_id=c.trip_id, goal="费用", purpose="verify",
                                     targets=[{"place_id": "p0", "field": "cost"}])
    invoke = AsyncMock(return_value="checked")
    tool = verification_scope(SimpleNamespace(name="verify_public_facts", on_invoke_tool=invoke), c)
    assert json.loads(await tool.on_invoke_tool(None, json.dumps({"claims": [{"place_id": "p1", "field": "cost"}]})))["status"] == "REJECTED"
    invoke.assert_not_awaited()
    assert await tool.on_invoke_tool(None, json.dumps({"claims": [{"place_id": "p0", "field": "cost"}]})) == "checked"


def test_manager_can_read_beyond_summary_limits(execution):
    c, plan = execution
    controller = TripExecutionController(c, None)
    first = save_plan(c, controller, plan, "preview")
    result = controller.inspect_plan(first)
    assert len(result["days"][0]["activities"]) == len(plan.days[0].activities)
    assert result["next_day_offset"] is None
    assert controller.inspect_plan("unowned")["status"] == "REJECTED"


def test_request_history_is_trip_scoped_and_keeps_unstructured_preferences(execution):
    from app.contracts.trips import TripMessage
    from app.tools.travel import RunContext
    from app.persistence.repository import NotFound
    c, plan = execution
    with c.repository.transaction() as session:
        session.get(TaskRun, c.task_run_id).input = "喜欢安静街区，不喜欢网红打卡"
    c.repository.finish(c.task_run_id, c.lease, "PARTIAL")
    run = c.repository.message(c.trip_id, c.user_id, TripMessage(content="只调整午餐时间"))
    c.repository.claim(run["id"], "new-lease")
    followup = RunContext(c.trip_id, run["id"], c.user_id, "new-lease", c.repository, None, None)
    runtime = SDKRuntime(followup, None, ScriptedModel(followup, plan))
    history = runtime.request_history_view()
    assert history["requests"][0]["message"] == "喜欢安静街区，不喜欢网红打卡"
    assert "当前确认" in history["precedence"]
    with pytest.raises(NotFound):
        c.repository.request_history(run["id"], "different-owner")


def test_geographic_detour_is_visible_even_with_different_poi_ids(sample):
    from app.domain.itinerary_quality import assess_quality
    _, plan, report, facts = sample
    plan.days[0].activities[2].kind = "activity"
    report.places[0].longitude = 120.1
    report.places[1].longitude = 120.2
    report.places[2].longitude = 120.101
    quality = assess_quality(plan, [report], facts)
    issue = next(issue for issue in quality["issues"] if issue["rule"] == "geographic_detour")
    assert issue["activity_ids"] == ["a0", "a1", "a2"]


def test_fact_only_refinement_does_not_require_another_planning_budget(execution, monkeypatch):
    from app.config import get_settings
    c, plan = execution
    with c.repository.transaction() as session:
        session.get(TaskRun, c.task_run_id).input = "请核实门票费用"
    c.repository.update_workflow(c.task_run_id, c.lease, report_ids=plan.report_ids)
    controller = TripExecutionController(c, None)
    save_plan(c, controller, plan, "fact-only")
    monkeypatch.setattr(get_settings(), "tavily_api_key", "offline-placeholder")
    c.repository.record_model_usage(c.task_run_id, c.lease, get_settings().model_repair_budget, 0, 100000, phase="repair")
    assert controller.refinement_rejection("research", ["只核实 p0 的费用"], purpose="verify") is None
    assert controller.refinement_rejection("planning", ["重新编排"]) is None
    monkeypatch.setattr(get_settings(), "model_phase_borrowing", False)
    assert "额度不足" in controller.refinement_rejection("planning", ["重新编排"])
