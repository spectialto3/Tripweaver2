"""Return expected decision failures to Manager without hiding system errors."""
from agents.exceptions import ModelBehaviorError
from pydantic import ValidationError

from ...application.plan_assembler import PlanAssemblyError
from ...persistence.repository import BudgetExceeded, Conflict


class PlanningOutputRejected(Exception):
    def __init__(self, feedback):
        super().__init__("Planning 的限次纠正未通过，请 Manager 根据反馈决定下一步")
        self.feedback = feedback


def decision_error(error):
    chain, seen = [], set()
    while error is not None and id(error) not in seen and len(chain) < 8:
        seen.add(id(error))
        chain.append(error)
        error = error.__cause__ or error.__context__
    if any(isinstance(item, (BudgetExceeded, Conflict, TimeoutError)) for item in chain):
        return None
    return next((item for item in chain if isinstance(item, (PlanAssemblyError, ModelBehaviorError, ValidationError))), None)
