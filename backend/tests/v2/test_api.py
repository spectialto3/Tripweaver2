from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.api.main import app
from app.api.routes import trips_v2
from app.services.security_service import get_current_user


@pytest.fixture
def client(repo, monkeypatch):
    app.dependency_overrides[trips_v2.repository] = lambda: repo
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id="owner")
    monkeypatch.setattr(trips_v2, "dispatch", AsyncMock(return_value=False))
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_create_and_replay_pending_events(client, sample):
    response = client.post("/api/v2/trips", json={"requirements": sample[0].model_dump(mode="json"), "request_id": "api"})
    assert response.status_code == 202
    data = response.json()
    assert data["queued"] is False
    run = client.get(f"/api/v2/task-runs/{data['run_id']}").json()
    assert run["status"] == "CREATED"
    assert "lease" not in run
    assert client.post(f"/api/v2/task-runs/{run['id']}/cancel").json()["status"] == "CANCELLED"
    stream = client.get(f"/api/v2/task-runs/{run['id']}/events")
    assert "event: created" in stream.text
    assert "event: finished" in stream.text
    assert stream.headers["content-type"].startswith("text/event-stream")
    snapshot = client.get(f"/api/v2/trips/{data['trip_id']}").json()
    assert "lease" not in snapshot["latest_run"]


def test_owner_filter_on_all_resources(client, repo, sample):
    from app.contracts.trips import CreateTrip
    trip, run = repo.create("intruder", CreateTrip(requirements=sample[0]))
    for path in [f"/trips/{trip['id']}", f"/trips/{trip['id']}/plans/1", f"/trips/{trip['id']}/drafts",
                 f"/trips/{trip['id']}/drafts/unknown", f"/trips/{trip['id']}/evidence",
                 f"/task-runs/{run['id']}", f"/task-runs/{run['id']}/events"]:
        assert client.get("/api/v2" + path).status_code == 404
    assert client.post(f"/api/v2/task-runs/{run['id']}/cancel").status_code == 404
    assert client.post(f"/api/v2/trips/{trip['id']}/messages", json={"content": "修改"}).status_code == 404


def test_conflicting_messages_return_409(client, sample):
    result = client.post("/api/v2/trips", json={"requirements": sample[0].model_dump(mode="json")}).json()
    assert client.post(f"/api/v2/trips/{result['trip_id']}/messages", json={"content": "再修改"}).status_code == 409


def test_preferences_only_explicit_writes(client):
    assert client.get("/api/v2/preferences").json() == []
    assert client.put("/api/v2/preferences", json=["博物馆"]).status_code == 200
    assert client.get("/api/v2/preferences").json() == ["博物馆"]


def test_requires_authentication():
    assert TestClient(app).get("/api/v2/trips").status_code == 401


def test_run_exposes_partial_research_and_failure(client, execution):
    from app.contracts.trips import ToolResult, utcnow
    c, _ = execution
    now = utcnow()
    c.save("weather", [], ToolResult(status="UNKNOWN", source="https://example.gov.cn", observed_at=now, expires_at=now))
    c.repository.finish(c.task_run_id, c.lease, "PARTIAL", error="任务达到运行时间上限", failure={"code": "RUN_TIMEOUT", "stage": "RESEARCH"})
    data = client.get(f"/api/v2/task-runs/{c.task_run_id}").json()
    assert data["failure"]["code"] == "RUN_TIMEOUT"
    assert data["research"]["places"]
    assert data["research"]["missing_facts"]
    assert "lease" not in data


def test_historical_checkpoint_view_recovers_categories_without_rewriting(client, execution):
    c, _ = execution
    original = c.repository.artifacts(c.trip_id, "research")[-1]["payload"]
    incomplete = {**original, "places": original["places"][:1]}
    saved = c.repository.save_artifact(c.task_run_id, c.lease, "research", "checkpoint:legacy-last", incomplete)
    data = client.get(f"/api/v2/task-runs/{c.task_run_id}").json()["research"]
    assert data["groups"]["meal"] and data["groups"]["hotel"]
    assert c.repository.artifact(saved["id"], c.trip_id)["payload"] == incomplete
    assert data["group_statuses"]["hotel"] == "NOT_NEEDED"
    assert data["group_statuses"]["meal"] == "NEEDS_MORE"


