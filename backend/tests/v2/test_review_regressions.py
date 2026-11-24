"""Adversarial cases from the architecture review. No external or paid calls."""
import asyncio
from datetime import timedelta
import json
from types import SimpleNamespace

from agents import RunContextWrapper
from agents.tool_context import ToolContext
import httpx
import pytest

from app.application.execution import TripExecutionController
from app.contracts.trips import HardConstraint, ToolResult, utcnow
from app.domain.evaluation import audit_result
from app.domain.services import ValidationEngine
from app.persistence.models import TaskRun
from app.tools.travel import poi_payload, route_impl, verify_public_fact


def constrain(req, plan, kind, value):
    req.hard_constraints = [HardConstraint(id="hard", kind=kind, value=value)]
    plan.requirements = req.model_copy(deep=True)


async def invoke(tool, context, data):
    raw = json.dumps(data)
    output = await tool.on_invoke_tool(ToolContext(context=context, tool_name=tool.name, tool_call_id="test", tool_arguments=raw), raw)
    return json.loads(output) if isinstance(output, str) else output


@pytest.mark.parametrize("kind,value,title,expected", [
    ("exclude", "西湖", "普通景点", "FAIL"),
    ("keep", "故宫", "故宫", "FAIL"),
    ("keep", "西湖", "普通景点", "PASS"),
    ("exclude", "故宫", "故宫", "PASS"),
])
def test_titles_cannot_change_place_constraints(sample, kind, value, title, expected):
    req, plan, report, facts = sample
    constrain(req, plan, kind, value)
    plan.days[0].activities[0].title = title
    assert ValidationEngine().validate(plan, req, [report], facts).verdict == expected


def test_partial_name_is_not_a_verified_alias(sample):
    req, plan, report, facts = sample
    constrain(req, plan, "keep", "故宫")
    report.places[0].name = "故宫纪念品店"
    assert ValidationEngine().validate(plan, req, [report], facts).verdict == "UNKNOWN"


@pytest.mark.parametrize("distance,expected", [(3000, "FAIL"), (100, "PASS"), (None, "UNKNOWN"), (-1, "UNKNOWN"), (float('nan'), "UNKNOWN")])
def test_transit_walking_counts(sample, distance, expected):
    req, plan, report, facts = sample
    constrain(req, plan, "max_walking_km", "1")
    internal = facts["f0"].model_copy(update={"id": "internal", "field": "walking_distance", "value": "0"})
    facts[internal.id] = internal
    plan.days[0].activities[0].evidence_ids.append(internal.id)
    for key in ("r0", "r1"):
        raw = json.loads(facts[key].value)
        if distance is not None:
            raw["walking_distance_meters"] = distance
        facts[key].value = json.dumps(raw)
    assert ValidationEngine().validate(plan, req, [report], facts).verdict == expected


def test_cross_day_transit_walking_counts(sample):
    from app.contracts.trips import RouteLeg
    req, plan, report, facts = sample
    req.days = 2
    req.end_date += timedelta(days=1)
    constrain(req, plan, "max_walking_km", "1")
    second = plan.days[0].model_copy(deep=True)
    second.date += timedelta(days=1)
    for a in second.activities:
        a.id = "next-" + a.id
        a.start += timedelta(days=1)
        a.end += timedelta(days=1)
    for r in second.routes:
        r.id = "next-" + r.id
        r.from_activity_id = "next-" + r.from_activity_id
        r.to_activity_id = "next-" + r.to_activity_id
    plan.days.append(second)
    for key in ("r0", "r1"):
        raw = json.loads(facts[key].value) | {"walking_distance_meters": 0}
        facts[key].value = json.dumps(raw)
    facts["internal"] = facts["f0"].model_copy(update={"id": "internal", "field": "walking_distance", "value": "0"})
    for day in plan.days:
        day.activities[0].evidence_ids.append("internal")
    facts["overnight"] = facts["r0"].model_copy(update={"id": "overnight", "entity_id": "p2:p0:transit",
                                                     "value": json.dumps({"duration_minutes": 30, "distance_meters": 10000, "walking_distance_meters": 3000})})
    plan.days[0].routes.append(RouteLeg(id="overnight", from_activity_id="a2", to_activity_id="next-a0", mode="transit",
                                      duration_minutes=30, distance_meters=10000, evidence_ids=["overnight"]))
    result = ValidationEngine().validate(plan, req, [report], facts)
    assert result.verdict == "FAIL"
    assert any(i.rule == "hard" and i.verdict == "FAIL" for i in result.issues)


