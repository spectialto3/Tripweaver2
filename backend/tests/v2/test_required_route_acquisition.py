"""Real route edges are an application obligation, not a model turn budget."""
import asyncio
from datetime import timedelta
import json

import pytest

from app.application.route_acquisition import RouteComparison, compare_candidate_routes, enrich_plan_routes, has_nearby_lunch, required_edges
from app.contracts.trips import ToolResult, utcnow
from app.persistence.repository import BudgetExceeded, Conflict


def without_route_proof(c):
    facts = [f.model_copy(update={"expires_at": utcnow() - timedelta(seconds=1)}).model_dump(mode="json")
             for f in c.evidence().values() if f.field == "route"]
    c.repository.observe(c.task_run_id, c.lease, "expire-routes", {"facts": facts})
    c.projection.invalidate()


class Gaode:
    def __init__(self, status="OK", error=None):
        self.calls, self.concurrent, self.peak = [], 0, 0
        self.status, self.error = status, error

    async def route(self, origin, destination, mode, city):
        self.calls.append((origin, destination, mode, city))
        self.concurrent += 1
        self.peak = max(self.peak, self.concurrent)
        await asyncio.sleep(.01)
        self.concurrent -= 1
        now = utcnow()
        return ToolResult(status=self.status, source="https://restapi.amap.com/v3/direction/transit/integrated",
                          observed_at=now, expires_at=now + timedelta(hours=1), error=self.error,
                          data={"route": {"transits": [{"duration": "3600", "distance": "6000", "walking_distance": "300"}]}})


async def test_planning_comparison_supplies_actual_times_without_querying_far_lunch(execution):
    c, plan = execution
    without_route_proof(c)
    places = c.places()
    candidates = [places["p0"], places["p1"].model_copy(update={"longitude": 120.11}),
                  places["p0"].model_copy(update={"id": "visit", "longitude": 120.12}),
                  places["p1"].model_copy(update={"id": "far", "longitude": 120.25})]
    c.repository.observe(c.task_run_id, c.lease, "route-candidates",
                         {"places": [place.model_dump(mode="json") for place in candidates]})
    c.projection.invalidate()
    c.gaode = Gaode()

    assert has_nearby_lunch(candidates)
    assert not has_nearby_lunch([candidates[0], candidates[-1]])
    pairs = [("p0", "p1"), ("p1", "p0"), ("visit", "p1"), ("p1", "visit"), ("p0", "visit"), ("visit", "p0")]
    result = await compare_candidate_routes(c, [RouteComparison(from_place_id=a, to_place_id=b,
        mode="transit", on=c.requirements.start_date) for a, b in pairs], {place.id for place in candidates})
    options = result["routes"]
    assert {(option["from"], option["to"]) for option in options} == {
        ("p0", "p1"), ("p1", "p0"), ("visit", "p1"), ("p1", "visit"), ("p0", "visit"), ("visit", "p0")}
    assert all(option["minutes"] == 60 and option["evidence_id"] in c.evidence() for option in options)
    assert len(c.gaode.calls) == 6 and c.gaode.peak <= 3

    plan.days[0].activities = plan.days[0].activities[:2]
    plan.days[0].routes = []
    checked = await enrich_plan_routes(c, plan)
    assert len(c.gaode.calls) == 6  # The chosen route uses the comparison proof.
    assert checked.days[0].routes[0].duration_minutes == 60


async def test_optional_comparison_leaves_http_budget_for_draft_routes(execution, monkeypatch):
    from app.config import get_settings

    c, _ = execution
    c.gaode = Gaode()
    monkeypatch.setattr(get_settings(), "amap_http_budget", 4)
    result = await compare_candidate_routes(c, [RouteComparison(from_place_id=a, to_place_id=b,
        mode="transit", on=c.requirements.start_date) for a, b in [("p0", "p1"), ("p1", "p0")]], set(c.places()))
    assert result["routes"][0]["minutes"] == 30
    assert result["routes"][1]["status"] == "UNKNOWN"
    assert c.gaode.calls == []


async def test_missing_leg_records_use_saved_real_edge_proof(execution):
    c, original = execution
    plan = original.model_copy(deep=True)
    plan.days[0].routes = []
    enriched = await enrich_plan_routes(c, plan)
    assert len(required_edges(enriched)) == len(enriched.days[0].routes) == 2
    assert [r.evidence_ids for r in enriched.days[0].routes] == [["r0"], ["r1"]]
    assert all(r.duration_minutes == 30 and r.distance_meters == 2000 and r.buffer_minutes >= 15 for r in enriched.days[0].routes)
    assert plan.days[0].routes == [] and enriched.days[0].activities == plan.days[0].activities


