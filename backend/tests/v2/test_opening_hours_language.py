"""Explicit weekly closure exceptions and equivalent clock notations."""
import json

from agents.tool_context import ToolContext
import httpx
import pytest

from app.domain.claim_support import support_opening_hours, supported_context
from app.domain.reservation import support_reservation
from app.tools.travel import verify_public_fact


WEEKLY = {"weekdays": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "17:00"}


CASES = [
    ({"always_open": True}, "西湖全年全天免费开放。", True),
    ({"always_open": True}, "西湖全年24小时免费开放。", True),
    ({"always_open": True}, "西湖全年全天候免费开放。", True),
    ({"always_open": True}, "西湖全年免费开放。", False),
    ({"always_open": True}, "西湖全天免费开放。", False),
    ({"always_open": True}, "西湖全年全天免费开放，但部分区域仅限预约。", False),
    ({"weekdays": list(range(7)), "open": "09:00", "close": "17:00"},
     "西湖每日09:00—17:00开放，无须预约。", True),
    ({"weekdays": list(range(7)), "open": "09:00", "close": "17:00"},
     "西湖每日09:00—17:00开放，毋须提前预约。", True),
    ({"weekdays": list(range(7)), "open": "09:00", "close": "17:00"},
     "西湖每日09:00—17:00开放，并非无须预约。", False),
    ({"weekdays": list(range(7)), "open": "09:00", "close": "17:00"},
     "西湖每日09:00—17:00开放，无须预约但节假日除外。", False),
    (WEEKLY, "西湖每周二至周日9:00-17:00开放，每周一闭馆（法定节假日除外）。", True),
    (WEEKLY, "西湖每周二至周日9:00-17:00开放，每周一闭馆，法定节假日除外。", True),
    (WEEKLY, "西湖每周二至周日9:00-17:00开放,每周一闭馆,节假日除外。", True),
    (WEEKLY, "西湖开放时间：每周二至周日09:00—17:00，星期一休馆。", True),
    (WEEKLY, "西湖每周二至周日开放时间为上午9点至下午5点，周一闭馆（法定节假日除外）。", True),
    ({"date": "2026-12-01", "open": "09:00", "close": "17:00"}, "西湖2026-12-01上午9点至下午5点开放。", True),
    ({"date": "2026-12-01", "open": "09:00", "close": "17:00"}, "西湖2026年12月1日上午九点至下午五点开放。", True),
    ({"date": "2026-12-01", "open": "09:30", "close": "17:30"}, "西湖2026-12-01上午九时三十分至下午五时三十分开放。", True),
    ({"date": "2026-12-01", "open": "09:30", "close": "17:30"}, "西湖2026-12-01上午9点半至下午5点半开放。", True),
    ({"date": "2026-12-01", "open": "09:00:00", "close": "17:00:00"}, "西湖2026-12-01营业时间9:00至17:00。", True),
    ({"date": "2026-12-01", "open": "14:00", "close": "17:00"}, "西湖2026-12-01下午2点至5点开放。", True),
    ({"date": "2026-12-01", "open": "09:00", "close": "17:00"}, "西湖2026-12-01上午9点至17点开放。", True),
    ({"weekdays": list(range(7)), "open": "09:00", "close": "17:00"},
     "西湖每周二至周日09:00-17:00开放，每周一闭馆（法定节假日除外）。", False),
    (WEEKLY, "西湖每周二至周日09:00-17:00开放，每周三闭馆。", False),
    (WEEKLY, "西湖每周二至周日09:00-17:00开放，每周三闭馆，法定节假日除外。", False),
    (WEEKLY, "西湖每周二至周日09:00-17:00开放，现已闭馆。", False),
    (WEEKLY, "西湖每周二至周日09:00-17:00开放（法定节假日除外），每周一闭馆。", False),
    (WEEKLY, "西湖每周二至周日09:00-17:00开放，法定节假日除外，每周一闭馆。", False),
    (WEEKLY, "西湖每周二至周日09:00-17:00开放，每周一闭馆，法定节假日除外另有安排。", False),
    (WEEKLY, "西湖夏令每周二至周日09:00-17:00开放，冬令每周二至周日09:00-16:00开放。", False),
    ({"date": "2026-12-01", "open": "09:00", "close": "17:00"},
     "西湖2026-12-01上午9点至中午12点，下午2点至5点开放。", False),
    ({"date": "2026-12-01", "open": "09:00", "close": "17:00"}, "西湖2026-12-01上午9点至5点开放。", False),
    ({"date": "2026-12-01", "open": "09:00", "close": "17:00"}, "西湖2026-12-01开放时间9:00-12:00和14:00-17:00。", False),
    ({"weekdays": [0], "closed": True}, "西湖每周一闭馆（法定节假日除外）。", False),
    ({"weekdays": [0], "closed": True}, "西湖每周一闭馆，法定节假日除外。", False),
    ({"always_open": True}, "西湖全年旺季每天24小时开放。", False),
]


@pytest.mark.parametrize("payload,quote,expected", CASES)
def test_clock_equivalence_preserves_weekday_and_interval_scope(payload, quote, expected):
    value = json.dumps(payload, ensure_ascii=False)
    assert supported_context(quote, "西湖", "opening_hours", value) == expected
    if expected:
        decoded = support_opening_hours(value, quote)
        assert decoded["open"] == payload.get("open", "00:00")


@pytest.mark.parametrize("payload,quote,expected", CASES)
async def test_official_original_hours_language(execution, monkeypatch, payload, quote, expected):
    c, _ = execution
    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<p>" + quote + "</p>"))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    args = {"place_id": "p0", "source_url": "https://travel.example.gov.cn/hours", "field": "opening_hours",
            "quote": quote, "value": json.dumps(payload, ensure_ascii=False)}
    raw = json.dumps(args, ensure_ascii=False)
    output = await verify_public_fact.on_invoke_tool(ToolContext(context=c, tool_name=verify_public_fact.name,
                                                                tool_call_id="test", tool_arguments=raw), raw)
    assert output["status"] == ("OK" if expected else "UNKNOWN")


def test_independent_opening_weekdays_do_not_restrict_general_reservation():
    quote = "西湖实行实名预约制。"
    page = "西湖每周二至周日09:00-17:00开放，每周一闭馆（法定节假日除外）。\n" + quote
    payload = support_reservation(json.dumps({"required": True}), quote, "西湖", page_context=page)
    assert payload["scope"] == "general"
    # Verification also checks the entire containing paragraph, not only the excerpt.
    assert supported_context(page.replace("\n", ""), "西湖", "reservation", json.dumps({"required": True}))
    reversed_page = quote + "西湖每周二至周日09:00-17:00开放，周一闭馆（法定节假日除外）。"
    assert support_reservation(json.dumps({"required": True}), quote, "西湖", page_context=reversed_page)
    assert supported_context(reversed_page, "西湖", "reservation", json.dumps({"required": True}))


def test_other_museums_reservation_weekdays_do_not_restrict_current_rule():
    quote = "西湖无需预约。"
    page = "浙江省博物馆每周二需预约。\n" + quote
    assert support_reservation(json.dumps({"required": False}), quote, "西湖", page_context=page)["required"] is False


def test_independent_hours_do_not_hide_reservation_season_notice():
    quote = "西湖实行实名预约制。"
    page = "西湖每周二至周日09:00-17:00开放。\n暑期预约参观须知\n" + quote
    with pytest.raises(ValueError):
        support_reservation(json.dumps({"required": True}), quote, "西湖", page_context=page)
