"""Extra tests for LLMClient: lazy client/session setup, backoff/retry logs,
streaming, model listing and client_from_settings.

The OpenAI SDK and requests transport are always mocked or stubbed — no network.
"""

from __future__ import annotations

import logging
import sys
import types
from types import SimpleNamespace
from typing import Any

import pytest
import requests
from requests.adapters import HTTPAdapter

import skill_factory.config as config_module
import skill_factory.llm_client as llm_client
from skill_factory.config import Settings
from skill_factory.llm_client import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT,
    LLMClient,
    LLMError,
    RetryableLLMError,
    client_from_settings,
)
from skill_factory.models import GenerationResult


def _client(**kwargs: Any) -> LLMClient:
    base: dict[str, Any] = {
        "api_key": "k",
        "base_url": "https://example.invalid/v1",
        "default_model": "m",
        "timeout": 1.0,
        "max_retries": 2,
        "backoff_base": 0.01,
        "backoff_max": 0.05,
    }
    base.update(kwargs)
    return LLMClient(**base)


class _Message:
    def __init__(self, content: str | None) -> None:
        self.content = content


class _Choice:
    def __init__(self, content: str | None) -> None:
        self.message = _Message(content)


class _Usage:
    def __init__(self, prompt: int, completion: int, total: int) -> None:
        self.prompt_tokens = prompt
        self.completion_tokens = completion
        self.total_tokens = total


class _Response:
    def __init__(self, content: str | None, usage: _Usage | None = None) -> None:
        self.choices = [_Choice(content)]
        if usage is not None:
            self.usage = usage


class _FakeCompletions:
    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any):
        self.calls.append(kwargs)
        return self.handler(kwargs)


class _FakeOpenAIClient:
    def __init__(self, handler) -> None:
        self.chat = SimpleNamespace(completions=_FakeCompletions(handler))


class _FakeHTTPResponse:
    def __init__(
        self,
        *,
        payload: Any = None,
        http_error: Exception | None = None,
        json_error: Exception | None = None,
    ) -> None:
        self._payload = payload
        self._http_error = http_error
        self._json_error = json_error

    def raise_for_status(self) -> None:
        if self._http_error is not None:
            raise self._http_error

    def json(self) -> Any:
        if self._json_error is not None:
            raise self._json_error
        return self._payload


class _FakeSession:
    def __init__(self, response: _FakeHTTPResponse) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, *, headers: dict[str, str], timeout: float) -> _FakeHTTPResponse:
        self.calls.append({"url": url, "headers": headers, "timeout": timeout})
        return self.response


def _stream_chunk(content: str | None) -> SimpleNamespace:
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=content))])


def _handler_raises(exc: Exception):
    def handler(_kwargs: Any):
        raise exc

    return handler


@pytest.fixture
def clean_llm_env(monkeypatch):
    monkeypatch.setattr(config_module, "load_env", lambda: None)
    for name in (
        "LLM_PROVIDER",
        "OPENROUTER_API_KEY",
        "MINIMAX_API_KEY",
        "MOONSHOT_API_KEY",
        "LLM_API_KEY",
        "OPENROUTER_DEFAULT_MODEL",
        "MINIMAX_DEFAULT_MODEL",
        "KIMI_DEFAULT_MODEL",
        "CUSTOM_DEFAULT_MODEL",
        "APP_TITLE",
        "OPENROUTER_APP_TITLE",
        "APP_URL",
        "OPENROUTER_APP_URL",
        "SKILLS_DIR",
        "LLM_TIMEOUT",
        "LLM_MAX_RETRIES",
    ):
        monkeypatch.delenv(name, raising=False)


# -- client / session construction -----------------------------------------


def test_ensure_client_lazily_constructs_and_caches_openai(monkeypatch):
    captured: dict[str, Any] = {}

    class FakeOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    fake_module = types.ModuleType("openai")
    fake_module.OpenAI = FakeOpenAI
    monkeypatch.setitem(sys.modules, "openai", fake_module)

    client = _client(api_key="secret-key", base_url="https://api.example.invalid/v1", timeout=2.5)
    assert client._client is None
    first = client._ensure_client()
    assert isinstance(first, FakeOpenAI)
    assert client._ensure_client() is first
    assert captured == {
        "api_key": "secret-key",
        "base_url": "https://api.example.invalid/v1",
        "timeout": 2.5,
        "max_retries": 0,
    }


