"""Conservative, field-specific support for official page excerpts."""
from datetime import date, time, timedelta
import re

from .evidence_requirements import CostEvidence, OpeningHoursEvidence
from .public_claims import affirmative_excerpt


def date_in_text(raw, quote):
    day = date.fromisoformat(raw)
    variants = (raw, f"{day.year}年{day.month}月{day.day}日", f"{day.year}年{day.month:02}月{day.day:02}日")
    return any(re.search(r"(?<!\d)" + re.escape(value) + (r"(?!\d)" if value == raw else ""), quote) for value in variants)


def weekdays_in_text(quote):
    if any(word in quote for word in ("每天", "每日", "全年全天", "全天候", "全年无休")):
        return set(range(7))
    result = set()
    numbers = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
    for first, last in re.findall(r"(?:周|星期)([一二三四五六日天])\s*(?:至|到|[-—])\s*(?:周|星期)?([一二三四五六日天])", quote):
        start, end = numbers[first], numbers[last]
        result.update((start + i) % 7 for i in range((end - start) % 7 + 1))
    result.update(numbers[n] for n in re.findall(r"(?:周|星期)([一二三四五六日天])", quote))
    return result


_WEEKDAY_TOKEN = r"(?:每)?(?:周|星期)[一二三四五六日天](?:(?:\s*(?:至|到|[-—])\s*(?:周|星期)?[一二三四五六日天])|(?:\s*[、及和]\s*(?:周|星期)?[一二三四五六日天]))*"
_CLOSURE = r"闭馆|闭园|休馆|休园|不开放|不营业|暂停开放|暂停营业|关闭|停开"
_CLOSURE_EXCEPTION = r"\s*[（(]\s*(?:法定)?节假日除外\s*[）)]\s*"


def _opening_context(raw, quote):
    """Separate a disjoint weekly closure from the asserted opening rule.

    A Monday holiday exception does not invalidate an explicit Tue-Sun opening
    rule. It cannot prove Monday closure, or remove conditions on opening days.
    """
    if not raw.closed:
        quote = "，".join(clause for clause in re.split(r"[，,；;。\n]", quote)
                         if not (re.search(r"免费讲解|定时讲解", clause)
                                 and not re.search(r"开放|营业|关闭|闭馆|闭园|入馆|入园|入场|参观|限制|暂停|停止", clause)))
    if raw.closed or not re.search(_CLOSURE, quote):
        return quote
    if not raw.weekdays or raw.date or raw.always_open:
        raise ValueError("无法将关闭条款与所声明的营业范围分开")
    # Bind only an immediately adjacent comma-separated holiday exception to
    # the explicit weekly closure. An exception after an opening clause remains
    # unmodelled and must still prevent certification.
    comma_exception = (rf"(?P<closure>(?P<days>{_WEEKDAY_TOKEN})\s*(?:全天)?(?:{_CLOSURE}))"
                       r"\s*[，,]\s*(?P<exception>(?:法定)?节假日除外)(?=\s*(?:[，,；;。\n]|$))")
    def bind_exception(match):
        closed_days = weekdays_in_text(match.group("days"))
        if closed_days and not closed_days.intersection(raw.weekdays):
            return match.group("closure") + "（" + match.group("exception") + "）"
        return match.group(0)
    quote = re.sub(comma_exception, bind_exception, quote)
    kept = []
    for clause in re.split(r"[，,；;。\n]", quote):
        if not re.search(_CLOSURE, clause):
            kept.append(clause)
            continue
        pattern = rf"(?P<days>{_WEEKDAY_TOKEN})\s*(?:全天)?(?:{_CLOSURE})(?:{_CLOSURE_EXCEPTION})?\s*$"
        match = re.search(pattern, clause)
        if not match:
            raise ValueError("关闭条款包含无法独立解释的范围")
        prefix = clause[:match.start()]
        if re.search(r"并非|未|没有|取消|暂停|恢复|据说|网传|可能|如|仅|不再|[?？]|\d", prefix):
            raise ValueError("关闭条款含否定、日期或其他限定")
        closed_days = weekdays_in_text(match.group("days"))
        if not closed_days or closed_days.intersection(raw.weekdays):
            raise ValueError("关闭星期与声称的开放星期重叠")
        # Preserve an entity prefix such as '西湖开放安排：'.
        kept.append(prefix)
    return "，".join(kept)


_PERIOD = r"上午|早上|早晨|中午|下午|傍晚|晚上|晚间|凌晨"
_NUMERAL = r"[0-9零〇一二两三四五六七八九十]{1,3}"
_TIME_TOKEN = rf"(?:(?:{_PERIOD})\s*)?(?:\d{{1,2}}[:：]\d{{2}}(?::\d{{2}})?|{_NUMERAL}\s*[点时](?:\s*(?:{_NUMERAL}\s*分?|半))?)"


def _number(text):
    if text.isdigit():
        return int(text)
    values = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}
    if text in values:
        return values[text]
    if "十" in text and text.count("十") == 1:
        tens, units = text.split("十")
        if (not tens or tens in values) and (not units or units in values):
            return (values[tens] if tens else 1) * 10 + (values[units] if units else 0)
    raise ValueError("无法解析中文时间数字")


