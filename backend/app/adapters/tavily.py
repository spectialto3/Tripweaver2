"""Bounded Tavily HTTP retrieval. Retrieved text is never verified evidence.

Protocol reference: https://docs.tavily.com/documentation/api-reference/endpoint/search
and /extract. The key is sent only in the Authorization header. Provider error
bodies are intentionally neither logged nor copied into persisted ToolResult.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import math
import re

import httpx

from ..contracts.trips import ToolResult, utcnow
from ..domain.sources import public_https_url


class ResponseTooLarge(ValueError):
    pass


class TavilyAdapter:
    BASE = "https://api.tavily.com"

    def __init__(self, key, client=None, *, timeout=12, max_attempts=2,
                 search_depth="basic", max_results=5, max_content_chars=12000,
                 max_content_bytes=48000, max_response_bytes=512000,
                 call_budget=8, max_queries=3, max_extract_urls=3, consume_attempt=None, attempt_allowed=None):
        self.key, self.client = key.strip(), client
        self.timeout = max(.1, min(float(timeout), 60))
        self.max_attempts = max(1, min(int(max_attempts), 3))
        self.search_depth = search_depth if search_depth in ("basic", "advanced") else "basic"
        self.max_results = max(1, min(int(max_results), 20))
        self.max_content_chars = max(1, min(int(max_content_chars), 60000))
        self.max_content_bytes = max(1, min(int(max_content_bytes), 240000))
        self.max_response_bytes = max(1, min(int(max_response_bytes), 2000000))
        self.call_budget = max(0, min(int(call_budget), 100))
        self.max_queries = max(1, min(int(max_queries), 6))
        self.max_extract_urls = max(1, min(int(max_extract_urls), 20))
        self.consume_attempt = consume_attempt
        self.attempt_allowed = attempt_allowed
        self.calls = 0

    @staticmethod
    def public_url(value):
        """Only public HTTPS page addresses; no credentials or local targets."""
        return public_https_url(value)

    def _text(self, value, chars, size):
        if not isinstance(value, str):
            return ""
        if self.key:
            value = value.replace(self.key, "[REDACTED]")
        return value[:chars].encode("utf-8")[:size].decode("utf-8", errors="ignore")

    def _result(self, operation, code, message, *, attempts=0, retryable=False, status="ERROR"):
        now = utcnow()
        return ToolResult(status=status, source=f"{self.BASE}/{operation}", observed_at=now,
                          expires_at=now, error=message, provider_code=code,
                          attempts=attempts, retryable=retryable)

    @staticmethod
    def _http_error(status):
        if status in (401, 403):
            return "AUTH_FAILED", "Tavily 认证失败，请检查 API Key 和权限", False
        if status == 429:
            return "RATE_LIMITED", "Tavily 请求过于频繁，有限重试后仍不可用", True
        if status == 432:
            return "PLAN_LIMIT", "Tavily 计划额度已耗尽，请检查控制台额度", False
        if status == 433:
            return "PAYG_LIMIT", "Tavily 按量付费限额已达到，请检查控制台限额", False
        if status == 434:
            return "LIVE_FETCH_UNAVAILABLE", "Tavily 当前无法获取实时正文", True
        if status >= 500:
            return "UPSTREAM_UNAVAILABLE", "Tavily 服务暂时不可用", True
        if status in (400, 422):
            return "INVALID_REQUEST", "Tavily 拒绝检索参数，请调整查询", False
        return "HTTP_ERROR", "Tavily 返回不可用响应", False

    async def _request(self, operation, payload):
        if not self.key:
            return self._result(operation, "NOT_CONFIGURED", "未配置 Tavily API Key", status="UNKNOWN")

        async def perform(client):
            attempts = 0
            for index in range(self.max_attempts):
                if self.calls >= self.call_budget:
                    return self._result(operation, "BUDGET_EXHAUSTED", "本次网页检索调用预算已耗尽", attempts=attempts)
                if self.attempt_allowed and self.attempt_allowed(operation) is False:
                    return self._result(operation, "BUDGET_EXHAUSTED", "网页尝试预算不足，搜索不能占用正文读取预留", attempts=attempts)
                # Optional durable budget callback runs before every HTTP attempt.
                # A lease/cancellation/budget exception belongs to the caller and
                # must propagate rather than being mislabeled as provider failure.
                if self.consume_attempt:
                    if self.consume_attempt() is False:
                        return self._result(operation, "BUDGET_EXHAUSTED", "本次网页检索调用预算已耗尽", attempts=attempts)
                self.calls += 1
                attempts += 1
                try:
                    async with client.stream("POST", f"{self.BASE}/{operation}",
                                             headers={"Authorization": f"Bearer {self.key}"},
                                             json=payload, timeout=self.timeout,
                                             follow_redirects=False) as response:
                        if response.status_code != 200:
                            code, message, retryable = self._http_error(response.status_code)
                            issue = self._result(operation, code, message, attempts=attempts, retryable=retryable)
                        else:
                            chunks = bytearray()
                            async for chunk in response.aiter_bytes(chunk_size=65536):
                                chunks.extend(chunk)
                                if len(chunks) > self.max_response_bytes:
                                    raise ResponseTooLarge()
                            decoded = json.loads(chunks)
                            if not isinstance(decoded, dict) or not isinstance(decoded.get("results"), list):
                                raise ValueError("invalid payload")
                            return decoded, attempts
                except httpx.TimeoutException:
                    issue = self._result(operation, "TIMEOUT", "Tavily 请求超时", attempts=attempts, retryable=True)
                except httpx.TransportError:
                    issue = self._result(operation, "NETWORK_ERROR", "Tavily 网络连接暂不可用", attempts=attempts, retryable=True)
                except ResponseTooLarge:
                    return self._result(operation, "RESPONSE_TOO_LARGE", "Tavily 正文超过本次响应大小限制", attempts=attempts)
                except (ValueError, UnicodeError):
                    return self._result(operation, "INVALID_RESPONSE", "Tavily 返回格式无效", attempts=attempts)
                if not issue.retryable or index + 1 == self.max_attempts:
                    return issue
                await asyncio.sleep(.25 * 2 ** index)
            raise AssertionError("unreachable")

        if self.client is not None:
            return await perform(self.client)
        async with httpx.AsyncClient(follow_redirects=False) as client:
            return await perform(client)

    def _normalize(self, operation, response, *, requested_urls=None, limit=None):
        if isinstance(response, ToolResult):
            return response
        payload, attempts = response
        remaining_chars, remaining_bytes = self.max_content_chars, self.max_content_bytes
        results, seen = [], set()
        limit = limit or self.max_results
        for raw in payload["results"]:
            if not isinstance(raw, dict):
                continue
            url = self.public_url(raw.get("url"))
            if not url or self.key in url or url in seen or requested_urls is not None and url not in requested_urls:
                continue
            key = "raw_content" if operation == "extract" else "content"
            original = raw.get(key)
            if not isinstance(original, str) or not original.strip():
                continue
            # Extract persists independent source pages. A long first page
            # must not consume the body allowance of every later URL. The
            # complete HTTP response remains bounded in _request.
            chars = self.max_content_chars if operation == "extract" else remaining_chars
            size = self.max_content_bytes if operation == "extract" else remaining_bytes
            content = self._text(original, chars, size)
            if not content:
                break
            if operation != "extract":
                remaining_chars -= len(content)
                remaining_bytes -= len(content.encode("utf-8"))
            row = {"url": url, "title": self._text(raw.get("title", ""), 250, 1000), key: content,
                   "evidence_status": "UNKNOWN", "content_kind": "page_body" if operation == "extract" else "search_snippet",
                   "content_truncated": content != original}
            score = raw.get("score")
            if isinstance(score, (int, float)) and math.isfinite(score):
                row["score"] = max(0, min(float(score), 1))
            results.append(row)
            seen.add(url)
            if len(results) >= limit:
                break
        failures = []
        if requested_urls is not None:
            failures = [{"url": url, "error": "未取得指定页面的可用正文"} for url in sorted(requested_urls - seen)]
        data = {"results": results, "failed_results": failures, "evidence_status": "UNKNOWN"}
        usage = payload.get("usage")
        if isinstance(usage, dict) and isinstance(usage.get("credits"), (int, float)) and math.isfinite(usage["credits"]) and usage["credits"] >= 0:
            data["usage"] = {"credits": usage["credits"]}
        request_id = payload.get("request_id")
        if isinstance(request_id, str) and self.key not in request_id and re.fullmatch(r"[a-zA-Z0-9._:-]{1,100}", request_id):
            data["request_id"] = request_id
        now = utcnow()
        return ToolResult(status="OK" if results else "UNKNOWN", data=data,
                          source=f"{self.BASE}/{operation}", observed_at=now,
                          expires_at=now + timedelta(minutes=15) if results else now,
                          error=None if results else "网页检索未取得可用资料", attempts=attempts)

    async def search(self, query, *, include_domains=None, max_results=None, include_domains_mode="restrict"):
        if not isinstance(query, str) or not query.strip() or len(query) > 500 or self.key and self.key in query:
            return self._result("search", "INVALID_REQUEST", "检索词需为 1 至 500 字的非空文字")
        domains = include_domains or []
        if not isinstance(domains, (list, tuple)) or len(domains) > 10 or any(not isinstance(d, str) or not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", d) for d in domains):
            return self._result("search", "INVALID_REQUEST", "检索域名范围无效")
        domains = list(dict.fromkeys(domains))
        if include_domains_mode not in ("restrict", "prefer"):
            return self._result("search", "INVALID_REQUEST", "检索域名模式须为 restrict 或 prefer")
        count = self.max_results if max_results is None else max_results
        if not isinstance(count, int) or not 1 <= count <= self.max_results:
            return self._result("search", "INVALID_REQUEST", "检索结果数量超过本次上限")
        payload = {"query": query.strip(), "topic": "general", "search_depth": self.search_depth,
                   "max_results": count, "include_answer": False, "include_raw_content": False,
                   "include_images": False, "include_usage": True, "auto_parameters": False}
        # Tavily rejects a domain mode without a nonempty include_domains list.
        if domains:
            payload.update(include_domains=domains, include_domains_mode=include_domains_mode)
        return self._normalize("search", await self._request("search", payload), limit=count)

    async def extract(self, urls):
        urls = [urls] if isinstance(urls, str) else urls
        if not isinstance(urls, list) or not urls or any(not isinstance(url, str) for url in urls):
            return self._result("extract", "INVALID_REQUEST", "请提供要读取的公开 HTTPS 页面")
        unique = list(dict.fromkeys(urls))
        if len(unique) > self.max_extract_urls:
            return self._result("extract", "INVALID_REQUEST", "正文读取页面数超过本次批量上限")
        clean = [self.public_url(url) for url in unique]
        if any(url is None or self.key and self.key in url for url in clean):
            return self._result("extract", "INVALID_REQUEST", "仅可读取不含凭据的公开 HTTPS 页面")
        payload = {"urls": clean, "extract_depth": "basic", "format": "text", "include_images": False,
                   "include_usage": True, "timeout": max(1, min(self.timeout - 1, 30))}
        return self._normalize("extract", await self._request("extract", payload),
                               requested_urls=set(clean), limit=self.max_extract_urls)

    async def search_many(self, queries, *, include_domains=None, include_domains_mode="restrict"):
        if not isinstance(queries, list) or not queries or any(not isinstance(q, str) or not q.strip() for q in queries):
            return self._result("search", "INVALID_REQUEST", "请提供非空查询列表")
        queries = list(dict.fromkeys(q.strip() for q in queries))
        if len(queries) > self.max_queries:
            return self._result("search", "INVALID_REQUEST", "查询数量超过本次批量上限")
        rows, failures, attempts, first_error = [], [], 0, None
        for query in queries:
            result = await self.search(query, include_domains=include_domains, include_domains_mode=include_domains_mode)
            attempts += result.attempts
            rows.extend((result.data or {}).get("results", []))
            if result.status != "OK":
                first_error = first_error or result
                failures.append({"query": self._text(query, 500, 2000), "code": result.provider_code, "error": result.error})
                if result.provider_code in {"AUTH_FAILED", "PLAN_LIMIT", "PAYG_LIMIT", "BUDGET_EXHAUSTED", "NOT_CONFIGURED"}:
                    break
        combined = self._normalize("search", ({"results": rows}, attempts), limit=self.max_results * self.max_queries)
        combined.data["failures"] = failures
        if not rows and first_error:
            combined.status, combined.error = first_error.status, first_error.error
            combined.provider_code, combined.retryable = first_error.provider_code, first_error.retryable
        return combined
