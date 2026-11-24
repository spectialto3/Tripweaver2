import json
from datetime import timedelta

import pytest

from app.contracts.trips import BudgetLimit, HardConstraint, Verdict
from app.domain.services import ValidationEngine


# Fixed adversarial cases; each changes a distinct boundary of a valid itinerary.
CASES = [
    ("valid", "PASS"), ("no_days", "FAIL"), ("wrong_date", "FAIL"), ("no_activities", "FAIL"),
    ("duplicate_activity", "FAIL"), ("no_route", "UNKNOWN"), ("duplicate_route", "FAIL"),
    ("short_route_time", "FAIL"), ("short_route_distance", "FAIL"), ("wrong_route_entity", "UNKNOWN"),
    ("missing_route_fact", "UNKNOWN"), ("expired_route", "UNKNOWN"), ("future_route", "UNKNOWN"),
    ("bad_route_json", "UNKNOWN"), ("route_wrong_fields", "UNKNOWN"), ("route_overlap", "FAIL"),
    ("negative_activity_time", "FAIL"), ("activity_outside_date", "FAIL"), ("naive_start", "FAIL"),
    ("naive_end", "FAIL"), ("missing_place", "UNKNOWN"), ("missing_poi_fact", "UNKNOWN"),
    ("expired_poi", "UNKNOWN"), ("estimated_poi", "UNKNOWN"), ("no_source", "UNKNOWN"),
    ("invalid_source", "UNKNOWN"), ("no_observed_at", "UNKNOWN"), ("no_expiry", "UNKNOWN"),
    ("unknown_citation", "UNKNOWN"), ("missing_facts", "UNKNOWN"), ("unbudgeted_price_optional", "PASS"), ("keep_present", "PASS"),
    ("keep_missing", "FAIL"), ("exclude_present", "FAIL"), ("exclude_absent", "PASS"),
    ("diet_unknown", "UNKNOWN"), ("access_unknown", "UNKNOWN"), ("other_unknown", "UNKNOWN"),
    ("walking_internal_unknown", "UNKNOWN"), ("walking_invalid", "UNKNOWN"), ("walking_exceeded", "FAIL"),
    ("budget_missing", "UNKNOWN"), ("budget_over", "FAIL"), ("req_city_changed", "FAIL"),
    ("req_people_changed", "FAIL"), ("req_constraints_changed", "FAIL"), ("opening_closed", "FAIL"),
    ("opening_bad_json", "UNKNOWN"), ("opening_wrong_date", "UNKNOWN"), ("opening_valid", "PASS"),
    ("missing_travelers", "UNKNOWN"), ("base_changed_undeclared", "FAIL"), ("base_declared", "PASS"),
    ("base_missing_ref", "FAIL"), ("missing_budget_categories", "UNKNOWN"),
]


