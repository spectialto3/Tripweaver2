"""Canonical evidence gaps retain their origin and resolve by actual plan scope.

Legacy prose is parsed conservatively. It is never discarded just because one
typed gap was supplied, and a compound sentence yields separate requirements.
"""
from dataclasses import dataclass, field as dataclass_field
from datetime import date as CalendarDate
import hashlib
import json
import math
import re
from types import SimpleNamespace

from ..contracts.trips import EvidenceGap, Verdict, utcnow


ALIASES = {"hours": "opening_hours", "open_hours": "opening_hours", "price": "cost", "ticket_price": "cost",
           "booking": "reservation", "reservation_rule": "reservation", "availability": "reservation_availability",
           "user_booking": "booking_confirmed"}
OFFICIAL_FIELDS = {"opening_hours", "reservation", "reservation_channel", "reservation_window",
                   "reservation_availability", "booking_confirmed"}

# A generic note about connections is resolved against the adopted route edges.
# Match the entire note so special requirements in older free text stay intact.
GENERIC_ROUTE_NOTE = re.compile(
    r"(?:各|所有)?(?:候选地点|相邻活动|行程地点)(?:之间|间)的?"
    r"(?:公共交通|公交|交通)衔接(?:方式)?"
    r"(?:(?:和|与|及)(?:所需)?(?:时长|时间|耗时))?(?:待核实|尚未核实|待确认)?"
)


@dataclass
class GapResolution:
    all_gaps: list[EvidenceGap] = dataclass_field(default_factory=list)
    unresolved: list[EvidenceGap] = dataclass_field(default_factory=list)
    resolved: list[EvidenceGap] = dataclass_field(default_factory=list)
    irrelevant: list[EvidenceGap] = dataclass_field(default_factory=list)


def _place_data(places):
    return {p.id if hasattr(p, "id") else p["id"]: p.model_dump(mode="json") if hasattr(p, "model_dump") else p
            for p in places}


def _dates(dates):
    return sorted({d if isinstance(d, CalendarDate) else CalendarDate.fromisoformat(str(d)) for d in dates})


def _is_generic_route_note(message):
    return bool(GENERIC_ROUTE_NOTE.fullmatch(message.strip(" \t\r\n。.!！")))


def _fields(message):
    found = []
    if re.search(r"营业|开放|开园|闭园|关闭|闭馆|开馆|入园时间|开门(?:时间|时段|了|吗|否|[，。；、\s]|$)|关门(?:时间|时段|了|吗|否|[，。；、\s]|$)|opening|hours", message, re.I):
        found.append("opening_hours")
    if re.search(r"价格|费用|票价|门票|人均|消费|收费|免费|房价|车费|餐费|预算|cost|price", message, re.I):
        found.append("cost")
    availability = bool(re.search(r"余量|余票|库存|可预约|可预订|售罄|售完|剩余名额|availability", message, re.I))
    booked = bool(re.search(r"已预约|已预订|预订成功|预约成功|订单|booking.status|user.booking", message, re.I))
    if re.search(r"预约|预订|reservation", message, re.I) and (not availability and not booked or re.search(r"是否需要|需不需要|规则|免预约|无需预约", message)):
        found.append("reservation")
    if re.search(r"预约渠道|预约入口|预订渠道|预订入口|预约方式|预约网址", message):
        found.append("reservation_channel")
    if re.search(r"预约窗口|放票时间|提前.*预约|提前.*预订|预订窗口", message):
        found.append("reservation_window")
    if availability:
        found.append("reservation_availability")
    if booked:
        found.append("booking_confirmed")
    if re.search(r"天气|气温|降雨|预报|weather", message, re.I):
        found.append("weather")
    if _is_generic_route_note(message) or re.search(r"交通耗时|路线耗时|路线|接驳|公交方案|公交衔接|交通衔接|转场|route", message, re.I):
        found.append("route")
    if re.search(r"无障碍|轮椅|accessibility", message, re.I):
        found.append("accessibility")
    if re.search(r"过敏|饮食|忌口|dietary", message, re.I):
        found.append("dietary")
    return list(dict.fromkeys(found)) or ["unknown"]


