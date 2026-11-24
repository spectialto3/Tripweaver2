"""Typed evidence decoding and gaps independent of model self-reporting."""
from datetime import date as CalendarDate, datetime, time
import json
from typing import Literal

from ..contracts.trips import Contract, EvidenceGap, Fact, Verdict, utcnow
from pydantic import Field, model_validator
from .reservation import ReservationRuleEvidence, ReservationAvailabilityEvidence, BookingConfirmedEvidence


class OpeningHoursEvidence(Contract):
    scope: Literal["explicit", "published_schedule"] = "explicit"
    date: CalendarDate | None = None
    weekdays: list[int] = Field(default_factory=list)
    open: str = "00:00"
    close: str = "23:59:59"
    closed: bool = False
    always_open: bool = False
    last_admission: str | None = None

    @model_validator(mode="after")
    def valid(self):
        opening, closing = time.fromisoformat(self.open), time.fromisoformat(self.close)
        if opening.tzinfo or closing.tzinfo or opening >= closing or any(d not in range(7) for d in self.weekdays):
            raise ValueError("无效营业时间")
        if self.scope == "published_schedule" and (self.date or self.weekdays or self.always_open or self.closed):
            raise ValueError("常规公布时段不能混用日期、星期、全天或关闭声明")
        if self.scope != "published_schedule" and not self.date and not self.weekdays and not self.always_open:
            raise ValueError("营业时间缺少适用日期或周规则")
        if self.closed and self.always_open:
            raise ValueError("同一事实不能同时声明关闭和全天开放")
        if self.last_admission is not None:
            last = time.fromisoformat(self.last_admission)
            if self.closed or last.tzinfo or not opening <= last <= closing:
                raise ValueError("最后入场时间必须位于开放时段内")
        return self


class CostEvidence(Contract):
    category: str
    basis: str
    lower: float = Field(ge=0, strict=True)
    upper: float = Field(ge=0, strict=True)
    date: CalendarDate | None = None
    end_date: CalendarDate | None = None
    nights: int = Field(default=1, ge=1, le=30)
    currency: str = "CNY"
    covers: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def ordered(self):
        if self.lower > self.upper:
            raise ValueError("费用区间错误")
        return self


class RouteEvidence(Contract):
    duration_minutes: float = Field(ge=0)
    distance_meters: float = Field(ge=0)
    walking_distance_meters: float | None = Field(default=None, ge=0)
    departure_at: str | None = None
    queried_at: str | None = None
    temporal_scope: str = "reference"


class FactCodec:
    @staticmethod
    def decode(fact: Fact):
        raw = fact.payload if fact.payload is not None else json.loads(fact.value)
        model = {"opening_hours": OpeningHoursEvidence, "cost": CostEvidence, "route": RouteEvidence,
                 "reservation": ReservationRuleEvidence, "reservation_availability": ReservationAvailabilityEvidence,
                 "booking_confirmed": BookingConfirmedEvidence, "user_booking": BookingConfirmedEvidence}.get(fact.field)
        return model.model_validate(raw).model_dump(mode="json") if model else raw

    @staticmethod
    def applies(fact: Fact, on: CalendarDate):
        return not fact.applies_on or on in fact.applies_on

    @staticmethod
    def supports_date(fact: Fact, on: CalendarDate):
        if not FactCodec.applies(fact, on):
            return False
        try:
            if fact.field == "opening_hours":
                return bool(opening_intervals([fact], on))
            if fact.field == "cost":
                raw = FactCodec.decode(fact)
                return raw["date"] is None or raw["date"] == str(on)
            if fact.field == "route":
                raw = FactCodec.decode(fact)
                return not raw["departure_at"] or datetime.fromisoformat(raw["departure_at"]).date() == on
            if fact.field == "reservation":
                return ReservationRuleEvidence.model_validate(FactCodec.decode(fact)).applies(on)
            if fact.field in ("reservation_availability", "booking_confirmed", "user_booking"):
                return FactCodec.decode(fact)["visit_date"] == str(on)
            return True
        except (ValueError, TypeError, KeyError):
            return False


def opening_intervals(facts, on):
    """Date-specific exceptions take precedence over recurring schedules."""
    decoded = []
    for f in facts:
        if not FactCodec.applies(f, on):
            continue
        raw = FactCodec.decode(f)
        explicit = raw["date"] == str(on)
        recurring = raw["date"] is None and (raw["scope"] == "published_schedule" or (on.weekday() in raw["weekdays"] if raw["weekdays"] else raw["always_open"]))
        if explicit or recurring:
            decoded.append((explicit, raw, f.id))
    if any(explicit for explicit, _, _ in decoded):
        decoded = [d for d in decoded if d[0]]
    return [(time(0) if raw["always_open"] else time.fromisoformat(raw["open"]),
             time(23, 59, 59) if raw["always_open"] else time.fromisoformat(raw["close"]), fid, raw["closed"])
            for _, raw, fid in decoded]


class EvidenceRequirements:
    @staticmethod
    def check_report_gaps(plan, reports, facts, add):
        from .gaps import check_plan_gaps
        return check_plan_gaps(plan, reports, facts, add)
