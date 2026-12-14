"""Regression tests for real-run audit fixes (2026-12-11)."""
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.agents.v2.runtime import MANAGER
from app.api.main import app
from app.api.routes import trips_v2
from app.application.plan_delivery import PlanDelivery
from app.contracts.trips import (
    CandidateChoice,
    CandidateCoverage,
    HardConstraint,
    ResearchSelection,
    ToolResult,
    utcnow,
)
from app.domain.gaps import resolve_plan_gaps
from app.domain.itinerary_quality import assess_quality
from app.domain.services import ValidationEngine
from app.services.security_service import get_current_user


def _mark_open_area(report):
    report = report.model_copy(deep=True)
    report.candidate_selection = ResearchSelection(
        candidates=[
            CandidateChoice(
                place_id=place.id,
                reason="开放空间测试",
                entry_kind="open_area" if place.id == "p0" else "unknown",
            )
            for place in report.places
        ],
        coverage=[
            CandidateCoverage(category=role, status="SUFFICIENT", reason="已覆盖")
            for role in ("activity", "meal", "hotel")
        ],
        rationale="开放空间场景",
    )
    return report


def test_open_area_and_restaurant_prose_missing_facts_do_not_block_suggestion(sample):
    req, plan, report, facts = sample
    plan.days[0].activities = plan.days[0].activities[:2]
    plan.days[0].routes = plan.days[0].routes[:1]
    facts.pop("baseline-hours-0")
    facts.pop("baseline-hours-1")
    facts.pop("baseline-reservation")

    report = _mark_open_area(report)
    report.missing_facts = [
        "西湖开放景点在2026-11-01的冬季临时管制/闭园信息未核实。",
        "茅家埠周边备选餐馆的午市营业时间、人均消费及排队/预约情况未核实，按行程校验处理。",
    ]

    resolution = resolve_plan_gaps(plan, [report], facts)
    # Restaurant prose must not expand onto the open_area sightseeing stop p0.
    assert not any(
        gap.entity_id == "p0" and gap.field == "reservation" and "餐馆" in gap.message
        for gap in resolution.all_gaps
    )
    # Routine open_area notes stay as reference unknowns, not critical blockers.
    assert not any(gap.entity_id == "p0" and gap.critical for gap in resolution.unresolved)

    validation = ValidationEngine().validate(plan, req, [report], facts)
    assert validation.verdict == "PASS"
    assert not any(issue.rule == "research_gap" for issue in validation.issues)
    assert not any(issue.rule == "opening_hours" and issue.activity_ids == ["a1"] for issue in validation.issues)
    assert PlanDelivery.is_deliverable(plan, validation)

    # Safety invariant 1: an explicit closing fact on open_area still FAILs.
    closed = facts["f0"].model_copy(
        update={
            "id": "closed-open-area",
            "field": "opening_hours",
            "value": json.dumps({"date": "2026-11-01", "open": "00:00", "close": "23:59", "closed": True}),
            "payload": None,
        }
    )
    facts_with_closed = {**facts, closed.id: closed}
    failed = ValidationEngine().validate(plan, req, [report], facts_with_closed)
    assert failed.verdict == "FAIL"
    assert not PlanDelivery.is_deliverable(plan, failed)

    # Safety invariant 2: explicit user constraint still enforces opening hours on open_area.
    strict_req = req.model_copy(
        update={"hard_constraints": [HardConstraint(id="must-hours", kind="other", value="必须确认开放时间")]}
    )
    strict_plan = plan.model_copy(update={"requirements": strict_req})
    strict_res = resolve_plan_gaps(strict_plan, [report], facts)
    assert any(gap.entity_id == "p0" and gap.field == "opening_hours" and gap.critical for gap in strict_res.unresolved)


def test_route_comparison_note_in_plan_missing_facts_does_not_become_unknown_blocker(sample):
    req, plan, report, facts = sample
    plan.missing_facts = [
        "苏堤至茅家埠现有实查公交方案约38.7分钟，未找到总耗时≤20分钟的公交/游线证据；本稿按公交衔接并预留等车缓冲。"
    ]
    validation = ValidationEngine().validate(plan, req, [report], facts)
    assert not any("字段 unknown" in issue.message for issue in validation.issues)
    assert validation.verdict == "PASS"


