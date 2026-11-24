"""Read-only projection of a published v2 plan for existing community/track screens."""
from ..contracts.trips import PlanDraft
from math import ceil


def project_plan(plan: PlanDraft, places, trip_id, version):
    def location(place_id):
        p = places.get(place_id)
        return {"longitude": p.longitude, "latitude": p.latitude} if p else None

    days = []
    totals = {"total_attractions": 0, "total_hotels": 0, "total_meals": 0, "total_transportation": 0}
    category = {"activity": "total_attractions", "hotel": "total_hotels", "meal": "total_meals", "transport": "total_transportation"}
    for index, day in enumerate(plan.days):
        attractions, meals, hotel = [], [], None
        for a in day.activities:
            place = places.get(a.place_id)
            cost = ceil(sum(c.upper * c.quantity for c in a.costs))
            for c in a.costs:
                totals[category[c.category]] += ceil(c.upper * c.quantity)
            common = {"name": a.title, "address": place.address if place else "", "location": location(a.place_id), "description": a.description}
            if a.kind == "activity":
                attractions.append({**common, "poi_id": a.place_id, "visit_duration": int((a.end - a.start).total_seconds() / 60), "ticket_price": cost})
            elif a.kind == "meal":
                meals.append({**common, "type": ["breakfast", "lunch", "dinner"][min(len(meals), 2)], "estimated_cost": cost})
            elif a.kind == "hotel":
                hotel = {**common, "price_range": f"{cost:g} 元（预计上界）", "rating": "待核实", "distance": "", "type": "酒店", "estimated_cost": cost}
        days.append({"date": str(day.date), "day_index": index, "description": "已验证行程的历史展示副本",
                     "transportation": plan.requirements.transportation, "transportation_detail": "以正式版本交通段为准",
                     "transportation_cost": 0, "accommodation": hotel["name"] if hotel else "", "hotel": hotel,
                     "attractions": attractions, "meals": meals})
    return {"city": plan.requirements.destination, "start_date": str(plan.requirements.start_date),
            "end_date": str(plan.requirements.end_date), "days": days, "weather_info": [],
            "overall_suggestions": "本页为兼容展示，继续修改请打开 TripWeaver 2.0 对应旅行。",
            "budget": {**totals, "total": sum(totals.values())}, "recommendation_reasons": [],
            "v2_reference": {"trip_id": trip_id, "version": version, "verified": True}}
