"""Final counterexamples for mixed-entity official-page evidence."""
import json

import pytest

from app.tools.travel import verify_public_fact_impl
from tests.v2.test_entity_bound_web_facts import cached_source, NAME


@pytest.fixture(autouse=True)
def official_policy(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "auto_trust_government_sources", True)
    monkeypatch.setattr(get_settings(), "verified_source_domains", "")


async def test_target_name_as_location_reference_does_not_bind_other_museum_rule(execution):
    c, _ = execution
    quote = NAME + "附近的浙江省博物馆无需预约。"
    _, url = cached_source(c, quote)
    result = await verify_public_fact_impl(c, "museum", url, "reservation", quote,
                                           json.dumps({"required": False, "scope": "general"}))
    assert result["status"] == "UNKNOWN" and not result["facts"]


async def test_target_name_as_location_reference_does_not_bind_other_museum_hours(execution):
    c, _ = execution
    quote = NAME + "附近的浙江省博物馆每周二至周日09:00-17:00开放。"
    _, url = cached_source(c, quote)
    result = await verify_public_fact_impl(c, "museum", url, "opening_hours", quote,
                                           json.dumps({"weekdays": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "17:00"}))
    assert result["status"] == "UNKNOWN" and not result["facts"]


async def test_other_entity_channel_cannot_use_target_name_in_comparison(execution):
    c, _ = execution
    quote = NAME + "实行实名预约制。"
    channel = NAME + "附近的浙江省博物馆通过“浙博预约平台”进行预约。"
    _, url = cached_source(c, quote + "\n" + channel)
    result = await verify_public_fact_impl(c, "museum", url, "reservation", quote,
                                           json.dumps({"required": True, "scope": "general", "channels": ["浙博预约平台"]}),
                                           supporting_quotes=[channel])
    assert result["status"] == "UNKNOWN" and not result["facts"]


async def test_separate_seasonal_heading_cannot_be_omitted_from_opening_scope(execution):
    c, _ = execution
    quote = NAME + "每天09:00-17:00开放。"
    _, url = cached_source(c, NAME + "冬季开放安排\n" + quote)
    result = await verify_public_fact_impl(c, "museum", url, "opening_hours", quote,
                                           json.dumps({"weekdays": [0, 1, 2, 3, 4, 5, 6], "open": "09:00", "close": "17:00"}))
    assert result["status"] == "UNKNOWN" and not result["facts"]


@pytest.mark.parametrize("heading", ["临时开放安排", "活动期间参观须知", "2026年1月开放时段"])
async def test_other_local_limited_headings_remain_unknown(execution, heading):
    c, _ = execution
    quote = NAME + "每天09:00-17:00开放。"
    _, url = cached_source(c, NAME + heading + "\n" + quote)
    result = await verify_public_fact_impl(c, "museum", url, "opening_hours", quote,
                                           json.dumps({"weekdays": list(range(7)), "open": "09:00", "close": "17:00"}))
    assert result["status"] == "UNKNOWN" and not result["facts"]


async def test_another_museums_heading_does_not_limit_fresh_target_section(execution):
    c, _ = execution
    quote = NAME + "每天09:00-17:00开放。"
    body = "浙江省博物馆冬季开放安排\n浙江省博物馆每天10:00-16:00开放。\n" + NAME + "参观指南\n" + quote
    _, url = cached_source(c, body)
    result = await verify_public_fact_impl(c, "museum", url, "opening_hours", quote,
                                           json.dumps({"weekdays": list(range(7)), "open": "09:00", "close": "17:00"}))
    assert result["status"] == "OK", result


def test_admission_cutoff_conflict_keeps_opening_gap_unresolved(sample):
    from app.domain.gaps import resolve_plan_gaps
    _, plan, report, facts = sample
    original = facts.pop("baseline-hours-0")
    for index, cutoff in enumerate(("15:00", "16:00")):
        payload = {"date": "2026-11-01", "open": "00:00", "close": "23:59", "last_admission": cutoff}
        fact = original.model_copy(update={"id": "cutoff-" + str(index), "payload": payload, "value": json.dumps(payload)})
        facts[fact.id] = fact
    resolution = resolve_plan_gaps(plan, [report], facts)
    assert any(g.field == "opening_hours" and g.entity_id == "p0" for g in resolution.unresolved)
