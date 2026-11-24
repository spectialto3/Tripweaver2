from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import timedelta
import logging
from urllib.parse import urlsplit

from arq import cron
from arq.connections import RedisSettings, create_pool
from arq.constants import in_progress_key_prefix
from arq.worker import Worker as ArqWorker, get_kwargs
from agents import set_default_openai_client, set_tracing_disabled
from openai import AsyncOpenAI

from ..adapters.travel import GaodeAdapter, WeatherAdapter
from ..adapters.rate_limit import RedisRateGate
from ..agents.v2.runtime import SDKRuntime
from ..application.execution import TripExecutionController
from ..application.diagnostics import exception_diagnostics
from ..config import get_settings
from ..contracts.trips import uid, utcnow
from ..db.database import engine
from ..persistence.repository import NotFound, Repository, aware
from ..tools.travel import RunContext

logger = logging.getLogger(__name__)
LEASE_SECONDS = 210
HEARTBEAT_SECONDS = 15


async def enqueue(run_id):
    """CREATED rows are the durable outbox. A failed enqueue is repaired by the scanner."""
    pool = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
    try:
        await pool.enqueue_job("execute_trip", run_id, _job_id=f"trip:{run_id}")
    finally:
        await pool.aclose()


async def startup(ctx):
    settings = get_settings()
    if not settings.openai_api_key:
        logger.warning("OPENAI_API_KEY is absent; execution will return a configuration failure")
    set_default_openai_client(AsyncOpenAI(api_key=settings.openai_api_key or "not-configured", base_url=settings.openai_base_url), use_for_tracing=False)
    # Third-party provider credentials must not be sent to OpenAI's trace exporter.
    # Business events and usage remain persisted locally in TaskRun.
    set_tracing_disabled(urlsplit(settings.openai_base_url).hostname != "api.openai.com")
    ctx["repository"] = Repository(engine)


async def shutdown(ctx):
    pass  # The synchronous repository owns its connections; no SDK chat session.


async def renew_execution_lease(redis, lock_key, lease, job_id=None):
    """Renew both ownership markers; their TTL is not a task wall-clock limit."""
    keys = [lock_key]
    if job_id:
        keys.append(in_progress_key_prefix + job_id)
    script = """if redis.call('get',KEYS[1]) ~= ARGV[1] then return 0 end
if #KEYS == 2 and redis.call('exists',KEYS[2]) == 0 then return 0 end
redis.call('expire',KEYS[1],ARGV[2])
if #KEYS == 2 then redis.call('expire',KEYS[2],ARGV[2]) end
return 1"""
    return bool(await redis.eval(script, len(keys), *keys, lease, LEASE_SECONDS))