def _category(message, place):
    if re.search(r"交通费|车费|路费|交通费用|交通预算", message):
        return "transport"
    if re.search(r"房价|房费|住宿费|酒店费用", message):
        return "hotel"
    if re.search(r"门票|票价|入园费", message):
        return "activity"
    if re.search(r"餐费|餐饮", message):
        return "meal"
    if place:
        category = place.get("category", "")
        if category in {"activity", "meal", "hotel", "transport"}:
            return category
        if "餐饮" in category:
            return "meal"
        if "住宿" in category or "酒店" in category:
            return "hotel"
    if re.search(r"人均|消费", message):
        return "meal"
    return None


_UNSELECTED_VENUE_SUFFIX = (
    r"博物馆|博物院|纪念馆|美术馆|科技馆|展览馆|艺术馆|天文馆|海洋馆|水族馆|动物园|植物园|"
    r"风景区|风景名胜区|旅游区|景区|公园|寺|庙|塔|教堂|故居|旧址|遗址|贡院|书院|园林|古镇|古城|浴场"
)
_GENERIC_VENUE_PREFIX = re.compile(
    r"^(?:各|所有|全部|相关|上述|以下|本次|所选|已选|候选|部分|其他|这些|那些|每个|各个|"
    r"行程|活动|游览|主要|热门|核心|室内|室外|收费|免费|预约|涉票|涉预约|相邻|当地|市内|周边|"
    r"知名|著名|大型|小型|传统|现代|公共|开放|封闭|的|和|与|及|等)+$"
)


def _named_unselected_entity(clause):
    """Detect a specific named venue not in the adopted place list."""
    pattern = rf"(?P<prefix>[\u4e00-\u9fffA-Za-z0-9·]{{2,20}}?)(?P<suffix>{_UNSELECTED_VENUE_SUFFIX})"
    for match in re.finditer(pattern, clause):
        prefix = match.group("prefix")
        if _GENERIC_VENUE_PREFIX.fullmatch(prefix):
            continue
        return "unselected:" + match.group(0)
    return None


def _prose_role(message):
    """Scope unscoped prose notes that refer solely to meals or hotels."""
    if re.search(r"景点|景区|公园|博物馆|博物院|寺|塔|湖|湿地|堤|桥|街区|展馆|场馆|游览", message):
        return None
    meal = bool(re.search(r"餐馆|餐厅|饭店|午餐|晚餐|早餐|午市|晚市|用餐|餐饮|美食|点餐|简餐", message))
    hotel = bool(re.search(r"酒店|住宿|民宿|宾馆|旅馆|入住|房费|房价", message))
    if meal and not hotel:
        return "meal"
    if hotel and not meal:
        return "hotel"
    return None


def _explicit_opening_hours_requirement(requirements):
    for constraint in getattr(requirements, "hard_constraints", ()):
        for clause in re.split(r"[，,。；;\n]+", constraint.value):
            if re.search(r"营业|开放|开园|闭园|闭馆|开馆|入园时间|opening|hours", clause, re.I) and not re.search(r"不(?:需要|要求|用|必|需)|无需|无须", clause):
                return True
    return False


def _explicit_reservation_requirement(requirements):
    for constraint in getattr(requirements, "hard_constraints", ()):
        for clause in re.split(r"[，,。；;\n]+", constraint.value):
            if re.search(r"预约|预订|订位|reservation|booking", clause, re.I) and not re.search(r"不(?:需要|要求|用|必|需)|无需|无须", clause):
                return True
    return False


def _explicit_cost_requirement(requirements, category):
    """Read actual user price requirements, excluding names of kept places."""
    for constraint in requirements.hard_constraints:
        if constraint.kind != "other":
            continue
        for clause in re.split(r"[，,。；;\n]+", constraint.value):
            if re.search(r"不要求|无需|无须|不需要|不设(?:预算|上限)|不限(?:费用|价格|预算)|(?:费用|价格|预算)不限", clause):
                continue
            if not ("cost" in _fields(clause) or re.search(r"\d\s*(?:元|块)|\bbudget\b", clause, re.I)):
                continue
            scope = _category(clause, None)
            if category is None or scope is None or category == scope:
                return True
    return False


