from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from datetime import date as CalendarDate
from enum import StrEnum
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


def uid() -> str:
    return str(uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class RunStatus(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    WAITING_USER = "WAITING_USER"
    COMPLETED = "COMPLETED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


ACTIVE = (RunStatus.CREATED, RunStatus.RUNNING)


class Stage(StrEnum):
    REQUIREMENTS = "REQUIREMENTS"
    RESEARCH = "RESEARCH"
    PLANNING = "PLANNING"
    VALIDATION = "VALIDATION"
    REVISION = "REVISION"
    PUBLISH = "PUBLISH"


class Verdict(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class EvidenceStatus(StrEnum):
    VERIFIED = "VERIFIED"
    ESTIMATED = "ESTIMATED"
    UNKNOWN = "UNKNOWN"


class HardConstraint(Contract):
    id: str
    kind: Literal["keep", "exclude", "accessibility", "dietary", "max_walking_km", "other"]
    value: str


class BudgetLimit(Contract):
    amount: float = Field(gt=0)
    basis: Literal["total", "per_person"] = "total"
    currency: Literal["CNY"] = "CNY"
    includes: list[Literal["activity", "meal", "hotel", "transport"]] = Field(
        default_factory=lambda: ["activity", "meal", "hotel", "transport"], min_length=1
    )

    @model_validator(mode="after")
    def unique_categories(self):
        if len(self.includes) != len(set(self.includes)):
            raise ValueError("预算类别不能重复")
        return self


class TripRequirements(Contract):
    destination: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    days: int | None = Field(default=None, ge=1, le=30)
    travelers: int | None = Field(default=None, ge=1, le=100)
    rooms: int | None = Field(default=None, ge=1, le=100)
    origin: str | None = None
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    budget: BudgetLimit | None = None
    hard_constraints: list[HardConstraint] = Field(default_factory=list)
    preferences: list[str] = Field(default_factory=list)
    transportation: Literal["walking", "driving", "transit"] = "transit"
    daily_start: str = "09:00"
    daily_end: str = "18:00"
    meals: list[Literal["breakfast", "lunch", "dinner"]] = Field(default_factory=lambda: ["lunch"])
    overnight: bool | None = None
    activity_required: bool = True
    pace: Literal["relaxed", "balanced", "intensive"] = "balanced"

    @model_validator(mode="after")
    def dates_consistent(self):
        try:
            start, end = time.fromisoformat(self.daily_start), time.fromisoformat(self.daily_end)
            if start.tzinfo or end.tzinfo or start >= end:
                raise ValueError()
        except ValueError:
            raise ValueError("每日活动时间必须是开始早于结束的本地时间") from None
        if len(self.meals) != len(set(self.meals)):
            raise ValueError("餐次不能重复")
        if self.start_date and self.end_date:
            count = (self.end_date - self.start_date).days + 1
            if not 1 <= count <= 30 or (self.days is not None and self.days != count):
                raise ValueError("日期范围与行程天数不一致（支持 1 至 30 天）")
            self.days = count
        elif self.start_date and self.days:
            self.end_date = self.start_date + timedelta(days=self.days - 1)
        if not self.activity_required and not self.meals and (self.overnight is False or self.days == 1 and self.overnight is not True):
            raise ValueError("请至少选择游览、餐饮或住宿中的一项规划内容")
        ids = [c.id for c in self.hard_constraints]
        if len(ids) != len(set(ids)):
            raise ValueError("硬约束 ID 必须唯一")
        return self

    def missing(self) -> list[str]:
        return [name for name in ("destination", "start_date", "days", "travelers") if not getattr(self, name)]


class Fact(Contract):
    id: str
    entity_id: str
    field: str
    value: str
    status: EvidenceStatus
    source_url: str | None = None
    observed_at: datetime | None = None
    expires_at: datetime | None = None
    schema_version: int = Field(default=1, ge=1)
    payload: dict | None = None
    applies_on: list[date] = Field(default_factory=list)

    def fresh(self, now: datetime) -> bool:
        return bool(self.status == EvidenceStatus.VERIFIED and self.source_url
                    and self.source_url.startswith(("https://", "http://"))
                    and self.observed_at and self.expires_at
                    and self.observed_at.tzinfo and self.expires_at.tzinfo
                    and self.observed_at <= now < self.expires_at)


class Place(Contract):
    id: str
    name: str
    address: str
    longitude: float = Field(ge=73, le=136)
    latitude: float = Field(ge=3, le=54)
    category: str
    evidence_ids: list[str]


class EvidenceGap(Contract):
    id: str
    field: str
    entity_id: str | None = None
    date: CalendarDate | None = None
    critical: bool = True
    message: str
    resolved_by: list[str] = Field(default_factory=list)
    category: Literal["activity", "meal", "hotel", "transport"] | None = None
    origins: list[str] = Field(default_factory=list)
    route_edge: str | None = None


class VerificationTarget(Contract):
    place_id: str
    field: Literal["opening_hours", "reservation", "cost", "dietary", "accessibility", "walking_distance"]


class ResearchTask(Contract):
    trip_id: str
    goal: str
    purpose: Literal["discover", "verify"] = "discover"
    questions: list[str] = Field(default_factory=list)
    report_ids: list[str] = Field(default_factory=list)
    targets: list[VerificationTarget] = Field(default_factory=list, max_length=16)


class PoiSearchRequest(Contract):
    query: str = Field(min_length=1, max_length=100)
    purpose: Literal["activity", "meal", "hotel"]
    region: str | None = Field(default=None, max_length=80)
    anchor_place_id: str | None = None
    radius_meters: int = Field(default=5000, ge=100, le=50000)


class CandidateChoice(Contract):
    place_id: str
    reason: str = Field(min_length=1, max_length=500)
    usage: Literal["visitable_stop", "region_anchor"] = "visitable_stop"
    # Research triage, not verified proof of free entry or no reservation.
    entry_kind: Literal["controlled_entry", "open_area", "unknown"] = "unknown"


class CandidateCoverage(Contract):
    category: Literal["activity", "meal", "hotel"]
    status: Literal["SUFFICIENT", "NEEDS_MORE", "NOT_NEEDED"]
    reason: str = Field(min_length=1, max_length=500)


class ResearchSelection(Contract):
    candidates: list[CandidateChoice]
    coverage: list[CandidateCoverage] = Field(min_length=3, max_length=3)
    rationale: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def consistent(self):
        if {c.category for c in self.coverage} != {"activity", "meal", "hotel"}:
            raise ValueError("必须分别评估游览、餐饮、住宿，不得重复类别")
        if len({c.place_id for c in self.candidates}) != len(self.candidates):
            raise ValueError("候选地点 ID 不得重复")
        if not self.rationale.strip() or any(not c.reason.strip() for c in [*self.candidates, *self.coverage]):
            raise ValueError("候选理由与覆盖评估不得为空白")
        return self


class ResearchReport(Contract):
    goal: str
    summary: str
    places: list[Place]
    facts: list[Fact]
    missing_facts: list[str]
    candidate_selection: ResearchSelection | None = None
    gaps: list[EvidenceGap] = Field(default_factory=list)


class AgentResearchReport(ResearchReport):
    # New SDK output requires a decision; historical persisted reports stay readable.
    candidate_selection: ResearchSelection


class ResearchDecision(Contract):
    """Model chooses IDs; authoritative places and facts are assembled by the application."""
    goal: str
    summary: str
    candidate_selection: ResearchSelection
    missing_facts: list[str]
    gaps: list[EvidenceGap] = Field(default_factory=list)


class PlanningTask(Contract):
    trip_id: str
    report_ids: list[str]
    base_plan_id: str | None = None
    goal: str
    changed_dates: list[date] = Field(default_factory=list)


class CostItem(Contract):
    id: str
    category: Literal["activity", "meal", "hotel", "transport"]
    lower: float = Field(ge=0)
    upper: float = Field(ge=0)
    quantity: int = Field(ge=1)
    basis: Literal["person", "room", "group"]
    evidence_ids: list[str]
    covers: list[str] = Field(default_factory=list)
    nights: int = Field(default=1, ge=1, le=30)

    @model_validator(mode="after")
    def ordered(self):
        if self.upper < self.lower:
            raise ValueError("费用上界不能小于下界")
        return self


class Activity(Contract):
    id: str
    kind: Literal["activity", "meal", "hotel", "transport"]
    place_id: str
    title: str
    start: datetime
    end: datetime
    description: str
    evidence_ids: list[str]
    costs: list[CostItem] = Field(default_factory=list)
    stay_nights: int = Field(default=1, ge=1, le=30)
    alternative_place_id: str | None = Field(default=None, description="仅 kind=activity 可引用另一游览候选作为备选；其他 kind 或无备选时必须为 null。")
    alternative_reason: str | None = Field(default=None, max_length=500, description="有游览备选时填写切换条件；其他情况为 null。")


class RouteLeg(Contract):
    id: str
    from_activity_id: str
    to_activity_id: str
    mode: Literal["walking", "driving", "transit"]
    duration_minutes: float = Field(ge=0)
    distance_meters: float = Field(ge=0)
    buffer_minutes: int = Field(default=15, ge=0)
    evidence_ids: list[str]
    costs: list[CostItem] = Field(default_factory=list)
    departure_at: datetime | None = None


class PlanDay(Contract):
    date: date
    activities: list[Activity]
    routes: list[RouteLeg]


class PlanDraft(Contract):
    title: str
    requirements: TripRequirements
    report_ids: list[str]
    days: list[PlanDay]
    missing_facts: list[str]
    changed_dates: list[date]
    base_plan_id: str | None = None
    gaps: list[EvidenceGap] = Field(default_factory=list)


class ValidationIssue(Contract):
    rule: str
    verdict: Verdict
    message: str
    activity_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    repairable: bool = True


class ValidationReport(Contract):
    verdict: Verdict
    issues: list[ValidationIssue]
    checked_at: datetime = Field(default_factory=utcnow)


class ArtifactRef(Contract):
    artifact_id: str
    status: Literal["READY", "PARTIAL"]
    summary: str
    missing_facts: list[str]


class ManagerOutcome(Contract):
    status: Literal["ASK_USER", "PLAN_READY", "PARTIAL", "UNABLE"]
    summary: str
    plan_id: str | None = None
    questions: list[str]

    @model_validator(mode="after")
    def valid_outcome(self):
        if self.status == "PLAN_READY" and not self.plan_id:
            raise ValueError("PLAN_READY 必须包含 plan_id")
        if self.status == "ASK_USER" and not self.questions:
            raise ValueError("ASK_USER 必须包含问题")
        return self


class CreateTrip(Contract):
    requirements: TripRequirements
    message: str = Field(default="请根据我的需求规划旅行。", min_length=1, max_length=12000)
    request_id: str = Field(default_factory=uid, max_length=100)


class StagedCardItem(Contract):
    activity_id: str | None = None
    place_id: str | None = None
    custom_query: str | None = Field(default=None, max_length=200)
    kind: Literal["activity", "meal", "hotel", "transport"] = "activity"
    title: str | None = Field(default=None, max_length=200)
    locked: bool = False

    @model_validator(mode="after")
    def has_target(self):
        if not self.place_id and not (self.custom_query and self.custom_query.strip()):
            raise ValueError("卡片项必须提供 place_id 或 custom_query")
        return self


class StagedDayBoard(Contract):
    date: CalendarDate
    items: list[StagedCardItem] = Field(default_factory=list, max_length=30)


class CardBoardEdits(Contract):
    base_artifact_id: str | None = Field(default=None, max_length=64)
    days: list[StagedDayBoard] = Field(default_factory=list, max_length=30)
    removed_place_ids: list[str] = Field(default_factory=list, max_length=100)
    exclude_removed: bool = False


class TripMessage(Contract):
    content: str = Field(min_length=1, max_length=12000)
    requirements: TripRequirements | None = None
    # Explicit acknowledgement required before replacing existing hard constraints.
    confirm_constraint_changes: bool = False
    card_edits: CardBoardEdits | None = None
    request_id: str = Field(default_factory=uid, max_length=100)


class ToolResult(Contract):
    status: Literal["OK", "UNKNOWN", "ERROR"]
    data: dict | list | None = None
    source: str
    observed_at: datetime
    expires_at: datetime
    error: str | None = None
    provider_code: str | None = None
    retryable: bool = False
    attempts: int = 0
