"""Save raw observations once; use delta receipts outside full stage checkpoints."""
from ..contracts.trips import ResearchReport
from ..persistence.repository import digest


def save_observation(c, operation, params, result, facts=None, places=None):
    c.check()
    payload = {**result.model_dump(mode="json"), "operation": operation,
               "facts": [f.model_dump(mode="json") for f in facts or []],
               "places": [p.model_dump(mode="json") for p in places or []]}
    if operation == "search_poi":
        payload["query"], payload["purpose"] = params[1], params[2] if len(params) > 2 else "activity"
    checkpoint = None
    if operation != "route":
        pool = c.candidate_pool(payload)
        full = operation == "select_candidates"
        chosen = pool["places"] if full else (places or [])
        ids = {p.id for p in chosen}
        evidence = c.evidence().values() if full else (facts or [])
        counts = pool["counts"]
        label = "Research已保留" if pool["assessment_status"] == "ASSESSED" else "已收集待Research评估的"
        checkpoint = ResearchReport(goal="候选评估检查点" if full else "工具增量资料",
            summary=f"{label}游览 {counts['activity']} 个、餐饮 {counts['meal']} 个、住宿 {counts['hotel']} 个地点；事实仍待核实",
            places=chosen, facts=[f for f in evidence if f.entity_id in ids or f.field in ("weather", "route")][-80:],
            missing_facts=["阶段资料尚未独立验证"], candidate_selection=pool["selection"] if full else None).model_dump(mode="json")
    reference = c.repository.observe(c.task_run_id, c.lease, digest([operation, params]), payload,
                                    checkpoint, return_reference=True)
    c.projection.invalidate()
    return c.present({**payload, **reference})