def _mandatory(field, message, category, requirements, requested, actual_roles=None, *, open_area=False):
    hard_language = bool(re.search(r"安全|必须|禁止|硬约束|过敏|关闭|不可行", message))
    if field in {"reservation_availability", "booking_confirmed"} and requirements is not None:
        # Public policy is required for an itinerary; live stock and a user's
        # successful booking are separate, opt-in obligations. A model cannot
        # create those hard requirements merely by mentioning them in a gap.
        pattern = (r"余量|余票|库存|可预约|可预订|售罄|售完|剩余名额|availability" if field == "reservation_availability"
                   else r"已预约|已预订|已经预约|已经预订|预约成功|预订成功|订单确认|本人预约确认|本人预订确认|booking.status|user.booking")
        for constraint in getattr(requirements, "hard_constraints", []):
            for clause in re.split(r"[，,。；;\n]+", constraint.value):
                if not re.search(pattern, clause, re.I):
                    continue
                if re.search(r"不(?:需要|要求|用|必|需)|无需|无须", clause):
                    continue
                return True
        return False
    if field in {"reservation_channel", "reservation_window"} and requirements is not None:
        # A channel becomes necessary once a valid rule says booking is needed.
        # A separate booking-window obligation must be explicitly requested.
        pattern = r"预约渠道|预约入口|预约方式|预订渠道|预订入口" if field == "reservation_channel" else r"预约窗口|放票时间|提前.*预约|预订窗口"
        return any(re.search(pattern, c.value) and not re.search(r"不要求|无需|无须|不需要", c.value)
                   for c in requirements.hard_constraints)
    if field == "weather":
        constraints = getattr(requirements, "hard_constraints", []) if requirements is not None else []
        hard_weather = any(re.search(r"天气|降雨|雨天|气温|大风|雷暴", c.value) for c in constraints)
        return hard_language or hard_weather
    if field == "cost" and requirements is not None:
        budget = requirements.budget
        # Wording supplied by a model cannot create a user spending constraint.
        return bool(budget and (category is None or category in budget.includes)) or _explicit_cost_requirement(requirements, category)
    if (field == "reservation" and requirements is not None and actual_roles
            and "activity" not in actual_roles and set(actual_roles) <= {"meal", "hotel"}):
        # Public admission policy is mandatory for visits, not automatically
        # for an ordinary restaurant/hotel mentioned in the same legacy prose.
        # This changes obligation applicability, never invents a no-booking fact.
        return _explicit_reservation_requirement(requirements)
    if (field == "opening_hours" and requirements is not None and actual_roles
            and "activity" not in actual_roles and set(actual_roles) == {"meal"} and not hard_language):
        # Ordinary restaurants rarely publish .gov.cn opening-hour notices;
        # require official hours only when explicitly requested by the user.
        return _explicit_opening_hours_requirement(requirements)
    if open_area and field in {"opening_hours", "reservation"} and not hard_language:
        # Open public areas avoid boilerplate admission/hours blockers unless
        # explicitly required by the user; known closing or required-booking
        # facts still enforce independently.
        if field == "opening_hours":
            return _explicit_opening_hours_requirement(requirements) if requirements is not None else False
        return _explicit_reservation_requirement(requirements) if requirements is not None else False
    if field in OFFICIAL_FIELDS:
        # A model cannot downgrade required hours or public reservation policy.
        return True
    if field == "unknown":
        return True
    return bool(requested) or hard_language


def _identifier(origin, field, entity, on, category, route_edge=None):
    # The declared ID or wording is audit information, not obligation identity.
    raw = json.dumps([field, entity, str(on) if on else None, category, route_edge], ensure_ascii=False)
    return "gap-" + hashlib.sha256(raw.encode()).hexdigest()[:24]


def _merge_gaps(gaps):
    merged = {}
    for original in gaps:
        gap = original.model_copy(deep=True)
        key = (gap.field, gap.entity_id, gap.date, gap.category, gap.route_edge)
        gap.id = _identifier(None, *key)
        gap.origins = list(dict.fromkeys([*gap.origins, gap.message]))
        if key in merged:
            old = merged[key]
            old.critical = old.critical or gap.critical
            old.origins = list(dict.fromkeys([*old.origins, *gap.origins]))
        else:
            # Model-supplied resolved_by is only a hint; resolve_gaps computes
            # actual witnesses. Keep it off the executable obligation.
            gap.resolved_by = []
            merged[key] = gap
    return list(merged.values())


