import asyncio
from datetime import timedelta
import json

from agents.tool_context import ToolContext
import httpx
import pytest

from app.adapters.travel import GaodeAdapter
from app.contracts.trips import CandidateChoice, CandidateCoverage, CreateTrip, HardConstraint, ResearchSelection, ToolResult, TripMessage, utcnow
from app.domain.research import apply_selection, observation_candidates
from app.tools.travel import RunContext, list_research_candidates, poi_payload, search_one, search_pois, set_research_candidates


def poi(pid, name, code="110200", parent=None):
    category = "餐饮服务" if code.startswith("05") else "住宿服务" if code.startswith("10") else "风景名胜"
    return {"id": pid, "name": name, "typecode": code, "type": category, "parent": parent or [], "location": "120.1,30.2", "address": "杭州"}


def response(pois):
    now = utcnow()
    return ToolResult(status="OK", data={"pois": pois}, source="https://restapi.amap.com/v3/place/text", observed_at=now, expires_at=now + timedelta(hours=1))


def observation(pois):
    result = response(pois)
    facts, places = poi_payload(None, result)
    return {"data": result.data, "facts": [f.model_dump(mode="json") for f in facts], "places": [p.model_dump(mode="json") for p in places]}


def decision(ids, statuses=None):
    statuses = statuses or {"activity": "SUFFICIENT", "meal": "SUFFICIENT", "hotel": "SUFFICIENT"}
    return ResearchSelection(candidates=[CandidateChoice(place_id=key, reason="适合本任务的活动与地理安排") for key in ids],
                             coverage=[CandidateCoverage(category=role, status=statuses[role], reason="根据需求与已有候选比较后的判断") for role in ("activity", "meal", "hotel")],
                             rationale="按任务需要动态取舍，未使用按天数计算的固定配额")


@pytest.fixture
def fresh(repo, sample):
    sample[0].meals = []
    trip, run = repo.create("owner", CreateTrip(requirements=sample[0]))
    repo.claim(run["id"], "lease")
    return RunContext(trip["id"], run["id"], "owner", "lease", repo, None, None)


def test_facilities_and_scenic_interior_do_not_become_destinations(sample):
    pois = [poi("scenic", "灵隐寺"), poi("temple", "灵隐寺-天王殿", "110205", "scenic"),
            poi("hall", "灵隐寺-念佛堂", "110205", "scenic"), poi("incense", "灵隐寺-灵隐请香处", parent="scenic"),
            poi("pier", "三潭印月码头", "150300"), poi("parking", "灵隐寺停车场", "150904"),
            poi("ticket", "灵隐寺售票处", "070306"), poi("wetland", "西溪国家湿地公园")]
    pool = observation_candidates(sample[0], [observation(pois)])
    assert {p.id for p in pool["places"]} == {"scenic", "wetland"}


def test_new_scenery_does_not_evict_food_and_lodging(sample):
    first = observation([poi("meal", "杭州餐馆", "050100"), poi("hotel", "杭州酒店", "100100"), poi("wetland", "湿地公园")])
    last = observation([poi("root", "某湖景区")] + [poi(f"sub{i}", f"某湖景区-景点{i}", parent="root") for i in range(20)])
    pool = observation_candidates(sample[0], [first, last])
    assert pool["counts"]["meal"] == pool["counts"]["hotel"] == 1
    assert {p.id for p in pool["groups"]["meal"]} == {"meal"}
    assert len(pool["groups"]["activity"]) == 22
    assert pool["assessment_status"] == "PENDING"


def test_parent_cycles_do_not_hang_and_related_places_are_available(sample):
    req = sample[0].model_copy(update={"days": 2})
    pool = observation_candidates(req, [observation([poi("a", "甲景区", parent="b"), poi("b", "乙景区", parent="a"),
                                                         poi("c", "丙景区", parent="a"), poi("d", "独立公园")])])
    assert len(pool["groups"]["activity"]) == 4
    assert {"kind": "scenic_family", "place_ids": ["a", "b", "c"]} in pool["related_groups"]


def test_explicit_user_keep_is_not_silently_filtered(sample):
    req = sample[0]
    req.hard_constraints = [HardConstraint(id="keep", kind="keep", value="hall")]
    pool = observation_candidates(req, [observation([poi("hall", "某寺-天王殿", "110205", "parent")])])
    assert [p.id for p in pool["places"]] == ["hall"]
    assert pool["unresolved_keep"] == []


