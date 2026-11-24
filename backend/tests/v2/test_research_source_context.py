"""Chosen identities, actual facts and source work survive compact handovers."""
from copy import deepcopy
from datetime import timedelta
import json

import httpx
import pytest

from app.adapters.tavily import TavilyAdapter
from app.application.research_context import build_research_context, build_verification_input, compact_research_report, source_pipeline
from app.agents.v2.runtime import SDKRuntime
from app.config import get_settings
from app.contracts.trips import CandidateChoice, CandidateCoverage, Fact, Place, ResearchSelection, ToolResult, utcnow
from app.domain.source_catalog import official_domain_hints
from app.persistence.models import TaskRun
from app.tools.presenters import bound_model_result
from app.tools.travel import load_research_report, poi_payload, search_pois, verify_public_fact_impl
from app.tools.web_research import read_source_pages, search_official_pages, web_adapter
from tests.v2.test_web_research import Retrieval, OFFICIAL, invoke


@pytest.fixture(autouse=True)
def source_policy(monkeypatch):
    monkeypatch.setattr(get_settings(), "auto_trust_government_sources", True)
    monkeypatch.setattr(get_settings(), "verified_source_domains", "")


def test_catalog_is_program_owned_and_unknown_cities_are_not_guessed():
    assert official_domain_hints("杭州", get_settings()) == ["wgly.hangzhou.gov.cn", "westlake.hangzhou.gov.cn"]
    assert official_domain_hints("浙江省杭州市", get_settings()) == ["wgly.hangzhou.gov.cn", "westlake.hangzhou.gov.cn"]
    assert official_domain_hints("尚未配置的城市", get_settings()) == []


async def test_search_automatically_uses_city_catalog_and_cache_is_domain_scoped(execution, monkeypatch):
    c, _ = execution
    c.tavily = Retrieval()
    first = await invoke(search_official_pages, c, {"query": "西湖预约规则", "place_id": "p0"})
    assert first["searched_domains"] == ["wgly.hangzhou.gov.cn", "westlake.hangzhou.gov.cn"]
    assert c.tavily.search_calls[0][1]["include_domains"] == first["searched_domains"]
    assert c.tavily.search_calls[0][1]["include_domains_mode"] == "prefer"
    repeated = await invoke(search_official_pages, c, {"query": "西湖预约规则", "place_id": "p0"})
    assert repeated["cache_hit"] and len(c.tavily.search_calls) == 1
    monkeypatch.setattr(get_settings(), "verified_source_domains", "museum.example.com")
    changed = await invoke(search_official_pages, c, {"query": "西湖预约规则", "place_id": "p0"})
    assert not changed["cache_hit"] and len(c.tavily.search_calls) == 2
    assert "museum.example.com" in changed["searched_domains"]


@pytest.mark.parametrize("domains", [None, []])
async def test_automatic_source_hints_prefer_instead_of_excluding_provincial_sources(execution, domains):
    c, _ = execution
    c.tavily = Retrieval()
    result = await invoke(search_official_pages, c, {"query": "西湖开放预约", "place_id": "p0", "domains": domains})
    assert result["include_domains_mode"] == "prefer"
    assert c.tavily.search_calls[0][1] == {"include_domains": ["wgly.hangzhou.gov.cn", "westlake.hangzhou.gov.cn"], "include_domains_mode": "prefer"}


async def test_explicit_domains_restrict_only_requested_sites_and_mode_is_part_of_cache(execution):
    c, _ = execution
    c.tavily = Retrieval()
    query = "西湖营业时间"
    automatic = await invoke(search_official_pages, c, {"query": query, "place_id": "p0"})
    restricted = await invoke(search_official_pages, c, {"query": query, "place_id": "p0", "domains": automatic["searched_domains"]})
    assert not restricted["cache_hit"] and len(c.tavily.search_calls) == 2
    assert restricted["include_domains_mode"] == "restrict"
    repeat = await invoke(search_official_pages, c, {"query": query, "place_id": "p0", "domains": automatic["searched_domains"]})
    assert repeat["cache_hit"] and len(c.tavily.search_calls) == 2
    explicit = await invoke(search_official_pages, c, {"query": query, "place_id": "p0", "domains": ["zj.gov.cn"]})
    assert explicit["searched_domains"] == ["zj.gov.cn"]
    assert c.tavily.search_calls[-1][1] == {"include_domains": ["zj.gov.cn"], "include_domains_mode": "restrict"}


