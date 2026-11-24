"""Offline replay of an unchanged official page and its actual AMap identity."""
from datetime import timedelta
import json
from pathlib import Path
import re

import httpx
import pytest

from app.contracts.trips import Place, ToolResult, utcnow
from app.domain.sources import bind_entity_excerpt
from app.domain.source_sections import opening_section_contexts
from app.tools.travel import verify_public_fact_impl


FIXTURE = json.loads((Path(__file__).parent / "fixtures/lingyin_feilaifeng_official_20260129.json").read_text(encoding="utf-8"))


def test_actual_short_scenic_name_and_duplicate_blocks_bind_with_all_original_offsets():
    place = Place.model_validate(FIXTURE["place"])
    claim = next(c for c in FIXTURE["claims"] if c["field"] == "opening_hours")
    proof = bind_entity_excerpt(place, FIXTURE["content"], claim["quote"], claim["field"])
    assert proof is not None
    assert len(proof["occurrence_witnesses"]) == 2
    for witness in proof["occurrence_witnesses"]:
        assert witness["entity_id"] == "B023B05MJE"
        assert FIXTURE["content"][witness["anchor_start"]:witness["anchor_end"]] == "飞来峰景区"
        raw_quote = FIXTURE["content"][witness["quote_start"]:witness["quote_end"]]
        assert re.sub(r"\s+", " ", raw_quote) == claim["quote"]


async def cached_hours(execution, monkeypatch, content=None):
    c, _ = execution
    c.repository.observe(c.task_run_id, c.lease, "actual-feilaifeng-identity", {"places": [FIXTURE["place"]]})
    c.projection.invalidate()
    now = utcnow()
    result = ToolResult(status="OK", source=FIXTURE["source_url"], observed_at=now, expires_at=now + timedelta(hours=1),
        data={"url": FIXTURE["source_url"], "content": content or FIXTURE["content"], "content_truncated": False, "method": "tavily_extract"})
    c.save("web_extract", FIXTURE["source_url"], result)
    def no_fetch(*args, **kwargs):
        raise AssertionError("The unchanged actual body is cached; no network is authorized")
    monkeypatch.setattr(httpx, "AsyncClient", no_fetch)
    claim = next(c for c in FIXTURE["claims"] if c["field"] == "opening_hours")
    proof = await verify_public_fact_impl(c, FIXTURE["place"]["id"], FIXTURE["source_url"], claim["field"], claim["quote"], claim["value"])
    return c, proof


async def test_actual_cached_hours_use_complete_original_section_and_explicit_effective_date(execution, monkeypatch):
    c, proof = await cached_hours(execution, monkeypatch)
    assert proof["status"] == "OK", proof
    fact = proof["facts"][0]
    assert fact["payload"]["scope"] == "published_schedule" and fact["payload"]["weekdays"] == []
    assert fact["payload"]["date"] is None and fact["payload"]["last_admission"] == "17:00"
    assert fact["applies_on"] == [str(c.requirements.start_date)]
    data = c.repository.observations(c.trip_id)[-1]["payload"]["data"]
    assert len(data["context_sections"]) == 2
    for witness in data["context_sections"]:
        assert FIXTURE["content"][witness["start"]:witness["end"]] == witness["content"]
        assert FIXTURE["content"][witness["quote_start"]:witness["quote_end"]] == witness["quote"]
        assert "预约规则" not in witness["content"]
    assert {witness["date"] for witness in data["document_effective_dates"]} == {"2026-02-01"}
    for witness in data["document_effective_dates"]:
        assert FIXTURE["content"][witness["start"]:witness["end"]] == witness["quote"]
    saved = next(o for o in c.repository.observations(c.trip_id) if o["payload"].get("operation") == "web_extract")
    assert saved["payload"]["data"]["content"] == FIXTURE["content"]


async def test_whole_notice_future_effective_date_is_not_hidden_by_section_extraction(execution, monkeypatch):
    content = FIXTURE["content"].replace("自2026年2月1日起实行", "自2027年2月1日起实行")
    c, proof = await cached_hours(execution, monkeypatch, content)
    assert proof["status"] == "UNKNOWN" and not proof["facts"]
    assert c.repository.observations(c.trip_id)[-1]["payload"]["data"]["reason"] == "DOCUMENT_NOT_EFFECTIVE_ON_REQUESTED_DATES"


@pytest.mark.parametrize("addition", ["浙江省博物馆开放时间另行公布。", "冬季仅限团体，个人不可入园。"])
async def test_other_entity_or_limitation_inside_same_section_is_never_cut_out(execution, monkeypatch, addition):
    content = FIXTURE["content"].replace("7:30-17:30（17:00停止入园）", "7:30-17:30（17:00停止入园） " + addition)
    _, proof = await cached_hours(execution, monkeypatch, content)
    assert proof["status"] == "UNKNOWN" and not proof["facts"]


async def test_unreliable_numbered_section_boundary_keeps_original_context_unknown(execution, monkeypatch):
    content = FIXTURE["content"].replace("二、 预约规则", "预约规则")
    claim = next(c for c in FIXTURE["claims"] if c["field"] == "opening_hours")
    assert opening_section_contexts(content, claim["quote"]) is None
    _, proof = await cached_hours(execution, monkeypatch, content)
    assert proof["status"] == "UNKNOWN" and not proof["facts"]


@pytest.mark.parametrize("second_prefix", ["另一座飞来峰景区。", "飞来峰景区附近的动物园。", "浙江省博物馆开放。", ""])
def test_repeated_excerpt_with_different_or_unknown_entity_context_stays_unknown(second_prefix):
    place = Place.model_validate(FIXTURE["place"])
    quote = "景区开放时间为09:00至17:00。"
    body = "飞来峰景区接待公众。\n" + quote + "\n" + second_prefix + "\n" + quote
    assert bind_entity_excerpt(place, body, quote, "opening_hours") is None


def test_parent_scenic_binding_does_not_inherit_to_temple_child():
    place = Place.model_validate({**FIXTURE["place"], "id": "B023B02842", "name": "灵隐寺"})
    claim = next(c for c in FIXTURE["claims"] if c["field"] == "opening_hours")
    assert bind_entity_excerpt(place, FIXTURE["content"], claim["quote"], claim["field"]) is None
