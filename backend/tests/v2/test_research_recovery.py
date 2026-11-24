"""Regression scenarios from run 5fcaccfe: delivery, provider failures, and convergence."""
import asyncio
import json
import os
import time

from agents import Usage, ModelResponse, RunContextWrapper, set_tracing_disabled
from agents.tool_context import ToolContext
import httpx
import pytest

from app.adapters.travel import GaodeAdapter
from app.adapters.rate_limit import RedisRateGate
from app.agents.v2.runtime import SDKRuntime
from app.application.execution import TripExecutionController
from app.contracts.trips import CandidateChoice, CandidateCoverage, ResearchDecision, ResearchSelection, ToolResult, utcnow
from app.tools.travel import poi_payload, search_one, search_pois, read_trip_snapshot
from tests.v2.test_sdk_integration import ScriptedModel


def decision(c, gap=False):
    return ResearchDecision(goal="研究", summary="按本次区域和节奏选择", missing_facts=["住宿候选缺失"] if gap else [],
        candidate_selection=ResearchSelection(rationale="按需求动态决定数量", candidates=[
            CandidateChoice(place_id=p.id, reason="适合本次区域") for p in c.places().values() if not (gap and p.id == "p2")],
            coverage=[CandidateCoverage(category=role, status="NEEDS_MORE" if gap and role == "hotel" else "SUFFICIENT",
                                        reason="查询失败仍需补充" if gap and role == "hotel" else "已有适合候选") for role in ("activity", "meal", "hotel")]))


async def invoke(tool, c, data):
    raw = json.dumps(data)
    return await tool.on_invoke_tool(ToolContext(context=c, tool_name=tool.name, tool_call_id="test", tool_arguments=raw), raw)


async def test_business_limit_retried_paced_and_bounded(monkeypatch):
    attempts, gates, budget = [], [], []
    class Gate:
        async def acquire(self):
            gates.append(True)
    def handler(request):
        attempts.append(True)
        return httpx.Response(200, json={"status": "0", "infocode": "10021", "info": "secret-url-key"})
    async def no_delay(_):
        pass
    monkeypatch.setattr("app.adapters.travel.asyncio.sleep", no_delay)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        r = await GaodeAdapter("secret", client, rate_gate=Gate(), consume_attempt=lambda: budget.append(True)).search("杭州", "餐厅", "meal")
    assert len(attempts) == len(gates) == len(budget) == r.attempts == 3
    assert r.provider_code == "10021" and r.retryable and r.status == "ERROR"
    assert "secret" not in r.model_dump_json()


@pytest.mark.parametrize("code", ["10001", "10003", "20000"])
async def test_nonrecoverable_provider_errors_are_not_retried(code):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"status": "0", "infocode": code}))) as client:
        r = await GaodeAdapter("secret", client).search("杭州", "餐厅", "meal")
    assert r.attempts == 1 and not r.retryable and r.provider_code == code


async def test_retry_recovers_without_consuming_another_logical_query(execution, monkeypatch):
    c, _ = execution
    attempts = []
    def handler(_):
        attempts.append(1)
        return httpx.Response(200, json={"status": "0", "infocode": "10021"} if len(attempts) == 1 else
                              {"status": "1", "pois": [{"id": "food", "name": "餐厅", "type": "餐饮服务", "typecode": "050100", "location": "120.1,30.2"}]})
    async def no_delay(_):
        pass
    monkeypatch.setattr("app.adapters.travel.asyncio.sleep", no_delay)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        c.gaode = GaodeAdapter("secret", client)
        r = await search_one(c, "餐厅", "meal")
    assert r["status"] == "OK" and r["attempts"] == 2
    assert c.repository.run(c.task_run_id)["counters"]["poi_search"] == 1
    assert c.candidate_pool()["available_counts"]["meal"] == 2


async def test_second_batch_delivers_new_hotels_instead_of_old_scenery(execution):
    c, _ = execution
    now = utcnow()
    raw = [{"id": f"a{i}", "name": f"公园{i}", "location": "120.1,30.2", "type": "景点"} for i in range(12)]
    seed = ToolResult(status="OK", source="https://restapi.amap.com", data={"pois": raw}, observed_at=now, expires_at=now)
    facts, places = poi_payload(c, seed)
    c.save("search_poi", ["杭州", "公园", "activity"], seed, facts, places)
    class Gaode:
        async def search(self, city, query, purpose):
            return seed.model_copy(update={"data": {"pois": [{"id": f"{query}{i}", "name": f"{query}{i}", "location": "120.1,30.2", "typecode": "100100", "type": "住宿服务"} for i in range(5)]}})
    c.gaode = Gaode()
    out = await invoke(search_pois, c, {"requests": [{"query": "汉庭", "purpose": "hotel"}, {"query": "如家", "purpose": "hotel"}]})
    assert len(out["places"]) == 10
    assert all(p["category"] == "住宿服务" for p in out["places"])
    assert all(len(r["place_ids"]) == 5 for r in out["results"])
    assert out["facts"] == []  # stable evidence_ids are on each authoritative Place


