"""Evidence gap resolution cannot be bypassed by prose omission or stale facts."""
from datetime import timedelta
import json

import pytest

from app.contracts.agent_io import PlanningDecision
from app.contracts.trips import BudgetLimit, EvidenceGap, HardConstraint, ResearchDecision, utcnow
from app.domain.gaps import GapResolution, canonical_gaps, check_plan_gaps, derive_required_gaps, resolve_gaps, resolve_plan_gaps
from app.domain.services import ValidationEngine


@pytest.fixture(autouse=True)
def no_preexisting_reservation_proof(sample):
    # The shared positive publication fixture includes a reservation exemption;
    # gap counterexamples must explicitly remove that independent valid witness.
    for key in list(sample[3]):
        if sample[3][key].field == "reservation":
            del sample[3][key]


def fact(sample, field, payload, *, entity="p0", key=None):
    value = sample[3]["f0"].model_copy(deep=True)
    value.id, value.entity_id, value.field = key or field + "-new", entity, field
    value.payload, value.value = payload, json.dumps(payload)
    sample[3][value.id] = value
    return value


def reservation(sample, *, entity="p0", required=False, **extra):
    return fact(sample, "reservation", {"evidence_type": "rule", "required": required,
                                          "scope": "general", **extra}, entity=entity)


def declared_resolution(plan, reports, facts):
    """These legacy parsing tests inspect declared messages independently.

    Required obligations are checked in dedicated full-plan tests below; they
    must not make an unrelated parsing assertion depend on extra baseline facts.
    """
    messages = {m for source in [*reports, plan] for m in source.missing_facts}
    messages.update(g.message for source in [*reports, plan] for g in source.gaps)
    resolution = resolve_plan_gaps(plan, reports, facts)
    return GapResolution(**{name: [g for g in getattr(resolution, name) if g.message in messages]
                            for name in ("all_gaps", "resolved", "unresolved", "irrelevant")})


def critical(resolution):
    return {(g.entity_id, g.field, g.date) for g in resolution.unresolved if g.critical}


def test_compound_legacy_gap_is_split_and_resolved_one_field_at_a_time(sample):
    req, plan, report, facts = sample
    req.budget = BudgetLimit(amount=100, includes=["activity"])
    report.missing_facts = ["西湖营业时间、门票和预约均待核实"]
    original = list(report.missing_facts)
    result = declared_resolution(plan, [report], facts)
    assert critical(result) == {("p0", "cost", req.start_date), ("p0", "reservation", req.start_date)}
    fact(sample, "cost", {"category": "activity", "basis": "person", "lower": 0, "upper": 0,
                           "date": str(req.start_date)})
    assert critical(declared_resolution(plan, [report], facts)) == {("p0", "reservation", req.start_date)}
    reservation(sample)
    result = declared_resolution(plan, [report], facts)
    assert critical(result) == set()
    assert {g.field for g in result.resolved} == {"opening_hours", "cost", "reservation"}
    assert report.missing_facts == original
    assert all(g.resolved_by for g in result.resolved)


@pytest.mark.parametrize("mismatch", ["entity", "expired", "date", "negative", "wrong_field"])
def test_wrong_evidence_never_resolves_reservation(sample, mismatch):
    req, plan, report, facts = sample
    report.gaps = [EvidenceGap(id="reservation-original", field="reservation", entity_id="p0", date=req.start_date,
                               message="西湖预约规则待核实", resolved_by=["f0"])]
    source = reservation(sample)
    if mismatch == "entity":
        source.entity_id = "p1"
    elif mismatch == "expired":
        source.expires_at = utcnow() - timedelta(seconds=1)
    elif mismatch == "date":
        source.payload.update(scope="date_range", applicable_from=str(req.start_date + timedelta(days=1)),
                              applicable_until=str(req.start_date + timedelta(days=2)))
    elif mismatch == "negative":
        source.payload = {"required": "尚未确认", "evidence_type": "rule"}
    elif mismatch == "wrong_field":
        source.field = "poi"
    result = declared_resolution(plan, [report], facts)
    assert ("p0", "reservation", req.start_date) in critical(result)
    assert report.gaps[0].resolved_by == ["f0"]  # Source audit data stays unchanged.