def test_saved_drafts_include_failed_unchecked_and_previous_run_results(client, execution):
    from app.contracts.trips import TripMessage
    from app.persistence.models import ValidationRecord
    c, plan = execution
    first = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "first", plan.model_dump(mode="json"))
    plan.title = "返工方案"
    second = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "second", plan.model_dump(mode="json"))
    with c.repository.transaction() as session:
        session.add(ValidationRecord(run_id=c.task_run_id, artifact_id=first["id"],
            payload={"verdict": "FAIL", "issues": [{"rule": "schedule", "verdict": "FAIL", "message": "时间冲突"}], "checked_at": "2026-11-24T01:00:00Z"}))
        session.add(ValidationRecord(run_id=c.task_run_id, artifact_id=second["id"],
            payload={"verdict": "UNKNOWN", "issues": [], "checked_at": "2026-11-24T02:00:00Z"}))
    c.repository.finish(c.task_run_id, c.lease, "PARTIAL")
    next_run = c.repository.message(c.trip_id, c.user_id, TripMessage(content="再调整一下"))
    assert c.repository.claim(next_run["id"], "next-lease")
    third = c.repository.save_artifact(next_run["id"], "next-lease", "plan", "third", plan.model_dump(mode="json"))

    response = client.get(f"/api/v2/trips/{c.trip_id}/drafts")
    assert response.status_code == 200
    rows = response.json()
    assert [row["artifact_id"] for row in rows] == [third["id"], second["id"], first["id"]]
    assert [row["verdict"] for row in rows] == [None, "UNKNOWN", "FAIL"]
    assert rows[0]["run_input"] == "再调整一下"
    assert rows[0]["activity_count"] == 3
    assert rows[0]["start_date"] == "2026-11-01"
    assert all(row["version"] is None and "plan" not in row for row in rows)
    detail = client.get(f"/api/v2/trips/{c.trip_id}/drafts/{first['id']}").json()
    assert detail["plan"]["title"] == "杭州一日游"
    assert detail["validations"][0]["issues"][0]["message"] == "时间冲突"
    assert c.repository.trip(c.trip_id, c.user_id)["current_version"] == 0


def test_draft_detail_rejects_another_trip_artifact_and_research_artifact(client, execution, sample):
    from app.contracts.trips import CreateTrip
    c, plan = execution
    other, run = c.repository.create("owner", CreateTrip(requirements=sample[0]))
    assert c.repository.claim(run["id"], "other-lease")
    artifact = c.repository.save_artifact(run["id"], "other-lease", "plan", "other", plan.model_dump(mode="json"))
    assert client.get(f"/api/v2/trips/{c.trip_id}/drafts/{artifact['id']}").status_code == 404
    assert client.get(f"/api/v2/trips/{c.trip_id}/drafts/{plan.report_ids[0]}").status_code == 404


def test_run_recovers_saved_draft_and_only_returns_its_validation(client, execution):
    from app.persistence.models import TaskRun, ValidationRecord
    c, plan = execution
    first = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "first", plan.model_dump(mode="json"))
    plan.title = "最新草案"
    latest = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "latest", plan.model_dump(mode="json"))
    with c.repository.transaction() as session:
        session.get(TaskRun, c.task_run_id).artifact_id = None
        session.add(ValidationRecord(run_id=c.task_run_id, artifact_id=first["id"],
                                     payload={"verdict": "FAIL", "issues": [], "checked_at": "2026-11-24T01:00:00Z"}))
        session.add(ValidationRecord(run_id=c.task_run_id, artifact_id=latest["id"],
                                     payload={"verdict": "UNKNOWN", "issues": [], "checked_at": "2026-11-24T02:00:00Z"}))
    result = client.get(f"/api/v2/task-runs/{c.task_run_id}").json()
    assert result["artifact_id"] == latest["id"]
    assert result["draft"]["title"] == "最新草案"
    assert [check["verdict"] for check in result["validations"]] == ["UNKNOWN"]
    assert c.repository.run(c.task_run_id)["artifact_id"] is None


def test_published_result_retains_version_when_listed_as_a_saved_draft(client, execution):
    from app.application.execution import TripExecutionController
    c, plan = execution
    artifact = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "publish", plan.model_dump(mode="json"))
    TripExecutionController(c, None).publish(artifact)
    rows = client.get(f"/api/v2/trips/{c.trip_id}/drafts").json()
    assert rows[0]["artifact_id"] == artifact["id"]
    assert rows[0]["version"] == 1 and rows[0]["verdict"] == "PASS"

def test_rejected_rework_is_previewable_and_keeps_preferred_draft(client, execution):
    from app.contracts.agent_io import PlanningDecision
    c, plan = execution
    original = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "initial", plan.model_dump(mode="json"))
    c.repository.update_workflow(c.task_run_id, c.lease, best_deliverable={"artifact_id": original["id"]})
    attempt = {"decision": PlanningDecision(title="返工", days=plan.days).model_dump(mode="json"),
               "issues": [{"code": "UNKNOWN_PRIMARY_PLACE", "message": "地点不在候选池"}]}
    rejected = c.repository.save_artifact(c.task_run_id, c.lease, "planning_attempt", "invalid", attempt)
    path = f"/api/v2/trips/{c.trip_id}/drafts"
    newest, best = client.get(path).json()
    assert best["preferred"] and not newest["preferred"]
    detail = client.get(f"{path}/{rejected['id']}").json()
    assert detail["plan"] is None and detail["kind"] == "planning_attempt"
    assert detail["issues"] == attempt["issues"]
    assert detail["preview_days"][0]["activities"][0]["title"] == plan.days[0].activities[0].title
