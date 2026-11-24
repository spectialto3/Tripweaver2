"""Reserved extraction recovery uses real source leads and the normal budgets."""
from datetime import timedelta

import httpx
import pytest

from app.application.model_budget import ModelRequestBudgetExceeded
from app.application.source_acquisition import ensure_verification_bodies
from app.config import get_settings
from app.contracts.trips import ToolResult, utcnow
from app.persistence.models import TaskRun
from app.tools.web_research import read_source_pages, web_adapter
from tests.v2.test_research_source_context import select_fixture_candidates
from tests.v2.test_web_research import OFFICIAL, Retrieval, invoke


@pytest.fixture(autouse=True)
def source_policy(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "auto_trust_government_sources", True)
    monkeypatch.setattr(settings, "verified_source_domains", "")
    monkeypatch.setattr(settings, "tavily_call_budget", 8)
    monkeypatch.setattr(settings, "tavily_extract_reserve", 2)


def lead(c, pid, url, title, snippet=""):
    now = utcnow()
    result = ToolResult(status="OK", source="https://api.tavily.com/search", observed_at=now,
        expires_at=now + timedelta(hours=1), data={"query": "实际来源查询", "place_id": pid,
        "results": [{"url": url, "title": title, "content": snippet}]})
    c.save("web_search", [pid, url], result)


async def test_existing_fresh_trusted_complete_body_never_starts_another_extract(execution):
    c, _ = execution
    select_fixture_candidates(c)
    lead(c, "p0", OFFICIAL, "西湖官方网站介绍")
    c.tavily = Retrieval()
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    before = c.repository.observations(c.trip_id)
    result = await ensure_verification_bodies(c)
    assert result["reason"] == "NO_MATCHING_TRUSTED_URL" and result["covered_place_ids"] == ["p0"]
    assert c.tavily.extract_calls == [[OFFICIAL]]
    assert c.repository.observations(c.trip_id) == before


async def test_one_existing_body_does_not_skip_another_selected_entity_matching_url(execution):
    c, _ = execution
    select_fixture_candidates(c)
    second = "https://travel.example.gov.cn/lunch"
    lead(c, "p0", OFFICIAL, "西湖官方网站介绍")
    lead(c, "p1", second, "午餐营业规则")
    c.tavily = Retrieval({OFFICIAL: "西湖完整页面正文。", second: "午餐完整页面正文。"})
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    result = await ensure_verification_bodies(c)
    assert result["status"] == "OK" and result["source_urls"] == [second]
    assert c.tavily.extract_calls == [[OFFICIAL], [second]]
    assert set(result["covered_place_ids"]) == {"p0", "p1"}
    assert result["uncovered_place_ids"] == ["p2"]


async def test_selected_entities_get_at_most_one_matching_source_each_in_one_batch(execution):
    c, _ = execution
    select_fixture_candidates(c)
    urls = []
    for place in c.places().values():
        url = "https://travel.example.gov.cn/place-" + place.id
        urls.append(url)
        lead(c, place.id, url, place.name + "开放规则")
    c.tavily = Retrieval()
    before_facts = set(c.evidence())
    result = await ensure_verification_bodies(c)
    assert result["status"] == "OK" and result["evidence_status"] == "UNKNOWN"
    assert c.tavily.extract_calls == [urls] and len(urls) <= 3
    assert set(c.evidence()) == before_facts  # Acquisition does not certify fields.
    bodies = [o["payload"] for o in c.repository.observations(c.trip_id) if o["payload"].get("operation") == "web_extract"]
    assert {body["data"]["url"] for body in bodies} == set(urls)


async def test_untrusted_or_entity_unmatched_search_leads_are_not_fetched(execution):
    c, _ = execution
    select_fixture_candidates(c)
    lead(c, "p0", "https://unapproved.example.com/west-lake", "西湖开放时间")
    lead(c, "p1", "https://travel.example.gov.cn/other", "其他城市旅游新闻")
    c.tavily = Retrieval()
    result = await ensure_verification_bodies(c)
    assert result["reason"] == "NO_MATCHING_TRUSTED_URL" and c.tavily.extract_calls == []


async def test_truncated_cached_page_is_refreshed_through_normal_batch_path(execution):
    c, _ = execution
    select_fixture_candidates(c)
    lead(c, "p0", OFFICIAL, "西湖完整官方介绍")
    c.tavily = Retrieval(truncated=True)
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    c.tavily = Retrieval({OFFICIAL: "西湖完整页面正文，无需预约。"})
    result = await ensure_verification_bodies(c)
    assert result["status"] == "OK" and c.tavily.extract_calls == [[OFFICIAL]]
    bodies = [o["payload"] for o in c.repository.observations(c.trip_id) if o["payload"].get("operation") == "web_extract"]
    assert len(bodies) == 2 and bodies[0]["data"]["content_truncated"]
    assert not bodies[-1]["data"]["content_truncated"]


async def test_recovery_spends_reserved_extract_budget_once(execution, monkeypatch):
    c, _ = execution
    select_fixture_candidates(c)
    lead(c, "p0", OFFICIAL, "西湖官方页面")
    monkeypatch.setattr(get_settings(), "tavily_api_key", "offline-test")
    with c.repository.transaction() as session:
        session.get(TaskRun, c.task_run_id).counters = {"tavily_http": 6}
    requests = []
    def handler(request):
        requests.append(request.url.path)
        return httpx.Response(200, json={"results": [{"url": OFFICIAL, "raw_content": "西湖无需预约。"}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        web_adapter(c).client = client
        result = await ensure_verification_bodies(c)
    assert result["status"] == "OK" and requests == ["/extract"]
    assert c.repository.run(c.task_run_id)["counters"]["tavily_http"] == 7


async def test_recovery_cannot_start_http_after_global_model_budget_is_spent(execution, monkeypatch):
    c, _ = execution
    select_fixture_candidates(c)
    lead(c, "p0", OFFICIAL, "西湖官方页面")
    settings = get_settings()
    monkeypatch.setattr(settings, "tavily_api_key", "offline-test")
    c.repository.record_model_usage(c.task_run_id, c.lease, settings.model_token_budget, 0, settings.model_token_budget)
    requests = []
    def handler(request):
        requests.append(request)
        raise AssertionError("No paid HTTP may start after the global budget is spent")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        web_adapter(c).client = client
        with pytest.raises(ModelRequestBudgetExceeded):
            await ensure_verification_bodies(c)
    assert requests == []