def test_facility_words_in_hotel_or_restaurant_names_are_not_filtered(sample):
    pool = observation_candidates(sample[0], [observation([poi("h", "西湖地铁站店酒店", "100100"), poi("m", "码头餐厅", "050100")])])
    assert {p.id for p in pool["places"]} == {"h", "m"}


def test_restaurant_branches_and_excluded_places(sample):
    req = sample[0].model_copy(update={"days": 2})
    req.hard_constraints = [HardConstraint(id="exclude", kind="exclude", value="被排除公园")]
    pool = observation_candidates(req, [observation([poi("a", "同一餐馆(一店)", "050100"), poi("b", "同一餐馆(二店)", "050100"),
                                                     poi("c", "另一餐馆", "050100"), poi("excluded", "被排除公园")])])
    assert len(pool["groups"]["meal"]) == 3
    assert {"kind": "same_brand", "place_ids": ["a", "b"]} in pool["related_groups"]
    assert "excluded" not in {p.id for p in pool["places"]}


def test_available_count_does_not_imply_sufficiency_or_a_fixed_quota(sample):
    req = sample[0].model_copy(update={"days": 30})
    pois = [poi(str(i), f"景区{i}") for i in range(30)] + [poi(f"m{i}", f"餐馆{i}", "050100") for i in range(20)] + [poi(f"h{i}", f"酒店{i}", "100100") for i in range(20)]
    pool = observation_candidates(req, [observation(pois)])
    assert len(pool["available_places"]) == 70
    assert not pool["discovery_complete"]
    assert pool["assessment_status"] == "PENDING"
    assert "targets" not in pool


async def invoke_batch(c, requests):
    raw = json.dumps({"requests": requests})
    return await search_pois.on_invoke_tool(ToolContext(context=c, tool_name="search_pois", tool_call_id="batch", tool_arguments=raw), raw)


async def test_batch_is_concurrent_bounded_and_deduplicated(fresh):
    c = fresh
    reached, release = asyncio.Event(), asyncio.Event()
    class Gaode:
        active = peak = calls = 0
        async def search(self, city, query, purpose):
            self.active += 1
            self.calls += 1
            self.peak = max(self.peak, self.active)
            if self.active == 3:
                reached.set()
            await release.wait()
            self.active -= 1
            code = {"activity": "110200", "meal": "050100", "hotel": "100100"}[purpose]
            return response([poi(query, query, code)])
    c.gaode = Gaode()
    requests = [{"query": "杭州 公园", "purpose": "activity"}, {"query": "公园", "purpose": "activity"},
                {"query": "餐馆", "purpose": "meal"}, {"query": "酒店", "purpose": "hotel"}]
    task = asyncio.create_task(invoke_batch(c, requests))
    await asyncio.wait_for(reached.wait(), 2)
    release.set()
    result = await task
    assert c.gaode.peak == c.gaode.calls == 3
    assert result["duplicates_removed"] == 1
    assert len(result["places"]) == 3
    assert len(json.dumps(result).encode()) < 20_000
    assert c.repository.run(c.task_run_id)["counters"]["poi_search"] == 3


async def test_duplicate_concurrent_single_queries_share_cache(fresh):
    c = fresh
    class Gaode:
        calls = 0
        async def search(self, *args):
            self.calls += 1
            await asyncio.sleep(.01)
            return response([poi("park", "公园")])
    c.gaode = Gaode()
    results = await asyncio.gather(search_one(c, "杭州 公园", "activity"), search_one(c, "公园", "activity"))
    assert c.gaode.calls == 1
    assert any(r.get("cache_hit") for r in results)


async def test_search_budget_survives_context_rebuild(fresh, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "poi_query_budget", 8)
    c = fresh
    class Gaode:
        calls = 0
        async def search(self, *args):
            self.calls += 1
            return response([poi("parking", "停车场", "150904")])
    c.gaode = Gaode()
    for i in range(8):
        await search_one(c, f"关键词{i}", "activity")
    rebuilt = RunContext(c.trip_id, c.task_run_id, c.user_id, c.lease, c.repository, c.gaode, None)
    result = await search_one(rebuilt, "第九次", "activity")
    assert result["skipped"] == "SEARCH_BUDGET_EXHAUSTED"
    assert c.gaode.calls == 8