async def test_administrative_directory_is_visible_as_unrelated_clue_not_verified_fact(execution):
    c, _ = execution
    select_fixture_candidates(c)
    class AdministrativeResults(Retrieval):
        async def search(self, query, **kwargs):
            self.search_calls.append((query, kwargs))
            return self.result("search", [{"url": OFFICIAL, "title": "行政规范性文件清理结果目录",
                                           "content": "西湖有关文件废止及继续有效目录。"},
                                          {"url": "https://unapproved.example.com/travel", "title": "西湖开放时间攻略", "content": "旅游攻略推荐"}])
    c.tavily = AdministrativeResults()
    before = set(c.evidence())
    result = await invoke(search_official_pages, c, {"query": "西湖开放预约", "place_id": "p0"})
    directory, guide = result["results"]
    assert directory["trusted_domain"] and directory["operating_topic_relevance"]["status"] == "UNRELATED_ADMIN_CATALOG"
    assert directory["operating_topic_relevance"]["evidence_status"] == "UNKNOWN"
    assert not guide["trusted_domain"] and guide["operating_topic_relevance"]["status"] == "FIELD_CLUES_PRESENT"
    assert result["evidence_status"] == "UNKNOWN" and set(c.evidence()) == before
    pipeline = build_research_context(c)["source_pipeline"]["p0"]
    assert pipeline["pages"][0]["operating_topic_relevance"]["status"] == "UNRELATED_ADMIN_CATALOG"


async def test_search_reserve_leaves_extraction_callable(execution, monkeypatch):
    c, _ = execution
    settings = get_settings()
    monkeypatch.setattr(settings, "tavily_api_key", "offline-test")
    monkeypatch.setattr(settings, "tavily_call_budget", 8)
    monkeypatch.setattr(settings, "tavily_extract_reserve", 2)
    calls = []

    def handle(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"results": [{"url": OFFICIAL, "raw_content": "西湖无需预约。"}]})

    with c.repository.transaction() as session:
        session.get(TaskRun, c.task_run_id).counters = {"tavily_http": 6}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        adapter = web_adapter(c)
        adapter.client = client
        blocked = await invoke(search_official_pages, c, {"query": "西湖开放时间", "place_id": "p0"})
        assert blocked["provider_code"] == "EXTRACTION_RESERVED" and calls == []
        read = await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    assert read["status"] == "OK" and calls == ["/extract"]
    assert c.repository.run(c.task_run_id)["counters"]["tavily_http"] == 7


async def test_adapter_checks_reserved_attempt_before_each_retry_without_spending_it():
    requests, checked = [], []
    def allowed(operation):
        checked.append(operation)
        return len(checked) == 1
    def handle(request):
        requests.append(request)
        return httpx.Response(429)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        result = await TavilyAdapter("offline-test", client, attempt_allowed=allowed).search("西湖")
    assert len(requests) == 1 and checked == ["search", "search"]
    assert result.provider_code == "BUDGET_EXHAUSTED" and result.attempts == 1


def test_selected_places_outside_discovery_page_survive_handover(execution):
    c, _ = execution
    now = utcnow()
    pois = [{"id": "extra-" + str(i), "name": "杭州公园" + str(i), "location": "120.1,30.2",
             "address": "杭州市测试区域", "type": "风景名胜", "typecode": "110200"} for i in range(20)]
    result = ToolResult(status="OK", source="https://restapi.amap.com", observed_at=now,
                        expires_at=now + timedelta(hours=1), data={"pois": pois})
    facts, places = poi_payload(c, result)
    c.save("search_poi", ["杭州", "公园", "activity"], result, facts, places)
    selection = ResearchSelection(candidates=[CandidateChoice(place_id="extra-19", reason="选择最后一页的合适地点"),
                                              CandidateChoice(place_id="p1", reason="午餐候选"),
                                              CandidateChoice(place_id="p2", reason="住宿候选")],
        coverage=[CandidateCoverage(category=role, status="SUFFICIENT", reason="满足本场景需要") for role in ("activity", "meal", "hotel")],
        rationale="不以候选分页大小限制实际选择")
    c.record_selection(selection)
    context = build_research_context(c)
    assert {p["id"] for p in context["selected_places"]} == {"extra-19", "p1", "p2"}
    chosen = next(p for p in context["selected_places"] if p["id"] == "extra-19")
    assert chosen["name"] == "杭州公园19" and chosen["address"] == "杭州市测试区域"
    assert chosen["reason"] == "选择最后一页的合适地点" and chosen["poi_identity_verified"]
    assert not chosen["operating_facts_verified"]
    assert context["fact_counts"]["poi"] == 3