async def test_anchor_search_uses_known_coordinates_and_distinct_cache(execution):
    c, _ = execution
    requests = []
    def handler(r):
        requests.append(r)
        return httpx.Response(200, json={"status": "1", "pois": []})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        c.gaode = GaodeAdapter("test", client)
        await search_one(c, "酒店", "hotel", anchor_place_id="p0", radius_meters=3000)
        await search_one(c, "酒店", "hotel")
    assert requests[0].url.path == "/v3/place/around"
    assert requests[0].url.params["location"] == "120.1,30.2"
    assert requests[0].url.params["radius"] == "3000"
    assert requests[1].url.path == "/v3/place/text"
    invalid = await search_one(c, "酒店", "hotel", anchor_place_id="invented")
    assert invalid["status"] == "UNKNOWN"


async def test_snapshot_tool_has_same_budgets_as_runtime(execution):
    c, _ = execution
    out = await invoke(read_trip_snapshot, c, {})
    assert out["research_progress"] == c.snapshot()["research_progress"]
    assert out["budgets"]["search_remaining"] > 0
    assert "allowed_next" in out


@pytest.mark.parametrize("gap", [False, True])
async def test_slow_research_assessed_once_then_plans_or_exits(execution, gap):
    c, plan = execution
    class SlowResearch(ScriptedModel):
        def manager_response(self, input, step, tool):
            if gap and step == 1:
                receipt = json.loads(next(item["output"] for item in reversed(input)
                                          if isinstance(item, dict) and item.get("type") == "function_call_output"))
                assert any(row["status"] == "NEEDS_MORE" for row in receipt["coverage"])
                return self.finish(tool, "PARTIAL", "候选不足，保留研究报告。")
            return super().manager_response(input, step, tool)

        async def get_response(self, system_instructions, input, *args, **kwargs):
            if "专业旅行研究 Agent" in system_instructions:
                self.calls["research"] += 1
                if c.research_phase == "COLLECT":
                    await asyncio.sleep(10)
                return ModelResponse(output=[self.research_message(decision(c, gap))], usage=Usage(requests=1), response_id=None)
            return await super().get_response(system_instructions, input, *args, **kwargs)
    set_tracing_disabled(True)
    model = SlowResearch(c, plan)
    runtime = SDKRuntime(c, None, model)
    runtime.research_seconds = 1.5
    runtime.assessment_seconds = .5
    runtime.minimum_research_seconds = .01
    await TripExecutionController(c, runtime).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == ("PARTIAL" if gap else "COMPLETED"), run
    assert run["counters"]["research"] == 1
    assert model.calls["manager"] > 0
    assert model.calls["research"] == 2
    assert model.calls["planning"] == (0 if gap else 1)
    reports = c.repository.artifacts(c.trip_id, "research")
    assert reports[-1]["payload"]["candidate_selection"] is not None
    assert c.research_deadline is None


async def test_assessment_timeout_preserves_pending_and_stops_manager(execution):
    c, plan = execution
    class AlwaysSlow(ScriptedModel):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            if "专业旅行研究 Agent" in system_instructions:
                self.calls["research"] += 1
                await asyncio.sleep(10)
            return await super().get_response(system_instructions, input, *args, **kwargs)
    set_tracing_disabled(True)
    model = AlwaysSlow(c, plan)
    runtime = SDKRuntime(c, None, model)
    runtime.research_seconds = .1
    runtime.assessment_seconds = .05
    runtime.minimum_research_seconds = .01
    await TripExecutionController(c, runtime).execute()
    assert c.repository.run(c.task_run_id)["status"] == "PARTIAL"
    assert model.calls["manager"] > 0 and model.calls["planning"] == 0
    assert c.candidate_pool()["assessment_status"] == "PENDING"
    assert not c.repository.versions(c.trip_id)


@pytest.mark.skipif(not os.getenv("TEST_REDIS_URL"), reason="requires isolated test Redis")
async def test_rate_gate_is_shared_across_instances():
    from redis.asyncio import Redis
    redis = Redis.from_url(os.environ["TEST_REDIS_URL"])
    scope = "test-" + str(time.monotonic())
    first, second = RedisRateGate(redis, scope, 5), RedisRateGate(redis, scope, 5)
    started = time.monotonic()
    try:
        await asyncio.gather(first.acquire(), second.acquire(), first.acquire())
        assert time.monotonic() - started >= .35
    finally:
        await redis.delete(first.key)
        await redis.aclose()
