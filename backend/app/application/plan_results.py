"""Read saved planning attempts without treating validation as a visibility gate."""
from collections import defaultdict

from sqlalchemy import select

from ..persistence.models import Artifact, PlanVersion, TaskRun, ValidationRecord
from ..persistence.repository import NotFound


def _result_row(artifact, run, version):
    attempt = artifact.kind == "planning_attempt"
    draft = artifact.payload["decision"] if attempt else artifact.payload
    days = draft.get("days", [])
    requirements = run.requirements if attempt else draft.get("requirements", {})
    best = (run.workflow_state or {}).get("best_deliverable") or {}
    preferred_id = run.artifact_id if run.status == "COMPLETED" else best.get("artifact_id")
    row = {
        "kind": artifact.kind, "artifact_id": artifact.id, "run_id": run.id,
        "created_at": artifact.created_at, "title": draft.get("title") or "未命名方案",
        "run_status": run.status, "run_input": run.input, "version": version,
        "preferred": not attempt and preferred_id == artifact.id,
        "start_date": requirements.get("start_date"), "end_date": requirements.get("end_date"),
        "activity_count": sum(len(day["activities"]) for day in days),
        "plan": None if attempt else draft,
    }
    if attempt:
        row["issues"] = artifact.payload.get("issues", [])
        row["preview_days"] = [
            {"date": day["date"], "activities": [
                {field: activity[field] for field in ("title", "start", "end")}
                for activity in day["activities"]]}
            for day in days]
    return row


def _saved_rows(repo, trip_id, artifact_id=None):
    query = (select(Artifact, TaskRun, PlanVersion.version)
             .join(TaskRun, TaskRun.id == Artifact.run_id)
             .outerjoin(PlanVersion, PlanVersion.artifact_id == Artifact.id)
             .where(Artifact.trip_id == trip_id, Artifact.kind.in_(("plan", "planning_attempt")))
             .order_by(Artifact.created_at.desc(), Artifact.id.desc()))
    if artifact_id:
        query = query.where(Artifact.id == artifact_id)
    with repo.transaction() as session:
        # Convert ORM rows inside the transaction; callers receive plain data.
        rows = [_result_row(artifact, run, version) for artifact, run, version in session.execute(query)]
        ids = [row["artifact_id"] for row in rows]
        checks = defaultdict(list)
        if ids:
            for check in session.scalars(select(ValidationRecord).where(ValidationRecord.artifact_id.in_(ids))):
                checks[check.artifact_id].append(check.payload)
    for row in rows:
        validations = sorted(checks[row["artifact_id"]], key=lambda item: item.get("checked_at", ""))
        row["validations"] = validations
        row["verdict"] = validations[-1]["verdict"] if validations else None
    return rows


def list_saved_plans(repo, trip_id):
    """Include failed, unfinished and superseded drafts, newest first."""
    return [{key: value for key, value in row.items() if key not in {"plan", "validations", "issues", "preview_days"}}
            for row in _saved_rows(repo, trip_id)]


def saved_plan(repo, trip_id, artifact_id):
    rows = _saved_rows(repo, trip_id, artifact_id)
    if not rows:
        raise NotFound("方案不存在或不属于当前旅行")
    from .visit_conditions import annotate_saved_plan
    row = rows[0]
    if row["kind"] == "plan":
        row["plan"] = annotate_saved_plan(repo, trip_id, row["plan"])
    return row
