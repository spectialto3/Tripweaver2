"""Bounded model-visible tool receipts; raw responses remain in persistence."""
import json
from copy import deepcopy
from ..domain.research import POI_FIELDS, progress_view
from ..application.time_limits import visible_seconds


def bound_model_result(payload, *, max_bytes=19_000):
    """Bound the final model-visible object, after every tool has appended data.

    Only this view is reduced. Persisted observations, facts and source bodies
    remain untouched, and continuation metadata makes omitted data explicit.
    """
    output = deepcopy(payload)
    size = lambda: len(json.dumps(output, ensure_ascii=False, default=str).encode("utf-8"))
    if size() <= max_bytes:
        return output
    output["view_truncated"] = True
    output["omitted_count"] = output.get("omitted_count", 0)
    output["message"] = output.get("message") or "模型视图已裁剪，完整原始资料已保存；必要时按ID或分页继续读取。"
    # Free text and repeated metadata are lower priority than real identity IDs.
    for page in output.get("pages", []):
        if len(page.get("content", "")) > 1600:
            page["content"] = page["content"][:1600]
            page["view_truncated"] = True
    for result in output.get("results", []):
        if isinstance(result, dict) and "snippet" in result:
            result["snippet"] = result["snippet"][:220]
    for key in ("facts", "batch_index", "places", "results", "pages"):
        rows = output.get(key)
        if not isinstance(rows, list):
            continue
        minimum = 1 if key in {"places", "results", "pages"} else 0
        while size() > max_bytes and len(rows) > minimum:
            rows.pop()
            output["omitted_count"] += 1
    if size() > max_bytes:
        # A single oversized provider field may itself exceed the whole budget.
        # Retain a usable ID and explicit tool continuation, not partial JSON.
        for key in ("facts", "batch_index", "places", "results", "pages"):
            for row in output.get(key, []):
                if not isinstance(row, dict):
                    continue
                for field in ("address", "description", "summary", "content", "snippet", "value"):
                    if isinstance(row.get(field), str) and len(row[field]) > 300:
                        row[field + "_preview"] = row.pop(field)[:300]
                        row["view_truncated"] = True
    if size() > max_bytes:
        core = {k: output[k] for k in ("status", "provider_code", "error", "observation_id", "artifact_id", "report_id", "report_status", "budgets", "more_candidates_tool", "available_total", "offset", "limit", "total", "next_offset", "selection_complete") if k in output}
        core.update(view_truncated=True, omitted_count=output["omitted_count"],
                    message="资料过长，完整原始记录已保存；请使用分页候选或指定报告读取必要对象。")
        return core
    return output


def compact_poi_value(value):
    try:
        raw = json.loads(value)
        return json.dumps({k: raw.get(k) for k in POI_FIELDS}, ensure_ascii=False)
    except (ValueError, TypeError, AttributeError):
        return value


def present_tool_result(c, payload):
    # Raw responses stay in ToolObservation, outside the model context.
    output = {k: payload.get(k) for k in ("status", "source", "error", "observation_id", "artifact_id", "report_id", "report_status", "provider_code", "retryable", "attempts")}
    output.update(remaining_seconds=visible_seconds(c.remaining_seconds), budgets=c.budget_state(), facts=[], places=[], omitted_count=0)
    pool = c.candidate_pool()
    allowed_ids = {p.id for p in pool["available_places"]}
    output["research_progress"] = progress_view(pool)
    # Places are the usable result. POI facts otherwise duplicate all of this data.
    for kind in ("places", "facts"):
        for item in payload.get(kind, []):
            item = dict(item)
            if payload.get("operation") in ("search_poi", "detail"):
                entity = item["id"] if kind == "places" else item["entity_id"]
                if entity not in allowed_ids:
                    output["omitted_count"] += 1
                    continue
            # Also compact observations cached before the refactor.
            if kind == "facts" and item["field"] == "poi":
                if any(p["id"] == item["entity_id"] for p in output["places"]):
                    continue
                item["value"] = compact_poi_value(item["value"])
            output[kind].append(item)
            if len(output[kind]) > (5 if kind == "places" and payload.get("operation") != "search_batch" else 12) or len(json.dumps(output, ensure_ascii=False).encode("utf-8")) > 19_000:
                output[kind].pop()
                output["omitted_count"] += 1
    return bound_model_result(output)

