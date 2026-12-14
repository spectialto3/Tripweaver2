"""Categorized real-POI candidate pool for the interactive card board."""
from __future__ import annotations

from ..contracts.trips import Fact, Place, TripRequirements, utcnow
from ..domain.research import observation_candidates, place_role


def trip_candidates(repo, trip_id: str, user_id: str) -> dict:
    """Return visitable real POIs discovered for this trip, ranked for card dragging."""
    trip = repo.trip(trip_id, user_id)
    requirements = TripRequirements.model_validate(trip["requirements"])
    observations = repo.observations(trip_id, requirements=requirements)
    pool = observation_candidates(requirements, observations)
    now = utcnow()

    facts = {
        f["id"]: Fact.model_validate(f)
        for obs in observations
        for f in obs["payload"].get("facts", [])
    }

    # Latest authoritative research report gives selection reasons, entry_kind and region anchors.
    research_artifacts = [
        a for a in repo.artifacts(trip_id, "research")
        if not a["idempotency_key"].startswith("checkpoint:")
    ]
    choices: dict[str, dict] = {}
    if research_artifacts:
        latest_report = research_artifacts[-1]["payload"]
        for item in (latest_report.get("candidate_selection") or {}).get("candidates", []):
            choices[item["place_id"]] = item

    # Identify currently scheduled places and declared alternatives from the active displayed plan.
    plan_id = trip.get("current_plan_id")
    if not plan_id:
        snapshot = repo.snapshot(trip_id, user_id)
        latest_run = snapshot.get("latest_run") or {}
        plan_id = latest_run.get("artifact_id")
    scheduled_ids: set[str] = set()
    alternatives: dict[str, list[dict]] = {}
    if plan_id:
        try:
            plan_payload = repo.artifact(plan_id, trip_id, "plan")["payload"]
            for day in plan_payload.get("days", []):
                for activity in day.get("activities", []):
                    scheduled_ids.add(activity["place_id"])
                    alt_id = activity.get("alternative_place_id")
                    if alt_id:
                        alternatives.setdefault(alt_id, []).append({
                            "for_title": activity.get("title", ""),
                            "reason": activity.get("alternative_reason") or "",
                        })
        except Exception:
            pass

    roles = pool.get("roles", {})
    tier_order = {"alternative": 0, "selected": 1, "discovered": 2}
    items = []
    seen: set[str] = set()
    for place in pool.get("available_places", []):
        if place.id in seen:
            continue
        seen.add(place.id)
        choice = choices.get(place.id)
        if choice and choice.get("usage") == "region_anchor":
            continue
        role = roles.get(place.id) or place_role(place)
        if role not in ("activity", "meal", "hotel"):
            continue
        alt_refs = alternatives.get(place.id, [])
        if alt_refs:
            tier = "alternative"
        elif choice and choice.get("usage", "visitable_stop") == "visitable_stop":
            tier = "selected"
        else:
            tier = "discovered"
        fresh = any(
            (fact := facts.get(fid)) is not None and fact.field == "poi" and fact.entity_id == place.id and fact.fresh(now)
            for fid in place.evidence_ids
        )
        items.append({
            "place_id": place.id,
            "name": place.name,
            "address": place.address,
            "longitude": place.longitude,
            "latitude": place.latitude,
            "category": place.category,
            "role": role,
            "tier": tier,
            "entry_kind": (choice or {}).get("entry_kind", "unknown"),
            "reason": (choice or {}).get("reason") or (alt_refs[0]["reason"] if alt_refs else ""),
            "alternative_for": [ref["for_title"] for ref in alt_refs if ref["for_title"]],
            "in_current_plan": place.id in scheduled_ids,
            "fresh": fresh,
        })

    items.sort(key=lambda row: (row["in_current_plan"], tier_order.get(row["tier"], 9)))
    return {
        "trip_id": trip_id,
        "plan_id": plan_id,
        "candidates": items,
    }
