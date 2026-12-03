"""Delivery safeguards around the Manager's review of a saved draft.

The Manager decides whether the itinerary makes sense and who should revise it.
The independent validator remains authoritative for known conflicts and missing
route, place or user-constraint evidence. A complete suggestion may retain
explicitly reported uncertainty about opening and admission rules.
"""
import re

from ..contracts.agent_io import ManagerReview
from ..contracts.trips import ValidationIssue, ValidationReport, Verdict


SUGGESTION_EVIDENCE_RULES = frozenset({
    "opening_hours", "reservation", "reservation_channel", "reservation_action",
})

SUGGESTION_GAP_MESSAGES = frozenset({
    "行程需要已核实的当日营业时间",
    "游览活动需要已核实的当日预约规则",
    "需预约的地点需要已核实的预约渠道",
})

RESEARCH_RULES = frozenset({"poi", "evidence"})


def _is_suggestion_unknown(issue: ValidationIssue) -> bool:
    if issue.verdict != Verdict.UNKNOWN:
        return False
    if issue.rule in SUGGESTION_EVIDENCE_RULES:
        return True
    if issue.rule == "research_gap":
        # Only the program's general obligations qualify. A user-specific or
        # model-written gap must not become optional merely by naming a field.
        message = issue.message.split("（字段 ", 1)[0]
        field = re.search(r"字段\s+([a-z_]+)\b", issue.message)
        return bool(message in SUGGESTION_GAP_MESSAGES and field
                    and field.group(1) in SUGGESTION_EVIDENCE_RULES)
    return False


def can_deliver_suggestion(validation: ValidationReport) -> bool:
    """Allow a saved suggestion without relabelling any fact or verdict."""
    if validation.verdict == Verdict.FAIL:
        return False
    unresolved = [issue for issue in validation.issues if issue.verdict != Verdict.PASS]
    if validation.verdict == Verdict.UNKNOWN and not unresolved:
        return False
    return all(_is_suggestion_unknown(issue) for issue in unresolved)


def enforce_review_constraints(
    review: ManagerReview,
    validation: ValidationReport,
) -> ManagerReview:
    """Reject approval that contradicts the independent validation result.

    Quality judgments stay with the Manager, which receives the quality report.
    Revision counts belong to the visible execution loop, not to this policy.
    """
    if review.action != "DELIVER" or can_deliver_suggestion(validation):
        return review

    blockers = [issue for issue in validation.issues
                if issue.verdict != Verdict.PASS and not _is_suggestion_unknown(issue)]
    failures = [issue for issue in blockers if issue.verdict == Verdict.FAIL]
    if failures or validation.verdict == Verdict.FAIL:
        action = "REVISE_PLAN"
        summary = "独立校验发现明确冲突，交回 Planning 修订。"
        problems = failures or blockers
    elif any(issue.rule in RESEARCH_RULES for issue in blockers):
        action = "RESEARCH"
        summary = "采用地点的身份或证据尚未确认，交回 Research 补充。"
        problems = blockers
    else:
        action = "REVISE_PLAN"
        summary = "路线或用户要求尚未通过检查，交回 Planning 处理。"
        problems = blockers

    instructions = list(dict.fromkeys(issue.message for issue in problems))[:8]
    if not instructions:
        instructions = ["校验结果尚不完整，请先确认并处理未通过的规则。"]
    return ManagerReview(action=action, summary=summary, instructions=instructions)
