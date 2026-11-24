"""Explicit scope types for actual published visitor-notice language."""
from datetime import date, timedelta
import json

import pytest

from app.contracts.trips import Fact, utcnow
from app.domain.claim_support import support_opening_hours, supported_context
from app.domain.evidence_requirements import FactCodec, OpeningHoursEvidence, opening_intervals
from app.domain.gaps import resolve_plan_gaps
from app.domain.reservation import ReservationRuleEvidence, support_reservation
from app.domain.services import ValidationEngine


# Exact wording retained from the saved official Lingyin visitor-notice receipt.
RULE = "自2025年12月1日起，灵隐飞来峰景区（含灵隐寺、永福寺、韬光寺）实行“实名预约、分时游览”的预约制度。"
HOURS = "景区开放时间 7:30-17:30（17:00停止入园）"


def test_actual_open_ended_rule_retains_its_explicit_start_boundary():
    payload = {"required": True, "scope": "from_date", "applicable_from": "2025-12-01"}
    out = support_reservation(json.dumps(payload), RULE, "灵隐寺", page_context=RULE)
    assert out["applicable_from"] == "2025-12-01" and out["applicable_until"] is None
    assert out["weekdays"] == []
    rule = ReservationRuleEvidence.model_validate(out)
    assert not rule.applies(date(2025, 11, 30))
    assert rule.applies(date(2025, 12, 1)) and rule.applies(date(2026, 11, 18))
    now = utcnow()
    fact = Fact(id="rule", entity_id="scenic", field="reservation", value=json.dumps(out), payload=out,
                status="VERIFIED", source_url="https://westlake.hangzhou.gov.cn/visitor-notice", observed_at=now,
                expires_at=now + timedelta(hours=6))
    assert not FactCodec.supports_date(fact, date(2025, 11, 30))
    assert FactCodec.supports_date(fact, date(2026, 11, 18))
    with pytest.raises(ValueError):
        support_reservation(json.dumps({"required": True}), RULE, "灵隐寺", page_context=RULE)


@pytest.mark.parametrize("quote", [
    "灵隐寺2025年12月1日实行实名预约制。",  # A date is not an open-ended boundary.
    "自2025年12月2日起，灵隐寺实行实名预约制。",
    "自2025年12月1日起至2025年12月5日，灵隐寺实行实名预约制。",
    "自2025年12月1日起，灵隐寺暑期实行实名预约制。",
    "自2025年12月1日起，灵隐寺每周一需预约。",
    "自2025年12月1日起，灵隐寺仅周末需预约。",
])
def test_from_date_does_not_invent_or_omit_other_effective_limits(quote):
    with pytest.raises(ValueError):
        support_reservation(json.dumps({"required": True, "scope": "from_date", "applicable_from": "2025-12-01"}), quote, "灵隐寺")


def test_from_date_cannot_use_publication_date_as_policy_start():
    quote = "灵隐寺实行实名预约制。"
    with pytest.raises(ValueError):
        support_reservation(json.dumps({"required": True, "scope": "from_date", "applicable_from": "2025-12-01"}),
                            quote, "灵隐寺", page_context="发布时间：2025年12月1日。" + quote)


@pytest.mark.parametrize("payload", [
    {"required": True, "scope": "from_date"},
    {"required": True, "scope": "from_date", "applicable_from": "2025-12-01", "applicable_until": "2025-12-31"},
    {"required": True, "scope": "from_date", "applicable_from": "2025-12-01", "weekdays": [0]},
])
def test_from_date_requires_an_explicit_unmixed_scope(payload):
    with pytest.raises(ValueError):
        ReservationRuleEvidence.model_validate(payload)


def test_published_schedule_uses_heading_not_fabricated_seven_weekdays():
    payload = {"scope": "published_schedule", "open": "07:30", "close": "17:30"}
    out = support_opening_hours(json.dumps(payload), HOURS)
    assert out["weekdays"] == [] and out["date"] is None and out["always_open"] is False
    assert out["last_admission"] == "17:00"
    now = utcnow()
    fact = Fact(id="hours", entity_id="scenic", field="opening_hours", value=json.dumps(out), payload=out,
                status="VERIFIED", source_url="https://westlake.hangzhou.gov.cn/visitor-notice", observed_at=now,
                expires_at=now + timedelta(hours=6))
    assert FactCodec.supports_date(fact, date(2026, 11, 18))
    assert str(opening_intervals([fact], date(2026, 11, 18))[0][1]) == "17:30:00"
    # The policy proof does not bypass the separate entity-binding gate.
    assert not supported_context(HOURS, "灵隐寺", "opening_hours", json.dumps(payload))


@pytest.mark.parametrize("quote", [
    "7:30-17:30（17:00停止入园）",  # No explicit operational schedule heading.
    "预计开放时间 7:30-17:30。",
    "临时开放时间 7:30-17:30。",
    "冬季景区开放时间 7:30-17:30。",
    "2026年11月18日景区开放时间 7:30-17:30。",
    "每周一至周五景区开放时间 7:30-17:30。",
    "节假日景区开放时间 7:30-17:30。",
    "景区开放时间 9:00-17:30；预约时段 7:30-17:30。",
])
def test_published_schedule_does_not_erase_qualifiers_or_borrow_other_times(quote):
    value = json.dumps({"scope": "published_schedule", "open": "07:30", "close": "17:30"})
    assert not supported_context(quote, "景区", "opening_hours", value, entity_bound=True)


@pytest.mark.parametrize("extra", [{"date": "2026-11-18"}, {"weekdays": [0]}, {"always_open": True}, {"closed": True}])
def test_published_schedule_cannot_mix_other_scope_declarations(extra):
    with pytest.raises(ValueError):
        OpeningHoursEvidence.model_validate({"scope": "published_schedule", "open": "07:30", "close": "17:30", **extra})


def test_published_schedule_resolves_real_plan_gap_and_keeps_independent_cutoff_check(sample):
    req, plan, report, facts = sample
    source = facts["baseline-hours-0"]
    source.payload = support_opening_hours(json.dumps({"scope": "published_schedule", "open": "08:00", "close": "18:00"}),
                                            "西湖开放时间 08:00-18:00（17:00停止入园）")
    gap = next(gap for gap in resolve_plan_gaps(plan, [report], facts).resolved
               if gap.entity_id == "p0" and gap.field == "opening_hours")
    assert gap.resolved_by == [source.id]
    assert ValidationEngine().validate(plan, req, [report], facts).verdict == "PASS"
    visit = plan.days[0].activities[0]
    visit.start, visit.end = visit.start.replace(hour=17, minute=30), visit.end.replace(hour=17, minute=45)
    result = ValidationEngine().validate(plan, req, [report], facts)
    assert any(issue.rule == "last_admission" and issue.verdict == "FAIL" for issue in result.issues)
    source.expires_at = utcnow() - timedelta(seconds=1)
    assert any(gap.entity_id == "p0" and gap.field == "opening_hours" and gap.critical
               for gap in resolve_plan_gaps(plan, [report], facts).unresolved)