def test_ensure_session_mounts_retry_adapters_and_caches():
    client = _client(max_retries=4, backoff_base=0.25, backoff_max=3.0)
    session = client._ensure_session()
    assert isinstance(session, requests.Session)
    assert client._ensure_session() is session

    for scheme in ("https://example.invalid", "http://example.invalid"):
        adapter = session.get_adapter(scheme)
        assert isinstance(adapter, HTTPAdapter)
        retry = adapter.max_retries
        assert retry.total == 4
        assert retry.connect == 4
        assert retry.read == 4
        assert retry.status == 4
        assert set(retry.status_forcelist) == {408, 409, 425, 429, 500, 502, 503, 504}
        assert retry.allowed_methods == frozenset({"GET"})
        assert retry.backoff_factor == 0.25
        assert retry.backoff_max == 3.0
        assert retry.raise_on_status is False
        assert retry.respect_retry_after_header is True


# -- retry classification / backoff ----------------------------------------


def test_is_retryable_returns_false_when_openai_missing(monkeypatch):
    client = _client()
    monkeypatch.setitem(sys.modules, "openai", None)
    assert client._is_retryable(ValueError("nope")) is False


def test_is_retryable_returns_false_when_status_error_class_missing(monkeypatch):
    client = _client()
    fake_module = types.ModuleType("openai")
    fake_module.APIConnectionError = type("APIConnectionError", (Exception,), {})
    fake_module.APITimeoutError = type("APITimeoutError", (Exception,), {})
    fake_module.RateLimitError = type("RateLimitError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "openai", fake_module)

    assert client._is_retryable(ValueError("other")) is False
    assert client._is_retryable(fake_module.RateLimitError("r")) is True


def test_sleep_uses_exponential_delay_with_jitter_and_cap(monkeypatch):
    client = _client(backoff_base=0.5, backoff_max=2.0)
    uniform_calls: list[tuple[float, float]] = []

    def fake_uniform(low: float, high: float) -> float:
        uniform_calls.append((low, high))
        return high / 2

    sleeps: list[float] = []
    monkeypatch.setattr(llm_client, "random", SimpleNamespace(uniform=fake_uniform))
    monkeypatch.setattr(llm_client, "time", SimpleNamespace(sleep=sleeps.append))

    for attempt in range(4):
        client._sleep(attempt)

    assert uniform_calls == [(0, 0.5), (0, 1.0), (0, 2.0), (0, 2.0)]
    assert sleeps == [0.25, 0.5, 1.0, 1.0]


def test_sleep_does_not_call_sleep_for_zero_delay(monkeypatch):
    client = _client()
    monkeypatch.setattr(llm_client, "random", SimpleNamespace(uniform=lambda low, high: 0.0))
    sleeps: list[float] = []
    monkeypatch.setattr(llm_client, "time", SimpleNamespace(sleep=sleeps.append))

    client._sleep(0)

    assert sleeps == []


def test_with_retries_retries_with_jittered_sleep_and_logs(monkeypatch, caplog):
    client = _client(max_retries=2, backoff_base=1.0, backoff_max=5.0)

    class Transient(Exception):
        pass

    calls: list[int] = []

    def fn():
        calls.append(1)
        raise Transient("upstream hiccup")

    monkeypatch.setattr(client, "_is_retryable", lambda exc: isinstance(exc, Transient))
    # Return the upper bound so the computed delay is the full capped backoff.
    monkeypatch.setattr(llm_client, "random", SimpleNamespace(uniform=lambda low, high: high))
    sleeps: list[float] = []
    monkeypatch.setattr(llm_client, "time", SimpleNamespace(sleep=sleeps.append))

    with (
        caplog.at_level(logging.DEBUG, logger="skill_factory.llm_client"),
        pytest.raises(RetryableLLMError) as excinfo,
    ):
        client._with_retries("chat.completions.create", fn)

    assert len(calls) == 3
    assert sleeps == [1.0, 2.0]
    assert str(excinfo.value) == (
        "chat.completions.create failed after 3 attempt(s): upstream hiccup"
    )
    assert isinstance(excinfo.value.__cause__, Transient)
    warnings = [
        rec.getMessage()
        for rec in caplog.records
        if rec.name == "skill_factory.llm_client" and rec.levelno == logging.WARNING
    ]
    assert len(warnings) == 2
    assert "attempt 1/3" in warnings[0]
    assert "attempt 2/3" in warnings[1]
    debug_messages = [
        rec.getMessage()
        for rec in caplog.records
        if rec.name == "skill_factory.llm_client" and rec.levelno == logging.DEBUG
    ]
    assert "LLMClient retry 1 in 1.00s" in debug_messages
    assert "LLMClient retry 2 in 2.00s" in debug_messages


def test_with_retries_does_not_sleep_on_permanent_failure(monkeypatch):
    client = _client(max_retries=3)
    calls: list[int] = []

    def fn():
        calls.append(1)
        raise ValueError("permanent")

    monkeypatch.setattr(client, "_is_retryable", lambda exc: False)
    sleeps: list[int] = []
    monkeypatch.setattr(client, "_sleep", sleeps.append)

    with pytest.raises(LLMError) as excinfo:
        client._with_retries("op", fn)

    assert calls == [1]
    assert sleeps == []
    assert isinstance(excinfo.value.__cause__, ValueError)


# -- chat / complete / streaming -------------------------------------------


def test_chat_completion_passes_headers_max_tokens_and_usage(monkeypatch):
    fake = _FakeOpenAIClient(lambda _kwargs: _Response("hello", _Usage(3, 4, 7)))
    client = _client(send_app_headers=True, app_title="My App", app_url="https://app.invalid")
    monkeypatch.setattr(client, "_ensure_client", lambda: fake)
    messages = [{"role": "user", "content": "hi"}]

    result = client.chat(messages, model="custom/model", temperature=0.2, max_tokens=128)

    assert fake.chat.completions.calls == [
        {
            "model": "custom/model",
            "messages": messages,
            "temperature": 0.2,
            "extra_headers": {
                "X-Title": "My App",
                "HTTP-Referer": "https://app.invalid",
            },
            "max_tokens": 128,
        }
    ]
    assert result == GenerationResult(
        content="hello",
        model="custom/model",
        usage={"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
    )


def test_chat_defaults_without_headers_usage_or_max_tokens(monkeypatch):
    fake = _FakeOpenAIClient(lambda _kwargs: _Response(None))
    client = _client()
    monkeypatch.setattr(client, "_ensure_client", lambda: fake)
    messages = [{"role": "user", "content": "hi"}]

    result = client.chat(messages, max_tokens=0)

    assert fake.chat.completions.calls == [{"model": "m", "messages": messages, "temperature": 0.7}]
    assert result == GenerationResult(content="", model="m", usage={})


def test_chat_propagates_llm_error_unchanged(monkeypatch):
    err = LLMError("bad config")
    fake = _FakeOpenAIClient(_handler_raises(err))
    client = _client()
    monkeypatch.setattr(client, "_ensure_client", lambda: fake)

    with pytest.raises(LLMError) as excinfo:
        client.chat([{"role": "user", "content": "hi"}])

    assert excinfo.value is err


def test_chat_stream_yields_non_empty_chunks(monkeypatch):
    chunks = [
        _stream_chunk("Hel"),
        _stream_chunk(None),
        SimpleNamespace(choices=[]),
        _stream_chunk("lo"),
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace())]),
    ]
    fake = _FakeOpenAIClient(lambda _kwargs: chunks)
    client = _client()
    monkeypatch.setattr(client, "_ensure_client", lambda: fake)
    messages = [{"role": "user", "content": "hi"}]

    stream = client.chat(messages, max_tokens=64, stream=True)

    assert list(stream) == ["Hel", "lo"]
    assert fake.chat.completions.calls == [
        {
            "model": "m",
            "messages": messages,
            "temperature": 0.7,
            "max_tokens": 64,
            "stream": True,
        }
    ]


