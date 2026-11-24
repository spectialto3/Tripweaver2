"""Account-scoped pacing across workers. Redis time avoids host clock drift."""
import asyncio
import hashlib


class RedisRateGate:
    SCRIPT = """
    local t = redis.call('TIME')
    local now = tonumber(t[1])*1000 + tonumber(t[2])/1000
    local next = tonumber(redis.call('GET',KEYS[1]) or '0')
    if next > now then return math.ceil(next-now) end
    redis.call('PSETEX',KEYS[1],math.ceil(tonumber(ARGV[1])*2),tostring(now+tonumber(ARGV[1])))
    return 0
    """

    def __init__(self, redis, scope, requests_per_second):
        if not 0 < requests_per_second <= 100:
            raise ValueError("AMAP_REQUESTS_PER_SECOND must be in (0, 100]")
        self.redis = redis
        self.key = "tripweaver:amap:rate:" + hashlib.sha256(scope.encode()).hexdigest()
        self.interval_ms = 1000 / requests_per_second

    async def acquire(self):
        while True:
            delay = await self.redis.eval(self.SCRIPT, 1, self.key, self.interval_ms)
            if not delay:
                return
            await asyncio.sleep(delay / 1000)