def test_unselected_assessment_index_covers_required_roles_after_many_activities(execution):
    c, _ = execution
    now = utcnow()
    pois = [{"id": "park-" + str(i), "name": "杭州公园" + str(i), "location": "120.1,30.2",
             "address": "杭州市测试区域", "type": "风景名胜", "typecode": "110200"} for i in range(20)]
    result = ToolResult(status="OK", source="https://restapi.amap.com", observed_at=now,
                        expires_at=now + timedelta(hours=1), data={"pois": pois})
    facts, places = poi_payload(c, result)
    c.save("search_poi", ["杭州", "公园", "activity"], result, facts, places)
    context = build_research_context(c)
    assert context["selected_places"] == []
    assert {row["category"] for row in context["available_index"]} >= {"activity", "meal"}
    assert "p1" in {row["id"] for row in context["available_index"]}
    assert len(context["available_index"]) == 6
    # The window is presentation only; canonical discovery remains complete.
    assert context["available_total"] == 23


async def test_search_and_body_state_are_kept_with_the_selected_entity(execution):
    c, _ = execution
    selection = ResearchSelection(candidates=[CandidateChoice(place_id=p.id, reason="真实候选") for p in c.places().values()],
        coverage=[CandidateCoverage(category=role, status="SUFFICIENT", reason="满足测试需要") for role in ("activity", "meal", "hotel")], rationale="依据真实已有资料")
    c.record_selection(selection)
    c.tavily = Retrieval()
    await invoke(search_official_pages, c, {"query": "西湖预约规则", "place_id": "p0"})
    before = build_research_context(c)["source_pipeline"]["p0"]
    assert before["status"] == "SEARCHED_ONLY" and before["pages"][0]["read_status"] == "NOT_READ"
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    after = build_research_context(c)["source_pipeline"]["p0"]
    assert after["status"] == "HAS_BODY" and after["pages"][0]["body_available"]
    # Existing fixture certification stays, and reading certifies no new field.
    assert after["verified_fields"] == before["verified_fields"]


async def test_failed_read_is_visible_in_entity_pipeline_and_never_cached_as_body(execution):
    c, _ = execution
    class FailedRead(Retrieval):
        async def extract(self, urls):
            now = utcnow()
            return ToolResult(status="UNKNOWN", source="https://api.tavily.com/extract", observed_at=now,
                              expires_at=now, provider_code="NO_CONTENT", error="未取得页面正文")
    selection = ResearchSelection(candidates=[CandidateChoice(place_id=p.id, reason="真实候选") for p in c.places().values()],
        coverage=[CandidateCoverage(category=role, status="SUFFICIENT", reason="满足测试需要") for role in ("activity", "meal", "hotel")], rationale="依据真实已有资料")
    c.record_selection(selection)
    c.tavily = FailedRead()
    await invoke(search_official_pages, c, {"query": "西湖预约规则", "place_id": "p0"})
    read = await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    state = build_research_context(c)["source_pipeline"]["p0"]
    assert read["status"] == "UNKNOWN"
    assert state["status"] == "SEARCHED_ONLY"
    assert state["pages"][0]["read_error"] == "NO_CONTENT"
    assert not state["pages"][0]["body_available"]


def test_final_model_receipt_is_bounded_after_large_metadata_is_added():
    original = {"status": "OK", "places": [{"id": str(i), "name": "真实公园", "address": "区域" * 100} for i in range(50)],
                "facts": [], "batch_index": [{"id": str(i), "name": "候选" * 80} for i in range(100)],
                "results": [{"query": "公园" * 100, "place_ids": [str(i)]} for i in range(50)],
                "available_total": 50, "more_candidates_tool": "list_research_candidates"}
    copy = deepcopy(original)
    view = bound_model_result(original)
    assert len(json.dumps(view, ensure_ascii=False).encode("utf-8")) <= 19000
    assert view["view_truncated"] and view["available_total"] == 50
    assert original == copy


