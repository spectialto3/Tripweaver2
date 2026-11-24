"""Tavily protocol tests use MockTransport only; no paid service is invoked."""
import asyncio
import json

import httpx
import pytest

from app.adapters.tavily import TavilyAdapter


KEY = "tvly-test-secret-only"


async def test_search_uses_bearer_and_returns_only_bounded_untrusted_snippets():
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"results": [
            {"url": "https://tourism.example.com/a", "title": "Title", "content": "页面内容" * 50,
             "raw_content": "not requested", "score": .9, "evidence_status": "VERIFIED"},
            {"url": "https://tourism.example.com/b", "content": "second"},
        ], "answer": "must not enter research facts", "usage": {"credits": 1}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await TavilyAdapter(KEY, client, max_results=1, max_content_chars=20, max_content_bytes=30).search("杭州官方营业时间")
    request = requests[0]
    body = json.loads(request.content)
    assert request.url == "https://api.tavily.com/search"
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert KEY not in request.url.query.decode() and KEY not in request.content.decode()
    assert body["search_depth"] == "basic" and body["auto_parameters"] is False
    assert "include_domains_mode" not in body
    assert not body["include_answer"] and not body["include_raw_content"]
    row = result.data["results"][0]
    assert result.status == "OK" and len(result.data["results"]) == 1
    assert len(row["content"].encode()) <= 30 and row["content_truncated"]
    assert row["evidence_status"] == "UNKNOWN" and row["content_kind"] == "search_snippet"
    assert "raw_content" not in row and "answer" not in result.data
    assert KEY not in result.model_dump_json()


async def test_extract_retains_only_requested_body_and_reports_partial_failures_safely():
    wanted = "https://tourism.example.com/opening"
    failed = "https://tourism.example.com/missing"
    def handler(request):
        body = json.loads(request.content)
        assert body["urls"] == [wanted, failed] and body["format"] == "text"
        return httpx.Response(200, json={"results": [
            {"url": wanted, "raw_content": "场馆营业时间09:00至17:00", "evidence_status": "VERIFIED"},
            {"url": "https://unrequested.example.com/redirected", "raw_content": "wrong authority"},
        ], "failed_results": [{"url": failed, "error": KEY}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await TavilyAdapter(KEY, client).extract([wanted, failed])
    assert result.status == "OK"
    assert [r["url"] for r in result.data["results"]] == [wanted]
    assert result.data["results"][0]["evidence_status"] == "UNKNOWN"
    assert result.data["results"][0]["content_kind"] == "page_body"
    assert result.data["failed_results"][0]["url"] == failed
    assert KEY not in result.model_dump_json()


@pytest.mark.parametrize("status,code", [(401, "AUTH_FAILED"), (403, "AUTH_FAILED"),
    (432, "PLAN_LIMIT"), (433, "PAYG_LIMIT"), (400, "INVALID_REQUEST"), (422, "INVALID_REQUEST")])
async def test_nonretryable_errors_are_classified_without_echoing_provider_body(status, code):
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(status, json={"detail": {"error": f"secret={KEY} and private data"}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await TavilyAdapter(KEY, client).search("query")
    assert result.provider_code == code and not result.retryable and result.attempts == 1
    assert len(requests) == 1 and KEY not in result.model_dump_json()
    assert "private data" not in result.model_dump_json()


@pytest.mark.parametrize("status,code", [(429, "RATE_LIMITED"), (434, "LIVE_FETCH_UNAVAILABLE"), (503, "UPSTREAM_UNAVAILABLE")])
async def test_transient_errors_have_finite_retries_and_consume_every_attempt(monkeypatch, status, code):
    async def no_sleep(_):
        pass
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    calls, budgets = [], []
    def handler(request):
        calls.append(request)
        return httpx.Response(status)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await TavilyAdapter(KEY, client, consume_attempt=lambda: budgets.append(1)).search("query")
    assert result.provider_code == code and result.retryable and result.attempts == 2
    assert len(calls) == len(budgets) == 2


async def test_timeout_is_bounded_and_does_not_persist_exception_details(monkeypatch):
    async def no_sleep(_):
        pass
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    def handler(request):
        raise httpx.ReadTimeout(f"{KEY} sensitive request", request=request)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await TavilyAdapter(KEY, client).extract("https://tourism.example.com/page")
    assert result.provider_code == "TIMEOUT" and result.attempts == 2
    assert KEY not in result.model_dump_json()


async def test_missing_key_and_local_budget_do_not_start_additional_http_requests():
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"results": []})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        absent = await TavilyAdapter("", client).search("query")
        adapter = TavilyAdapter(KEY, client, call_budget=1)
        await adapter.search("first")
        exhausted = await adapter.extract("https://tourism.example.com/page")
    assert absent.provider_code == "NOT_CONFIGURED" and absent.status == "UNKNOWN"
    assert exhausted.provider_code == "BUDGET_EXHAUSTED" and exhausted.attempts == 0
    assert len(calls) == 1


async def test_durable_budget_or_lease_failure_propagates_before_transmitting():
    def handler(_):
        pytest.fail("request must not start after lease/budget rejection")
    def consume():
        raise RuntimeError("lease expired")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RuntimeError, match="lease expired"):
            await TavilyAdapter(KEY, client, consume_attempt=consume).search("query")


@pytest.mark.parametrize("url", ["http://tourism.example.com", "https://127.0.0.1/private", "https://localhost/x",
    "https://10.0.0.1/x", "https://127.1/x", "https://user:password@tourism.example.com", "https://tourism.example.com:8443/x"])
async def test_extract_rejects_private_or_credential_urls_without_http(url):
    def handler(_):
        pytest.fail("unsafe URL must not be sent to Tavily")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await TavilyAdapter(KEY, client).extract(url)
    assert result.provider_code == "INVALID_REQUEST" and result.attempts == 0


async def test_response_size_limit_and_invalid_json_are_not_retried():
    for response, expected in [(httpx.Response(200, content=b"{" + b"x" * 500), "RESPONSE_TOO_LARGE"),
                               (httpx.Response(200, json=["invalid shape"]), "INVALID_RESPONSE")]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
            result = await TavilyAdapter(KEY, client, max_response_bytes=100).search("query")
        assert result.provider_code == expected and result.attempts == 1 and not result.retryable


async def test_search_batch_deduplicates_and_never_auto_extracts():
    requests = []
    def handler(request):
        requests.append(request)
        query = json.loads(request.content)["query"]
        return httpx.Response(200, json={"results": [{"url": f"https://tourism.example.com/{query}", "content": "正文片段" * 20}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = TavilyAdapter(KEY, client, max_queries=2, max_content_chars=30)
        invalid = await adapter.search_many(["a", "b", "c"])
        result = await adapter.search_many(["a", "a", "b"])
    assert invalid.provider_code == "INVALID_REQUEST" and invalid.attempts == 0
    assert len(requests) == 2 and all(request.url.path == "/search" for request in requests)
    assert result.attempts == 2
    assert sum(len(r["content"]) for r in result.data["results"]) <= 30


async def test_unrequested_redirect_and_provider_claim_never_become_verified():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": [
        {"url": "https://another.example.com", "raw_content": "official", "status": "VERIFIED"}]}))) as client:
        result = await TavilyAdapter(KEY, client).extract("https://tourism.example.com")
    assert result.status == "UNKNOWN" and not result.data["results"]
    assert "VERIFIED" not in result.model_dump_json()


