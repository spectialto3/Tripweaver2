"""Expenses are counted once and cover explicit itinerary objects."""
from datetime import timedelta
from ..contracts.trips import Verdict, utcnow
from .evidence_requirements import FactCodec


class ExpenseLedger:
    @staticmethod
    def entries(plan):
        for day in plan.days:
            for activity in day.activities:
                for cost in activity.costs:
                    yield activity, cost, "activity"
            for route in day.routes:
                for cost in route.costs:
                    yield route, cost, "route"

    @classmethod
    def summarize(cls, plan):
        costs = [c for _, c, _ in cls.entries(plan)]
        return {"currency": "CNY", "lower": sum(c.lower * c.quantity * c.nights for c in costs),
                "upper": sum(c.upper * c.quantity * c.nights for c in costs), "items": len(costs)}

    @classmethod
    def validate(cls, plan, req, policy, facts, add):
        if not req.budget:
            return
        activities = {a.id: a for day in plan.days for a in day.activities}
        routes = {r.id: r for day in plan.days for r in day.routes}
        required = {a.id for a in activities.values() if a.kind in policy.budget_categories}
        if "transport" in policy.budget_categories:
            required.update(r.id for r in routes.values() if r.mode != "walking")
        covered = set()
        seen = set()
        total_upper = 0.0
        now = utcnow()
        for owner, cost, owner_kind in cls.entries(plan):
            if cost.id in seen:
                add("budget", Verdict.FAIL, "费用 ID 重复")
            seen.add(cost.id)
            if cost.category not in policy.budget_categories:
                continue
            scope = set(cost.covers) or ({owner.id} if owner_kind == "route" or cost.category == owner.kind else set())
            if not scope:
                add("budget", Verdict.UNKNOWN, "费用未明确绑定适用活动或交通段", [owner.id] if owner_kind == "activity" else [])
            valid_scope = {a.id for a in activities.values() if a.kind == cost.category}
            if cost.category == "transport":
                valid_scope |= set(routes)
            if scope - valid_scope:
                add("budget", Verdict.FAIL, "费用引用了不存在或类别不匹配的对象")
            if covered.intersection(scope):
                add("budget", Verdict.FAIL, "费用覆盖对象重复，可能重复计费")
            covered.update(scope)
            expected = {"person": req.travelers, "room": req.rooms, "group": 1}[cost.basis]
            if expected is None or cost.quantity != expected:
                add("budget", Verdict.UNKNOWN, "费用数量与人数/房间数不一致")
            if cost.category == "hotel":
                expected_nights = owner.stay_nights if owner_kind == "activity" else 1
                if cost.nights != expected_nights:
                    add("budget", Verdict.FAIL, "酒店费用夜数与住宿覆盖不一致")
            elif cost.nights != 1:
                add("budget", Verdict.FAIL, "非住宿费用不能使用住宿夜数")
            entities = {owner.place_id} if owner_kind == "activity" else {
                owner.id,
                f"{activities[owner.from_activity_id].place_id}:{activities[owner.to_activity_id].place_id}:{owner.mode}"
            } if owner.from_activity_id in activities and owner.to_activity_id in activities else {owner.id}
            sources = [f for key in cost.evidence_ids if (f := facts.get(key)) and f.fresh(now)
                       and f.field == "cost" and f.entity_id in entities]
            matched = False
            for source in sources:
                try:
                    raw = FactCodec.decode(source)
                    if raw["category"] != cost.category or raw["basis"] != cost.basis or raw["currency"] != req.budget.currency:
                        continue
                    if cost.upper < raw["upper"]:
                        continue
                    if len(scope) > 1 and set(raw["covers"]) != scope:
                        continue
                    owner_date = owner.start.date() if owner_kind == "activity" else next(d.date for d in plan.days if owner in d.routes)
                    if not FactCodec.applies(source, owner_date) or raw["date"] and raw["date"] != str(owner_date):
                        continue
                    if cost.category == "hotel" and not raw["date"]:
                        continue
                    if cost.category == "hotel" and cost.nights > 1:
                        # A first-night quote cannot certify every night of a stay.
                        quoted_end = raw["end_date"]
                        if raw["nights"] < cost.nights and (not quoted_end or quoted_end < str(owner_date + timedelta(days=cost.nights))):
                            continue
                    matched = True
                    break
                except (ValueError, TypeError, KeyError, StopIteration):
                    continue
            if not matched:
                add("budget", Verdict.UNKNOWN, "费用缺少适用日期、对象、口径相符的可信证据")
            total_upper += cost.upper * cost.quantity * cost.nights
        missing = required - covered
        if missing:
            add("budget", Verdict.UNKNOWN, "预算范围内有未计费对象：" + "、".join(sorted(missing)))
        limit = req.budget.amount * (req.travelers or 1) if req.budget.basis == "per_person" else req.budget.amount
        if total_upper > limit:
            add("budget", Verdict.FAIL, f"预计费用上界 {total_upper:.2f} 元超过预算 {limit:.2f} 元")
