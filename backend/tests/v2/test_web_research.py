"""Search and extraction are discovery; only verified original claims become facts."""
from datetime import timedelta
import json

from agents.tool_context import ToolContext
import httpx
import pytest

from app.contracts.trips import ToolResult, utcnow
from app.domain.sources import authority, public_https_url
from app.tools.travel import verify_public_fact_impl
from app.tools.web_research import read_source_page, read_source_pages, search_official_pages


OFFICIAL = "https://travel.example.gov.cn/west-lake"
SECOND = "https://travel.example.gov.cn/restaurant"
THIRD = "https://travel.example.gov.cn/museum"


class Retrieval:
    def __init__(self, content=None, *, status="OK", truncated=False):
        self.content = content or {}
        self.status = status
        self.truncated = truncated
        self.search_calls, self.extract_calls = [], []

    def result(self, operation, rows):
        now = utcnow()
        return ToolResult(status=self.status, source="https://api.tavily.com/" + operation,
                          observed_at=now, expires_at=now + timedelta(hours=1), data={"results": rows},
                          error="provider failed" if self.status != "OK" else None)

    async def search(self, query, **kwargs):
        self.search_calls.append((query, kwargs))
        return self.result("search", [{"url": OFFICIAL, "title": "官方页面", "content": "西湖无需预约。"}])

    async def extract(self, urls):
        urls = [urls] if isinstance(urls, str) else urls
        self.extract_calls.append(list(urls))
        return self.result("extract", [{"url": url, "raw_content": self.content.get(url, "西湖无需预约。"),
                                        "content_truncated": self.truncated} for url in urls])


async def invoke(tool, context, args):
    raw = json.dumps(args, ensure_ascii=False)
    result = await tool.on_invoke_tool(ToolContext(context=context, tool_name=tool.name,
                                                  tool_call_id="test", tool_arguments=raw), raw)
    return json.loads(result) if isinstance(result, str) else result


@pytest.fixture
def official_policy(monkeypatch):
    from app.config import get_settings
    settings = get_settings()
    monkeypatch.setattr(settings, "verified_source_domains", "")
    monkeypatch.setattr(settings, "auto_trust_government_sources", True)
    return settings


async def test_search_snippets_never_create_verified_facts(execution, official_policy, monkeypatch):
    c, _ = execution
    c.tavily = Retrieval()
    before = set(c.evidence())
    result = await invoke(search_official_pages, c, {"query": "西湖预约规则", "place_id": "p0"})
    assert result["status"] == "OK" and result["results"][0]["trusted_domain"]
    assert result["evidence_status"] == "UNKNOWN"
    assert set(c.evidence()) == before
    observations = c.repository.observations(c.trip_id)
    search = next(row["payload"] for row in observations if row["payload"].get("operation") == "web_search")
    assert not search.get("facts")
    # A trusted-domain search snippet is insufficient if the actual page lacks it.
    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<p>西湖一般介绍，未提供预约规则。</p>"))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    proof = await verify_public_fact_impl(c, "p0", OFFICIAL, "reservation", "西湖无需预约。", json.dumps({"required": False}))
    assert proof["status"] == "UNKNOWN" and not proof["facts"]
    assert c.tavily.extract_calls == []


async def test_batch_read_caches_each_body_without_certifying(execution, official_policy):
    c, _ = execution
    c.tavily = Retrieval({OFFICIAL: "西湖无需预约。", SECOND: "午餐餐厅营业介绍。"})
    before = set(c.evidence())
    result = await invoke(read_source_pages, c, {"source_urls": [OFFICIAL, SECOND]})
    assert result["status"] == "OK" and len(result["pages"]) == 2
    assert result["evidence_status"] == "UNKNOWN" and set(c.evidence()) == before
    cached = await invoke(read_source_page, c, {"source_url": OFFICIAL + "#reservation"})
    assert cached["status"] == "OK" and cached["cache_hit"]
    assert cached["content"] == "西湖无需预约。"
    assert c.tavily.extract_calls == [[OFFICIAL, SECOND]]


async def test_repeat_and_mixed_batch_only_fetch_uncached_pages(execution, official_policy):
    c, _ = execution
    c.tavily = Retrieval()
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL, SECOND]})
    await invoke(read_source_pages, c, {"source_urls": [SECOND, OFFICIAL]})
    mixed = await invoke(read_source_pages, c, {"source_urls": [SECOND, THIRD]})
    assert mixed["status"] == "OK"
    assert c.tavily.extract_calls == [[OFFICIAL, SECOND], [THIRD]]


