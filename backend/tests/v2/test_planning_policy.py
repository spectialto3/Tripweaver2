from datetime import timedelta
import json

import pytest
from pydantic import ValidationError

from app.application.requirements import normalize
from app.contracts.trips import BudgetLimit, CostItem, EvidenceGap, ResearchSelection, TripRequirements
from app.domain.coverage_policy import CoveragePolicy
from app.domain.evidence_requirements import FactCodec, opening_intervals
from app.domain.itinerary_quality import assess_quality
from app.domain.research import apply_selection, select_candidates
from app.domain.services import CostService, PlanDiffService, ValidationEngine


def validate(sample):
    req, plan, report, facts = sample
    return ValidationEngine().validate(plan, req, [report], facts)


def fee(sample, owner, category, *, entity=None, covers=(), nights=1, date=None):
    req, plan, report, facts = sample
    base = facts["f0"].model_copy(deep=True)
    base.id, base.entity_id, base.field = f"cost-{owner.id}", entity or owner.place_id, "cost"
    base.value = json.dumps({"category": category, "basis": "group", "lower": 2, "upper": 2,
                             **({"date": date} if date else {}), "covers": list(covers)})
    facts[base.id] = base
    owner.costs.append(CostItem(id="c-" + owner.id, category=category, lower=2, upper=2, quantity=1,
                               basis="group", evidence_ids=[base.id], covers=list(covers), nights=nights))


def test_no_hours_evidence_cannot_pass(sample):
    req, plan, report, facts = sample
    for key in list(facts):
        if facts[key].field == "opening_hours":
            del facts[key]
    result = validate(sample)
    assert result.verdict == "UNKNOWN"
    assert any(i.rule == "opening_hours" for i in result.issues)


def test_report_gap_cannot_be_deleted_by_planner(sample):
    sample[3].pop("baseline-reservation")
    sample[2].missing_facts = ["该景点可能关闭，预约尚未核实"]
    sample[1].missing_facts = []
    assert any(i.rule == "reservation" and i.verdict == "UNKNOWN" and i.activity_ids == ["a0"] for i in validate(sample).issues)


def test_typed_gap_resolution_must_match_entity(sample):
    req, plan, report, facts = sample
    facts.pop("baseline-reservation", None)
    report.gaps = [EvidenceGap(id="g", entity_id="p0", field="reservation", date=req.start_date,
                               message="预约待确认", resolved_by=["f0"])]
    assert validate(sample).verdict == "UNKNOWN"
    f = facts["f0"].model_copy(deep=True)
    f.id, f.field, f.value = "reserved", "reservation", json.dumps({"evidence_type": "rule", "required": False, "scope": "general"})
    facts[f.id] = f
    report.gaps[0].resolved_by = [f.id]
    assert validate(sample).verdict == "PASS"


def test_driving_rejected_for_transit_but_walking_allowed(sample):
    route = sample[1].days[0].routes[0]
    route.mode = "driving"
    sample[3]["r0"].entity_id = "p0:p1:driving"
    assert any(i.rule == "transportation" and i.verdict == "FAIL" for i in validate(sample).issues)
    route.mode = "walking"
    sample[3]["r0"].entity_id = "p0:p1:walking"
    assert validate(sample).verdict == "PASS"


def test_required_meal_cannot_be_omitted(sample):
    sample[1].days[0].activities = sample[1].days[0].activities[:1]
    sample[1].days[0].routes = []
    assert any(i.rule == "coverage" for i in validate(sample).issues)


def test_empty_not_needed_selection_cannot_bypass_requirements(sample):
    selection = ResearchSelection(candidates=[], rationale="不需要任何候选", coverage=[
        {"category": c, "status": "NOT_NEEDED", "reason": "不需要"} for c in ("activity", "meal", "hotel")])
    with pytest.raises(ValueError, match="NOT_NEEDED"):
        apply_selection(sample[0], select_candidates(sample[0], {}, {}), selection)


def test_each_transfer_needs_explicit_cost_coverage(sample):
    req, plan, report, facts = sample
    req.budget = BudgetLimit(amount=100, includes=["transport"])
    plan.requirements = req
    first = plan.days[0].routes[0]
    fee(sample, first, "transport", entity="p0:p1:transit")
    assert validate(sample).verdict == "UNKNOWN"
    fee(sample, plan.days[0].routes[1], "transport", entity="p1:p2:transit")
    assert validate(sample).verdict == "PASS"


def test_no_hotel_cost_required_for_no_overnight(sample):
    req, plan, report, facts = sample
    req.overnight = False
    req.budget = BudgetLimit(amount=100)
    plan.requirements = req
    plan.days[0].activities = plan.days[0].activities[:2]
    plan.days[0].routes = plan.days[0].routes[:1]
    for a in plan.days[0].activities:
        fee(sample, a, a.kind)
    fee(sample, plan.days[0].routes[0], "transport", entity="p0:p1:transit")
    assert validate(sample).verdict == "PASS"


