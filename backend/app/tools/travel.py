from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date
import json
from typing import Literal
from datetime import timedelta
from urllib.parse import urlsplit
import html
import re
import httpx
import math
import time
from uuid import UUID
from pydantic import ValidationError

from agents import RunContextWrapper, function_tool

from ..adapters.travel import GaodeAdapter, WeatherAdapter
from ..contracts.trips import Contract, Fact, PlanDraft, Place, PoiSearchRequest, ResearchReport, ResearchSelection, ToolResult, TripRequirements, utcnow, uid
from ..domain.services import CostService, ValidationEngine
from ..domain.public_claims import affirmative_excerpt
from ..domain.research import POI_FIELDS, apply_selection, normalize_query, observation_candidates, progress_view
from ..persistence.repository import BudgetExceeded, NotFound, Repository, aware, digest
from .presenters import compact_poi_value, present_tool_result, bound_model_result
from ..application.research_projection import ResearchProjection
from ..application.observation_service import save_observation
from ..application.time_limits import visible_seconds
from ..config import get_settings


@dataclass
class RunContext:
    trip_id: str
    task_run_id: str
    user_id: str
    lease: str
    repository: Repository
    gaode: GaodeAdapter
    weather: WeatherAdapter
    search_slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(3), init=False, repr=False)
    search_locks: dict = field(default_factory=dict, init=False, repr=False)
    research_deadline: float | None = field(default=None, init=False)
    tavily: object = field(default=None, init=False, repr=False)
    research_phase: str = field(default="COLLECT", init=False)

    _projection: object = field(default=None, init=False, repr=False)

    @property
    def projection(self):
        if self._projection is None:
            self._projection = ResearchProjection(self)
        return self._projection

    def budget_state(self):
        from ..application.model_budget import phase_remaining, phase_target_remaining, remaining_tokens
        from ..application.budget_policy import policy_for
        run = self.repository.run(self.task_run_id)
        counters = run["counters"]
        settings = get_settings()
        policy = policy_for(self)
        return {"run_remaining_seconds": visible_seconds(self.remaining_seconds),
                "run_time_limit_enabled": run["deadline_at"] is not None,
                "stage_remaining_seconds": round(max(0, self.research_deadline - time.monotonic()), 1) if self.research_deadline else None,
                "research_phase": self.research_phase,
                "search_remaining": max(0, settings.poi_query_budget - counters.get("poi_search", 0)),
                "http_remaining": max(0, settings.amap_http_budget - counters.get("amap_http", 0)),
                "model_token_limit": policy.total_limit,
                "model_remaining_tokens": remaining_tokens(self),
                "phase_targets": policy.phase_targets,
                "phase_borrowing": policy.borrowing,
                "collection_target_remaining_tokens": phase_target_remaining(self, "discovery"),
                "collection_remaining_tokens": phase_remaining(self, "discovery"),
                "research_remaining_tokens": phase_remaining(self, "verification"),
                "web_remaining": max(0, settings.tavily_call_budget - counters.get("tavily_http", 0))}

    def snapshot(self):
        snapshot = self.repository.snapshot(self.trip_id, self.user_id)
        for key in ("latest_run", "user_id", "request_id"):
            snapshot.pop(key, None)
        snapshot["research_progress"] = progress_view(self.candidate_pool())
        snapshot["budgets"] = self.budget_state()
        closed = self.repository.research_closed(self.task_run_id)
        snapshot["allowed_next"] = "PLAN" if snapshot["research_progress"]["discovery_complete"] else "PARTIAL" if closed else "ASSESS_OR_RESEARCH"
        snapshot["research_retry_allowed"] = not closed
        return snapshot

    def check(self):
        self.repository.trip(self.trip_id, self.user_id)
        self.repository.check(self.task_run_id, self.lease)

    @property
    def requirements(self):
        return TripRequirements.model_validate(self.repository.run(self.task_run_id)["requirements"])

    def evidence(self):
        facts = self.projection.facts()
        for f in facts.values():
            if f.field == "poi":
                f.value = compact_poi_value(f.value)
        return facts

    def places(self):
        return self.projection.places()

    def candidate_pool(self, extra=None):
        return self.projection.pool(extra)

    def research_state(self):
        return self.projection.state()

    def record_selection(self, selection: ResearchSelection):
        self.check()
        apply_selection(self.requirements, self.candidate_pool(), selection)
        now = utcnow()
        return self.save("select_candidates", selection.model_dump(mode="json"),
                         ToolResult(status="OK", source="internal://research-selection", observed_at=now,
                                    expires_at=now + timedelta(minutes=3), data=selection.model_dump(mode="json")))

    @property
    def remaining_seconds(self):
        deadline = self.repository.run(self.task_run_id)["deadline_at"]
        return max(0, (aware(deadline) - utcnow()).total_seconds()) if deadline else math.inf

    def present(self, payload):
        return present_tool_result(self, payload)

    def save(self, operation, params, result: ToolResult, facts=None, places=None):
        return save_observation(self, operation, params, result, facts, places)

    def cached(self, operation, params):
        self.check()
        key = digest([operation, params])
        for o in reversed(self.projection.observations()):
            payload = o["payload"]
            if o["cache_key"] == key and ToolResult.model_validate({k: payload[k] for k in ToolResult.model_fields if k in payload}).expires_at > utcnow():
                return self.present(payload)
        return None


