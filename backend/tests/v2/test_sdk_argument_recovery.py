"""Malformed model tool JSON is recoverable twice, without leaking its input."""
import ast
import json

from agents import ModelResponse, Usage, function_tool, set_tracing_disabled
from agents.tool_context import ToolContext
from openai.types.responses import ResponseFunctionToolCall
import pytest

from app.agents.v2.runtime import SDKRuntime, recover_tool_arguments
from app.application.execution import TripExecutionController
from tests.v2.test_research_recovery import decision
from tests.v2.test_sdk_integration import ScriptedModel


SECRET = "sk-do-not-persist-tool-arguments-secret"


def last_output(items):
    raw = next(row["output"] for row in reversed(items) if isinstance(row, dict) and row.get("type") == "function_call_output")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return ast.literal_eval(raw)


class ArgumentModel(ScriptedModel):
    def __init__(self, context, plan, *, keep_failing=False, parallel_valid=False):
        super().__init__(context, plan)
        self.keep_failing = keep_failing
        self.received_errors = []
        self.parallel_valid = parallel_valid
        self.sibling_result = None

    async def get_response(self, system_instructions, input, *args, **kwargs):
        if "专业旅行研究 Agent" not in system_instructions:
            return await super().get_response(system_instructions, input, *args, **kwargs)
        step = self.calls["research"]
        self.calls["research"] += 1
        if step > 0:
            previous = last_output(input)
            if self.parallel_valid and step == 1:
                raw_sibling = next(row["output"] for row in input if isinstance(row, dict)
                                   and row.get("type") == "function_call_output" and row.get("call_id") == "parallel-valid")
                try:
                    self.sibling_result = json.loads(raw_sibling)
                except json.JSONDecodeError:
                    self.sibling_result = ast.literal_eval(raw_sibling)
                assert self.sibling_result["status"] == "OK" and self.sibling_result["place_ids"]
                snapshot = json.loads(input[0]["content"])["research_state"]
                from app.application.discovery_context import index_places
                visible_ids = {place["id"] for place in [*snapshot["selected_places"], *index_places(snapshot["available_index"])]}
                assert set(self.sibling_result["place_ids"]) <= visible_ids
            if self.keep_failing or step == 1:
                self.received_errors.append(previous)
                assert previous["status"] == "UNKNOWN"
                assert previous["provider_code"] == "INVALID_TOOL_ARGUMENTS"
                assert "selection" in previous["required_fields"]
                assert SECRET not in json.dumps(previous)
        if self.keep_failing or step == 0:
            # Two concatenated JSON values reproduce the observed SDK parser
            # failure. The secret is input data that must not enter diagnostics.
            raw = json.dumps({"selection": decision(self.context).candidate_selection.model_dump(mode="json")}) + json.dumps({"secret": SECRET})
            output = ResponseFunctionToolCall(type="function_call", name="set_research_candidates", arguments=raw,
                                              call_id=f"malformed-{step}")
        elif step == 1:
            output = ResponseFunctionToolCall(type="function_call", name="set_research_candidates",
                                              arguments=json.dumps({"selection": decision(self.context).candidate_selection.model_dump(mode="json")}),
                                              call_id="corrected-call")
        else:
            output = self.research_message(decision(self.context))
        outputs = [output]
        if self.parallel_valid and step == 0:
            outputs.insert(0, ResponseFunctionToolCall(type="function_call", name="list_research_candidates",
                                                      arguments=json.dumps({"category": "all", "offset": 0, "limit": 3}),
                                                      call_id="parallel-valid"))
        return ModelResponse(output=outputs, usage=Usage(requests=1, input_tokens=10, output_tokens=10), response_id=None)


@pytest.mark.parametrize("parallel_valid", [False, True])
async def test_real_sdk_corrects_one_malformed_call_then_research_and_planning_complete(execution, parallel_valid):
    c, plan = execution
    set_tracing_disabled(True)
    model = ArgumentModel(c, plan, parallel_valid=parallel_valid)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "COMPLETED", run
    assert run["counters"]["tool_argument_errors"] == 1
    assert model.calls["research"] == 3 and model.calls["planning"] > 0
    assert len(model.received_errors) == 1
    if parallel_valid:
        assert model.sibling_result is not None
    assert c.repository.versions(c.trip_id)
    events = c.repository.events(c.task_run_id)
    diagnostics = [row for row in events if row["type"] == "tool_argument_error"]
    assert [row["payload"] for row in diagnostics] == [{"tool": "set_research_candidates"}]
    assert SECRET not in json.dumps(events, default=str)
    assert SECRET not in json.dumps(model.received_errors)
    assert SECRET not in json.dumps(c.repository.artifacts(c.trip_id), default=str)


async def test_real_sdk_third_malformed_call_stops_after_two_safe_feedbacks(execution):
    c, plan = execution
    set_tracing_disabled(True)
    model = ArgumentModel(c, plan, keep_failing=True)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "PARTIAL"
    assert run["counters"]["tool_argument_errors"] == 2
    assert model.calls["research"] == 3 and model.calls["planning"] == 0
    assert len(model.received_errors) == 2
    assert not c.repository.versions(c.trip_id)
    events = c.repository.events(c.task_run_id)
    assert len([row for row in events if row["type"] == "tool_argument_error"]) == 2
    assert SECRET not in json.dumps(events, default=str)
    assert SECRET not in json.dumps(model.received_errors)
    assert SECRET not in (run["error"] or "")


async def test_argument_recovery_does_not_mask_unrelated_application_errors(execution):
    c, _ = execution

    @function_tool(failure_error_function=None)
    async def fail_after_valid_arguments() -> str:
        raise RuntimeError("application failed")

    guarded = recover_tool_arguments(fail_after_valid_arguments, c)
    tool_context = ToolContext(context=c, tool_name=guarded.name, tool_call_id="valid-but-failed", tool_arguments="{}")
    with pytest.raises(RuntimeError, match="application failed"):
        await guarded.on_invoke_tool(tool_context, "{}")
    assert c.repository.run(c.task_run_id)["counters"].get("tool_argument_errors", 0) == 0
