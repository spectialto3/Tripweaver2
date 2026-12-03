"""Acquire required itinerary edges independently from model tool-loop budgets."""
from __future__ import annotations

import asyncio
from datetime import timedelta
from itertools import combinations
import math
from datetime import date
from typing import Literal

from ..contracts.trips import Contract, PlanDraft, RouteLeg, utcnow
from ..domain.coverage_policy import CoveragePolicy
from ..domain.evidence_requirements import FactCodec
from ..domain.research import place_role
from ..domain.geography import distance_meters
from ..domain.transfer_time import transfer_minutes
from ..persistence.repository import BudgetExceeded, Conflict, digest


def short_day_with_lunch(requirements):
    return (requirements.days == 1 and requirements.activity_required
            and "lunch" in requirements.meals and requirements.overnight is not True)


class RouteComparison(Contract):
    from_place_id: str
    to_place_id: str
    mode: Literal["walking", "transit", "driving"]
    on: date


async def compare_candidate_routes(context, requests, allowed_ids):
    """Compare model-chosen edges in parallel, reusing real date-valid evidence.

    No geographical shortlist is imposed here. Planning may compare a complete
    A → lunch → B chain, alternatives, hotels or a changed day of a longer trip.
    """
    from ..tools.travel import route_impl
    c = context
    c.check()
    policy = CoveragePolicy.from_requirements(c.requirements)
    requests = list(dict.fromkeys(request.model_dump_json() for request in requests))
    requests = [RouteComparison.model_validate_json(raw) for raw in requests]
    end = c.requirements.start_date + timedelta(days=c.requirements.days)
    if not 1 <= len(requests) <= 8:
        return {"status": "REJECTED", "reason": "一次比较 1 至 8 条有方向的路线。"}
    if any(request.from_place_id not in allowed_ids or request.to_place_id not in allowed_ids
           or not policy.allows_mode(request.mode)
           or not c.requirements.start_date <= request.on < end for request in requests):
        return {"status": "REJECTED", "reason": "只能比较当前候选或基础行程地点、已允许交通方式和旅行日期。"}
    # Leave supplier capacity for the actual saved itinerary. A single tool
    # batch reserves its worst-case retry cost before starting concurrent work.
    delivery_reserve = max(6, c.requirements.days * 6)
    lookups = max(0, (c.budget_state()["http_remaining"] - delivery_reserve) // 3)
    slots = asyncio.Semaphore(3)
    locks = {}
    state = c.repository.workflow_state(c.task_run_id)
    attempted = set(state.get("route_comparison_attempts", []))
    reserved = []

    async def compare(request):
        entity = f"{request.from_place_id}:{request.to_place_id}:{request.mode}"
        proof = find_route_proof(c, entity, request.on)
        reason = "NOT_CONFIRMED"
        key = f"{entity}:{request.on}"
        if proof is None and key in reserved:
            async with locks.setdefault(entity, asyncio.Lock()):
                if find_route_proof(c, entity, request.on) is None:
                    async with slots:
                        try:
                            await route_impl(c, request.from_place_id, request.to_place_id, request.mode)
                        except Conflict:
                            raise
                        except Exception:
                            reason = "PROVIDER_UNAVAILABLE"
            proof = find_route_proof(c, entity, request.on)
        elif proof is None:
            reason = "ALREADY_ATTEMPTED" if key in attempted else "RESERVED_FOR_DELIVERY"
        row = {"from": request.from_place_id, "to": request.to_place_id,
               "mode": request.mode, "date": str(request.on)}
        if proof:
            fact, value = proof
            row.update(status="VERIFIED", minutes=math.ceil(value["duration_minutes"]),
                       min_gap_minutes=transfer_minutes(value["duration_minutes"]), evidence_id=fact.id)
        else:
            row.update(status="UNKNOWN", reason=reason)
        return row

    for request in requests:
        entity = f"{request.from_place_id}:{request.to_place_id}:{request.mode}"
        key = f"{entity}:{request.on}"
        if (not find_route_proof(c, entity, request.on) and key not in attempted
                and len(reserved) < lookups and c.gaode is not None
                and c.budget_state()["model_remaining_tokens"] > 0):
            reserved.append(key)
    c.repository.update_workflow(c.task_run_id, c.lease,
                                 route_comparison_attempts=sorted(attempted | set(reserved)))
    rows = await asyncio.gather(*(compare(request) for request in requests))
    return {"status": "OK", "routes": rows,
            "message": "UNKNOWN 不代表零耗时；请比较完整衔接，候选不足时在草案说明需补的区域。"}


def _nearby_pairs(places):
    candidates = [(place, place_role(place)) for place in places]
    pairs = []
    for (left, left_role), (right, right_role) in combinations(candidates, 2):
        roles = {left_role, right_role}
        if roles not in ({"activity"}, {"activity", "meal"}):
            continue
        metres = distance_meters(left, right)
        if metres <= 3_000:
            pairs.append((metres, left, right, "meal" in roles))
    return sorted(pairs, key=lambda pair: pair[0])


def has_nearby_lunch(places):
    """A candidate coverage hint based on location only."""
    return any(metres <= 1_500 and includes_meal for metres, _, _, includes_meal in _nearby_pairs(places))


def required_edges(plan):
    """Every adjacent pair is required, even when the model omitted all routes."""
    result = []
    for index, day in enumerate(plan.days):
        result.extend((day, left, right) for left, right in zip(day.activities, day.activities[1:]))
        if index + 1 < len(plan.days) and day.activities and plan.days[index + 1].activities:
            result.append((day, day.activities[-1], plan.days[index + 1].activities[0]))
    return result


def find_route_proof(c, entity, on, evidence_ids=None):
    """Read a real route proof, optionally restricted to Planning's references."""
    supported = []
    for fact in c.evidence().values():
        if evidence_ids is not None and fact.id not in evidence_ids:
            continue
        if fact.field != "route" or fact.entity_id != entity or not fact.fresh(utcnow()):
            continue
        try:
            if FactCodec.supports_date(fact, on):
                payload = FactCodec.decode(fact)
                if all(math.isfinite(payload[key]) and payload[key] >= 0 for key in ("duration_minutes", "distance_meters")):
                    supported.append((fact, payload))
        except (TypeError, ValueError, KeyError):
            continue
    return max(supported, key=lambda item: item[0].observed_at) if supported else None


def _can_query_walking(c, transit_receipt, policy):
    """A successful empty short-distance transit result can trigger walking."""
    if not policy.allows_mode("walking"):
        return False
    observation_id = transit_receipt.get("observation_id")
    observation = next((row for row in c.projection.observations()
                        if row["id"] == observation_id), None)
    if observation is None:
        return False
    data = observation["payload"].get("data") or {}
    route = data.get("route") or {}
    if (str(data.get("status")) != "1" or str(data.get("infocode")) != "10000"
            or str(data.get("count")) != "0" or route.get("transits") != []):
        return False
    try:
        distance = float(route["distance"])
    except (KeyError, TypeError, ValueError):
        return False
    # This provider distance only decides whether to query. Walking duration
    # and distance must still come from a successful walking route response.
    return math.isfinite(distance) and 0 <= distance <= 1500


async def enrich_plan_routes(c, plan: PlanDraft) -> PlanDraft:
    """Return a copy with real required routes, or explicit unresolved edges.

    Model token thresholds cannot skip this phase. An exhausted whole-run token
    or supplier HTTP budget does prohibit another external request, while local
    reuse and saving the already-produced draft remain possible.
    """
    from ..tools.travel import route_impl

    c.check()
    plan = plan.model_copy(deep=True)
    policy = CoveragePolicy.from_requirements(plan.requirements)
    slots = asyncio.Semaphore(3)
    query_locks = {}
    failures = []
    mode_corrections = []
    acquired = 0
    required = required_edges(plan)
    intent = c.repository.workflow_state(c.task_run_id).get("revision_intent") or {}
    scoped_revision = bool(plan.base_plan_id or intent.get("base_draft_id"))
    changed_dates = set(plan.changed_dates)

    async def edge(day, left, right):
        nonlocal acquired
        existing = [r for r in day.routes if r.from_activity_id == left.id and r.to_activity_id == right.id]
        # Invalid or duplicate model legs belong to independent validation;
        # do not erase their existence while fetching the required real proof.
        if len(existing) > 1:
            failures.append({"from": left.place_id, "to": right.place_id, "code": "DUPLICATE_ROUTE_LEGS"})
            return
        leg = existing[0] if existing else None
        if leg and not policy.allows_mode(leg.mode):
            # Keep the invalid declaration for independent validation. Acquiring
            # a different legal mode must not hide a violation from Manager.
            failures.append({"from": left.place_id, "to": right.place_id, "code": "DISALLOWED_ROUTE_MODE"})
            return
        mode = leg.mode if leg else plan.requirements.transportation
        if (leg and mode != plan.requirements.transportation
                and not find_route_proof(c, f"{left.place_id}:{right.place_id}:{mode}", day.date, leg.evidence_ids)
                and not (scoped_revision and day.date not in changed_dates)):
            # A speculative walking leg cannot override the confirmed travel
            # policy. Planning can select walking by citing a comparison proof.
            mode_corrections.append({"from": left.place_id, "to": right.place_id,
                                     "requested_mode": mode, "queried_mode": plan.requirements.transportation,
                                     "code": "UNSUPPORTED_ROUTE_MODE"})
            mode = plan.requirements.transportation
        entity = f"{left.place_id}:{right.place_id}:{mode}"
        key = (left.place_id, right.place_id, mode)
        async with query_locks.setdefault(key, asyncio.Lock()):
            proof = find_route_proof(c, entity, day.date)
            if scoped_revision and day.date not in changed_dates:
                # Refreshing even an evidence ID changes this day. A local
                # revision must preserve undeclared dates byte for byte.
                if (leg and proof and proof[0].id in leg.evidence_ids
                        and leg.duration_minutes >= proof[1]["duration_minutes"]
                        and leg.distance_meters >= proof[1]["distance_meters"]):
                    acquired += 1
                else:
                    failures.append({"from": left.place_id, "to": right.place_id, "code": "UNCHANGED_DAY_SCOPE"})
                return
            if proof is None:
                budgets = c.budget_state()
                if budgets.get("model_remaining_tokens", 1) <= 0:
                    failures.append({"from": left.place_id, "to": right.place_id, "code": "MODEL_BUDGET_EXHAUSTED"})
                    return
                if budgets.get("http_remaining", 1) <= 0 or c.gaode is None:
                    failures.append({"from": left.place_id, "to": right.place_id, "code": "ROUTE_PROVIDER_UNAVAILABLE"})
                    return
                if left.place_id not in c.places() or right.place_id not in c.places():
                    failures.append({"from": left.place_id, "to": right.place_id, "code": "UNKNOWN_PLACE"})
                    return
                try:
                    async with slots:
                        output = await route_impl(c, left.place_id, right.place_id, mode)
                    proof = find_route_proof(c, entity, day.date)
                    if proof is None and mode == "transit" and _can_query_walking(c, output, policy):
                        walking_key = (left.place_id, right.place_id, "walking")
                        walking_entity = f"{left.place_id}:{right.place_id}:walking"
                        async with query_locks.setdefault(walking_key, asyncio.Lock()):
                            proof = find_route_proof(c, walking_entity, day.date)
                            if proof is None:
                                async with slots:
                                    output = await route_impl(c, left.place_id, right.place_id, "walking")
                                proof = find_route_proof(c, walking_entity, day.date)
                        if proof is not None:
                            mode = "walking"
                    if proof is None:
                        failures.append({"from": left.place_id, "to": right.place_id,
                                         "code": output.get("provider_code") or "ROUTE_NOT_CONFIRMED"})
                        return
                except BudgetExceeded:
                    failures.append({"from": left.place_id, "to": right.place_id, "code": "ROUTE_BUDGET_EXHAUSTED"})
                    return
                except Conflict:
                    raise
                except Exception as exc:
                    # A supplier error is an unresolved edge, not a reason to
                    # discard the model's already-produced schedule. Do not
                    # persist external exception text or weaken lease fencing.
                    failures.append({"from": left.place_id, "to": right.place_id,
                                     "code": "ROUTE_QUERY_ERROR", "error_type": type(exc).__name__})
                    return
            fact, payload = proof
            verified = RouteLeg(id=leg.id if leg else "route-" + digest([left.id, right.id, mode])[:24],
                                from_activity_id=left.id, to_activity_id=right.id, mode=mode,
                                duration_minutes=payload["duration_minutes"], distance_meters=payload["distance_meters"],
                                buffer_minutes=max(15, leg.buffer_minutes if leg else 15), evidence_ids=[fact.id],
                                costs=leg.costs if leg and leg.mode == mode else [],
                                departure_at=leg.departure_at if leg and leg.mode == mode else None)
            if leg:
                day.routes[day.routes.index(leg)] = verified
            else:
                day.routes.append(verified)
            acquired += 1

    await asyncio.gather(*(edge(day, left, right) for day, left, right in required))
    # Route acquisition supplies facts only. Planning owns all activity times;
    # moving one visit here can push lunch outside its window and leave later
    # visits behind. Independent validation returns those conflicts to Manager.
    c.repository.telemetry(c.task_run_id, c.lease, "route_acquisition", {
        "required_edges": len(required), "confirmed_edges": acquired, "unresolved_edges": failures,
        "mode_corrections": mode_corrections})
    return plan
