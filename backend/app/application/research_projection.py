"""Request-local current research projection, invalidated by observation writes."""
from ..contracts.trips import Fact, Place
from ..domain.research import observation_candidates, progress_view


class ResearchProjection:
    def __init__(self, context):
        self.context = context
        self._history = None

    def invalidate(self):
        self._history = None

    def observations(self):
        if self._history is None:
            c = self.context
            self._history = c.repository.observations(c.trip_id, requirements=c.requirements)
        return self._history

    def facts(self):
        return {f["id"]: Fact.model_validate(f) for o in self.observations() for f in o["payload"].get("facts", [])}

    def places(self):
        return {p["id"]: Place.model_validate(p) for o in self.observations() for p in o["payload"].get("places", [])}

    def pool(self, extra=None):
        c = self.context
        rows = self.observations()
        if extra:
            rows = [*rows, {"payload": extra, "run_id": c.task_run_id}]
        return observation_candidates(c.requirements, rows, run_id=c.task_run_id)

    def state(self):
        from .research_context import build_research_context
        return build_research_context(self.context)
