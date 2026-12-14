"""Reservation policy, live availability and a user's booking are different facts."""
from datetime import date as CalendarDate, datetime
from typing import Literal
import re

from pydantic import Field, model_validator

from ..contracts.trips import Contract


class ReservationRuleEvidence(Contract):
    evidence_type: Literal["rule"] = "rule"
    required: bool = Field(strict=True)
    channels: list[str] = Field(default_factory=list, max_length=6)
    booking_window: str | None = Field(default=None, max_length=300)
    scope: Literal["general", "date_range", "weekly", "from_date"] = "general"
    applicable_from: CalendarDate | None = None
    applicable_until: CalendarDate | None = None
    weekdays: list[int] = Field(default_factory=list, max_length=7)

    @model_validator(mode="after")
    def consistent(self):
        if len(self.weekdays) != len(set(self.weekdays)) or any(day not in range(7) for day in self.weekdays):
            raise ValueError("每周预约规则的星期范围无效")
        if any(not channel.strip() or len(channel) > 300 for channel in self.channels):
            raise ValueError("预约渠道必须是明确的名称或网址")
        if self.applicable_from and self.applicable_until and self.applicable_from > self.applicable_until:
            raise ValueError("预约规则日期范围无效")
        if self.scope == "general" and (self.applicable_from or self.applicable_until or self.weekdays):
            raise ValueError("有日期或星期限定的规则不能声明为通用规则")
        if self.scope == "date_range" and (not self.applicable_from or not self.applicable_until or self.weekdays):
            raise ValueError("日期规则必须提供完整起止日期，不混用星期范围")
        if self.scope == "from_date" and (not self.applicable_from or self.applicable_until or self.weekdays):
            raise ValueError("起始生效规则必须提供起始日期，不混用结束日期或星期范围")
        if self.scope == "weekly" and not self.weekdays:
            raise ValueError("每周规则必须提供适用星期")
        if self.scope == "weekly" and bool(self.applicable_from) != bool(self.applicable_until):
            raise ValueError("季节性每周规则必须同时提供有效期起止日期")
        if not self.required and (self.channels or self.booking_window):
            raise ValueError("无需预约规则不能同时声明必需预约渠道或窗口")
        if self.booking_window is not None and not self.booking_window.strip():
            raise ValueError("预约窗口不能是空白")
        return self

    def applies(self, on: CalendarDate):
        if self.applicable_from and on < self.applicable_from:
            return False
        if self.applicable_until and on > self.applicable_until:
            return False
        return self.scope != "weekly" or on.weekday() in self.weekdays


class ReservationAvailabilityEvidence(Contract):
    """Only a dedicated supplier adapter can attest a queried slot's stock."""
    evidence_type: Literal["availability"] = "availability"
    visit_date: CalendarDate
    slot: str = Field(min_length=1)
    available: bool = Field(strict=True)
    checked_at: datetime

    @model_validator(mode="after")
    def timezone_required(self):
        if self.checked_at.tzinfo is None:
            raise ValueError("库存查询时间必须带时区")
        return self


class BookingConfirmedEvidence(Contract):
    """A booking confirmation is user-scoped, never inferred from public policy."""
    evidence_type: Literal["booking_confirmation"] = "booking_confirmation"
    visit_date: CalendarDate
    user_id: str = Field(min_length=1)
    confirmed: bool = Field(strict=True)
    confirmation_reference: str = Field(min_length=1)


_NO_RESERVATION = r"(?:无需|无须|毋须|不需(?:要)?|不用|不必|免)(?:提前|实名)?预约"
_REQUIRED = r"(?:(?:必须|需要|需|须|应)(?:提前(?:[一二三四五六七八九十\d]+[天日小时]*)?|实名)?预约|实行(?:实名)?预约(?:入园)?制|采取(?:实名)?预约(?:入园)?制|(?:实行|采取)[“\"「]?(?:实名)?预约[、，,]分时(?:游览|入园)[”\"」]?的预约制度)"
_TIME_LIMIT = r"节假日|工作日|周末|旺季|淡季|暑期|寒假|春季|夏季|秋季|冬季|活动期间|春节|国庆|假期|期间|仅"
_POPULATION_LIMIT = r"儿童|老人|老年|学生|军人|残疾|医护|团体|团队|会员|本地居民|持证|特定人群"
_UNSAFE_CONTEXT = r"据说|据传|网传|传闻|谣言|不实|辟谣|未经证实|未证实|未确认|并非|并不|不是|可能|如果|如需|如遇|除外|但|不过|取消|计划|预计|曾经|原先|此前|不再|尚未|暂未|不实行|未实行|未采取|未启用|[?？]"


