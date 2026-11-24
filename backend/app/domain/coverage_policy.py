"""One applicability policy shared by discovery, planning and validation."""
from dataclasses import dataclass
from datetime import time

from ..contracts.trips import TripRequirements

MEAL_WINDOWS = {"breakfast": (5, 11), "lunch": (11, 15), "dinner": (17, 23)}


@dataclass(frozen=True)
class CoveragePolicy:
    required_categories: frozenset[str]
    required_meals: tuple[str, ...]
    overnight_nights: int
    transportation: str
    daily_start: time
    daily_end: time
    budget_categories: frozenset[str]

    @classmethod
    def from_requirements(cls, req: TripRequirements):
        nights = max(0, (req.days or 1) - 1) if req.overnight is not False else 0
        # A one-day request may explicitly include an overnight stay.
        if req.overnight is True:
            nights = max(1, nights)
        categories = ({"activity"} if req.activity_required else set())
        if req.meals:
            categories.add("meal")
        if nights:
            categories.add("hotel")
        budget = set(req.budget.includes) if req.budget else set()
        if not nights:
            budget.discard("hotel")
        return cls(frozenset(categories), tuple(req.meals), nights, req.transportation,
                   time.fromisoformat(req.daily_start), time.fromisoformat(req.daily_end), frozenset(budget))

    def allows_mode(self, mode):
        # Walking connections are valid within transit/driving itineraries.
        return mode == self.transportation or mode == "walking"

    def as_dict(self):
        return {"required_categories": sorted(self.required_categories), "required_meals": list(self.required_meals),
                "overnight_nights": self.overnight_nights, "transportation": self.transportation,
                "daily_start": self.daily_start.isoformat(timespec="minutes"),
                "daily_end": self.daily_end.isoformat(timespec="minutes"),
                "budget_categories": sorted(self.budget_categories)}


def check_coverage(plan, requirements, add):
    from ..contracts.trips import Verdict
    policy = CoveragePolicy.from_requirements(requirements)
    for day in plan.days:
        if requirements.overnight is False and any(a.kind == "hotel" for a in day.activities):
            add("overnight_coverage", Verdict.FAIL, "用户明确无需住宿，方案仍安排了酒店")
        if requirements.activity_required and not any(a.kind == "activity" for a in day.activities):
            add("coverage", Verdict.FAIL, f"{day.date} 缺少游览活动")
        for meal in policy.required_meals:
            low, high = MEAL_WINDOWS[meal]
            matching = [a for a in day.activities if a.kind == "meal" and a.start.tzinfo
                        and low <= a.start.astimezone(__import__("zoneinfo").ZoneInfo(requirements.timezone)).hour < high]
            if not matching:
                add("coverage", Verdict.FAIL, f"{day.date} 缺少要求的餐次：{meal}")
        for a in day.activities:
            if a.kind != "hotel" and a.start.tzinfo and a.end.tzinfo:
                start = a.start.astimezone(__import__("zoneinfo").ZoneInfo(requirements.timezone))
                end = a.end.astimezone(__import__("zoneinfo").ZoneInfo(requirements.timezone))
                if start.time() < policy.daily_start or end.time() > policy.daily_end:
                    add("daily_window", Verdict.FAIL, "活动超出已确认的每日时间范围", [a.id])
        for leg in day.routes:
            if not policy.allows_mode(leg.mode):
                add("transportation", Verdict.FAIL, "交通方式违反已确认的交通策略", [leg.from_activity_id, leg.to_activity_id])
    if requirements.start_date:
        from datetime import timedelta
        required_nights = {requirements.start_date + timedelta(days=i) for i in range(policy.overnight_nights)}
        covered = {a.start.astimezone(__import__("zoneinfo").ZoneInfo(requirements.timezone)).date() + timedelta(days=i)
                   for day in plan.days for a in day.activities if a.kind == "hotel" and a.start.tzinfo
                   for i in range(a.stay_nights)}
        if required_nights - covered:
            add("overnight_coverage", Verdict.FAIL, "住宿未覆盖所需的过夜夜晚")
    return policy
