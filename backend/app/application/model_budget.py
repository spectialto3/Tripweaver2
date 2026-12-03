"""Pre-request resource admission. Estimates are conservative, not provider billing."""
from dataclasses import dataclass
import json
import math

from ..config import get_settings
from ..persistence.repository import BudgetExceeded
from .budget_policy import effective_token_budget, policy_for


class ModelRequestBudgetExceeded(BudgetExceeded):
    def __init__(self, phase, *, estimated_input=0, remaining=0):
        super().__init__("模型请求超出可用资源，已保留现有资料")
        self.phase, self.estimated_input, self.remaining = phase, estimated_input, remaining


class IncompleteModelOutput(RuntimeError):
    pass


def phase_for(instructions):
    text = instructions or ""
    if "TripWeaver 旅行规划系统唯一的 Manager" in text:
        return "manager"
    if "当前处于最终评估阶段" in text:
        return "assessment"
    if "当前是事实核验阶段" in text:
        return "verification"
    if "专业旅行研究 Agent" in text:
        return "discovery"
    if "专业行程规划 Agent" in text:
        return "planning_final" if "当前为最终交付阶段" in text else "planning"
    return "repair"


def request_phase(c, instructions):
    override = getattr(c, "model_phase_override", None)
    phase = getattr(c, "active_model_phase", None) or phase_for(instructions)
    if phase in ("planning", "planning_final") and override in ("repair", "quality"):
        return override + ("_final" if phase == "planning_final" else "")
    return phase


def token_estimate(value):
    def serialize(item):
        if hasattr(item, "model_dump"):
            return item.model_dump(mode="json")
        return str(item)
    raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=serialize, separators=(",", ":"))
    ascii_count = sum(ord(char) < 128 for char in raw)
    # No provider tokenizer is bundled. Include non-Latin text and protocol
    # overhead explicitly; measured provider usage remains the authoritative bill.
    return math.ceil((ascii_count / 3.5 + (len(raw) - ascii_count) * 1.35) * 1.1) + 256


def remaining_tokens(c):
    counters = c.repository.run(c.task_run_id)["counters"]
    return max(0, effective_token_budget(c) - counters.get("model_input_tokens", 0) - counters.get("model_output_tokens", 0))


def assert_paid_work(c):
    c.check()
    if remaining_tokens(c) <= 0:
        raise ModelRequestBudgetExceeded("paid_tool")


def phase_spent(c, phase):
    name = phase.removesuffix("_final")
    usage = c.repository.workflow_state(c.task_run_id).get("model_usage_by_phase", {})
    spent = usage.get(name, {}).get("total_tokens", 0)
    return spent + usage.get(name + "_final", {}).get("total_tokens", 0)


def phase_target_remaining(c, phase):
    policy = policy_for(c)
    target = policy.phase_targets.get(phase.removesuffix("_final"), policy.total_limit)
    return max(0, target - phase_spent(c, phase))


def protected_tokens(c, phase):
    """Keep delivery and closure payable; targets may borrow everything else."""
    if phase == "manager_closure":
        return 0
    policy = policy_for(c)
    closing = max(policy.manager_reserve, getattr(c, "manager_closing_reserve", 0))
    settings = get_settings()
    state = c.repository.workflow_state(c.task_run_id)
    has_draft = bool(state.get("latest_plan") or state.get("plan_id"))
    candidate_phase = phase in ("discovery", "assessment", "research_correction")
    revision = phase.removesuffix("_final") in ("repair", "quality") or candidate_phase and has_draft
    delivery_output = settings.model_repair_output_tokens if revision else settings.model_planning_final_output_tokens
    final = max(policy.final_reserve, getattr(c, "planning_delivery_input_tokens", 0) + delivery_output)
    reserve = closing
    if not phase.endswith("_final") and (not has_draft or candidate_phase or phase in ("planning", "repair", "quality")):
        reserve += final
    # Discovery must leave room for selecting candidates and first arranging them.
    needs_planning_reserve = phase in ("discovery", "assessment", "research_correction") or (
        phase == "verification" and policy.borrowing)
    if not has_draft and needs_planning_reserve:
        # A phase target is not a mandatory reservation. Smaller configured run
        # caps must still leave usable research space; final delivery is already
        # protected separately, even when exploration has to yield early.
        reserve += min(phase_target_remaining(c, "planning"), int(policy.total_limit * .2))
        if phase == "discovery":
            reserve += phase_target_remaining(c, "assessment")
    return reserve


def phase_remaining(c, phase):
    remaining = remaining_tokens(c)
    if phase.startswith("manager"):
        return remaining
    if policy_for(c).borrowing:
        return max(0, remaining - protected_tokens(c, phase))
    return min(remaining, phase_target_remaining(c, phase))


def manager_closure_only(c):
    return remaining_tokens(c) <= max(policy_for(c).manager_reserve,
                                      getattr(c, "manager_closing_reserve", 0))


def output_tokens_for(phase):
    settings = get_settings()
    names = {"manager": "manager", "manager_closure": "manager_closing", "assessment": "assessment",
             "research_correction": "research_correction", "planning": "planning", "planning_final": "planning_final",
             "repair": "repair", "repair_final": "repair", "quality": "repair", "quality_final": "repair"}
    return getattr(settings, "model_" + names.get(phase, "tool") + "_output_tokens")


@dataclass(frozen=True)
class Admission:
    phase: str
    estimated_input: int
    max_output_tokens: int
    remaining_tokens: int
    reserved_tokens: int
    borrowed_tokens: int = 0


def admit_request(c, input_data, *, phase, requested_output=None):
    settings = get_settings()
    c.check()
    estimate, remaining = token_estimate(input_data), remaining_tokens(c)
    output = requested_output or output_tokens_for(phase)
    reserve = protected_tokens(c, phase)
    capacity = remaining - estimate - reserve
    policy = policy_for(c)
    if not policy.borrowing and phase not in ("planning_final", "quality", "quality_final", "manager", "manager_closure"):
        capacity = min(capacity, phase_target_remaining(c, phase) - estimate)
    if phase == "verification" and getattr(c, "verification_collecting", False):
        capacity = min(capacity, phase_remaining(c, phase) - estimate - settings.model_verification_reserve)
    output = min(output, capacity)
    minimum = 512 if phase in ("discovery", "verification", "manager", "manager_closure") else 1024
    if output < minimum:
        raise ModelRequestBudgetExceeded(phase, estimated_input=estimate, remaining=remaining)
    target = policy.phase_targets.get(phase.removesuffix("_final"))
    spent = phase_spent(c, phase)
    borrowed = max(0, spent + estimate + int(output) - target) - max(0, spent - target) if target else 0
    return Admission(phase, estimate, int(output), remaining, reserve, borrowed)


def can_afford_request(c, input_data, phase="quality"):
    try:
        # Quality uses the entire next output allowance, never a heavily reduced
        # tail of the run. Leave first-class delivery capacity untouched.
        requested = output_tokens_for(phase)
        admitted = admit_request(c, {"request": input_data, "protocol_and_schema_reserve": "x" * 10000},
                                 phase=phase, requested_output=requested)
        return admitted.max_output_tokens >= (requested if phase == "quality" else 1024)
    except ModelRequestBudgetExceeded:
        return False