def _reservation_scope_context(text, place_name=None):
    """Use reservation clauses, keeping a directly preceding temporal qualifier.

    Opening-hours weekdays in an independent clause do not restrict reservation
    policy. A seasonal reservation/visitor-notice heading still applies.
    """
    from .sources import _enclosing_area_matches, _enclosing_parent_aliases
    parents, _ = _enclosing_area_matches(text, [place_name]) if place_name else ([], [])
    enclosing = _enclosing_parent_aliases(parents)
    parts = [p.strip() for p in re.split(r"[，,。；;\n]+", text) if p.strip()]
    selected = []
    temporal = r"\d{4}(?:-|年)|周[一二三四五六日天]|星期[一二三四五六日天]|" + _TIME_LIMIT
    for index, part in enumerate(parts):
        named = re.match(r"^([\u4e00-\u9fff]{2,30}(?:博物馆|纪念馆|景区|公园|展馆|美术馆|图书馆|动物园|餐厅|酒店))", part)
        other_entity = (named and place_name and place_name not in part
                        and not named.group(1).startswith(("本", "该", "此"))
                        and not any(named.group(1).endswith(parent) for parent in enclosing))
        if other_entity:
            continue
        if "预约" in part:
            selected.append(part)
            if index:
                previous = parts[index - 1]
                if "预约" not in previous and re.search(temporal, previous) and not re.search(r"营业|开放|开馆|闭馆|开园|闭园|售票", previous):
                    selected.append(previous)
            if index + 1 < len(parts):
                following = parts[index + 1]
                independent_hours = "预约" not in following and re.search(r"营业|开放|开馆|闭馆|开园|闭园|售票", following)
                if not independent_hours and (re.match(r"但|不过|如|若|仅|除|计划|预计", following) or "除外" in following):
                    selected.append(following)
        elif (re.search(r"旺季|淡季|暑期|寒假|春季|夏季|秋季|冬季|春节|国庆|假期", part)
              and re.search(r"须知|公告|安排|规则|指引|指南|政策|通知", part)):
            selected.append(part)
    return "。".join(selected)


