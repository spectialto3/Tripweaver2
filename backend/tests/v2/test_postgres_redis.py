"""Real infrastructure checks, enabled by explicit test database URLs (also in CI)."""
import os
from datetime import timedelta

import pytest
from arq.connections import RedisSettings, create_pool
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import create_async_engine

from app.contracts.trips import CreateTrip, ManagerOutcome, uid
from app.persistence.models import TaskRun
from app.persistence.repository import Repository
from app.workers import worker

pytestmark = [pytest.mark.integration, pytest.mark.skipif(not os.getenv("TEST_POSTGRES_URL") or not os.getenv("TEST_REDIS_URL"), reason="Set explicit TEST_POSTGRES_URL and TEST_REDIS_URL")]


async def test_real_worker_publication_and_duplicate_delivery(sample, monkeypatch):
    req, plan, report, facts = sample
    engine = create_engine(os.environ["TEST_POSTGRES_URL"])
    repo = Repository(engine)
    trip, run = repo.create("test-" + uid(), CreateTrip(requirements=req))
    redis = await create_pool(RedisSettings.from_dsn(os.environ["TEST_REDIS_URL"]))
    session_engine = create_async_engine(worker.async_url(os.environ["TEST_POSTGRES_URL"]))

    class Runtime:
        def __init__(self, c, session, model): self.c = c
        async def run(self, feedback=None):
            c = self.c
            c.repository.consume(c.task_run_id, c.lease, "manager", 3)
            c.repository.observe(c.task_run_id, c.lease, "fixture", {"facts": [f.model_dump(mode="json") for f in facts.values()], "places": [p.model_dump(mode="json") for p in report.places]})
            saved_report = c.repository.save_artifact(c.task_run_id, c.lease, "research", "fixture-report", report.model_dump(mode="json"))
            plan.report_ids = [saved_report["id"]]
            saved = c.repository.save_artifact(c.task_run_id, c.lease, "plan", "fixture-plan", plan.model_dump(mode="json"))
            return ManagerOutcome(status="PLAN_READY", summary="测试", plan_id=saved["id"], questions=[])

    monkeypatch.setattr(worker, "SDKRuntime", Runtime)
    ctx = {"repository": repo, "redis": redis, "session_engine": session_engine}
    try:
        await worker.execute_trip(ctx, run["id"])
        assert repo.run(run["id"])["status"] == "COMPLETED"
        assert repo.trip(trip["id"], trip["user_id"])["current_version"] == 1
        await worker.execute_trip(ctx, run["id"])
        assert len(repo.versions(trip["id"])) == 1
        assert not await redis.exists(f"tripweaver:trip:{trip['id']}")
    finally:
        await redis.aclose()
        await session_engine.dispose()
        engine.dispose()


async def test_recovery_fences_stale_redis_owner(sample):
    engine = create_engine(os.environ["TEST_POSTGRES_URL"])
    repo = Repository(engine)
    trip, run = repo.create("test-" + uid(), CreateTrip(requirements=sample[0]))
    assert repo.claim(run["id"], "dead-lease")
    with repo.transaction() as s:
        s.get(TaskRun, run["id"]).heartbeat_at -= timedelta(seconds=70)
    redis = await create_pool(RedisSettings.from_dsn(os.environ["TEST_REDIS_URL"]))
    try:
        await redis.set(f"tripweaver:trip:{trip['id']}", "dead-lease", ex=210)
        await worker.recover({"repository": repo, "redis": redis})
        assert not await redis.exists(f"tripweaver:trip:{trip['id']}")
        assert await redis.exists(f"arq:job:trip:{run['id']}:recover:dead-lease")
        repo.cancel(run["id"], trip["user_id"])
    finally:
        await redis.aclose()
        engine.dispose()
