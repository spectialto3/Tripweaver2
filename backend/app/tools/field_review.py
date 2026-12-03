"""Typed public-field submission; unknown is data, never a fabricated claim."""
from typing import Literal

from agents import RunContextWrapper, function_tool
from pydantic import Field

from ..contracts.trips import Contract, ToolResult, utcnow
from ..domain.evidence_requirements import OpeningHoursEvidence
from ..domain.reservation import ReservationRuleEvidence
from .presenters import bound_model_result
from .travel import RunContext, verify_public_fact_impl


class OpeningClaim(Contract):
    place_id: str
    source_url: str
    quote: str = Field(min_length=8, max_length=1200)
    value: OpeningHoursEvidence


class ReservationClaim(Contract):
    place_id: str
    source_url: str
    quote: str = Field(min_length=6, max_length=1200)
    value: ReservationRuleEvidence
    supporting_quotes: list[str] = Field(default_factory=list, max_length=3)


class UnknownField(Contract):
    place_id: str
    field: Literal["opening_hours", "reservation", "cost", "dietary", "accessibility", "walking_distance"]
    reason: str = Field(min_length=1, max_length=500)


class FieldSubmission(Contract):
    """Match the tool arguments so SDK-erased validation causes remain explainable."""
    opening_hours: list[OpeningClaim]
    reservation_rules: list[ReservationClaim]
    unknowns: list[UnknownField]


@function_tool(failure_error_function=None)
async def submit_research_fields(ctx: RunContextWrapper[RunContext], opening_hours: list[OpeningClaim],
                                 reservation_rules: list[ReservationClaim], unknowns: list[UnknownField]) -> dict:
    """Submit typed operating hours and reservation rules from trusted original bodies. Submit unsupported fields in unknowns; never use an empty quote or UNKNOWN as a fact value. No supplemental quotes for hours. At most eight claims and sixteen unknowns."""
    c = ctx.context
    c.check()
    if len(opening_hours) + len(reservation_rules) > 8 or len(unknowns) > 16:
        return {"status":"UNKNOWN","provider_code":"FIELD_BATCH_LIMIT","error":"一次最多8条声明、16个未知字段。"}
    results=[]
    for field, claims in (("opening_hours",opening_hours),("reservation",reservation_rules)):
        for claim in claims:
            result=await verify_public_fact_impl(c,claim.place_id,claim.source_url,field,claim.quote,
                claim.value.model_dump_json(),claim.supporting_quotes if isinstance(claim,ReservationClaim) else None)
            results.append({"place_id":claim.place_id,"field":field,**result})
    if unknowns:
        now=utcnow()
        rows=[item.model_dump() for item in unknowns if item.place_id in c.places()]
        c.save("field_unknowns",rows,ToolResult(status="UNKNOWN",source="internal://field-review",observed_at=now,
            expires_at=now,data={"fields":rows,"model_note_is_evidence":False}))
    return bound_model_result({"status":"OK" if results and all(x["status"]=="OK" for x in results) and not unknowns else "UNKNOWN",
        "results":results,"unknowns":[item.model_dump() for item in unknowns],"facts_are_checked_by_program":True})
