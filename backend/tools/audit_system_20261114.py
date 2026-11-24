"""Offline review probes. No network, production DB writes, or model calls.

Run from backend: python tools/audit_system_20261114.py
These observations describe the reviewed implementation, not desired behavior.
The baseline intentionally reuses the project's validation fixture.
"""
from contextlib import contextmanager
from datetime import timedelta
import json
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel

from tests.v2.conftest import sample
from app.contracts.trips import BudgetLimit, CostItem, CreateTrip, Fact, ResearchSelection, utcnow
from app.db.models import User
from app.domain.research import apply_selection, select_candidates
from app.domain.services import PlanDiffService, ValidationEngine
from app.persistence.models import Base, TaskRun, Trip
from app.persistence.repository import Repository
from app.services.auth_service import AuthService


def emit(case, **result):
    print(json.dumps({"case": case, **result}, ensure_ascii=False, default=str))


def validate(case, alter):
    req, plan, report, facts = sample.__wrapped__()
    alter(req, plan, report, facts)
    result = ValidationEngine().validate(plan, req, [report], facts)
    emit(case, verdict=result.verdict, rules=[i.rule for i in result.issues],
         messages=[i.message for i in result.issues])


def single_activity(req, plan, report, facts):
    plan.days[0].activities = plan.days[0].activities[:1]
    plan.days[0].routes = []


def report_gap(req, plan, report, facts):
    report.missing_facts = ["该景点可能关闭，需核实预约"]
    plan.missing_facts = []


def wrong_mode(req, plan, report, facts):
    req.transportation = "transit"
    plan.requirements = req
    for leg in plan.days[0].routes:
        leg.mode = "driving"
    for fact in facts.values():
        if fact.field == "route":
            fact.entity_id = fact.entity_id.replace(":transit", ":driving")


def add_cost(activity, category, facts):
    fid = "fee-" + category
    now = utcnow()
    facts[fid] = Fact(id=fid, entity_id=activity.place_id, field="cost",
                      value=json.dumps(dict(category=category, basis="group", lower=2, upper=2)),
                      status="VERIFIED", source_url="https://example.gov.cn",
                      observed_at=now - timedelta(seconds=5), expires_at=now + timedelta(hours=1))
    activity.costs.append(CostItem(id="c-" + category, category=category, basis="group",
                                   lower=2, upper=2, quantity=1, evidence_ids=[fid]))


def missing_transfer_fee(req, plan, report, facts):
    req.budget = BudgetLimit(amount=100, includes=["transport"])
    plan.requirements = req
    add_cost(plan.days[0].activities[0], "transport", facts)


def no_overnight_budget(req, plan, report, facts):
    req.budget = BudgetLimit(amount=100)
    plan.requirements = req
    plan.days[0].activities = plan.days[0].activities[:2]
    plan.days[0].routes = plan.days[0].routes[:1]
    for activity in plan.days[0].activities:
        add_cost(activity, activity.kind, facts)
    add_cost(plan.days[0].activities[0], "transport", facts)


def main():
    for case, alter in [
        ("baseline", lambda *args: None),
        ("single_activity_without_meals_or_hours", single_activity),
        ("report_gap_dropped_by_plan", report_gap),
        ("driving_against_transit_requirement", wrong_mode),
        ("two_transfers_only_one_transport_fee", missing_transfer_fee),
        ("no_overnight_with_default_budget", no_overnight_budget),
    ]:
        validate(case, alter)

    req, plan, report, facts = sample.__wrapped__()
    selection = ResearchSelection(candidates=[], coverage=[
        dict(category=category, status="NOT_NEEDED", reason="无需此类别")
        for category in ("activity", "meal", "hotel")], rationale="无需候选")
    pool = apply_selection(req, select_candidates(req, {}, {}), selection)
    emit("empty_selection_all_not_needed", discovery_complete=pool["discovery_complete"])
    before = plan.model_dump(mode="json")
    plan.days[0].routes[0].duration_minutes = 100
    emit("route_only_version_diff", diff=PlanDiffService.compare(before, plan.model_dump(mode="json")))

    # Isolated database, including account deletion; never bind to application engine.
    local = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(local)
    Base.metadata.create_all(local)
    repo = Repository(local)
    with Session(local) as session:
        session.add(User(id="audit-local-user", email="audit@example.invalid"))
        session.commit()
    trip, run = repo.create("audit-local-user", CreateTrip(requirements=req))
    repo.claim(run["id"], "old")
    with repo.transaction() as session:
        row = session.get(TaskRun, run["id"])
        row.heartbeat_at = utcnow() - timedelta(seconds=90)
        row.deadline_at = utcnow() - timedelta(seconds=30)
    claimed = repo.claim(run["id"], "new")
    try:
        repo.heartbeat(run["id"], "new")
        heartbeat_error = None
    except Exception as exc:
        heartbeat_error = type(exc).__name__
    emit("expired_run_reclaimed", claimed=claimed, heartbeat_error=heartbeat_error,
         status=repo.run(run["id"])["status"])

    @contextmanager
    def local_session():
        with Session(local) as session:
            yield session

    with patch("app.services.auth_service.session_scope", local_session):
        AuthService.__new__(AuthService).delete_account("audit-local-user")
    with Session(local) as session:
        emit("account_delete_v2_retention", user_exists=session.get(User, "audit-local-user") is not None,
             trip_exists=session.get(Trip, trip["id"]) is not None,
             run_exists=session.get(TaskRun, run["id"]) is not None)
    local.dispose()


if __name__ == "__main__":
    main()
