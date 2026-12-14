"""Tests for candidate card pool API and structured card-board replanning."""
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.api.main import app
from app.api.routes import trips_v2
from app.application.planning_workflow import prepare_run_context
from app.contracts.trips import (
    CandidateChoice,
    CandidateCoverage,
    CardBoardEdits,
    Fact,
    Place,
    ResearchReport,
    ResearchSelection,
    StagedCardItem,
    StagedDayBoard,
    TripMessage,
    utcnow,
)
from app.services.security_service import get_current_user
from app.tools.travel import RunContext


def _setup_multi_candidate_trip(execution):
    c, plan = execution
    now = utcnow()
    # Add two extra real discovered POIs: one selected-but-unscheduled, one discovered-only, plus a region_anchor.
    extra_places = [
        Place(id="p-alt", name="雷峰塔", address="西湖南线", longitude=120.148, latitude=30.231, category="风景名胜;景点", evidence_ids=["f-alt"]),
        Place(id="p-extra", name="九溪烟树", address="西湖西南", longitude=120.118, latitude=30.195, category="风景名胜;公园", evidence_ids=["f-extra"]),
        Place(id="p-anchor", name="西湖风景名胜区", address="杭州西湖", longitude=120.14, latitude=30.24, category="风景名胜;景区", evidence_ids=["f-anchor"]),
    ]
    extra_facts = [
        Fact(id=f"f-{suffix}", entity_id=pid, field="poi", value=json.dumps({"id": pid, "name": name, "typecode": "110200"}),
             status="VERIFIED", source_url="https://restapi.amap.com/v3/place/text",
             observed_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=2))
        for suffix, pid, name in [("alt", "p-alt", "雷峰塔"), ("extra", "p-extra", "九溪烟树"), ("anchor", "p-anchor", "西湖风景名胜区")]
    ]
    c.repository.observe(c.task_run_id, c.lease, "extra-pois", {
        "operation": "search_poi",
        "status": "OK",
        "facts": [f.model_dump(mode="json") for f in extra_facts],
        "places": [p.model_dump(mode="json") for p in extra_places],
    })
    # Update existing research artifact with selection including p-alt (visitable_stop) and p-anchor (region_anchor).
    orig_report = c.repository.artifact(plan.report_ids[0], c.trip_id, "research")["payload"]
    selection = ResearchSelection(
        candidates=[
            CandidateChoice(place_id="p0", reason="核心游览点", usage="visitable_stop", entry_kind="open_area"),
            CandidateChoice(place_id="p1", reason="午餐餐厅", usage="visitable_stop", entry_kind="unknown"),
            CandidateChoice(place_id="p2", reason="住宿酒店", usage="visitable_stop", entry_kind="unknown"),
            CandidateChoice(place_id="p-alt", reason="备选景点", usage="visitable_stop", entry_kind="controlled_entry"),
            CandidateChoice(place_id="p-anchor", reason="区域背景", usage="region_anchor", entry_kind="open_area"),
        ],
        coverage=[CandidateCoverage(category=role, status="SUFFICIENT", reason="足够") for role in ("activity", "meal", "hotel")],
        rationale="西湖候选池",
    )
    merged_places = [*orig_report["places"], extra_places[0].model_dump(mode="json"), extra_places[2].model_dump(mode="json")]
    report_artifact = c.repository.save_artifact(
        c.task_run_id, c.lease, "research", "with-selection",
        {**orig_report, "places": merged_places, "candidate_selection": selection.model_dump(mode="json")},
    )
    plan.report_ids = [report_artifact["id"]]
    plan.days[0].activities[0].alternative_place_id = "p-alt"
    plan.days[0].activities[0].alternative_reason = "雨天可切换"
    plan_artifact = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "base-plan", plan.model_dump(mode="json"))
    return c, plan, plan_artifact


