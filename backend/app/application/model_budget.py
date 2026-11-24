"""Pre-request resource admission. Estimates are conservative, not provider billing."""
from dataclasses import dataclass
import json
import math

from ..config import get_settings
from ..persistence.repository import BudgetExceeded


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
    return override if phase in ("planning", "planning_final") and override in ("repair", "quality") else phase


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
    return max(0, get_settings().model_token_budget - counters.get("model_input_tokens", 0) - counters.get("model_output_tokens", 0))


def assert_paid_work(c):
    c.check()
    if remaining_tokens(c) <= 0:
        raise ModelRequestBudgetExceeded("paid_tool")


def phase_remaining(c, phase):
    # Manager chooses tools and reviews their results within the run budget.
    if phase == "manager":
        return remaining_tokens(c)
    settings = get_settings()
    name = "planning" if phase == "planning_final" else phase
    limit = getattr(settings, "model_" + name + "_budget", settings.model_repair_budget)
    usage = c.repository.workflow_state(c.task_run_id).get("model_usage_by_phase", {})
    spent = usage.get(name, {}).get("total_tokens", 0)
    if name == "planning":
        spent += usage.get("planning_final", {}).get("total_tokens", 0)
    return max(0, limit - spent)


@dataclass(frozen=True)
class Admission:
    phase: str
    estimated_input: int
    max_output_tokens: int
    remaining_tokens: int
    reserved_tokens: int


def admit_request(c, input_data, *, phase, requested_output=None):
    settings = get_settings()
    c.check()
    estimate, remaining = token_estimate(input_data), remaining_tokens(c)
    output = requested_output or (settings.model_assessment_output_tokens if phase in ("assessment", "manager") else
                                  settings.model_planning_output_tokens if phase in ("planning", "planning_final", "repair", "quality") else
                                  settings.model_tool_output_tokens)
    reserve = 0 if phase in ("planning_final", "manager") else min(settings.model_final_reserve, int(settings.model_token_budget * .1))
    capacity = remaining - estimate - reserve
    if phase not in ("planning_final", "quality"):
        capacity = min(capacity, phase_remaining(c, phase) - estimate)
    if phase == "verification" and getattr(c, "verification_collecting", False):
        capacity = min(capacity, phase_remaining(c, phase) - estimate - settings.model_verification_reserve)
    output = min(output, capacity)
    minimum = 1024 if phase in ("planning", "planning_final", "assessment", "research_correction", "repair", "quality") else 512
    if output < minimum:
        raise ModelRequestBudgetExceeded(phase, estimated_input=estimate, remaining=remaining)
    return Admission(phase, estimate, int(output), remaining, reserve)


def can_afford_request(c, input_data, phase="quality"):
    try:
        # Quality uses the entire next output allowance, never a heavily reduced
        # tail of the run. Leave first-class delivery capacity untouched.
        requested = get_settings().model_planning_output_tokens
        admitted = admit_request(c, {"request": input_data, "protocol_and_schema_reserve": "x" * 10000},
                                 phase=phase, requested_output=requested)
        return admitted.max_output_tokens >= (requested if phase == "quality" else 1024)
    except ModelRequestBudgetExceeded:
        return False
