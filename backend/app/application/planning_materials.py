"""One current candidate revision, with historical reports retained for provenance."""


def current_report_ids(context, fallback=()):
    state = context.repository.workflow_state(context.task_run_id)
    current = state.get("current_research_report_id")
    ids = state.get("report_ids") or list(fallback)
    return [current] if current else list(ids[-1:])


def current_report(context, fallback=()):
    ids = current_report_ids(context, fallback)
    return context.repository.artifact(ids[0], context.trip_id, "research") if ids else None


def visitable_ids(payload):
    """Old reports remain readable; new explicit regional anchors are not stops."""
    choices = (payload.get("candidate_selection") or {}).get("candidates", [])
    anchors = {choice["place_id"] for choice in choices if choice.get("usage") == "region_anchor"}
    return {place["id"] for place in payload.get("places", [])} - anchors


def route_context(context, place_ids):
    """Keep current route proofs once, excluding retired candidate combinations."""
    from ..contracts.trips import utcnow
    from ..domain.evidence_requirements import FactCodec
    from ..domain.transfer_time import transfer_minutes
    latest = {}
    for fact in context.evidence().values():
        parts = fact.entity_id.split(":")
        if (fact.field != "route" or len(parts) != 3 or not fact.fresh(utcnow())
                or not {parts[0], parts[1]} <= place_ids):
            continue
        # Date-scoped alternatives must stay separate. Identical route/date
        # evidence uses the latest observation, while raw history stays saved.
        key = (fact.entity_id, tuple(fact.applies_on))
        previous = latest.get(key)
        if previous is None or fact.observed_at > previous.observed_at:
            latest[key] = fact
    options = []
    for fact in latest.values():
        row = {"entity_id": fact.entity_id, "value": fact.value, "evidence_id": fact.id,
               "applies_on": fact.model_dump(mode="json")["applies_on"]}
        try:
            row["min_gap_minutes"] = transfer_minutes(FactCodec.decode(fact)["duration_minutes"])
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
        options.append(row)
    return options