async def test_routes_are_queried_after_planning_soft_threshold(execution):
    c, plan = execution
    without_route_proof(c)
    plan.days[0].routes = []
    c.gaode = Gaode()
    c.repository.record_model_usage(c.task_run_id, c.lease, 72000, 0, 100000)
    enriched = await enrich_plan_routes(c, plan)
    assert len(c.gaode.calls) == 2 and c.gaode.peak == 2
    assert all(r.mode == "transit" and r.duration_minutes == 60 and r.distance_meters == 6000 for r in enriched.days[0].routes)
    facts = c.evidence()
    assert all(facts[r.evidence_ids[0]].field == "route" for r in enriched.days[0].routes)


async def test_global_exhaustion_keeps_missing_edges_unknown_without_api(execution):
    from app.application.budget_policy import effective_token_budget

    c, plan = execution
    without_route_proof(c)
    plan.days[0].routes = []
    c.gaode = Gaode()
    limit = effective_token_budget(c)
    c.repository.record_model_usage(c.task_run_id, c.lease, limit, 0, limit)
    enriched = await enrich_plan_routes(c, plan)
    assert c.gaode.calls == [] and enriched.days[0].routes == []
    event = c.repository.events(c.task_run_id)[-1]
    assert event["payload"]["required_edges"] == 2
    assert all(x["code"] == "MODEL_BUDGET_EXHAUSTED" for x in event["payload"]["unresolved_edges"])


async def test_unconfirmed_provider_does_not_invent_route(execution):
    c, plan = execution
    without_route_proof(c)
    plan.days[0].routes = []
    c.gaode = Gaode(status="UNKNOWN", error="没有可用公交")
    enriched = await enrich_plan_routes(c, plan)
    assert len(c.gaode.calls) == 2 and enriched.days[0].routes == []
    assert c.repository.events(c.task_run_id)[-1]["payload"]["confirmed_edges"] == 0


@pytest.mark.parametrize("scenario, expected_modes", [
    ("short_no_transit", ["transit", "walking"]),
    ("walking_unavailable", ["transit", "walking"]),
    ("long_no_transit", ["transit"]),
    ("walking_disallowed", ["transit"]),
    ("provider_error", ["transit"]),
    ("invalid_transit_path", ["transit"]),
])
async def test_short_empty_transit_uses_only_permitted_real_walking_proof(execution, monkeypatch, scenario, expected_modes):
    from app.domain.coverage_policy import CoveragePolicy

    c, plan = execution
    without_route_proof(c)
    plan.days[0].activities = plan.days[0].activities[:2]
    plan.days[0].routes = []
    if scenario == "walking_disallowed":
        monkeypatch.setattr(CoveragePolicy, "allows_mode", lambda self, mode: mode == self.transportation)

    class NearbyRoutes:
        def __init__(self):
            self.calls = []

        async def route(self, origin, destination, mode, city):
            self.calls.append(mode)
            now = utcnow()
            if mode == "transit":
                data = {"status": "1", "infocode": "10000", "count": "0",
                        "route": {"distance": "96", "transits": []}}
                status = "OK"
                if scenario == "long_no_transit":
                    data["route"]["distance"] = "1600"
                elif scenario == "provider_error":
                    status = "ERROR"
                    data.update(status="0", infocode="10003")
                elif scenario == "invalid_transit_path":
                    data.update(count="1")
                    data["route"]["transits"] = [{}]
                endpoint = "transit/integrated"
            else:
                status = "UNKNOWN" if scenario == "walking_unavailable" else "OK"
                data = {"route": {"paths": [{"duration": "180", "distance": "120"}]}}
                endpoint = "walking"
            return ToolResult(status=status, data=data,
                              source=f"https://restapi.amap.com/v3/direction/{endpoint}",
                              observed_at=now, expires_at=now + timedelta(hours=1))

    c.gaode = NearbyRoutes()
    enriched = await enrich_plan_routes(c, plan)
    assert c.gaode.calls == expected_modes
    if scenario == "short_no_transit":
        leg = enriched.days[0].routes[0]
        assert leg.mode == "walking"
        assert leg.duration_minutes == 3 and leg.distance_meters == 120
        fact = c.evidence()[leg.evidence_ids[0]]
        assert fact.entity_id == "p0:p1:walking"
        assert fact.source_url.endswith("/walking")
    else:
        assert enriched.days[0].routes == []