def poi_payload(c, result):
    facts, places = [], []
    if result.status == "OK":
        for raw in result.data.get("pois", []):
            try:
                lon, lat = [float(x) for x in raw["location"].split(",")]
                compact = {k: raw.get(k) for k in POI_FIELDS}
                fact = Fact(id=uid(), entity_id=raw["id"], field="poi", value=json.dumps(compact, ensure_ascii=False),
                            status="VERIFIED", source_url=result.source, observed_at=result.observed_at, expires_at=result.expires_at)
                place = Place(id=raw["id"], name=raw["name"], address=str(raw.get("address", "")),
                              longitude=lon, latitude=lat, category=raw.get("type", ""), evidence_ids=[fact.id])
                facts.append(fact)
                places.append(place)
            except (ValueError, KeyError, TypeError):
                continue
    return facts, places


@function_tool(failure_error_function=None)
async def search_poi(ctx: RunContextWrapper[RunContext], query: str, purpose: Literal["activity", "meal", "hotel"] = "activity",
                     region: str | None = None, anchor_place_id: str | None = None, radius_meters: int = 5000) -> dict:
    """Search a missing candidate category. Prefer search_pois for independent queries in one batch."""
    c = ctx.context
    return await search_one(c, query, purpose, region, anchor_place_id, radius_meters)


async def search_one(c, query, purpose, region=None, anchor_place_id=None, radius_meters=5000):
    c.check()
    city = c.requirements.destination
    query = normalize_query(city, query)
    if not query or len(query) > 100:
        return {"status": "UNKNOWN", "error": "搜索词为空或过长"}
    params = [city, query, purpose]
    options = {}
    if region:
        options["region"] = region
    if anchor_place_id:
        anchor = c.places().get(anchor_place_id)
        if not anchor or not 100 <= radius_meters <= 50000:
            return {"status": "UNKNOWN", "error": "周边查询需要已发现的真实锚点，半径为100至50000米"}
        options.update(location=f"{anchor.longitude},{anchor.latitude}", radius=radius_meters)
    if options:
        params.append(options)
    key = digest(params)
    async with c.search_locks.setdefault(key, asyncio.Lock()), c.search_slots:
        c.check()
        if cached := c.cached("search_poi", params):
            return {**cached, "cache_hit": True}
        pool = c.candidate_pool()
        if c.research_phase == "ASSESS" or c.research_deadline and c.research_deadline - time.monotonic() < 5:
            return {"status": "UNKNOWN", "skipped": "ASSESSMENT_REQUIRED", "budgets": c.budget_state(),
                    "message": "收集阶段已结束，立即提交候选评估与明确缺口"}
        if pool["discovery_complete"]:
            return {"status": "OK", "skipped": "CANDIDATES_SUFFICIENT", "research_progress": progress_view(pool),
                    "message": "Research已评估当前候选足够；请核实必要事实并提交报告。若发现缺口，先修订候选评估再扩搜。"}
        try:
            c.repository.consume(c.task_run_id, c.lease, "poi_search", get_settings().poi_query_budget)
        except BudgetExceeded:
            c.repository.telemetry(c.task_run_id, c.lease, "stage_budget", {"stage": "RESEARCH", "code": "SEARCH_BUDGET_EXHAUSTED"})
            return {"status": "UNKNOWN", "skipped": "SEARCH_BUDGET_EXHAUSTED", "research_progress": progress_view(pool),
                    "budgets": c.budget_state(), "message": "地点查询预算已用完，请提交候选评估并明确缺口。"}
        try:
            result = await c.gaode.search(city, query, purpose, **options)
        except BudgetExceeded:
            now = utcnow()
            result = ToolResult(status="ERROR", source="internal://amap-budget", observed_at=now, expires_at=now,
                                error="本次运行的高德HTTP尝试预算已耗尽", provider_code="HTTP_BUDGET_EXHAUSTED")
        facts, places = poi_payload(c, result)
        return c.save("search_poi", params, result, facts, places)


