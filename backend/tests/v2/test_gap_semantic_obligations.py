from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from app.application.requirements import planning_time_questions
from app.contracts.trips import EvidenceGap, HardConstraint, utcnow
from app.domain.gaps import canonical_gaps, required_route_edges, resolve_plan_gaps
from app.domain.itinerary_quality import assess_quality
from app.domain.services import ValidationEngine


def test_typed_fields_take_precedence_over_compatibility_prose(sample):
    req, _, report, _ = sample
    message = "西湖相关门票费用尚未核实，开放时间另见官方页面"
    gaps = canonical_gaps(requirements=req, places=report.places, dates=[req.start_date], missing_facts=[message],
                          gaps=[EvidenceGap(id="model", field="cost", entity_id="p0", date=req.start_date, message=message)])
    assert [gap.field for gap in gaps] == ["cost"]
    assert gaps[0].origins == [message]
    legacy = canonical_gaps(requirements=req, places=report.places, dates=[req.start_date], missing_facts=["西湖相关门票待查"])
    assert [gap.field for gap in legacy] == ["cost"]


def test_semantic_ids_ignore_model_ids_wording_and_hints_and_keep_origins(sample):
    req, _, report, _ = sample
    first = EvidenceGap(id="model-a", field="reservation", entity_id="p0", date=req.start_date,
                        message="预约待核实", resolved_by=["pretend-proof"])
    second = first.model_copy(update={"id": "model-b", "message": "官方预约规则尚不明确"})
    merged = canonical_gaps(requirements=req, places=report.places, gaps=[first, second])
    reversed_gaps = canonical_gaps(requirements=req, places=report.places, gaps=[second, first])
    assert len(merged) == 1
    assert merged[0].id == reversed_gaps[0].id
    assert set(merged[0].origins) == {first.message, second.message}
    assert merged[0].resolved_by == []
    assert first.resolved_by == ["pretend-proof"]


def test_missing_route_rows_create_unresolved_obligations_even_with_uncited_facts(sample):
    _, plan, report, facts = sample
    plan.days[0].routes = []
    resolution = resolve_plan_gaps(plan, [report], facts)
    route_gaps = [gap for gap in resolution.unresolved if gap.field == "route"]
    assert len(route_gaps) == 2
    assert all(gap.critical and gap.route_edge and not gap.resolved_by for gap in route_gaps)
    assert not any(gap.field == "route" for gap in resolution.irrelevant)
    quality = assess_quality(plan, [report], facts)
    day = quality["metrics"]["days"][0]
    assert day["required_routes"] == 2 and day["verified_routes"] == 0 and day["route_coverage"] == 0
    assert day["travel_minutes"] is None and day["travel_ratio"] is None and day["distance_meters"] is None
    assert quality["score"] is None


@pytest.mark.parametrize("persisted_unknown", [False, True])
def test_generic_transit_note_uses_actual_route_evidence(sample, persisted_unknown):
    req, plan, report, facts = sample
    note = "各候选地点之间的公共交通衔接方式与所需时长。"
    report.missing_facts = [note]
    if persisted_unknown:
        report.gaps = [EvidenceGap(id="saved-gap", field="unknown", date=req.start_date,
                                   message=note, origins=[note])]

    checked = ValidationEngine().validate(plan, req, [report], facts)
    assert checked.verdict == "PASS"
    routes = [gap for gap in resolve_plan_gaps(plan, [report], facts).resolved if gap.field == "route"]
    assert len(routes) == 2 and all(note in gap.origins for gap in routes)

    plan.days[0].routes.pop()
    checked = ValidationEngine().validate(plan, req, [report], facts)
    assert any(issue.rule == "route" and issue.verdict == "UNKNOWN" for issue in checked.issues)
    assert not any("字段 unknown" in issue.message for issue in checked.issues)


def test_generic_transit_note_does_not_discard_explicit_saved_requirement(sample):
    req, plan, report, facts = sample
    note = "各候选地点之间的公共交通衔接方式与所需时长。"
    report.gaps = [EvidenceGap(id="saved-gap", field="unknown", date=req.start_date,
                               message=note, origins=[note, "必须确认携带自行车的乘车规则"])]
    checked = ValidationEngine().validate(plan, req, [report], facts)
    assert any("字段 unknown" in issue.message for issue in checked.issues)


