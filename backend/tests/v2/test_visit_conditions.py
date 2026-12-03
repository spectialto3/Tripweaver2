"""Entry rules travel through agent contexts and saved result projections."""
import json
from datetime import timedelta

import pytest

from app.application.visit_conditions import conditions_for, annotate_saved_plan, verification_pending
from app.application.execution import TripExecutionController
from app.application.plan_assembler import assemble_plan, PlanAssemblyError
from app.contracts.agent_io import PlanningDecision
from app.contracts.trips import CandidateChoice, CandidateCoverage, ResearchSelection, ResearchReport
from app.domain.services import ValidationEngine
from app.application.manager_review import can_deliver_suggestion
from app.persistence.models import Artifact
from tests.v2.test_planning_final_delivery import task_and_intent


def choose(report, kind):
    report = report.model_copy(deep=True)
    report.candidate_selection = ResearchSelection(
        candidates=[CandidateChoice(place_id=p.id, reason="地点准入分类", entry_kind=kind if p.id == "p0" else "unknown") for p in report.places],
        coverage=[CandidateCoverage(category=role, status="SUFFICIENT", reason="本场景覆盖") for role in ("activity", "meal", "hotel")],
        rationale="按实际地点判断")
    return report


def proof(sample, field, value, key=None):
    return sample[3]["f0"].model_copy(update={"id": key or field, "field": field, "value": json.dumps(value)})


def project(sample, extra=(), kind="controlled_entry", user="owner"):
    req, _, report, facts = sample
    report = choose(report, kind)
    choices = {c.place_id: c.model_dump() for c in report.candidate_selection.candidates}
    return conditions_for([report.places[0].model_dump()], choices,
                          {**facts, **{f.id: f for f in extra}}, req.start_date, user)[0]


def required_rule(sample):
    return proof(sample, "reservation", {"required": True, "channels": ["官方小程序"],
                 "booking_window": "提前7天开始放票", "scope": "general"}, "baseline-reservation")


def test_ticket_and_known_rule_are_distinct_from_a_users_booking(sample):
    price = proof(sample, "cost", {"category": "activity", "basis": "person", "lower": 35.0, "upper": 35.0})
    row = project(sample, [price, required_rule(sample)])
    items = {item["field"]: item for item in row["items"]}
    assert items["cost"]["status"] == "KNOWN" and "35" in items["cost"]["message"]
    assert items["reservation"]["status"] == "KNOWN" and "提前7天" in items["reservation"]["message"]
    assert "必须提前7天" not in items["reservation"]["message"]
    assert items["booking_confirmed"]["status"] == "ACTION_REQUIRED"
    assert "reservation" not in row["verification_fields"]
    assert all(item["source_urls"] for item in row["items"] if item["status"] == "KNOWN")


@pytest.mark.parametrize("owner,on,confirmed,expected", [
    ("owner", "2026-11-01", True, "KNOWN"),
    ("other", "2026-11-01", True, "ACTION_REQUIRED"),
    ("owner", "2026-11-02", True, "ACTION_REQUIRED"),
    ("owner", "2026-11-01", False, "ACTION_REQUIRED"),
])
def test_booking_is_scoped_to_user_date_and_confirmation(sample, owner, on, confirmed, expected):
    booking = proof(sample, "booking_confirmed", {"visit_date": on, "user_id": owner,
                    "confirmed": confirmed, "confirmation_reference": "local-confirmation"})
    row = project(sample, [required_rule(sample), booking])
    assert next(item for item in row["items"] if item["field"] == "booking_confirmed")["status"] == expected


def test_free_admission_does_not_imply_no_reservation(sample):
    zero = proof(sample, "cost", {"category": "activity", "basis": "person", "lower": 0.0, "upper": 0.0})
    sample[3].pop("baseline-reservation")
    row = project(sample, [zero])
    assert "reservation" in row["verification_fields"]
    assert next(item for item in row["items"] if item["field"] == "cost")["message"] == "普通入场免费"


def test_known_rules_without_personal_booking_remain_a_conditional_suggestion(sample):
    req, plan, report, facts = sample
    rule = required_rule(sample)
    facts[rule.id] = rule
    result = ValidationEngine().validate(plan, req, [choose(report, "controlled_entry")], facts, user_id="owner")
    assert result.verdict == "UNKNOWN" and can_deliver_suggestion(result)
    assert any(issue.rule == "reservation_action" for issue in result.issues)
    booking = proof(sample, "booking_confirmed", {"visit_date": str(req.start_date), "user_id": "owner",
                    "confirmed": True, "confirmation_reference": "local-confirmation"})
    facts[booking.id] = booking
    confirmed = ValidationEngine().validate(plan, req, [report], facts, user_id="owner")
    assert not any(issue.rule == "reservation_action" for issue in confirmed.issues)


