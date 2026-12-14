from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ...contracts.trips import ACTIVE, CreateTrip, TripMessage
from ...db.database import engine
from ...db.models import User
from ...domain.services import PlanDiffService
from ...persistence.models import Trip, UserPreferences
from ...persistence.repository import Conflict, NotFound, Repository, record
from ...services.security_service import get_current_user
from ...workers.worker import enqueue
from ...application.requirements import normalize
from ...application.plan_results import list_saved_plans, saved_plan

router = APIRouter(prefix="/v2", tags=["TripWeaver 2.0"])


def repository():
    return Repository(engine, require_account=True)


@router.get("/capabilities")
def capabilities(user: User = Depends(get_current_user)):
    from ...config import get_settings
    from urllib.parse import urlsplit
    settings = get_settings()
    return {"planning": bool(settings.openai_api_key and settings.amap_api_key),
            "official_fact_verification": bool(settings.auto_trust_government_sources or settings.verified_source_domains.strip()),
            "web_search": bool(settings.tavily_api_key),
            "auto_government_sources": settings.auto_trust_government_sources,
            "hosted_web_search": urlsplit(settings.openai_base_url).hostname == "api.openai.com",
            "schema_profile": "native" if urlsplit(settings.openai_base_url).hostname == "api.openai.com" else "portable"}


async def dispatch(run_id):
    try:
        async with asyncio.timeout(3):
            await enqueue(run_id)
        return True
    except Exception:
        # The committed CREATED row is recoverable; never hide it behind a 500.
        return False


