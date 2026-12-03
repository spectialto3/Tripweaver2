"""Real SDK loops with invalid Research output, without paid providers."""
import json

from agents import ModelResponse, Usage, set_tracing_disabled
import pytest

from app.agents.v2.context_views import discovery_receipt
from app.agents.v2.runtime import CollectionEnded, SDKRuntime
from app.application.execution import TripExecutionController
from app.application.model_budget import token_estimate
from app.config import get_settings
from app.contracts.trips import ResearchTask
from app.persistence.repository import Conflict
from tests.v2.test_research_recovery import decision
from tests.v2.test_sdk_integration import ScriptedModel


SECRET = "sk-private-invalid-output-never-log"


class BrokenAssessment(ScriptedModel):
    def __init__(self, context, plan, failures=1, *, invalid_selection=False, checkpoint=False):
        super().__init__(context, plan)
        self.failures = failures
        self.invalid_selection = invalid_selection
        self.checkpoint = checkpoint
        self.feedback = []
        self.receipts = []
        self.research_responses = 0

    async def get_response(self, system_instructions, input, *args, **kwargs):
        if "专业旅行研究 Agent" not in system_instructions:
            return await super().get_response(system_instructions, input, *args, **kwargs)
        if self.context.research_phase == "COLLECT":
            if self.checkpoint:
                self.context.record_selection(decision(self.context, gap=True).candidate_selection)
            raise CollectionEnded()
        data = json.loads(input[0]["content"] if isinstance(input, list) else input)
        if "output_feedback" in data:
            self.feedback.append(data["output_feedback"])
            assert SECRET not in json.dumps(data)
            assert data["task"]["goal"]
            assert data["research_state"]["available_index"] or data["research_state"]["selected_places"]
        self.research_responses += 1
        valid = decision(self.context)
        if self.research_responses <= self.failures:
            if self.invalid_selection:
                valid.candidate_selection.candidates[0].place_id = "not-discovered"
                text = valid.model_dump_json()
            else:
                text = '{"summary": "' + SECRET  # Actual SDK JSON parsing must fail.
        else:
            text = valid.model_dump_json()
        usage = Usage(requests=1, input_tokens=4455, output_tokens=2678) if self.research_responses == 1 else Usage(requests=1, input_tokens=10, output_tokens=10)
        return ModelResponse(output=[self.message(text)], usage=usage, response_id=None)

    def manager_response(self, input, step, tool):
        if step:
            receipt = json.loads(next(row["output"] for row in reversed(input) if row.get("type") == "function_call_output"))
            self.receipts.append(receipt)
            if receipt.get("status") == "RESEARCH_OUTPUT_INVALID":
                if receipt["retry_allowed"]:
                    return tool("research_trip", {"purpose": "discover", "instructions": ["复用资料，仅纠正报告"], "targets": []})
                return self.finish(tool, "PARTIAL", "Research 报告格式未修复，已保留查询资料。")
            if self.checkpoint:
                return self.finish(tool, "PARTIAL", "已恢复候选评估，仍有覆盖缺口。")
            if receipt.get("report_id"):
                return tool("create_or_revise_plan", {"report_ids": [receipt["report_id"]], "instructions": []})
            return self.finish(tool, "PLAN_READY", "已完成纠错与规划。")
        return super().manager_response(input, step, tool)


@pytest.mark.parametrize("invalid_selection", [False, True])
async def test_invalid_assessment_is_corrected_with_feedback_then_manager_plans(execution, invalid_selection):
    c, plan = execution
    set_tracing_disabled(True)
    model = BrokenAssessment(c, plan, invalid_selection=invalid_selection)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "COMPLETED", run
    assert run["counters"]["research_output_corrections"] == 1
    assert run["workflow_state"]["model_usage_by_phase"]["assessment"]["total_tokens"] == 7133
    assert run["workflow_state"]["model_usage_by_phase"]["research_correction"]["total_tokens"] == 20
    assert run["workflow_state"]["research_recovery"]["status"] == "CORRECTED"
    assert len(model.feedback) == 1
    expected = "selection_invalid" if invalid_selection else "json_invalid"
    assert model.feedback[0]["issues"][0]["type"] == expected
    assert SECRET not in json.dumps(c.repository.events(c.task_run_id), default=str)
    assert SECRET not in json.dumps(run["workflow_state"])
    assert c.repository.events(c.task_run_id)[-1]["payload"]["failure"] is None