@function_tool(failure_error_function=None)
async def search_pois(ctx: RunContextWrapper[RunContext], requests: list[PoiSearchRequest]) -> dict:
    """Batch up to six independent queries, with activity/meal/hotel purpose. At most three HTTP calls run concurrently."""
    c = ctx.context
    c.check()
    if not 1 <= len(requests) <= 6:
        return {"status": "UNKNOWN", "error": "每批需要1至6个搜索词"}
    unique = {(normalize_query(c.requirements.destination, r.query), r.purpose, r.region, r.anchor_place_id, r.radius_meters): r for r in requests}
    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(search_one(c, r.query, r.purpose, r.region, r.anchor_place_id, r.radius_meters)) for r in unique.values()]
    results = [task.result() for task in tasks]
    pool = c.candidate_pool()
    # Deliver this batch, not the first page of all earlier searches.
    places = {p["id"]: p for r in results for p in r.get("places", [])}
    facts = {f["id"]: f for r in results for f in r.get("facts", [])}
    output = c.present({"status": "OK" if any(r.get("status") == "OK" for r in results) else "UNKNOWN", "operation": "search_batch",
                        "places": list(places.values()), "facts": list(facts.values())})
    output["batch_index"] = [{key: p[key] for key in ("id", "name", "category", "address", "longitude", "latitude")} for p in places.values()]
    output["results"] = [{"query": key[0], "purpose": key[1], "place_ids": [p["id"] for p in result.get("places", [])],
                          **{k: result[k] for k in ("status", "skipped", "cache_hit", "error", "provider_code", "retryable", "attempts") if k in result}}
                         for key, result in zip(unique, results)]
    output["duplicates_removed"] = len(requests) - len(unique)
    output["available_total"] = len(pool["available_places"])
    output["more_candidates_tool"] = "list_research_candidates"
    return bound_model_result(output)


@function_tool(failure_error_function=None)
async def list_research_candidates(ctx: RunContextWrapper[RunContext], offset: int = 0, limit: int = 10,
                                   category: Literal["all", "activity", "meal", "hotel"] = "all") -> dict:
    """Read available candidates in pages. Page size is a context limit, not a candidate quota."""
    c = ctx.context
    c.check()
    if offset < 0 or not 1 <= limit <= 10:
        return {"status": "UNKNOWN", "error": "offset需非负，limit需为1至10"}
    pool = c.candidate_pool()
    candidates = [p for p in pool["available_places"] if category == "all" or pool["roles"][p.id] == category]
    page = candidates[offset:offset + limit]
    facts = c.evidence()
    ids = {key for p in page for key in p.evidence_ids}
    output = c.present({"status": "OK", "operation": "search_batch", "places": [p.model_dump(mode="json") for p in page],
                        "facts": [facts[key].model_dump(mode="json") for key in ids if key in facts]})
    output.update(total=len(candidates), offset=offset, next_offset=offset + len(page) if offset + len(page) < len(candidates) else None)
    return output


@function_tool(failure_error_function=None)
async def set_research_candidates(ctx: RunContextWrapper[RunContext], selection: ResearchSelection) -> dict:
    """Persist Research's chosen candidates, reasons and category sufficiency. May revise an earlier assessment."""
    c = ctx.context
    c.check()
    try:
        apply_selection(c.requirements, c.candidate_pool(), selection)
    except ValueError as exc:
        return {"status": "UNKNOWN", "error": str(exc)}
    saved = c.record_selection(selection)
    return {"status": "OK", **{key: saved[key] for key in ("artifact_id", "report_id", "report_status", "observation_id")},
            "research_progress": progress_view(c.candidate_pool()), "selection": selection.model_dump(mode="json")}


@function_tool(failure_error_function=None)
async def get_poi_details(ctx: RunContextWrapper[RunContext], poi_id: str) -> dict:
    """Read public POI attributes for an already discovered place. POI prices are not booking prices."""
    c = ctx.context
    c.check()
    if poi_id not in c.places():
        raise ValueError("请先搜索当前旅行的地点")
    if cached := c.cached("detail", poi_id):
        return cached
    result = await c.gaode.detail(poi_id)
    facts, places = poi_payload(c, result)
    return c.save("detail", poi_id, result, facts, places)


