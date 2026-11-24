from types import SimpleNamespace

import pytest

from app.workers import worker


@pytest.mark.parametrize("base_url,disabled", [
    ("https://api.deepseek.com", True),
    ("https://api.openai.com/v1", False),
    ("https://gateway.example/v1", True),
])
async def test_third_party_credentials_never_configure_openai_tracing(monkeypatch, base_url, disabled):
    settings = SimpleNamespace(openai_api_key="test-only", openai_base_url=base_url, database_url="sqlite://")
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(worker, "AsyncOpenAI", lambda **kwargs: object())
    trace_flags, client_flags = [], []
    monkeypatch.setattr(worker, "set_default_openai_client", lambda client, **kwargs: client_flags.append(kwargs))
    monkeypatch.setattr(worker, "set_tracing_disabled", trace_flags.append)
    ctx = {}
    await worker.startup(ctx)
    try:
        assert trace_flags == [disabled]
        assert client_flags == [{"use_for_tracing": False}]
    finally:
        await worker.shutdown(ctx)
