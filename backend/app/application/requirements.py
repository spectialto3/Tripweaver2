"""Conservative extraction of explicit requirements from Chinese user messages.

Unrecognized language remains in the Manager input. Structured fields and explicit
confirmation govern replacement of previously recorded constraints.
"""
import re
from datetime import datetime, time
from zoneinfo import ZoneInfo
from ..contracts.trips import BudgetLimit, HardConstraint, TripRequirements
from ..persistence.repository import Conflict, digest


def planning_time_questions(requirements: TripRequirements, reference_at: datetime) -> list[str]:
    """Ask before interpreting an already-started same-day request as executable."""
    if not requirements.start_date or reference_at is None:
        return []
    local = reference_at.astimezone(ZoneInfo(requirements.timezone))
    if requirements.start_date == local.date() and time.fromisoformat(requirements.daily_start) < local.time():
        return [f"您选择今天 {requirements.daily_start} 开始，但提交时已是 {local:%H:%M}。请确认新的开始时间或出行日期。"]
    return []


def normalize(requirements: TripRequirements, message: str) -> TripRequirements:
    result = requirements.model_copy(deep=True)
    if re.search(r"无需住宿|不(?:需要|用)?(?:安排)?住宿|不住酒店", message):
        result.overnight = False
    elif re.search(r"需要住宿|安排住宿|包含住宿|含住宿", message):
        result.overnight = True
    if re.search(r"无需餐饮|不安排餐饮|不用安排吃饭", message):
        result.meals = []
    else:
        only = re.search(r"(?:只|仅)(?:需(?:要)?|安排|包含)?\s*(早餐|午餐|晚餐)", message)
        if only:
            result.meals = [{"早餐": "breakfast", "午餐": "lunch", "晚餐": "dinner"}[only.group(1)]]
        elif "三餐" in message:
            result.meals = ["breakfast", "lunch", "dinner"]
    if "轻松" in message or "慢节奏" in message:
        result.pace = "relaxed"
    elif "紧凑" in message or "特种兵" in message:
        result.pace = "intensive"
    if re.search(r"只(?:规划|安排|玩)?上午", message):
        result.daily_end = "12:00"
        if not re.search(r"午餐|午饭", message):
            result.meals = [m for m in result.meals if m == "breakfast"]
    elif re.search(r"只(?:规划|安排|玩)?下午", message):
        result.daily_start = "13:00"
        if not re.search(r"午餐|午饭", message):
            result.meals = [m for m in result.meals if m == "dinner"]
    constraints = {(c.kind, c.value) for c in result.hard_constraints}
    candidates = []
    for quote in re.findall(r"不吃[^，。；\n]{1,20}", message):
        candidates.append(("dietary", quote))
    for match in re.finditer(r"(?:每天|每日)步行(?:不超过|不得超过|少于)\s*(\d+(?:\.\d+)?)\s*(?:公里|千米)", message):
        candidates.append(("max_walking_km", match.group(1)))
    for match in re.finditer(r"(?:必须保留|必须排除|禁止安排)\s*[「“]?([^，。；\n」”]{1,30})", message):
        value = match.group(1).strip()
        if re.match(r"^(?:官方来源|事实来源|来源链接|证据(?:引用)?|原文|原始需求|执行记录|未确认事项)(?:$|[和及与、])", value):
            continue  # Evidence-retention instructions are not destination names.
        candidates.append(("keep" if message[match.start():].startswith("必须保留") else "exclude", value))
    for kind, value in candidates:
        if (kind, value) not in constraints:
            result.hard_constraints.append(HardConstraint(id="text-" + digest([kind, value])[:12], kind=kind, value=value))
            constraints.add((kind, value))
    budget = re.search(r"(每人)?(?:当地)?预算(?:不超过|不得超过|上限(?:为)?)\s*(\d+(?:\.\d+)?)\s*元", message)
    if budget:
        extracted = BudgetLimit(amount=float(budget.group(2)), basis="per_person" if budget.group(1) else "total")
        if result.budget and result.budget != extracted:
            raise Conflict("文字预算与表单预算不同，请在表单中明确预算口径和金额")
        result.budget = extracted
    return TripRequirements.model_validate(result.model_dump())
