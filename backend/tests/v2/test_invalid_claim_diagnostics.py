"""Rejected field claims keep bounded identities for a precise local retry."""
import json

import httpx
import pytest

from app.config import get_settings
from app.persistence.repository import digest
from app.tools.travel import verify_public_fact_impl


@pytest.fixture(autouse=True)
def policy_and_no_fetch(monkeypatch):
    monkeypatch.setattr(get_settings(), "auto_trust_government_sources", True)
    monkeypatch.setattr(get_settings(), "verified_source_domains", "")
    def forbidden(*args, **kwargs):
        raise AssertionError("Invalid claims must never fetch or certify a page")
    monkeypatch.setattr(httpx, "AsyncClient", forbidden)


def last_diagnostic(c):
    payload = c.repository.observations(c.trip_id)[-1]["payload"]
    assert payload["operation"] == "verify_public_fact"
    assert payload["status"] == "UNKNOWN" and payload["facts"] == []
    return payload["data"]


async def test_invalid_supporting_quote_keeps_entity_field_and_specific_reason(execution):
    c, _ = execution
    before = set(c.evidence())
    quote = "西湖每天上午九点至下午五点开放。"
    value = json.dumps({"weekdays": list(range(7)), "open": "09:00", "close": "17:00"})
    result = await verify_public_fact_impl(c, "p0", "https://travel.example.gov.cn/west-lake", "opening_hours",
                                         quote, value, supporting_quotes=["另有一段完整补充原文。"])
    data = last_diagnostic(c)
    assert result["provider_code"] == data["reason"] == "INVALID_CLAIM_INPUT"
    assert data["claim"]["entity_id"] == "p0" and data["claim"]["field"] == "opening_hours"
    assert data["claim"]["quote"] == quote and data["claim"]["value"] == value
    assert data["claim"]["value_truncated"] is False
    assert data["parameter_issues"] == ["SUPPORTING_QUOTES_FOR_NON_RESERVATION"]
    assert set(c.evidence()) == before


async def test_oversized_claim_text_is_only_saved_as_bounded_preview_and_hash(execution):
    c, _ = execution
    quote, value = "实际来源原文" * 1000, "申报数值" * 1000
    extras = ["补充摘录文本" * 1000] * 4
    result = await verify_public_fact_impl(c, "p0", "https://travel.example.gov.cn/west-lake", "reservation",
                                         quote, value, supporting_quotes=extras)
    data = last_diagnostic(c)
    claim = data["claim"]
    assert result["provider_code"] == "INVALID_CLAIM_INPUT"
    assert claim["quote"] == quote[:1200] and claim["quote_length"] == len(quote)
    assert claim["quote_truncated"] and claim["quote_hash"] == digest(quote)
    assert claim["value"] == value[:2500] and claim["value_length"] == len(value)
    assert claim["value_truncated"]
    assert claim["supporting_quotes_count"] == 4 and claim["supporting_quotes_truncated"]
    assert len(claim["supporting_quotes"]) == 3
    assert all(len(item) <= 1200 for item in claim["supporting_quotes"])
    saved = json.dumps(data, ensure_ascii=False)
    assert quote not in saved and value not in saved and extras[0] not in saved
    assert {"QUOTE_LENGTH_OUT_OF_RANGE", "TOO_MANY_SUPPORTING_QUOTES", "INVALID_SUPPORTING_QUOTE"} <= set(data["parameter_issues"])


@pytest.mark.parametrize("place_id,url,expected", [
    ("p0", "https://unapproved.example.com/visit", "SOURCE_REQUIRES_APPROVAL"),
    ("unknown-place", "https://travel.example.gov.cn/west-lake", "UNKNOWN_PLACE"),
])
async def test_rejected_source_or_unknown_entity_records_identity_without_creating_evidence(
        execution, place_id, url, expected):
    c, _ = execution
    before = set(c.evidence())
    result = await verify_public_fact_impl(c, place_id, url, "opening_hours", "八个以上字数的原文摘录。", "{}")
    data = last_diagnostic(c)
    assert result["provider_code"] == expected
    assert data["reason"] == expected
    assert data["claim"]["entity_id"] == place_id and data["claim"]["field"] == "opening_hours"
    assert set(c.evidence()) == before