@pytest.mark.parametrize("second_date,opening,expected", [("2026-11-02", "11:00", "PASS"), ("2026-11-01", "11:00", "UNKNOWN"), ("2026-11-01", "08:00", "PASS")])
def test_hours_select_date_and_detect_conflict(sample, second_date, opening, expected):
    req, plan, report, facts = sample
    facts.pop("baseline-hours-0", None)
    for key, day, start in [("hours1", "2026-11-01", "08:00"), ("hours2", second_date, opening)]:
        facts[key] = facts["f0"].model_copy(update={"id": key, "field": "opening_hours", "value": json.dumps({"date": day, "open": start, "close": "18:00"})})
    assert ValidationEngine().validate(plan, req, [report], facts).verdict == expected


@pytest.mark.parametrize("field,value,quote,expected", [
    ("accessibility", "无障碍", "西湖景区暂未提供无障碍设施，请自行安排。", "UNKNOWN"),
    ("accessibility", "无障碍", "西湖景区提供无障碍设施，但是入口暂停使用。", "UNKNOWN"),
    ("accessibility", "无障碍", "如果西湖景区提供无障碍设施，请提前咨询。", "UNKNOWN"),
    ("accessibility", "无障碍", "西湖景区提供无障碍设施的消息不实。", "UNKNOWN"),
    ("accessibility", "无障碍", "西湖景区提供无障碍设施。", "OK"),
    ("dietary", "无麸质", "西湖餐厅不提供无麸质餐食。", "UNKNOWN"),
    ("dietary", "无麸质", "西湖餐厅提供无麸质餐食。", "OK"),
    ("accessibility", "无障碍", "另一景区提供无障碍设施。", "UNKNOWN"),
])
async def test_excerpt_polarity_and_entity(execution, monkeypatch, field, value, quote, expected):
    c, _ = execution
    if field == "dietary":
        # A restaurant's menu is not evidence about an adjacent scenic place.
        # This positive/negative polarity pair must use a restaurant identity.
        restaurant = c.places()["p0"].model_copy(update={"name": "西湖餐厅", "category": "餐饮"})
        c.repository.observe(c.task_run_id, c.lease, "restaurant-identity", {"places": [restaurant.model_dump(mode="json")]})
        c.projection.invalidate()
        quote = quote.replace("西湖不提供", "西湖餐厅不提供")
    from app import config
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(verified_source_domains="example.gov.cn"))
    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<p>西湖资料</p><p>" + quote + "</p>"))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    result = await invoke(verify_public_fact, c, {"place_id": "p0", "source_url": "https://example.gov.cn/info", "field": field, "quote": quote, "value": value})
    assert result["status"] == expected
    if expected == "UNKNOWN":
        assert result["facts"] == []
    else:
        assert result["facts"][0]["status"] == "VERIFIED"


def result(status="OK", data=None):
    now = utcnow()
    return ToolResult(status=status, data=data, source="https://restapi.amap.com/v3/place/text", observed_at=now, expires_at=now + timedelta(hours=1))


def test_compact_output_raw_storage_and_atomic_checkpoint(execution):
    c, _ = execution
    raw = {"pois": [{"id": "p0", "name": "西湖", "location": "120.1,30.2", "type": "景区", "photos": ["x" * 100_000]}]}
    response = result(data=raw)
    facts, places = poi_payload(c, response)
    output = c.save("search_poi", ["杭州", "西湖"], response, facts, places)
    assert len(json.dumps(output).encode()) < 20_000
    assert "photos" not in json.dumps(output)
    assert c.repository.observations(c.trip_id)[-1]["payload"]["data"] == raw
    reports = c.repository.artifacts(c.trip_id, "research")
    assert reports[-1]["idempotency_key"].startswith("checkpoint:")
    assert reports[-1]["payload"]["places"]
    assert reports[-1]["payload"]["missing_facts"]
    assert c.cached("search_poi", ["杭州", "西湖"])["facts"] == output["facts"]
    assert len(c.repository.snapshot(c.trip_id, c.user_id)["research"]) == 2


