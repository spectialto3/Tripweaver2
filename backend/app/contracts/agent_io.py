"""LLM decisions exclude authoritative request, version and repair boundaries."""
from typing import Literal

from pydantic import Field

from .trips import Contract, EvidenceGap, PlanDay, ResearchSelection


class DiscoveryDecision(Contract):
    """Candidate selection only; the application retains the original task goal."""

    summary: str
    candidate_selection: ResearchSelection
    missing_facts: list[str] = Field(default_factory=list)


class PlanningDecision(Contract):
    title: str
    days: list[PlanDay]
    missing_facts: list[str] = Field(default_factory=list)
    gaps: list[EvidenceGap] = Field(default_factory=list)


class ManagerReview(Contract):
    """Manager accepts a draft or gives the next responsible agent a task."""

    action: Literal["DELIVER", "REVISE_PLAN", "RESEARCH"]
    summary: str = Field(min_length=1, max_length=1000)
    instructions: list[str] = Field(default_factory=list, max_length=8)
    research_purpose: Literal["discover", "verify"] = "discover"