@function_tool(failure_error_function=None)
async def get_weather(ctx: RunContextWrapper[RunContext]) -> dict:
    """Get destination weather for the trip dates, or explicit UNKNOWN outside the forecast horizon."""
    c = ctx.context
    c.check()
    req = c.requirements
    params = [req.destination, str(req.start_date), str(req.end_date)]
    if cached := c.cached("weather", params):
        return cached
    geocode = await c.gaode.geocode(req.destination)
    if geocode.status != "OK" or not geocode.data.get("geocodes"):
        return c.save("weather", params, geocode)
    lon, lat = [float(v) for v in geocode.data["geocodes"][0]["location"].split(",")]
    result = await c.weather.forecast(lon, lat, req.start_date, req.end_date)
    facts = []
    if result.status == "OK":
        facts = [Fact(id=uid(), entity_id=req.destination, field="weather", value=json.dumps(result.data, ensure_ascii=False),
                      status="VERIFIED", source_url=result.source, observed_at=result.observed_at, expires_at=result.expires_at)]
    return c.save("weather", params, result, facts)


async def verify_public_fact_impl(c, place_id, source_url, field, quote, value, supporting_quotes=None):
    from ..domain.sources import authority, entity_aliases, bind_entity_excerpt, mentions_other_entity, limited_opening_heading
    from ..domain.claim_support import supported_context, support_cost, support_opening_hours, support_reservation
    from ..domain.source_sections import opening_section_contexts, document_effective_date_witnesses
    from .web_research import extract_source
    c.check()
    now = utcnow()
    policy = authority(source_url, get_settings())
    url = policy["url"]
    result = ToolResult(status="UNKNOWN", source=url or "internal://invalid-source", observed_at=now, expires_at=now,
                        error="官方来源或原文证据不足", provider_code=policy["reason"])
    params = [place_id, url or "INVALID_SOURCE", field, digest(value)]
    normalized = lambda text: re.sub(r"\s+", " ", text).strip()
    quote_view = normalized(quote)
    extras = supporting_quotes or []
    # Keep bounded claim identity even when parameter validation rejects it.
    # These are diagnostics, never certified facts or a trusted source receipt.
    claim = {"entity_id": place_id[:160], "field": field[:80],
             "entity_id_truncated": len(place_id) > 160, "entity_id_hash": digest(place_id),
             "quote": quote_view[:1200], "quote_length": len(quote_view),
             "quote_truncated": len(quote_view) > 1200, "quote_hash": digest(quote),
             "value": value[:2500], "value_length": len(value), "value_truncated": len(value) > 2500,
             "supporting_quotes": [item[:1200] for item in extras[:3] if isinstance(item, str)],
             "supporting_quotes_count": len(extras),
             "supporting_quotes_truncated": len(extras) > 3 or any(isinstance(item, str) and len(item) > 1200 for item in extras)}
    result.data = {"claim": claim, "reason": policy["reason"]}
    place = c.places().get(place_id)
    if not policy["trusted"]:
        return c.save("verify_public_fact", params, result)
    if not place:
        result.provider_code, result.error = "UNKNOWN_PLACE", "地点不属于当前研究，不能认证事实。"
        result.data["reason"] = "UNKNOWN_PLACE"
        return c.save("verify_public_fact", params, result)
    quote = quote_view
    if (not (6 if field == "reservation" else 8) <= len(quote) <= 1200 or len(extras) > 3
            or extras and field != "reservation" or any(not isinstance(x, str) or not 6 <= len(x) <= 1200 for x in extras)):
        result.provider_code, result.error = "INVALID_CLAIM_INPUT", "摘录长度或补充摘录不符合要求；补充摘录仅用于预约，最多3条。"
        result.data["reason"] = "INVALID_CLAIM_INPUT"
        result.data["parameter_issues"] = [code for failed, code in (
            (not (6 if field == "reservation" else 8) <= len(quote) <= 1200, "QUOTE_LENGTH_OUT_OF_RANGE"),
            (len(extras) > 3, "TOO_MANY_SUPPORTING_QUOTES"),
            (bool(extras) and field != "reservation", "SUPPORTING_QUOTES_FOR_NON_RESERVATION"),
            (any(not isinstance(x, str) or not 6 <= len(x) <= 1200 for x in extras), "INVALID_SUPPORTING_QUOTE")) if failed]
        return c.save("verify_public_fact", params, result)
    clips = list(dict.fromkeys([quote, *(normalized(x) for x in extras)]))
    claim.update(quote=quote, supporting_quotes=clips[1:])
    text, method = None, None
    for row in reversed(c.projection.observations()):
        payload = row["payload"]
        data = payload.get("data") or {}
        if (payload.get("operation") == "web_extract" and data.get("url") == url and payload.get("status") == "OK"
                and not data.get("content_truncated", False)):
            receipt = ToolResult.model_validate({k: payload[k] for k in ToolResult.model_fields if k in payload})
            if receipt.expires_at > now:
                text, method = data["content"], data.get("method", "tavily_extract")
                break
    if text is None:
        from ..application.model_budget import assert_paid_work
        assert_paid_work(c)
        try:
            async with httpx.AsyncClient(follow_redirects=False) as client:
                async with client.stream("GET", url, timeout=min(8, max(.1, c.remaining_seconds - 5))) as response:
                    response.raise_for_status()
                    body = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        body.extend(chunk)
                        if len(body) > 2_000_000:
                            break
                    content_type = response.headers.get("content-type", "")
                    encoding = response.encoding or "utf-8"
            if len(body) <= 2_000_000 and "pdf" not in content_type:
                text = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", "", body.decode(encoding, errors="replace"), flags=re.S | re.I)
                text = re.sub(r"</(?:p|div|li|tr|h[1-6])\s*>|<br\s*/?>", "\n", text, flags=re.I)
                text = html.unescape(re.sub(r"<[^>]+>", " ", text))
                method = "direct_https"
        except httpx.HTTPError:
            pass
        if (text is None or quote not in normalized(text)) and getattr(get_settings(), "tavily_api_key", ""):
            extracted = await extract_source(c, url)
            if extracted.get("status") == "OK" and not extracted.get("content_truncated", False):
                text, method = extracted["content"], extracted["method"]
    try:
        if text is None or any(clip not in normalized(text) for clip in clips):
            raise ValueError("摘录与页面正文不匹配")
        if field == "opening_hours" and limited_opening_heading(place, text, quote):
            raise ValueError("营业摘录省略了所属标题的季节或临时范围")
        bindings = []
        alias = next((name for name in entity_aliases(place) if name in quote and name in text), None) or place.name
        for clip in clips:
            if mentions_other_entity(place, clip):
                raise ValueError("摘录同时提及其他地点，无法唯一归属")
            if any(name in clip for name in entity_aliases(place)):
                continue
            binding = bind_entity_excerpt(place, text, clip, field)
            if binding is None:
                raise ValueError("摘录与实体或事实不匹配")
            bindings.append(binding)
        entity_bound = bool(bindings)
        statement = "\n".join(clips)
        if not supported_context(statement, alias, field, value, entity_bound=entity_bound):
            raise ValueError("摘录与实体或事实不匹配")
        paragraph_contexts, section_witnesses = [], []
        for index, clip in enumerate(clips):
            sections = opening_section_contexts(text, clip) if field == "opening_hours" else None
            if sections:
                section_witnesses.extend(sections)
                paragraphs = [normalized(section["content"]) for section in sections]
            else:
                paragraphs = [normalized(p) for p in text.splitlines() if clip in normalized(p)]
                if not paragraphs:
                    paragraphs = [normalized(p) for p in re.split(r"\n\s*\n", text) if clip in normalized(p)]
            for paragraph in paragraphs:
                if mentions_other_entity(place, paragraph):
                    raise ValueError("摘录同时提及其他地点，无法唯一归属")
                contextual = "\n".join([*clips[:index], paragraph, *clips[index + 1:]])
                if not supported_context(contextual, alias, field, value, entity_bound=entity_bound):
                    raise ValueError("摘录所在段落有歧义或限制")
            if not paragraphs:
                raise ValueError("摘录所在段落有歧义或限制")
            paragraph_contexts.extend(paragraphs)
        payload, applies_on, effective_witnesses = None, [], []
        if field == "cost":
            payload = support_cost(value, quote)
            if payload["date"]:
                start = date.fromisoformat(payload["date"])
                applies_on = [start + timedelta(days=i) for i in range(payload["nights"])]
        elif field == "opening_hours":
            payload = support_opening_hours(value, "\n".join(dict.fromkeys(paragraph_contexts)))
            if payload["date"]:
                applies_on = [date.fromisoformat(payload["date"])]
            if section_witnesses:
                effective_witnesses = document_effective_date_witnesses(text)
                if effective_witnesses:
                    effective = date.fromisoformat(effective_witnesses[0]["date"])
                    req = c.requirements
                    requested = [req.start_date + timedelta(days=index) for index in range(req.days or 0)] if req.start_date else []
                    applicable = [on for on in requested if on >= effective and (not applies_on or on in applies_on)]
                    if not applicable:
                        raise ValueError("本次请求日期早于公告生效日或缺少适用日期")
                    applies_on = applicable
        elif field == "reservation":
            payload = support_reservation(value, statement, alias, page_context=text, entity_bound=entity_bound)
        elif field == "walking_distance":
            if not math.isfinite(float(value)) or float(value) < 0 or not re.search(rf"(?<![\d.]){re.escape(value)}\s*(公里|千米|km)", quote):
                raise ValueError("步行距离缺少原文支持")
        elif value not in quote:
            raise ValueError("限制条件缺少原文支持")
        result.status, result.expires_at, result.error, result.provider_code = "OK", now + timedelta(hours=6), None, None
        result.data = {"quote": quote, "supporting_quotes": clips[1:], "entity_bindings": bindings,
                       "retrieval_method": method, "authority": policy["reason"]}
        if section_witnesses:
            result.data["context_sections"] = section_witnesses
        if effective_witnesses:
            result.data["document_effective_dates"] = effective_witnesses
        verified_value = json.dumps(payload, ensure_ascii=False) if payload is not None else value
        fact = Fact(id=uid(), entity_id=place_id, field=field, value=verified_value, status="VERIFIED", source_url=url,
                    observed_at=now, expires_at=result.expires_at, payload=payload,
                    schema_version=2 if payload is not None else 1, applies_on=applies_on)
        return c.save("verify_public_fact", params, result, [fact])
    except (ValueError, KeyError, TypeError) as error:
        result.provider_code = "CLAIM_NOT_SUPPORTED"
        reasons = {"摘录与页面正文不匹配": "QUOTE_NOT_IN_BODY",
                   "摘录同时提及其他地点，无法唯一归属": "MULTIPLE_ENTITIES_IN_CLAIM",
                   "摘录与实体或事实不匹配": "ENTITY_OR_CONTEXT_MISMATCH",
                   "摘录所在段落有歧义或限制": "AMBIGUOUS_PARAGRAPH",
                   "日期缺少原文支持": "DATE_NOT_SUPPORTED",
                   "每周适用日期缺少原文支持": "WEEKDAYS_NOT_SUPPORTED",
                   "带日期、季节或条件的预约规则不能提升为通用规则": "RESERVATION_SCOPE_NOT_SUPPORTED",
                   "开放初期规则不能提升为当前长期预约规则": "HISTORICAL_OPENING_POLICY",
                   "营业摘录省略了所属标题的季节或临时范围": "OPENING_SCOPE_NOT_SUPPORTED",
                   "本次请求日期早于公告生效日或缺少适用日期": "DOCUMENT_NOT_EFFECTIVE_ON_REQUESTED_DATES",
                   "同页公告生效日期存在歧义": "AMBIGUOUS_DOCUMENT_EFFECTIVE_DATE",
                   "开始和结束时间不属于原文中的同一营业时段": "OPENING_INTERVAL_NOT_SUPPORTED"}
        reason = reasons.get(str(error), "VALUE_OR_SCOPE_NOT_SUPPORTED")
        result.data["reason"] = reason
        result.error = "原文未支持该声明（" + reason + "）；请核对实体、摘录、字段和适用范围。"
        return c.save("verify_public_fact", params, result)