def test_fee_nights_are_counted_and_must_match_stay(sample):
    req, plan, report, facts = sample
    req.overnight = True
    req.budget = BudgetLimit(amount=100, includes=["hotel"])
    plan.requirements = req
    hotel = plan.days[0].activities[2]
    hotel.stay_nights = 2
    fee(sample, hotel, "hotel", nights=1, date=str(req.start_date))
    assert any(i.rule == "budget" and i.verdict == "FAIL" for i in validate(sample).issues)
    hotel.costs[0].nights = 2
    assert CostService.summarize(plan)["upper"] == 4
    assert validate(sample).verdict == "UNKNOWN"
    price = json.loads(facts[f"cost-{hotel.id}"].value)
    price["nights"] = 2
    facts[f"cost-{hotel.id}"].value = json.dumps(price)
    assert validate(sample).verdict == "PASS"


def test_route_evidence_date_scope_and_typed_gap_date(sample):
    req, plan, report, facts = sample
    facts["r0"].applies_on = [req.start_date + timedelta(days=1)]
    assert validate(sample).verdict == "UNKNOWN"
    facts["r0"].applies_on = []
    report.gaps = [EvidenceGap(id="hours", field="opening_hours", entity_id="p0",
                               date=req.start_date + timedelta(days=1), message="次日营业时间未查")]
    # A gap about a date outside this one-day plan is irrelevant.
    assert validate(sample).verdict == "PASS"
    report.gaps[0].date = req.start_date
    facts["baseline-hours-0"].value = json.dumps({"date": str(req.start_date + timedelta(days=1)), "open": "08:00", "close": "18:00"})
    assert any(i.rule == "opening_hours" and i.verdict == "UNKNOWN" and i.activity_ids == ["a0"] for i in validate(sample).issues)


def test_scoped_bundle_prevents_duplicate_charge(sample):
    req, plan, report, facts = sample
    req.budget = BudgetLimit(amount=100, includes=["transport"])
    plan.requirements = req
    routes = plan.days[0].routes
    fee(sample, routes[0], "transport", entity="p0:p1:transit", covers=[r.id for r in routes])
    assert validate(sample).verdict == "PASS"
    fee(sample, routes[1], "transport", entity="p1:p2:transit")
    assert any(i.rule == "budget" and i.verdict == "FAIL" for i in validate(sample).issues)


def test_date_specific_hours_override_weekly_rules(sample):
    req, plan, report, facts = sample
    facts["baseline-hours-0"].value = json.dumps({"weekdays": list(range(7)), "open": "00:00", "close": "23:59"})
    closed = facts["baseline-hours-0"].model_copy(deep=True)
    closed.id = "closed"
    closed.value = json.dumps({"date": str(req.start_date), "closed": True})
    facts[closed.id] = closed
    assert validate(sample).verdict == "FAIL"


def test_weekly_always_open_does_not_expand_to_other_weekdays(sample):
    req, plan, report, facts = sample
    fact = facts["baseline-hours-0"]
    fact.value = json.dumps({"weekdays": [req.start_date.weekday()], "always_open": True})
    assert opening_intervals([fact], req.start_date)
    assert not opening_intervals([fact], req.start_date + timedelta(days=1))


def test_codec_prefers_structured_payload_and_rejects_invalid_values(sample):
    route = sample[3]["r0"]
    route.payload = {"duration_minutes": 10, "distance_meters": 20}
    route.value = "legacy invalid JSON"
    assert FactCodec.decode(route)["duration_minutes"] == 10
    route.payload["distance_meters"] = -1
    with pytest.raises(ValueError):
        FactCodec.decode(route)


def test_route_only_diff_and_requirement_diff(sample):
    req, plan, report, facts = sample
    before = plan.model_dump(mode="json")
    plan.days[0].routes[0].duration_minutes += 10
    plan.requirements.pace = "relaxed"
    diff = PlanDiffService.compare(before, plan.model_dump(mode="json"))
    assert diff["routes"]["changed"]
    assert diff["requirements"]["pace"] == {"before": "balanced", "after": "relaxed"}
    assert not diff["changed"]


def test_quality_warning_does_not_change_validation(sample):
    req, plan, report, facts = sample
    plan.days[0].routes[0].duration_minutes = 180
    quality = assess_quality(plan, [report], facts)
    assert any(i["rule"] == "long_transfer" for i in quality["issues"])
    assert quality["score"] < 100
    assert validate(sample).verdict == "FAIL"


def test_normalized_explicit_scope_and_budget_roundtrip():
    req = TripRequirements(destination="杭州", start_date="2026-12-01", days=1, travelers=1,
                           budget=BudgetLimit(amount=100, includes=["transport"]))
    result = normalize(req, "无需住宿，只需要午餐，轻松一点")
    assert result.overnight is False and result.meals == ["lunch"] and result.pace == "relaxed"
    assert result.budget.includes == ["transport"]
    assert "hotel" not in CoveragePolicy.from_requirements(result).budget_categories
    with pytest.raises(ValidationError):
        BudgetLimit(amount=100, includes=[])
    with pytest.raises(ValidationError, match="规划内容"):
        TripRequirements(days=1, activity_required=False, meals=[], overnight=False)


def test_evidence_retention_instruction_is_not_a_new_required_place(sample):
    from app.application.requirements import normalize
    req = sample[0]
    assert normalize(req, "必须保留官方来源和实际未确认事项").hard_constraints == req.hard_constraints
    result = normalize(req, "必须保留证据博物馆")
    assert any(c.kind == "keep" and c.value == "证据博物馆" for c in result.hard_constraints)
