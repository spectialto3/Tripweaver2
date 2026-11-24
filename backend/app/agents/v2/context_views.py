"""Rebuild durable task state while retaining the latest complete tool exchange.

The model still chooses its next action. This is context compaction, not a
scheduler. Tool calls and outputs stay paired, including argument-error receipts.
"""
import json
import ast

from agents.run import ModelInputData
from ...application.discovery_context import index_places


def _selection_already_saved(payload, state):
    """Only omit an exact successful checkpoint, never an error or new choice."""
    selection, saved = payload.get("selection"), state.get("selection")
    if payload.get("status") != "OK" or not isinstance(selection, dict) or not saved:
        return False
    if any(selection.get(key) != saved.get(key) for key in ("coverage", "rationale")):
        return False
    selected = {place["id"]: place for place in state.get("selected_places", [])}
    choices = selection.get("candidates", [])
    if len(choices) != len(selected):
        return False
    for choice in choices:
        place = selected.get(choice.get("place_id"))
        if not place or choice.get("reason") != place.get("reason"):
            return False
        if choice.get("usage", "visitable_stop") != place.get("usage"):
            return False
    return True


def discovery_receipt(raw, snapshot=None):
    """Reference identities already in the snapshot; retain genuinely new ones."""
    try:
        payload = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        try:
            payload = ast.literal_eval(raw)  # Older SDK dict receipts use Python repr.
        except (ValueError, SyntaxError, TypeError):
            return raw
    if not isinstance(payload, dict):
        return raw
    if payload.get("provider_code") == "INVALID_TOOL_ARGUMENTS":
        return raw
    state = (snapshot or {}).get("research_state", {})
    known = {place["id"]: place for place in [*state.get("selected_places", []), *index_places(state.get("available_index"))]}
    view = {key: payload[key] for key in (
        "status", "error", "provider_code", "retryable", "attempts", "skipped", "message", "results", "selection",
        "report_id", "report_status", "artifact_id", "available_total", "total", "offset", "next_offset",
        "more_candidates_tool", "view_truncated", "omitted_count") if key in payload}
    places = payload.get("batch_index") or payload.get("places") or []
    if not isinstance(places, list) or any(not isinstance(place, dict) for place in places):
        return raw
    known_ids = [place["id"] for place in places if place.get("id") in known]
    if known_ids:
        view["place_ids"] = list(dict.fromkeys(known_ids))
    view["places"] = [{key: place[key] for key in ("id", "name", "category", "address", "longitude", "latitude")
                       if key in place} for place in places if place.get("id") not in known]
    if _selection_already_saved(payload, state):
        view.pop("selection", None)
        view["selection_saved"] = True
    return json.dumps(view, ensure_ascii=False, separators=(",", ":"))


def snapshot_filter(build_snapshot, *, receipt_view=None):
    def refresh(data):
        rows = data.model_data.input
        # Keep only the latest group of tool calls and results. Earlier results
        # are represented by saved candidates, evidence, drafts and attempt history.
        tail = []
        for row in reversed(rows):
            kind = row.get("type") if isinstance(row, dict) else None
            if kind not in {"function_call", "function_call_output", "reasoning"}:
                if tail:
                    break
                continue
            tail.append(row)
            if kind == "function_call" and any(
                    isinstance(item, dict) and item.get("type") == "function_call_output" for item in tail):
                # Continue across parallel calls, stopping at the previous output.
                previous = True
            else:
                previous = False
            if previous:
                break
        tail.reverse()
        # Parallel SDK calls may interleave. Recover matching call records for
        # every retained output without copying earlier conversation turns.
        call_ids = {row.get("call_id") for row in tail if isinstance(row, dict)
                    and row.get("type") == "function_call_output"}
        calls = [row for row in rows if isinstance(row, dict) and row.get("type") == "function_call"
                 and row.get("call_id") in call_ids]
        outputs = [row for row in tail if isinstance(row, dict) and row.get("type") == "function_call_output"]
        snapshot = build_snapshot()
        if receipt_view:
            outputs = [{**row, "output": receipt_view(row.get("output", ""), snapshot)} for row in outputs]
        snapshot_message = {"role": "user", "content": json.dumps(snapshot, ensure_ascii=False, default=str, separators=(",", ":"))}
        return ModelInputData(input=[snapshot_message, *calls, *outputs], instructions=data.model_data.instructions)
    return refresh