def canonical_gaps(*, missing_facts=(), gaps=(), places=(), dates=(), requirements=None, critical_weather=False):
    """Split fields/entities/dates without throwing away original prose.

    Requirements determine criticality, rather than trusting model-supplied
    critical=False for facts that the confirmed itinerary requires.
    """
    known = _place_data(places)
    calendar = _dates(dates)
    result = {}

    def append(origin, message, fields, entity, on, critical, refs=(), category=None, origins=(), route_edge=None):
        for index, field in enumerate(fields):
            field = ALIASES.get(field, field)
            cat = (category or _category(message, known.get(entity))) if field == "cost" else None
            from .research import place_role
            role = place_role(SimpleNamespace(category=known[entity].get("category", ""))) if entity in known else None
            needed = _mandatory(field, message, cat, requirements, critical, {role} if role else None)
            if field == "weather" and critical_weather:
                needed = True
            edge = route_edge if field in {"route", "cost"} else None
            key = (field, entity, on, cat, edge)
            gap_id = _identifier(None, field, entity, on, cat, edge)
            gap = EvidenceGap(id=gap_id, field=field, entity_id=entity, date=on,
                              critical=needed, message=message, resolved_by=[], category=cat,
                              origins=list(dict.fromkeys([*origins, message])), route_edge=edge)
            if key in result:
                old = result[key]
                old.critical = old.critical or gap.critical
                old.origins = list(dict.fromkeys([*old.origins, *gap.origins]))
            else:
                result[key] = gap

    typed_messages = set()
    for entry in gaps:
        gap = entry if isinstance(entry, EvidenceGap) else EvidenceGap.model_validate(entry)
        typed_messages.add(gap.message)
        field = ALIASES.get(gap.field, gap.field)
        # Older reports saved this generic note as `unknown`. Only promote a
        # wholly generic, unscoped note, never a named or mixed requirement.
        if (field == "unknown" and not gap.entity_id and not gap.route_edge and not gap.category
                and all(_is_generic_route_note(note) for note in (gap.message, *gap.origins))):
            field = "route"
        append(gap.id, gap.message, [field], gap.entity_id, gap.date, gap.critical, gap.resolved_by, gap.category, gap.origins, gap.route_edge)
    for message in missing_facts:
        if message in typed_messages:
            continue  # Compatibility mirror of a typed declaration, not new prose.
        # Semicolon/sentence boundaries separate independent statements. Within
        # a statement, entity positions constrain which field belongs to whom.
        for clause in filter(None, re.split(r"[；;。\n]+", message)):
            mentions = []
            for pid, place in known.items():
                from .sources import entity_aliases
                tokens = {pid, *entity_aliases(SimpleNamespace(name=place.get("name", "")))}
                positions = [clause.find(token) for token in tokens if token and token in clause]
                if positions:
                    mentions.append((min(positions), pid))
            mentions.sort()
            if not mentions:
                unselected = _named_unselected_entity(clause) if known else None
                groups = [(unselected, clause)]
            else:
                groups = [
                    (pid, clause[position:mentions[index + 1][0]] if index + 1 < len(mentions) else clause[position:])
                    for index, (position, pid) in enumerate(mentions)]
            for entity, segment in groups:
                fields = _fields(segment)
                if fields == ["unknown"] and mentions:
                    fields = _fields(clause)
                explicit = re.findall(r"\d{4}-\d{2}-\d{2}", segment)
                try:
                    scope_dates = _dates(explicit) if explicit else calendar or [None]
                except ValueError:
                    scope_dates = calendar or [None]
                for on in scope_dates:
                    append(message, message, fields, entity, on, True, category=_category(segment, known.get(entity)))
    return _merge_gaps(result.values())


def _targets(gap, selected_by_date, categories, entity_aliases=None):
    if selected_by_date is None:
        return [(gap.entity_id, gap.date)]
    targets = []
    for on, entities in selected_by_date.items():
        on = on if isinstance(on, CalendarDate) else CalendarDate.fromisoformat(str(on))
        if gap.date is not None and gap.date != on:
            continue
        for entity in entities:
            if gap.entity_id and gap.entity_id not in {entity, *(entity_aliases or {}).get(entity, ())}:
                continue
            if gap.field == "cost" and gap.category and categories.get(entity) and gap.category not in categories[entity]:
                continue
            targets.append((entity, on))
    return targets