@function_tool(failure_error_function=None)
async def verify_public_fact(ctx: RunContextWrapper[RunContext], place_id: str, source_url: str,
                             field: Literal["cost", "opening_hours", "reservation", "dietary", "accessibility", "walking_distance"],
                             quote: str, value: str, supporting_quotes: list[str] | None = None) -> dict:
    """Verify one exact original-page claim. Reservation can add up to 3 supporting_quotes for separate rule/channel paragraphs. Every quote must independently match the same entity. Rules never confirm stock or user booking. Read source first; snippets cannot certify facts."""
    return await verify_public_fact_impl(ctx.context, place_id, source_url, field, quote, value, supporting_quotes)


class PublicFactClaim(Contract):
    place_id: str
    source_url: str
    field: Literal["cost", "opening_hours", "reservation", "dietary", "accessibility", "walking_distance"]
    quote: str
    value: str
    supporting_quotes: list[str] | None = None


@function_tool(failure_error_function=None)
async def verify_public_facts(ctx: RunContextWrapper[RunContext], claims: list[PublicFactClaim]) -> dict:
    """Verify up to eight independent field claims from pages already read, avoiding repeated model rounds. Each claim keeps its own entity, date, status and evidence ID."""
    c = ctx.context
    c.check()
    if not 1 <= len(claims) <= 8:
        return {"status": "UNKNOWN", "error": "一次核验1至8条事实"}
    results = []
    for claim in claims:
        output = await verify_public_fact_impl(c, claim.place_id, claim.source_url, claim.field, claim.quote, claim.value, claim.supporting_quotes)
        results.append({"place_id": claim.place_id, "field": claim.field, **output})
    return {"status": "OK" if all(r["status"] == "OK" for r in results) else "UNKNOWN", "results": results}


