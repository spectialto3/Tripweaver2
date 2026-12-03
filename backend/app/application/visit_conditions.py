"""Shared entry-condition view for Research, Planning, Manager and the UI.

Classification only prioritizes work. It never proves no reservation or a user's
booking; those statements require fresh, applicable evidence of their own.
"""
from ..contracts.trips import Fact, utcnow
from ..domain.evidence_requirements import FactCodec, opening_intervals


def conditions_for(places, choices, facts, on, user_id):
    values = list(facts.values()) if isinstance(facts, dict) else list(facts)
    result = []
    for place in places:
        pid = place["id"]
        choice = choices.get(pid, {})
        if choice.get("usage") == "region_anchor":
            continue
        kind = choice.get("entry_kind", "unknown")
        applicable = {}
        for value in values:
            fact = Fact.model_validate(value)
            if fact.entity_id != pid or not fact.fresh(utcnow()) or not FactCodec.supports_date(fact, on):
                continue
            try:
                decoded = FactCodec.decode(fact)
            except (ValueError, TypeError, KeyError):
                continue
            applicable.setdefault(fact.field, []).append((fact, decoded))
        items, targets = [], []

        def item(field, status, message, proof=()):
            items.append({"field": field, "status": status, "message": message,
                          "evidence_ids": [f.id for f, _ in proof],
                          "source_urls": list(dict.fromkeys(f.source_url for f, _ in proof if f.source_url))})

        hours = applicable.get("opening_hours", [])
        intervals = opening_intervals([f for f, _ in hours], on)
        if intervals:
            if len({(a, b, closed) for a, b, _, closed in intervals}) > 1:
                item("opening_hours", "UNKNOWN", "开放时间来源冲突，需核实", hours)
                targets.append("opening_hours")
            else:
                start, end, _, closed = intervals[0]
                item("opening_hours", "KNOWN", "当日不开放" if closed else f"开放时间 {start:%H:%M}—{end:%H:%M}", hours)
        elif kind != "open_area":
            item("opening_hours", "UNKNOWN", "开放与闭馆安排尚未查清")
            targets.append("opening_hours")

        prices = [pair for pair in applicable.get("cost", []) if pair[1].get("category") == "activity"]
        if prices:
            if len({(v["lower"], v["upper"], v["basis"]) for _, v in prices}) > 1:
                item("cost", "UNKNOWN", "票价依据不一致，需核实适用票种", prices)
                targets.append("cost")
            else:
                raw = prices[-1][1]
                price = str(raw["lower"]) if raw["lower"] == raw["upper"] else f"{raw['lower']}—{raw['upper']}"
                item("cost", "KNOWN", "普通入场免费" if raw["upper"] == 0 else
                     f"入场费用 {price} 元/{ {'person':'人','group':'组','room':'间'}.get(raw['basis'], raw['basis']) }；需购票", prices)
        elif kind == "controlled_entry":
            item("cost", "UNKNOWN", "门票或免费入场条件尚未查清")
            targets.append("cost")

        rules = applicable.get("reservation", [])
        if rules and len({raw["required"] for _, raw in rules}) > 1:
            item("reservation", "UNKNOWN", "预约规则来源冲突，需核实", rules)
            targets.append("reservation")
        elif rules:
            raw = rules[-1][1]
            if not raw["required"]:
                item("reservation", "KNOWN", "普通参观无需预约", rules)
            else:
                channel = "、".join(raw.get("channels") or [])
                detail = "需预约" + (f"；渠道：{channel}" if channel else "；预约渠道尚未查清")
                if raw.get("booking_window"):
                    detail += f"；预约窗口：{raw['booking_window']}"
                item("reservation", "KNOWN", detail, rules)
                confirmed = [pair for field in ("booking_confirmed", "user_booking") for pair in applicable.get(field, [])
                             if pair[1].get("confirmed") is True and pair[1].get("user_id") == user_id]
                item("booking_confirmed", "KNOWN" if confirmed else "ACTION_REQUIRED",
                     "已记录本人当日预约确认" if confirmed else "需你完成预约；公开规则不代表已有名额或已预约成功", confirmed)
                if not channel:
                    targets.append("reservation")
        elif kind != "open_area":
            item("reservation", "UNKNOWN", "是否需要预约尚未查清")
            targets.append("reservation")
        result.append({"place_id": pid, "name": place["name"], "date": str(on), "entry_kind": kind,
                       "items": items, "verification_fields": list(dict.fromkeys(targets))})
    return result


def context_conditions(context, report, *, plan=None):
    from datetime import timedelta
    from ..domain.research import place_role
    from ..contracts.trips import Place
    choices = {row["place_id"]: row for row in (report.get("candidate_selection") or {}).get("candidates", [])}
    places = [p for p in report["places"] if place_role(Place.model_validate(p)) == "activity"]
    dates = [context.requirements.start_date + timedelta(days=i) for i in range(context.requirements.days)]
    if plan:
        scheduled = {(a.place_id, str(day.date)) for day in plan.days for a in day.activities if a.kind == "activity"}
    else:
        scheduled = None
    return [row for on in dates for row in conditions_for(places, choices, context.evidence(), on, context.user_id)
            if scheduled is None or (row["place_id"], row["date"]) in scheduled]


def verification_pending(context, conditions):
    attempts = context.repository.workflow_state(context.task_run_id).get("visit_condition_attempts", [])
    attempted = {(row["place_id"], row["field"]) for row in attempts}
    return [dict(place_id=pid, field=field) for pid, field in dict.fromkeys(
        (row["place_id"], field) for row in conditions for field in row["verification_fields"]
        if (row["place_id"], field) not in attempted)]


def annotate_saved_plan(repo, trip_id, payload):
    """Read projection only: never alter or silently republish an old draft."""
    from types import SimpleNamespace
    from ..contracts.trips import PlanDraft
    plan = PlanDraft.model_validate(payload)
    reports = [repo.artifact(key, trip_id, "research")["payload"] for key in plan.report_ids]
    if not reports:
        return {**payload, "visit_conditions": []}
    # A draft retains its own candidate provenance, even after later research.
    places = {p["id"]: p for report in reports for p in report["places"]}
    choices = {c["place_id"]: c for report in reports for c in (report.get("candidate_selection") or {}).get("candidates", [])}
    report = {"places": list(places.values()), "candidate_selection": {"candidates": list(choices.values())}}
    facts = {f["id"]: Fact.model_validate(f) for observation in repo.observations(trip_id)
             for f in observation["payload"].get("facts", [])}
    from sqlalchemy import select
    from ..persistence.models import Trip
    with repo.transaction() as session:
        user_id = session.scalar(select(Trip.user_id).where(Trip.id == trip_id))
    context = SimpleNamespace(requirements=plan.requirements, user_id=user_id, evidence=lambda: facts)
    days = [{**day, "activities": [{**activity,
        "alternative_name": (places.get(activity.get("alternative_place_id")) or {}).get("name")}
        for activity in day["activities"]]} for day in payload["days"]]
    return {**payload, "days": days, "visit_conditions": context_conditions(context, report, plan=plan)}
