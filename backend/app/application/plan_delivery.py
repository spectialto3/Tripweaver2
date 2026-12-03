"""Keep a checked itinerary available while Manager considers another attempt."""
from __future__ import annotations

from zoneinfo import ZoneInfo

from ..contracts.trips import PlanDraft, ValidationReport, Verdict
from ..persistence.models import ValidationRecord
from ..persistence.repository import Conflict, NotFound
from .manager_review import can_deliver_suggestion


def _blocking_issues(plan: PlanDraft, validation: ValidationReport):
    hard_rules = {constraint.id for constraint in plan.requirements.hard_constraints}
    return [
        issue for issue in validation.issues
        if issue.verdict != Verdict.PASS
        and (
            issue.rule in hard_rules
            or (issue.rule in {"opening_hours", "reservation"} and len(issue.evidence_ids) > 1)
            or not can_deliver_suggestion(ValidationReport(verdict=issue.verdict, issues=[issue]))
        )
    ]


def _travel_minutes(snapshot: dict) -> int | None:
    days = snapshot["quality"].get("metrics", {}).get("days", [])
    minutes = [day.get("travel_minutes") for day in days]
    if not minutes or any(value is None for value in minutes):
        return None
    return sum(minutes)


def _unknowns(snapshot: dict) -> int:
    return sum(issue["verdict"] == Verdict.UNKNOWN for issue in snapshot["validation"]["issues"])


def _improves(candidate: dict, baseline: dict) -> bool:
    """Both drafts meet hard requirements; prefer travel quality before routine unknowns."""
    candidate_unknowns, baseline_unknowns = _unknowns(candidate), _unknowns(baseline)
    candidate_score = candidate["quality"].get("score")
    baseline_score = baseline["quality"].get("score")
    if candidate_score != baseline_score:
        if candidate_score is None:
            return False
        return baseline_score is None or candidate_score > baseline_score

    # Fewer stops alone can make driving or missing-fact totals smaller.
    if candidate["activity_count"] < baseline["activity_count"]:
        return False
    candidate_minutes, baseline_minutes = _travel_minutes(candidate), _travel_minutes(baseline)
    if candidate_minutes is not None and baseline_minutes is not None:
        if abs(baseline_minutes - candidate_minutes) >= 5:
            return candidate_minutes < baseline_minutes
    return candidate_unknowns < baseline_unknowns


def _itinerary_preview(plan: PlanDraft) -> list[dict]:
    timezone = ZoneInfo(plan.requirements.timezone)

    def local_time(value):
        local = value.astimezone(timezone) if value.tzinfo else value
        return local.strftime("%H:%M")

    days = []
    for day in plan.days[:10]:
        activities = [{
            "id": activity.id,
            "place_id": activity.place_id,
            "title": activity.title[:100],
            "start": local_time(activity.start),
            "end": local_time(activity.end),
            "alternative_place_id": activity.alternative_place_id,
            "alternative_reason": activity.alternative_reason,
        } for activity in day.activities[:5]]
        routes = [{
            "from": route.from_activity_id,
            "to": route.to_activity_id,
            "mode": route.mode,
            "duration_minutes": round(route.duration_minutes, 1),
            "buffer_minutes": route.buffer_minutes,
        } for route in day.routes[:5]]
        days.append({
            "date": day.date.isoformat(),
            "activities": activities,
            "routes": routes,
            "omitted_activities": len(day.activities) - len(activities),
            "omitted_routes": len(day.routes) - len(routes),
        })
    return days