def test_compact_report_retains_identity_counts_and_does_not_duplicate_gaps(sample):
    _, _, report, _ = sample
    payload = report.model_dump(mode="json")
    payload["gaps"] = [{"id": "a", "field": "opening_hours", "entity_id": "p0", "date": "2026-11-01", "critical": True, "message": "营业未知", "resolved_by": [], "category": None},
                       {"id": "b", "field": "opening_hours", "entity_id": "p0", "date": "2026-11-01", "critical": True, "message": "另一份报告同一营业未知", "resolved_by": [], "category": None}]
    original = deepcopy(payload)
    view = compact_research_report(payload, "report-id")
    assert len(view["gaps"]) == 1 and view["poi_identity_count"] == 3
    assert view["fact_fields"]["opening_hours"] == 3
    assert all(f["field"] != "poi" for f in view["facts"])
    assert payload == original and view["report_id"] == "report-id"


def large_selected_payload(report):
    payload = report.model_dump(mode="json")
    base_place = payload["places"][0]
    base_fact = next(f for f in payload["facts"] if f["field"] == "opening_hours")
    places, facts, choices = [], [], []
    for index in range(24):
        pid = "selected-" + str(index)
        place = {**base_place, "id": pid, "name": "真实已选地点" + str(index), "address": "实际保存地址" * 50,
                 "evidence_ids": ["poi-" + pid, "hours-" + pid]}
        places.append(place)
        facts += [{**base_fact, "id": "poi-" + pid, "entity_id": pid, "field": "poi", "value": json.dumps(place, ensure_ascii=False)},
                  {**base_fact, "id": "hours-" + pid, "entity_id": pid, "value": json.dumps({"open": "09:00", "close": "17:00", "source_note": "事实资料" * 150}, ensure_ascii=False)}]
        choices.append({"place_id": pid, "reason": "依据真实活动需求保留" * 30})
    payload.update(places=places, facts=facts, candidate_selection={"candidates": choices,
        "coverage": [{"category": role, "status": "SUFFICIENT" if role == "activity" else "NOT_NEEDED", "reason": "依据本场景需要"}
                     for role in ("activity", "meal", "hotel")], "rationale": "完整保留模型自主选择的真实候选"})
    return payload


def test_large_planning_report_keeps_every_selected_identity_and_fact(sample):
    payload = large_selected_payload(sample[2])
    original = deepcopy(payload)
    view = SDKRuntime.compact_report({"id": "large-report", "payload": payload})
    assert len(json.dumps(view, ensure_ascii=False).encode("utf-8")) > 19_000
    assert view["places"] == payload["places"]
    assert view["candidate_selection"] == payload["candidate_selection"]
    assert {f["id"] for f in view["facts"]} == {f["id"] for f in payload["facts"] if f["field"] != "poi"}
    assert {f["id"]: f["value"] for f in view["facts"]} == {f["id"]: f["value"] for f in payload["facts"] if f["field"] != "poi"}
    view["places"][0]["name"] = "模型视图改动"
    view["candidate_selection"]["candidates"][0]["reason"] = "模型视图改动"
    assert payload == original


async def test_large_report_tool_pages_are_bounded_without_skipping_selected_places(execution, sample):
    c, _ = execution
    payload = large_selected_payload(sample[2])
    original = deepcopy(payload)
    saved = c.repository.save_artifact(c.task_run_id, c.lease, "research", "large-report-pagination", payload)
    seen, offset = [], 0
    while True:
        page = await invoke(load_research_report, c, {"report_id": saved["id"], "offset": offset, "limit": 10})
        assert len(json.dumps(page, ensure_ascii=False).encode("utf-8")) <= 19_000
        assert page["more_candidates_tool"] == "load_research_report"
        seen.extend(place["id"] for place in page["places"])
        if page["next_offset"] is None:
            break
        assert page["next_offset"] == offset + len(page["places"])
        offset = page["next_offset"]
    assert seen == [place["id"] for place in payload["places"]]
    assert c.repository.artifact(saved["id"], c.trip_id, "research")["payload"] == original


def test_unverified_current_fact_is_never_reported_as_certified(execution, monkeypatch):
    c, _ = execution
    now = utcnow()
    unverified = Fact(id="unverified-access", entity_id="p0", field="accessibility", value="尚未核实无障碍设施",
                      status="UNKNOWN", source_url="https://example.gov.cn/travel",
                      observed_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=1))
    facts = {**c.evidence(), unverified.id: unverified}
    monkeypatch.setattr(c, "evidence", lambda: facts)
    view = source_pipeline(c, list(c.places().values()))
    assert "accessibility" not in view["p0"]["verified_fields"]
    assert view["p0"]["verified_fields"]["opening_hours"] == "VERIFIED"