def test_correct_new_fact_replaces_wrong_old_resolution_hint(sample):
    req, plan, report, facts = sample
    report.gaps = [EvidenceGap(id="original", field="reservation", entity_id="p0", date=req.start_date,
                               message="西湖预约规则待核实", resolved_by=["f0"])]
    source = reservation(sample)
    result = declared_resolution(plan, [report], facts)
    assert critical(result) == set()
    assert result.resolved[0].id.startswith("gap-")
    assert "西湖预约规则待核实" in result.resolved[0].origins
    assert result.resolved[0].resolved_by == [source.id]


def test_typed_compatibility_mirror_is_not_reparsed_but_required_policy_is_derived(sample):
    req, plan, report, facts = sample
    message = "西湖营业时间和预约规则未确认"
    report.missing_facts = [message]
    report.gaps = [EvidenceGap(id="hours-only", field="opening_hours", entity_id="p0", date=req.start_date,
                               message=message, critical=False)]
    result = resolve_plan_gaps(plan, [report], facts)
    assert ("p0", "reservation", req.start_date) in critical(result)
    assert any(g.field == "opening_hours" for g in result.resolved)
    assert len([g for g in result.all_gaps if g.entity_id == "p0" and g.field == "opening_hours"]) == 1


def test_planner_prose_and_typed_gaps_have_same_resolution_semantics(sample):
    req, plan, report, facts = sample
    plan.missing_facts = ["西湖预约未核实"]
    assert ("p0", "reservation", req.start_date) in critical(declared_resolution(plan, [report], facts))
    reservation(sample)
    assert critical(declared_resolution(plan, [report], facts)) == set()
    assert plan.missing_facts == ["西湖预约未核实"]


def test_optional_weather_and_unbudgeted_prices_do_not_block(sample):
    req, plan, report, facts = sample
    report.missing_facts = ["西湖门票价格未查，天气预报待确认"]
    result = declared_resolution(plan, [report], facts)
    assert critical(result) == set()
    assert {g.field for g in result.unresolved} == {"cost", "weather"}
    req.hard_constraints = [HardConstraint(id="dry", kind="other", value="必须避免雨天")]
    result = declared_resolution(plan, [report], facts)
    assert ("p0", "weather", req.start_date) in critical(result)


def test_unbudgeted_cost_is_required_only_by_confirmed_cost_constraint(sample):
    req, plan, report, facts = sample
    report.gaps = [EvidenceGap(id="model-price", field="cost", entity_id="p0", category="activity",
                               message="必须补齐费用，否则不可行", critical=True)]
    assert not any(gap.field == "cost" and gap.critical for gap in resolve_plan_gaps(plan, [report], facts).unresolved)

    req.hard_constraints = [HardConstraint(id="ticket-only", kind="other", value="门票必须免费")]
    assert any(gap.field == "cost" and gap.critical for gap in resolve_plan_gaps(plan, [report], facts).unresolved)
    checked = ValidationEngine().validate(plan, req, [report], facts)
    assert any(issue.rule == "ticket-only" and issue.verdict == "UNKNOWN" for issue in checked.issues)


def test_generic_cost_gap_respects_budget_included_roles(sample):
    req, plan, report, facts = sample
    req.budget = BudgetLimit(amount=100, includes=["activity"])
    report.missing_facts = ["费用尚未查清"]
    result = declared_resolution(plan, [report], facts)
    assert critical(result) == {("p0", "cost", req.start_date)}
    fact(sample, "cost", {"category": "activity", "basis": "group", "lower": 0, "upper": 0})
    assert critical(declared_resolution(plan, [report], facts)) == set()


def test_gaps_only_apply_to_entities_on_the_actual_day(sample):
    req, plan, report, facts = sample
    gap = EvidenceGap(id="hours", field="opening_hours", entity_id="p0", date=None, message="营业时间未知")
    result = resolve_gaps([gap], facts, selected_by_date={req.start_date: {"p0"}, req.start_date + timedelta(days=1): {"p1"}})
    assert not result.unresolved
    assert len(result.resolved) == 1
    assert result.resolved[0].resolved_by == ["baseline-hours-0"]


