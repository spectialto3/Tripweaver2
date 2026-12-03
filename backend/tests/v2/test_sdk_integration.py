"""Run the real Agents SDK tool loop with a deterministic in-process model."""
import json
from collections import defaultdict

import pytest
from agents import ModelResponse, Usage, set_tracing_disabled
from agents.models.interface import Model
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText

from app.agents.v2.runtime import SDKRuntime
from app.application.execution import TripExecutionController
from app.contracts.trips import CandidateChoice, CandidateCoverage, ResearchSelection, ToolResult, utcnow


class ScriptedModel(Model):
    def __init__(self, context, plan):
        self.context, self.plan = context, plan
        self.calls = defaultdict(int)
        self.manager_calls = []

    def manager_response(self, input, step, tool):
        if step == 0:
            name = "research_trip"
            self.manager_calls.append(name)
            return tool(name, {"purpose": "discover", "instructions": []})
        receipt = next(item["output"] for item in reversed(input)
                       if isinstance(item, dict) and item.get("type") == "function_call_output")
        receipt = json.loads(receipt)
        if step == 1:
            report_id = receipt.get("report_id") or receipt.get("artifact_id")
            if not report_id:
                return self.finish(tool, "PARTIAL", "没有可用的研究报告。")
            name = "create_or_revise_plan"
            self.manager_calls.append(name)
            return tool(name, {"report_ids": [report_id], "instructions": []})
        status = "PLAN_READY" if receipt.get("best_deliverable_id") else "PARTIAL"
        return self.finish(tool, status, "已核对候选和草案。")

    def finish(self, tool, status, summary):
        self.manager_calls.append("finish_trip")
        return tool("finish_trip", {"status": status, "summary": summary, "questions": []})

    async def get_response(self, system_instructions, input, *args, **kwargs):
        c = self.context
        role = "manager" if "唯一的 Manager" in system_instructions else "research" if "专业旅行研究 Agent" in system_instructions else "planning"
        step = self.calls[role]
        self.calls[role] += 1
        def tool(name, data):
            return ResponseFunctionToolCall(type="function_call", name=name, arguments=json.dumps(data), call_id=f"{role}-{step}")
        if role == "manager":
            output = self.manager_response(input, step, tool)
        elif role == "research" and step == 0:
            output = tool("search_pois", {"requests": [{"query": "西湖", "purpose": "activity"}]})
        elif role == "research":
            from app.contracts.trips import ResearchDecision
            selection = ResearchSelection(candidates=[CandidateChoice(place_id=p.id, reason="覆盖该测试行程的必要活动") for p in c.places().values()],
                                          coverage=[CandidateCoverage(category=role, status="SUFFICIENT", reason="已找到本场景适用候选") for role in ("activity", "meal", "hotel")],
                                          rationale="根据该行程的实际需要选择，不使用固定类别配额")
            report = ResearchDecision(goal="研究杭州", summary="已研究真实地点", missing_facts=[], candidate_selection=selection)
            output = self.research_message(report)
        elif role == "planning":
            self.plan.report_ids = [c.repository.artifacts(c.trip_id, "research")[-1]["id"]]
            from app.contracts.agent_io import PlanningDecision
            output = self.message(PlanningDecision(title=self.plan.title, days=self.plan.days, missing_facts=self.plan.missing_facts).model_dump_json())
        return ModelResponse(output=[output], usage=Usage(requests=1, input_tokens=10, output_tokens=10), response_id=None)

    @staticmethod
    def message(text):
        return ResponseOutputMessage(id="message", type="message", role="assistant", status="completed",
                                     content=[ResponseOutputText(type="output_text", text=text, annotations=[])])

    def research_message(self, decision):
        if self.context.research_phase == "COLLECT":
            from app.contracts.agent_io import DiscoveryDecision
            decision = DiscoveryDecision(**decision.model_dump(include={"summary", "candidate_selection", "missing_facts"}))
        return self.message(decision.model_dump_json())

    async def stream_response(self, *args, **kwargs):
        raise NotImplementedError
        yield


class Gaode:
    async def search(self, city, query, purpose="activity"):
        now = utcnow()
        return ToolResult(status="OK", data={"pois": [{"id": "p0", "name": "西湖", "location": "120.1,30.2", "address": "杭州", "type": "景点"}]},
                          source="https://restapi.amap.com/v3/place/text", observed_at=now, expires_at=now.replace(year=now.year + 1))

    async def route(self, origin, destination, mode, city):
        now = utcnow()
        paths = "transits" if mode == "transit" else "paths"
        return ToolResult(status="OK", data={"route": {paths: [{"duration": 1800, "distance": 2000}]}},
                          source="https://restapi.amap.com/v5/direction", observed_at=now, expires_at=now.replace(year=now.year + 1))


