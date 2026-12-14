"""Bounded Aliyun IQS (UnifiedSearch + ReadPage) HTTP retrieval.

Retrieved text is never verified evidence until program-checked against trusted
domain policy and verbatim excerpts.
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
from .tavily import ResponseTooLarge


class AliyunIQSAdapter:
    BASE = "https://cloud-iqs.aliyuncs.com"

    def __init__(self, key, client=None, *, base_url=None, engine_type="CNAuto",
                 readpage_mode="basic_then_scrape", timeout=15, max_attempts=2,
                 max_results=5, max_content_chars=12000, max_content_bytes=48000,
                 max_response_bytes=512000, call_budget=8, max_queries=3,
                 max_extract_urls=3, default_gov_prefer=True,
                 consume_attempt=None, attempt_allowed=None):
        self.key = (key or "").strip()
        self.client = client
        self.base_url = (base_url or self.BASE).strip().rstrip("/")
        self.engine_type = (engine_type or "CNAuto").strip()
        self.readpage_mode = readpage_mode if readpage_mode in ("basic", "scrape", "basic_then_scrape") else "basic_then_scrape"
        self.timeout = max(.1, min(float(timeout), 60))
        self.max_attempts = max(1, min(int(max_attempts), 3))
        self.max_results = max(1, min(int(max_results), 20))
        self.max_content_chars = max(1, min(int(max_content_chars), 60000))
        self.max_content_bytes = max(1, min(int(max_content_bytes), 240000))
        self.max_response_bytes = max(1, min(int(max_response_bytes), 2000000))
        self.call_budget = max(0, min(int(call_budget), 100))
        self.max_queries = max(1, min(int(max_queries), 6))
        self.max_extract_urls = max(1, min(int(max_extract_urls), 20))
        self.default_gov_prefer = bool(default_gov_prefer)
        self.consume_attempt = consume_attempt
        self.attempt_allowed = attempt_allowed
        self.calls = 0

    @staticmethod
    def public_url(value):
        """Only public HTTPS page addresses; no credentials or local targets."""
        return public_https_url(value)

    @classmethod
    def _canonical_search_url(cls, value):
        """Normalize public HTTPS URLs; canonicalize Chinese .gov.cn http links indexed by search engines."""
        direct = cls.public_url(value)
        if direct:
            return direct
        if isinstance(value, str) and value.strip().lower().startswith("http://"):
            upgraded = cls.public_url("https://" + value.strip()[7:])
            if upgraded and upgraded.split("/", 3)[2].endswith(".gov.cn"):
                return upgraded
        return None

    def _text(self, value, chars, size):
        if not isinstance(value, str):
            return ""
        if self.key:
            value = value.replace(self.key, "[REDACTED]")
        return value[:chars].encode("utf-8")[:size].decode("utf-8", errors="ignore")

    def _result(self, path, code, message, *, attempts=0, retryable=False, status="ERROR"):
        now = utcnow()
        clean_path = path.lstrip("/")
        return ToolResult(status=status, source=f"{self.base_url}/{clean_path}", observed_at=now,
                          expires_at=now, error=message, provider_code=code,
                          attempts=attempts, retryable=retryable)

    @staticmethod
    def _http_error(status):
        if status in (401, 403):
            return "AUTH_FAILED", "阿里云 IQS 认证失败，请检查 ALIYUN_IQS_API_KEY 和开通权限", False
        if status == 429:
            return "RATE_LIMITED", "阿里云 IQS 请求过于频繁，有限重试后仍不可用", True
        if status == 402:
            return "PLAN_LIMIT", "阿里云 IQS 额度已耗尽或账户余额不足", False
        if status >= 500:
            return "UPSTREAM_UNAVAILABLE", "阿里云 IQS 服务暂时不可用", True
        if status in (400, 422):
            return "INVALID_REQUEST", "阿里云 IQS 拒绝检索参数，请调整查询", False
        return "HTTP_ERROR", "阿里云 IQS 返回不可用响应", False

    async def _request(self, path, payload, *, operation):
        if not self.key:
            return self._result(path, "NOT_CONFIGURED", "未配置阿里云 IQS API Key", status="UNKNOWN")

        async def perform(client):
            attempts = 0
            clean_path = "/" + path.lstrip("/")
            for index in range(self.max_attempts):
                if self.calls >= self.call_budget:
                    return self._result(path, "BUDGET_EXHAUSTED", "本次网页检索调用预算已耗尽", attempts=attempts)
                if self.attempt_allowed and self.attempt_allowed(operation) is False:
                    return self._result(path, "BUDGET_EXHAUSTED", "网页尝试预算不足，搜索不能占用正文读取预留", attempts=attempts)
                if self.consume_attempt:
                    if self.consume_attempt() is False:
                        return self._result(path, "BUDGET_EXHAUSTED", "本次网页检索调用预算已耗尽", attempts=attempts)
                self.calls += 1
                attempts += 1
                try:
                    async with client.stream(
                        "POST",
                        f"{self.base_url}{clean_path}",
                        headers={
                            "Authorization": f"Bearer {self.key}",
                            "Content-Type": "application/json",
                        },
                        json=payload,
                        timeout=self.timeout,
                        follow_redirects=False,
                    ) as response:
                        if response.status_code != 200:
                            code, message, retryable = self._http_error(response.status_code)
                            issue = self._result(path, code, message, attempts=attempts, retryable=retryable)
                        else:
                            chunks = bytearray()
                            async for chunk in response.aiter_bytes(chunk_size=65536):
                                chunks.extend(chunk)
                                if len(chunks) > self.max_response_bytes:
                                    raise ResponseTooLarge()
                            decoded = json.loads(chunks)
                            if not isinstance(decoded, dict):
                                raise ValueError("invalid payload")
                            if decoded.get("errorCode") or (decoded.get("code") and str(decoded.get("code")) not in ("200", "0", "Success")):
                                err_code = str(decoded.get("errorCode") or decoded.get("code"))
                                retryable = err_code in ("Throttling", "ServiceUnavailable", "InternalError")
                                issue = self._result(path, err_code[:60], "阿里云 IQS 接口返回错误", attempts=attempts, retryable=retryable)
                            else:
                                return decoded, attempts
                except httpx.TimeoutException:
                    issue = self._result(path, "TIMEOUT", "阿里云 IQS 请求超时", attempts=attempts, retryable=True)
                except httpx.TransportError:
                    issue = self._result(path, "NETWORK_ERROR", "阿里云 IQS 网络连接暂不可用", attempts=attempts, retryable=True)
                except ResponseTooLarge:
                    return self._result(path, "RESPONSE_TOO_LARGE", "阿里云 IQS 正文超过本次响应大小限制", attempts=attempts)
                except (ValueError, UnicodeError):
                    return self._result(path, "INVALID_RESPONSE", "阿里云 IQS 返回格式无效", attempts=attempts)
                if not issue.retryable or index + 1 == self.max_attempts:
                    return issue
                await asyncio.sleep(.25 * 2 ** index)
            raise AssertionError("unreachable")

        if self.client is not None:
            return await perform(self.client)
        async with httpx.AsyncClient(follow_redirects=False) as client:
            return await perform(client)

    @staticmethod
    def _extract_page_items(payload):
        if isinstance(payload.get("pageItems"), list):
            return payload["pageItems"]
        data = payload.get("data")
        if isinstance(data, dict) and isinstance(data.get("pageItems"), list):
            return data["pageItems"]
        if isinstance(payload.get("results"), list):
            return payload["results"]
        return []

    @staticmethod
    def _extract_readpage_body(payload):
        body = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        for field in ("text", "markdown", "mainText", "content"):
            value = body.get(field)
            if isinstance(value, str) and value.strip():
                return value
        return ""

    def _normalize_search(self, response, *, limit):
        if isinstance(response, ToolResult):
            return response
        payload, attempts = response
        items = self._extract_page_items(payload)
        remaining_chars, remaining_bytes = self.max_content_chars, self.max_content_bytes
        results, seen = [], set()
        for raw in items:
            if not isinstance(raw, dict):
                continue
            url = self._canonical_search_url(raw.get("link") or raw.get("url"))
            if not url or (self.key and self.key in url) or url in seen:
                continue
            snippet_raw = raw.get("snippet") or raw.get("summary") or raw.get("mainText") or raw.get("markdownText") or ""
            if not isinstance(snippet_raw, str) or not snippet_raw.strip():
                continue
            snippet = self._text(snippet_raw, min(1200, remaining_chars), min(4800, remaining_bytes))
            if not snippet:
                break
            remaining_chars = max(0, remaining_chars - len(snippet))
            remaining_bytes = max(0, remaining_bytes - len(snippet.encode("utf-8")))
            row = {
                "url": url,
                "title": self._text(raw.get("title", ""), 250, 1000),
                "content": snippet,
                "evidence_status": "UNKNOWN",
                "content_kind": "search_snippet",
                "content_truncated": snippet != snippet_raw,
            }
            full_raw = raw.get("mainText") or raw.get("markdownText") or ""
            if isinstance(full_raw, str) and full_raw.strip():
                trimmed_full = self._text(full_raw, self.max_content_chars, self.max_content_bytes)
                if trimmed_full:
                    row["raw_content"] = trimmed_full
                    row["raw_content_truncated"] = trimmed_full != full_raw
            score = raw.get("rerankScore") if raw.get("rerankScore") is not None else raw.get("score")
            if isinstance(score, (int, float)) and math.isfinite(score):
                row["score"] = max(0.0, min(float(score), 1.0))
            if isinstance(raw.get("publishedTime"), str) and raw["publishedTime"].strip():
                row["published_time"] = self._text(raw["publishedTime"], 64, 128)
            results.append(row)
            seen.add(url)
            if len(results) >= limit:
                break
        data = {
            "results": results,
            "failed_results": [],
            "evidence_status": "UNKNOWN",
            "provider": "aliyun_iqs",
        }
        request_id = payload.get("requestId")
        if isinstance(request_id, str) and (not self.key or self.key not in request_id) and re.fullmatch(r"[a-zA-Z0-9._:-]{1,100}", request_id):
            data["request_id"] = request_id
        now = utcnow()
        return ToolResult(
            status="OK" if results else "UNKNOWN",
            data=data,
            source=f"{self.base_url}/search/unified",
            observed_at=now,
            expires_at=now + timedelta(minutes=15) if results else now,
            error=None if results else "阿里云 IQS 未取得可用检索结果",
            attempts=attempts,
        )

    async def search(self, query, *, include_domains=None, max_results=None, include_domains_mode="restrict"):
        if not isinstance(query, str) or not query.strip() or len(query) > 500 or (self.key and self.key in query):
            return self._result("search/unified", "INVALID_REQUEST", "检索词需为 1 至 500 字的非空文字")
        domains = include_domains or []
        if not isinstance(domains, (list, tuple)) or len(domains) > 10 or any(not isinstance(d, str) or not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", d) for d in domains):
            return self._result("search/unified", "INVALID_REQUEST", "检索域名范围无效")
        domains = list(dict.fromkeys(domains))
        if include_domains_mode not in ("restrict", "prefer"):
            return self._result("search/unified", "INVALID_REQUEST", "检索域名模式须为 restrict 或 prefer")
        count = self.max_results if max_results is None else max_results
        if not isinstance(count, int) or not 1 <= count <= self.max_results:
            return self._result("search/unified", "INVALID_REQUEST", "检索结果数量超过本次上限")

        def build_payload(sites):
            advanced = {"numResults": count}
            if sites:
                advanced["includeSites"] = ",".join(sites)
            return {
                "query": query.strip(),
                "engineType": self.engine_type,
                "contents": {
                    "mainText": True,
                    "markdownText": False,
                    "summary": False,
                    "rerankScore": True,
                },
                "advancedParams": advanced,
            }

        target_sites = list(domains)
        if not target_sites and include_domains_mode == "prefer" and self.default_gov_prefer:
            target_sites = ["gov.cn"]
        elif target_sites and include_domains_mode == "prefer" and self.default_gov_prefer and "gov.cn" not in target_sites:
            target_sites = [*target_sites, "gov.cn"]

        first = self._normalize_search(
            await self._request("search/unified", build_payload(target_sites), operation="search"),
            limit=count,
        )
        # In prefer mode, if domain-scoped search finds nothing and budget allows,
        # retry once without includeSites so uncataloged official websites remain reachable.
        if (
            include_domains_mode == "prefer"
            and target_sites
            and first.status == "UNKNOWN"
            and first.provider_code is None
            and (self.attempt_allowed is None or self.attempt_allowed("search") is not False)
            and self.calls < self.call_budget
        ):
            fallback = self._normalize_search(
                await self._request("search/unified", build_payload([]), operation="search"),
                limit=count,
            )
            fallback.attempts += first.attempts
            return fallback
        return first

    async def extract(self, urls):
        urls = [urls] if isinstance(urls, str) else urls
        if not isinstance(urls, list) or not urls or any(not isinstance(url, str) for url in urls):
            return self._result("readpage/basic", "INVALID_REQUEST", "请提供要读取的公开 HTTPS 页面")
        unique = list(dict.fromkeys(urls))
        if len(unique) > self.max_extract_urls:
            return self._result("readpage/basic", "INVALID_REQUEST", "正文读取页面数超过本次批量上限")
        clean = [self.public_url(url) for url in unique]
        if any(url is None or (self.key and self.key in url) for url in clean):
            return self._result("readpage/basic", "INVALID_REQUEST", "仅可读取不含凭据的公开 HTTPS 页面")

        results, failures = [], []
        total_attempts = 0
        first_error = None
        modes = ["scrape"] if self.readpage_mode == "scrape" else (
            ["basic", "scrape"] if self.readpage_mode == "basic_then_scrape" else ["basic"]
        )

        for url in clean:
            extracted_body = ""
            used_method = None
            last_issue = None
            candidate_urls = [url]
            if url.split("/", 3)[2].endswith(".gov.cn"):
                candidate_urls.append("http://" + url[8:])
            for mode in modes:
                path = f"readpage/{mode}"
                for fetch_url in candidate_urls:
                    payload = {
                        "url": fetch_url,
                        "formats": ["text"],
                        "pageTimeout": int(min(self.timeout, 25 if mode == "scrape" else 15) * 1000),
                        "maxAge": 3600,
                    }
                    response = await self._request(path, payload, operation="extract")
                    if isinstance(response, ToolResult):
                        total_attempts += response.attempts
                        last_issue = response
                        if response.provider_code in {"AUTH_FAILED", "PLAN_LIMIT", "BUDGET_EXHAUSTED", "NOT_CONFIGURED"}:
                            first_error = first_error or response
                            break
                        continue
                    decoded, attempts = response
                    total_attempts += attempts
                    body = self._extract_readpage_body(decoded)
                    if body:
                        extracted_body = body
                        used_method = f"iqs_readpage_{mode}"
                        break
                if extracted_body or (first_error and first_error.provider_code in {"AUTH_FAILED", "PLAN_LIMIT", "BUDGET_EXHAUSTED", "NOT_CONFIGURED"}):
                    break
            if extracted_body:
                trimmed = self._text(extracted_body, self.max_content_chars, self.max_content_bytes)
                if trimmed:
                    results.append({
                        "url": url,
                        "title": "",
                        "raw_content": trimmed,
                        "evidence_status": "UNKNOWN",
                        "content_kind": "page_body",
                        "content_truncated": trimmed != extracted_body,
                        "method": used_method or "iqs_readpage_basic",
                    })
                    continue
            failures.append({"url": url, "error": (last_issue.error if last_issue else None) or "未取得指定页面的可用正文"})
            if first_error and first_error.provider_code in {"AUTH_FAILED", "PLAN_LIMIT", "BUDGET_EXHAUSTED", "NOT_CONFIGURED"}:
                break

        now = utcnow()
        data = {
            "results": results,
            "failed_results": failures,
            "evidence_status": "UNKNOWN",
            "provider": "aliyun_iqs",
        }
        if not results and first_error is not None:
            return ToolResult(
                status=first_error.status,
                data=data,
                source=first_error.source,
                observed_at=now,
                expires_at=now,
                error=first_error.error,
                provider_code=first_error.provider_code,
                attempts=total_attempts,
                retryable=first_error.retryable,
            )
        return ToolResult(
            status="OK" if results else "UNKNOWN",
            data=data,
            source=f"{self.base_url}/readpage/{modes[0]}",
            observed_at=now,
            expires_at=now + timedelta(minutes=15) if results else now,
            error=None if results else "阿里云 IQS 未取得可用页面正文",
            attempts=total_attempts,
        )

    async def search_many(self, queries, *, include_domains=None, include_domains_mode="restrict"):
        if not isinstance(queries, list) or not queries or any(not isinstance(q, str) or not q.strip() for q in queries):
            return self._result("search/unified", "INVALID_REQUEST", "请提供非空查询列表")
        queries = list(dict.fromkeys(q.strip() for q in queries))
        if len(queries) > self.max_queries:
            return self._result("search/unified", "INVALID_REQUEST", "查询数量超过本次批量上限")
        rows, failures, attempts, first_error = [], [], 0, None
        for query in queries:
            result = await self.search(query, include_domains=include_domains, include_domains_mode=include_domains_mode)
            attempts += result.attempts
            rows.extend((result.data or {}).get("results", []))
            if result.status != "OK":
                first_error = first_error or result
                failures.append({"query": self._text(query, 500, 2000), "code": result.provider_code, "error": result.error})
                if result.provider_code in {"AUTH_FAILED", "PLAN_LIMIT", "BUDGET_EXHAUSTED", "NOT_CONFIGURED"}:
                    break
        now = utcnow()
        data = {"results": rows[:self.max_results * self.max_queries], "failures": failures,
                "failed_results": [], "evidence_status": "UNKNOWN", "provider": "aliyun_iqs"}
        if not rows and first_error:
            return ToolResult(status=first_error.status, data=data, source=first_error.source, observed_at=now,
                              expires_at=now, error=first_error.error, provider_code=first_error.provider_code,
                              attempts=attempts, retryable=first_error.retryable)
        return ToolResult(status="OK" if rows else "UNKNOWN", data=data, source=f"{self.base_url}/search/unified",
                          observed_at=now, expires_at=now + timedelta(minutes=15) if rows else now,
                          error=None if rows else "阿里云 IQS 未取得可用检索结果", attempts=attempts)
