"""Provider, assembly and workflow boundaries from the system review."""
import json
from datetime import timedelta

from agents.agent_output import AgentOutputSchema
import pytest

from app.adapters.model_provider import WireOutputSchema, provider_schema
from app.agents.v2.runtime import SDKRuntime
from app.application.plan_assembler import PlanAssemblyError, assemble_plan, revision_intent
from app.contracts.agent_io import PlanningDecision
from app.contracts.trips import PlanDraft, PlanningTask


def formats(node):
    if isinstance(node, dict):
        return ([node["format"]] if "format" in node else []) + [x for v in node.values() for x in formats(v)]
    if isinstance(node, list):
        return [x for v in node for x in formats(v)]
    return []


def test_provider_schema_does_not_mutate_or_weaken_domain_dates(sample):
    _, plan, _, _ = sample
    original = AgentOutputSchema(PlanDraft)
    wire = WireOutputSchema(original, portable=True)
    assert "date" in formats(original.json_schema())
    assert "date" not in formats(wire.json_schema())
    assert original.validate_json(plan.model_dump_json()) == plan
    raw = plan.model_dump(mode="json")
    raw["days"][0]["date"] = "not-a-date"
    with pytest.raises(Exception):
        wire.validate_json(json.dumps(raw))


def test_provider_supports_all_runtime_tool_schemas(execution, offline_sdk_model):
    c, _ = execution
    runtime = SDKRuntime(c, None, offline_sdk_model)
    schemas = [runtime.planning_tool.params_json_schema, runtime.research_tool.params_json_schema]
    for tool in runtime.manager.tools:
        if hasattr(tool, "params_json_schema"):
            schemas.append(tool.params_json_schema)
    for schema in schemas:
        assert not ({"date", "date-time"} & set(formats(provider_schema(schema))))


def test_model_validation_diagnostics_do_not_persist_untrusted_values():
    from agents.exceptions import ModelBehaviorError
    errors = []
    schema = WireOutputSchema(AgentOutputSchema(PlanningDecision), True, errors.append)
    secret = "https://private.invalid/?key=do-not-store"
    with pytest.raises(ModelBehaviorError):
        schema.validate_json(json.dumps({"title": "test", "days": [], "missing_facts": [], secret: secret}))
    assert errors and "[unexpected_field]" in str(errors)
    assert secret not in str(errors)


def test_assembler_rejects_unknown_places_and_does_not_accept_model_requirements(execution):
    c, p = execution
    decision = PlanningDecision(title=p.title, days=p.days, missing_facts=[])
    intent = revision_intent(c.requirements, "原始目标")
    task = PlanningTask(trip_id=c.trip_id, report_ids=p.report_ids, goal="规划", changed_dates=intent["changed_dates"])
    result = assemble_plan(c, decision, task, intent)
    assert result.requirements == c.requirements
    assert result.report_ids == task.report_ids
    assert result.days[0].activities[0].id != p.days[0].activities[0].id
    assert result.days[0].routes[0].from_activity_id == result.days[0].activities[0].id
    decision.days[0].activities[0].place_id = "untrusted"
    with pytest.raises(ValueError, match="地点"):
        assemble_plan(c, decision, task, intent)


def test_revision_intent_keeps_original_goal_and_resolves_target_day(sample):
    req, p, _, _ = sample
    req.days, req.end_date = 2, req.start_date + timedelta(days=1)
    message = "只修改第2天午餐，其他安排保持"
    intent = revision_intent(req, message, p)
    assert intent["goal"] == message
    assert intent["changed_dates"] == [str(req.end_date)]


def assemble_decision(c, plan):
    intent = revision_intent(c.requirements, "规划当天行程")
    task = PlanningTask(trip_id=c.trip_id, report_ids=plan.report_ids, goal=intent["goal"], changed_dates=intent["changed_dates"])
    return assemble_plan(c, PlanningDecision(title=plan.title, days=plan.days), task, intent)


def test_duplicate_city_transfer_is_returned_as_a_specific_planning_correction(execution):
    c, plan = execution
    transfer = plan.days[0].activities[0].model_copy(update={"id": "transfer", "kind": "transport"})
    plan.days[0].activities.insert(1, transfer)
    with pytest.raises(PlanAssemblyError) as error:
        assemble_decision(c, plan)
    assert error.value.code == "DUPLICATE_TRANSFER_ACTIVITY"
    assert "routes" in error.value.message


def test_independent_transport_stop_remains_supported(execution):
    c, plan = execution
    plan.days[0].activities[1].kind = "transport"
    assembled = assemble_decision(c, plan)
    assert assembled.days[0].activities[1].kind == "transport"


