"""An optional rewrite cannot displace a stronger checked itinerary."""
from types import SimpleNamespace

from sqlalchemy import select

from app.application.plan_delivery import PlanDelivery
from app.contracts.trips import PlanDraft, ValidationIssue, ValidationReport
from app.persistence.models import ValidationRecord


def save(context, plan, key):
    return context.repository.save_artifact(context.task_run_id, context.lease, "plan", key,
                                            plan.model_dump(mode="json"))


def quality(score, minutes):
    return {"score": score, "issues": [], "metrics": {"days": [{"travel_minutes": minutes}]}}


def validation(rule, verdict="UNKNOWN"):
    return ValidationReport(verdict=verdict, issues=[ValidationIssue(rule=rule, verdict=verdict, message=rule)])


def test_blocked_revision_cannot_replace_visible_suggestion(execution):
    context, plan = execution
    delivery = PlanDelivery(SimpleNamespace(context=context))
    baseline = save(context, plan, "baseline")
    assert delivery.record(baseline, plan, validation("opening_hours"), quality(80, 60),
                           gap_resolution={"unresolved": [{"id": "baseline-gap"}]})["eligible"]
    draft = save(context, plan.model_copy(update={"title": "Second draft"}), "rewrite")
    receipt = delivery.record(draft, PlanDraft.model_validate(draft["payload"]), validation("route"), quality(100, 10))

    run = context.repository.run(context.task_run_id)
    assert receipt["eligible"] is False and receipt["blocker_count"] == 1
    assert run["artifact_id"] == baseline["id"]
    assert run["workflow_state"]["plan_id"] == draft["id"]
    assert run["workflow_state"]["quality"]["score"] == 80
    assert run["workflow_state"]["gap_resolution"]["unresolved"] == [{"id": "baseline-gap"}]
    assert delivery.latest()["artifact_id"] == draft["id"]
    assert delivery.best(revalidate=False)[0]["id"] == baseline["id"]
    with context.repository.transaction() as session:
        assert {row.artifact_id for row in session.scalars(select(ValidationRecord))} == {baseline["id"], draft["id"]}


def test_equal_rewrite_keeps_earlier_and_material_route_improvement_replaces_it(execution):
    context, plan = execution
    delivery = PlanDelivery(SimpleNamespace(context=context))
    first = save(context, plan, "first")
    same = save(context, plan, "same")
    faster = save(context, plan, "faster")
    verdict = validation("all", "PASS")

    delivery.record(first, plan, verdict, quality(80, 60))
    assert delivery.record(same, plan, verdict, quality(80, 59))["best_deliverable_id"] == first["id"]
    assert delivery.record(faster, plan, verdict, quality(80, 45))["best_deliverable_id"] == faster["id"]


def test_best_draft_is_rechecked_when_evidence_changes(execution):
    context, plan = execution
    fresh_verdicts = {}
    def recheck(artifact):
        return PlanDraft.model_validate(artifact["payload"]), fresh_verdicts[artifact["id"]]

    delivery = PlanDelivery(SimpleNamespace(context=context, validate=recheck))
    baseline = save(context, plan, "verified")
    suggestion = save(context, plan, "suggestion")
    verified = validation("all", "PASS")
    unknown = validation("opening_hours")
    delivery.record(baseline, plan, verified, quality(80, 60))
    delivery.record(suggestion, plan, unknown, quality(100, 45))
    assert delivery.best(revalidate=False)[0]["id"] == suggestion["id"]

    fresh_verdicts.update({baseline["id"]: validation("route"), suggestion["id"]: unknown})
    assert delivery.best()[0]["id"] == suggestion["id"]

    fresh_verdicts[suggestion["id"]] = validation("route")
    assert delivery.best() is None
    delivery.record(suggestion, plan, fresh_verdicts[suggestion["id"]], quality(None, None), discard_best=True)
    run = context.repository.run(context.task_run_id)
    assert run["artifact_id"] == suggestion["id"]
    assert run["workflow_state"]["delivery_level"] == "BLOCKED"
    assert run["workflow_state"]["best_deliverable"] is None