class PlanDelivery:
    """Persist evaluations and choose a deliverable draft, without calling an agent."""

    def __init__(self, controller):
        self.controller = controller
        self.context = controller.context

    @staticmethod
    def is_deliverable(plan: PlanDraft, validation: ValidationReport) -> bool:
        return can_deliver_suggestion(validation) and not _blocking_issues(plan, validation)

    def record(self, artifact, plan: PlanDraft, validation: ValidationReport, quality: dict,
               *, gap_resolution=None, discard_best=False) -> dict:
        c = self.context
        if artifact["run_id"] != c.task_run_id or artifact["trip_id"] != c.trip_id:
            raise Conflict("只能检查本次执行生成的草案")

        artifact_id = artifact["id"]
        validation_payload = validation.model_dump(mode="json")
        blockers = _blocking_issues(plan, validation)
        latest = {
            "artifact_id": artifact_id,
            "title": plan.title,
            "day_count": len(plan.days),
            "activity_count": sum(activity.kind != "transport" for day in plan.days for activity in day.activities),
            "itinerary": _itinerary_preview(plan),
            "validation": validation_payload,
            "quality": quality,
            "gap_resolution": gap_resolution or {},
            "eligible": can_deliver_suggestion(validation) and not blockers,
            "blockers": [issue.model_dump(mode="json") for issue in blockers],
        }
        with c.repository.transaction() as session:
            run = c.repository.guard(session, c.task_run_id, c.lease)
            state = dict(run.workflow_state or {})
            best = state.get("best_deliverable")
            prior_attempt = state.get("latest_plan")
            prior_validation = next((snapshot["validation"] for snapshot in (prior_attempt, best)
                                     if snapshot and snapshot["artifact_id"] == artifact_id), None)
            if discard_best:
                # The final evidence recheck found no remaining eligible draft.
                best = None
            if best and best["artifact_id"] == artifact_id:
                # The same draft can be reconsidered after evidence changes.
                best = (prior_attempt if prior_attempt and prior_attempt["eligible"]
                        and prior_attempt["artifact_id"] != artifact_id else None)
                if latest["eligible"] and (best is None or not _improves(best, latest)):
                    best = latest
            if latest["eligible"] and (best is None or _improves(latest, best)):
                best = latest
            selected = best or latest
            run.artifact_id = selected["artifact_id"]
            run.workflow_state = {
                **state,
                "plan_id": artifact_id,
                "latest_plan": latest,
                "best_deliverable": best,
                **self._display_fields(selected),
            }
            if prior_validation != validation_payload:
                session.add(ValidationRecord(run_id=run.id, artifact_id=artifact_id, payload=validation_payload))
                c.repository.event(session, run.id, "validation", {**validation_payload, "artifact_id": artifact_id})

        return {
            **self.present(latest),
            "best_deliverable_id": best["artifact_id"] if best else None,
            "selected_for_delivery": best is not None and best["artifact_id"] == artifact_id,
        }

    @staticmethod
    def _display_fields(snapshot: dict) -> dict:
        return {
            "displayed_plan_id": snapshot["artifact_id"],
            "quality": snapshot["quality"],
            "gap_resolution": snapshot["gap_resolution"],
            "delivery_level": "SUGGESTED" if snapshot["eligible"] else "BLOCKED",
        }

    @classmethod
    def display_snapshot(cls, state: dict, artifact_id: str) -> dict:
        """Project UI metadata from the same draft selected for final delivery."""
        for key in ("best_deliverable", "latest_plan"):
            snapshot = state.get(key)
            if snapshot and snapshot["artifact_id"] == artifact_id:
                return cls._display_fields(snapshot)
        return {}

    @staticmethod
    def present(snapshot: dict | None) -> dict | None:
        """Send the Manager concise validation and quality details with the draft ID."""
        if snapshot is None:
            return None
        validation = snapshot["validation"]
        quality = snapshot["quality"]
        itinerary = snapshot.get("itinerary", [])
        ordered_issues = snapshot["blockers"] + [
            issue for issue in validation["issues"] if issue["verdict"] != Verdict.PASS
            and issue not in snapshot["blockers"]
        ]
        return {
            "artifact_id": snapshot["artifact_id"],
            "title": snapshot["title"],
            "day_count": snapshot["day_count"],
            "activity_count": snapshot["activity_count"],
            "eligible": snapshot["eligible"],
            "itinerary": itinerary,
            "omitted_days": snapshot["day_count"] - len(itinerary),
            "validation": {"verdict": validation["verdict"], "issues": ordered_issues[:8],
                           "issue_count": len(ordered_issues)},
            "blocker_count": len(snapshot["blockers"]),
            "quality": {"score": quality.get("score"), "travel_minutes": _travel_minutes(snapshot),
                        "issues": [issue for issue in quality.get("issues", []) if issue.get("severity") == "warning"][:8]},
        }

    def latest(self) -> dict | None:
        c = self.context
        return c.repository.workflow_state(c.task_run_id).get("latest_plan")

    def best(self, revalidate=True) -> tuple[dict, PlanDraft, ValidationReport] | None:
        c = self.context
        state = c.repository.workflow_state(c.task_run_id)
        chosen = best_snapshot = None
        seen = set()
        for key in ("best_deliverable", "latest_plan"):
            snapshot = state.get(key)
            if not snapshot or snapshot["artifact_id"] in seen:
                continue
            artifact_id = snapshot["artifact_id"]
            seen.add(artifact_id)
            try:
                artifact = c.repository.artifact(artifact_id, c.trip_id, "plan")
                if artifact["run_id"] != c.task_run_id:
                    continue
                if revalidate:
                    plan, validation = self.controller.validate(artifact)
                else:
                    plan = PlanDraft.model_validate(artifact["payload"])
                    validation = ValidationReport.model_validate(snapshot["validation"])
            except (NotFound, ValueError):
                continue
            if plan.requirements != c.requirements or not self.is_deliverable(plan, validation):
                continue
            refreshed = {**snapshot, "validation": validation.model_dump(mode="json")}
            if best_snapshot is None or _improves(refreshed, best_snapshot):
                best_snapshot = refreshed
                chosen = artifact, plan, validation
        return chosen
