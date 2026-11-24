from datetime import date, timedelta
import json

import pytest
from pydantic import ValidationError

from app.contracts.trips import Fact, utcnow
from app.domain.claim_support import support_reservation, supported_context
from app.domain.evidence_requirements import FactCodec
from app.domain.reservation import ReservationRuleEvidence


def rule(required, **kwargs):
    return {"required": required, **kwargs}


@pytest.mark.parametrize("payload,quote", [
    (rule(False), "西湖无需预约。"),
    (rule(False), "西湖景区不需要提前预约。"),
    (rule(False), "西湖景区无须实名预约。"),
    (rule(False), "西湖景区毋须提前预约。"),
    (rule(True), "西湖实行实名预约制。"),
    (rule(True, channels=["西湖预约小程序"], booking_window="提前7天开放预约"),
     "西湖实行预约入园制，请通过西湖预约小程序办理，提前7天开放预约。"),
    (rule(False, scope="date_range", applicable_from="2026-12-01", applicable_until="2026-12-05"),
     "西湖2026年12月1日至2026年12月5日无需预约。"),
    (rule(True, scope="weekly", weekdays=[1, 3]), "西湖每周二、周四须预约。"),
    (rule(True, scope="weekly", weekdays=list(range(7)), applicable_from="2026-07-01", applicable_until="2026-08-31"),
     "西湖2026-07-01至2026-08-31暑期每周一至周日需预约。"),
])
def test_explicit_rules_have_typed_supported_scope(payload, quote):
    value = json.dumps(payload, ensure_ascii=False)
    result = support_reservation(value, quote, "西湖")
    assert result["evidence_type"] == "rule"
    assert result["required"] == payload["required"]
    assert "available" not in result and "confirmed" not in result
    assert supported_context(quote, "西湖", "reservation", value)


@pytest.mark.parametrize("payload,quote", [
    (rule(False), "西湖景区必须提前预约。"),
    (rule(True), "西湖景区无需预约。"),
    (rule(True), "西湖景区尚未实行预约制。"),
    (rule(True), "西湖景区不实行预约制。"),
    (rule(True), "西湖景区无需实名预约。"),
    (rule(True), "西湖景区毋须实名预约。"),
    (rule(True), "西湖景区不需要提前3天预约。"),
    (rule(False), "西湖无需预约，但节假日除外。"),
    (rule(False), "网传西湖无需预约。"),
    (rule(False), "西湖取消无需预约的规定。"),
    (rule(False), "如果西湖无需预约，请按现场要求入园。"),
    (rule(False), "西湖儿童无需预约。"),
    (rule(False), "西湖暑期无需预约。"),
    (rule(False), "西湖2026-12-01无需预约。"),
    (rule(True), "西湖已经预约成功。"),
    (rule(True), "西湖今日仍有可预约余票。"),
    (rule(True, channels=["虚构预约平台"]), "西湖实行实名预约制。"),
    (rule(True, booking_window="提前7天"), "西湖实行实名预约制，提前3天开放预约。"),
    (rule(False, scope="date_range", applicable_from="2026-12-01", applicable_until="2026-12-02"),
     "西湖2026-12-01至2026-12-03无需预约。"),
    (rule(True, scope="weekly", weekdays=list(range(7))), "西湖每周一至周五需预约。"),
    (rule(True, scope="weekly", weekdays=list(range(7))), "西湖暑期每周一至周日需预约。"),
    (rule(True, scope="date_range", applicable_from="2026-07-01", applicable_until="2026-08-31"),
     "西湖2026-07-01至2026-08-31仅周末需预约。"),
    ({"required": "false"}, "西湖无需预约。"),
    ({"required": True, "available": True}, "西湖实行实名预约制。"),
    ({"required": True, "confirmed": True}, "西湖实行实名预约制。"),
])
def test_reservation_claims_cannot_overstate_or_invent_scope(payload, quote):
    with pytest.raises((ValueError, TypeError)):
        support_reservation(json.dumps(payload, ensure_ascii=False), quote, "西湖")


def test_page_seasonal_notice_cannot_be_hidden_by_short_excerpt():
    with pytest.raises(ValueError, match="通用规则"):
        support_reservation(json.dumps(rule(False)), "西湖无需预约。", "西湖",
                            "西湖无需预约。暑期预约入园安排另行通知。")


def test_page_rumour_heading_cannot_be_hidden_by_excerpt():
    with pytest.raises(ValueError, match="页面上下文"):
        support_reservation(json.dumps(rule(False)), "西湖无需预约。", "西湖", "官方辟谣公告\n西湖无需预约。")


def test_weekday_exception_on_same_page_cannot_be_hidden():
    with pytest.raises(ValueError, match="通用规则"):
        support_reservation(json.dumps(rule(False)), "西湖无需预约。", "西湖", "西湖无需预约。\n每周一的预约安排另行公布。")


def test_rule_codec_applies_only_to_its_dates_and_weekdays():
    now = utcnow()
    payload = rule(True, scope="weekly", weekdays=[0], applicable_from="2026-07-01", applicable_until="2026-08-31")
    fact = Fact(id="rule", entity_id="p", field="reservation", value=json.dumps(payload),
                status="VERIFIED", source_url="https://official.example.org/rule", observed_at=now,
                expires_at=now + timedelta(hours=6))
    assert FactCodec.decode(fact)["evidence_type"] == "rule"
    assert FactCodec.supports_date(fact, date(2026, 7, 6))
    assert not FactCodec.supports_date(fact, date(2026, 7, 7))
    assert not FactCodec.supports_date(fact, date(2026, 9, 7))


def test_rules_are_not_availability_or_user_booking():
    now = utcnow()
    for field in ("reservation_availability", "booking_confirmed"):
        fact = Fact(id="rule", entity_id="p", field=field, value=json.dumps(rule(False)),
                    status="VERIFIED", source_url="https://official.example.org/rule", observed_at=now,
                    expires_at=now + timedelta(hours=6))
        with pytest.raises(ValueError):
            FactCodec.decode(fact)
        assert not FactCodec.supports_date(fact, date(2026, 7, 6))


@pytest.mark.parametrize("payload", [
    rule(False, scope="general", applicable_from="2026-12-01"),
    rule(False, scope="date_range", applicable_from="2026-12-02", applicable_until="2026-12-01"),
    rule(True, scope="weekly", weekdays=[]),
    rule(False, channels=["预约平台"]),
    rule(False, booking_window="提前7天"),
])
def test_malformed_or_contradictory_rules_are_rejected(payload):
    with pytest.raises(ValidationError):
        ReservationRuleEvidence.model_validate(payload)
