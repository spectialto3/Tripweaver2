from __future__ import annotations

import asyncio
from datetime import date, timedelta
import httpx

from ..contracts.trips import ToolResult, utcnow


class HttpAdapter:
    def __init__(self, client=None):
        self.client = client

    async def before_request(self):
        pass

    def business_error(self, data):
        return None

    async def get(self, url, params, ttl):
        now = utcnow()
        attempts = 0
        async def request(client):
            nonlocal attempts
            for attempt in range(3):
                try:
                    await self.before_request()
                    attempts += 1
                    response = await client.get(url, params=params, timeout=12)
                    if response.status_code == 429 or response.status_code >= 500:
                        response.raise_for_status()
                    response.raise_for_status()
                    data = response.json()
                    issue = self.business_error(data)
                    if issue:
                        code, message, retryable = issue
                        if retryable and attempt < 2:
                            await asyncio.sleep(0.5 * 2 ** attempt)
                            continue
                        return ToolResult(status="ERROR", source=url, observed_at=now, expires_at=now,
                                          error=message, provider_code=code, retryable=retryable, attempts=attempts)
                    return data
                except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPStatusError) as exc:
                    retryable = not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code == 429 or exc.response.status_code >= 500
                    if attempt == 2 or not retryable:
                        raise
                    await asyncio.sleep(0.5 * 2 ** attempt)
        try:
            if self.client:
                data = await request(self.client)
            else:
                async with httpx.AsyncClient(follow_redirects=False) as client:
                    data = await request(client)
            if isinstance(data, ToolResult):
                return data
            return ToolResult(status="OK", data=data, source=url, observed_at=now, expires_at=now + timedelta(seconds=ttl), attempts=attempts)
        except (httpx.HTTPError, ValueError):
            # httpx exceptions contain request URLs, including secret query parameters.
            return ToolResult(status="ERROR", source=url, observed_at=now, expires_at=now,
                              error="外部服务暂不可用或响应无效", attempts=attempts)


class GaodeAdapter(HttpAdapter):
    BASE = "https://restapi.amap.com"

    def __init__(self, key, client=None, *, rate_gate=None, consume_attempt=None):
        super().__init__(client)
        self.key = key
        self.rate_gate, self.consume_attempt = rate_gate, consume_attempt

    async def before_request(self):
        if self.rate_gate:
            await self.rate_gate.acquire()
        if self.consume_attempt:
            self.consume_attempt()

    def business_error(self, data):
        if isinstance(data, dict) and data.get("status") == "1":
            return None
        code = str(data.get("infocode", "")) if isinstance(data, dict) else ""
        # Never persist arbitrary provider text: it may echo a key or a URL.
        if not code.isdigit() or len(code) != 5:
            code = "INVALID_RESPONSE"
        transient = code in {"10014", "10015", "10016", "10017", "10019", "10020", "10021"}
        message = "高德暂时限流或繁忙，有限重试后仍失败" if transient else "高德拒绝请求，请检查权限、配额或参数"
        return code, message, transient

    async def call(self, path, params, ttl=86400):
        if not self.key:
            now = utcnow()
            return ToolResult(status="ERROR", source=self.BASE + path, observed_at=now, expires_at=now, error="未配置高德 API Key")
        result = await self.get(self.BASE + path, {**params, "key": self.key}, ttl)
        return result

    async def search(self, city, query, purpose="activity", *, region=None, location=None, radius=5000):
        types = {"activity": "110000|140100|140200|061000", "meal": "050000", "hotel": "100000"}
        params = {"city": region or city, "citylimit": "true", "keywords": query, "types": types[purpose],
                  "extensions": "base", "offset": 5}
        if location:
            params.update(location=location, radius=radius, sortrule="distance")
        return await self.call("/v3/place/around" if location else "/v3/place/text", params)

    async def detail(self, poi_id):
        return await self.call("/v3/place/detail", {"id": poi_id, "extensions": "all"})

    async def geocode(self, city):
        return await self.call("/v3/geocode/geo", {"address": city, "city": city})

    async def route(self, origin, destination, mode, city):
        path = {"walking": "/v3/direction/walking", "driving": "/v3/direction/driving", "transit": "/v3/direction/transit/integrated"}[mode]
        return await self.call(path, {"origin": origin, "destination": destination, "city": city, "extensions": "base"}, 3600)


class WeatherAdapter(HttpAdapter):
    async def forecast(self, longitude, latitude, start: date, end: date):
        today = utcnow().astimezone(__import__("zoneinfo").ZoneInfo("Asia/Shanghai")).date()
        if start < today or end > today + timedelta(days=15):
            now = utcnow()
            return ToolResult(status="UNKNOWN", source="https://api.open-meteo.com/v1/forecast", observed_at=now, expires_at=now,
                              error="日期超出预报范围，不能以历史天气替代")
        return await self.get("https://api.open-meteo.com/v1/forecast", {
            "longitude": longitude, "latitude": latitude, "start_date": str(start), "end_date": str(end),
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max", "timezone": "Asia/Shanghai",
        }, 7200)