@pytest.mark.parametrize("mismatch", ["missing", "direction", "date"])
def test_nondefault_route_mode_needs_matching_saved_evidence(execution, mismatch):
    c, plan = execution
    leg = plan.days[0].routes[0]
    leg.mode = "walking"
    proof = c.evidence()["r0"].model_copy(update={"id": "walk", "entity_id": "p0:p1:walking"})
    if mismatch == "direction":
        proof.entity_id = "p1:p0:walking"
    elif mismatch == "date":
        proof.applies_on = [plan.days[0].date + timedelta(days=1)]
    if mismatch != "missing":
        c.repository.observe(c.task_run_id, c.lease, "walking-proof", {"facts": [proof.model_dump(mode="json")]})
        c.projection.invalidate()
        leg.evidence_ids = [proof.id]
    with pytest.raises(PlanAssemblyError) as error:
        assemble_decision(c, plan)
    assert error.value.code == "UNSUPPORTED_ROUTE_MODE"


def test_first_draft_can_reuse_a_verified_walking_comparison(execution):
    c, plan = execution
    proof = c.evidence()["r0"].model_copy(update={"id": "walk", "entity_id": "p0:p1:walking"})
    c.repository.observe(c.task_run_id, c.lease, "walking-proof", {"facts": [proof.model_dump(mode="json")]})
    c.projection.invalidate()
    plan.days[0].routes[0].mode = "walking"
    plan.days[0].routes[0].evidence_ids = [proof.id]
    assembled = assemble_decision(c, plan)
    assert assembled.days[0].routes[0].mode == "walking"
    assert assembled.days[0].routes[0].evidence_ids == [proof.id]


def test_projection_reuses_history_until_write(execution, monkeypatch):
    c, _ = execution
    reads = []
    original = c.repository.observations
    def observed(*args, **kwargs):
        reads.append(True)
        return original(*args, **kwargs)
    monkeypatch.setattr(c.repository, "observations", observed)
    c.evidence(); c.places(); c.candidate_pool(); c.research_state()
    assert len(reads) == 1
    c.projection.invalidate()
    c.evidence()
    assert len(reads) == 2


def test_tomorrow_is_not_described_as_outside_forecast_horizon(sample):
    from datetime import datetime, timezone
    from app.application.weather_context import normalize_weather_notes
    req = sample[0]
    req.start_date = datetime.now(timezone.utc).date() + timedelta(days=1)
    req.end_date = req.start_date
    notes = normalize_weather_notes(["明天天气超出预报范围"], req, {})
    assert notes == ["当日天气尚未取得可用预报，出行前确认天气；不能据此声称日期超出预报范围。"]


def test_focused_revision_preserves_unrelated_activities_and_routes(execution):
    c, plan = execution
    saved = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "base-draft", plan.model_dump(mode="json"))
    intent = revision_intent(c.requirements, "只把午餐开始时间改为12:15，游览保持原样", plan)
    intent["base_draft_id"] = saved["id"]
    proposed = plan.model_copy(deep=True)
    proposed.days[0].activities[0].description = "不得应用的无关修改"
    proposed.days[0].activities[1].start = proposed.days[0].activities[1].start.replace(minute=15)
    task = PlanningTask(trip_id=c.trip_id, report_ids=plan.report_ids, goal=intent["goal"], changed_dates=intent["changed_dates"])
    result = assemble_plan(c, PlanningDecision(title=plan.title, days=proposed.days), task, intent)
    assert result.days[0].activities[0] == plan.days[0].activities[0]
    assert result.days[0].activities[1].start.minute == 15
    assert [r.id for r in result.days[0].routes] == [r.id for r in plan.days[0].routes]


async def test_conflicting_keep_exclude_asks_user_without_model(execution):
    from app.application.planning_workflow import PlanningWorkflow
    from app.contracts.trips import HardConstraint
    from app.persistence.models import TaskRun
    from types import SimpleNamespace
    c, _ = execution
    with c.repository.transaction() as session:
        row = session.get(TaskRun, c.task_run_id)
        data = dict(row.requirements)
        data["hard_constraints"] = [HardConstraint(id="a", kind="keep", value="西湖").model_dump(),
                                    HardConstraint(id="b", kind="exclude", value="西湖").model_dump()]
        row.requirements = data
    result = await PlanningWorkflow(SimpleNamespace(context=c)).advance()
    assert result.status == "ASK_USER" and result.questions
    assert not c.repository.run(c.task_run_id)["counters"]
