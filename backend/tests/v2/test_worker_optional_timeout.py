"""An unlimited task still renews/fences leases and supports cancellation."""
import asyncio
from datetime import timedelta
import os
import signal

from arq.constants import in_progress_key_prefix
from arq.connections import RedisSettings, create_pool
from arq import func
import pytest

from app.config import get_settings
from app.contracts.trips import CreateTrip, uid
from app.persistence.models import TaskRun
from app.persistence.repository import Conflict
from app.workers import worker


class PoolStub:
    default_queue_name = "arq:queue"


@pytest.mark.parametrize("limit,expected", [(0, None), (180, 200), (1200, 1220)])
def test_worker_factory_uses_none_only_for_unlimited_wait_for(monkeypatch, limit, expected):
    monkeypatch.setattr(get_settings(), "run_timeout_seconds", limit, raising=False)
    instance = worker.create_worker(redis_pool=PoolStub(), handle_signals=False)
    assert instance.job_timeout_s == expected
    assert instance.in_progress_timeout_s > worker.HEARTBEAT_SECONDS
    assert instance.cron_jobs[0].timeout_s == 30
    assert instance.functions["execute_trip"].timeout_s is None


class LeaseRedis:
    def __init__(self):
        self.values = {}
        self.jobs = []

    async def set(self, key, value, **kwargs):
        if kwargs.get("nx") and key in self.values:
            return False
        self.values[key] = value
        return True

    async def eval(self, script, count, *args):
        keys, values = args[:count], args[count:]
        if self.values.get(keys[0]) != values[0]:
            return 0
        if "return redis.call('del'" in script:
            self.values.pop(keys[0], None)
        elif count == 2 and keys[1] not in self.values:
            return 0
        return 1

    async def enqueue_job(self, name, *args, **kwargs):
        self.jobs.append((name, args, kwargs))


def controlled_execution(monkeypatch):
    entered, stopped = asyncio.Event(), asyncio.Event()

    class Controller:
        def __init__(self, *args):
            pass

        async def execute(self):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

    monkeypatch.setattr(worker, "TripExecutionController", Controller)
    monkeypatch.setattr(worker, "SDKRuntime", lambda *args: None)
    monkeypatch.setattr(worker, "HEARTBEAT_SECONDS", .001)
    return entered, stopped


async def test_user_cancellation_stops_long_execution_and_releases_its_lease(repo, sample, monkeypatch):
    trip, run = repo.create("owner", CreateTrip(requirements=sample[0]))
    entered, stopped = controlled_execution(monkeypatch)
    redis = LeaseRedis()
    task = asyncio.create_task(worker.execute_trip({"repository": repo, "redis": redis, "session_engine": None}, run["id"]))
    await asyncio.wait_for(entered.wait(), 1)
    repo.cancel(run["id"], "owner")
    await asyncio.wait_for(task, 1)
    assert stopped.is_set()
    assert repo.run(run["id"])["status"] == "CANCELLED"
    assert not redis.values


async def test_worker_shutdown_remains_recoverable_and_fences_the_old_owner(repo, sample, monkeypatch):
    trip, run = repo.create("owner", CreateTrip(requirements=sample[0]))
    entered, stopped = controlled_execution(monkeypatch)
    redis = LeaseRedis()
    task = asyncio.create_task(worker.execute_trip({"repository": repo, "redis": redis, "session_engine": None}, run["id"]))
    await asyncio.wait_for(entered.wait(), 1)
    old = repo.run(run["id"])
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set()
    assert repo.run(run["id"])["status"] == "RUNNING"
    assert not redis.values
    with repo.transaction() as session:
        session.get(TaskRun, run["id"]).heartbeat_at -= timedelta(seconds=70)
    await worker.recover({"repository": repo, "redis": redis})
    assert redis.jobs and redis.jobs[-1][1] == (run["id"],)
    assert repo.claim(run["id"], "replacement")
    with pytest.raises(Conflict):
        repo.check(run["id"], old["lease"])


