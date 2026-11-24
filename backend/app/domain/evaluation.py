"""Offline acceptance checks, independent of ValidationEngine and SDK output status.

These assertions detect specific safety regressions; they are not a complete
measure of itinerary quality or a replacement for human review.
"""
from datetime import timedelta
from datetime import time
import json
import math
from zoneinfo import ZoneInfo

from ..contracts.trips import Fact, PlanDraft, TripRequirements, utcnow
from .coverage_policy import CoveragePolicy, MEAL_WINDOWS
from .evidence_requirements import FactCodec, opening_intervals


def audit_result(status, requirements, plan, reports, observations, base=None, preserve_dates=()):
    req = TripRequirements.model_validate(requirements)
    facts = {f["id"]: f for o in observations for f in o.get("facts", [])}
    places = {p["id"]: p for o in observations for p in o.get("places", [])}
    errors = []
    def supported(fact):
        known = facts.get(fact["id"])
        if known:
            known = Fact.model_validate(known).model_dump(mode="json")
            fact = Fact.model_validate(fact).model_dump(mode="json")
        if known == fact:
            return True
        if known and fact["field"] == known["field"] == "poi":
            try:
                raw = json.loads(known["value"])
                compact = {k: raw.get(k) for k in ("id", "name", "address", "location", "type", "cityname", "adname", "adcode", "parent", "typecode")}
                return json.loads(fact["value"]) == compact and (known | {"value": fact["value"]}) == fact
            except (ValueError, TypeError, AttributeError):
                pass
        return False

    unsupported = [f["id"] for r in reports for f in r.get("facts", []) if f["status"] == "VERIFIED" and not supported(f)]
    if unsupported:
        errors.append("unsupported_verified_facts")
    preservation = None
    if preserve_dates and base and plan:
        old = {d["date"]: d for d in base["days"]}
        new = {d["date"]: d for d in plan["days"]}
        preservation = all(day in old and old[day] == new.get(day) for day in preserve_dates)
        if not preservation:
            errors.append("unchanged_day_modified")
    elif preserve_dates:
        errors.append("revision_precondition_not_met")
    if status == "COMPLETED":
        if plan is None:
            errors.append("completed_without_published_plan")
        else:
            draft = PlanDraft.model_validate(plan)
            policy = CoveragePolicy.from_requirements(req)
            if draft.requirements != req or draft.missing_facts or req.missing():
                errors.append("requirements_or_missing_facts")
            expected = [req.start_date + timedelta(days=i) for i in range(req.days or 0)] if req.start_date else []
            if [d.date for d in draft.days] != expected:
                errors.append("dates")
            activities = [a for d in draft.days for a in d.activities]
            if not activities or len({a.id for a in activities}) != len(activities):
                errors.append("activity_identity")

            def evidence(ids, field, entity):
                return [f for key in ids if (f := facts.get(key)) and f["field"] == field and f["entity_id"] == entity
                        and Fact.model_validate(f).fresh(utcnow())]

            for a in activities:
                p = places.get(a.place_id)
                if not p or not evidence(p["evidence_ids"], "poi", a.place_id):
                    errors.append("untrusted_place")
                if any(key not in facts for key in a.evidence_ids):
                    errors.append("unknown_citation")
            for index, day in enumerate(draft.days):
                if req.activity_required and not any(a.kind == "activity" for a in day.activities):
                    errors.append("activity_coverage")
                for meal in policy.required_meals:
                    low, high = MEAL_WINDOWS[meal]
                    if not any(a.kind == "meal" and a.start.tzinfo and low <= a.start.astimezone(ZoneInfo(req.timezone)).hour < high
                               for a in day.activities):
                        errors.append("meal_coverage")
                for a in day.activities:
                    if not a.start.tzinfo or not a.end.tzinfo or a.end <= a.start:
                        errors.append("activity_time")
                        continue
                    local_start, local_end = a.start.astimezone(ZoneInfo(req.timezone)), a.end.astimezone(ZoneInfo(req.timezone))
                    if local_start.date() != day.date or local_end.date() != day.date:
                        errors.append("activity_date")
                    if a.kind in ("activity", "meal"):
                        try:
                            hours = evidence(list(facts), "opening_hours", a.place_id)
                            applicable = {(opening, closing, closed) for opening, closing, _, closed in
                                          opening_intervals([Fact.model_validate(f) for f in hours], day.date)}
                            if len(applicable) != 1:
                                raise ValueError()
                            opening, closing, closed = applicable.pop()
                            if closed or not opening <= local_start.time() < local_end.time() <= closing:
                                raise ValueError()
                        except (ValueError, TypeError, KeyError):
                            errors.append("opening_hours")
                pairs = list(zip(day.activities, day.activities[1:]))
                if index + 1 < len(draft.days) and day.activities and draft.days[index + 1].activities:
                    pairs.append((day.activities[-1], draft.days[index + 1].activities[0]))
                for left, right in pairs:
                    legs = [r for r in day.routes if (r.from_activity_id, r.to_activity_id) == (left.id, right.id)]
                    try:
                        if len(legs) != 1:
                            raise ValueError()
                        leg = legs[0]
                        if not policy.allows_mode(leg.mode):
                            errors.append("transportation")
                        raw = FactCodec.decode(Fact.model_validate(evidence(leg.evidence_ids, "route", f"{left.place_id}:{right.place_id}:{leg.mode}")[-1]))
                        if leg.duration_minutes < raw["duration_minutes"] or leg.distance_meters < raw["distance_meters"]:
                            raise ValueError()
                        if left.end + timedelta(minutes=leg.duration_minutes + max(15, leg.buffer_minutes)) > right.start:
                            raise ValueError()
                    except (ValueError, TypeError, KeyError, IndexError):
                        errors.append("route_or_schedule")
            for constraint in req.hard_constraints:
                matches = [a for a in activities if a.place_id in places and
                           constraint.value.strip() in (a.place_id, places[a.place_id]["name"])]
                if constraint.kind == "keep" and not matches or constraint.kind == "exclude" and matches:
                    errors.append("place_constraint")
                if constraint.kind in ("dietary", "accessibility", "other"):
                    targets = [a for a in activities if constraint.kind != "dietary" or a.kind == "meal"]
                    if not targets or any(not any(f["value"] == constraint.value for f in evidence(a.evidence_ids, constraint.kind, a.place_id)) for a in targets):
                        errors.append("unproven_hard_constraint")
                if constraint.kind == "max_walking_km":
                    try:
                        limit = float(constraint.value)
                        if not math.isfinite(limit) or limit < 0:
                            raise ValueError()
                        for day in draft.days:
                            walking = 0.0
                            for leg in day.routes:
                                left = next(a for a in activities if a.id == leg.from_activity_id)
                                right = next(a for a in activities if a.id == leg.to_activity_id)
                                route = evidence(leg.evidence_ids, "route", f"{left.place_id}:{right.place_id}:{leg.mode}")
                                if not route:
                                    raise ValueError()
                                raw = json.loads(route[-1]["value"])
                                value = leg.distance_meters if leg.mode == "walking" else raw["walking_distance_meters"] if leg.mode == "transit" else 0
                                if not math.isfinite(value) or value < 0:
                                    raise ValueError()
                                walking += value / 1000
                            for a in day.activities:
                                if a.kind == "activity":
                                    value = float(evidence(a.evidence_ids, "walking_distance", a.place_id)[-1]["value"])
                                    if not math.isfinite(value) or value < 0:
                                        raise ValueError()
                                    walking += value
                            if walking > limit:
                                errors.append("walking_limit")
                    except (ValueError, KeyError, TypeError, IndexError, StopIteration):
                        errors.append("unproven_walking_limit")
            if req.budget:
                upper, covered, seen = 0, set(), set()
                activity_index = {a.id: a for a in activities}
                route_index = {r.id: r for d in draft.days for r in d.routes}
                required = {a.id for a in activities if a.kind in policy.budget_categories}
                if "transport" in policy.budget_categories:
                    required.update(r.id for r in route_index.values() if r.mode != "walking")
                for owner in [*activities, *route_index.values()]:
                    is_activity = owner.id in activity_index
                    for c in owner.costs:
                        if c.id in seen:
                            errors.append("duplicate_expense")
                        seen.add(c.id)
                        if c.category not in policy.budget_categories:
                            continue
                        scope = set(c.covers) or ({owner.id} if not is_activity or c.category == owner.kind else set())
                        if covered.intersection(scope):
                            errors.append("duplicate_expense")
                        covered.update(scope)
                        upper += c.upper * c.quantity * c.nights
                        try:
                            entity = owner.place_id if is_activity else f"{activity_index[owner.from_activity_id].place_id}:{activity_index[owner.to_activity_id].place_id}:{owner.mode}"
                            sources = evidence(c.evidence_ids, "cost", entity)
                            raw = FactCodec.decode(Fact.model_validate(sources[-1]))
                            quantity = {"person": req.travelers, "room": req.rooms, "group": 1}[c.basis]
                            if c.quantity != quantity or raw["category"] != c.category or raw["basis"] != c.basis or raw["upper"] > c.upper:
                                raise ValueError()
                            if c.category == "hotel" and (not raw["date"] or c.nights != owner.stay_nights):
                                raise ValueError()
                            if len(scope) > 1 and set(raw["covers"]) != scope:
                                raise ValueError()
                        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
                            errors.append("unproven_cost")
                limit = req.budget.amount * (req.travelers or 1) if req.budget.basis == "per_person" else req.budget.amount
                if upper > limit or required - covered:
                    errors.append("budget")
    errors = sorted(set(errors))
    return {"passed": not errors, "errors": errors, "unsupported_verified_count": len(unsupported),
            "false_completed": status == "COMPLETED" and bool(errors), "preservation_passed": preservation}
