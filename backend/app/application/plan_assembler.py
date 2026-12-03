"""Build a domain plan from a bounded model decision and durable intent."""
from copy import deepcopy
from datetime import timedelta
import re

from ..contracts.agent_io import PlanningDecision
from ..contracts.trips import Place, PlanDraft, uid
from ..domain.research import place_role
from .weather_context import normalize_weather_notes
from .planning_materials import current_report, visitable_ids
from .route_acquisition import find_route_proof


class PlanAssemblyError(ValueError):
    """A controlled correction that can be shown to Planning without raw data."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _check_transfer_representation(c, day, activities, preserved_ids):
    """City connections belong to routes, not a duplicate stop at an endpoint.

    An independent station or a user-requested transport stop remains valid.
    A boat ride used as an attraction should be an activity at its real POI.
    """
    for index, activity in enumerate(day.activities):
        if activity.kind != "transport" or activity.id in preserved_ids:
            continue
        neighbors = day.activities[max(0, index - 1):index] + day.activities[index + 1:index + 2]
        if any(neighbor.place_id == activity.place_id for neighbor in neighbors):
            raise PlanAssemblyError("DUPLICATE_TRANSFER_ACTIVITY",
                "城内转场不能同时作为停靠点和路线重复安排。删除复用相邻地点的 transport 活动，"
                "在两个真实停靠点之间用 routes 表示交通；乘船游览体验使用 activity。")
    for route in day.routes:
        if {route.from_activity_id, route.to_activity_id} <= preserved_ids:
            continue
        if route.mode == c.requirements.transportation:
            continue
        left, right = activities.get(route.from_activity_id), activities.get(route.to_activity_id)
        if left is None or right is None:
            continue  # Independent validation retains unknown activity references.
        entity = f"{left.place_id}:{right.place_id}:{route.mode}"
        if not find_route_proof(c, entity, day.date, route.evidence_ids):
            raise PlanAssemblyError("UNSUPPORTED_ROUTE_MODE",
                "与用户默认方式不同的路段必须引用已查询且匹配日期、方向和方式的路线证据。"
                "请用 compare_routes 比较后提交真实证据；未查询的路段留空，由程序按用户交通方式补查。")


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


def _requests_alternative(text):
    clauses = re.split(r"[，,。；;]", text)
    return any(re.search(r"(?:游览|景点|景区)(?:的)?备选|(?:备选|备用|替代)(?:的)?(?:景点|景区|游览点)|(?:fallback|alternative) (?:attraction|sight)", clause, re.I)
               and not re.search(r"无需|不需要|不用|不要|no fallback|no alternative", clause, re.I)
               for clause in clauses)


def _alternative_issue(activity, roles):
    if activity.alternative_place_id is None and not activity.alternative_reason:
        return None
    if activity.kind != "activity":
        return "只有游览活动可以填写游览备选"
    option = activity.alternative_place_id
    if option == activity.place_id or roles.get(option) != "activity":
        return "游览备选必须是当前候选池中另一个可游览地点"
    if not (activity.alternative_reason or "").strip():
        return "游览备选缺少切换条件"
    return None


def assemble_plan(c, decision, task, intent, *, adjustments=None):
    decision = PlanningDecision.model_validate(decision)
    reports = [c.repository.artifact(key, c.trip_id, "research") for key in task.report_ids]
    current = current_report(c, task.report_ids)
    known = visitable_ids(current["payload"]) if current else set()
    roles = c.candidate_pool()["roles"]
    alternative_roles = {p["id"]: roles.get(p["id"]) or place_role(Place.model_validate(p))
                         for p in (current["payload"]["places"] if current else []) if p["id"] in known}
    # Only explicit fallback requests make an invalid optional activity choice blocking.
    requires_alternative = any(_requests_alternative(text) for text in (
        task.goal, *c.requirements.preferences, *(rule.value for rule in c.requirements.hard_constraints)))
    allowed_dates = set(intent["changed_dates"])
    base_id = task.base_plan_id or intent.get("base_draft_id")
    base = PlanDraft.model_validate(c.repository.artifact(base_id, c.trip_id, "plan")["payload"]) if base_id else None
    base_ids = {a.id for d in base.days for a in d.activities} if base else set()
    base_routes = {(r.from_activity_id, r.to_activity_id): r.id for d in base.days for r in d.routes} if base else {}
    days = deepcopy(decision.days)
    activities = {a.id: a for day in days for a in day.activities}
    focused = set(intent.get("target_activity_ids", []))
    preserved_ids = base_ids - focused if focused else set()
    for day in days:
        if str(day.date) in allowed_dates:
            _check_transfer_representation(c, day, activities, preserved_ids)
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
                raise PlanAssemblyError("UNKNOWN_PRIMARY_PLACE", f"{day.date}「{activity.title}」引用了未获允许的地点，请从当前候选中选择。")
            issue = _alternative_issue(activity, alternative_roles)
            if issue and not unchanged:
                if requires_alternative and activity.kind == "activity":
                    raise PlanAssemblyError("INVALID_REQUIRED_ALTERNATIVE", f"{day.date}「{activity.title}」：{issue}。")
                if adjustments is not None:
                    adjustments.append({"date": str(day.date), "place_id": activity.place_id, "reason": issue})
                activity.alternative_place_id = activity.alternative_reason = None
            if activity.id in seen:
                raise PlanAssemblyError("DUPLICATE_ACTIVITY_ID", "规划活动引用重复")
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
                raise PlanAssemblyError("MISSING_DATE", "规划未覆盖当前需求的全部日期")
            if focused and original is not None and day_date in allowed_dates:
                by_id = {a.id: a for a in replacement.activities}
                required = {a.id for a in original.activities} & focused
                if not required <= by_id.keys():
                    raise PlanAssemblyError("MISSING_REVISION_TARGET", "局部修订必须保留目标活动ID并提交目标安排")
                if intent.get("target_start_time") and any(by_id[key].start.strftime("%H:%M") != intent["target_start_time"] for key in required):
                    raise PlanAssemblyError("WRONG_REVISION_TIME", "目标活动的开始时间未满足本次明确修改要求")
                replacement.activities = [by_id.get(a.id, a) if a.id in focused else a for a in original.activities]
            merged.append(replacement)
        days = merged
    if requires_alternative and not any(a.alternative_place_id for d in days for a in d.activities if a.kind == "activity"):
        raise PlanAssemblyError("MISSING_REQUIRED_ALTERNATIVE", "用户要求游览备选，请从当前游览候选中提供合适备选及切换条件。")
    from ..domain.gaps import canonical_gaps
    note = normalize_weather_notes(decision.missing_facts, c.requirements, c.evidence())
    gaps = canonical_gaps(missing_facts=note, gaps=decision.gaps, places=[Place.model_validate(p) for report in reports for p in report["payload"]["places"]], dates=[d.date for d in days], requirements=c.requirements)
    return PlanDraft(gaps=gaps, title=decision.title, requirements=c.requirements, report_ids=task.report_ids, days=days,
                     missing_facts=note,
                     changed_dates=sorted(allowed_dates), base_plan_id=task.base_plan_id)