def test_partial_route_evidence_is_a_lower_bound_not_complete_zero(sample):
    _, plan, report, facts = sample
    facts.pop("r1")
    day = assess_quality(plan, [report], facts)["metrics"]["days"][0]
    assert day["verified_routes"] == 1 and day["route_coverage"] == .5
    assert day["known_travel_minutes"] == 45
    assert day["travel_minutes"] is None


def test_cross_day_route_and_repeated_place_pair_have_distinct_actual_edges(sample):
    req, plan, report, facts = sample
    first = plan.days[0]
    left, right = first.activities[:2]
    first.activities = [left, right, left.model_copy(update={"id": "a3"}), right.model_copy(update={"id": "a4"})]
    first.routes = []
    repeated = [gap for gap in resolve_plan_gaps(plan, [report], facts).unresolved
                if gap.field == "route" and gap.entity_id == "p0:p1:transit"]
    assert len(repeated) == 2 and len({gap.id for gap in repeated}) == 2
    next_day = first.model_copy(deep=True)
    next_day.date += timedelta(days=1)
    next_day.activities = [left.model_copy(update={"id": "next", "start": left.start + timedelta(days=1), "end": left.end + timedelta(days=1)})]
    plan.days.append(next_day)
    cross = [edge for edge in required_route_edges(plan) if edge["right"].id == "next"]
    assert len(cross) == 1 and cross[0]["date"] == req.start_date
    assert cross[0]["left"].id == "a4"


def test_booking_window_and_channel_are_not_model_created_hard_requirements(sample):
    req, plan, report, facts = sample
    report.gaps = [EvidenceGap(id=field, field=field, entity_id="p0", date=req.start_date,
                               message="必须补齐", critical=True) for field in ("reservation_channel", "reservation_window")]
    facts.pop("baseline-reservation")
    result = resolve_plan_gaps(plan, [report], facts)
    assert all(not gap.critical for gap in result.unresolved if gap.field in {"reservation_channel", "reservation_window"})
    req.hard_constraints = [HardConstraint(id="explicit-window", kind="other", value="必须查清预约窗口")]
    result = resolve_plan_gaps(plan, [report], facts)
    assert next(gap for gap in result.unresolved if gap.field == "reservation_window").critical


def test_same_day_start_needs_confirmation_without_mutating_requirement(sample):
    req, plan, report, facts = sample
    before = req.model_dump()
    submitted = datetime.fromisoformat("2026-11-01T10:38:00+08:00")
    questions = planning_time_questions(req, submitted)
    assert questions and "09:00" in questions[0] and "10:38" in questions[0]
    assert req.model_dump() == before
    assert not planning_time_questions(req, submitted - timedelta(days=1))
    assert not planning_time_questions(req, datetime.fromisoformat("2026-11-01T09:00:00+08:00"))
    assert ValidationEngine().validate(plan, req, [report], facts).verdict == "PASS"
    checked = ValidationEngine().validate(plan, req, [report], facts, planning_reference_at=submitted)
    assert any(issue.rule == "planning_time" and issue.verdict == "FAIL" and issue.activity_ids == ["a0"] for issue in checked.issues)


def test_live_legacy_compound_sentence_does_not_require_restaurant_admission_booking(sample):
    req, plan, report, facts = sample
    report.places[0].name = "杭州西湖风景名胜区"
    report.places[1].name = "中国杭帮菜博物馆(虎玉路店)"
    report.places[2].name, report.places[2].category = "灵隐寺", "activity"
    plan.days[0].activities[2].kind = "activity"
    sentence = "西湖风景名胜区、灵隐寺及中国杭帮菜博物馆(虎玉路店)的开放/营业时间、票务或预约限制需在事实核验阶段确认。"
    report.missing_facts = [sentence]
    before = {key: value.model_dump() for key, value in facts.items()}
    result = resolve_plan_gaps(plan, [report], facts)
    restaurant = next(gap for gap in result.unresolved if gap.entity_id == "p1" and gap.field == "reservation")
    assert restaurant.critical is False and not restaurant.resolved_by
    assert sentence in restaurant.origins
    assert all(gap.critical for gap in result.all_gaps if gap.field == "reservation" and gap.entity_id in {"p0", "p2"})
    assert any(gap.critical and gap.entity_id == "p2" and gap.field == "reservation" for gap in result.unresolved)
    assert {key: value.model_dump() for key, value in facts.items()} == before
    assert not any(fact.field == "reservation" and fact.entity_id == "p1" for fact in facts.values())