def test_planning_receives_the_same_structured_conditions_as_manager(execution):
    from app.agents.v2.runtime import SDKRuntime
    from tests.v2.test_sdk_integration import ScriptedModel
    c, plan = execution
    runtime = SDKRuntime(c, None, ScriptedModel(c, plan))
    task, intent = task_and_intent(c, plan)
    c.repository.update_workflow(c.task_run_id, c.lease, report_ids=plan.report_ids)
    data = json.loads(runtime._planning_input({"params": task.model_dump(mode="json"), "intent": intent}))
    state = TripExecutionController(c, runtime).manager_state()
    assert data["visit_conditions"] == state["visit_conditions"]
    assert data["visit_conditions"][0]["items"]


def test_open_area_avoids_boilerplate_without_inventing_verified_facts(sample):
    req, plan, report, facts = sample
    facts.pop("baseline-reservation")
    facts.pop("baseline-hours-0")
    row = project(sample, kind="open_area")
    assert row["items"] == [] and row["verification_fields"] == []
    validation = ValidationEngine().validate(plan, req, [choose(report, "open_area")], facts)
    assert not any(item.rule in ("opening_hours", "reservation") for item in validation.issues)
    # Classification never hides known closing rules.
    closed = proof(sample, "opening_hours", {"date": str(req.start_date), "open": "00:00", "close": "23:59", "closed": True})
    facts[closed.id] = closed
    validation = ValidationEngine().validate(plan, req, [choose(report, "open_area")], facts)
    assert any(item.rule == "opening_hours" and item.verdict == "FAIL" for item in validation.issues)


def test_expired_or_wrong_date_rules_remain_unknown(sample):
    req = sample[0]
    sample[3].pop("baseline-reservation")
    sample[3].pop("baseline-hours-0")
    expired = required_rule(sample).model_copy(update={"expires_at": sample[3]["f0"].observed_at})
    wrong_date = proof(sample, "opening_hours", {"date": str(req.start_date + timedelta(days=1)), "open": "09:00", "close": "17:00"})
    row = project(sample, [expired, wrong_date])
    assert {"opening_hours", "reservation"} <= set(row["verification_fields"])


def test_manager_allows_ordinary_targeted_verification_without_explicit_user_request(execution):
    c, plan = execution
    with c.repository.transaction() as session:
        artifact = session.get(Artifact, plan.report_ids[0])
        payload = dict(artifact.payload)
        payload["candidate_selection"] = choose(ResearchReport.model_validate(payload), "controlled_entry").candidate_selection.model_dump(mode="json")
        artifact.payload = payload
    c.repository.update_workflow(c.task_run_id, c.lease, report_ids=plan.report_ids)
    state = TripExecutionController(c, None).manager_state()
    assert state["needs_web_verification"]
    assert {"place_id": "p0", "field": "cost"} in state["visit_verification_targets"]
    c.repository.update_workflow(c.task_run_id, c.lease, visit_condition_attempts=state["visit_verification_targets"])
    assert verification_pending(c, state["visit_conditions"]) == []


def test_alternative_must_be_another_real_activity_and_survives_saved_projection(execution):
    c, plan = execution
    task, intent = task_and_intent(c, plan)
    plan.days[0].activities[0].alternative_place_id = "invented"
    plan.days[0].activities[0].alternative_reason = "未预约成功时"
    adjustments = []
    decision = PlanningDecision(title=plan.title, days=plan.days)
    initial = assemble_plan(c, decision, task, intent, adjustments=adjustments)
    assert len(initial.days[0].activities) == len(plan.days[0].activities)
    assert initial.days[0].activities[0].alternative_place_id is None
    assert initial.days[0].activities[0].alternative_reason is None
    assert adjustments[0]["place_id"] == plan.days[0].activities[0].place_id
    required = task.model_copy(update={"goal": "必须提供游览备选"})
    with pytest.raises(PlanAssemblyError, match="游览备选"):
        assemble_plan(c, decision, required, intent)
    with c.repository.transaction() as session:
        artifact = session.get(Artifact, plan.report_ids[0])
        payload = dict(artifact.payload)
        payload["places"] = [*payload["places"], {**payload["places"][0], "id": "backup", "name": "同区域备选公园"}]
        artifact.payload = payload
    plan.days[0].activities[0].alternative_place_id = "backup"
    saved = assemble_plan(c, PlanningDecision(title=plan.title, days=plan.days), task, intent)
    payload = annotate_saved_plan(c.repository, c.trip_id, saved.model_dump(mode="json"))
    assert payload["days"][0]["activities"][0]["alternative_name"] == "同区域备选公园"
    assert payload["visit_conditions"][0]["place_id"] == "p0"
