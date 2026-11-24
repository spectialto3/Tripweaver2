"""Durable progress accounting for Manager-selected refinements."""
from ..persistence.repository import digest
from .planning_materials import current_report


def material_signature(context):
    report = current_report(context)
    payload = report["payload"] if report else {}
    choices = (payload.get("candidate_selection") or {}).get("candidates", [])
    candidates = sorted((item["place_id"], item.get("usage", "visitable_stop")) for item in choices)
    from .planning_workflow import verified_fact_state
    return digest({"candidates": candidates or sorted(p["id"] for p in payload.get("places", [])),
                   "facts": sorted(verified_fact_state(context))})


def draft_signature(context, snapshot):
    if not snapshot:
        return None
    plan = context.repository.artifact(snapshot["artifact_id"], context.trip_id, "plan")["payload"]
    return digest([{"activities": [(a["place_id"], a["start"], a["end"], a["kind"]) for a in day["activities"]],
                    "route_minutes": [r["duration_minutes"] for r in day["routes"]]}
                   for day in plan["days"]])


def state_signature(context):
    state = context.repository.workflow_state(context.task_run_id)
    return digest([material_signature(context), draft_signature(context, state.get("latest_plan"))])


def rejection(context, action, instructions):
    history = context.repository.workflow_state(context.task_run_id).get("refinement", {}).get("history", [])
    signature = state_signature(context)
    if any(row["action"] == action and row["instructions"] == instructions
           and row["input_signature"] == signature for row in history):
        return "相同状态下已经执行过相同要求，请提出有新信息的改进或交付保留草案。"
    recent = [row for row in history if row["action"] == action][-2:]
    if len(recent) == 2 and all(not row["improved"] and row["materials_after"] == material_signature(context)
                                for row in recent):
        return "同一批资料已连续两次没有改善；需要新候选或证据，否则请交付保留草案。"
    return None


def begin(context, action, instructions):
    state = context.repository.workflow_state(context.task_run_id)
    latest = state.get("latest_plan") or {}
    context.repository.update_workflow(context.task_run_id, context.lease, pending_refinement={
        "action": action, "instructions": instructions, "input_signature": state_signature(context),
        "materials_before": material_signature(context), "before_blockers": len(latest.get("blockers", [])),
        "best_before": (state.get("best_deliverable") or {}).get("artifact_id"),
        "had_draft": bool(latest)})


def complete(context, action, instructions, artifact_id):
    state = context.repository.workflow_state(context.task_run_id)
    pending = state.get("pending_refinement")
    if not pending or pending["action"] != action:
        return  # Initial work is tracked by SDK spans and normal tool counters.
    material = material_signature(context)
    latest = state.get("latest_plan") or {}
    improved = (material != pending["materials_before"] if action == "research" else
                len(latest.get("blockers", [])) < pending["before_blockers"]
                or (state.get("best_deliverable") or {}).get("artifact_id") != pending["best_before"])
    row = {**pending, "artifact_id": artifact_id, "improved": improved, "materials_after": material}
    refinement = state.get("refinement", {})
    context.repository.update_workflow(context.task_run_id, context.lease, pending_refinement=None,
        refinement={"history": [*refinement.get("history", []), row]})