def test_legacy_cache_is_compacted_and_bounded(execution):
    c, _ = execution
    raw = {"id": "p0", "name": "西湖", "photos": ["x" * 100_000]}
    facts = [{"id": str(i), "field": "poi", "value": json.dumps(raw)} for i in range(100)]
    output = c.present({"status": "OK", "facts": facts})
    assert "photos" not in json.dumps(output)
    assert len(json.dumps(output).encode()) < 20_000
    assert output["omitted_count"] == 88


def test_legacy_raw_facts_do_not_reinflate_checkpoints(execution):
    c, _ = execution
    raw = {"id": "p0", "name": "西湖", "photos": ["x" * 100_000]}
    fact = c.evidence()["f0"].model_copy(update={"value": json.dumps(raw)})
    payload = {"facts": [fact.model_dump(mode="json")], "places": [p.model_dump(mode="json") for p in c.places().values()]}
    c.repository.observe(c.task_run_id, c.lease, "legacy", payload)
    c.save("weather", [], result("UNKNOWN"))
    report = c.repository.artifacts(c.trip_id, "research")[-1]["payload"]
    assert len(json.dumps(report).encode()) < 20_000
    # All other report facts are from the initial fixture, so check the compact
    # legacy fact in isolation against its unmodified raw observation.
    report["facts"] = [f for f in report["facts"] if f["id"] == fact.id]
    quality = audit_result("PARTIAL", c.requirements, None, [report], [payload])
    assert quality["unsupported_verified_count"] == 0


@pytest.mark.parametrize("status", ["UNKNOWN", "ERROR"])
async def test_adapter_failure_retains_observations_and_partial(execution, status):
    c, _ = execution
    from app.tools.travel import search_poi
    class FailedGaode:
        async def search(self, *args):
            return result(status)
    c.gaode = FailedGaode()
    output = await invoke(search_poi, c, {"query": "西湖"})
    assert output["status"] == status
    assert c.repository.observations(c.trip_id)[0]["payload"]["places"]
    assert any(a["payload"]["places"] for a in c.repository.artifacts(c.trip_id, "research"))
    assert not c.repository.versions(c.trip_id)


async def test_transit_adapter_preserves_walking(execution):
    c, _ = execution
    class Gaode:
        async def route(self, *args):
            return result(data={"route": {"transits": [{"duration": "1800", "distance": "10000", "walking_distance": "3000"}]}})
    c.gaode = Gaode()
    output = await route_impl(c, "p0", "p1", "transit")
    assert json.loads(output["facts"][0]["value"])["walking_distance_meters"] == 3000


async def test_excerpt_cannot_remove_negated_paragraph_context(execution, monkeypatch):
    c, _ = execution
    from app import config
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(verified_source_domains="example.gov.cn"))
    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<p>据说西湖景区提供无障碍设施。但该消息不实。</p>"))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    output = await invoke(verify_public_fact, c, {"place_id": "p0", "source_url": "https://example.gov.cn/info", "field": "accessibility",
                                                "quote": "西湖景区提供无障碍设施。", "value": "无障碍"})
    assert output["status"] == "UNKNOWN"
    assert output["facts"] == []


def test_cancelled_tool_cannot_save_checkpoint(execution):
    from app.persistence.repository import Conflict
    c, _ = execution
    before = len(c.repository.artifacts(c.trip_id))
    c.repository.cancel(c.task_run_id, c.user_id)
    with pytest.raises(Conflict):
        c.save("weather", [], result("UNKNOWN"))
    assert len(c.repository.artifacts(c.trip_id)) == before