def _clock(token, inherited_period=None):
    token = re.sub(r"\s+", "", token).replace("：", ":")
    period_match = re.match(rf"({ _PERIOD })", token)
    period = period_match.group(0) if period_match else inherited_period
    if period_match:
        token = token[period_match.end():]
    if ":" in token:
        parts = token.split(":")
        hour, minute = int(parts[0]), int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
    else:
        match = re.fullmatch(rf"({_NUMERAL})[点时](?:({_NUMERAL})分?|(半))?", token)
        if not match:
            raise ValueError("无法解析营业时间")
        hour = _number(match.group(1))
        minute = 30 if match.group(3) else _number(match.group(2)) if match.group(2) else 0
        second = 0
    if not period_match and hour > 12:
        period = None  # An explicit 17:00 remains a 24-hour time.
    if period in ("下午", "傍晚", "晚上", "晚间"):
        if hour > 12 or hour < 1 or period in ("晚上", "晚间") and hour == 12:
            raise ValueError("下午/晚间时间含义不明确")
        hour += 12 if hour < 12 else 0
    elif period in ("上午", "早上", "早晨"):
        if hour > 12:
            raise ValueError("上午时间无效")
    elif period == "凌晨":
        if hour > 11:
            raise ValueError("凌晨时间无效")
    elif period == "中午":
        if hour in (1, 2):
            hour += 12
        elif hour not in (11, 12):
            raise ValueError("中午时间含义不明确")
    return time(hour, minute, second), period


def _quoted_intervals(text):
    intervals = []
    for match in re.finditer(rf"({_TIME_TOKEN})\s*(?:至|到|[-—~～－])\s*({_TIME_TOKEN})", text):
        try:
            opening, period = _clock(match.group(1))
            closing, _ = _clock(match.group(2), inherited_period=period)
            if opening < closing:
                intervals.append((opening, closing))
        except ValueError:
            continue
    return intervals


def _admission_constraints(text):
    before = (rf"(?:入(?:馆|园|场)(?:时间)?(?:截止|截至|最晚)(?:时间)?|(?:最晚|最后)入(?:馆|园|场)(?:时间)?|停止入(?:馆|园|场)(?:时间)?)"
              rf"\s*(?:至|到|为|是|[:：])?\s*(?P<clock>{_TIME_TOKEN})")
    after = rf"(?P<clock>{_TIME_TOKEN})\s*(?:后)?\s*(?:停止|禁止|不再|结束)入(?:馆|园|场)"
    matches = []
    for pattern in (before, after):
        for match in re.finditer(pattern, text):
            try:
                clock, _ = _clock(match.group("clock"))
            except ValueError:
                raise ValueError("最后入场时间无法可靠解析") from None
            matches.append((match.start(), match.end(), clock))
    return matches


def _admission_context(text):
    # Remove only a separately decoded admission constraint from the polarity
    # text; retain it in the original excerpt and typed evidence payload.
    for start, end, _ in sorted(_admission_constraints(text), reverse=True):
        text = text[:start] + text[end:]
    return text


def supported_context(quote, place_name, field, value, *, entity_bound=False):
    if field == "reservation":
        try:
            support_reservation(value, quote, place_name, entity_bound=entity_bound)
            return True
        except (ValueError, TypeError, KeyError):
            return False
    if field == "opening_hours":
        raw = OpeningHoursEvidence.model_validate_json(value)
        if raw.closed:
            # A direct closure notice is useful evidence. A rumour/denial is not.
            qualifiers = r"并非|没有|未|不实|辟谣|无法|可能|如需|如果|但|不过|据说|网传|计划|预计|取消|恢复|照常|重新|不再|部分|仅|除外|[?？]"
            return ((entity_bound or place_name in quote) and not re.search(qualifiers, quote)
                    and bool(re.search(r"不开放|不营业|闭馆|闭园|暂停开放|暂停营业|关闭", quote)))
        try:
            quote = _opening_context(raw, quote)
            support_opening_hours(value, quote)
            quote = _admission_context(quote)
        except (ValueError, TypeError):
            return False
        # 'No reservation required' is affirmative for opening-hours claims,
        # while all other negation/conditional protections remain in force.
        quote = re.sub(r"(?:无需|无须|毋须)(?:提前|实名)?预约", "免预约", quote)
    return affirmative_excerpt(quote, place_name, field, value, entity_bound=entity_bound)


def support_reservation(value, quote, place_name, page_context=None, *, entity_bound=False):
    from .reservation import support_reservation as reservation_rule
    return reservation_rule(value, quote, place_name, page_context, entity_bound=entity_bound)