def _supports(fact, gap, entity, on, entity_aliases=None):
    # Lazy import keeps FactCodec and the rule delegate independent.
    from .evidence_requirements import FactCodec
    expected_field = "reservation" if gap.field in {"reservation_channel", "reservation_window"} else gap.field
    if fact.field != expected_field or entity is not None and fact.entity_id not in {entity, *(entity_aliases or {}).get(entity, ())}:
        return False
    try:
        if on is not None and not FactCodec.supports_date(fact, on):
            return False
        try:
            raw = FactCodec.decode(fact)
        except (ValueError, TypeError):
            if gap.field not in {"dietary", "accessibility", "walking_distance"}:
                return False
            raw = fact.value
        if gap.field == "cost":
            return not gap.category or raw.get("category") == gap.category
        if gap.field == "reservation_channel":
            return raw.get("evidence_type") == "rule" and (raw.get("required") is False or bool(raw.get("channels")))
        if gap.field == "reservation_window":
            return raw.get("evidence_type") == "rule" and (raw.get("required") is False or bool(raw.get("booking_window")))
        if gap.field == "reservation":
            return raw.get("evidence_type") == "rule" and isinstance(raw.get("required"), bool)
        if gap.field == "reservation_availability":
            return raw.get("available") is True
        if gap.field == "booking_confirmed":
            # A plan has no authenticated user scope here. Only a dedicated
            # booking adapter with user context may discharge this obligation.
            return False
        if gap.field == "unknown":
            return False
        if gap.field == "walking_distance":
            if isinstance(raw, bool):
                return False
            value = float(raw)
            return math.isfinite(value) and value >= 0
        if gap.field in {"dietary", "accessibility"} and isinstance(raw, str):
            return bool(raw.strip()) and not re.search(r"未确认|未核实|未知|不提供|不支持|无法|没有|不具备|不能|否认|暂停|关闭", raw)
        if isinstance(raw, dict) and any(raw.get(key) is False for key in ("available", "supported", "confirmed")):
            return False
        return isinstance(raw, (dict, list)) and bool(raw)
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def resolve_gaps(gaps, facts, *, selected_by_date=None, now=None, categories=None, field_targets=None,
                 entity_aliases=None, support_aliases=None, route_edges=None, route_evidence=None):
    """Resolve every applicable target; cited IDs are hints, not proof.

    A new correct fact can resolve a historical gap even if its old resolved_by
    list named stale/wrong evidence. Returned copies record actual supporting IDs.
    """
    result = GapResolution()
    now = now or utcnow()
    facts = facts.values() if isinstance(facts, dict) else facts
    trusted = [f for f in facts if f.fresh(now)]
    for original in _merge_gaps(gaps):
        gap = original.model_copy(deep=True)
        gap.resolved_by = []
        scope = (field_targets or {}).get(gap.field, selected_by_date)
        targets = _targets(gap, scope, categories or {}, entity_aliases)
        if gap.route_edge and route_edges is not None and gap.route_edge not in route_edges:
            targets = []
        if gap.field in {"reservation", "reservation_channel"}:
            from .evidence_requirements import FactCodec
            for entity, on in targets:
                for fact in trusted:
                    if fact.field != "reservation" or entity is not None and fact.entity_id != entity:
                        continue
                    try:
                        if (on is None or FactCodec.supports_date(fact, on)) and FactCodec.decode(fact)["required"] is True:
                            gap.critical = True
                    except (ValueError, TypeError, KeyError):
                        continue
        result.all_gaps.append(gap)
        if not targets:
            result.irrelevant.append(gap)
            continue
        witnesses = []
        for entity, on in targets:
            matching = [f for f in trusted if _supports(f, gap, entity, on,
                                                       support_aliases if support_aliases is not None else entity_aliases)]
            if gap.field == "route" and gap.route_edge and route_evidence is not None:
                matching = [f for f in matching if f.id in route_evidence.get(gap.route_edge, set())]
            supporting = [f.id for f in matching]
            if matching and gap.field in {"reservation", "reservation_channel", "reservation_window", "opening_hours"}:
                from .evidence_requirements import FactCodec, opening_intervals
                try:
                    if gap.field == "opening_hours" and on is not None:
                        by_id = {fact.id: FactCodec.decode(fact) for fact in matching}
                        intervals = {(start, end, closed, by_id[key].get("last_admission"))
                                     for start, end, key, closed in opening_intervals(matching, on)}
                        if len(intervals) > 1:
                            supporting = []
                    elif gap.field.startswith("reservation"):
                        # Include rules lacking a channel/window when detecting
                        # contradictions; a convenient exemption cannot erase a
                        # conflicting rule that still requires booking.
                        rules = [f for f in trusted if f.field == "reservation" and (entity is None or f.entity_id == entity)
                                 and (on is None or FactCodec.supports_date(f, on))]
                        if len({FactCodec.decode(f)["required"] for f in rules}) > 1:
                            supporting = []
                except (ValueError, TypeError, KeyError):
                    supporting = []
            if not supporting:
                break
            witnesses.extend(supporting)
        else:
            gap.resolved_by = list(dict.fromkeys(witnesses))
            result.resolved.append(gap)
            continue
        gap.resolved_by = []
        result.unresolved.append(gap)
    return result


