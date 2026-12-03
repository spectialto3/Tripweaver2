"""Compact review state that survives the Manager's conversation snapshots."""
from collections import Counter

from ..persistence.repository import digest


ACTIVITY_COLUMNS = ["id", "place_id", "title", "start", "end", "alternative_place_id", "alternative_reason"]
ROUTE_COLUMNS = ["from", "to", "mode", "duration_minutes", "buffer_minutes"]


def compact_day(day):
    """Keep the actual timetable and every route, without descriptions or facts."""
    return {
        "date": day["date"],
        "activities": [[activity.get(key) for key in ACTIVITY_COLUMNS]
                       for activity in day.get("activities", [])],
        "routes": [[route.get("from_activity_id", route.get("from")),
                    route.get("to_activity_id", route.get("to")), route.get("mode"),
                    route.get("duration_minutes"), route.get("buffer_minutes")]
                   for route in day.get("routes", [])],
        "omitted_activities": day.get("omitted_activities", 0),
        "omitted_routes": day.get("omitted_routes", 0),
    }


def draft_revision(snapshot, plan):
    # The same artifact can be checked again after new evidence. Both its
    # timetable and the latest checks belong to the version the Manager read.
    return digest({"plan": plan, "validation": snapshot["validation"],
                   "quality": snapshot["quality"], "eligible": snapshot["eligible"]})[:16]


def draft_view(snapshot, plan, inspection=None):
    """Always expose blockers; keep routine UNKNOWN details out of review input."""
    if snapshot is None:
        return None
    revision = draft_revision(snapshot, plan)
    inspection = inspection if inspection and inspection["revision"] == revision else {}
    important = list(snapshot.get("blockers", []))
    for issue in snapshot["validation"]["issues"]:
        if issue["verdict"] == "FAIL" and issue not in important:
            important.append(issue)
    routine = [issue for issue in snapshot["validation"]["issues"]
               if issue["verdict"] == "UNKNOWN" and issue not in important]

    days = {day["date"]: compact_day(day) for day in snapshot.get("itinerary", [])}
    days.update(inspection.get("days", {}))
    quality = snapshot["quality"]
    metrics = quality.get("metrics", {}).get("days", [])
    minutes = [day.get("travel_minutes") for day in metrics]
    return {
        "artifact_id": snapshot["artifact_id"], "revision": revision,
        "title": snapshot["title"], "day_count": snapshot["day_count"],
        "activity_count": snapshot["activity_count"], "eligible": snapshot["eligible"],
        "itinerary_columns": {"activities": ACTIVITY_COLUMNS, "routes": ROUTE_COLUMNS},
        "itinerary": list(days.values()), "omitted_days": snapshot["day_count"] - len(days),
        "validation": {"verdict": snapshot["validation"]["verdict"], "issues": important,
                       "issue_count": len(important) + len(routine),
                       "routine_unknowns": dict(Counter(issue["rule"] for issue in routine))},
        "blocker_count": len(snapshot.get("blockers", [])),
        "quality": {"score": quality.get("score"),
                    "travel_minutes": sum(minutes) if minutes and all(m is not None for m in minutes) else None,
                    "issues": [issue for issue in quality.get("issues", []) if issue.get("severity") == "warning"]},
        "inspection": {"pages": inspection.get("pages", {}),
                       "unchanged_reads": inspection.get("unchanged_reads", 0)},
    }


def report_view(artifact):
    """Manager needs identities and coverage; Planning receives full candidates."""
    report = artifact["payload"]
    selection = report.get("candidate_selection") or {}
    choices = {choice["place_id"]: choice for choice in selection.get("candidates", [])}
    return {
        "report_id": artifact["id"], "summary": report["summary"][:240],
        "candidate_count": len(report["places"]), "coverage": selection.get("coverage", []),
        "candidates": [{"id": place["id"], "name": place["name"], "category": place["category"],
                        "usage": choices.get(place["id"], {}).get("usage", "visitable_stop")}
                       for place in report["places"]],
    }


def state_revision(view):
    # Reading a page or paying for a model call does not change the itinerary.
    # Exclude budgets and read counters so repeated inspections are recognizable.
    return digest({"reports": view["reports"],
                   "drafts": [(key, (view.get(key) or {}).get("artifact_id"),
                               (view.get(key) or {}).get("revision"))
                              for key in ("latest_plan", "best_deliverable")],
                   "refinement": view["refinement"], "research_recovery": view["research_recovery"],
                   "research_allowed": view["research_allowed"],
                   "needs_web_verification": view["needs_web_verification"],
                   "visit_conditions": view.get("visit_conditions", []),
                   "visit_verification_targets": view.get("visit_verification_targets", [])})[:16]