def support_cost(value, quote):
    raw = CostEvidence.model_validate_json(value)
    if raw.currency != "CNY" or re.search(r"美元|美金|港元|港币|日元|欧元", quote):
        raise ValueError("币种与人民币费用不匹配")
    amounts = [float(n) for n in re.findall(r"(\d+(?:\.\d+)?)\s*元", quote)]
    if not amounts and raw.lower == raw.upper == 0 and re.search(r"门票免费|免门票|门票0元|免票", quote):
        amounts = [0]
    categories = {"activity": ("门票", "票价", "免票"), "meal": ("人均", "餐费"), "hotel": ("每晚", "房价"), "transport": ("车费", "票价", "交通")}
    bases = {"person": ("每人", "人均", "门票", "票价", "免票"), "room": ("每间", "每房"), "group": ("每车", "每组", "包车")}
    if (not amounts or raw.upper != max(amounts) or raw.lower != min(amounts)
            or any(t in quote for t in ("元起", "参考", "最低", "约为", "估计"))
            or not any(t in quote for t in categories[raw.category])
            or not any(t in quote for t in bases[raw.basis])):
        raise ValueError("金额、类别或计费口径与原文不匹配")
    if raw.date and not date_in_text(str(raw.date), quote):
        raise ValueError("价格适用日期缺少原文支持")
    if raw.end_date and (not raw.date or raw.end_date <= raw.date or not date_in_text(str(raw.end_date), quote)):
        raise ValueError("价格适用结束日期缺少原文支持")
    if raw.category == "hotel":
        if not raw.date:
            raise ValueError("酒店报价必须绑定入住日期")
        if raw.nights > 1:
            textual_nights = str(raw.nights) + "晚" in quote or (raw.nights == 2 and "两晚" in quote)
            date_range = raw.end_date and raw.end_date >= raw.date + timedelta(days=raw.nights)
            if not textual_nights and not date_range:
                raise ValueError("报价未覆盖所有住宿夜晚")
    elif raw.nights != 1:
        raise ValueError("非酒店费用不能声明住宿夜数")
    if raw.covers:
        # Page text cannot attest application-generated itinerary IDs. Bundles
        # require an adapter that binds the supplier package to itinerary objects.
        raise ValueError("套餐覆盖需要程序绑定，不能由网页摘录自报对象ID")
    return raw.model_dump(mode="json")


def support_opening_hours(value, quote):
    raw = OpeningHoursEvidence.model_validate_json(value)
    quote = _opening_context(raw, quote)
    if raw.date and not date_in_text(str(raw.date), quote):
        raise ValueError("日期缺少原文支持")
    if raw.weekdays and set(raw.weekdays) != weekdays_in_text(quote):
        raise ValueError("每周适用日期缺少原文支持")
    if raw.scope == "published_schedule":
        if re.search(r"临时|试运行|试开放|旺季|淡季|夏令|冬令|春季|夏季|秋季|冬季|暑期|寒假|活动期间|节假日|假期|工作日|周末|每周|(?:周|星期)[一二三四五六日天]|仅|\d{4}(?:年|[-/])|\d{1,2}月\d{1,2}日", quote):
            raise ValueError("公布时段含日期、星期或临时限制，应使用明确适用范围")
        heading = rf"(?:开放|营业|开馆|开园|参观|接待)时间\s*[*_]{{0,2}}\s*(?:[:：，,]|为|是)?\s*({_TIME_TOKEN})\s*(?:至|到|[-—~～－])\s*({_TIME_TOKEN})"
        matches = []
        for match in re.finditer(heading, quote):
            try:
                opening, period = _clock(match.group(1))
                closing, _ = _clock(match.group(2), inherited_period=period)
                matches.append((opening, closing))
            except ValueError:
                continue
        if (time.fromisoformat(raw.open), time.fromisoformat(raw.close)) not in matches:
            raise ValueError("公布时段缺少常规营业标题与同段完整时刻")
    if not raw.closed and re.search(r"旺季|淡季|夏令|冬令|春季|夏季|秋季|冬季|暑期|寒假|活动期间", quote):
        raise ValueError("季节营业规则缺少可独立核实的日期范围")
    if raw.always_open:
        if not re.search(r"(?:全天(?:候)?|24\s*小时)\s*(?:免费\s*)?(?:开放|营业)", quote):
            raise ValueError("全天开放缺少明确原文支持")
        if not raw.date and not re.search(r"每天|每日|全年|全年无休", quote):
            raise ValueError("全天开放缺少长期或当日适用范围")
    elif not raw.closed:
        intervals = _quoted_intervals(quote)
        if (time.fromisoformat(raw.open), time.fromisoformat(raw.close)) not in intervals:
            raise ValueError("开始和结束时间不属于原文中的同一营业时段")
    cutoffs = {clock for _, _, clock in _admission_constraints(quote)}
    if len(cutoffs) > 1:
        raise ValueError("原文存在多个无法区分适用范围的入场截止时间")
    if raw.last_admission is not None and (not cutoffs or time.fromisoformat(raw.last_admission) not in cutoffs):
        raise ValueError("声明的最后入场时间缺少原文支持")
    if cutoffs:
        raw.last_admission = next(iter(cutoffs)).isoformat(timespec="minutes")
        raw = OpeningHoursEvidence.model_validate(raw.model_dump())
    return raw.model_dump(mode="json")