def derive_required_gaps(plan, facts, entry_kinds=None):
    """Generate evidence obligations even when every model omits missing data."""
    from .evidence_requirements import FactCodec
    now = utcnow()
    entry_kinds = entry_kinds or {}
    values = list(facts.values()) if isinstance(facts, dict) else list(facts)
    generated = {}

    def required(entity, on, field, message, route_edge=None):
        key = (entity, on, field, route_edge)
        generated[key] = EvidenceGap(id=_identifier("program-required", field, entity, on, None, route_edge),
                                     field=field, entity_id=entity, date=on, critical=True, message=message, route_edge=route_edge)

    for day in plan.days:
        for activity in day.activities:
            is_open_area = activity.kind == "activity" and entry_kinds.get(activity.place_id) == "open_area"
            is_ordinary_meal = activity.kind == "meal" and not _explicit_opening_hours_requirement(plan.requirements)
            if activity.kind in {"activity", "meal", "hotel"}:
                if (not is_open_area and not is_ordinary_meal) or _explicit_opening_hours_requirement(plan.requirements):
                    required(activity.place_id, day.date, "opening_hours", "行程需要已核实的当日营业时间")
            if activity.kind == "activity":
                if not is_open_area or _explicit_reservation_requirement(plan.requirements):
                    required(activity.place_id, day.date, "reservation", "游览活动需要已核实的当日预约规则")
            elif activity.kind in {"meal", "hotel"} and _explicit_reservation_requirement(plan.requirements):
                required(activity.place_id, day.date, "reservation", "用户明确要求预约，需要已核实的当日预约规则")
            elif activity.kind not in {"meal", "hotel"}:
                continue
            for fact in values:
                if fact.field != "reservation" or fact.entity_id != activity.place_id or not fact.fresh(now):
                    continue
                try:
                    if FactCodec.supports_date(fact, day.date) and FactCodec.decode(fact)["required"] is True:
                        required(activity.place_id, day.date, "reservation", "需要预约的地点应保留已核实的当日预约规则")
                        required(activity.place_id, day.date, "reservation_channel", "需预约的地点需要已核实的预约渠道")
                        break
                except (ValueError, TypeError, KeyError):
                    continue
    for edge in required_route_edges(plan):
        required(edge["entity_id"], edge["date"], "route", "相邻活动需要已核实的交通路线与耗时", edge["route_edge"])
    return list(generated.values())


def required_route_edges(plan):
    """Obligations come from the itinerary order, including missing route rows."""
    routes = [route for day in plan.days for route in day.routes]
    pairs = [(day.date, left, right) for day in plan.days
             for left, right in zip(day.activities, day.activities[1:])]
    pairs.extend((previous.date, previous.activities[-1], following.activities[0])
                 for previous, following in zip(plan.days, plan.days[1:])
                 if previous.activities and following.activities)
    edges = []
    for on, left, right in pairs:
        existing = [route for route in routes if route.from_activity_id == left.id and route.to_activity_id == right.id]
        mode = existing[0].mode if len(existing) == 1 else plan.requirements.transportation
        edges.append({"date": on, "left": left, "right": right, "routes": existing,
                      "entity_id": f"{left.place_id}:{right.place_id}:{mode}", "mode": mode,
                      "route_edge": json.dumps([left.id, right.id], ensure_ascii=False, separators=(",", ":"))})
    return edges


