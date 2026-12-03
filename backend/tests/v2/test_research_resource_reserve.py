"""Collection yields resources for assessment; cached originals remain evidence."""
from datetime import timedelta
import json

from agents import ModelResponse, Usage, set_tracing_disabled
import httpx
import pytest

from app.agents.v2.runtime import SDKRuntime
from app.config import get_settings
from app.contracts.trips import ResearchTask, ToolResult, utcnow
from app.persistence.models import TaskRun
from app.tools.travel import RunContext, verify_public_fact_impl
from app.tools.web_research import cached_source, read_source_pages, search_official_pages, web_adapter
from tests.v2.test_research_recovery import decision
from tests.v2.test_sdk_integration import ScriptedModel
from tests.v2.test_web_research import OFFICIAL, Retrieval, invoke


@pytest.mark.parametrize("used,expected_phase", [(1000, "COLLECT"), (18500, "ASSESS")])
async def test_collection_soft_limit_yields_to_real_sdk_assessment_without_aborting(execution, monkeypatch, used, expected_phase):
    c, plan = execution
    monkeypatch.setattr(get_settings(), "model_token_budget", 100000)
    monkeypatch.setattr(get_settings(), "model_discovery_budget", 20000)
    monkeypatch.setattr(get_settings(), "model_phase_borrowing", False)
    c.repository.record_model_usage(c.task_run_id, c.lease, used, 0, 100000, phase="discovery")
    phases = []

    class AssessmentModel(ScriptedModel):
        async def get_response(self, *args, **kwargs):
            phases.append(c.research_phase)
            return ModelResponse(output=[self.research_message(decision(c))],
                                 usage=Usage(requests=1, input_tokens=20, output_tokens=10), response_id=None)

    set_tracing_disabled(True)
    runtime = SDKRuntime(c, None, AssessmentModel(c, plan))
    ref = await runtime.research(ResearchTask(trip_id=c.trip_id, goal="提交现有候选评估"))
    assert ref is not None
    assert phases == [expected_phase]
    assert c.repository.artifact(ref.artifact_id, c.trip_id, "research")["payload"]["candidate_selection"]
    assert c.repository.run(c.task_run_id)["status"] == "RUNNING"
    assert c.repository.run(c.task_run_id)["counters"]["model_input_tokens"] == used + 20
    assert c.budget_state()["model_remaining_tokens"] == 100000 - used - 30
    if expected_phase == "ASSESS":
        assert any(e["type"] == "stage_budget" and e["payload"].get("code") == "RESEARCH_ASSESSMENT"
                   for e in c.repository.events(c.task_run_id))


@pytest.mark.parametrize("restricted", [False, True])
async def test_model_page_view_is_short_but_verification_reads_complete_cached_body(execution, monkeypatch, restricted):
    c, _ = execution
    settings = get_settings()
    monkeypatch.setattr(settings, "verified_source_domains", "travel.example.gov.cn")
    quote = "西湖无需预约。"
    # The useful quote is intentionally beyond the model's first-name window.
    # A late exception must still be seen by full-page claim verification.
    original_body = "西湖旅游介绍。\n" + "普通旅游资料。\n" * 1000 + quote
    if restricted:
        original_body += "\n西湖节假日需要预约。"
    c.tavily = Retrieval({OFFICIAL: original_body})
    viewed = await invoke(read_source_pages, c, {"source_urls": [OFFICIAL], "place_id": "p0"})
    page = viewed["pages"][0]
    assert page["view_truncated"] and not page["content_truncated"]
    assert len(page["content"]) <= 4000 and len(page["content"]) < len(original_body)
    assert quote not in page["content"]
    assert cached_source(c, OFFICIAL)["content"] == original_body
    persisted = next(o for o in c.repository.observations(c.trip_id)
                     if o["payload"].get("operation") == "web_extract")
    assert persisted["payload"]["data"]["content"] == original_body

    def forbidden(*args, **kwargs):
        raise AssertionError("Full original is cached; verification must not fetch again")

    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    proof = await verify_public_fact_impl(c, "p0", OFFICIAL, "reservation", quote,
                                         json.dumps({"required": False, "scope": "general"}))
    assert proof["status"] == ("UNKNOWN" if restricted else "OK")
    assert bool(proof["facts"]) is not restricted
    assert c.tavily.extract_calls == [[OFFICIAL]]


async def test_recreated_adapter_uses_durable_budget_and_exhaustion_does_not_abort_run(execution, monkeypatch):
    c, _ = execution
    settings = get_settings()
    monkeypatch.setattr(settings, "tavily_api_key", "test-key-only")
    monkeypatch.setattr(settings, "tavily_call_budget", 2)
    # This test isolates durable total accounting; extraction reservation has
    # its own regression and is deliberately disabled for this two-call case.
    monkeypatch.setattr(settings, "tavily_extract_reserve", 0)
    with c.repository.transaction() as session:
        row = session.get(TaskRun, c.task_run_id)
        row.counters = {**row.counters, "tavily_http": 1}
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"results": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = web_adapter(c)
        adapter.client = client
        await invoke(search_official_pages, c, {"query": "西湖预约规则", "place_id": "p0"})
        assert c.repository.run(c.task_run_id)["counters"]["tavily_http"] == 2
        # A fresh adapter represents worker recovery: its local calls reset, but
        # the transactionally persisted attempt budget must remain exhausted.
        recovered = RunContext(c.trip_id, c.task_run_id, c.user_id, c.lease, c.repository, c.gaode, c.weather)
        new_adapter = web_adapter(recovered)
        new_adapter.client = client
        assert new_adapter.calls == 0
        result = await invoke(search_official_pages, recovered, {"query": "西湖开放时间", "place_id": "p0"})
    assert result["provider_code"] == "BUDGET_EXHAUSTED"
    assert result["budgets"]["web_remaining"] == 0
    assert len(requests) == 1 and new_adapter.calls == 0
    assert c.repository.run(c.task_run_id)["status"] == "RUNNING"
    assert c.repository.run(c.task_run_id)["counters"]["tavily_http"] == 2
    # Stage report/assessment can still be saved; budget exhaustion is data.
    saved = c.repository.save_artifact(c.task_run_id, c.lease, "research", "after-web-budget", {"summary": "保留已有资料"})
    assert saved["id"]
