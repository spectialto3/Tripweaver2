"""Official page evidence must support typed values and their applicability."""
import json
from types import SimpleNamespace

from agents.tool_context import ToolContext
import httpx
import pytest

from app.contracts.trips import Fact
from app.domain.evidence_requirements import FactCodec
from app.tools.travel import verify_public_fact


@pytest.mark.parametrize("field,payload,quote,expected", [
    ("opening_hours", {"date": "2026-12-01", "open": "08:00", "close": "18:00"},
     "西湖2026年12月1日08:00-18:00开放。", "OK"),
    ("opening_hours", {"date": "2026-12-02", "open": "08:00", "close": "18:00"},
     "西湖2026-12-01的开放时间为08:00-18:00。", "UNKNOWN"),
    ("opening_hours", {"date": "2026-12-01", "open": "08:00", "close": "18:00"},
     "西湖资料日期2026-12-010，开放时间08:00-18:00。", "UNKNOWN"),
    ("opening_hours", {"date": "2026-12-01", "open": "08:00", "close": "18:00"},
     "西湖12026年12月1日08:00-18:00开放。", "UNKNOWN"),
    ("opening_hours", {"weekdays": list(range(7)), "open": "08:00", "close": "18:00"},
     "西湖每周一至周日08:00-18:00开放。", "OK"),
    ("opening_hours", {"weekdays": [0, 2, 4], "open": "08:00", "close": "18:00"},
     "西湖每周一、周三、周五08:00-18:00开放。", "OK"),
    ("opening_hours", {"weekdays": list(range(7)), "open": "08:00", "close": "18:00"},
     "西湖每周一至周五08:00-18:00开放。", "UNKNOWN"),
    ("opening_hours", {"date": "2026-12-01", "open": "08:00", "close": "18:00"},
     "西湖2026-12-01开放时间08:00-12:00和14:00-18:00。", "UNKNOWN"),
    ("opening_hours", {"always_open": True}, "西湖全年每天24小时开放，无需预约。", "OK"),
    ("opening_hours", {"always_open": True}, "西湖景区24小时开放。", "UNKNOWN"),
    ("opening_hours", {"date": "2026-12-01", "closed": True}, "西湖2026-12-01闭园。", "OK"),
    ("opening_hours", {"weekdays": [0], "closed": True}, "西湖每周一闭馆。", "OK"),
    ("opening_hours", {"date": "2026-12-01", "closed": True}, "网传西湖2026-12-01关闭。", "UNKNOWN"),
    ("opening_hours", {"date": "2026-12-01", "closed": True}, "西湖取消2026-12-01关闭安排。", "UNKNOWN"),
    ("opening_hours", {"date": "2026-12-01", "open": "08:00", "close": "18:00"},
     "西湖2026-12-01开放时间08:00-18:00，现已闭园。", "UNKNOWN"),
    ("cost", {"category": "activity", "basis": "person", "lower": 20, "upper": 20, "date": "2026-12-01"},
     "西湖2026-12-01门票每人20元。", "OK"),
    ("cost", {"category": "activity", "basis": "person", "lower": 0, "upper": 0}, "西湖景区门票免费，全年开放。", "OK"),
    ("cost", {"category": "activity", "basis": "person", "lower": 20, "upper": 20, "date": "2026-12-02"},
     "西湖2026-12-01门票每人20元。", "UNKNOWN"),
    ("cost", {"category": "activity", "basis": "person", "lower": True, "upper": 1},
     "西湖景区门票每人1元。", "UNKNOWN"),
    ("cost", {"category": "activity", "basis": "person", "lower": 20, "upper": 20},
     "西湖景区门票每人20美元。", "UNKNOWN"),
    ("cost", {"category": "hotel", "basis": "room", "lower": 200, "upper": 200, "date": "2026-12-01", "end_date": "2026-12-03", "nights": 2},
     "西湖2026-12-01至2026-12-03每间每晚房价200元，共2晚。", "OK"),
    ("cost", {"category": "hotel", "basis": "room", "lower": 200, "upper": 200, "date": "2026-12-01", "nights": 2},
     "西湖2026-12-01每间每晚房价200元。", "UNKNOWN"),
    ("cost", {"category": "hotel", "basis": "room", "lower": 200, "upper": 200},
     "西湖酒店每间每晚房价200元。", "UNKNOWN"),
    ("cost", {"category": "activity", "basis": "person", "lower": 20, "upper": 20, "covers": ["a1", "a2"]},
     "西湖景区门票每人20元，包含多处游览。", "UNKNOWN"),
])
async def test_typed_official_claims(execution, monkeypatch, field, payload, quote, expected):
    c, _ = execution
    from app import config
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(verified_source_domains="example.gov.cn"))
    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<p>" + quote + "</p>"))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    args = {"place_id": "p0", "source_url": "https://example.gov.cn/info", "field": field,
            "quote": quote, "value": json.dumps(payload, ensure_ascii=False)}
    raw = json.dumps(args, ensure_ascii=False)
    out = await verify_public_fact.on_invoke_tool(ToolContext(context=c, tool_name=verify_public_fact.name,
                                                            tool_call_id="test", tool_arguments=raw), raw)
    output = json.loads(out) if isinstance(out, str) else out
    assert output["status"] == expected
    if expected == "OK":
        fact = Fact.model_validate(output["facts"][0])
        assert fact.schema_version == 2 and fact.payload is not None
        decoded = FactCodec.decode(fact)
        assert decoded == fact.payload
    else:
        assert not output["facts"]


async def test_excerpt_cannot_hide_negative_context(execution, monkeypatch):
    c, _ = execution
    from app import config
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(verified_source_domains="example.gov.cn"))
    original = httpx.AsyncClient
    quote = "西湖全年每天24小时开放。"
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<p>据说" + quote + "该信息不实。</p>"))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    args = {"place_id": "p0", "source_url": "https://example.gov.cn/info", "field": "opening_hours",
            "quote": quote, "value": json.dumps({"always_open": True})}
    raw = json.dumps(args)
    output = await verify_public_fact.on_invoke_tool(ToolContext(context=c, tool_name=verify_public_fact.name,
                                                               tool_call_id="test", tool_arguments=raw), raw)
    assert output["status"] == "UNKNOWN"
