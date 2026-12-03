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
        if choice.get("entry_kind", "unknown") != place.get("entry_kind", "unknown"):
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


def manager_receipt(raw, snapshot=None):
    """Reference a saved draft once; never remove a rejection or tool error."""
    try:
        payload = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return raw
    if not isinstance(payload, dict):
        return raw
    if (payload.get("error") or payload.get("provider_code") == "INVALID_TOOL_ARGUMENTS"
            or payload.get("status") not in (None, "READY", "PARTIAL", "OK", "UNCHANGED")):
        return raw
    # inspect_plan's first full page is new information. Later reads already
    # return an UNCHANGED reference, with remembered details in the snapshot.
    if "days" in payload:
        return raw
    state = (snapshot or {}).get("trip_state", {})
    for key in ("latest_plan", "best_deliverable"):
        draft = state.get(key) or {}
        if not payload.get("artifact_id") or payload["artifact_id"] != draft.get("artifact_id"):
            continue
        if not any(name in payload for name in ("itinerary", "validation", "quality")):
            return raw
        repeated = {"title", "day_count", "activity_count", "eligible", "itinerary", "omitted_days",
                    "validation", "blocker_count", "quality"}
        view = {name: value for name, value in payload.items() if name not in repeated}
        view["state_reference"] = f"trip_state.{draft.get('same_as', key)}"
        return json.dumps(view, ensure_ascii=False, separators=(",", ":"))
    return raw


def _latest_exchange(rows, seen_calls):
    """Keep a complete new response, including untouched provider reasoning."""
    calls = {row.get("call_id"): index for index, row in enumerate(rows)
             if isinstance(row, dict) and row.get("type") == "function_call"}
    completed = {row.get("call_id") for row in rows if isinstance(row, dict)
                 and row.get("type") == "function_call_output"} & calls.keys()
    if not completed:
        return []
    selected = completed - seen_calls if seen_calls is not None else set()
    if not selected:
        # A fresh filter may be attached to an existing conversation. Prefer
        # the last response's reasoning boundary; otherwise use its final batch.
        last_call = max(calls[key] for key in completed)
        reasoning = [index for index, row in enumerate(rows[:last_call])
                     if isinstance(row, dict) and row.get("type") == "reasoning"]
        if reasoning:
            selected = {key for key in completed if calls[key] > reasoning[-1]}
        else:
            selected = set()
            for row in reversed(rows):
                if not isinstance(row, dict):
                    break
                if row.get("type") == "function_call_output":
                    selected.add(row.get("call_id"))
                elif row.get("type") == "function_call" and selected:
                    break
                elif row.get("type") != "reasoning" and selected:
                    break
            selected &= completed
    if not selected:
        return []
    first_call, last_call = min(calls[key] for key in selected), max(calls[key] for key in selected)
    start = 0
    for index, row in enumerate(rows[:first_call]):
        if not isinstance(row, dict) or row.get("type") not in {"reasoning", "function_call", "function_call_output"}:
            start = index + 1
        elif row.get("type") == "function_call_output" and row.get("call_id") not in selected:
            start = index + 1
    return [row for index, row in enumerate(rows) if isinstance(row, dict) and (
        row.get("type") in {"function_call", "function_call_output"} and row.get("call_id") in selected
        or row.get("type") == "reasoning" and start <= index <= last_call)]


def snapshot_filter(build_snapshot, *, receipt_view=None):
    seen_calls = None

    def refresh(data):
        nonlocal seen_calls
        rows = data.model_data.input
        exchange = _latest_exchange(rows, seen_calls)
        seen_calls = {row.get("call_id") for row in rows if isinstance(row, dict)
                      and row.get("type") == "function_call"}
        snapshot = build_snapshot()
        if receipt_view:
            exchange = [{**row, "output": receipt_view(row.get("output", ""), snapshot)}
                        if row.get("type") == "function_call_output" else row for row in exchange]
        snapshot_message = {"role": "user", "content": json.dumps(snapshot, ensure_ascii=False, default=str, separators=(",", ":"))}
        return ModelInputData(input=[snapshot_message, *exchange], instructions=data.model_data.instructions)
    return refresh