def select_fixture_candidates(c):
    selection = ResearchSelection(candidates=[CandidateChoice(place_id=p.id, reason="真实候选") for p in c.places().values()],
        coverage=[CandidateCoverage(category=role, status="SUFFICIENT", reason="满足测试需要") for role in ("activity", "meal", "hotel")], rationale="依据真实已有资料")
    c.record_selection(selection)


async def test_verification_input_rebuild_does_not_replay_old_agent_history(execution):
    c, _ = execution
    select_fixture_candidates(c)
    marker = "OLD_SERIAL_MODEL_TOOL_CONVERSATION_" * 500
    c.repository.observe(c.task_run_id, c.lease, "old-agent-history", {
        "operation": "old_agent_history", "messages": [{"role": "assistant", "content": marker}]})
    c.projection.invalidate()
    c.tavily = Retrieval()
    await invoke(search_official_pages, c, {"query": "西湖预约规则", "place_id": "p0"})
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    before = c.repository.observations(c.trip_id)
    view = build_verification_input(c, {"goal": "核验真实来源"})
    serialized = json.dumps(view, ensure_ascii=False)
    assert marker not in serialized and "old_agent_history" not in serialized
    assert {p["id"] for p in view["research_state"]["selected_places"]} == {"p0", "p1", "p2"}
    assert view["source_pages"][0]["url"] == OFFICIAL
    assert view["source_pages"][0]["evidence_status"] == "UNKNOWN"
    assert view["source_pages"] == build_verification_input(c, {"goal": "核验真实来源"})["source_pages"]
    assert c.repository.observations(c.trip_id) == before


async def test_verification_input_keeps_late_claim_and_uses_complete_saved_original(execution, monkeypatch):
    c, _ = execution
    select_fixture_candidates(c)
    quote = "西湖无需预约。"
    body = "西湖旅游介绍。\n" + "普通旅游资料。\n" * 1300 + quote
    c.tavily = Retrieval({OFFICIAL: body})
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL], "place_id": "p0"})
    view = build_verification_input(c, {"goal": "核验预约"})
    page = view["source_pages"][0]
    assert page["view_truncated"] and page["omitted_chars"] > 0
    assert quote in "".join(s["text"] for s in page["segments"])
    assert all(body[s["start"]:s["end"]] == s["text"] for s in page["segments"])
    def forbidden(*args, **kwargs):
        raise AssertionError("The cached original is sufficient; no HTTP is allowed")
    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    proof = await verify_public_fact_impl(c, "p0", OFFICIAL, "reservation", quote,
                                         json.dumps({"required": False, "scope": "general"}))
    assert proof["status"] == "OK" and proof["facts"]
    original = next(row for row in c.repository.observations(c.trip_id)
                    if row["payload"].get("operation") == "web_extract")
    assert original["payload"]["data"]["content"] == body


async def test_verification_source_segments_have_explicit_omissions_and_total_text_limit(execution):
    c, _ = execution
    select_fixture_candidates(c)
    urls = ["https://travel.example.gov.cn/page-" + str(i) for i in range(4)]
    bodies = {url: "页面开头。\n" + "原始正文。\n" * 2000 + "西湖当前页面实体。\n" + "后文。" * 2000 for url in urls}
    c.tavily = Retrieval(bodies)
    await invoke(read_source_pages, c, {"source_urls": urls[:3], "place_id": "p0"})
    await invoke(read_source_pages, c, {"source_urls": urls[3:], "place_id": "p0"})
    view = build_verification_input(c, {"goal": "检查多个正文"})
    assert {page["url"] for page in view["source_pages"]} == set(urls)
    assert sum(len(segment["text"]) for page in view["source_pages"] for segment in page["segments"]) == view["source_body_chars"] <= 6000
    assert all(page["view_truncated"] and page["omitted_chars"] > 0 for page in view["source_pages"])
    assert all(sum(len(s["text"]) for s in page["segments"]) <= 4000 for page in view["source_pages"])
    for page in view["source_pages"]:
        assert "不能拼接摘录" in page["message"]
        assert all(bodies[page["url"]][s["start"]:s["end"]] == s["text"] for s in page["segments"])