def test_candidates_endpoint_categorizes_real_pois_and_excludes_region_anchors(execution, monkeypatch):
    c, _, _ = _setup_multi_candidate_trip(execution)
    app.dependency_overrides[trips_v2.repository] = lambda: c.repository
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=c.user_id)
    monkeypatch.setattr(trips_v2, "dispatch", AsyncMock(return_value=False))
    try:
        client = TestClient(app)
        resp = client.get(f"/api/v2/trips/{c.trip_id}/candidates")
        assert resp.status_code == 200
        items = {item["place_id"]: item for item in resp.json()["candidates"]}
        assert "p-anchor" not in items
        assert items["p-alt"]["tier"] == "alternative"
        assert items["p-alt"]["in_current_plan"] is False
        assert items["p-alt"]["entry_kind"] == "controlled_entry"
        assert items["p-extra"]["tier"] == "discovered"
        assert items["p-extra"]["in_current_plan"] is False
        assert items["p0"]["in_current_plan"] is True
        assert items["p0"]["entry_kind"] == "open_area"
    finally:
        app.dependency_overrides.clear()


def test_card_edits_with_discovered_real_poi_reuses_research_and_extends_candidates(execution):
    c, plan, plan_artifact = _setup_multi_candidate_trip(execution)
    c.repository.finish(c.task_run_id, c.lease, "COMPLETED", outcome={"status": "PLAN_READY", "plan_id": plan_artifact["id"], "summary": "done", "questions": []})

    edits = CardBoardEdits(
        base_artifact_id=plan_artifact["id"],
        days=[
            StagedDayBoard(
                date=plan.days[0].date,
                items=[
                    StagedCardItem(activity_id="a0", place_id="p0", kind="activity", title="西湖", locked=True),
                    StagedCardItem(place_id="p-extra", kind="activity", title="九溪烟树"),
                    StagedCardItem(activity_id="a1", place_id="p1", kind="meal", title="午餐"),
                    StagedCardItem(activity_id="a2", place_id="p2", kind="hotel", title="住宿"),
                ],
            )
        ],
        removed_place_ids=[],
    )
    next_run = c.repository.message(
        c.trip_id, c.user_id,
        TripMessage(content="按卡片看板重规划：拖入九溪烟树", card_edits=edits, request_id="card-edit-1"),
    )
    assert c.repository.claim(next_run["id"], "lease-2")
    next_ctx = RunContext(c.trip_id, next_run["id"], c.user_id, "lease-2", c.repository, None, None)

    intent = prepare_run_context(next_ctx)
    assert intent["base_draft_id"] == plan_artifact["id"]
    assert intent["changed_dates"] == [str(plan.days[0].date)]
    assert intent["card_edits"]["days"][0]["items"][1]["place_id"] == "p-extra"

    state = c.repository.workflow_state(next_run["id"])
    assert state["reuse_reports_only"] is True
    assert state["research_reused"] is True
    assert len(state["report_ids"]) == 1
    extended = ResearchReport.model_validate(c.repository.artifact(state["report_ids"][0], c.trip_id, "research")["payload"])
    assert "p-extra" in {p.id for p in extended.places}
    assert any(ch.place_id == "p-extra" and ch.usage == "visitable_stop" for ch in extended.candidate_selection.candidates)


def test_card_edits_with_custom_query_allows_research_discovery(execution):
    c, plan, plan_artifact = _setup_multi_candidate_trip(execution)
    c.repository.finish(c.task_run_id, c.lease, "COMPLETED", outcome={"status": "PLAN_READY", "plan_id": plan_artifact["id"], "summary": "done", "questions": []})

    edits = CardBoardEdits(
        base_artifact_id=plan_artifact["id"],
        days=[
            StagedDayBoard(
                date=plan.days[0].date,
                items=[
                    StagedCardItem(activity_id="a0", place_id="p0", kind="activity", title="西湖"),
                    StagedCardItem(custom_query="灵隐寺", kind="activity", title="灵隐寺"),
                ],
            )
        ],
    )
    next_run = c.repository.message(
        c.trip_id, c.user_id,
        TripMessage(content="加入灵隐寺重规划", card_edits=edits, request_id="card-edit-custom"),
    )
    assert c.repository.claim(next_run["id"], "lease-3")
    next_ctx = RunContext(c.trip_id, next_run["id"], c.user_id, "lease-3", c.repository, None, None)
    prepare_run_context(next_ctx)
    state = c.repository.workflow_state(next_run["id"])
    assert not state.get("reuse_reports_only")
