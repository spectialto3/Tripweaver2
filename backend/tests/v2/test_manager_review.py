"""Manager approval cannot replace independent itinerary checks."""
import pytest

from app.application.manager_review import can_deliver_suggestion, enforce_review_constraints
from app.contracts.agent_io import ManagerReview
from app.contracts.trips import ValidationIssue, ValidationReport, Verdict


def report(rule, verdict="UNKNOWN", message="待确认"):
    return ValidationReport(
        verdict=verdict,
        issues=[ValidationIssue(rule=rule, verdict=verdict, message=message)],
    )


def test_manager_may_deliver_complete_suggestion_with_explicit_rule_unknowns():
    validation = report("opening_hours")
    validation.issues.append(ValidationIssue(rule="reservation", verdict="UNKNOWN", message="预约规则待确认"))
    approval = ManagerReview(action="DELIVER", summary="活动及交通合理，待核实事项随方案展示。")

    assert can_deliver_suggestion(validation)
    assert enforce_review_constraints(approval, validation) == approval
    assert validation.verdict == Verdict.UNKNOWN
    assert all(issue.verdict == Verdict.UNKNOWN for issue in validation.issues)


def test_manager_cannot_approve_known_schedule_conflict():
    approval = ManagerReview(action="DELIVER", summary="通过")
    checked = enforce_review_constraints(approval, report("schedule", "FAIL", "午餐与交通冲突"))

    assert checked.action == "REVISE_PLAN"
    assert checked.instructions == ["午餐与交通冲突"]


@pytest.mark.parametrize("rule, action", [
    ("route", "REVISE_PLAN"),
    ("poi", "RESEARCH"),
    ("budget", "REVISE_PLAN"),
    ("user-keep-constraint", "REVISE_PLAN"),
])
def test_manager_cannot_approve_missing_core_or_explicit_requirement_evidence(rule, action):
    validation = report(rule)
    approval = ManagerReview(action="DELIVER", summary="通过")

    assert not can_deliver_suggestion(validation)
    assert enforce_review_constraints(approval, validation).action == action


def test_manager_research_instruction_is_preserved_for_insufficient_candidates():
    review = ManagerReview(action="RESEARCH", summary="餐厅候选均离游览区过远", instructions=["补充游览区附近餐厅"])

    assert enforce_review_constraints(review, report("opening_hours")) == review


def test_only_explicitly_scoped_general_rule_gaps_can_accompany_suggestion():
    assert can_deliver_suggestion(report("research_gap", message="行程需要已核实的当日营业时间（字段 opening_hours · 地点 p1）"))
    assert not can_deliver_suggestion(report("research_gap", message="用户的必要要求尚未核实"))
    assert not can_deliver_suggestion(report("research_gap", message="预算待确认（字段 cost · 地点 p1）"))
    assert not can_deliver_suggestion(report("research_gap", message="用户必须确认开放时间（字段 opening_hours · 地点 p1）"))