def test_verification_input_keeps_recent_failure_reason_without_replaying_claim_prose(execution):
    c, _ = execution
    select_fixture_candidates(c)
    now = utcnow()
    failed = ToolResult(status="UNKNOWN", source=OFFICIAL, observed_at=now, expires_at=now,
        provider_code="CLAIM_NOT_SUPPORTED", error="原文未支持该声明",
        data={"reason": "QUOTE_NOT_IN_BODY", "claim": {"entity_id": "p0", "field": "accessibility",
              "quote": "OLD_UNSUPPORTED_CLAIM_PROSE_" * 300, "value": "large stale model output" * 300}})
    c.save("verify_public_fact", ["p0", "failed-claim"], failed)
    view = build_verification_input(c, {"goal": "核验预约"})
    assert view["recent_verification_failures"] == [{"place_id": "p0", "field": "accessibility",
        "reason": "QUOTE_NOT_IN_BODY", "source_url": OFFICIAL, "message": "原文未支持该声明"}]
    assert "OLD_UNSUPPORTED_CLAIM_PROSE_" not in json.dumps(view)


@pytest.mark.parametrize("fresh", [False, True])
def test_only_fresh_verified_field_hides_older_verification_failures(execution, fresh):
    c, _ = execution
    select_fixture_candidates(c)
    now = utcnow()
    failed = ToolResult(status="UNKNOWN", source=OFFICIAL, observed_at=now, expires_at=now,
        provider_code="CLAIM_NOT_SUPPORTED", data={"reason": "QUOTE_NOT_IN_BODY",
        "claim": {"entity_id": "p0", "field": "accessibility", "quote": "先前失败的原文"}})
    c.save("verify_public_fact", ["p0", "old-failure"], failed)
    fact = Fact(id="accessibility-success", entity_id="p0", field="accessibility", value="官方确认无障碍入口",
        status="VERIFIED", source_url=OFFICIAL, observed_at=now - timedelta(minutes=2),
        expires_at=now + timedelta(hours=1) if fresh else now - timedelta(minutes=1))
    success = ToolResult(status="OK", source=OFFICIAL, observed_at=now, expires_at=now + timedelta(hours=1))
    c.save("verify_public_fact", ["p0", "later-success"], success, [fact])
    view = build_verification_input(c, {"goal": "复用已完成字段"})
    failures = view["research_state"]["source_pipeline"]["p0"]["verification_failures"]
    assert ("accessibility" not in failures) is fresh
    assert (not view["recent_verification_failures"]) is fresh


async def test_source_windows_keep_late_hours_and_reservation_with_scope_in_original_segments(execution):
    c, _ = execution
    select_fixture_candidates(c)
    hours = "西湖开放时间为每日09:00至17:00，16:30停止入场；特殊活动另行公告。"
    reservation = "2026年11月1日至11月30日，西湖需要提前一天预约；预约渠道为官方小程序。"
    body = "西湖导航：游览介绍与办事指南。\n" + "普通介绍内容。\n" * 600 + hours + "\n" + "其他资料。\n" * 400 + reservation
    c.tavily = Retrieval({OFFICIAL: body})
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL], "place_id": "p0"})
    view = build_verification_input(c, {"goal": "核验营业与预约"})
    segments = view["source_pages"][0]["segments"]
    assert any(hours in segment["text"] for segment in segments)
    assert any(reservation in segment["text"] for segment in segments)
    assert all(body[segment["start"]:segment["end"]] == segment["text"] for segment in segments)
    assert view["source_body_chars"] <= 6000
    assert sum(len(segment["text"]) for segment in segments) <= 4000


async def test_pending_reservation_priority_uses_normalized_pool_role_for_provider_category(execution):
    c, _ = execution
    select_fixture_candidates(c)
    provider_place = c.places()["p0"].model_copy(update={"category": "风景名胜;公园"})
    reservation = Fact.model_validate({**c.evidence()["baseline-reservation"].model_dump(), "status": "UNKNOWN"})
    c.repository.observe(c.task_run_id, c.lease, "provider-category-and-unknown-reservation", {
        "places": [provider_place.model_dump(mode="json")], "facts": [reservation.model_dump(mode="json")]})
    c.projection.invalidate()
    meal_urls = ["https://travel.example.gov.cn/meal-" + str(i) for i in range(3)]
    c.tavily = Retrieval({OFFICIAL: "西湖需要预约，官方小程序办理。", **{url: "午餐营业时间09:00至17:00。" for url in meal_urls}})
    await invoke(read_source_pages, c, {"source_urls": [OFFICIAL]})
    await invoke(read_source_pages, c, {"source_urls": meal_urls})
    view = build_verification_input(c, {"goal": "优先补齐关键预约事实"})
    assert c.candidate_pool()["roles"]["p0"] == "activity"
    assert view["source_pages"][0]["url"] == OFFICIAL