async def route_impl(c, from_place_id, to_place_id, mode):
    c.check()
    places = c.places()
    if from_place_id not in places or to_place_id not in places:
        raise ValueError("路线地点不属于本次旅行研究数据")
    params = [from_place_id, to_place_id, mode]
    if cached := c.cached("route", params):
        return cached
    left, right = places[from_place_id], places[to_place_id]
    result = await c.gaode.route(f"{left.longitude},{left.latitude}", f"{right.longitude},{right.latitude}", mode, c.requirements.destination)
    facts = []
    if result.status == "OK":
        route = result.data.get("route", {})
        paths = route.get("transits" if mode == "transit" else "paths", [])
        if paths:
            path = paths[0]
            try:
                normalized = {"duration_minutes": float(path["duration"]) / 60, "distance_meters": float(path["distance"])}
                if not all(math.isfinite(v) and v >= 0 for v in normalized.values()):
                    raise ValueError("无效路线数值")
                normalized.update(queried_at=utcnow().isoformat(), temporal_scope="reference")
                walking = path.get("walking_distance") if mode == "transit" else (path["distance"] if mode == "walking" else 0)
                if walking is not None:
                    walking = float(walking)
                    if not math.isfinite(walking) or walking < 0 or walking > normalized["distance_meters"]:
                        raise ValueError("无效接驳步行距离")
                    normalized["walking_distance_meters"] = walking
                facts.append(Fact(id=uid(), entity_id=f"{from_place_id}:{to_place_id}:{mode}", field="route",
                                  value=json.dumps(normalized), status="VERIFIED", source_url=result.source,
                                  observed_at=result.observed_at, expires_at=result.expires_at))
            except (KeyError, ValueError, TypeError):
                result.status, result.error = "UNKNOWN", "路线耗时或距离缺失"
        else:
            result.status, result.error = "UNKNOWN", "没有找到可用路线"
    return c.save("route", params, result, facts)