async def test_four_places_do_not_automatically_stop_search(fresh):
    c = fresh
    data = observation([poi(str(i), f"独立公园{i}") for i in range(4)])
    c.repository.observe(c.task_run_id, c.lease, "seed", data)
    class Gaode:
        async def search(self, *args):
            return response([poi("extra", "新的公园")])
    c.gaode = Gaode()
    result = await search_one(c, "更多景点", "activity")
    assert result["status"] == "OK"
    assert "skipped" not in result
    assert c.repository.run(c.task_run_id)["counters"]["poi_search"] == 1


async def test_explicit_research_assessment_stops_discovery_and_can_reopen(fresh):
    c = fresh
    data = observation([poi(str(i), f"独立公园{i}") for i in range(4)] + [poi("m1", "餐馆甲", "050100"), poi("m2", "餐馆乙", "050100"), poi("h", "酒店", "100100")])
    c.repository.observe(c.task_run_id, c.lease, "seed", data)
    c.record_selection(decision(["0", "m1", "h"]))
    result = await search_one(c, "继续扩搜", "hotel")
    assert result["skipped"] == "CANDIDATES_SUFFICIENT"
    assert result["research_progress"]["recommended_action"] == "VERIFY_AND_REPORT"
    c.record_selection(decision(["0", "m1", "h"], {"activity": "NEEDS_MORE", "meal": "SUFFICIENT", "hotel": "SUFFICIENT"}))
    class Gaode:
        async def search(self, *args):
            return response([poi("extra", "更多候选")])
    c.gaode = Gaode()
    result = await search_one(c, "需要更多备选", "activity")
    assert "skipped" not in result
    assert not result["research_progress"]["discovery_complete"]


@pytest.mark.parametrize("activity_count,hotel_count", [(1, 0), (6, 3)])
def test_research_may_choose_different_counts_for_identical_requirements(fresh, activity_count, hotel_count):
    c = fresh
    raw = [poi(f"a{i}", f"公园{i}") for i in range(6)] + [poi("m", "餐馆", "050100")] + [poi(f"h{i}", f"酒店{i}", "100100") for i in range(3)]
    c.repository.observe(c.task_run_id, c.lease, "seed", observation(raw))
    ids = [f"a{i}" for i in range(activity_count)] + ["m"] + [f"h{i}" for i in range(hotel_count)]
    statuses = {"activity": "SUFFICIENT", "meal": "SUFFICIENT", "hotel": "SUFFICIENT" if hotel_count else "NOT_NEEDED"}
    selected = decision(ids, statuses)
    c.record_selection(selected)
    pool = c.candidate_pool()
    assert pool["counts"] == {"activity": activity_count, "meal": 1, "hotel": hotel_count}
    assert pool["discovery_complete"]
    assert pool["selection"] == selected.model_dump(mode="json")
    rebuilt = RunContext(c.trip_id, c.task_run_id, c.user_id, c.lease, c.repository, None, None)
    assert rebuilt.candidate_pool()["selection"] == selected.model_dump(mode="json")
    assert c.repository.artifacts(c.trip_id, "research")[-1]["payload"]["candidate_selection"] == selected.model_dump(mode="json")


def test_same_family_can_have_more_than_two_research_selected_places(fresh):
    c = fresh
    raw = [poi("parent", "大景区")] + [poi(str(i), f"独立体验{i}", parent="parent") for i in range(3)]
    c.repository.observe(c.task_run_id, c.lease, "seed", observation(raw))
    c.record_selection(decision(["0", "1", "2"], {"activity": "SUFFICIENT", "meal": "NOT_NEEDED", "hotel": "NOT_NEEDED"}))
    assert c.candidate_pool()["counts"]["activity"] == 3


@pytest.mark.parametrize("invalid", ["unknown_place", "insufficient_empty_category", "excluded_place"])
def test_invalid_selection_is_rejected_without_persisting(fresh, invalid):
    c = fresh
    c.repository.observe(c.task_run_id, c.lease, "seed", observation([poi("a", "公园")]))
    if invalid == "excluded_place":
        from app.persistence.models import TaskRun
        with c.repository.transaction() as s:
            req = dict(s.get(TaskRun, c.task_run_id).requirements)
            req["hard_constraints"] = [{"id": "exclude", "kind": "exclude", "value": "a"}]
            s.get(TaskRun, c.task_run_id).requirements = req
    selection = decision(["fake"] if invalid == "unknown_place" else ["a"])
    before = len(c.repository.observations(c.trip_id))
    with pytest.raises(ValueError):
        c.record_selection(selection)
    assert len(c.repository.observations(c.trip_id)) == before


