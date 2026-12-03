"""Candidate discovery needs identities and choices, rather than fact verification."""
from ..domain.research import progress_view

IDENTITY_COLUMNS = ("id", "name", "category", "longitude", "latitude", "address")


def index_places(index):
    """Read the column-based discovery index or an older list of identities."""
    if isinstance(index, list):
        return index
    if not index:
        return []
    return [dict(zip(index["columns"], row, strict=True)) for row in index["rows"]]


def _identity(place, roles):
    return {"id": place.id, "name": place.name, "category": roles[place.id],
            "address": place.address[:100], "longitude": place.longitude, "latitude": place.latitude}


def build_discovery_context(context, *, max_unselected=None):
    """Keep every chosen identity and, by default, the complete available index.

    A caller may request a display window for an unusually large pool. That is
    not a candidate quota: the canonical pool remains available through paging.
    No operating facts, source text or verification state belong in this view.
    """
    pool = context.candidate_pool()
    selection = pool.get("selection") or {}
    choices = {choice["place_id"]: choice for choice in selection.get("candidates", [])}
    selected, unselected = [], []
    for place in pool["available_places"]:
        identity = _identity(place, pool["roles"])
        if place.id in choices:
            choice = choices[place.id]
            selected.append({**identity, "reason": choice["reason"], "usage": choice.get("usage", "visitable_stop"),
                             "entry_kind": choice.get("entry_kind", "unknown")})
        else:
            unselected.append(identity)
    visible = unselected if max_unselected is None else unselected[:max(0, max_unselected)]
    state = {**progress_view(pool), "selected_ids": list(choices), "selected_places": selected,
             "selection": {"coverage": selection.get("coverage", []), "rationale": selection.get("rationale", "")} if selection else None,
             "available_index": {"columns": list(IDENTITY_COLUMNS),
                                 "rows": [[place[column] for column in IDENTITY_COLUMNS] for place in visible]},
             "available_total": len(pool["available_places"]),
             "available_index_total": len(unselected), "view_truncated": len(visible) < len(unselected),
             "related_groups": pool["related_groups"]}
    if state["view_truncated"]:
        state["more_candidates_tool"] = "list_research_candidates"
        state["paging_note"] = "当前索引只是展示窗口；分页从 offset=0 读取完整候选池，不能把窗口当成候选数量限制。"
    history = []
    for row in context.projection.observations():
        payload = row["payload"]
        if payload.get("operation") == "search_poi":
            history.append({key: payload[key] for key in ("query", "purpose", "status", "provider_code")
                            if payload.get(key) is not None})
    state["search_history"] = history
    return state
