"""Build a domain plan from a bounded model decision and durable intent."""
from copy import deepcopy
from datetime import timedelta
import re

from ..contracts.agent_io import PlanningDecision
from ..contracts.trips import PlanDraft, uid
from .weather_context import normalize_weather_notes
from .planning_materials import current_report, visitable_ids


def requested_days(message):
    digits = {c: i for i, c in enumerate("一二三四五六七八九", 1)}
    result = []
    for raw in re.findall(r"第\s*([一二三四五六七八九十\d]+)\s*天", message):
        if raw.isdigit():
            result.append(int(raw))
        elif "十" in raw:
            left, right = raw.split("十", 1)
            result.append(digits.get(left, 1) * 10 + digits.get(right, 0))
        else:
            result.append(digits.get(raw, 0))
    return result


def revision_intent(requirements, message, base=None):
    dates = [str(requirements.start_date + timedelta(days=i)) for i in range(requirements.days or 0)]
    targets = []
    for number in requested_days(message):
        if 1 <= number <= len(dates):
            targets.append(dates[number - 1])
    targets.extend(d for d in dates if d in message)
    changed = sorted(set(targets)) or dates
    focused = []
    if base and re.search(r"只|仅", message) and re.search(r"午餐|晚餐|早餐", message):
        word = next(w for w in ("午餐", "晚餐", "早餐") if w in message)
        bounds = {"早餐": (0, 11), "午餐": (11, 16), "晚餐": (16, 24)}[word]
        focused = [a.id for d in base.days if str(d.date) in changed for a in d.activities
                   if a.kind == "meal" and bounds[0] <= a.start.hour < bounds[1]]
    requested_time = re.search(r"(?:[01]?\d|2[0-3]):[0-5]\d", message)
    return {"goal": message, "changed_dates": changed, "target_activity_ids": focused,
            "target_start_time": requested_time.group(0).zfill(5) if focused and requested_time else None,
            "base_plan_id": None, "requirements": requirements.model_dump(mode="json")}


def assemble_plan(c, decision, task, intent):
    decision = PlanningDecision.model_validate(decision)
    reports = [c.repository.artifact(key, c.trip_id, "research") for key in task.report_ids]
    current = current_report(c, task.report_ids)
    known = visitable_ids(current["payload"]) if current else set()
    allowed_dates = set(intent["changed_dates"])
    base_id = task.base_plan_id or intent.get("base_draft_id")
    base = PlanDraft.model_validate(c.repository.artifact(base_id, c.trip_id, "plan")["payload"]) if base_id else None
    base_ids = {a.id for d in base.days for a in d.activities} if base else set()
    base_routes = {(r.from_activity_id, r.to_activity_id): r.id for d in base.days for r in d.routes} if base else {}
    days = deepcopy(decision.days)
    ids, seen = {}, set()
    for day in days:
        if str(day.date) not in allowed_dates:
            continue
        for activity in day.activities:
            original = next((a for d in base.days for a in d.activities if a.id == activity.id), None) if base else None
            focused = set(intent.get("target_activity_ids", []))
            unchanged = (bool(focused) and activity.id not in focused
                         and original is not None and activity.place_id == original.place_id)
            if activity.place_id not in known and not unchanged:
                raise ValueError("规划引用了未获允许的地点")
            if activity.id in seen:
                raise ValueError("规划活动引用重复")
            seen.add(activity.id)
            ids[activity.id] = activity.id if activity.id in base_ids else uid()
            activity.id = ids[activity.id]
    route_ids = {}
    for day in days:
        for leg in day.routes:
            original_id = leg.id
            leg.from_activity_id = ids.get(leg.from_activity_id, leg.from_activity_id)
            leg.to_activity_id = ids.get(leg.to_activity_id, leg.to_activity_id)
            leg.id = base_routes.get((leg.from_activity_id, leg.to_activity_id), uid())
            route_ids[original_id] = leg.id
    references = ids | route_ids
    for day in days:
        for owner in [*day.activities, *day.routes]:
            for cost in owner.costs:
                cost.covers = [references.get(ref, ref) for ref in cost.covers]
    if base:
        proposed = {str(d.date): d for d in days}
        merged = []
        focused = set(intent.get("target_activity_ids", []))
        originals = {str(d.date): d for d in base.days}
        expected = [str(c.requirements.start_date + timedelta(days=i)) for i in range(c.requirements.days)]
        for day_date in expected:
            original = originals.get(day_date)
            replacement = proposed.get(day_date) if day_date in allowed_dates or original is None else original
            if replacement is None:
                raise ValueError("规划未覆盖当前需求的全部日期")
            if focused and original is not None and day_date in allowed_dates:
                by_id = {a.id: a for a in replacement.activities}
                required = {a.id for a in original.activities} & focused
                if not required <= by_id.keys():
                    raise ValueError("局部修订必须保留目标活动ID并提交目标安排")
                if intent.get("target_start_time") and any(by_id[key].start.strftime("%H:%M") != intent["target_start_time"] for key in required):
                    raise ValueError("目标活动的开始时间未满足本次明确修改要求")
                replacement.activities = [by_id.get(a.id, a) if a.id in focused else a for a in original.activities]
            merged.append(replacement)
        days = merged
    from ..domain.gaps import canonical_gaps
    from ..contracts.trips import Place
    note = normalize_weather_notes(decision.missing_facts, c.requirements, c.evidence())
    gaps = canonical_gaps(missing_facts=note, gaps=decision.gaps, places=[Place.model_validate(p) for report in reports for p in report["payload"]["places"]], dates=[d.date for d in days], requirements=c.requirements)
    return PlanDraft(gaps=gaps, title=decision.title, requirements=c.requirements, report_ids=task.report_ids, days=days,
                     missing_facts=note,
                     changed_dates=sorted(allowed_dates), base_plan_id=task.base_plan_id)