def test_unselected_and_out_of_scope_gaps_are_retained_but_irrelevant(sample):
    req, plan, report, facts = sample
    report.gaps = [EvidenceGap(id="unselected", field="reservation", entity_id="not-chosen", message="预约待核实"),
                   EvidenceGap(id="other-day", field="opening_hours", entity_id="p0", date=req.start_date + timedelta(days=1),
                               message="次日开放时间待核实")]
    result = declared_resolution(plan, [report], facts)
    assert not critical(result)
    assert len(result.irrelevant) >= 2
    assert all(g.message for g in result.irrelevant)


def test_rule_does_not_prove_inventory_or_user_booking(sample):
    req, plan, report, facts = sample
    req.hard_constraints = [HardConstraint(id="stock-required", kind="other", value="必须确认活动当日余票"),
                            HardConstraint(id="booking-required", kind="other", value="必须核实本人预约成功状态")]
    report.missing_facts = ["西湖预约余量和预约成功状态待核实"]
    reservation(sample, required=True, channels=["官方入口"])
    result = declared_resolution(plan, [report], facts)
    assert ("p0", "reservation_availability", req.start_date) in critical(result)
    assert ("p0", "booking_confirmed", req.start_date) in critical(result)


def test_model_cannot_make_stock_or_user_booking_required(sample):
    req, _, report, _ = sample
    message = "当前预约条件（是否需预约、预约渠道、余票情况）未核实，不宣称余票或本人预约确认"
    gaps = canonical_gaps(requirements=req, places=report.places, dates=[req.start_date],
        gaps=[EvidenceGap(id="model-policy", field="reservation", entity_id="p0", message=message, critical=True),
              EvidenceGap(id="model-user-booking", field="booking_confirmed", entity_id="p0",
                          message="必须确认本人已经预约成功", critical=True)])
    by_field = {g.field: g for g in gaps}
    assert by_field["reservation"].critical is True
    assert "reservation_channel" not in by_field
    assert "reservation_availability" not in by_field
    assert by_field["booking_confirmed"].critical is False


@pytest.mark.parametrize("field,requirement", [
    ("reservation_availability", "必须确认活动当日余票"),
    ("booking_confirmed", "必须核实本人预约成功状态"),
])
def test_explicit_user_booking_obligations_remain_critical(sample, field, requirement):
    req, _, report, _ = sample
    req.hard_constraints = [HardConstraint(id="user-obligation", kind="other", value=requirement)]
    gaps = canonical_gaps(requirements=req, places=report.places, dates=[req.start_date],
                          gaps=[EvidenceGap(id="user-gap", field=field, entity_id="p0", message="尚待核实", critical=False)])
    assert next(g for g in gaps if g.field == field).critical is True


@pytest.mark.parametrize("field", ["reservation_availability", "booking_confirmed"])
def test_low_level_gaps_without_requirements_stay_conservative(field):
    gaps = canonical_gaps(gaps=[EvidenceGap(id="legacy-gap", field=field, message="尚待核实", critical=False)])
    assert gaps[0].critical is True


def test_negative_booking_obligation_does_not_create_a_requirement(sample):
    req, _, report, _ = sample
    req.hard_constraints = [HardConstraint(id="no-stock-query", kind="other", value="无需确认余票"),
                            HardConstraint(id="no-user-booking", kind="other", value="不要求本人预约成功证明")]
    gaps = canonical_gaps(requirements=req, places=report.places,
                          gaps=[EvidenceGap(id="inventory", field="reservation_availability", message="余票待查"),
                                EvidenceGap(id="booked", field="booking_confirmed", message="预约成功待查")])
    assert all(not g.critical for g in gaps if g.field in {"reservation_availability", "booking_confirmed"})


def test_no_reservation_rule_resolves_channel_and_window_as_not_applicable(sample):
    req, plan, report, facts = sample
    report.missing_facts = ["西湖预约渠道和预约窗口待查"]
    reservation(sample)
    result = declared_resolution(plan, [report], facts)
    assert critical(result) == set()
    assert {g.field for g in result.resolved} == {"reservation", "reservation_channel", "reservation_window"}


