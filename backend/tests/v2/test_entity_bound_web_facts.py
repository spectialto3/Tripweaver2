"""Offline replay of the original government article, without paying for APIs."""
from datetime import timedelta
import json
from pathlib import Path

import httpx
import pytest

from app.contracts.trips import Place, ToolResult, utcnow
from app.domain.sources import bind_entity_excerpt
from app.tools.travel import verify_public_fact_impl


FIXTURE = json.loads((Path(__file__).parent / "fixtures/hangzhou_asian_games_museum_20240328.json").read_text(encoding="utf-8-sig"))
NAME = "杭州亚运会博物馆"
HOURS = "博物馆开放时间为每周二至周日的上午9点至下午5点"
RULE = "市民和游客需要提前预约"
CHANNEL = "大家可以通过“杭州第19届亚运会”官方公众号并通过公众号下方功能栏的预约小程序进行预约"


@pytest.fixture(autouse=True)
def automatic_government_source_policy(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "auto_trust_government_sources", True)
    monkeypatch.setattr(get_settings(), "verified_source_domains", "")


def cached_source(c, body, *, url=None):
    url = url or FIXTURE["source_url"]
    museum = Place(id="museum", name=NAME, address="浙江省杭州市", longitude=120.1, latitude=30.2,
                   category="博物馆", evidence_ids=[])
    c.repository.observe(c.task_run_id, c.lease, "museum-identity", {"places": [museum.model_dump(mode="json")]})
    c.projection.invalidate()
    now = utcnow()
    result = ToolResult(status="OK", source=url, observed_at=now, expires_at=now + timedelta(hours=1),
                        data={"url": url, "content": body, "method": "tavily_extract", "content_truncated": False})
    c.save("web_extract", url, result)
    return museum, url


@pytest.fixture
def no_fetch(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Public original body is already saved; no network allowed")
    monkeypatch.setattr(httpx, "AsyncClient", forbidden)


def test_actual_cached_article_has_safe_original_entity_bindings():
    museum = Place(id="museum", name=NAME, address="杭州", longitude=120.1, latitude=30.2,
                   category="博物馆", evidence_ids=[])
    assert FIXTURE["content_truncated"] is False
    for field, quote in (("opening_hours", HOURS), ("reservation", RULE), ("reservation", CHANNEL)):
        proof = bind_entity_excerpt(museum, FIXTURE["content"], quote, field)
        assert proof is not None
        assert proof["entity_id"] == "museum" and proof["quote"] == quote
        assert FIXTURE["content"][proof["anchor_start"]:proof["anchor_end"]] == NAME


async def test_actual_official_article_hours_are_certifiable(execution, no_fetch):
    c, _ = execution
    _, url = cached_source(c, FIXTURE["content"])
    payload = {"weekdays": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "17:00"}
    result = await verify_public_fact_impl(c, "museum", url, "opening_hours", HOURS, json.dumps(payload))
    assert result["status"] == "OK", result
    assert result["facts"][0]["payload"]["weekdays"] == [1, 2, 3, 4, 5, 6]
    assert result["facts"][0]["payload"]["last_admission"] == "16:00"
    receipt = c.repository.observations(c.trip_id)[-1]["payload"]["data"]
    assert receipt["quote"] == HOURS
    assert receipt["entity_bindings"][0]["quote"] == HOURS


async def test_actual_opening_phase_reservation_cannot_be_current_general_rule(execution, no_fetch):
    c, _ = execution
    _, url = cached_source(c, FIXTURE["content"])
    payload = {"required": True, "channels": ["杭州第19届亚运会"], "scope": "general"}
    result = await verify_public_fact_impl(c, "museum", url, "reservation", RULE, json.dumps(payload),
                                           supporting_quotes=[CHANNEL])
    assert result["status"] == "UNKNOWN" and not result["facts"]


async def test_same_museum_rule_and_channel_in_two_paragraphs_are_supported(execution, no_fetch):
    c, _ = execution
    quote = "博物馆实行实名预约制。"
    channel = "大家可通过“亚运馆官方小程序”进行预约。"
    body = NAME + "接待公众参观。\n" + quote + "\n" + channel
    _, url = cached_source(c, body)
    payload = {"required": True, "channels": ["亚运馆官方小程序"], "scope": "general"}
    result = await verify_public_fact_impl(c, "museum", url, "reservation", quote, json.dumps(payload),
                                           supporting_quotes=[channel])
    assert result["status"] == "OK", result
    assert result["facts"][0]["payload"]["channels"] == ["亚运馆官方小程序"]
    receipt = c.repository.observations(c.trip_id)[-1]["payload"]["data"]
    assert receipt["quote"] == quote and receipt["supporting_quotes"] == [channel]
    assert len(receipt["entity_bindings"]) == 2


async def test_other_museum_channel_cannot_be_combined(execution, no_fetch):
    c, _ = execution
    quote = "博物馆实行实名预约制。"
    channel = "大家可通过“另一博物馆小程序”进行预约。"
    body = NAME + "接待公众参观。\n" + quote + "\n浙江省博物馆另有预约安排。\n" + channel
    _, url = cached_source(c, body)
    result = await verify_public_fact_impl(c, "museum", url, "reservation", quote,
                                           json.dumps({"required": True, "channels": ["另一博物馆小程序"]}),
                                           supporting_quotes=[channel])
    assert result["status"] == "UNKNOWN" and not result["facts"]
