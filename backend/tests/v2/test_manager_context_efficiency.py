"""Manager remembers reviewed content without resending every saved payload."""
import json
from types import SimpleNamespace

from app.agents.v2.context_views import manager_receipt, snapshot_filter
from app.application.execution import TripExecutionController


def filter_input(rows):
    return SimpleNamespace(model_data=SimpleNamespace(input=rows, instructions="fixed instructions"))


def save_draft(c, plan, key="review"):
    controller = TripExecutionController(c, None)
    saved = c.repository.save_artifact(c.task_run_id, c.lease, "plan", key, plan.model_dump(mode="json"))
    controller.register_draft(saved["id"])
    return controller, saved["id"]


def test_snapshot_retains_new_reasoning_and_interleaved_parallel_pairs():
    refresh = snapshot_filter(lambda: {"current": "durable state"})
    refresh(filter_input([{"role": "user", "content": "initial"}]))
    old = [{"type": "reasoning", "id": "old", "content": [{"text": "old thought"}]},
           {"type": "function_call", "call_id": "old", "arguments": "{}"},
           {"type": "function_call_output", "call_id": "old", "output": "old result"}]
    assert refresh(filter_input(old)).input[1:] == old
    reasoning = {"type": "reasoning", "id": "new", "content": [{"text": "original reasoning, unchanged"}]}
    new = [reasoning, {"type": "function_call", "call_id": "a", "arguments": "{}"},
           {"type": "function_call_output", "call_id": "a", "output": "INVALID_TOOL_ARGUMENTS"},
           {"type": "function_call", "call_id": "b", "arguments": "{}"},
           {"type": "function_call_output", "call_id": "b", "output": "successful result"}]
    result = refresh(filter_input([*old, *new]))
    assert result.input[1:] == new
    assert result.input[1] is reasoning
    last = [{"type": "function_call", "call_id": "c", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "c", "output": "done"}]
    assert refresh(filter_input([*old, *new, *last])).input[1:] == last


def test_inspection_is_remembered_and_new_checks_invalidate_it(execution):
    c, plan = execution
    controller, artifact_id = save_draft(c, plan)
    first = controller.inspect_plan(artifact_id)
    assert first["days"][0]["activities"][0]["description"]
    second = controller.inspect_plan(artifact_id)
    assert second["status"] == "UNCHANGED" and "days" not in second
    view = controller.manager_state()["latest_plan"]
    assert view["inspection"]["pages"]["0:0"]["next_day_offset"] is None
    assert view["inspection"]["unchanged_reads"] == 1
    assert len(view["itinerary"][0]["activities"]) == len(plan.days[0].activities)
    assert view["itinerary"][0]["activities"][0][2] == plan.days[0].activities[0].title

    state = c.repository.workflow_state(c.task_run_id)
    latest = state["latest_plan"]
    issue = {"rule": "schedule", "message": "新的时间冲突", "verdict": "FAIL", "repairable": True,
             "activity_ids": ["a0"], "evidence_ids": []}
    latest["validation"]["issues"].append(issue)
    latest["blockers"].append(issue)
    c.repository.update_workflow(c.task_run_id, c.lease, latest_plan=latest)
    changed = controller.inspect_plan(artifact_id)
    assert changed["status"] == "OK" and changed["revision"] != first["revision"]
    assert issue in changed["issues"]
    assert issue in controller.manager_state()["latest_plan"]["validation"]["issues"]


def test_trip_inspection_recognizes_budget_only_changes(execution):
    c, plan = execution
    controller = TripExecutionController(c, None)
    assert controller.inspect_trip()["status"] == "OK"
    assert controller.inspect_trip()["status"] == "UNCHANGED"
    c.repository.record_model_usage(c.task_run_id, c.lease, 10, 10, 100000, phase="manager")
    assert controller.inspect_trip()["status"] == "UNCHANGED"
    assert controller.manager_state()["inspection_progress"]["unchanged_trip_reads"] == 2
    save_draft(c, plan)
    assert controller.inspect_trip()["status"] == "OK"


def test_manager_state_deduplicates_best_and_keeps_all_failures(execution):
    c, plan = execution
    controller, artifact_id = save_draft(c, plan)
    assert controller.manager_state()["best_deliverable"]["same_as"] == "latest_plan"
    state = c.repository.workflow_state(c.task_run_id)
    latest = state["latest_plan"]
    failures = [{"rule": "schedule", "message": f"时间冲突{i}", "verdict": "FAIL", "repairable": True,
                 "activity_ids": ["a0"], "evidence_ids": []} for i in range(12)]
    latest["validation"]["issues"] = failures + [{"rule": "opening_hours", "message": "普通营业待确认",
        "verdict": "UNKNOWN", "repairable": False, "activity_ids": ["a0"], "evidence_ids": []}]
    latest["blockers"] = failures
    c.repository.update_workflow(c.task_run_id, c.lease, latest_plan=latest)
    view = controller.manager_state()["latest_plan"]
    assert view["artifact_id"] == artifact_id
    assert view["validation"]["issues"] == failures
    assert view["validation"]["routine_unknowns"] == {"opening_hours": 1}


def test_successful_receipt_references_snapshot_but_error_is_untouched(execution):
    c, plan = execution
    controller, artifact_id = save_draft(c, plan)
    state = c.repository.workflow_state(c.task_run_id)
    receipt = {**controller.delivery.present(state["latest_plan"]),
               "best_deliverable_id": artifact_id, "selected_for_delivery": True}
    compact = json.loads(manager_receipt(json.dumps(receipt), {"trip_state": controller.manager_state()}))
    assert compact["best_deliverable_id"] == artifact_id and compact["selected_for_delivery"]
    assert compact["state_reference"] == "trip_state.latest_plan"
    assert "itinerary" not in compact and "validation" not in compact
    for error in ({"status": "FINISH_REJECTED", "reason": "还没有方案"},
                  {"status": "UNKNOWN", "provider_code": "INVALID_TOOL_ARGUMENTS", "error": "bad JSON"}):
        raw = json.dumps(error)
        assert manager_receipt(raw, {"trip_state": controller.manager_state()}) == raw