def test_travel_ratio_excludes_synthetic_buffers_while_preserving_travel_minutes(sample):
    _, plan, report, facts = sample
    # Two 60-min non-hotel activities (120 min) + two 20-min routes (40 min pure, 70 min with 15-min buffers).
    for index, route in enumerate(plan.days[0].routes):
        route.duration_minutes = 20
        route.buffer_minutes = 15
        facts[f"r{index}"].value = json.dumps({"duration_minutes": 20, "distance_meters": 1500})
    quality = assess_quality(plan, [report], facts)
    day = quality["metrics"]["days"][0]
    assert day["route_duration_minutes"] == 40
    assert day["travel_minutes"] == 70
    assert day["known_travel_minutes"] == 70
    # 40 / (120 + 40) = 0.25 <= 0.40: no false travel_ratio warning caused by 15-min buffers.
    assert day["travel_ratio"] == 0.25
    assert not any(issue["rule"] == "travel_ratio" for issue in quality["issues"])

    # When actual route duration itself exceeds 40%, the warning still triggers.
    for index, route in enumerate(plan.days[0].routes):
        route.duration_minutes = 50
        facts[f"r{index}"].value = json.dumps({"duration_minutes": 50, "distance_meters": 5000})
    heavy = assess_quality(plan, [report], facts)
    assert heavy["metrics"]["days"][0]["travel_ratio"] > 0.4
    assert any(issue["rule"] == "travel_ratio" for issue in heavy["issues"])


def test_route_observation_does_not_create_research_checkpoint_artifact(execution):
    c, _ = execution
    before_artifacts = len(c.repository.artifacts(c.trip_id, "research"))
    before_events = [e for e in c.repository.events(c.task_run_id) if e["type"] == "research_ready"]
    now = utcnow()
    c.save(
        "route",
        ["p0", "p1", "transit", "2026-11-01"],
        ToolResult(
            status="OK",
            source="https://restapi.amap.com/v3/direction/transit/integrated",
            observed_at=now,
            expires_at=now + timedelta(hours=1),
            data={"duration_minutes": 20, "distance_meters": 1500},
        ),
    )
    after_artifacts = len(c.repository.artifacts(c.trip_id, "research"))
    after_events = [e for e in c.repository.events(c.task_run_id) if e["type"] == "research_ready"]
    assert after_artifacts == before_artifacts
    assert len(after_events) == len(before_events)


def test_api_hides_internal_workflow_state_from_trip_and_run_responses(repo, sample, monkeypatch):
    app.dependency_overrides[trips_v2.repository] = lambda: repo
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id="owner")
    monkeypatch.setattr(trips_v2, "dispatch", AsyncMock(return_value=False))
    try:
        client = TestClient(app)
        created = client.post(
            "/api/v2/trips",
            json={"requirements": sample[0].model_dump(mode="json"), "request_id": "wf-hide"},
        ).json()
        assert repo.claim(created["run_id"], "lease-1")
        repo.update_workflow(
            created["run_id"],
            "lease-1",
            delivery_level="SUGGESTED",
            manager_inspections={"huge": "internal-only"},
        )

        trip_payload = client.get(f"/api/v2/trips/{created['trip_id']}").json()
        assert "workflow_state" not in trip_payload["latest_run"]
        assert trip_payload["latest_run"]["delivery_level"] == "SUGGESTED"

        run_payload = client.get(f"/api/v2/task-runs/{created['run_id']}").json()
        assert "workflow_state" not in run_payload
        assert run_payload["delivery_level"] == "SUGGESTED"

        cancelled = client.post(f"/api/v2/task-runs/{created['run_id']}/cancel").json()
        assert "workflow_state" not in cancelled
    finally:
        app.dependency_overrides.clear()


def test_manager_prompt_documents_hard_buffer_and_avoids_redundant_inspect_trip():
    assert "15 分钟" in MANAGER and "压缩" in MANAGER
    assert "重复调用 inspect_trip" in MANAGER