async def test_real_sdk_manager_specialists_and_publication(execution):
    c, plan = execution
    c.gaode = Gaode()
    set_tracing_disabled(True)

    class PlanningWithRoutes(ScriptedModel):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            if "专业行程规划 Agent" in system_instructions:
                if self.calls["planning"] == 0:
                    self.calls["planning"] += 1
                    output = ResponseFunctionToolCall(type="function_call", name="compare_routes", call_id="compare",
                        arguments=json.dumps({"requests": [{"from_place_id": "p1", "to_place_id": "p0",
                            "mode": "transit", "on": str(c.requirements.start_date)}]}))
                    return ModelResponse(output=[output], usage=Usage(requests=1, input_tokens=10, output_tokens=10), response_id=None)
                receipt = json.loads(next(row["output"] for row in input if row.get("type") == "function_call_output"))
                reverse = receipt["routes"][0]
                assert reverse["minutes"] == 30
                assert c.evidence()[reverse["evidence_id"]].entity_id == "p1:p0:transit"
            return await super().get_response(system_instructions, input, *args, **kwargs)

    model = PlanningWithRoutes(c, plan)
    runtime = SDKRuntime(c, None, model)
    from app.application.planning_workflow import prepare_run_context
    controller = TripExecutionController(c, runtime)
    outcome = await runtime.run_manager(controller, prepare_run_context(c))
    controller.finish_manager(outcome)
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "COMPLETED", run
    assert model.manager_calls == ["research_trip", "create_or_revise_plan", "finish_trip"]
    assert run["counters"]["model_input_tokens"] == run["counters"]["model_output_tokens"] == 70
    assert model.calls == {"research": 2, "planning": 2, "manager": 3}
    usage = run["workflow_state"]["model_usage_by_phase"]
    assert {phase: row["total_tokens"] for phase, row in usage.items()} == {"discovery": 40, "planning": 40, "manager": 60}
    spans = [e["payload"] for e in c.repository.events(c.task_run_id) if e["type"] == "execution_span"]
    assert {p["agent"] for p in spans} == {"Research", "Planning", "Manager"}
    assert len([p for p in spans if p["kind"] == "model" and p["state"] == "COMPLETED"]) == 7
    assert all("input" not in p and "arguments" not in p for p in spans)
    finished = next(e["payload"] for e in c.repository.events(c.task_run_id) if e["type"] == "finished")
    assert finished["failure"] is None
    assert finished["outcome"]["plan_id"] == run["workflow_state"]["best_deliverable"]["artifact_id"]
    assert finished["outcome"]["summary"] == "已核对候选和草案。"


async def test_manager_autonomously_reworks_twice_and_keeps_first_safe_draft(execution):
    c, plan = execution
    c.gaode = Gaode()
    set_tracing_disabled(True)

    class ReworkingManager(ScriptedModel):
        def manager_response(self, input, step, tool):
            if step < 2:
                return super().manager_response(input, step, tool)
            if step < 4:
                self.manager_calls.append("create_or_revise_plan")
                return tool("create_or_revise_plan", {"report_ids": [], "instructions": [f"改善动线第 {step - 1} 次"]})
            return self.finish(tool, "PLAN_READY", "后续两稿未达要求，保留原稿。")

        async def get_response(self, system_instructions, input, *args, **kwargs):
            if "专业行程规划 Agent" in system_instructions and self.calls["planning"] >= 1:
                from app.contracts.agent_io import PlanningDecision
                self.calls["planning"] += 1
                broken = self.plan.model_copy(deep=True)
                broken.days[0].activities = [a for a in broken.days[0].activities if a.kind != "meal"]
                broken.days[0].routes = []
                output = self.message(PlanningDecision(title="缺午餐的失败返工", days=broken.days).model_dump_json())
                return ModelResponse(output=[output], usage=Usage(requests=1, input_tokens=10, output_tokens=10), response_id=None)
            return await super().get_response(system_instructions, input, *args, **kwargs)

    model = ReworkingManager(c, plan)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    run = c.repository.run(c.task_run_id)
    drafts = c.repository.artifacts(c.trip_id, "plan")
    assert model.manager_calls == ["research_trip", "create_or_revise_plan", "create_or_revise_plan", "create_or_revise_plan", "finish_trip"]
    assert len(drafts) == 3 and run["status"] == "COMPLETED"
    assert run["artifact_id"] == drafts[0]["id"]
    assert not run["workflow_state"]["latest_plan"]["eligible"]
    assert len(run["workflow_state"]["refinement"]["history"]) == 2
    assert run["outcome"]["summary"] == "后续两稿未达要求，保留原稿。"