async def test_route_http_budget_error_does_not_discard_generated_plan(execution):
    c, plan = execution
    without_route_proof(c)
    plan.days[0].routes = []

    class Exhausted:
        async def route(self, *args):
            raise BudgetExceeded("http")
    c.gaode = Exhausted()
    enriched = await enrich_plan_routes(c, plan)
    assert enriched.days[0].activities == plan.days[0].activities and enriched.days[0].routes == []


@pytest.mark.parametrize("error", [RuntimeError("provider error"), asyncio.CancelledError(), Conflict("lost lease")])
async def test_route_supplier_error_preserves_draft_but_fencing_and_cancel_propagate(execution, error):
    c, plan = execution
    without_route_proof(c)
    plan.days[0].routes = []
    class Broken:
        async def route(self, *args):
            raise error
    c.gaode = Broken()
    if isinstance(error, (Conflict, asyncio.CancelledError)):
        with pytest.raises(type(error)):
            await enrich_plan_routes(c, plan)
    else:
        enriched = await enrich_plan_routes(c, plan)
        assert enriched.days[0].activities == plan.days[0].activities and enriched.days[0].routes == []
        assert c.repository.events(c.task_run_id)[-1]["payload"]["unresolved_edges"][0]["code"] == "ROUTE_QUERY_ERROR"


async def test_cancellation_or_lost_lease_never_becomes_unknown(execution):
    c, plan = execution
    c.repository.cancel(c.task_run_id, c.user_id)
    with pytest.raises(Conflict):
        await enrich_plan_routes(c, plan)


async def test_real_duration_preserves_planning_times_and_reports_conflict(execution):
    from app.contracts.trips import ResearchReport
    from app.domain.services import ValidationEngine

    c, plan = execution
    plan.changed_dates = [plan.days[0].date]
    activities = plan.days[0].activities
    activities[1].start = activities[0].end + timedelta(minutes=5)
    activities[1].end = activities[1].start + timedelta(hours=1)
    enriched = await enrich_plan_routes(c, plan)
    assert enriched.days[0].activities == plan.days[0].activities
    reports = [ResearchReport.model_validate(c.repository.artifact(key, c.trip_id, "research")["payload"])
               for key in plan.report_ids]
    validation = ValidationEngine().validate(enriched, c.requirements, reports, c.evidence())
    assert any(issue.rule == "schedule" and issue.verdict == "FAIL" for issue in validation.issues)


async def test_route_acquisition_does_not_reschedule_lunch_or_outgoing_departure(execution):
    c, plan = execution
    plan.changed_dates = [plan.days[0].date]
    activities = plan.days[0].activities
    activities[1].start = activities[0].end + timedelta(minutes=5)
    activities[1].end = activities[1].start + timedelta(hours=1)
    outgoing = plan.days[0].routes[1]
    outgoing.departure_at = activities[1].end
    original_departure = outgoing.departure_at
    enriched = await enrich_plan_routes(c, plan)
    assert enriched.days[0].activities == plan.days[0].activities
    assert enriched.days[0].routes[1].departure_at == original_departure
    assert outgoing.departure_at == original_departure


async def test_unshifted_activity_keeps_its_departure_reference(execution):
    c, plan = execution
    plan.changed_dates = [plan.days[0].date]
    departure = plan.days[0].activities[1].end
    plan.days[0].routes[1].departure_at = departure
    enriched = await enrich_plan_routes(c, plan)
    assert enriched.days[0].routes[1].departure_at == departure


async def test_focused_revision_does_not_move_other_activity(execution):
    c, plan = execution
    plan.changed_dates = [plan.days[0].date]
    c.repository.update_workflow(c.task_run_id, c.lease, revision_intent={"target_activity_ids": ["a1"]})
    original_start = plan.days[0].activities[2].start
    plan.days[0].activities[1].end = original_start - timedelta(minutes=5)
    enriched = await enrich_plan_routes(c, plan)
    assert enriched.days[0].activities[2].start == original_start


async def test_explicit_activity_start_is_not_silently_shifted(execution):
    c, plan = execution
    plan.changed_dates = [plan.days[0].date]
    c.repository.update_workflow(c.task_run_id, c.lease, revision_intent={"target_activity_ids": ["a1"], "target_start_time": "10:05"})
    activities = plan.days[0].activities
    activities[1].start = activities[0].end + timedelta(minutes=5)
    activities[1].end = activities[1].start + timedelta(hours=1)
    enriched = await enrich_plan_routes(c, plan)
    assert enriched.days[0].activities == plan.days[0].activities