async def test_third_party_extraction_never_certifies(execution, official_policy, monkeypatch):
    c, _ = execution
    url = "https://reviews.example.com/west-lake"
    c.tavily = Retrieval({url: "西湖无需预约。"})
    read = await invoke(read_source_page, c, {"source_url": url})
    assert read["status"] == "OK" and not read["trusted_domain"] and read["evidence_status"] == "UNKNOWN"
    before = set(c.evidence())
    def forbidden(*args, **kwargs):
        raise AssertionError("Untrusted URL must not be fetched by verification")
    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    proof = await verify_public_fact_impl(c, "p0", url, "reservation", "西湖无需预约。", json.dumps({"required": False}))
    assert proof["status"] == "UNKNOWN" and proof["provider_code"] == "SOURCE_REQUIRES_APPROVAL"
    assert not proof["facts"] and set(c.evidence()) == before


async def test_official_body_can_verify_rule_using_cached_original(execution, official_policy, monkeypatch):
    c, _ = execution
    c.tavily = Retrieval({OFFICIAL: "西湖无需预约。"})
    await invoke(read_source_page, c, {"source_url": OFFICIAL})
    def forbidden(*args, **kwargs):
        raise AssertionError("Valid original body is already cached")
    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    proof = await verify_public_fact_impl(c, "p0", OFFICIAL, "reservation", "西湖无需预约。", json.dumps({"required": False}))
    assert proof["status"] == "OK"
    fact = proof["facts"][0]
    assert fact["payload"]["evidence_type"] == "rule" and fact["payload"]["required"] is False
    assert fact["source_url"] == OFFICIAL
    assert "available" not in fact["payload"] and "confirmed" not in fact["payload"]
    assert c.repository.observations(c.trip_id)[-1]["payload"]["data"]["retrieval_method"] == "tavily_extract"


@pytest.mark.parametrize("url", [
    "http://travel.example.gov.cn/west-lake", "https://localhost/a", "https://127.0.0.1/a",
    "https://127.1/a", "https://0177.0.0.1/a", "https://0x7f.0.0.1/a",
    "https://[::1]/a", "https://user:password@travel.example.gov.cn/a",
    "https://travel.example.gov.cn/a?api_key=secret", "https://travel.example.gov.cn/a\r\nInjected",
    "https://travel.example.gov.cn/a?apikey=secret", "https://travel.example.gov.cn/a?apiKey=secret",
    "https://travel.example.gov.cn/a?x-api-key=secret",
])
async def test_invalid_urls_never_reach_retrieval(execution, official_policy, url):
    c, _ = execution
    c.tavily = Retrieval()
    assert public_https_url(url) is None
    before = set(c.evidence())
    result = await invoke(read_source_page, c, {"source_url": url})
    assert result["status"] == "UNKNOWN"
    assert c.tavily.extract_calls == [] and set(c.evidence()) == before


async def test_provider_error_and_empty_body_are_not_cached_as_success(execution, official_policy):
    c, _ = execution
    c.tavily = Retrieval(status="ERROR")
    result = await invoke(read_source_page, c, {"source_url": OFFICIAL})
    assert result["status"] != "OK"
    c.tavily = Retrieval({SECOND: "  "})
    batch = await invoke(read_source_pages, c, {"source_urls": [SECOND]})
    assert batch["status"] == "UNKNOWN" and not batch["pages"]
    assert not any(row["payload"].get("operation") == "web_extract" and row["payload"].get("status") == "OK"
                   for row in c.repository.observations(c.trip_id))


async def test_truncated_page_cannot_certify_unqualified_rule(execution, official_policy, monkeypatch):
    c, _ = execution
    c.tavily = Retrieval({OFFICIAL: "西湖无需预约。"}, truncated=True)
    await invoke(read_source_page, c, {"source_url": OFFICIAL})
    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(403))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    proof = await verify_public_fact_impl(c, "p0", OFFICIAL, "reservation", "西湖无需预约。", json.dumps({"required": False}))
    assert proof["status"] == "UNKNOWN" and not proof["facts"]


async def test_direct_verification_stops_reading_oversized_body(execution, official_policy, monkeypatch):
    c, _ = execution
    c.tavily = Retrieval()
    chunks = []

    class Oversized(httpx.AsyncByteStream):
        async def __aiter__(self):
            for index in range(20):
                chunks.append(index)
                yield ("西湖无需预约。".encode() if index == 0 else b"") + b"x" * 512000

    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=Oversized(), headers={"content-type": "text/html"}))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    proof = await verify_public_fact_impl(c, "p0", OFFICIAL, "reservation", "西湖无需预约。", json.dumps({"required": False}))
    assert proof["status"] == "UNKNOWN" and not proof["facts"]
    assert len(chunks) < 20


def test_government_auto_trust_is_explicitly_switchable(official_policy, monkeypatch):
    assert authority(OFFICIAL, official_policy)["trusted"]
    monkeypatch.setattr(official_policy, "auto_trust_government_sources", False)
    assert not authority(OFFICIAL, official_policy)["trusted"]
    monkeypatch.setattr(official_policy, "verified_source_domains", "travel.example.gov.cn")
    assert authority(OFFICIAL, official_policy)["trusted"]
    assert not authority("https://travel.example.gov.cn.attacker.example.com/a", official_policy)["trusted"]