async def execute_trip(ctx, run_id):
    repo = ctx["repository"]
    try:
        run = repo.run(run_id)
    except NotFound:
        # A queued reference can outlive an account deletion. It must not
        # recreate data or repeatedly retry a task that no longer exists.
        return
    lease = uid()
    lock_key = f"tripweaver:trip:{run['trip_id']}"
    redis = ctx["redis"]
    if not await redis.set(lock_key, lease, nx=True, ex=LEASE_SECONDS):
        return
    try:
        if not repo.claim(run_id, lease):
            return
        trip = repo.trip(run["trip_id"], repo_trip_user(repo, run["trip_id"]))
        settings = get_settings()
        def consume_gaode_attempt():
            from ..application.model_budget import assert_paid_work
            assert_paid_work(context)
            repo.consume(run_id, lease, "amap_http", settings.amap_http_budget)

        gaode = GaodeAdapter(settings.amap_api_key,
                             rate_gate=RedisRateGate(redis, settings.amap_rate_scope or settings.amap_api_key, settings.amap_requests_per_second),
                             consume_attempt=consume_gaode_attempt)
        context = RunContext(trip["id"], run_id, trip["user_id"], lease, repo, gaode, WeatherAdapter())
        runtime = SDKRuntime(context, None, get_settings().agent_model)

        async def heartbeat():
            while True:
                await asyncio.sleep(HEARTBEAT_SECONDS)
                if not await renew_execution_lease(redis, lock_key, lease, ctx.get("job_id")):
                    raise RuntimeError("Lost Redis lease")
                repo.heartbeat(run_id, lease)

        task = asyncio.create_task(heartbeat())
        execution = asyncio.create_task(TripExecutionController(context, runtime).execute())
        try:
            done, _ = await asyncio.wait([task, execution], return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                execution.cancel()
                with suppress(asyncio.CancelledError):
                    await execution
                task.result()
            else:
                await execution
        finally:
            if not execution.done():
                execution.cancel()
                with suppress(asyncio.CancelledError):
                    await execution
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
    except asyncio.CancelledError:
        # Process shutdown is recoverable; preserve the fenced checkpoint.
        raise
    except Exception as exc:
        # Constructor/configuration or heartbeat failures occur outside the
        # controller's exception handler. Do not leave such rows RUNNING.
        try:
            current = repo.run(run_id)
        except NotFound:
            return
        repo.finish(run_id, lease, "PARTIAL" if any(a["run_id"] == run_id for a in repo.artifacts(run["trip_id"])) else "FAILED",
                    error=f"工作进程执行失败（{type(exc).__name__}）",
                    failure={"code": "WORKER_ERROR", "stage": current["stage"],
                             "message": "工作进程无法继续执行，请查看诊断信息。", "recoverable": True,
                             "diagnostics": exception_diagnostics(exc)})
        logger.warning("Worker stopped run_id=%s error_type=%s", run_id, type(exc).__name__)
    finally:
        await redis.eval("if redis.call('get',KEYS[1]) == ARGV[1] then return redis.call('del',KEYS[1]) else return 0 end", 1, lock_key, lease)


def repo_trip_user(repo, trip_id):
    from ..persistence.models import Trip
    with repo.transaction() as s:
        return s.get(Trip, trip_id).user_id


async def recover(ctx):
    repo = ctx["repository"]
    for run in repo.pending():
        if repo.expire(run["id"]):
            if run["lease"]:
                await ctx["redis"].eval("if redis.call('get',KEYS[1]) == ARGV[1] then return redis.call('del',KEYS[1]) else return 0 end",
                                          1, f"tripweaver:trip:{run['trip_id']}", run["lease"])
            continue
        stale = not run["heartbeat_at"] or aware(run["heartbeat_at"]) < utcnow() - timedelta(seconds=60)
        if run["status"] == "CREATED":
            await ctx["redis"].enqueue_job("execute_trip", run["id"], _job_id=f"trip:{run['id']}")
        elif stale:
            # Fence the dead owner and use a recovery job ID independent of arq's
            # old in-progress marker. PostgreSQL claim() is the final arbiter.
            if run["lease"]:
                await ctx["redis"].eval("if redis.call('get',KEYS[1]) == ARGV[1] then return redis.call('del',KEYS[1]) else return 0 end",
                                          1, f"tripweaver:trip:{run['trip_id']}", run["lease"])
            await ctx["redis"].enqueue_job("execute_trip", run["id"], _job_id=f"trip:{run['id']}:recover:{run['lease']}")


class WorkerSettings:
    functions = [execute_trip]
    cron_jobs = [cron(recover, second={0, 15, 30, 45}, run_at_startup=True, timeout=30)]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 8
    # arq 0.28 computes a numeric max timeout during construction. The factory
    # below disables wait_for's timer only after that initialization succeeds.
    job_timeout = LEASE_SECONDS - 10
    keep_result = 0
    max_tries = 3


def create_worker(**overrides):
    """Build the worker with a real optional timeout, supported by arq's loop.

    In arq 0.28, job_timeout=0 immediately cancels a job; passing None to the
    constructor fails while computing a max across its cron/function timeouts.
    Its runtime uses asyncio.wait_for(..., job_timeout_s), where None correctly
    means no time limit. Keep a finite renewable in-progress marker instead.
    """
    run_limit = getattr(get_settings(), "run_timeout_seconds", 0)
    options = {**get_kwargs(WorkerSettings), **overrides}
    options["job_timeout"] = run_limit + 20 if run_limit > 0 else LEASE_SECONDS - 10
    task_worker = ArqWorker(**options)
    if run_limit <= 0:
        task_worker.job_timeout_s = None
        task_worker.in_progress_timeout_s = LEASE_SECONDS
    return task_worker


if __name__ == "__main__":
    import logging.config
    from arq.logs import default_log_config
    logging.config.dictConfig(default_log_config(False))
    create_worker().run()
