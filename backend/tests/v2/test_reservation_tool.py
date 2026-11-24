"""Reservation adapter acceptance checks use local mocked official pages."""
import json
from types import SimpleNamespace

from agents.tool_context import ToolContext
import httpx
import pytest

from app.contracts.trips import Fact
from app.domain.evidence_requirements import FactCodec
from app.tools.travel import verify_public_fact


@pytest.mark.parametrize("payload,quote,page_extra,expected", [
    ({"required": False}, "西湖无需预约。", "", "OK"),
    ({"required": True, "channels": ["西湖官方小程序"], "booking_window": "提前7天开放预约"},
     "西湖实行实名预约制，可通过西湖官方小程序办理，提前7天开放预约。", "", "OK"),
    ({"required": False, "scope": "date_range", "applicable_from": "2026-12-01", "applicable_until": "2026-12-03"},
     "西湖2026年12月1日至2026年12月3日无需预约。", "", "OK"),
    ({"required": True, "scope": "weekly", "weekdays": [0, 2]},
     "西湖每周一、周三须预约。", "", "OK"),
    ({"required": False}, "西湖无需预约。", "暑期预约入园规则另行公告。", "UNKNOWN"),
    ({"required": False}, "西湖无需预约。", "官方辟谣公告：该消息不实。", "UNKNOWN"),
    ({"required": True}, "西湖尚未实行预约制。", "", "UNKNOWN"),
    ({"required": True, "available": True}, "西湖实行实名预约制。", "", "UNKNOWN"),
    ({"required": False, "confirmed": True}, "西湖无需预约。", "", "UNKNOWN"),
    ({"required": True}, "西湖今日余票充足，可预约10个名额。", "", "UNKNOWN"),
])
async def test_public_rule_adapter_does_not_claim_inventory_or_booking(execution, monkeypatch, payload, quote, page_extra, expected):
    c, _ = execution
    from app import config
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(verified_source_domains="example.gov.cn"))
    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<p>" + quote + "</p><p>" + page_extra + "</p>"))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    args = {"place_id": "p0", "source_url": "https://example.gov.cn/reservations", "field": "reservation",
            "quote": quote, "value": json.dumps(payload, ensure_ascii=False)}
    raw = json.dumps(args, ensure_ascii=False)
    output = await verify_public_fact.on_invoke_tool(ToolContext(context=c, tool_name=verify_public_fact.name,
                                                                tool_call_id="test", tool_arguments=raw), raw)
    output = json.loads(output) if isinstance(output, str) else output
    assert output["status"] == expected
    if expected == "OK":
        fact = Fact.model_validate(output["facts"][0])
        assert fact.field == "reservation"
        assert FactCodec.decode(fact)["evidence_type"] == "rule"
        assert "available" not in fact.payload and "confirmed" not in fact.payload
    else:
        assert output["facts"] == []