def test_unknown_legacy_statement_stays_critical(sample):
    req, plan, report, facts = sample
    report.missing_facts = ["其他关键资料还没有确认"]
    assert any(g.field == "unknown" and g.critical for g in declared_resolution(plan, [report], facts).unresolved)


def test_new_gap_fields_are_optional_for_historical_payloads(sample):
    req, plan, report, facts = sample
    legacy = plan.model_dump(mode="json")
    legacy.pop("gaps")
    assert plan.__class__.model_validate(legacy).gaps == []
    assert PlanningDecision(title="draft", days=plan.days).gaps == []


@pytest.mark.parametrize("field,value", [("dietary", "无麸质餐食"), ("accessibility", "轮椅通道"),
                                         ("walking_distance", "2.5"), ("walking_distance", "0")])
def test_trusted_scalar_facts_can_resolve_their_own_field(sample, field, value):
    req, plan, report, facts = sample
    source = facts["f0"].model_copy(deep=True)
    source.id, source.field, source.value = "scalar", field, value
    facts[source.id] = source
    gap = EvidenceGap(id="scalar-gap", field=field, entity_id="p0", date=req.start_date, message="待核实")
    resolution = resolve_gaps([gap], facts)
    assert not resolution.unresolved
    assert resolution.resolved[0].resolved_by == ["scalar"]


@pytest.mark.parametrize("field,value", [("dietary", "不提供无麸质餐食"), ("accessibility", "无法使用轮椅通道"),
                                         ("walking_distance", "NaN"), ("walking_distance", "Infinity"),
                                         ("walking_distance", "-1"), ("walking_distance", "false")])
def test_negative_or_nonfinite_scalar_does_not_resolve(sample, field, value):
    source = sample[3]["f0"].model_copy(deep=True)
    source.id, source.field, source.value = "negative", field, value
    gap = EvidenceGap(id="g", field=field, entity_id="p0", date=sample[0].start_date, message="待核实")
    assert resolve_gaps([gap], {source.id: source}).unresolved


def test_legacy_short_alias_is_bound_to_qualified_place_not_all_candidates(sample):
    req, plan, report, facts = sample
    report.places[0].name = "杭州市西湖风景名胜区-柳浪闻莺"
    report.missing_facts = ["柳浪闻莺预约规则待查"]
    source = reservation(sample)
    result = declared_resolution(plan, [report], facts)
    assert critical(result) == set()
    assert {g.entity_id for g in result.all_gaps} == {"p0"}
    assert result.resolved[0].resolved_by == [source.id]


def test_mixed_issue_messages_explain_individual_fields_and_preserve_origin(sample):
    req, plan, report, facts = sample
    req.budget = BudgetLimit(amount=100, includes=["activity"])
    original = "西湖门票和预约规则待查"
    report.missing_facts = [original]
    issues = []
    result = check_plan_gaps(plan, [report], facts, lambda *args, **kwargs: issues.append(args[2]))
    assert len({issue for issue in issues if original in issue}) == 2
    assert any("字段 cost" in issue and "地点 p0" in issue and str(req.start_date) in issue for issue in issues)
    assert any("字段 reservation" in issue for issue in issues)
    assert all(g.message == original for g in result.all_gaps if original in g.message)


def test_route_gap_uses_actual_edges_instead_of_place_entities(sample):
    req, plan, report, facts = sample
    plan.missing_facts = ["相邻地点路线耗时尚未核实"]
    result = declared_resolution(plan, [report], facts)
    assert not critical(result)
    assert {fid for gap in result.resolved for fid in gap.resolved_by} == {"r0", "r1"}
    facts.pop("r1")
    assert any(g.field == "route" and g.critical for g in declared_resolution(plan, [report], facts).unresolved)


