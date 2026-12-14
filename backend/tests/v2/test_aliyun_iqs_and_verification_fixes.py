"""Tests for Aliyun IQS retrieval adapter and verification pipeline fixes."""
from datetime import timedelta
import json

import httpx
import pytest

from app.adapters.aliyun_iqs import AliyunIQSAdapter
from app.agents.v2.runtime import ResearchHooks, VerificationCollectionEnded
from app.config import get_settings
from app.contracts.trips import HardConstraint, Place, ToolResult, utcnow
from app.domain.gaps import resolve_plan_gaps
from app.domain.itinerary_quality import assess_quality
from app.domain.services import ValidationEngine
from app.domain.source_catalog import official_domain_hints
from app.domain.sources import mentions_other_entity
from app.persistence.models import TaskRun
from app.tools.travel import verify_public_fact_impl
from app.tools.web_research import cached_source, read_source_pages, search_official_pages, web_adapter
from tests.v2.test_web_research import OFFICIAL, invoke


async def test_iqs_unified_search_normalizes_maintext_and_domains():
    captured = []

    def handle(request):
        captured.append((request.url.path, request.headers.get("authorization"), json.loads(request.content)))
        return httpx.Response(200, json={
            "requestId": "req-iqs-001",
            "pageItems": [
                {
                    "title": "青岛德国总督楼旧址博物馆开放公告",
                    "link": "https://whlyj.qingdao.gov.cn/art/2026/museum.html",
                    "snippet": "开放时间09:00-17:00，周一闭馆。",
                    "mainText": "青岛德国总督楼旧址博物馆开放时间09:00-17:00，周一闭馆，需实名预约。",
                    "rerankScore": 0.92,
                    "publishedTime": "2026-12-01",
                },
                {
                    "title": "本地宝攻略",
                    "link": "https://m.qd.bendibao.com/tour/123.shtm",
                    "snippet": "第三方攻略摘要",
                    "mainText": "第三方正文",
                },
            ],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        adapter = AliyunIQSAdapter("iqs-secret-key", client=client)
        result = await adapter.search(
            "青岛德国总督楼旧址博物馆 开放时间",
            include_domains=["whlyj.qingdao.gov.cn"],
            include_domains_mode="prefer",
        )

    assert result.status == "OK"
    assert captured[0][0] == "/search/unified"
    assert captured[0][1] == "Bearer iqs-secret-key"
    assert captured[0][2]["engineType"] == "CNAuto"
    assert captured[0][2]["contents"]["mainText"] is True
    assert captured[0][2]["advancedParams"]["includeSites"] == "whlyj.qingdao.gov.cn,gov.cn"
    rows = result.data["results"]
    assert len(rows) == 2
    assert rows[0]["url"] == "https://whlyj.qingdao.gov.cn/art/2026/museum.html"
    assert "09:00-17:00" in rows[0]["raw_content"]
    assert rows[0]["raw_content_truncated"] is False
    assert rows[0]["score"] == 0.92


async def test_iqs_prefer_mode_falls_back_when_scoped_search_empty():
    payloads = []

    def handle(request):
        body = json.loads(request.content)
        payloads.append(body)
        if "includeSites" in body.get("advancedParams", {}):
            return httpx.Response(200, json={"pageItems": []})
        return httpx.Response(200, json={
            "pageItems": [{
                "title": "官网",
                "link": "https://www.tsingtaomuseum.com/hours",
                "snippet": "开放时间 08:30-17:30",
                "mainText": "青岛啤酒博物馆开放时间 08:30-17:30",
            }],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        adapter = AliyunIQSAdapter("iqs-secret-key", client=client)
        result = await adapter.search("青岛啤酒博物馆 开放时间", include_domains_mode="prefer")

    assert result.status == "OK"
    assert len(payloads) == 2
    assert payloads[0]["advancedParams"]["includeSites"] == "gov.cn"
    assert "includeSites" not in payloads[1]["advancedParams"]


async def test_iqs_readpage_upgrades_from_basic_to_scrape():
    paths = []

    def handle(request):
        paths.append(request.url.path)
        if request.url.path == "/readpage/basic":
            return httpx.Response(200, json={"data": {"text": ""}})
        return httpx.Response(200, json={"data": {"text": "浙江省博物馆孤山馆区开放时间09:00-17:00。"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        adapter = AliyunIQSAdapter("iqs-secret-key", client=client, readpage_mode="basic_then_scrape")
        result = await adapter.extract([OFFICIAL])

    assert result.status == "OK"
    assert paths == ["/readpage/basic", "/readpage/basic", "/readpage/scrape"]
    row = result.data["results"][0]
    assert row["method"] == "iqs_readpage_scrape"
    assert "浙江省博物馆孤山馆区" in row["raw_content"]


async def test_iqs_canonicalizes_http_gov_cn_search_results_and_readpage():
    fetched_urls = []

    def handle(request):
        body = json.loads(request.content)
        if request.url.path == "/search/unified":
            return httpx.Response(200, json={
                "pageItems": [
                    {
                        "title": "青岛德国总督楼旧址博物馆",
                        "link": "http://whlyj.qingdao.gov.cn/wlzy/bwzg/museum.shtml",
                        "snippet": "开放时间09:00-17:00",
                        "mainText": "青岛德国总督楼旧址博物馆开放时间09:00-17:00。",
                    },
                    {
                        "title": "普通HTTP非政府站点应丢弃",
                        "link": "http://example.com/guide.html",
                        "snippet": "第三方",
                    },
                ],
            })
        fetched_urls.append(body["url"])
        if body["url"].startswith("https://"):
            return httpx.Response(200, json={"data": {"text": ""}})
        return httpx.Response(200, json={"data": {"text": "青岛德国总督楼旧址博物馆开放时间09:00-17:00。"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        adapter = AliyunIQSAdapter("iqs-secret-key", client=client, readpage_mode="basic")
        searched = await adapter.search("青岛德国总督楼旧址博物馆 开放时间", include_domains=["whlyj.qingdao.gov.cn"])
        assert searched.status == "OK"
        assert [r["url"] for r in searched.data["results"]] == ["https://whlyj.qingdao.gov.cn/wlzy/bwzg/museum.shtml"]

        extracted = await adapter.extract(["https://whlyj.qingdao.gov.cn/wlzy/bwzg/museum.shtml"])
        assert extracted.status == "OK"
        assert extracted.data["results"][0]["url"] == "https://whlyj.qingdao.gov.cn/wlzy/bwzg/museum.shtml"
        assert fetched_urls == [
            "https://whlyj.qingdao.gov.cn/wlzy/bwzg/museum.shtml",
            "http://whlyj.qingdao.gov.cn/wlzy/bwzg/museum.shtml",
        ]


def test_settings_web_provider_resolution(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "web_search_provider", "auto")
    monkeypatch.setattr(settings, "aliyun_iqs_api_key", "iqs-key")
    monkeypatch.setattr(settings, "tavily_api_key", "tavily-key")
    assert settings.resolved_web_search_provider() == "aliyun_iqs"
    assert settings.has_web_search_provider() is True

    monkeypatch.setattr(settings, "web_search_provider", "tavily")
    assert settings.resolved_web_search_provider() == "tavily"

    monkeypatch.setattr(settings, "web_search_provider", "auto")
    monkeypatch.setattr(settings, "aliyun_iqs_api_key", "")
    assert settings.resolved_web_search_provider() == "tavily"

    monkeypatch.setattr(settings, "tavily_api_key", "")
    assert settings.resolved_web_search_provider() is None
    assert settings.has_web_search_provider() is False


def test_expanded_city_catalog_matches_major_cities_without_guessing_unknown(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "auto_trust_government_sources", True)
    monkeypatch.setattr(settings, "verified_source_domains", "")
    assert "whlyj.qingdao.gov.cn" in official_domain_hints("青岛", settings)
    assert "whlyj.qingdao.gov.cn" in official_domain_hints("山东省青岛市", settings)
    assert "wlj.nanjing.gov.cn" in official_domain_hints("南京市", settings)
    assert "whlyj.beijing.gov.cn" in official_domain_hints("北京", settings)
    assert official_domain_hints("尚未配置的城市", settings) == []


async def test_search_caches_inline_trusted_maintext_and_blocks_untrusted_batch_reads(execution, monkeypatch):
    c, _ = execution
    settings = get_settings()
    monkeypatch.setattr(settings, "auto_trust_government_sources", True)
    monkeypatch.setattr(settings, "verified_source_domains", "")
    monkeypatch.setattr(settings, "web_search_provider", "aliyun_iqs")
    monkeypatch.setattr(settings, "aliyun_iqs_api_key", "iqs-test-key")

    untrusted_url = "https://m.qd.bendibao.com/tour/64977.shtm"
    calls = []

    def handle(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={
            "pageItems": [
                {
                    "title": "西湖景区官方公告",
                    "link": OFFICIAL,
                    "snippet": "西湖无需预约。",
                    "mainText": "西湖无需预约。",
                },
                {
                    "title": "本地宝",
                    "link": untrusted_url,
                    "snippet": "第三方攻略",
                    "mainText": "第三方攻略正文",
                },
            ],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        adapter = web_adapter(c)
        assert isinstance(adapter, AliyunIQSAdapter)
        adapter.client = client
        res = await invoke(search_official_pages, c, {"query": "西湖预约", "place_id": "p0"})
        assert res["status"] == "OK"
        assert res["results"][0]["body_cached"] is True
        assert res["results"][1]["body_cached"] is False
        assert cached_source(c, OFFICIAL)["method"] == "iqs_search_maintext"
        assert cached_source(c, untrusted_url) is None

        # During verification collection, untrusted URLs must be skipped without any HTTP call.
        c.verification_collecting = True
        blocked = await invoke(read_source_pages, c, {"source_urls": [untrusted_url]})
        assert blocked["status"] == "UNKNOWN"
        assert blocked["provider_code"] == "SOURCE_REQUIRES_APPROVAL"
        assert calls == ["/search/unified"]


async def test_search_reserve_strikes_end_verification_collection(execution, monkeypatch):
    c, _ = execution
    settings = get_settings()
    monkeypatch.setattr(settings, "tavily_call_budget", 8)
    monkeypatch.setattr(settings, "tavily_extract_reserve", 2)
    c.research_phase = "VERIFY"
    c.verification_collecting = True
    c.search_reserve_strikes = 0
    with c.repository.transaction() as session:
        session.get(TaskRun, c.task_run_id).counters = {"tavily_http": 6}

    first = await invoke(search_official_pages, c, {"query": "西湖开放时间", "place_id": "p0"})
    second = await invoke(search_official_pages, c, {"query": "西湖预约", "place_id": "p0"})
    assert first["provider_code"] == "EXTRACTION_RESERVED"
    assert second["provider_code"] == "EXTRACTION_RESERVED"
    assert c.search_reserve_strikes == 2

    hooks = ResearchHooks(c)
    with pytest.raises(VerificationCollectionEnded):
        await hooks.on_llm_start(None, None, "", [])


async def test_parent_scenic_containment_allows_lingyin_official_announcement(execution, monkeypatch):
    c, _ = execution
    settings = get_settings()
    monkeypatch.setattr(settings, "auto_trust_government_sources", True)
    monkeypatch.setattr(settings, "verified_source_domains", "")

    lingyin = Place(id="B023B02842", name="灵隐寺", address="杭州市西湖区", longitude=120.10, latitude=30.24, category="风景名胜;寺庙", evidence_ids=[])
    monkeypatch.setattr(c, "places", lambda: {**c.projection.places(), lingyin.id: lingyin})

    url = "https://westlake.hangzhou.gov.cn/col/col1639430/art/2025/lingyin.html"
    body = (
        "答：自2025年12月1日起，灵隐飞来峰景区（含灵隐寺、永福寺、韬光寺）实行免票政策。"
        "灵隐飞来峰景区将实行“实名预约、分时游览”的预约制度，只需要预约一次，预约成功后，"
        "便可以出入飞来峰景区和灵隐寺，无需分开预约。游客可通过支付宝或微信小程序至少提前1天预约。"
    )
    now = utcnow()
    c.save("web_extract", url, ToolResult(
        status="OK", source=url, observed_at=now, expires_at=now + timedelta(hours=1),
        data={"url": url, "source_id": "web-lingyin", "content": body, "method": "iqs_readpage_basic",
              "content_truncated": False, "trusted_domain": True},
    ))

    assert not mentions_other_entity(lingyin, body)

    # Unrelated venue outside the inclusion list must still be rejected!
    unsafe = "灵隐飞来峰景区（含灵隐寺、永福寺、韬光寺）实行免票政策，西溪湿地公园需单独购票。"
    assert mentions_other_entity(lingyin, unsafe)
    assert mentions_other_entity(lingyin, "灵隐寺开放时间07:00-18:00，隔壁西溪湿地公园08:00-17:30。")

    cost_quote = "答：自2025年12月1日起，灵隐飞来峰景区（含灵隐寺、永福寺、韬光寺）实行免票政策。"
    cost_res = await verify_public_fact_impl(
        c, lingyin.id, url, "cost", cost_quote,
        json.dumps({"category": "activity", "basis": "person", "lower": 0, "upper": 0, "currency": "CNY"}),
    )
    assert cost_res["status"] == "OK" and cost_res["facts"]

    res_quote = (
        "答：自2025年12月1日起，灵隐飞来峰景区（含灵隐寺、永福寺、韬光寺）实行免票政策。"
        "灵隐飞来峰景区将实行“实名预约、分时游览”的预约制度，只需要预约一次，预约成功后，"
        "便可以出入飞来峰景区和灵隐寺，无需分开预约。游客可通过支付宝或微信小程序至少提前1天预约。"
    )
    res_proof = await verify_public_fact_impl(
        c, lingyin.id, url, "reservation", res_quote,
        json.dumps({"evidence_type": "rule", "required": True, "channels": ["支付宝", "微信小程序"],
                    "scope": "from_date", "applicable_from": "2025-12-01"}),
    )
    assert res_proof["status"] == "OK" and res_proof["facts"]


def test_unselected_named_venue_prose_does_not_broadcast_to_adopted_places(sample):
    req, plan, report, facts = sample
    report.missing_facts = [
        "青岛啤酒博物馆“暂停开放”状态在2026年12月是否已恢复开放，以及是否需预约。",
        "江南贡院（科举博物馆）本次未取得独立可用地点候选，如需纳入需另行补查。",
    ]
    res = resolve_plan_gaps(plan, [report], facts)
    unselected_unresolved = [
        g for g in res.unresolved
        if "青岛啤酒博物馆" in g.message or "江南贡院" in g.message
    ]
    assert unselected_unresolved == []
    assert any("青岛啤酒博物馆" in g.message for g in res.irrelevant)
    assert any("江南贡院" in g.message for g in res.irrelevant)


def test_ordinary_meal_hours_do_not_block_validation_and_emit_quality_tip(sample):
    req, plan, report, facts = sample
    for key in list(facts):
        if facts[key].field == "opening_hours" and facts[key].entity_id == "p1":
            del facts[key]

    validation = ValidationEngine().validate(plan, req, [report], facts)
    assert not any(issue.rule == "opening_hours" and "a1" in issue.activity_ids for issue in validation.issues)

    # Abstract preferences should not emit noisy preference_review while unverified meals emit meal_hours_reference.
    plan.requirements.preferences = ["想要多元化一点", "轻松"]
    q = assess_quality(plan, [report], facts)
    rules = {item["rule"] for item in q["issues"]}
    assert "preference_review" not in rules
    assert "meal_hours_reference" in rules

    # Explicit user hard constraint requiring meal opening hours must still enforce opening_hours UNKNOWN.
    req.hard_constraints.append(HardConstraint(id="hc-meal-hours", kind="other", value="必须核实所有餐厅的营业时间"))
    plan.requirements = req
    strict_validation = ValidationEngine().validate(plan, req, [report], facts)
    assert any(issue.rule == "opening_hours" and "a1" in issue.activity_ids for issue in strict_validation.issues)
