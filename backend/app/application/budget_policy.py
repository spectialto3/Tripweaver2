"""Task-sized token targets. Actual provider usage remains the source of truth."""
from dataclasses import dataclass

from ..config import get_settings


PHASES = ("discovery", "assessment", "research_correction", "verification", "planning", "repair")


@dataclass(frozen=True)
class TokenPolicy:
    total_limit: int
    phase_targets: dict[str, int]
    final_reserve: int
    manager_reserve: int
    borrowing: bool


def policy_for(context):
    settings = get_settings()
    requirements = context.requirements
    extra_days = max(0, (requirements.days or 1) - 1)
    constraints = len(requirements.hard_constraints) + int(requirements.budget is not None)
    total = min(settings.model_max_token_budget, settings.model_token_budget
                + extra_days * settings.model_additional_day_budget
                + constraints * settings.model_constraint_budget)
    # Reusing the same city/candidate pool makes growth slower than days * base.
    scale = 1 + .5 * extra_days + .05 * constraints
    targets = {phase: int(getattr(settings, "model_" + phase + "_budget") * scale) for phase in PHASES}
    return TokenPolicy(total, targets, int(settings.model_final_reserve * scale),
                       int(settings.model_manager_reserve * scale), settings.model_phase_borrowing)


def effective_token_budget(context):
    return policy_for(context).total_limit