@pytest.mark.parametrize("malformed", [False, True])
async def test_manager_can_correct_rejected_finish_tool(execution, malformed):
    c, plan = execution

    class CorrectedFinish(ScriptedModel):
        def manager_response(self, input, step, tool):
            if step == 0:
                result = self.finish(tool, "PLAN_READY", "错误地声称已交付。")
                if malformed:
                    result.arguments = "{"
                return result
            receipt = json.loads(next(item["output"] for item in reversed(input)
                                      if isinstance(item, dict) and item.get("type") == "function_call_output"))
            if malformed:
                assert receipt["provider_code"] == "INVALID_TOOL_ARGUMENTS"
            else:
                assert receipt["status"] == "FINISH_REJECTED"
            return tool("finish_trip", {"status": "ASK_USER", "summary": "需要确认。", "questions": ["从哪里出发？"]})

    set_tracing_disabled(True)
    model = CorrectedFinish(c, plan)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "WAITING_USER"
    assert run["outcome"]["questions"] == ["从哪里出发？"]
    assert model.calls == {"manager": 2}


async def test_manager_plain_text_remains_a_diagnostic_and_keeps_saved_plan(execution):
    c, plan = execution
    c.gaode = Gaode()

    class PlainTextFinish(ScriptedModel):
        def manager_response(self, input, step, tool):
            if step >= 2:
                return self.message("规划已完成。")
            return super().manager_response(input, step, tool)

    set_tracing_disabled(True)
    await TripExecutionController(c, SDKRuntime(c, None, PlainTextFinish(c, plan))).execute()
    run = c.repository.run(c.task_run_id)
    events = c.repository.events(c.task_run_id)
    finished = next(e["payload"] for e in events if e["type"] == "finished")
    assert run["status"] == "COMPLETED"
    assert finished["failure"] is not None
    assert any(e["type"] == "manager_closure_rejected" for e in events)
    assert all(e["type"] != "model_output_error" for e in events)


async def test_manager_auto_corrects_text_then_finishes_without_repeating_specialists(execution):
    c, plan = execution
    c.gaode = Gaode()

    class CorrectedText(ScriptedModel):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            if "唯一的 Manager" in system_instructions:
                settings = kwargs.get("model_settings") or args[0]
                assert settings.tool_choice == "auto"
                assert settings.reasoning.effort == "high"
            return await super().get_response(system_instructions, input, *args, **kwargs)

        def manager_response(self, input, step, tool):
            if step == 2:
                return self.message('{"status":"PLAN_READY","summary":"普通JSON不应被接受"}')
            if step == 3:
                data = json.loads(input[0]["content"])
                assert data["manager_tool_feedback"]["code"] == "FINISH_TOOL_REQUIRED"
                assert data["trip_state"]["best_deliverable"]
                return self.finish(tool, "PLAN_READY", "通过工具正式交付。")
            return super().manager_response(input, step, tool)

    set_tracing_disabled(True)
    model = CorrectedText(c, plan)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "COMPLETED"
    assert run["outcome"]["summary"] == "通过工具正式交付。"
    assert model.manager_calls == ["research_trip", "create_or_revise_plan", "finish_trip"]
    assert model.calls["manager"] == 4
    assert len(c.repository.artifacts(c.trip_id, "plan")) == 1


async def test_manager_text_correction_cannot_reset_total_turn_limit(execution):
    from agents.exceptions import ModelBehaviorError
    from app.application.planning_workflow import prepare_run_context
    c, plan = execution

    class OnlyText(ScriptedModel):
        def manager_response(self, input, step, tool):
            return self.message("还没调用工具。")

    model = OnlyText(c, plan)
    runtime = SDKRuntime(c, None, model)
    runtime.manager_max_turns = 2
    with pytest.raises(ModelBehaviorError, match="finish_trip"):
        await runtime.run_manager(TripExecutionController(c, runtime), prepare_run_context(c))
    assert model.calls["manager"] == 2
    assert not c.repository.artifacts(c.trip_id, "plan")


async def test_final_decision_rejects_unknown_place_then_accepts_corrected_choice(execution):
    c, plan = execution
    class Gaode:
        async def search(self, *args):
            now = utcnow()
            return ToolResult(status="OK", data={"pois": []}, source="https://restapi.amap.com/v3/place/text",
                              observed_at=now, expires_at=now.replace(year=now.year + 1))
    class DriftingModel(ScriptedModel):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            result = await super().get_response(system_instructions, input, *args, **kwargs)
            if "专业旅行研究 Agent" in system_instructions and self.calls["research"] == 2:
                report = json.loads(result.output[0].content[0].text)
                report["candidate_selection"]["candidates"][0]["place_id"] = "invented-poi"
                result.output = [self.message(json.dumps(report))]
            return result
    c.gaode = Gaode()
    set_tracing_disabled(True)
    model = DriftingModel(c, plan)
    await TripExecutionController(c, SDKRuntime(c, None, model)).execute()
    run = c.repository.run(c.task_run_id)
    assert run["status"] == "COMPLETED"
    assert run["counters"]["research_output_corrections"] == 1
    assert model.calls["planning"] == 1
    for report in c.repository.artifacts(c.trip_id, "research"):
        assert "invented-poi" not in {place["id"] for place in report["payload"]["places"]}