def test_transport_gap_can_bind_leg_id_and_resolve_matching_edge_fee(sample):
    req, plan, report, facts = sample
    req.budget = BudgetLimit(amount=100, includes=["transport"])
    report.gaps = [EvidenceGap(id="route-fee", field="cost", category="transport", entity_id="leg0",
                               date=req.start_date, message="该段交通费用待核实")]
    fact(sample, "cost", {"category": "transport", "basis": "group", "lower": 2, "upper": 2}, entity="p0:p1:transit")
    assert not critical(declared_resolution(plan, [report], facts))


def test_omitted_model_gaps_still_expose_all_required_entity_fields(sample):
    req, plan, report, facts = sample
    for key in list(facts):
        if facts[key].field == "opening_hours":
            del facts[key]
    assert not plan.gaps and not report.gaps and not plan.missing_facts and not report.missing_facts
    result = resolve_plan_gaps(plan, [report], facts)
    assert critical(result) == {("p0", "opening_hours", req.start_date), ("p1", "opening_hours", req.start_date),
                                ("p2", "opening_hours", req.start_date), ("p0", "reservation", req.start_date)}
    assert not any(g.field in {"reservation_window", "reservation_availability", "booking_confirmed"} for g in result.all_gaps)


def test_verified_required_facts_appear_as_resolved_even_without_model_declarations(sample):
    req, plan, report, facts = sample
    source = reservation(sample)
    result = resolve_plan_gaps(plan, [report], facts)
    assert not critical(result)
    assert {(g.entity_id, g.field) for g in result.resolved} == {
        ("p0", "opening_hours"), ("p1", "opening_hours"), ("p2", "opening_hours"), ("p0", "reservation"),
        ("p0:p1:transit", "route"), ("p1:p2:transit", "route")}
    assert all(g.resolved_by for g in result.resolved)
    assert next(g for g in result.resolved if g.field == "reservation").resolved_by == [source.id]


def test_required_booking_rule_derives_channel_but_not_inventory_or_window(sample):
    req, plan, report, facts = sample
    source = reservation(sample, required=True)
    result = resolve_plan_gaps(plan, [report], facts)
    assert critical(result) == {("p0", "reservation_channel", req.start_date)}
    assert not any(g.field in {"reservation_window", "reservation_availability", "booking_confirmed"} for g in result.all_gaps)
    source.payload["channels"] = ["官方预约入口"]
    result = resolve_plan_gaps(plan, [report], facts)
    assert not critical(result)
    assert next(g for g in result.resolved if g.field == "reservation_channel").resolved_by == [source.id]


@pytest.mark.parametrize("invalid", ["expired", "wrong_date"])
def test_inapplicable_required_rule_cannot_fabricate_channel_obligation(sample, invalid):
    req, plan, report, facts = sample
    source = reservation(sample, required=True)
    if invalid == "expired":
        source.expires_at = utcnow() - timedelta(seconds=1)
    else:
        source.payload.update(scope="date_range", applicable_from=str(req.start_date + timedelta(days=1)),
                              applicable_until=str(req.start_date + timedelta(days=2)))
    result = resolve_plan_gaps(plan, [report], facts)
    assert critical(result) == {("p0", "reservation", req.start_date)}
    assert not any(g.field == "reservation_channel" for g in result.all_gaps)


def test_conflicting_required_rule_or_hours_remain_visible_as_unresolved(sample):
    req, plan, report, facts = sample
    reservation(sample)
    fact(sample, "reservation", {"evidence_type": "rule", "required": True, "scope": "general", "channels": ["官方入口"]},
         key="conflicting-rule")
    fact(sample, "opening_hours", {"date": str(req.start_date), "open": "10:00", "close": "17:00"}, key="conflicting-hours")
    result = resolve_plan_gaps(plan, [report], facts)
    assert critical(result) == {("p0", "reservation", req.start_date), ("p0", "reservation_channel", req.start_date),
                                ("p0", "opening_hours", req.start_date)}


def test_required_gaps_only_derive_for_actual_selected_entities(sample):
    req, plan, report, facts = sample
    plan.days[0].activities = plan.days[0].activities[1:]
    generated = derive_required_gaps(plan, facts)
    assert {(g.entity_id, g.field) for g in generated} == {
        ("p1", "opening_hours"), ("p2", "opening_hours"), ("p1:p2:transit", "route")}
