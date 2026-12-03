"""Local SDK telemetry without prompts, tool arguments, URLs or credentials."""
import time

from agents import RunHooks

from ...contracts.trips import uid
from ...config import get_settings
from ...persistence.repository import BudgetExceeded
from ...application.model_budget import request_phase
from ...application.budget_policy import effective_token_budget


class LocalRunHooks(RunHooks):
    def __init__(self, context):
        self.context = context
        self.pending = {}

    def emit(self, payload):
        c = self.context
        c.repository.telemetry(c.task_run_id, c.lease, "execution_span", payload)

    def start(self, kind, agent, name, call_id=""):
        key = (kind, agent.name, name, call_id)
        # Model calls are serial in one run. Never overwrite an unfinished
        # attempt when a recovery starts another call with the same name.
        if key in self.pending:
            self.end(key, "STOPPED")
        span_id = uid()
        self.pending[key] = (span_id, time.monotonic())
        self.emit({"span_id": span_id, "kind": kind, "agent": agent.name, "name": name, "state": "STARTED"})
        return span_id

    def end(self, key, state="COMPLETED", usage=None, *, expected_span_id=None):
        pending = self.pending.get(key)
        if pending and expected_span_id is not None and pending[0] != expected_span_id:
            return  # An old provider callback cannot close the next attempt.
        if pending:
            self.pending.pop(key)
            span_id, started = pending
            active = getattr(self.context, "model_request_span", None)
            if active and active["span_id"] == span_id:
                self.context.model_request_span = None
            payload = {"span_id": span_id, "kind": key[0], "agent": key[1], "name": key[2], "state": state,
                       "elapsed_ms": round((time.monotonic() - started) * 1000)}
            if usage is not None and getattr(usage, "requests", 1):
                payload["usage"] = {"requests": getattr(usage, "requests", 1),
                                    "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
                                    "cached_tokens": getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", 0) or 0,
                                    "reasoning_tokens": getattr(getattr(usage, "output_tokens_details", None), "reasoning_tokens", 0) or 0}
            self.emit(payload)

    def abort(self, state, agent=None):
        for key in list(self.pending):
            if agent is None or key[1] == agent:
                self.end(key, state)

    async def on_llm_start(self, context, agent, system_prompt, input_items):
        self.context.active_model_phase = getattr(self.context, "agent_phases", {}).get(id(agent))
        self.context.model_phase = request_phase(self.context, system_prompt)
        counters = self.context.repository.run(self.context.task_run_id)["counters"]
        if counters.get("model_input_tokens", 0) + counters.get("model_output_tokens", 0) >= effective_token_budget(self.context):
            raise BudgetExceeded("模型 token 预算已耗尽")
        key = ("model", agent.name, "response", "")
        span_id = self.start("model", agent, "response")
        # SDK hooks run in child tasks. Store the callback on the run context
        # rather than a ContextVar, so the provider can close a rejected result
        # before on_llm_end would normally run. It only changes span telemetry.
        self.context.model_request_span = {
            "span_id": span_id,
            "finish": lambda state, usage=None: self.end(key, state, usage, expected_span_id=span_id),
        }

    async def on_llm_end(self, context, agent, response):
        self.end(("model", agent.name, "response", ""), usage=response.usage)
        if response.usage.requests:
            c = self.context
            c.repository.record_model_usage(c.task_run_id, c.lease, response.usage.input_tokens, response.usage.output_tokens,
                                            effective_token_budget(c), phase=getattr(c, "model_phase", "repair"),
                                            cached_tokens=getattr(response.usage.input_tokens_details, "cached_tokens", 0),
                                            reasoning_tokens=getattr(response.usage.output_tokens_details, "reasoning_tokens", 0),
                                            enforce_limit=False)

    async def on_tool_start(self, context, agent, tool):
        self.start("tool", agent, tool.name, getattr(context, "tool_call_id", ""))

    async def on_tool_end(self, context, agent, tool, result):
        self.end(("tool", agent.name, tool.name, getattr(context, "tool_call_id", "")))
