"""Bounded field retries preserve facts and expose real no-claim reasons."""
from datetime import timedelta
import json

from agents import ModelResponse, Usage, function_tool, set_tracing_disabled
from openai.types.responses import ResponseFunctionToolCall
import pytest

from app.agents.v2.runtime import SDKRuntime
from app.contracts.trips import ResearchTask, ToolResult, utcnow
from app.tools.travel import PublicFactClaim
from tests.v2.test_sdk_integration import ScriptedModel


def prepare(c):
    now = utcnow()
    c.save("web_extract", "https://travel.example.gov.cn/source", ToolResult(status="OK",
        source="https://travel.example.gov.cn/source", observed_at=now, expires_at=now + timedelta(hours=1),
        data={"url":"https://travel.example.gov.cn/source", "content":"西湖每日09:00至18:00开放。", "content_truncated":False}))
    c.research_phase = "VERIFY"
    set_tracing_disabled(True)


def response(output):
    return ModelResponse(output=[output], usage=Usage(requests=1,input_tokens=100,output_tokens=50),response_id=None)


async def test_only_invalid_parameters_retry_once_without_repeating_success(execution):
    c, plan = execution
    prepare(c)
    submitted=[]
    @function_tool(failure_error_function=None)
    async def verify_public_facts(claims:list[PublicFactClaim])->dict:
        for claim in claims:
            submitted.append((claim.place_id, bool(claim.supporting_quotes)))
            now=utcnow()
            bad=bool(claim.supporting_quotes)
            result=ToolResult(status="UNKNOWN" if bad else "OK",source=claim.source_url,observed_at=now,
                expires_at=now if bad else now+timedelta(hours=1),provider_code="INVALID_CLAIM_INPUT" if bad else None,
                data={"claim":{"entity_id":claim.place_id,"field":claim.field},"parameter_issues":["SUPPORTING_QUOTES_FOR_NON_RESERVATION"] if bad else []})
            fact=c.evidence()["baseline-hours-"+claim.place_id[-1]].model_copy(update={"id":"corrected-"+claim.place_id})
            c.save("verify_public_fact",[claim.place_id,len(submitted)],result,[] if bad else [fact])
        return {"status":"UNKNOWN" if any(x.supporting_quotes for x in claims) else "OK"}
    class Model(ScriptedModel):
        async def get_response(self,system_instructions,input,*args,**kwargs):
            step=self.calls["review"];self.calls["review"]+=1
            base={"source_url":"https://travel.example.gov.cn/source","field":"opening_hours","quote":"西湖每日09:00至18:00开放。","value":"{}","supporting_quotes":None}
            if step:
                payload=json.loads(input[0]["content"])
                assert [x["entity_id"] for x in payload["field_review_feedback"]["targets"]]==["p1"]
            claims=[base|{"place_id":"p1"}] if step else [base|{"place_id":"p0"},base|{"place_id":"p1","supporting_quotes":["第二条原文不适用于营业。"]}]
            return response(ResponseFunctionToolCall(type="function_call",name="verify_public_facts",arguments=json.dumps({"claims":claims}),call_id=str(step)))
    model=Model(c,plan);runtime=SDKRuntime(c,None,model);runtime.fact_reviewer.tools=[verify_public_facts]
    result=await runtime.review_facts(ResearchTask(trip_id=c.trip_id,goal="核验已有正文"))
    assert model.calls["review"]==2
    assert submitted==[("p0",False),("p1",True),("p1",False)]
    assert result["verified_claims"]==1 and result["attempt"]==2
    assert getattr(c,"field_review_feedback",None) is None


async def test_plain_unknown_is_recorded_without_blind_retry(execution):
    c,plan=execution;prepare(c)
    class Model(ScriptedModel):
        async def get_response(self,*args,**kwargs):
            self.calls["review"]+=1
            return response(self.message("UNKNOWN：正文只是交通管理目录，没有该地点营业时间。"))
    model=Model(c,plan);runtime=SDKRuntime(c,None,model)
    result=await runtime.review_facts(ResearchTask(trip_id=c.trip_id,goal="核验已有正文"))
    assert model.calls["review"]==1 and result["status"]=="NO_SUPPORTED_CLAIMS"
    row=c.repository.observations(c.trip_id)[-1]["payload"]
    assert row["operation"]=="field_review" and row["facts"]==[]
    assert row["data"]["model_note_is_evidence"] is False
    assert "交通管理目录" in row["data"]["model_note"]


async def test_retry_tool_refuses_successful_or_unrelated_fields(execution):
    c,_=execution
    calls=[]
    @function_tool(failure_error_function=None)
    async def verify_public_facts(claims:list[PublicFactClaim])->dict:
        calls.append(claims)
        return {"status":"OK"}
    guarded=SDKRuntime.review_retry_tool(verify_public_facts,[{"entity_id":"p1","field":"opening_hours"}])
    result=await guarded.on_invoke_tool(None,json.dumps({"claims":[{"place_id":"p0","field":"opening_hours"}]}))
    assert result["provider_code"]=="REVIEW_RETRY_SCOPE" and calls==[]