def test_ordinary_meal_and_hotel_typed_reservation_gaps_are_reference_unknowns(sample):
    req, plan, report, facts = sample
    report.gaps = [EvidenceGap(id=entity, entity_id=entity, field="reservation", date=req.start_date,
                               critical=True, message="预约未核实") for entity in ("p1", "p2")]
    result = resolve_plan_gaps(plan, [report], facts)
    assert {gap.entity_id for gap in result.unresolved if gap.field == "reservation" and not gap.critical} == {"p1", "p2"}
    assert not any(gap.entity_id in {"p1", "p2"} and gap.field == "reservation" for gap in result.resolved)
    canonical = canonical_gaps(gaps=report.gaps, requirements=req, places=report.places)
    assert all(not gap.critical for gap in canonical)


def test_explicit_user_booking_requirement_keeps_non_visit_booking_critical(sample):
    req, plan, report, facts = sample
    req.hard_constraints = [HardConstraint(id="booking", kind="other", value="必须提前预约餐厅和预订酒店")]
    result = resolve_plan_gaps(plan, [report], facts)
    assert {gap.entity_id for gap in result.unresolved if gap.field == "reservation" and gap.critical} >= {"p1", "p2"}
    req.hard_constraints = [HardConstraint(id="booking", kind="other", value="不要求预约餐厅和预订酒店")]
    result = resolve_plan_gaps(plan, [report], facts)
    assert not any(gap.entity_id in {"p1", "p2"} and gap.field == "reservation" and gap.critical for gap in result.unresolved)


def test_genuine_required_rule_keeps_restaurant_rule_and_channel_critical(sample):
    req, plan, report, facts = sample
    source = facts["f1"].model_copy(deep=True)
    source.id, source.field = "restaurant-rule", "reservation"
    source.payload = {"evidence_type": "rule", "required": True, "scope": "general", "channels": []}
    facts[source.id] = source
    result = resolve_plan_gaps(plan, [report], facts)
    rule = next(gap for gap in result.resolved if gap.field == "reservation" and gap.entity_id == "p1")
    assert rule.critical is True and rule.resolved_by == [source.id]
    assert any(gap.field == "reservation_channel" and gap.entity_id == "p1" and gap.critical for gap in result.unresolved)
    source.expires_at = utcnow() - timedelta(seconds=1)
    result = resolve_plan_gaps(plan, [report], facts)
    assert not any(gap.entity_id == "p1" and gap.field in {"reservation", "reservation_channel"} and gap.critical for gap in result.all_gaps)


def test_validator_merges_equivalent_unknowns_after_all_checks_and_keeps_failures(sample):
    req, plan, report, facts = sample
    for key in ("baseline-hours-0", "baseline-hours-1", "baseline-reservation"):
        facts.pop(key)
    report.missing_facts = ["营业时间和预约规则尚未核实"]
    plan.days[0].routes[0].duration_minutes = 180
    result = ValidationEngine().validate(plan, req, [report], facts)
    unknowns = [issue for issue in result.issues if issue.verdict == "UNKNOWN"]
    assert {(issue.rule, tuple(issue.activity_ids)) for issue in unknowns} == {
        ("opening_hours", ("a0",)), ("opening_hours", ("a1",)), ("reservation", ("a0",))}
    assert len(unknowns) == 3
    assert result.verdict == "FAIL"
    assert any(issue.rule == "schedule" and issue.verdict == "FAIL" for issue in result.issues)
    assert report.missing_facts == ["营业时间和预约规则尚未核实"]


def test_supplement_feedback_sends_one_gap_with_precise_rule_notes(sample):
    from app.application.planning_workflow import supplement_questions
    req, plan, _, _ = sample
    gap = EvidenceGap(id="hours", field="opening_hours", entity_id="p0", date=req.start_date,
                      message="营业时间待核实").model_dump(mode="json")
    state = {"plan_id": "draft", "gap_resolution": {"unresolved": [gap]}}
    context = SimpleNamespace(trip_id="trip", repository=SimpleNamespace(artifact=lambda *args: {"payload": plan.model_dump(mode="json")}))
    issues = [{"rule": "opening_hours", "activity_ids": ["a0"], "message": "同一日期的营业时段证据存在冲突"},
              {"rule": "poi", "activity_ids": ["a1"], "message": "缺少可信地点证据"}]
    questions = supplement_questions(context, state, issues)
    assert len(questions) == 2
    canonical = json.loads(questions[0])
    assert canonical["field"] == "opening_hours" and canonical["entity_id"] == "p0"
    assert canonical["validation_notes"] == [issues[0]["message"]]
    assert questions[1] == issues[1]["message"]
    assert "validation_notes" not in gap
