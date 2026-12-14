from __future__ import annotations

from collections import Counter
from datetime import timedelta
import json
import math
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from ..contracts.trips import Fact, PlanDraft, ResearchReport, TripRequirements, ValidationIssue, ValidationReport, Verdict, utcnow
from .coverage_policy import check_coverage
from .evidence_requirements import EvidenceRequirements, FactCodec, opening_intervals
from .expense_ledger import ExpenseLedger
from .research import place_role
from .transfer_time import timing_conflict


class PlanDiffService:
    @staticmethod
    def compare(before: dict | None, after: dict) -> dict:
        def items(plan, kind):
            return {item["id"]: item for d in (plan or {}).get("days", []) for item in d.get(kind, [])}
        def delta(left, right):
            return {"added": [right[k] for k in sorted(right.keys() - left.keys())],
                    "removed": [left[k] for k in sorted(left.keys() - right.keys())],
                    "changed": [{"before": left[k], "after": right[k]} for k in sorted(left.keys() & right.keys()) if left[k] != right[k]]}
        result = delta(items(before, "activities"), items(after, "activities"))
        result["routes"] = delta(items(before, "routes"), items(after, "routes"))
        old_req, new_req = (before or {}).get("requirements", {}), after.get("requirements", {})
        result["requirements"] = {k: {"before": old_req.get(k), "after": new_req.get(k)}
                                  for k in sorted(old_req.keys() | new_req.keys()) if old_req.get(k) != new_req.get(k)}
        def costs(plan):
            return {c["id"]: c for kind in ("activities", "routes") for item in items(plan, kind).values() for c in item.get("costs", [])}
        result["costs"] = delta(costs(before), costs(after))
        result["missing_facts"] = {"before": (before or {}).get("missing_facts", []), "after": after.get("missing_facts", [])}
        return result


class CostService:
    @staticmethod
    def summarize(plan: PlanDraft) -> dict:
        return ExpenseLedger.summarize(plan)


