from datetime import timedelta
import json

from agents.tool_context import ToolContext
import pytest
from pydantic import ValidationError

from app.config import get_settings
from app.contracts.trips import ToolResult, utcnow
from app.domain.evidence_requirements import OpeningHoursEvidence
from app.domain.reservation import ReservationRuleEvidence
from app.tools.field_review import OpeningClaim,ReservationClaim,UnknownField,submit_research_fields


def test_typed_claims_reject_real_probe_parameter_errors():
    with pytest.raises(ValidationError):
        OpeningClaim(place_id="p0",source_url="https://example.gov.cn/a",quote="西湖全年全天免费开放。",
            value={"always_open":True},supporting_quotes=["重复原文。"])
    with pytest.raises(ValidationError):
        ReservationClaim(place_id="p0",source_url="https://example.gov.cn/a",quote="西湖无需预约即可游览。",
            value={"evidence_type":"required","scope":"general"})
    with pytest.raises(ValidationError):
        OpeningClaim(place_id="p0",source_url="https://example.gov.cn/a",quote="",value="UNKNOWN")


async def test_typed_submission_certifies_real_original_fields_and_records_unknown_separately(execution,monkeypatch):
    c,_=execution
    monkeypatch.setattr(get_settings(),"auto_trust_government_sources",True)
    now=utcnow();url="https://travel.example.gov.cn/guide"
    quote="西湖全年全天免费开放，无须预约。"
    c.save("web_extract",url,ToolResult(status="OK",source=url,observed_at=now,expires_at=now+timedelta(hours=1),
        data={"url":url,"content":quote,"content_truncated":False}))
    result=await submit_research_fields.on_invoke_tool(ToolContext(context=c,tool_name=submit_research_fields.name,tool_call_id="typed",tool_arguments="{}"),json.dumps({
        "opening_hours":[OpeningClaim(place_id="p0",source_url=url,quote=quote,value=OpeningHoursEvidence(always_open=True)).model_dump(mode="json")],
        "reservation_rules":[ReservationClaim(place_id="p0",source_url=url,quote=quote,value=ReservationRuleEvidence(required=False)).model_dump(mode="json")],
        "unknowns":[UnknownField(place_id="p1",field="opening_hours",reason="现有原文没有午餐地点营业时段").model_dump()]}))
    assert isinstance(result,dict)
    assert len(result["results"])==2
    assert all(row["status"]=="OK" and row["facts"] for row in result["results"]),result
    fields={f["field"] for row in result["results"] for f in row["facts"]}
    assert fields=={"opening_hours","reservation"}
    unknown=c.repository.observations(c.trip_id)[-1]["payload"]
    assert unknown["operation"]=="field_unknowns" and unknown["facts"]==[]


def test_field_tool_schema_has_structured_values_and_explicit_unknowns():
    schema=submit_research_fields.params_json_schema
    assert "unknowns" in schema["properties"]
    opening=schema["$defs"]["OpeningClaim"]["properties"]
    assert "supporting_quotes" not in opening
    assert opening["value"] != {"type":"string"}