def support_reservation(value: str, quote: str, place_name: str, page_context: str | None = None, *, entity_bound=False):
    """Return supported policy payload; reject unmodelled conditions and scope.

    The payload deliberately cannot claim inventory or a user's successful booking.
    A rule lacking a channel/window leaves those fields unknown, rather than making
    up booking information. `page_context` catches a seasonal notice omitted from
    the selected excerpt.
    """
    from .claim_support import date_in_text, weekdays_in_text

    rule = ReservationRuleEvidence.model_validate_json(value)
    quote_scope = _reservation_scope_context(quote, place_name)
    global_denial = r"据说|据传|网传|传闻|谣言|不实|辟谣|未经证实|未证实|未确认|并非|并不|不是|[?？]"
    if not place_name or (not entity_bound and place_name not in quote) or re.search(_UNSAFE_CONTEXT, quote_scope) or re.search(global_denial, quote):
        raise ValueError("预约原文与实体不匹配或包含未建模的条件")
    if page_context and re.search(r"辟谣|谣言|不实|未经证实|未证实|据说|网传", page_context):
        raise ValueError("页面上下文否认或未确认该预约消息")
    if rule.scope == "general" and re.search(r"(?:开馆|开放|试运行|试开放)初期", page_context or quote):
        raise ValueError("开放初期规则不能提升为当前长期预约规则")
    if re.search(_POPULATION_LIMIT, quote_scope):
        raise ValueError("特定人群规则不能推广为该地点的普遍预约规则")
    if re.search(r"已预约|已预订|(?:预约|预订)成功(?!后)|订单确认", quote_scope):
        raise ValueError("用户预订状态不能作为公开预约规则")
    # '无需分开预约 / 无需重复预约' means one joint reservation covers both venues,
    # not an exemption from booking altogether.
    normalized_scope = re.sub(r"(?:无需|无须|不用|不必)(?:分开|重复|单独|另行|再次)预约", "合并预约", quote_scope)
    no_reservation = bool(re.search(_NO_RESERVATION, normalized_scope))
    remainder = re.sub(_NO_RESERVATION, "免预约", normalized_scope)
    if re.search(r"不需要|不需|无需|无须|不必", remainder):
        raise ValueError("预约否定表达包含未建模的范围")
    required = bool(re.search(_REQUIRED, remainder))
    if no_reservation == required or rule.required != required:
        raise ValueError("是否需要预约与原文不一致或存在冲突")

    date_pattern = r"\d{4}(?:-\d{1,2}-\d{1,2}|年\d{1,2}月\d{1,2}日)"
    has_specific_dates = bool(re.search(date_pattern, quote_scope))
    has_weekdays = bool(re.search(r"周[一二三四五六日天]|星期[一二三四五六日天]|工作日|周末", quote_scope))
    scoped_context = _reservation_scope_context(page_context or quote, place_name)
    limited = bool(re.search(_TIME_LIMIT, scoped_context))
    page_dated_rule = bool(page_context and re.search(date_pattern, scoped_context))
    page_weekly_rule = bool(page_context and re.search(r"周[一二三四五六日天]|星期[一二三四五六日天]", scoped_context))
    if rule.scope == "general" and (has_specific_dates or has_weekdays or limited or page_dated_rule or page_weekly_rule):
        raise ValueError("带日期、季节或条件的预约规则不能提升为通用规则")
    if rule.scope == "date_range":
        if not all(date_in_text(str(day), quote) for day in (rule.applicable_from, rule.applicable_until)):
            raise ValueError("预约规则起止日期缺少原文支持")
    if rule.scope == "from_date":
        starts = re.findall(r"自\s*(" + date_pattern + r")\s*起", quote_scope) or re.findall(r"自\s*(" + date_pattern + r")\s*起", quote)
        if not any(date_in_text(str(rule.applicable_from), token) for token in starts):
            raise ValueError("预约起始生效日期缺少明确自该日起的原文支持")
        # A start date is an actual boundary, not a fabricated distant end.
        # Do not hide an explicit end, another effective date, weekday scope or
        # a seasonal notice elsewhere in the applicable policy context.
        context = quote_scope + "。" + scoped_context
        if any(not date_in_text(str(rule.applicable_from), token) for token in re.findall(date_pattern, context)):
            raise ValueError("起始生效规则仍含其他日期边界，不能省略")
        if (has_weekdays or page_weekly_rule or re.search(r"工作日|周末|旺季|淡季|暑期|寒假|春季|夏季|秋季|冬季|活动期间|春节|国庆|假期", quote_scope)
                or re.search(r"旺季|淡季|暑期|寒假|春季|夏季|秋季|冬季|活动期间|春节|国庆|假期", scoped_context)):
            raise ValueError("起始生效规则仍含星期或季节限制，不能推广")
    if rule.scope == "weekly":
        quoted_weekdays = weekdays_in_text(quote_scope)
        if "工作日" in quote_scope or "周末" in quote_scope:
            # Statutory holiday adjustments need a calendar-aware adapter.
            raise ValueError("工作日或周末规则需要明确星期与节假日例外")
        if set(rule.weekdays) != quoted_weekdays:
            raise ValueError("预约星期范围缺少原文支持")
        if limited and not rule.applicable_from and re.search(r"旺季|淡季|暑期|寒假|春季|夏季|秋季|冬季|活动期间|春节|国庆|假期", scoped_context):
            raise ValueError("季节性每周规则缺少明确有效期")
        if rule.applicable_from and not all(date_in_text(str(day), quote) for day in (rule.applicable_from, rule.applicable_until)):
            raise ValueError("每周预约规则有效期缺少原文支持")
    if rule.scope == "date_range" and (has_weekdays or page_weekly_rule):
        raise ValueError("日期期间仍有星期限制，不能推广为每天适用")
    for channel in rule.channels:
        if channel not in quote:
            raise ValueError("预约渠道缺少原文支持")
    if rule.booking_window and rule.booking_window not in quote:
        raise ValueError("预约窗口缺少原文支持")
    return rule.model_dump(mode="json")
