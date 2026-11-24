"""Discovery snapshots retain choices while removing duplicate tool context."""
from copy import deepcopy
import json
from types import SimpleNamespace

from agents.run import ModelInputData

from app.agents.v2.context_views import discovery_receipt, snapshot_filter
from app.application.discovery_context import build_discovery_context, index_places
from app.application.model_budget import token_estimate
from app.application.research_context import build_research_context
from app.contracts.trips import CandidateChoice, CandidateCoverage, Place, ResearchSelection


def add_candidates(context, count=25):
    places = [Place(id=f"extra-{index}", name=f"独立游览点{index}", address="杭州市西湖区" * 25,
                    category="activity", longitude=120.1 + index / 1000, latitude=30.2,
                    evidence_ids=[f"poi-extra-{index}"]) for index in range(count)]
    context.repository.observe(context.task_run_id, context.lease, "extra-places", {
        "operation": "search_poi", "query": "游览点", "purpose": "activity", "status": "OK",
        "places": [place.model_dump(mode="json") for place in places], "facts": []})
    return places


def save_choices(context):
    selection = ResearchSelection(
        candidates=[CandidateChoice(place_id="p0", reason="完整理由" * 80, usage="region_anchor"),
                    CandidateChoice(place_id="p1", reason="附近午餐"),
                    CandidateChoice(place_id="p2", reason="已有住宿候选"),
                    CandidateChoice(place_id="extra-0", reason="边界明确的游览点")],
        coverage=[CandidateCoverage(category=role, status="SUFFICIENT", reason="已有适用候选")
                  for role in ("activity", "meal", "hotel")],
        rationale="保留区域背景、可独立游览点及附近餐饮住宿")
    context.record_selection(selection)
    return selection


def test_discovery_view_keeps_all_choices_and_available_identities_without_verification(execution, monkeypatch):
    context, _ = execution
    add_candidates(context)
    selection = save_choices(context)
    pool = context.candidate_pool()
    related = [{"kind": "scenic_family", "place_ids": ["p0", "extra-0"]}]
    monkeypatch.setattr(context, "candidate_pool", lambda: {**pool, "related_groups": related})
    state = build_discovery_context(context)
    identities = [*state["selected_places"], *index_places(state["available_index"])]
    assert {place["id"] for place in identities} == {place.id for place in pool["available_places"]}
    assert all("longitude" in place and "latitude" in place for place in identities)
    assert state["selected_ids"] == [choice.place_id for choice in selection.candidates]
    assert state["selected_places"][0]["reason"] == selection.candidates[0].reason
    assert state["selected_places"][0]["usage"] == "region_anchor"
    assert state["selection"]["coverage"] == selection.model_dump(mode="json")["coverage"]
    assert state["related_groups"] == related and state["view_truncated"] is False
    assert state["search_history"] == [{"query": "游览点", "purpose": "activity", "status": "OK"}]
    assert not ({"selected_evidence", "fact_counts", "source_pipeline", "official_domain_hints", "budgets", "rationale"} & set(state))
    assert "opening_hours" not in json.dumps(state)
    assert all(len(place["address"]) <= 100 for place in identities)


def test_optional_window_preserves_selected_identities_and_exposes_paging(execution):
    context, _ = execution
    add_candidates(context)
    save_choices(context)
    state = build_discovery_context(context, max_unselected=5)
    assert len(state["selected_places"]) == 4
    assert len(index_places(state["available_index"])) == 5
    assert state["available_total"] == 28 and state["available_index_total"] == 24
    assert state["view_truncated"] and state["more_candidates_tool"] == "list_research_candidates"
    assert "offset=0" in state["paging_note"]


def test_receipt_references_known_places_and_retains_new_identity_coordinates_and_errors():
    known = {"id": "known", "name": "已知地点", "longitude": 120.1, "latitude": 30.2}
    new = {"id": "new", "name": "新地点", "longitude": 120.2, "latitude": 30.3}
    snapshot = {"research_state": {"available_index": [known]}}
    payload = {"status": "OK", "places": [known, new], "batch_index": [known, new],
               "results": [{"query": "附近午餐", "status": "ERROR", "provider_code": "10003", "retryable": True}],
               "total": 18, "offset": 10, "next_offset": None, "view_truncated": True}
    original = deepcopy(payload)
    result = json.loads(discovery_receipt(json.dumps(payload), snapshot))
    assert result["place_ids"] == ["known"] and result["places"] == [new]
    assert result["results"] == payload["results"]
    assert result["offset"] == 10 and result["next_offset"] is None and result["view_truncated"]
    assert payload == original
    # Direct callers without a snapshot still receive every identity.
    assert json.loads(discovery_receipt(payload))["places"] == [known, new]
    malformed = json.dumps({"status": "UNKNOWN", "provider_code": "INVALID_TOOL_ARGUMENTS", "required_fields": ["requests"]})
    assert discovery_receipt(malformed, snapshot) == malformed


def test_identity_index_can_be_read_as_columns_or_legacy_dicts():
    place = {"id": "real", "name": "真实地点", "longitude": 120.1, "latitude": 30.2}
    columns = list(place)
    assert index_places({"columns": columns, "rows": [list(place.values())]}) == [place]
    assert index_places([place]) == [place]
    assert index_places(None) == []


def test_only_exact_successful_selection_receipts_are_deduplicated(execution):
    context, _ = execution
    add_candidates(context, 1)
    selection = save_choices(context).model_dump(mode="json")
    snapshot = {"research_state": build_discovery_context(context)}
    payload = {"status": "OK", "selection": selection}
    result = json.loads(discovery_receipt(payload, snapshot))
    assert result["selection_saved"] is True and "selection" not in result
    changed = deepcopy(payload)
    changed["selection"]["candidates"][0]["reason"] = "新选择理由"
    assert "selection" in json.loads(discovery_receipt(changed, snapshot))
    failed = {**payload, "status": "UNKNOWN", "error": "选择与覆盖不一致"}
    assert json.loads(discovery_receipt(failed, snapshot))["selection"] == selection


def test_snapshot_and_latest_exchange_share_identity_without_breaking_call_pairs(execution):
    context, _ = execution
    places = add_candidates(context)
    payload = {"status": "OK", "places": [place.model_dump(mode="json") for place in places]}
    call = {"type": "function_call", "call_id": "search-1", "name": "search_pois", "arguments": "{}"}
    output = {"type": "function_call_output", "call_id": "search-1", "output": json.dumps(payload)}
    snapshot = {"research_state": build_discovery_context(context)}
    filtered = snapshot_filter(lambda: snapshot, receipt_view=discovery_receipt)(
        SimpleNamespace(model_data=ModelInputData(input=[call, output], instructions="自主探索候选")))
    assert filtered.input[1] == call
    receipt = json.loads(filtered.input[2]["output"])
    assert receipt["places"] == [] and set(receipt["place_ids"]) == {place.id for place in places}
    assert {row["call_id"] for row in filtered.input[1:]} == {"search-1"}
    # Compare the full input, not just the smaller snapshot or receipt in isolation.
    old_state = build_research_context(context, include_sources=False)
    old_state.pop("official_domain_hints", None)
    old_state.pop("budgets", None)
    old_input = [{"role": "user", "content": json.dumps({"research_state": old_state})}, call, output]
    assert token_estimate(filtered.input) < token_estimate(old_input)