@pytest.mark.parametrize("case,expected", CASES, ids=[c[0] for c in CASES])
def test_fixed_cases(sample, case, expected):
    req, plan, report, facts = sample
    day, a, route = plan.days[0], plan.days[0].activities[0], plan.days[0].routes[0]
    base = None
    if case == "no_days": plan.days = []
    elif case == "wrong_date": day.date += timedelta(days=1)
    elif case == "no_activities": day.activities = []
    elif case == "duplicate_activity": day.activities.append(a.model_copy(deep=True))
    elif case == "no_route": day.routes = []
    elif case == "duplicate_route": day.routes.append(route.model_copy(deep=True))
    elif case == "short_route_time": route.duration_minutes = 1
    elif case == "short_route_distance": route.distance_meters = 1
    elif case == "wrong_route_entity": facts["r0"].entity_id = "wrong"
    elif case == "missing_route_fact": del facts["r0"]
    elif case == "expired_route": facts["r0"].expires_at -= timedelta(days=2)
    elif case == "future_route": facts["r0"].observed_at += timedelta(days=2)
    elif case == "bad_route_json": facts["r0"].value = "bad"
    elif case == "route_wrong_fields": facts["r0"].value = "{}"
    elif case == "route_overlap": day.activities[1].start = a.end + timedelta(minutes=10)
    elif case == "negative_activity_time": a.end = a.start
    elif case == "activity_outside_date": a.start += timedelta(days=1)
    elif case == "naive_start": a.start = a.start.replace(tzinfo=None)
    elif case == "naive_end": a.end = a.end.replace(tzinfo=None)
    elif case == "missing_place": a.place_id = "fictional"
    elif case == "missing_poi_fact": del facts["f0"]
    elif case == "expired_poi": facts["f0"].expires_at -= timedelta(days=2)
    elif case == "estimated_poi": facts["f0"].status = "ESTIMATED"
    elif case == "no_source": facts["f0"].source_url = None
    elif case == "invalid_source": facts["f0"].source_url = "javascript:alert(1)"
    elif case == "no_observed_at": facts["f0"].observed_at = None
    elif case == "no_expiry": facts["f0"].expires_at = None
    elif case == "unknown_citation": a.evidence_ids.append("fake")
    elif case == "missing_facts": plan.missing_facts = ["其他关键条件尚未核实"]
    elif case == "unbudgeted_price_optional": plan.missing_facts = ["价格待核实"]
    elif case in ("keep_present", "keep_missing", "exclude_present", "exclude_absent"):
        kind = "keep" if case.startswith("keep") else "exclude"
        value = "西湖" if case.endswith("present") else "不存在的地点"
        req.hard_constraints = [HardConstraint(id="c", kind=kind, value=value)]
        plan.requirements = req.model_copy(deep=True)
    elif case in ("diet_unknown", "access_unknown", "other_unknown"):
        req.hard_constraints = [HardConstraint(id="c", kind={"diet_unknown": "dietary", "access_unknown": "accessibility", "other_unknown": "other"}[case], value="具体限制")]
        plan.requirements = req.model_copy(deep=True)
    elif case in ("walking_internal_unknown", "walking_invalid", "walking_exceeded"):
        req.hard_constraints = [HardConstraint(id="c", kind="max_walking_km", value="bad" if case == "walking_invalid" else "0.1")]
        plan.requirements = req.model_copy(deep=True)
        if case == "walking_exceeded":
            day.routes[0].mode = "walking"
            facts["r0"].entity_id = "p0:p1:walking"
    elif case.startswith("budget") or case == "missing_budget_categories":
        req.budget = BudgetLimit(amount=100)
        plan.requirements = req.model_copy(deep=True)
        if case == "budget_over":
            from app.contracts.trips import CostItem
            a.costs = [CostItem(id="cost", category="activity", lower=200, upper=200, quantity=2, basis="person", evidence_ids=[])]
    elif case.startswith("req_"):
        plan.requirements = req.model_copy(deep=True)
        if case == "req_city_changed": plan.requirements.destination = "北京"
        elif case == "req_people_changed": plan.requirements.travelers = 5
        else: plan.requirements.hard_constraints = [HardConstraint(id="new", kind="keep", value="西湖")]
    elif case.startswith("opening"):
        facts.pop("baseline-hours-0", None)
        f = facts["f0"].model_copy(deep=True)
        f.id, f.field = "hours", "opening_hours"
        f.value = "bad" if case == "opening_bad_json" else json.dumps({"date": "2026-11-02" if case == "opening_wrong_date" else "2026-11-01", "open": "11:00" if case == "opening_closed" else "08:00", "close": "17:00"})
        facts[f.id] = f
        a.evidence_ids.append(f.id)
    elif case == "missing_travelers":
        req.travelers = None
        plan.requirements = req.model_copy(deep=True)
    elif case.startswith("base_"):
        base = plan.model_copy(deep=True)
        plan.base_plan_id = None if case == "base_missing_ref" else "base"
        if case != "base_missing_ref": a.title = "改名"
        if case == "base_declared": plan.changed_dates = [day.date]
    result = ValidationEngine().validate(plan, req, [report], facts, base)
    assert result.verdict == expected, result.model_dump_json()


def test_forged_model_facts_cannot_pass(sample):
    req, plan, report, facts = sample
    report.facts[0].status = "VERIFIED"
    assert ValidationEngine().validate(plan, req, [report], {}).verdict != Verdict.PASS


@pytest.mark.parametrize("connected", [False, True])
def test_cross_day_transition(sample, connected):
    from app.contracts.trips import RouteLeg
    req, plan, report, facts = sample
    req.days = 2
    req.end_date += timedelta(days=1)
    plan.requirements = req.model_copy(deep=True)
    second = plan.days[0].model_copy(deep=True)
    second.date += timedelta(days=1)
    for a in second.activities:
        a.id = "next-" + a.id
        a.start += timedelta(days=1)
        a.end += timedelta(days=1)
    for leg in second.routes:
        leg.id = "next-" + leg.id
        leg.from_activity_id = "next-" + leg.from_activity_id
        leg.to_activity_id = "next-" + leg.to_activity_id
    plan.days.append(second)
    for index in range(3):
        hours = facts[f"baseline-hours-{index}"].model_copy(deep=True)
        hours.id = "next-" + hours.id
        hours.value = json.dumps({"date": str(second.date), "open": "00:00", "close": "23:59"})
        facts[hours.id] = hours
    if connected:
        fact = facts["r0"].model_copy(deep=True)
        fact.id, fact.entity_id = "overnight", "p2:p0:transit"
        facts[fact.id] = fact
        plan.days[0].routes.append(RouteLeg(id="overnight", from_activity_id="a2", to_activity_id="next-a0", mode="transit",
                                            duration_minutes=30, distance_meters=2000, evidence_ids=[fact.id]))
    result = ValidationEngine().validate(plan, req, [report], facts)
    assert result.verdict == (Verdict.PASS if connected else Verdict.UNKNOWN)