@pytest.mark.parametrize("failures, expected_status", [(2, "COMPLETED"), (100, "PARTIAL")])
async def test_failed_correction_returns_to_manager_and_never_restarts_search(execution, failures, expected_status):
    c, plan = execution
    set_tracing_disabled(True)
    model = BrokenAssessment(c, plan, failures=failures)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == expected_status
    assert run["counters"]["research_output_corrections"] == 2
    assert run["counters"].get("poi_search", 0) == 0
    assert run["counters"]["research"] == 2
    assert model.research_responses == 3
    failures_seen = [receipt for receipt in model.receipts if receipt.get("status") == "RESEARCH_OUTPUT_INVALID"]
    assert failures_seen[0]["retry_allowed"] is True
    if failures > 2:
        assert failures_seen[-1]["retry_allowed"] is False
        assert run["outcome"]["summary"] == "Research 报告格式未修复，已保留查询资料。"
    assert c.repository.events(c.task_run_id)[-1]["payload"]["failure"] is None


async def test_failed_correction_restores_partial_selection_without_choosing_new_candidates(execution):
    c, plan = execution
    model = BrokenAssessment(c, plan, failures=100, checkpoint=True)
    set_tracing_disabled(True)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "PARTIAL"
    assert run["workflow_state"]["research_recovery"]["status"] == "CHECKPOINT_RESTORED"
    receipt = model.receipts[-1]
    assert receipt["report_id"]
    assert any(item["status"] == "NEEDS_MORE" for item in receipt["coverage"])
    payload = c.repository.artifact(receipt["report_id"], c.trip_id, "research")["payload"]
    assert {p["id"] for p in payload["places"]} == {"p0", "p1"}


async def test_no_correction_budget_returns_a_receipt_instead_of_uncaught_error(execution, monkeypatch):
    c, plan = execution
    monkeypatch.setattr(get_settings(), "model_research_correction_budget", 1000)
    monkeypatch.setattr(get_settings(), "model_phase_borrowing", False)
    model = BrokenAssessment(c, plan, failures=100)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    assert c.repository.run(c.task_run_id)["status"] == "PARTIAL"
    assert not model.receipts[-1]["retry_allowed"]
    assert model.research_responses == 1


async def test_lease_conflicts_are_not_treated_as_output_errors(execution):
    c, plan = execution
    class Fenced(BrokenAssessment):
        async def get_response(self, *args, **kwargs):
            raise Conflict("lease changed")
    runtime = SDKRuntime(c, None, Fenced(c, plan))
    with pytest.raises(Conflict):
        await runtime.research(ResearchTask(trip_id=c.trip_id, goal="不应纠正租约错误"))
    assert c.repository.run(c.task_run_id)["counters"].get("research_output_corrections", 0) == 0


async def test_last_delegation_can_correct_but_does_not_offer_another_delegation(execution):
    c, plan = execution
    for _ in range(3):
        c.repository.consume(c.task_run_id, c.lease, "research", 4)
    model = BrokenAssessment(c, plan, failures=100)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "PARTIAL"
    assert run["counters"]["research"] == 4
    assert run["counters"]["research_output_corrections"] == 1
    assert model.receipts[-1]["retry_allowed"] is False
    assert c.repository.events(c.task_run_id)[-1]["payload"]["failure"] is None


def test_discovery_receipt_deduplicates_candidates_without_losing_query_errors():
    places = [{"id": str(i), "name": f"游览点{i}", "address": "杭州", "category": "activity",
               "longitude": 120.1, "latitude": 30.2, "evidence_ids": [f"poi-{i}"]} for i in range(30)]
    raw = {"status": "OK", "places": places, "batch_index": places,
           "budgets": {"model_remaining_tokens": 90000}, "available_total": 43,
           "results": [{"query": "午餐", "status": "ERROR", "provider_code": "10003"}],
           "view_truncated": True, "more_candidates_tool": "list_research_candidates"}
    compact = discovery_receipt(json.dumps(raw, ensure_ascii=False))
    view = json.loads(compact)
    assert [p["id"] for p in view["places"]] == [p["id"] for p in places]
    assert all("latitude" in p and "longitude" in p for p in view["places"])
    assert view["results"] == raw["results"] and view["view_truncated"]
    assert token_estimate(compact) < token_estimate(raw) * .6