def test_stream_create_error_is_wrapped_in_llm_error(monkeypatch):
    fake = _FakeOpenAIClient(_handler_raises(RuntimeError("no connection")))
    client = _client()
    monkeypatch.setattr(client, "_ensure_client", lambda: fake)

    stream = client.chat([{"role": "user", "content": "hi"}], stream=True)

    with pytest.raises(LLMError, match="Stream failed: no connection") as excinfo:
        next(stream)
    assert isinstance(excinfo.value.__cause__, RuntimeError)


def test_stream_iteration_error_is_wrapped_in_llm_error(monkeypatch):
    class BrokenStream:
        def __init__(self) -> None:
            self.emitted = False

        def __iter__(self):
            return self

        def __next__(self):
            if not self.emitted:
                self.emitted = True
                return _stream_chunk("first")
            raise RuntimeError("connection dropped")

    fake = _FakeOpenAIClient(lambda _kwargs: BrokenStream())
    client = _client()
    monkeypatch.setattr(client, "_ensure_client", lambda: fake)

    stream = client.chat([{"role": "user", "content": "hi"}], stream=True)

    assert next(stream) == "first"
    with pytest.raises(LLMError, match="Stream failed: connection dropped") as excinfo:
        next(stream)
    assert isinstance(excinfo.value.__cause__, RuntimeError)


