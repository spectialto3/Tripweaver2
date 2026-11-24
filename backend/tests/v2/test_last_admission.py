import json

import pytest

from app.domain.claim_support import support_opening_hours, supported_context
from app.domain.services import ValidationEngine


@pytest.mark.parametrize("clause", [
    "入馆时间截止到下午4点", "入场截止时间为16:00", "最后入园时间为下午四点",
    "16:00停止入馆", "下午4点后不再入场", "停止入场时间为16:00",
])
def test_known_admission_deadline_is_retained_even_if_model_omits_it(clause):
    quote = "西湖2026-12-01开放时间09:00-17:00，" + clause + "。"
    value = json.dumps({"date": "2026-12-01", "open": "09:00", "close": "17:00"})
    assert supported_context(quote, "西湖", "opening_hours", value)
    assert support_opening_hours(value, quote)["last_admission"] == "16:00"


@pytest.mark.parametrize("payload,quote", [
    ({"last_admission": "15:00"}, "西湖2026-12-01开放时间09:00-17:00，16:00停止入馆。"),
    ({"last_admission": "16:00"}, "西湖2026-12-01开放时间09:00-17:00。"),
    ({}, "西湖2026-12-01开放时间09:00-17:00，18:00停止入馆。"),
    ({}, "西湖2026-12-01开放时间09:00-17:00，16:00停止入馆，15:00停止入馆。"),
])
def test_mismatched_or_ambiguous_cutoffs_are_rejected(payload, quote):
    value = json.dumps({"date": "2026-12-01", "open": "09:00", "close": "17:00", **payload})
    assert not supported_context(quote, "西湖", "opening_hours", value)
    with pytest.raises(ValueError):
        support_opening_hours(value, quote)


def test_independent_lecture_cannot_prove_opening_hours():
    quote = "西湖2026-12-01每天下午2点至3点提供免费讲解。"
    value = json.dumps({"date": "2026-12-01", "open": "14:00", "close": "15:00"})
    assert not supported_context(quote, "西湖", "opening_hours", value)


def test_lecture_with_entry_restriction_is_not_silently_ignored():
    quote = "西湖每周二至周日09:00-17:00开放，每天14:00-15:00免费讲解期间停止入馆。"
    value = json.dumps({"weekdays": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "17:00"})
    assert not supported_context(quote, "西湖", "opening_hours", value)


@pytest.mark.parametrize("start,end,expected", [("15:30", "17:00", "PASS"), ("16:00", "16:30", "PASS"), ("16:01", "16:45", "FAIL")])
def test_validator_checks_arrival_deadline_separately_from_closing(sample, start, end, expected):
    req, plan, report, facts = sample
    req.meals, req.overnight = [], False
    plan.requirements = req
    activity = plan.days[0].activities[0]
    day = str(req.start_date)
    activity.start = activity.start.fromisoformat(day + "T" + start + ":00+08:00")
    activity.end = activity.end.fromisoformat(day + "T" + end + ":00+08:00")
    plan.days[0].activities, plan.days[0].routes = [activity], []
    facts["baseline-hours-0"].value = json.dumps({"date": day, "open": "09:00", "close": "17:00", "last_admission": "16:00"})
    result = ValidationEngine().validate(plan, req, [report], facts)
    assert result.verdict == expected, result.model_dump_json()
    assert any(i.rule == "last_admission" for i in result.issues) == (expected == "FAIL")