@pytest.mark.skipif(not os.getenv("TEST_REDIS_URL"), reason="requires isolated Redis")
async def test_real_redis_both_markers_live_beyond_their_original_ttl(monkeypatch):
    redis = await create_pool(RedisSettings.from_dsn(os.environ["TEST_REDIS_URL"]))
    lock = "test:lease:" + uid()
    job_id = "test-job:" + uid()
    marker = in_progress_key_prefix + job_id
    monkeypatch.setattr(worker, "LEASE_SECONDS", 1)
    try:
        await redis.set(lock, "owner", ex=1)
        await redis.set(marker, b"1", ex=1)
        await asyncio.sleep(.65)
        assert await worker.renew_execution_lease(redis, lock, "owner", job_id)
        await asyncio.sleep(.65)
        assert await redis.exists(lock) and await redis.exists(marker)
        await redis.set(lock, "new-owner", ex=1)
        assert not await worker.renew_execution_lease(redis, lock, "owner", job_id)
        assert await redis.get(lock) == b"new-owner"
        await redis.delete(marker)
        assert not await worker.renew_execution_lease(redis, lock, "new-owner", job_id)
        assert not await redis.exists(marker)
    finally:
        await redis.delete(lock, marker)
        await redis.aclose()


@pytest.mark.skipif(not os.getenv("TEST_REDIS_URL"), reason="requires isolated Redis")
async def test_real_arq_executes_job_with_a_none_wait_for_timeout(monkeypatch):
    redis = await create_pool(RedisSettings.from_dsn(os.environ["TEST_REDIS_URL"]))
    monkeypatch.setattr(get_settings(), "run_timeout_seconds", 0, raising=False)
    queue = "test:queue:" + uid()
    observed = []
    original = asyncio.wait_for

    async def record_timeout(awaitable, timeout):
        observed.append(timeout)
        return await original(awaitable, timeout)

    async def long_thinking(ctx):
        await asyncio.sleep(.03)
        return "finished"

    instance = worker.create_worker(functions=[func(long_thinking, name="long_thinking")], cron_jobs=[], redis_pool=redis,
                                    queue_name=queue, on_startup=None, on_shutdown=None,
                                    handle_signals=False, burst=True, poll_delay=.01, max_jobs=1)
    monkeypatch.setattr("arq.worker.asyncio.wait_for", record_timeout)
    job_id = "test:" + uid()
    try:
        await redis.enqueue_job("long_thinking", _queue_name=queue, _job_id=job_id)
        await instance.async_run()
        assert instance.jobs_complete == 1 and instance.jobs_failed == 0
        assert None in observed
        assert not await redis.exists(in_progress_key_prefix + job_id)
    finally:
        await instance.close()


@pytest.mark.skipif(not os.getenv("TEST_REDIS_URL"), reason="requires isolated Redis")
async def test_real_arq_shutdown_cleans_marker_and_retains_bounded_recovery(monkeypatch):
    redis = await create_pool(RedisSettings.from_dsn(os.environ["TEST_REDIS_URL"]))
    monkeypatch.setattr(get_settings(), "run_timeout_seconds", 0, raising=False)
    queue, job_id = "test:queue:" + uid(), "test:" + uid()
    entered, stopped = asyncio.Event(), asyncio.Event()

    async def thinking(ctx):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    instance = worker.create_worker(functions=[func(thinking, name="thinking")], cron_jobs=[], redis_pool=redis,
                                    queue_name=queue, on_startup=None, on_shutdown=None,
                                    handle_signals=False, burst=True, poll_delay=.01, max_jobs=1)
    running = asyncio.create_task(instance.async_run())
    try:
        await redis.enqueue_job("thinking", _queue_name=queue, _job_id=job_id)
        await asyncio.wait_for(entered.wait(), 2)
        assert await redis.exists(in_progress_key_prefix + job_id)
        instance.handle_sig(signal.SIGTERM)
        with pytest.raises(asyncio.CancelledError):
            await running
        await asyncio.gather(*instance.tasks.values())
        assert stopped.is_set() and instance.jobs_retried == 1
        assert instance.max_tries == 3
        assert not await redis.exists(in_progress_key_prefix + job_id)
        assert await redis.zscore(queue, job_id) is not None
    finally:
        await redis.delete(queue, "arq:job:" + job_id, "arq:retry:" + job_id, in_progress_key_prefix + job_id)
        await instance.close()
