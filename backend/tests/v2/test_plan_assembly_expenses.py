import json

from app.application.plan_assembler import assemble_plan, revision_intent
from app.contracts.agent_io import PlanningDecision
from app.contracts.trips import BudgetLimit, CostItem, PlanningTask, ResearchReport
from app.domain.services import ValidationEngine
from app.persistence.models import TaskRun


def test_program_id_assignment_preserves_expense_and_route_evidence(execution):
    c, plan = execution
    req = c.requirements
    req.budget = BudgetLimit(amount=100, includes=["transport"])
    req.overnight = False
    plan.requirements = req
    plan.days[0].activities = plan.days[0].activities[:2]
    plan.days[0].routes = plan.days[0].routes[:1]
    route = plan.days[0].routes[0]
    proof = c.evidence()["r0"].model_copy(deep=True)
    proof.id, proof.field = "fare", "cost"
    proof.value = json.dumps({"category": "transport", "basis": "person", "lower": 2, "upper": 2})
    route.costs = [CostItem(id="fare-item", category="transport", basis="person", lower=2, upper=2,
                           quantity=req.travelers, evidence_ids=[proof.id], covers=[route.id])]
    with c.repository.transaction() as session:
        session.get(TaskRun, c.task_run_id).requirements = req.model_dump(mode="json")
    c.repository.observe(c.task_run_id, c.lease, "fare", {"facts": [proof.model_dump(mode="json")]})
    c.projection.invalidate()
    task = PlanningTask(trip_id=c.trip_id, goal="规划", report_ids=plan.report_ids)
    intent = revision_intent(req, "一日游，无需住宿")
    assembled = assemble_plan(c, PlanningDecision(title=plan.title, days=plan.days, missing_facts=[]), task, intent)
    leg = assembled.days[0].routes[0]
    assert leg.id != route.id
    assert leg.costs[0].covers == [leg.id]
    reports = [ResearchReport.model_validate(c.repository.artifact(rid, c.trip_id, "research")["payload"])
               for rid in task.report_ids]
    verdict = ValidationEngine().validate(assembled, req, reports, c.evidence())
    assert verdict.verdict == "PASS", verdict.model_dump_json()
