"""Explainable quality signals; never override independent hard validation."""
from collections import Counter
import json
from .gaps import required_route_edges
from .evidence_requirements import FactCodec
from ..contracts.trips import utcnow
from .geography import distance_meters

def assess_quality(plan, reports=(), facts=None):
    places = {p.id: p for r in reports for p in r.places}
    activities = {activity.id: activity for day in plan.days for activity in day.activities}
    facts = facts or {}
    issues, daily = [], []
    edges = required_route_edges(plan)
    now = utcnow()

    def warn(rule, message, ids=()):
        issues.append({"rule": rule, "message": message, "severity": "warning", "activity_ids": list(ids)})

    for day in plan.days:
        active_minutes = sum(max(0, (a.end - a.start).total_seconds() / 60) for a in day.activities
                             if a.kind != "hotel" and a.start.tzinfo and a.end.tzinfo)
        required_edges = [edge for edge in edges if edge["date"] == day.date]
        verified_routes = []
        for edge in required_edges:
            if len(edge["routes"]) != 1:
                continue
            route = edge["routes"][0]
            for key in route.evidence_ids:
                fact = facts.get(key)
                try:
                    if (fact and fact.field == "route" and fact.entity_id == edge["entity_id"] and fact.fresh(now)
                            and FactCodec.supports_date(fact, day.date)):
                        FactCodec.decode(fact)
                        verified_routes.append(route)
                        break
                except (ValueError, KeyError, TypeError):
                    continue
        complete = len(verified_routes) == len(required_edges)
        route_duration_minutes = sum(r.duration_minutes for r in verified_routes)
        travel_minutes = sum(r.duration_minutes + r.buffer_minutes for r in verified_routes)
        # Judge transfer overhead by actual route duration so mandatory 15-min
        # safety buffers on short hops do not trigger misleading rewrite warnings.
        ratio = route_duration_minutes / max(1, active_minutes + route_duration_minutes) if complete else None
        if not complete:
            issues.append({"rule": "route_coverage", "message": f"{day.date} 路线证据覆盖 {len(verified_routes)}/{len(required_edges)}，交通耗时、距离与占比暂不能完整评估。",
                           "severity": "info", "activity_ids": []})
        visits = [a for a in day.activities if a.kind == "activity"]
        duplicate = [pid for pid, count in Counter(a.place_id for a in visits).items() if count > 1]
        if duplicate:
            warn("repeated_place", "同一天重复安排相同游览地点，请确认是否必要", [a.id for a in visits if a.place_id in duplicate])
        if ratio is not None and ratio > .4:
            warn("travel_ratio", f"{day.date} 实际路途耗时占比约 {ratio:.0%}，建议合并活动区域")
        limit = {"relaxed": 360, "balanced": 480, "intensive": 660}[plan.requirements.pace]
        if active_minutes + travel_minutes > limit:
            warn("pace_load", f"{day.date} 安排负荷超过所选节奏的参考范围")
        ids = [a.place_id for a in visits]
        if len(ids) >= 3 and any(ids[i] == ids[i + 2] for i in range(len(ids) - 2)):
            warn("backtracking", "存在返回先前地点的安排，可检查是否需要折返")
        stops = [a for a in day.activities if a.kind in {"activity", "meal"} and a.place_id in places]
        for left, middle, right in zip(stops, stops[1:], stops[2:]):
            a, b, end = (places[stop.place_id] for stop in (left, middle, right))
            if (distance_meters(a, end) < 1000 and min(distance_meters(a, b), distance_meters(b, end)) > 3000):
                warn("geographic_detour", f"{middle.title} 远离前后相邻区域，可比较附近替代点；此为位置提示，非交通耗时。",
                     [left.id, middle.id, right.id])
        for route in verified_routes:
            if route.duration_minutes > 60:
                origin = activities[route.from_activity_id].title
                destination = activities[route.to_activity_id].title
                warn("long_transfer", f"{origin} → {destination}，转场约 {round(route.duration_minutes)} 分钟",
                     [route.from_activity_id, route.to_activity_id])
        daily.append({"date": str(day.date), "activity_minutes": round(active_minutes),
                      "route_duration_minutes": round(route_duration_minutes) if complete else None,
                      "travel_minutes": round(travel_minutes) if complete else None,
                      "known_travel_minutes": round(travel_minutes),
                      "travel_ratio": round(ratio, 3) if ratio is not None else None, "activity_count": len(visits),
                      "distance_meters": round(sum(r.distance_meters for r in verified_routes)) if complete else None,
                      "required_routes": len(required_edges), "verified_routes": len(verified_routes),
                      "route_coverage": round(len(verified_routes) / len(required_edges), 3) if required_edges else 1})

    parent_groups = {}
    for fact in facts.values():
        if fact.field != "poi":
            continue
        try:
            raw = fact.payload if fact.payload is not None else json.loads(fact.value)
            parent = raw.get("parent")
            if isinstance(parent, str) and parent:
                parent_groups[fact.entity_id] = parent
        except (ValueError, TypeError, AttributeError):
            continue
    visits = [a for d in plan.days for a in d.activities if a.kind == "activity"]
    families = Counter(parent_groups.get(a.place_id, a.place_id) for a in visits)
    if any(n > 1 for n in families.values()):
        warn("scenic_family", "多个活动属于同一景区，请核对是否为有意的深入游览")
    text = " ".join(a.title + " " + a.description + " " + (places[a.place_id].category if a.place_id in places else "") for d in plan.days for a in d.activities)
    preferences = {p: p in text for p in plan.requirements.preferences}
    abstract_pref = lambda p: bool(
        p in ("轻松", "慢节奏", "紧凑", "舒适", "休闲", "深度", "经典", "小众", "多元化", "丰富", "合理")
        or any(token in p for token in ("多元化", "多样", "想要", "一点", "一些", "尽量", "不要太", "不赶", "不累", "性价比", "节奏"))
    )
    missing = [p for p, found in preferences.items() if not found and not abstract_pref(p)]
    if missing:
        issues.append({"rule": "preference_review", "message": "需要人工确认偏好覆盖：" + "、".join(missing),
                       "severity": "info", "activity_ids": []})
    meals = [a for day in plan.days for a in day.activities if a.kind == "meal"]
    unverified_meals = [
        a for a in meals
        if not any(f.field == "opening_hours" and f.entity_id == a.place_id and f.fresh(now) for f in facts.values())
    ]
    if unverified_meals:
        issues.append({"rule": "meal_hours_reference",
                       "message": "餐厅营业时段多为地图参考信息，出行前建议确认门店午/晚市实际营业状态。",
                       "severity": "info", "activity_ids": [a.id for a in unverified_meals]})
    if any(r for day in plan.days for r in day.routes):
        issues.append({"rule": "route_reference", "message": "路线耗时来自查询参考，出行前仍需确认实际班次与路况。",
                       "severity": "info", "activity_ids": []})
    complete = all(day["route_coverage"] == 1 for day in daily)
    weights = {"long_transfer": 20, "travel_ratio": 20, "geographic_detour": 15, "repeated_place": 15}
    penalty = sum(weights.get(issue["rule"], 10) for issue in issues if issue["severity"] == "warning")
    return {"score": max(0, 100 - penalty) if complete else None,
            "metrics": {"days": daily, "preference_text_matches": preferences}, "issues": issues,
            "suggestions": [i["message"] for i in issues if i["severity"] == "warning"],
            "note": "质量分为可解释的参考指标，不代表事实验证或硬约束通过；偏好文本匹配需人工审查。"}