def test_complete_builds_system_user_messages(monkeypatch):
    client = _client()
    captured: dict[str, Any] = {}

    def fake_chat(messages, *, model=None, temperature=0.7, max_tokens=None):
        captured.update(
            messages=messages, model=model, temperature=temperature, max_tokens=max_tokens
        )
        return GenerationResult(content="answer", model=model or "m", usage={"total_tokens": 5})

    monkeypatch.setattr(client, "chat", fake_chat)

    result = client.complete(system="sys", user="usr", model="mm", temperature=0.1, max_tokens=9)

    assert captured == {
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "usr"},
        ],
        "model": "mm",
        "temperature": 0.1,
        "max_tokens": 9,
    }
    assert result.content == "answer"
    assert result.model == "mm"


# -- list_models ------------------------------------------------------------


def test_list_models_fetches_sorts_and_filters_ids(monkeypatch):
    response = _FakeHTTPResponse(
        payload={
            "data": [
                {"id": "z-model"},
                {"id": "a-model"},
                {"name": "missing-id"},
                "not-a-dict",
                {"id": "m-model"},
            ]
        }
    )
    session = _FakeSession(response)
    client = _client(
        api_key="secret",
        base_url="https://api.example.invalid/v1/",
        fallback_models=("fallback",),
        timeout=2.5,
    )
    monkeypatch.setattr(client, "_ensure_session", lambda: session)

    assert client.list_models() == ["a-model", "m-model", "z-model"]
    assert session.calls == [
        {
            "url": "https://api.example.invalid/v1/models",
            "headers": {"Authorization": "Bearer secret"},
            "timeout": 2.5,
        }
    ]


@pytest.mark.parametrize("payload", [{"data": []}, {}, {"data": [{"name": "no-id"}]}])
def test_list_models_uses_fallback_when_provider_returns_no_ids(monkeypatch, payload):
    session = _FakeSession(_FakeHTTPResponse(payload=payload))
    client = _client(fallback_models=("f1", "f2"))
    monkeypatch.setattr(client, "_ensure_session", lambda: session)

    assert client.list_models() == ["f1", "f2"]


def test_list_models_falls_back_and_warns_on_http_error(monkeypatch, caplog):
    response = _FakeHTTPResponse(http_error=RuntimeError("503 service unavailable"))
    session = _FakeSession(response)
    client = _client(fallback_models=("f1",))
    monkeypatch.setattr(client, "_ensure_session", lambda: session)

    with caplog.at_level(logging.WARNING, logger="skill_factory.llm_client"):
        assert client.list_models() == ["f1"]

    messages = [
        rec.getMessage()
        for rec in caplog.records
        if rec.name == "skill_factory.llm_client" and rec.levelno == logging.WARNING
    ]
    assert any("list_models failed (503 service unavailable)" in m for m in messages)
    assert any("curated fallback list" in m for m in messages)


