from datetime import datetime, timedelta, timezone
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel
from app.db import models as legacy_models

from app.contracts.trips import CreateTrip, Fact, Place, PlanDraft, ResearchReport, TripRequirements
from app.persistence.models import Base
from app.persistence.repository import Repository
from app.tools.travel import RunContext


@pytest.fixture
def sample():
    now = datetime.now(timezone.utc)
    req = TripRequirements(destination="杭州", start_date="2026-11-01", days=1, travelers=2, rooms=1)
    facts = {}
    def fact(key, entity, field, value):
        f = Fact(id=key, entity_id=entity, field=field, value=value, status="VERIFIED", source_url="https://example.gov.cn/travel",
                 observed_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=1))
        facts[key] = f
        return key
    places = []
    activities = []
    for index, (kind, title) in enumerate([("activity", "西湖"), ("meal", "午餐"), ("hotel", "住宿")]):
        pid = f"p{index}"
        fid = fact(f"f{index}", pid, "poi", title)
        places.append(Place(id=pid, name=title, address="杭州", longitude=120.1, latitude=30.2, category=kind, evidence_ids=[fid]))
        activities.append({"id": f"a{index}", "kind": kind, "place_id": pid, "title": title,
                           "start": f"2026-11-01T{9 + index * 3:02}:00:00+08:00", "end": f"2026-11-01T{10 + index * 3:02}:00:00+08:00",
                           "description": "真实地点安排", "evidence_ids": [fid], "costs": []})
    for index in range(3):
        fact(f"baseline-hours-{index}", f"p{index}", "opening_hours", json.dumps({"date": "2026-11-01", "open": "00:00", "close": "23:59"}))
    fact("baseline-reservation", "p0", "reservation", json.dumps({"evidence_type": "rule", "required": False, "scope": "general", "channels": [], "booking_window": None,
                                                                  "applicable_from": None, "applicable_until": None, "weekdays": []}))
    routes = []
    for i in range(2):
        key = fact(f"r{i}", f"p{i}:p{i+1}:transit", "route", json.dumps({"duration_minutes": 30, "distance_meters": 2000}))
        routes.append({"id": f"leg{i}", "from_activity_id": f"a{i}", "to_activity_id": f"a{i+1}", "mode": "transit",
                       "duration_minutes": 30, "distance_meters": 2000, "buffer_minutes": 15, "evidence_ids": [key]})
    report = ResearchReport(goal="研究杭州", summary="已核实地点", places=places, facts=list(facts.values()), missing_facts=[])
    plan = PlanDraft(title="杭州一日游", requirements=req, report_ids=[], days=[{"date": "2026-11-01", "activities": activities, "routes": routes}],
                     missing_facts=[], changed_dates=[])
    return req, plan, report, facts


@pytest.fixture
def repo():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    Base.metadata.create_all(engine)
    yield Repository(engine)
    engine.dispose()


@pytest.fixture
def execution(repo, sample):
    req, plan, report, facts = sample
    trip, run = repo.create("owner", CreateTrip(requirements=req))
    assert repo.claim(run["id"], "lease")
    context = RunContext(trip["id"], run["id"], "owner", "lease", repo, None, None)
    repo.observe(run["id"], "lease", "fixture", {"facts": [f.model_dump(mode="json") for f in facts.values()],
                                                 "places": [p.model_dump(mode="json") for p in report.places]})
    saved = repo.save_artifact(run["id"], "lease", "research", "report", report.model_dump(mode="json"))
    plan.report_ids = [saved["id"]]
    return context, plan


@pytest.fixture(autouse=True)
def no_live_web_credentials(monkeypatch):
    # Real keys may exist in .env; offline tests must never spend search credits.
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "tavily_api_key", "")


@pytest.fixture
def offline_sdk_model(execution):
    from tests.v2.test_sdk_integration import ScriptedModel

    return ScriptedModel(*execution)