@function_tool(failure_error_function=None)
async def get_route(ctx: RunContextWrapper[RunContext], from_place_id: str, to_place_id: str, mode: Literal["walking", "driving", "transit"]) -> dict:
    """Check accessibility between research candidates using real routes."""
    return await route_impl(ctx.context, from_place_id, to_place_id, mode)


@function_tool(failure_error_function=None)
async def calculate_route(ctx: RunContextWrapper[RunContext], from_place_id: str, to_place_id: str, mode: Literal["walking", "driving", "transit"]) -> dict:
    """Calculate a route; copy the returned fact ID, distance and duration into the draft."""
    return await route_impl(ctx.context, from_place_id, to_place_id, mode)


@function_tool(failure_error_function=None)
async def load_research_report(ctx: RunContextWrapper[RunContext], report_id: str, offset: int = 0, limit: int = 10) -> dict:
    """Read a report page by report_id/artifact_id, then use next_offset for more. observation_id is not a report ID. Planning receives complete reports separately."""
    c = ctx.context
    c.check()
    if offset < 0 or not 1 <= limit <= 10:
        return {"status": "UNKNOWN", "error": "offset需非负，limit需为1至10"}
    try:
        artifact = c.repository.artifact(report_id, c.trip_id, "research")
    except NotFound:
        return report_read_error(c, report_id, "REPORT_NOT_FOUND", "研究报告引用无效或不属于当前旅行；请使用 available_reports 中的 artifact_id。", "NotFound")
    try:
        payload = ResearchReport.model_validate(artifact["payload"]).model_dump(mode="json")
    except ValidationError:
        return report_read_error(c, report_id, "REPORT_INVALID", "该研究报告格式无效；请从其他可用报告恢复，或重新提交评估。", "ValidationError")
    from ..application.research_context import compact_research_report
    complete = compact_research_report(payload, artifact["id"])
    places = complete["places"]
    page = places[offset:offset + limit]
    while True:
        ids = {place["id"] for place in page}
        view = {**complete, "places": page,
                "facts": [fact for fact in complete["facts"] if fact["entity_id"] in ids or fact["field"] == "weather"
                          or fact["field"] == "route" and any(fact["entity_id"].startswith(pid + ":") for pid in ids)]}
        if complete["candidate_selection"]:
            view["candidate_selection"] = {**complete["candidate_selection"],
                "candidates": [item for item in complete["candidate_selection"]["candidates"] if item["place_id"] in ids]}
        next_offset = offset + len(page) if offset + len(page) < len(places) else None
        view.update(offset=offset, limit=limit, total=len(places), next_offset=next_offset,
                    selection_complete=offset == 0 and len(page) == len(places),
                    more_candidates_tool="load_research_report",
                    message="这是报告的工具分页视图；使用同一report_id和next_offset继续读取。规划模型输入单独保留全部已选地点与事实。")
        if len(page) <= 1 or len(json.dumps(view, ensure_ascii=False).encode("utf-8")) <= 19_000:
            break
        page = page[:-1]
    return bound_model_result(view)