class ValidationEngine:
    def validate(self, plan: PlanDraft, requirements: TripRequirements,
                 reports: list[ResearchReport], trusted_facts: dict[str, Fact], base: PlanDraft | None = None,
                 planning_reference_at: datetime | None = None, user_id: str | None = None) -> ValidationReport:
        issues: list[ValidationIssue] = []
        entry_kinds = {choice.place_id: choice.entry_kind for report in reports
                       if report.candidate_selection for choice in report.candidate_selection.candidates}
        now = utcnow()

        def add(rule, verdict, message, ids=None, evidence=None):
            issues.append(ValidationIssue(rule=rule, verdict=verdict, message=message,
                                          activity_ids=ids or [], evidence_ids=evidence or []))

        def trusted(ids, field=None, entity=None):
            return [f for key in ids if (f := trusted_facts.get(key)) and f.fresh(now)
                    and (field is None or f.field == field) and (entity is None or f.entity_id == entity)]

        if plan.requirements != requirements:
            add("immutable_requirements", Verdict.FAIL, "方案修改了已确认需求")
        if requirements.missing():
            add("requirements", Verdict.UNKNOWN, "必要需求尚未补齐：" + ", ".join(requirements.missing()))
        expected = [requirements.start_date + timedelta(days=i) for i in range(requirements.days or 0)] if requirements.start_date else []
        if [d.date for d in plan.days] != expected or not plan.days:
            add("dates", Verdict.FAIL, "日期、天数或顺序与需求不一致")
        policy = check_coverage(plan, requirements, add)
        places = {p.id: p for report in reports for p in report.places}
        gap_start = len(issues)
        gap_resolution = EvidenceRequirements.check_report_gaps(plan, reports, trusted_facts, add)
        # check_report_gaps emits one issue for each critical unresolved gap.
        # Keep its structured identity for the final merge; never infer a
        # semantic field/entity by re-parsing a human-facing message.
        gap_scopes = {id(issue): (gap.field, gap.entity_id, gap.date, gap.route_edge, gap.category)
                      for issue, gap in zip(issues[gap_start:], (g for g in gap_resolution.unresolved if g.critical))}
        all_activities = [a for d in plan.days for a in d.activities]
        duplicate_ids = [k for k, count in Counter(a.id for a in all_activities).items() if count > 1]
        if duplicate_ids:
            add("activity_identity", Verdict.FAIL, "活动 ID 重复", duplicate_ids)
        total_walking = {}
        unknown_walking = set()

        def count_walking(day_date, leg, evidence):
            if leg.mode == "walking":
                total_walking[day_date] += leg.distance_meters / 1000
            elif leg.mode == "transit":
                try:
                    distances = [float(json.loads(f.value)["walking_distance_meters"]) for f in evidence]
                    if not distances or any(not math.isfinite(v) or v < 0 for v in distances):
                        raise ValueError("无效步行距离")
                    total_walking[day_date] += max(distances) / 1000
                except (ValueError, KeyError, TypeError):
                    unknown_walking.add(day_date)
        for day in plan.days:
            if not day.activities:
                add("schedule", Verdict.FAIL, f"{day.date} 缺少活动")
            total_walking[day.date] = 0.0
            for activity in day.activities:
                if not activity.start.tzinfo or not activity.end.tzinfo:
                    add("timezone", Verdict.FAIL, "活动时间必须包含时区", [activity.id])
                    continue
                start, end = activity.start.astimezone(ZoneInfo(requirements.timezone)), activity.end.astimezone(ZoneInfo(requirements.timezone))
                if start.date() != day.date or end.date() != day.date or end <= start:
                    add("schedule", Verdict.FAIL, "活动跨越当日范围或结束早于开始", [activity.id])
                if planning_reference_at is not None:
                    reference = planning_reference_at.astimezone(ZoneInfo(requirements.timezone))
                    if day.date == reference.date() and start < reference:
                        add("planning_time", Verdict.FAIL, "活动开始早于本次规划提交时间，请先确认新的开始时间或日期", [activity.id])
                place = places.get(activity.place_id)
                if not place or not trusted(place.evidence_ids, "poi", place.id):
                    add("poi", Verdict.UNKNOWN, "缺少可信地点证据", [activity.id])
                if place and activity.kind in ("activity", "meal", "hotel"):
                    if place_role(place) != activity.kind:
                        add("place_role", Verdict.FAIL, "活动类别与真实地点类别不一致", [activity.id])
                if place and activity.kind in ("activity", "meal"):
                    try:
                        applicable = opening_intervals(trusted(list(trusted_facts), "opening_hours", place.id), day.date)
                    except (ValueError, KeyError, TypeError):
                        applicable = []
                        add("opening_hours", Verdict.UNKNOWN, "营业时间证据无法解析", [activity.id])
                    intervals = {(a, b, closed) for a, b, _, closed in applicable}
                    if len(intervals) > 1:
                        add("opening_hours", Verdict.UNKNOWN, "同一日期的营业时段证据存在冲突", [activity.id], [f[2] for f in applicable])
                    elif applicable:
                        opening, closing, fid, closed = applicable[0]
                        if closed or not (opening <= start.time() and end.time() <= closing):
                            add("opening_hours", Verdict.FAIL, "活动不在已核实营业时段内", [activity.id], [fid])
                        applicable_ids = {item[2] for item in applicable}
                        cutoffs = {time.fromisoformat(raw["last_admission"])
                                   for key, fact in trusted_facts.items() if key in applicable_ids
                                   and (raw := FactCodec.decode(fact)).get("last_admission") is not None}
                        if len(cutoffs) > 1:
                            add("last_admission", Verdict.UNKNOWN, "最后入场时间证据存在冲突", [activity.id], sorted(applicable_ids))
                        elif cutoffs and start.time() > next(iter(cutoffs)):
                            add("last_admission", Verdict.FAIL, "活动开始晚于已核实的最后入场时间", [activity.id], sorted(applicable_ids))
                    elif entry_kinds.get(place.id) != "open_area":
                        from .gaps import _explicit_opening_hours_requirement
                        if activity.kind != "meal" or _explicit_opening_hours_requirement(requirements):
                            add("opening_hours", Verdict.UNKNOWN, "缺少活动当日的营业时间证据", [activity.id])
                if place and activity.kind == "activity":
                    rules = [f for f in trusted(list(trusted_facts), "reservation", place.id)
                             if FactCodec.supports_date(f, day.date)]
                    decoded = [FactCodec.decode(f) for f in rules]
                    if not decoded and entry_kinds.get(place.id) != "open_area":
                        add("reservation", Verdict.UNKNOWN, "缺少活动当日的入园预约规则证据", [activity.id])
                    elif decoded and len({rule["required"] for rule in decoded}) > 1:
                        add("reservation", Verdict.UNKNOWN, "预约规则证据存在冲突", [activity.id], [f.id for f in rules])
                    elif decoded and decoded[-1]["required"] and not decoded[-1]["channels"]:
                        add("reservation_channel", Verdict.UNKNOWN, "需预约的活动缺少已核实预约渠道", [activity.id], [f.id for f in rules])
                    if decoded and all(rule["required"] for rule in decoded):
                        confirmations = [f for f in trusted(list(trusted_facts), entity=place.id)
                                         if f.field in ("booking_confirmed", "user_booking") and FactCodec.supports_date(f, day.date)]
                        confirmed = any((raw := FactCodec.decode(f)).get("confirmed") is True
                                        and user_id is not None and raw.get("user_id") == user_id for f in confirmations)
                        if not confirmed:
                            add("reservation_action", Verdict.UNKNOWN,
                                "预约规则已知，但本人当日预约尚未确认；需完成预约，未约到时采用备选或调整安排",
                                [activity.id], [f.id for f in rules])
                for key in activity.evidence_ids:
                    if key not in trusted_facts:
                        add("evidence", Verdict.UNKNOWN, "引用不存在的证据", [activity.id], [key])
            for left, right in zip(day.activities, day.activities[1:]):
                routes = [r for r in day.routes if r.from_activity_id == left.id and r.to_activity_id == right.id]
                if len(routes) != 1:
                    add("route", Verdict.UNKNOWN, "相邻活动必须有唯一交通段", [left.id, right.id])
                    continue
                route = routes[0]
                route_facts = [f for f in trusted(route.evidence_ids, "route", f"{left.place_id}:{right.place_id}:{route.mode}")
                               if FactCodec.supports_date(f, day.date)]
                if not route_facts:
                    add("route", Verdict.UNKNOWN, "缺少有效路线证据", [left.id, right.id])
                else:
                    try:
                        raw = FactCodec.decode(route_facts[-1])
                        if route.duration_minutes < raw["duration_minutes"] or route.distance_meters < raw["distance_meters"]:
                            add("route", Verdict.FAIL, "交通耗时或距离低于工具结果", [left.id, right.id])
                    except (ValueError, KeyError, TypeError):
                        add("route", Verdict.UNKNOWN, "路线证据无法解析", [left.id, right.id])
                if issue := timing_conflict(left, right, route, requirements.timezone):
                    add("schedule", Verdict.FAIL, issue, [left.id, right.id])
                count_walking(day.date, route, route_facts)
        # Overnight transitions are global constraints, including during local revision.
        for previous, following in zip(plan.days, plan.days[1:]):
            if not previous.activities or not following.activities:
                continue
            left, right = previous.activities[-1], following.activities[0]
            legs = [r for r in previous.routes if r.from_activity_id == left.id and r.to_activity_id == right.id]
            if len(legs) != 1:
                add("cross_day_route", Verdict.UNKNOWN, "缺少跨日衔接交通段", [left.id, right.id])
                continue
            leg = legs[0]
            evidence = [f for f in trusted(leg.evidence_ids, "route", f"{left.place_id}:{right.place_id}:{leg.mode}")
                        if FactCodec.supports_date(f, previous.date)]
            if not evidence:
                add("cross_day_route", Verdict.UNKNOWN, "跨日路线缺少有效证据", [left.id, right.id])
            else:
                try:
                    raw = FactCodec.decode(evidence[-1])
                    if leg.duration_minutes < raw["duration_minutes"] or leg.distance_meters < raw["distance_meters"]:
                        add("cross_day_route", Verdict.FAIL, "跨日路线低估耗时或距离", [left.id, right.id])
                except (ValueError, KeyError, TypeError):
                    add("cross_day_route", Verdict.UNKNOWN, "跨日路线证据无效", [left.id, right.id])
            if issue := timing_conflict(left, right, leg, requirements.timezone):
                add("cross_day_schedule", Verdict.FAIL, issue, [left.id, right.id])
            # Cross-day transfer walking belongs to the departure day.
            count_walking(previous.date, leg, evidence)
        activity_ids = {a.id for a in all_activities}
        all_routes = [r for d in plan.days for r in d.routes]
        if any(r.from_activity_id not in activity_ids or r.to_activity_id not in activity_ids for r in all_routes):
            add("route_identity", Verdict.FAIL, "路线引用了不存在的活动")
        if len({r.id for r in all_routes}) != len(all_routes):
            add("route_identity", Verdict.FAIL, "路线 ID 重复")
        if activity_ids.intersection(r.id for r in all_routes):
            add("route_identity", Verdict.FAIL, "活动与路线 ID 不能重用同一费用引用标识")
        for constraint in requirements.hard_constraints:
            # Titles are editable prose. Resolve only against trusted POI identities.
            value = constraint.value.strip()
            identities = {p.id for p in places.values() if trusted(p.evidence_ids, "poi", p.id)
                          and value and value in (p.id, p.name)}
            ambiguous = {p.id for p in places.values() if trusted(p.evidence_ids, "poi", p.id)
                         and value and p.id not in identities and (value in p.name or p.name in value)}
            matched = [a for a in all_activities if a.place_id in identities]
            if constraint.kind in ("keep", "exclude") and not matched and any(a.place_id in ambiguous for a in all_activities):
                add(constraint.id, Verdict.UNKNOWN, f"地点名称只有模糊匹配，请明确完整名称或地点 ID：{constraint.value}")
            elif constraint.kind == "keep" and not matched:
                add(constraint.id, Verdict.FAIL, f"未保留：{constraint.value}")
            elif constraint.kind == "keep" and len(identities) > 1:
                add(constraint.id, Verdict.UNKNOWN, f"地点名称匹配多个实体，请明确地点 ID：{constraint.value}")
            elif constraint.kind == "exclude" and matched:
                add(constraint.id, Verdict.FAIL, f"包含排除地点：{constraint.value}", [a.id for a in matched])
            elif constraint.kind == "max_walking_km":
                try:
                    limit = float(constraint.value)
                    if not math.isfinite(limit) or limit < 0:
                        raise ValueError("无效步行上限")
                    if any(v > limit for v in total_walking.values()):
                        add(constraint.id, Verdict.FAIL, "步行距离超过上限")
                    if unknown_walking:
                        add(constraint.id, Verdict.UNKNOWN, "公交路线缺少接驳步行距离证据")
                    # Within-POI walking is also required, not just connecting roads.
                    if any(not trusted(a.evidence_ids, "walking_distance", a.place_id) for a in all_activities if a.kind == "activity"):
                        add(constraint.id, Verdict.UNKNOWN, "缺少景区内部步行距离证据")
                    else:
                        for day in plan.days:
                            distances = [float(trusted(a.evidence_ids, "walking_distance", a.place_id)[-1].value)
                                         for a in day.activities if a.kind == "activity"]
                            if any(not math.isfinite(v) or v < 0 for v in distances):
                                raise ValueError("无效景区步行距离")
                            internal = sum(distances)
                            if internal + total_walking[day.date] > limit:
                                add(constraint.id, Verdict.FAIL, "含景区内部的每日步行距离超过上限")
                except (ValueError, TypeError):
                    add(constraint.id, Verdict.UNKNOWN, "步行上限或证据格式无效")
            elif constraint.kind in ("dietary", "accessibility", "other"):
                targets = [a for a in all_activities if constraint.kind != "dietary" or a.kind == "meal"]
                if not targets or any(not any(f.value == constraint.value for f in trusted(a.evidence_ids, constraint.kind, a.place_id)) for a in targets):
                    add(constraint.id, Verdict.UNKNOWN, f"尚无充分证据验证：{constraint.value}")
        ExpenseLedger.validate(plan, requirements, policy, trusted_facts, add)
        if base:
            old = {d.date: d for d in base.days}
            if plan.base_plan_id is None:
                add("revision", Verdict.FAIL, "修订缺少基础版本引用")
            for day in plan.days:
                if day.date not in plan.changed_dates and old.get(day.date) != day:
                    add("revision", Verdict.FAIL, f"未声明修改的日期发生变化：{day.date}")
        # All independent rules have run. Merge only equivalent UNKNOWN
        # obligations, retaining failures and each unrelated constraint check.
        # Built-in issues carry the precise activity references; original prose
        # remains available in the separate canonical gap-resolution audit.
        activities = {a.id: (a, day.date) for day in plan.days for a in day.activities}
        from .gaps import required_route_edges
        edges = {(edge["left"].id, edge["right"].id): edge for edge in required_route_edges(plan)}
        merged, positions = [], {}
        for issue in issues:
            scope = gap_scopes.get(id(issue))
            if scope is None and issue.rule in {"opening_hours", "reservation", "reservation_channel"} and len(issue.activity_ids) == 1:
                target = activities.get(issue.activity_ids[0])
                if target:
                    activity, on = target
                    scope = (issue.rule, activity.place_id, on, None, None)
            elif scope is None and issue.rule in {"route", "cross_day_route"} and len(issue.activity_ids) == 2:
                edge = edges.get(tuple(issue.activity_ids))
                if edge:
                    scope = ("route", edge["entity_id"], edge["date"], edge["route_edge"], None)
            if issue.verdict != Verdict.UNKNOWN or scope is None:
                merged.append(issue)
                continue
            if scope not in positions:
                positions[scope] = len(merged)
                merged.append(issue)
                continue
            index = positions[scope]
            old = merged[index]
            preferred = issue if old.rule == "research_gap" and issue.rule != "research_gap" else old
            preferred.activity_ids = list(dict.fromkeys([*old.activity_ids, *issue.activity_ids]))
            preferred.evidence_ids = list(dict.fromkeys([*old.evidence_ids, *issue.evidence_ids]))
            merged[index] = preferred
        issues = merged
        if not issues:
            add("all", Verdict.PASS, "全部关键约束通过")
        verdict = Verdict.FAIL if any(i.verdict == Verdict.FAIL for i in issues) else Verdict.UNKNOWN if any(i.verdict == Verdict.UNKNOWN for i in issues) else Verdict.PASS
        return ValidationReport(verdict=verdict, issues=issues)