def test_list_models_falls_back_and_warns_on_invalid_json(monkeypatch, caplog):
    response = _FakeHTTPResponse(json_error=ValueError("bad json"))
    client = _client(fallback_models=("f1",))
    monkeypatch.setattr(client, "_ensure_session", lambda: _FakeSession(response))

    with caplog.at_level(logging.WARNING, logger="skill_factory.llm_client"):
        assert client.list_models() == ["f1"]

    messages = [
        rec.getMessage()
        for rec in caplog.records
        if rec.name == "skill_factory.llm_client" and rec.levelno == logging.WARNING
    ]
    assert any("bad json" in m for m in messages)


# -- client_from_settings ---------------------------------------------------


def test_client_from_settings_reads_env_tunables_and_passes_overrides(monkeypatch):
    monkeypatch.setattr(config_module, "load_env", lambda: None)
    monkeypatch.setenv("LLM_TIMEOUT", "12.5")
    monkeypatch.setenv("LLM_MAX_RETRIES", "5")
    settings = Settings(
        provider_id="custom",
        provider_label="Custom",
        api_key="sk-test",
        base_url="https://custom.invalid/v1",
        default_model="dm",
        fallback_models=("a", "b"),
        supports_model_listing=False,
        sends_app_headers=True,
        app_title="Title",
        app_url="https://app.invalid",
    )
    seen: list[dict | None] = []

    def fake_get_settings(overrides=None):
        seen.append(overrides)
        return settings

    monkeypatch.setattr(llm_client, "get_settings", fake_get_settings)

    client = client_from_settings({"provider": "custom"})

    assert seen == [{"provider": "custom"}]
    assert client.timeout == 12.5
    assert client.max_retries == 5
    assert client.api_key == "sk-test"
    assert client.base_url == "https://custom.invalid/v1"
    assert client.default_model == "dm"
    assert client.fallback_models == ("a", "b")
    assert client.supports_model_listing is False
    assert client._extra_headers == {
        "X-Title": "Title",
        "HTTP-Referer": "https://app.invalid",
    }


def test_client_from_settings_invalid_tunables_fall_back_to_defaults(monkeypatch, clean_llm_env):
    monkeypatch.setenv("LLM_PROVIDER", "minimax")
    monkeypatch.setenv("MINIMAX_API_KEY", "mk")
    monkeypatch.setenv("LLM_TIMEOUT", "not-a-number")
    monkeypatch.setenv("LLM_MAX_RETRIES", "not-an-int")

    client = client_from_settings()

    assert client.timeout == DEFAULT_TIMEOUT
    assert client.max_retries == DEFAULT_MAX_RETRIES
    assert client.api_key == "mk"


def test_client_from_settings_uses_provider_defaults_and_overrides(monkeypatch, clean_llm_env):
    monkeypatch.setenv("LLM_PROVIDER", "minimax")

    client = client_from_settings({"api_key": "mk", "default_model": "MiniMax-Custom"})

    assert client.api_key == "mk"
    assert client.base_url == "https://api.minimax.io/v1"
    assert client.default_model == "MiniMax-Custom"
    assert client.fallback_models == (
        "MiniMax-M3",
        "MiniMax-M2.1",
        "MiniMax-M1",
        "MiniMax-Text-01",
    )
    assert client.supports_model_listing is False
    assert client._extra_headers == {}
    assert client.timeout == DEFAULT_TIMEOUT
    assert client.max_retries == DEFAULT_MAX_RETRIES


def test_client_from_settings_openrouter_headers_from_env(monkeypatch, clean_llm_env):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setenv("APP_TITLE", "My Factory")
    monkeypatch.setenv("APP_URL", "https://factory.invalid")

    client = client_from_settings()

    assert client.api_key == "or-key"
    assert client.base_url == "https://openrouter.ai/api/v1"
    assert client.default_model == "anthropic/claude-sonnet-4.6"
    assert client.supports_model_listing is True
    assert client._extra_headers == {
        "X-Title": "My Factory",
        "HTTP-Referer": "https://factory.invalid",
    }