def resolve_plan_gaps(plan, reports, facts):
    places = {p.id: p for report in reports for p in report.places}
    entry_kinds = {choice.place_id: choice.entry_kind for report in reports
                   if report.candidate_selection for choice in report.candidate_selection.candidates}
    dates = [day.date for day in plan.days]
    selected = {day.date: {a.place_id for a in day.activities} for day in plan.days}
    categories = {}
    route_targets, aliases, evidence_aliases = {}, {}, {}
    for day in plan.days:
        for activity in day.activities:
            categories.setdefault(activity.place_id, set()).add(activity.kind)
        route_targets[day.date] = set()
    for edge in required_route_edges(plan):
        left, right, entity = edge["left"], edge["right"], edge["entity_id"]
        route_targets.setdefault(edge["date"], set()).add(entity)
        route_ids = {route.id for route in edge["routes"]}
        aliases.setdefault(entity, set()).update((*route_ids, left.place_id, right.place_id))
        evidence_aliases.setdefault(entity, set()).update(route_ids)
        categories.setdefault(entity, set()).add("transport")
    # Actual chosen roles take precedence over provider taxonomy for cost scope.
    scoped_places = []
    for pid, place in places.items():
        value = place.model_dump(mode="json")
        if pid in categories and len(categories[pid]) == 1:
            value["category"] = next(iter(categories[pid]))
        scoped_places.append(value)
    all_gaps = []
    for report in [*reports, plan]:
        all_gaps.extend(canonical_gaps(missing_facts=report.missing_facts, gaps=report.gaps,
                                      places=scoped_places, dates=dates, requirements=plan.requirements))
    all_gaps.extend(derive_required_gaps(plan, facts, entry_kinds=entry_kinds))
    # Expand generic obligations to the actual adopted entities and route edges;
    # messages are provenance, not separate copies of the same requirement.
    expanded = []
    edges = required_route_edges(plan)
    for gap in all_gaps:
        scope = route_targets if gap.field == "route" else selected
        if gap.field == "cost":
            scope = {on: entities | route_targets.get(on, set()) for on, entities in selected.items()}
        targets = _targets(gap, scope, categories, aliases)
        if gap.entity_id is None and gap.field in {"opening_hours", "reservation"}:
            role_hint = _prose_role(gap.message)
            if role_hint:
                targets = [(entity, on) for entity, on in targets if role_hint in categories.get(entity, set())]
        if not targets:
            expanded.append(gap)
            continue
        for entity, on in targets:
            roles = sorted(categories.get(entity, ())) if gap.field == "cost" and not gap.category else [gap.category]
            for role in roles or [None]:
                route_edges = [edge["route_edge"] for edge in edges if edge["entity_id"] == entity and edge["date"] == on
                               and (not gap.route_edge or gap.route_edge == edge["route_edge"])] if gap.field == "route" or role == "transport" else [None]
                if not route_edges:
                    expanded.append(gap)
                for route_edge in route_edges:
                    clone = gap.model_copy(deep=True)
                    clone.entity_id, clone.date, clone.category, clone.route_edge = entity, on, role, route_edge
                    clone.id = _identifier(None, clone.field, entity, on, role, route_edge)
                    is_open_area = entry_kinds.get(entity) == "open_area" and "activity" in categories.get(entity, set())
                    clone.critical = _mandatory(clone.field, clone.message, role, plan.requirements, clone.critical,
                                                categories.get(entity), open_area=is_open_area)
                    # Program-created booking-channel obligations must stay critical.
                    if gap.field == "reservation_channel" and gap.message == "需预约的地点需要已核实的预约渠道":
                        clone.critical = True
                    expanded.append(clone)
    cost_targets = {day: entities | route_targets.get(day, set()) for day, entities in selected.items()}
    return resolve_gaps(_merge_gaps(expanded), facts, selected_by_date=selected, categories=categories,
                        field_targets={"route": route_targets, "cost": cost_targets}, entity_aliases=aliases,
                        support_aliases=evidence_aliases, route_edges={edge["route_edge"] for edge in edges},
                        route_evidence={edge["route_edge"]: set(edge["routes"][0].evidence_ids) if len(edge["routes"]) == 1 else set()
                                        for edge in edges})


def check_plan_gaps(plan, reports, facts, add):
    resolution = resolve_plan_gaps(plan, reports, facts)
    for gap in resolution.unresolved:
        if gap.critical:
            scope = f"字段 {gap.field} · 地点 {gap.entity_id or '本次所选地点'} · 日期 {gap.date or '实际安排日期'}"
            add("research_gap", Verdict.UNKNOWN, f"{gap.message}（{scope}）", evidence=gap.resolved_by)
    return resolution