async def test_batch_stops_on_account_wide_quota_failure():
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(432)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await TavilyAdapter(KEY, client).search_many(["query one", "query two"])
    assert len(calls) == 1 and result.attempts == 1
    assert result.provider_code == "PLAN_LIMIT" and result.status == "ERROR"


async def test_search_can_prefer_an_authorized_concrete_domain_without_excluding_other_sources():
    bodies = []
    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"results": [{"url": "https://travel.example.com/page", "content": "third party lead"}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = TavilyAdapter(KEY, client)
        result = await adapter.search("杭州营业时间", include_domains=["hangzhou.gov.cn"], include_domains_mode="prefer")
        invalid = await adapter.search("杭州", include_domains_mode="anything")
    assert result.status == "OK" and bodies[0]["include_domains_mode"] == "prefer"
    assert bodies[0]["include_domains"] == ["hangzhou.gov.cn"]
    assert result.data["results"][0]["evidence_status"] == "UNKNOWN"
    assert invalid.provider_code == "INVALID_REQUEST" and len(bodies) == 1


async def test_search_omits_domain_mode_when_no_domains_and_defaults_to_restrict_with_domains():
    bodies = []
    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"results": []})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = TavilyAdapter(KEY, client)
        await adapter.search("杭州", include_domains_mode="prefer")
        await adapter.search("杭州", include_domains=["hangzhou.gov.cn"])
    assert "include_domains_mode" not in bodies[0] and "include_domains" not in bodies[0]
    assert bodies[1]["include_domains_mode"] == "restrict"


async def test_extract_root_url_canonicalization_preserves_same_requested_page():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={
        "results": [{"url": "https://TOURISM.example.com", "raw_content": "same requested root page"}]}))) as client:
        result = await TavilyAdapter(KEY, client).extract("https://tourism.example.com/#guide")
    assert result.status == "OK"
    assert result.data["results"][0]["url"] == "https://tourism.example.com/"


async def test_batch_extract_preserves_each_complete_page_instead_of_sharing_first_page_allowance():
    urls = ["https://travel.example.gov.cn/page-" + str(i) for i in range(3)]
    originals = {url: "完整原始正文" * 1333 for url in urls}
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"results": [{"url": url, "raw_content": content} for url, content in originals.items()]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await TavilyAdapter(KEY, client).extract(urls)
    assert len(calls) == 1 and result.data["failed_results"] == []
    assert {row["url"]: row["raw_content"] for row in result.data["results"]} == originals
    assert all(not row["content_truncated"] and row["evidence_status"] == "UNKNOWN" for row in result.data["results"])


async def test_each_extracted_page_still_has_its_own_character_and_utf8_byte_ceiling():
    urls = ["https://travel.example.gov.cn/page-" + str(i) for i in range(3)]
    response = httpx.Response(200, json={"results": [{"url": url, "raw_content": "原始正文" * 100} for url in urls]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
        result = await TavilyAdapter(KEY, client, max_content_chars=100, max_content_bytes=200).extract(urls)
    assert len(result.data["results"]) == 3 and result.data["failed_results"] == []
    assert all(len(row["raw_content"]) <= 100 and len(row["raw_content"].encode("utf-8")) <= 200
               and row["content_truncated"] for row in result.data["results"])


async def test_independent_page_limits_do_not_bypass_whole_extract_http_response_ceiling():
    urls = ["https://travel.example.gov.cn/page-" + str(i) for i in range(3)]
    response = httpx.Response(200, json={"results": [{"url": url, "raw_content": "原始正文" * 500} for url in urls]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
        result = await TavilyAdapter(KEY, client, max_response_bytes=1000).extract(urls)
    assert result.provider_code == "RESPONSE_TOO_LARGE" and result.attempts == 1
