"""Bounded Research output repair; no searching, scheduling or invented choices."""
from agents.exceptions import ModelBehaviorError
from pydantic import ValidationError

from ...application.model_budget import IncompleteModelOutput, phase_remaining, remaining_tokens
from ...domain.research import ResearchSelectionError


OUTPUT_ERRORS = (ModelBehaviorError, ValidationError, ResearchSelectionError, IncompleteModelOutput)
MAX_CORRECTIONS = 2


def can_correct(context):
    counters = context.repository.run(context.task_run_id)["counters"]
    return (counters.get("research_output_corrections", 0) < MAX_CORRECTIONS
            and phase_remaining(context, "research_correction") > 1024
            and remaining_tokens(context) > 1024)


def record_failure(context, error):
    """Feedback contains field/type diagnostics, never raw model text or secrets."""
    state = context.repository.workflow_state(context.task_run_id)
    if isinstance(error, ResearchSelectionError):
        issues = [{"path": "candidate_selection", "type": "selection_invalid", "message": str(error)}]
    elif isinstance(error, IncompleteModelOutput):
        issues = [{"type": "model_output_incomplete"}]
    elif isinstance(error, ValidationError):
        issues = [{"type": item["type"]} for item in error.errors(include_input=False, include_url=False)[:8]]
    else:
        issues = state.get("last_model_output_issues") or [{"type": "model_output_invalid"}]
    failure = {"code": "RESEARCH_OUTPUT_INVALID", "issues": issues,
               "message": "Research 的候选报告尚未通过格式或选点检查；已有查询资料保留，不要重新搜索同一批地点。"}
    context.repository.update_workflow(context.task_run_id, context.lease, research_output_failure=failure,
                                      research_recovery={**failure, "status": "NEEDS_CORRECTION"})
    context.repository.telemetry(context.task_run_id, context.lease, "research_output_recovery", failure)
    return failure


def correction_feedback(failure):
    return {**failure, "instruction": (
        "仅修正输出，复用当前候选与原始任务。返回一个完整 JSON 对象，不加 Markdown、解释或多个拼接对象。"
        "顶层字段为 goal、summary、candidate_selection、missing_facts、gaps。"
        "candidate_selection 含 candidates、coverage、rationale，候选必须引用 available_index 或 selected_places 中真实 ID。"
        "每个候选写 place_id、reason、usage；coverage 分别评估 activity、meal、hotel。"
        "未知事项如实保留，不编造地点或为了通过校验删除用户要求。")}