async def test_empty_timeout_has_public_error_and_partial(execution):
    c, _ = execution
    class TimeoutRuntime:
        async def run_manager(self, controller, intent):
            raise TimeoutError()
    await TripExecutionController(c, TimeoutRuntime()).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "PARTIAL"
    assert "时间" in run["error"]
    failure = c.repository.events(c.task_run_id)[-1]["payload"]["failure"]
    assert failure["code"] == "RUN_TIMEOUT"
    assert failure["partial_artifact_ids"]
    assert not c.repository.versions(c.trip_id)


async def test_actual_deadline_preserves_checkpoint(execution):
    c, _ = execution
    c.save("weather", [], result("UNKNOWN"))
    with c.repository.transaction() as s:
        s.get(TaskRun, c.task_run_id).deadline_at = utcnow() + timedelta(seconds=.1)
    class SlowRuntime:
        async def run_manager(self, controller, intent):
            await asyncio.sleep(10)
    await TripExecutionController(c, SlowRuntime()).execute()
    assert c.repository.run(c.task_run_id)["status"] == "PARTIAL"
    assert c.repository.events(c.task_run_id)[-1]["payload"]["failure"]["code"] == "RUN_TIMEOUT"


async def test_too_short_research_exits_without_starting(execution, monkeypatch, offline_sdk_model):
    from app.agents.v2.runtime import SDKRuntime, ResearchExit
    c, _ = execution
    c.save("weather", [], result("UNKNOWN"))
    runtime = SDKRuntime(c, None, offline_sdk_model)
    async def slow(ctx, raw):
        await asyncio.sleep(10)
    tool = SimpleNamespace(on_invoke_tool=slow)
    runtime._bounded(tool, "research", 4)
    monkeypatch.setattr(type(c), "remaining_seconds", property(lambda self: 60.01))
    with pytest.raises(ResearchExit):
        await tool.on_invoke_tool(RunContextWrapper(context=c), json.dumps({"trip_id": c.trip_id, "goal": "研究"}))
    assert "research" not in c.repository.run(c.task_run_id)["counters"]
    assert any(a["payload"]["places"] for a in c.repository.artifacts(c.trip_id, "research"))
    assert c.repository.run(c.task_run_id)["status"] == "RUNNING"


def test_evaluator_rejects_false_completed_and_forgery(sample):
    req, plan, report, facts = sample
    observations = [{"facts": [f.model_dump(mode="json") for f in facts.values()], "places": [p.model_dump(mode="json") for p in report.places]}]
    constrain(req, plan, "exclude", "西湖")
    plan.days[0].activities[0].title = "普通景点"
    report.facts.append(report.facts[0].model_copy(update={"id": "invented"}))
    quality = audit_result("COMPLETED", req, plan.model_dump(mode="json"), [report.model_dump(mode="json")], observations)
    assert quality["false_completed"]
    assert quality["unsupported_verified_count"] == 1
    assert "place_constraint" in quality["errors"]


def test_evaluator_preservation_uses_expected_dates(sample):
    req, plan, report, facts = sample
    base = plan.model_dump(mode="json")
    plan.days[0].activities[0].title = "改掉未授权日期"
    # A model cannot authorize itself by declaring every date changed.
    plan.changed_dates = [plan.days[0].date]
    quality = audit_result("COMPLETED", req, plan.model_dump(mode="json"), [], [], base=base, preserve_dates=[str(req.start_date)])
    assert quality["preservation_passed"] is False
    assert "unchanged_day_modified" in quality["errors"]


@pytest.mark.parametrize("remove_routes", [False, True])
def test_evaluator_accepts_valid_but_rejects_unroutable_completed(sample, remove_routes):
    req, plan, report, facts = sample
    if remove_routes:
        plan.days[0].routes = []
    observations = [{"facts": [f.model_dump(mode="json") for f in facts.values()], "places": [p.model_dump(mode="json") for p in report.places]}]
    quality = audit_result("COMPLETED", req, plan.model_dump(mode="json"), [report.model_dump(mode="json")], observations)
    assert quality["passed"] is not remove_routes
    assert quality["false_completed"] is remove_routes
