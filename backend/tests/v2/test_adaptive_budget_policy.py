"""Budget borrowing, paid-work boundaries and model-selected closure, offline."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from agents import RunContextWrapper
import pytest

from app.adapters.model_provider import ProviderModel
from app.agents.v2.runtime import MANAGER, SDKRuntime
from app.application.budget_policy import effective_token_budget, policy_for
from app.application.model_budget import ModelRequestBudgetExceeded, admit_request, remaining_tokens, token_estimate
from app.config import get_settings
from app.contracts.trips import HardConstraint
from tests.v2.test_planning_final_delivery import task_and_intent
from tests.v2.test_sdk_integration import ScriptedModel


def test_two_days_and_explicit_constraints_receive_more_capacity(sample, monkeypatch):
    settings = get_settings()
    for key, value in {"model_token_budget": 180000, "model_additional_day_budget": 60000,
                       "model_constraint_budget": 3000, "model_max_token_budget": 1000000}.items():
        monkeypatch.setattr(settings, key, value)
    requirements = sample[0]
    first = policy_for(SimpleNamespace(requirements=requirements))
    second_req = requirements.model_copy(update={"days": 2})
    second = policy_for(SimpleNamespace(requirements=second_req))
    constrained = second_req.model_copy(update={"hard_constraints": [HardConstraint(id="keep", kind="keep", value="西湖")]})
    assert first.total_limit == 180000 and second.total_limit == 240000
    assert policy_for(SimpleNamespace(requirements=constrained)).total_limit == 243000
    assert second.phase_targets["repair"] > first.phase_targets["repair"]
    monkeypatch.setattr(settings, "model_max_token_budget", 200000)
    assert policy_for(SimpleNamespace(requirements=second_req)).total_limit == 200000


def test_soft_target_can_borrow_but_strict_mode_still_enforces_it(execution, monkeypatch):
    c, _ = execution
    monkeypatch.setattr(get_settings(), "model_phase_borrowing", True)
    used = policy_for(c).phase_targets["discovery"] + 100
    c.repository.record_model_usage(c.task_run_id, c.lease, used, 0, effective_token_budget(c), phase="discovery")
    admission = admit_request(c, "现有候选的定向补查", phase="discovery", requested_output=2000)
    assert admission.max_output_tokens == 2000 and admission.borrowed_tokens > 0
    assert admission.reserved_tokens > 0
    monkeypatch.setattr(get_settings(), "model_phase_borrowing", False)
    with pytest.raises(ModelRequestBudgetExceeded):
        admit_request(c, "现有候选的定向补查", phase="discovery", requested_output=2000)


def test_final_delivery_cannot_spend_the_manager_closure_reserve(execution):
    c, _ = execution
    reserve = policy_for(c).manager_reserve
    spent = effective_token_budget(c) - reserve - 5000
    c.repository.record_model_usage(c.task_run_id, c.lease, spent, 0, effective_token_budget(c), phase="planning")
    result = admit_request(c, "已确认方案", phase="planning_final", requested_output=24000)
    assert result.reserved_tokens >= reserve
    assert result.estimated_input + result.max_output_tokens <= remaining_tokens(c) - reserve


def test_candidate_supplement_keeps_replanning_capacity_after_blocked_draft(execution):
    c, plan = execution
    saved = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "blocked-initial", plan.model_dump(mode="json"))
    c.repository.update_workflow(c.task_run_id, c.lease, latest_plan={"artifact_id": saved["id"], "eligible": False})
    policy = policy_for(c)
    for phase in ("discovery", "assessment", "research_correction"):
        result = admit_request(c, "补充当前午餐候选并保留原稿", phase=phase, requested_output=2000)
        assert result.reserved_tokens >= policy.manager_reserve + policy.final_reserve


def test_manager_uses_saved_closure_instead_of_repaying_large_review_input(execution):
    c, plan = execution
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    saved = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "before-close", plan.model_dump(mode="json"))
    c.manager_closing_input = lambda: {"latest_plan": {"artifact_id": saved["id"]}, "report_ids": plan.report_ids}
    left = 16000
    c.repository.record_model_usage(c.task_run_id, c.lease, effective_token_budget(c) - left, 0,
                                    effective_token_budget(c), phase="manager")
    provider = ProviderModel(ScriptedModel(c, plan), context=c)
    args, _ = provider.admit([MANAGER, [{"role": "user", "content": "重复旧行程" * 10000}],
                              runtime.manager.model_settings, runtime.manager.tools, None], {})
    assert [tool.name for tool in args[3]] == ["finish_trip"]
    assert args[2].tool_choice == "auto"
    assert c.model_phase == "manager_closure"
    assert args[2].reasoning.effort == get_settings().model_manager_closing_reasoning_effort
    assert args[2].max_tokens <= get_settings().model_manager_closing_output_tokens
    assert json.loads(args[1][0]["content"])["latest_plan"]["artifact_id"] == saved["id"]
    assert c.repository.artifact(saved["id"], c.trip_id, "plan")


def test_whole_run_hard_cap_survives_phase_borrowing(execution, monkeypatch):
    c, _ = execution
    monkeypatch.setattr(get_settings(), "model_phase_borrowing", True)
    limit = effective_token_budget(c)
    c.repository.record_model_usage(c.task_run_id, c.lease, limit, 0, limit, phase="discovery")
    with pytest.raises(ModelRequestBudgetExceeded):
        admit_request(c, "收尾", phase="manager_closure")


def test_long_exploration_reasoning_does_not_inflate_clean_delivery_reserve(execution):
    c, plan = execution
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    clean = {"instructions": runtime.final_planner.instructions, "input": "当前候选和已保存路线", "tools": [], "output_schema": None}
    c.planning_final_request = lambda: clean
    provider = ProviderModel(ScriptedModel(c, plan), context=c)
    provider.admit([runtime.final_planner.instructions.replace("当前为最终交付阶段", "探索"),
                    [{"role": "user", "content": "候选池"}, {"type": "reasoning", "content": "探索思考" * 5000}],
                    runtime.final_planner.model_settings, [], None], {})
    assert c.planning_delivery_input_tokens == token_estimate(clean)
    assert c.planning_delivery_input_tokens < token_estimate("探索思考" * 5000)


async def test_planning_receives_controlled_assembly_reason_before_retry(execution):
    c, plan = execution
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    task, intent = task_and_intent(c, plan)
    from app.contracts.agent_io import PlanningDecision
    decision = PlanningDecision(title=plan.title, days=plan.days)
    invalid = decision.model_copy(deep=True)
    invalid.days[0].activities[0].place_id = "outside-pool"
    runtime.planning_task, runtime.planning_intent = task, intent
    runtime.invocation_keys["planning"] = "bounded-correction"

    async def reject(*_):
        return await runtime._extract_plan(SimpleNamespace(final_output=invalid))
    runtime.planning_tool.on_invoke_tool = AsyncMock(side_effect=reject)
    result = await runtime._invoke_planning_tool(RunContextWrapper(context=c), task)
    assert c.repository.artifact(result.artifact_id, c.trip_id, "plan")
    assert runtime.planning_feedback["issues"][0]["code"] == "UNKNOWN_PRIMARY_PLACE"
    assert runtime.planning_feedback["rejected_decision"]["days"][0]["activities"][0]["place_id"] == "outside-pool"
    runtime.planning_tool.on_invoke_tool.assert_awaited_once()



def test_manager_and_delivery_honor_independent_high_reasoning_settings(execution, monkeypatch):
    config = get_settings()
    for name, value in {"model_manager_reasoning_effort": "high", "model_manager_output_tokens": 12000,
                        "model_planning_reasoning_effort": "high", "model_planning_output_tokens": 32000,
                        "model_planning_final_reasoning_effort": "high", "model_planning_final_output_tokens": 24000,
                        "model_repair_reasoning_effort": "high", "model_repair_output_tokens": 22000}.items():
        monkeypatch.setattr(config, name, value)
    c, plan = execution
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    assert runtime.manager.model_settings.reasoning.effort == "high"
    assert runtime.manager.model_settings.max_tokens == 12000
    assert runtime.final_planner.model_settings.reasoning.effort == "high"
    assert runtime.final_planner.model_settings.max_tokens == 24000
    c.model_phase_override = "repair"
    args, _ = ProviderModel(ScriptedModel(c, plan), context=c).admit(
        [runtime.final_planner.instructions, "具体路线冲突", runtime.final_planner.model_settings, [], None], {})
    assert c.model_phase == "repair_final"
    assert args[2].reasoning.effort == "high" and args[2].max_tokens == 22000