async def test_local_revision_keeps_undeclared_day_routes_and_activities_identical(execution):
    c, plan = execution
    plan.base_plan_id = "base-plan"
    plan.changed_dates = []
    plan.days[0].routes[1].departure_at = plan.days[0].activities[0].start
    without_route_proof(c)
    c.gaode = Gaode()
    enriched = await enrich_plan_routes(c, plan)
    assert enriched.days == plan.days
    assert c.gaode.calls == []
    assert all(edge["code"] == "UNCHANGED_DAY_SCOPE" for edge in c.repository.events(c.task_run_id)[-1]["payload"]["unresolved_edges"])


async def test_cross_day_edge_is_acquired_and_stored_on_departure_day(execution):
    c, plan = execution
    following = plan.days[0].model_copy(deep=True)
    following.date += timedelta(days=1)
    following.activities = [following.activities[0]]
    following.activities[0].id = "next-a"
    following.activities[0].start += timedelta(days=1)
    following.activities[0].end += timedelta(days=1)
    following.routes = []
    plan.days.append(following)
    c.gaode = Gaode()
    enriched = await enrich_plan_routes(c, plan)
    cross = next(r for r in enriched.days[0].routes if r.to_activity_id == "next-a")
    assert cross.from_activity_id == "a2" and len(c.gaode.calls) == 1
    assert len(enriched.days[1].routes) == 0


async def test_cross_day_acquisition_preserves_both_days_and_departure(execution):
    c, plan = execution
    first = plan.days[0]
    following = first.model_copy(deep=True)
    following.date += timedelta(days=1)
    following.activities = [following.activities[0]]
    following.activities[0].id = "next-a"
    following.activities[0].start += timedelta(days=1)
    following.activities[0].end += timedelta(days=1)
    following.routes = []
    plan.days.append(following)
    plan.base_plan_id = "base-plan"
    plan.changed_dates = [first.date]
    original_end = first.activities[-1].end
    first.activities[1].end = first.activities[-1].start - timedelta(minutes=15)
    cross = first.routes[-1].model_copy(update={"id": "cross", "from_activity_id": "a2",
        "to_activity_id": "next-a", "departure_at": original_end, "evidence_ids": []})
    first.routes.append(cross)
    c.gaode = Gaode()
    enriched = await enrich_plan_routes(c, plan)
    actual = next(route for route in enriched.days[0].routes if route.id == "cross")
    assert enriched.days[0].activities == plan.days[0].activities
    assert actual.departure_at == original_end
    assert enriched.days[1] == following


async def test_unproved_walking_mode_cannot_override_confirmed_transit_policy(execution):
    c, plan = execution
    plan.days[0].activities = plan.days[0].activities[:2]
    plan.days[0].routes = plan.days[0].routes[:1]
    plan.days[0].routes[0].mode = "walking"
    enriched = await enrich_plan_routes(c, plan)
    assert enriched.days[0].routes[0].mode == "transit"
    assert enriched.days[0].routes[0].evidence_ids == ["r0"]
    assert enriched.days[0].activities == plan.days[0].activities
    assert c.repository.events(c.task_run_id)[-1]["payload"]["mode_corrections"][0]["code"] == "UNSUPPORTED_ROUTE_MODE"


async def test_proved_walking_choice_is_reused_without_changing_schedule(execution):
    c, plan = execution
    plan.days[0].activities = plan.days[0].activities[:2]
    plan.days[0].routes = plan.days[0].routes[:1]
    proof = c.evidence()["r0"].model_copy(update={"id": "walk", "entity_id": "p0:p1:walking"})
    c.repository.observe(c.task_run_id, c.lease, "walking-comparison", {"facts": [proof.model_dump(mode="json")]})
    c.projection.invalidate()
    plan.days[0].routes[0].mode = "walking"
    plan.days[0].routes[0].evidence_ids = [proof.id]
    c.gaode = Gaode()
    enriched = await enrich_plan_routes(c, plan)
    assert c.gaode.calls == []
    assert enriched.days[0].routes[0].mode == "walking"
    assert enriched.days[0].activities == plan.days[0].activities


async def test_disallowed_mode_is_preserved_for_independent_validation(execution):
    c, plan = execution
    plan.days[0].activities = plan.days[0].activities[:2]
    plan.days[0].routes = plan.days[0].routes[:1]
    plan.days[0].routes[0].mode = "driving"
    c.gaode = Gaode()
    enriched = await enrich_plan_routes(c, plan)
    assert enriched.days[0].routes == plan.days[0].routes
    assert c.gaode.calls == []
    assert c.repository.events(c.task_run_id)[-1]["payload"]["unresolved_edges"][0]["code"] == "DISALLOWED_ROUTE_MODE"
