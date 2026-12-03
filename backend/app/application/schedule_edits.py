"""Planning can revise timestamps without regenerating places, routes or prose."""
from datetime import date
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field

from ..contracts.trips import Contract
from ..domain.transfer_time import transfer_minutes


class InvalidTimeEdit(ValueError):
    """Safe repair feedback about the model-authored edits."""


class TimeEdit(Contract):
    activity_id: str
    start: AwareDatetime
    end: AwareDatetime


class ScheduleEdits(Contract):
    edits: list[TimeEdit] = Field(min_length=1)


def repair_materials(plan, intent, instructions, validation):
    return {
        "requirements": plan.requirements.model_dump(mode="json"), "request": intent["goal"],
        "instructions": instructions, "changed_dates": intent["changed_dates"],
        "target_activity_ids": intent.get("target_activity_ids", []),
        "target_start_time": intent.get("target_start_time"),
        "issues": [i.model_dump(mode="json") for i in validation.issues if i.verdict == "FAIL"],
        "days": [{"date": day.date.isoformat(),
                  "activities": [a.model_dump(mode="json", include={"id", "kind", "title", "start", "end"}) for a in day.activities],
                  "connections": [{"from": r.from_activity_id, "to": r.to_activity_id,
                                   "min_gap_minutes": transfer_minutes(r.duration_minutes, r.buffer_minutes)}
                                  for r in day.routes]}
                 for day in plan.days],
    }


def apply_edits(original, edits, intent):
    plan = original.model_copy(deep=True)
    dates = {date.fromisoformat(str(value)) for value in intent["changed_dates"]}
    targets = set(intent.get("target_activity_ids", []))
    allowed = {a.id: (day.date, a) for day in plan.days if day.date in dates
               for a in day.activities if not targets or a.id in targets}
    zone = ZoneInfo(plan.requirements.timezone)
    seen = set()
    for edit in edits.edits:
        if edit.activity_id not in allowed or edit.activity_id in seen:
            raise InvalidTimeEdit("时间修订引用了范围外或重复的活动 ID。")
        seen.add(edit.activity_id)
        on, activity = allowed[edit.activity_id]
        start, end = edit.start.astimezone(zone), edit.end.astimezone(zone)
        if start.date() != on or end.date() != on or end <= start:
            raise InvalidTimeEdit("修订时段必须位于原活动日期内，且结束晚于开始。")
        if intent.get("target_start_time") and start.strftime("%H:%M") != intent["target_start_time"]:
            raise InvalidTimeEdit("修订未满足用户指定的开始时间。")
        activity.start, activity.end = start, end
    if intent.get("target_start_time") and not targets <= seen:
        raise InvalidTimeEdit("指定开始时间的活动尚未全部修订。")
    plan.base_plan_id = intent.get("base_plan_id")
    plan.changed_dates = sorted(dates)
    return plan
