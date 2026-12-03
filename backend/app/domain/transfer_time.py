"""Whole-minute guidance for timetables; route evidence retains provider precision."""
from datetime import timedelta
from math import ceil
from zoneinfo import ZoneInfo


def transfer_minutes(duration, buffer=15):
    return ceil(duration + max(15, buffer))


def timing_conflict(left, right, leg, timezone):
    if not left.end.tzinfo or not right.start.tzinfo:
        return None
    arrival = left.end + timedelta(minutes=leg.duration_minutes + max(15, leg.buffer_minutes))
    if right.start >= arrival:
        return None
    local = arrival.astimezone(ZoneInfo(timezone))
    if local.second or local.microsecond:
        local += timedelta(minutes=1)
    return (f"「{left.title}」至「{right.title}」交通与缓冲时间不足；按整分钟排程至少预留"
            f" {transfer_minutes(leg.duration_minutes, leg.buffer_minutes)} 分钟，"
            f"若前项结束时间不变，后项最早于 {local:%m-%d %H:%M} 开始。")