def test_missing_required_place_cannot_be_overridden_by_sufficiency(sample):
    req = sample[0]
    req.meals = []
    req.hard_constraints = [HardConstraint(id="keep", kind="keep", value="必须保留")]
    pool = observation_candidates(req, [observation([poi("a", "公园")])])
    selected = apply_selection(req, pool, decision(["a"], {"activity": "SUFFICIENT", "meal": "NOT_NEEDED", "hotel": "NOT_NEEDED"}))
    assert not selected["discovery_complete"]
    assert selected["unresolved_keep"] == ["必须保留"]


def test_new_task_does_not_reuse_old_sufficiency_as_its_own_decision(fresh):
    c = fresh
    c.repository.observe(c.task_run_id, c.lease, "seed", observation([poi("a", "公园")]))
    c.record_selection(decision(["a"], {"activity": "SUFFICIENT", "meal": "NOT_NEEDED", "hotel": "NOT_NEEDED"}))
    c.repository.finish(c.task_run_id, c.lease, "PARTIAL")
    run = c.repository.message(c.trip_id, c.user_id, TripMessage(content="继续调整"))
    c.repository.claim(run["id"], "new-lease")
    new = RunContext(c.trip_id, run["id"], c.user_id, "new-lease", c.repository, None, None)
    assert new.candidate_pool()["assessment_status"] == "PENDING"
    assert not new.candidate_pool()["discovery_complete"]


async def test_paging_is_not_a_candidate_selection_limit(fresh):
    c = fresh
    c.repository.observe(c.task_run_id, c.lease, "seed", observation([poi(str(i), f"公园{i}") for i in range(25)]))
    ids, offset = [], 0
    while offset is not None:
        raw = json.dumps({"offset": offset, "limit": 10, "category": "activity"})
        page = await list_research_candidates.on_invoke_tool(ToolContext(context=c, tool_name="list_research_candidates", tool_call_id="page", tool_arguments=raw), raw)
        ids.extend(p["id"] for p in page["places"])
        offset = page["next_offset"]
    assert len(set(ids)) == 25
    assert c.candidate_pool()["assessment_status"] == "PENDING"


async def test_selection_tool_preserves_reasons(fresh):
    c = fresh
    c.repository.observe(c.task_run_id, c.lease, "seed", observation([poi("a", "公园")]))
    selection = decision(["a"], {"activity": "SUFFICIENT", "meal": "NOT_NEEDED", "hotel": "NOT_NEEDED"})
    raw = json.dumps({"selection": selection.model_dump(mode="json")})
    output = await set_research_candidates.on_invoke_tool(ToolContext(context=c, tool_name="set_research_candidates", tool_call_id="selection", tool_arguments=raw), raw)
    assert output["selection"] == selection.model_dump(mode="json")
    assert output["research_progress"]["discovery_complete"]


async def test_cancelling_batch_leaves_no_background_writes(fresh):
    c = fresh
    started = asyncio.Event()
    class Gaode:
        async def search(self, *args):
            started.set()
            await asyncio.sleep(30)
            return response([poi("park", "公园")])
    c.gaode = Gaode()
    task = asyncio.create_task(invoke_batch(c, [{"query": "公园", "purpose": "activity"}]))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not c.repository.observations(c.trip_id)
    assert not c.repository.artifacts(c.trip_id)


async def test_failed_batch_cancels_sibling_queries(fresh):
    c = fresh
    started, cancelled = asyncio.Event(), asyncio.Event()
    class Gaode:
        async def search(self, city, query, purpose):
            if purpose == "activity":
                await started.wait()
                raise RuntimeError("injected failure")
            started.set()
            try:
                await asyncio.sleep(30)
            finally:
                cancelled.set()
    c.gaode = Gaode()
    with pytest.raises(ExceptionGroup):
        await invoke_batch(c, [{"query": "公园", "purpose": "activity"}, {"query": "餐馆", "purpose": "meal"}])
    assert cancelled.is_set()
    assert not c.repository.observations(c.trip_id)


async def test_adapter_uses_requested_poi_category():
    params = []
    def handle(request):
        params.append(dict(request.url.params))
        return httpx.Response(200, json={"status": "1", "pois": []})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        gaode = GaodeAdapter("test-key", client)
        await gaode.search("杭州", "餐馆", "meal")
        await gaode.search("杭州", "酒店", "hotel")
    assert [p["types"] for p in params] == ["050000", "100000"]
    assert all(p["citylimit"] == "true" for p in params)