@router.post("/trips", status_code=202)
async def create_trip(payload: CreateTrip, user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    payload = payload.model_copy(update={"requirements": normalize(payload.requirements, payload.message)})
    try:
        trip, run = repo.create(user.id, payload)
    except IntegrityError:
        # An identical simultaneous request may have committed first.
        trip, run = repo.create(user.id, payload)
    return {"trip_id": trip["id"], "run_id": run["id"], "queued": await dispatch(run["id"])}


@router.get("/trips")
def list_trips(user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    with repo.transaction() as s:
        return [{"trip_id": t.id, "requirements": t.requirements, "current_version": t.current_version,
                 "created_at": t.created_at} for t in s.scalars(select(Trip).where(Trip.user_id == user.id).order_by(Trip.created_at.desc()).limit(100))]


@router.get("/trips/{trip_id}")
def get_trip(trip_id: str, user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    snapshot = repo.snapshot(trip_id, user.id)
    latest = snapshot.get("latest_run")
    if isinstance(latest, dict):
        state = latest.pop("workflow_state", None) or {}
        latest.setdefault("delivery_level", state.get("delivery_level"))
    return snapshot


@router.post("/trips/{trip_id}/messages", status_code=202)
async def message(trip_id: str, payload: TripMessage, user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    from ...contracts.trips import TripRequirements
    current = repo.trip(trip_id, user.id)
    requirements = payload.requirements or TripRequirements.model_validate(current["requirements"])
    payload = payload.model_copy(update={"requirements": normalize(requirements, payload.content)})
    try:
        run = repo.message(trip_id, user.id, payload)
    except IntegrityError as exc:
        raise Conflict("此旅行已有活动任务，或请求正在处理") from exc
    return {"trip_id": trip_id, "run_id": run["id"], "queued": await dispatch(run["id"])}


@router.get("/trips/{trip_id}/plans/{version}")
def plan_version(trip_id: str, version: int, user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    repo.trip(trip_id, user.id)
    found = next((v for v in repo.versions(trip_id) if v["version"] == version), None)
    if found is None:
        raise NotFound("版本不存在")
    from ...application.visit_conditions import annotate_saved_plan
    found = {**found, "payload": annotate_saved_plan(repo, trip_id, found["payload"])}
    return found


@router.get("/trips/{trip_id}/drafts")
def list_drafts(trip_id: str, user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    repo.trip(trip_id, user.id)
    return list_saved_plans(repo, trip_id)


@router.get("/trips/{trip_id}/drafts/{artifact_id}")
def get_draft(trip_id: str, artifact_id: str, user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    repo.trip(trip_id, user.id)
    return saved_plan(repo, trip_id, artifact_id)


@router.get("/trips/{trip_id}/diff")
def diff(trip_id: str, from_version: int = Query(alias="from"), to_version: int = Query(alias="to"),
         user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    repo.trip(trip_id, user.id)
    versions = {v["version"]: v for v in repo.versions(trip_id)}
    if from_version not in versions or to_version not in versions:
        raise NotFound("比较版本不存在")
    return PlanDiffService.compare(versions[from_version]["payload"], versions[to_version]["payload"])


@router.get("/task-runs/{run_id}")
def get_run(run_id: str, user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    run = repo.run(run_id, user.id)
    if not run["artifact_id"]:
        # A saved result remains visible even if execution ended before updating
        # the preferred display reference. This does not publish the draft.
        drafts = [a for a in repo.artifacts(run["trip_id"], "plan") if a["run_id"] == run_id]
        if drafts:
            run["artifact_id"] = drafts[-1]["id"]
    if run["artifact_id"]:
        from ...application.visit_conditions import annotate_saved_plan
        run["draft"] = annotate_saved_plan(repo, run["trip_id"], repo.artifact(run["artifact_id"], run["trip_id"], "plan")["payload"])
    from ...persistence.models import ValidationRecord, TaskEvent
    with repo.transaction() as s:
        validations = select(ValidationRecord).where(ValidationRecord.run_id == run_id)
        if run["artifact_id"]:
            validations = validations.where(ValidationRecord.artifact_id == run["artifact_id"])
        run["validations"] = sorted((r.payload for r in s.scalars(validations)), key=lambda item: item.get("checked_at", ""))
        finished = s.scalar(select(TaskEvent).where(TaskEvent.run_id == run_id, TaskEvent.type == "finished").order_by(TaskEvent.id.desc()))
        run["failure"] = finished.payload.get("failure") if finished else None
    reports = [a for a in repo.artifacts(run["trip_id"], "research") if a["run_id"] == run_id]
    authoritative = (run.get("workflow_state") or {}).get("report_ids", [])
    if authoritative:
        reports = [repo.artifact(authoritative[-1], run["trip_id"], "research")]
    if reports:
        latest = reports[-1]
        run["research"] = {"artifact_id": latest["id"], "summary": latest["payload"]["summary"],
                           "missing_facts": latest["payload"]["missing_facts"],
                           "places": [{"id": p["id"], "name": p["name"]} for p in latest["payload"]["places"]]}
        from ...contracts.trips import TripRequirements, Place
        from ...domain.research import observation_candidates, place_role
        if latest["idempotency_key"].startswith("checkpoint:"):
            observations = [o for o in repo.observations(run["trip_id"]) if o["run_id"] == run_id]
            pool = observation_candidates(TripRequirements.model_validate(run["requirements"]), observations)
            groups = pool["groups"]
            counts = pool["counts"]
            label = "Research已保留" if pool["assessment_status"] == "ASSESSED" else "已收集待Research评估的"
            run["research"]["summary"] = f"{label}游览 {counts['activity']} 个、餐饮 {counts['meal']} 个、住宿 {counts['hotel']} 个地点；事实仍待核实"
            run["research"]["places"] = [{"id": p.id, "name": p.name} for p in pool["places"]]
            run["research"]["candidate_selection"] = pool["selection"]
        else:
            groups = {role: [Place.model_validate(p) for p in latest["payload"]["places"] if place_role(Place.model_validate(p)) == role]
                      for role in ("activity", "meal", "hotel")}
            run["research"]["candidate_selection"] = latest["payload"].get("candidate_selection")
        run["research"]["groups"] = {role: [{"id": p.id, "name": p.name} for p in values] for role, values in groups.items()}
        from ...domain.coverage_policy import CoveragePolicy
        required = CoveragePolicy.from_requirements(TripRequirements.model_validate(run["requirements"])).required_categories
        coverage = {item["category"]: item["status"] for item in (run["research"].get("candidate_selection") or {}).get("coverage", [])}
        run["research"]["group_statuses"] = {
            role: "NOT_NEEDED" if role not in required else (coverage.get(role) if coverage.get(role) in {"SUFFICIENT", "ENOUGH", "NEEDS_MORE"} else "NEEDS_MORE")
            for role in groups}
    run["delivery_level"] = (run.get("workflow_state") or {}).get("delivery_level")
    run["quality"] = (run.get("workflow_state") or {}).get("quality")
    run["gap_resolution"] = (run.get("workflow_state") or {}).get("gap_resolution")
    run.pop("workflow_state", None)
    run.pop("lease", None)
    return run


@router.post("/task-runs/{run_id}/cancel")
def cancel(run_id: str, user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    result = repo.cancel(run_id, user.id)
    result.pop("workflow_state", None)
    result.pop("lease", None)
    return result


@router.get("/task-runs/{run_id}/events")
async def events(run_id: str, request: Request, after: int = Query(default=0, ge=0),
                 last_event_id: str | None = Header(default=None), user: User = Depends(get_current_user),
                 repo: Repository = Depends(repository)):
    repo.run(run_id, user.id)
    try:
        cursor = max(after, int(last_event_id or 0))
    except ValueError as exc:
        raise HTTPException(400, "Last-Event-ID 必须为整数") from exc

    async def stream():
        nonlocal cursor
        while not await request.is_disconnected():
            batch = await asyncio.to_thread(repo.events, run_id, cursor)
            for event in batch:
                cursor = event["id"]
                data = json.dumps(jsonable_encoder(event), ensure_ascii=False)
                yield f"id: {cursor}\nevent: {event['type']}\ndata: {data}\n\n"
            run = await asyncio.to_thread(repo.run, run_id, user.id)
            if run["status"] not in ACTIVE and len(batch) < 200:
                # Drain events committed between reading the batch and terminal state.
                if not await asyncio.to_thread(repo.events, run_id, cursor):
                    break
            if not batch:
                yield ": heartbeat\n\n"
                await asyncio.sleep(1)
    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/trips/{trip_id}/evidence")
def evidence(trip_id: str, user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    repo.trip(trip_id, user.id)
    observations = repo.observations(trip_id)
    return {"facts": [f for o in observations for f in o["payload"].get("facts", [])],
            "places": list({p["id"]: p for o in observations for p in o["payload"].get("places", [])}.values())}


@router.get("/trips/{trip_id}/candidates")
def candidates(trip_id: str, user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    from ...application.candidates import trip_candidates
    return trip_candidates(repo, trip_id, user.id)


@router.get("/preferences")
def preferences(user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    with repo.transaction() as s:
        row = s.get(UserPreferences, user.id)
        return row.preferences if row else []


@router.put("/preferences")
def save_preferences(preferences: list[str], user: User = Depends(get_current_user), repo: Repository = Depends(repository)):
    from ...contracts.trips import utcnow
    if len(preferences) > 50 or any(len(p) > 200 for p in preferences):
        raise HTTPException(422, "偏好最多 50 项，每项不超过 200 字")
    with repo.transaction() as s:
        row = s.get(UserPreferences, user.id) or UserPreferences(user_id=user.id)
        row.preferences, row.confirmed_at = preferences, utcnow()
        s.add(row)
    return preferences