def report_read_error(c, report_id, code, message, error_type):
    # Record only UUID references; arbitrary strings could contain a secret URL.
    try:
        reference = {"report_id": str(UUID(report_id))}
    except (ValueError, TypeError, AttributeError):
        reference = {"reference_kind": "INVALID", "reference_hash": digest(report_id)[:12]}
    available = [ref for ref in c.repository.snapshot(c.trip_id, c.user_id)["research"] if ref["artifact_id"] != report_id]
    c.repository.telemetry(c.task_run_id, c.lease, "tool_diagnostic", {"tool": "load_research_report", "code": code,
                            "error_type": error_type, "recoverable": True, **reference})
    return {"status": "UNKNOWN", "code": code, "error": message, "recoverable": True, "available_reports": available,
            "research_progress": progress_view(c.candidate_pool())}


@function_tool(failure_error_function=None)
async def load_plan_version(ctx: RunContextWrapper[RunContext], plan_id: str) -> dict:
    """Load an existing trip plan; preserve activity IDs when revising it."""
    c = ctx.context
    c.check()
    try:
        payload = c.repository.artifact(plan_id, c.trip_id, "plan")["payload"]
        PlanDraft.model_validate(payload)
        return payload
    except (NotFound, ValidationError):
        available = []
        for artifact in c.repository.artifacts(c.trip_id, "plan"):
            if artifact["id"] == plan_id:
                continue
            try:
                PlanDraft.model_validate(artifact["payload"])
            except ValidationError:
                continue
            available.append({"artifact_id": artifact["id"]})
        c.repository.telemetry(c.task_run_id, c.lease, "tool_diagnostic",
                               {"tool": "load_plan_version", "code": "PLAN_REFERENCE_INVALID", "recoverable": True})
        return {"status": "UNKNOWN", "code": "PLAN_REFERENCE_INVALID", "available_plans": available,
                "error": "方案引用无效；只能使用available_plans中的ID。列表为空时这是首次规划，请直接依据研究生成新方案。"}


@function_tool(failure_error_function=None)
async def estimate_cost(ctx: RunContextWrapper[RunContext], plan: PlanDraft) -> dict:
    """Sum cost intervals. This arithmetic does not verify prices or approve a plan."""
    ctx.context.check()
    return CostService.summarize(plan)


@function_tool(failure_error_function=None)
async def check_schedule(ctx: RunContextWrapper[RunContext], plan: PlanDraft) -> dict:
    """Preflight against real observations. Publishing always performs another independent validation."""
    c = ctx.context
    c.check()
    reports = [ResearchReport.model_validate(c.repository.artifact(key, c.trip_id, "research")["payload"]) for key in plan.report_ids]
    return ValidationEngine().validate(plan, c.requirements, reports, c.evidence()).model_dump(mode="json")


@function_tool(failure_error_function=None)
async def read_trip_snapshot(ctx: RunContextWrapper[RunContext]) -> dict:
    """Read requirements, current plan ID and research index without full artifact payloads."""
    c = ctx.context
    c.check()
    return c.snapshot()
