"""Tests for multi-provider LLM registry, session BYOK, anti-SSRF, quota guard, and 7d costs."""

from __future__ import annotations

import ast
import datetime
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import httpx
import memory_store as plain_memory_store
import pytest
import react_liveops_agent as plain_react_agent
import streamlit as st
import text_to_sql_demo as plain_t2s
from streamlit.testing.v1 import AppTest

import ai_demo.app as app
import ai_demo.auth as auth
import ai_demo.dashboard_data as dashboard_data
import ai_demo.memory_store as pkg_memory_store
import ai_demo.observability as observability
import ai_demo.react_liveops_agent as react_agent
import ai_demo.text_to_sql_demo as t2s

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DUMMY_PROJECT_ID = "ci-dummy-project"
TEST_BYOK_SECRET = "sk-byok-super-secret-value-998877"
_SIMPLIFIED_ONLY_CHARS = set(
    "这们为对设历记显获请暂删仅关卡币汇营长氪劝与个业东丝严两丧丰临举义乌乐习书买乱争于亏云亚产亲"
)


def _mock_public_dns(monkeypatch: pytest.MonkeyPatch, ip: str = "93.184.216.34") -> None:
    """Stub socket.getaddrinfo to resolve any hostname to a public IPv4 address."""

    def _fake_getaddrinfo(*args: Any, **kwargs: Any) -> list[Any]:
        del args, kwargs
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


def _make_openai_response(
    text: str = "テスト回答",
    *,
    tool_calls: list[Any] | None = None,
    prompt_tokens: int = 100,
    completion_tokens: int = 40,
) -> SimpleNamespace:
    msg = SimpleNamespace(content=text, tool_calls=tool_calls or [])
    usage = SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=usage)


def _clear_all_provider_envs(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "LLM_PROVIDER",
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_MODEL",
        "OPENROUTER_API_KEY",
        "OPENROUTER_MODEL",
        "CUSTOM_LLM_API_KEY",
        "CUSTOM_LLM_BASE_URL",
        "CUSTOM_LLM_MODEL",
        "DAILY_USER_QUERY_LIMIT",
        "DAILY_PLATFORM_LLM_BUDGET_USD",
    ):
        monkeypatch.delenv(var, raising=False)


# ---------------------------------------------------------------------------
# 1. Provider Registry & Server Provider Discovery
# ---------------------------------------------------------------------------


def test_provider_registry_and_server_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify all 5 registered providers and strict server-side configuration filtering."""
    _clear_all_provider_envs(monkeypatch)
    assert t2s.SUPPORTED_LLM_PROVIDERS == ("gemini", "deepseek", "openai", "openrouter", "custom")
    assert set(t2s.LLM_PROVIDER_REGISTRY.keys()) == set(t2s.SUPPORTED_LLM_PROVIDERS)
    assert t2s.LLM_PROVIDER_REGISTRY["openai"].default_base_url == "https://api.openai.com/v1"
    assert t2s.LLM_PROVIDER_REGISTRY["openai"].default_model == "gpt-4o-mini"
    assert (
        t2s.LLM_PROVIDER_REGISTRY["openrouter"].default_base_url == "https://openrouter.ai/api/v1"
    )
    assert t2s.LLM_PROVIDER_REGISTRY["openrouter"].default_model == "openai/gpt-4o-mini"
    assert t2s.LLM_PROVIDER_REGISTRY["deepseek"].default_base_url == "https://api.deepseek.com"
    assert t2s.list_configured_server_providers() == ()

    monkeypatch.setenv("GOOGLE_API_KEY", "g-key")
    monkeypatch.setenv("OPENAI_API_KEY", "o-key")
    assert t2s.list_configured_server_providers() == ("gemini", "openai")

    monkeypatch.delenv("GOOGLE_API_KEY")
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    assert t2s.list_configured_server_providers() == ("gemini", "openai", "openrouter")

    # Custom requires key + valid HTTPS base_url + model
    monkeypatch.setenv("CUSTOM_LLM_API_KEY", "c-key")
    monkeypatch.setenv("CUSTOM_LLM_BASE_URL", "http://127.0.0.1:8000/v1")
    monkeypatch.setenv("CUSTOM_LLM_MODEL", "llama-3.1")
    assert "custom" not in t2s.list_configured_server_providers()

    monkeypatch.setenv("CUSTOM_LLM_BASE_URL", "https://llm.example.com/v1")
    monkeypatch.delenv("CUSTOM_LLM_MODEL")
    assert "custom" not in t2s.list_configured_server_providers()

    monkeypatch.setenv("CUSTOM_LLM_MODEL", "llama-3.1")
    assert t2s.list_configured_server_providers() == ("gemini", "openai", "openrouter", "custom")


# ---------------------------------------------------------------------------
# 2. Anti-SSRF Validation Matrix for LLM Base URLs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "http://api.openai.com/v1",
        "ftp://api.openai.com/v1",
        "https://user:pass@api.example.com/v1",
        "https://localhost/v1",
        "https://sub.localhost/v1",
        "https://llm.local/v1",
        "https://llm.internal/v1",
        "https://llm.localdomain/v1",
        "https://metadata.google.internal/computeMetadata/v1",
        "https://metadata.goog/v1",
        "https://127.0.0.1/v1",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.1/v1",
        "https://172.16.5.4/v1",
        "https://192.168.1.10/v1",
        "https://0.0.0.0/v1",
        "https://[::1]/v1",
        "https://[::ffff:127.0.0.1]/v1",
        "https://[::ffff:169.254.169.254]/v1",
        "https://[fe80::1]/v1",
        "https://[fc00::1]/v1",
        "https://224.0.0.1/v1",
        "https://intranet/v1",
        "https://api.example.com/v1\nX-Injected: 1",
        "https://api.example.com:99999/v1",
        "https://[fe80::1%25eth0]/v1",
        "https://api.example.com/v1?api_key=leak",
        "https://api.example.com/v1#section",
    ],
)
def test_validate_llm_base_url_rejects_ssrf_matrix(bad_url: str) -> None:
    """Reject HTTP, userinfo, query/fragment, local/internal domains, and non-global IPs."""
    with pytest.raises(ValueError):
        t2s.validate_llm_base_url(bad_url, resolve_dns=False)


@pytest.mark.parametrize("redirect_code", [301, 302, 307, 308])
def test_safe_llm_http_transport_blocks_redirects_userinfo_and_pins_ip(
    monkeypatch: pytest.MonkeyPatch,
    redirect_code: int,
) -> None:
    """Verify redirect blocking, userinfo rejection, DNS rebinding guard, and IP pinning."""
    _mock_public_dns(monkeypatch, "93.184.216.34")
    captured_requests: list[httpx.Request] = []
    closed_flag = {"closed": False}

    def _fake_super_handle(self: Any, req: httpx.Request) -> httpx.Response:
        del self
        captured_requests.append(req)
        resp = httpx.Response(
            status_code=redirect_code,
            headers={"Location": "http://169.254.169.254/latest/meta-data/"},
        )
        orig_close = resp.close

        def _wrapped_close() -> None:
            closed_flag["closed"] = True
            orig_close()

        resp.close = _wrapped_close  # type: ignore[method-assign]
        return resp

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _fake_super_handle)

    transport = t2s._SafeLlmHttpTransport()
    try:
        req = httpx.Request("POST", "https://custom.example.com:8443/v1/chat/completions")
        with pytest.raises(ValueError, match="redirect"):
            transport.handle_request(req)
        assert closed_flag["closed"] is True
        assert len(captured_requests) == 1
        pinned = captured_requests[0]
        assert pinned.url.host == "93.184.216.34"
        assert pinned.url.port == 8443
        assert pinned.extensions.get("sni_hostname") == "custom.example.com"
        assert pinned.headers.get("host") == "custom.example.com:8443"

        # Userinfo in request URL must be rejected even though httpx strips it from netloc
        userinfo_req = httpx.Request("POST", "https://user:pass@custom.example.com/v1/chat")
        with pytest.raises(ValueError, match="userinfo"):
            transport.handle_request(userinfo_req)

        # Private DNS rebinding at dispatch time must be blocked before contacting super()
        _mock_public_dns(monkeypatch, "10.0.0.5")
        rebind_req = httpx.Request("POST", "https://rebind.example.com/v1/chat/completions")
        with pytest.raises(ValueError, match="non-public IP"):
            transport.handle_request(rebind_req)
        assert len(captured_requests) == 1
    finally:
        transport.close()


@pytest.mark.parametrize("private_ip", ["10.1.2.3", "127.0.0.1", "169.254.169.254", "::1"])
def test_validate_llm_base_url_rejects_private_dns_and_allows_public(
    monkeypatch: pytest.MonkeyPatch,
    private_ip: str,
) -> None:
    """Verify DNS resolution results are checked for global routability."""

    def _private_dns(*args: Any, **kwargs: Any) -> list[Any]:
        del args, kwargs
        family = socket.AF_INET6 if ":" in private_ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (private_ip, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _private_dns)
    with pytest.raises(ValueError, match="non-public IP"):
        t2s.validate_llm_base_url("https://evil.example.com/v1", resolve_dns=True)

    _mock_public_dns(monkeypatch, "93.184.216.34")
    assert (
        t2s.validate_llm_base_url("https://custom.example.com:8443/v1/", resolve_dns=True)
        == "https://custom.example.com:8443/v1"
    )

    def _fail_dns(*args: Any, **kwargs: Any) -> list[Any]:
        raise socket.gaierror("DNS failed")

    monkeypatch.setattr(socket, "getaddrinfo", _fail_dns)
    with pytest.raises(ValueError, match="DNS resolution failed"):
        t2s.validate_llm_base_url("https://unresolvable.example.com/v1", resolve_dns=True)


# ---------------------------------------------------------------------------
# 3. BYOK Config Secret Hygiene & Unified OpenAI-Compatible Calls
# ---------------------------------------------------------------------------


def test_byok_config_hides_api_key_and_validates_custom_fields() -> None:
    """API key must never appear in repr() or str() of LlmByokConfig."""
    cfg = t2s.LlmByokConfig(
        provider="custom",
        api_key=TEST_BYOK_SECRET,
        base_url="https://api.example.com/v1/",
        model="my-custom-model",
    )
    assert TEST_BYOK_SECRET not in repr(cfg)
    assert TEST_BYOK_SECRET not in str(cfg)
    assert cfg.base_url == "https://api.example.com/v1"
    assert "[REDACTED]" in str(cfg)
    assert TEST_BYOK_SECRET not in app._redact_byok_secret(f"err: {TEST_BYOK_SECRET}", cfg)

    fake_state: dict[str, Any] = {k: f"val-{k}" for k in app._BYOK_SESSION_KEYS}
    fake_state["keep_me"] = "ok"
    app_st_orig = app.st
    app.st = SimpleNamespace(session_state=fake_state)  # type: ignore[assignment]
    try:
        app._clear_byok_state()
    finally:
        app.st = app_st_orig
    assert fake_state == {"keep_me": "ok"}

    with pytest.raises(ValueError):
        t2s.LlmByokConfig(provider="custom", api_key="k", base_url="", model="m")
    with pytest.raises(ValueError):
        t2s.LlmByokConfig(
            provider="custom",
            api_key="k",
            base_url="https://api.example.com/v1",
            model="",
        )
    with pytest.raises(ValueError):
        t2s.LlmByokConfig(
            provider="custom",
            api_key="k",
            base_url="http://127.0.0.1:8000/v1",
            model="m",
        )


@pytest.mark.parametrize(
    ("provider", "expected_url", "expected_model"),
    [
        ("openai", "https://api.openai.com/v1", "gpt-4o-mini"),
        ("openrouter", "https://openrouter.ai/api/v1", "openai/gpt-4o-mini"),
        ("custom", "https://gateway.example.com/v1", "my-org/my-model"),
    ],
)
def test_unified_openai_compatible_calls_and_temperature_clamping(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    expected_url: str,
    expected_model: str,
) -> None:
    """Verify call_llm_with_meta, generate_sql, summarize, and KB-only route cleanly."""
    _clear_all_provider_envs(monkeypatch)
    _mock_public_dns(monkeypatch)

    recorded_clients: list[dict[str, Any]] = []
    recorded_creates: list[dict[str, Any]] = []

    class _FakeOpenAI:
        def __init__(
            self,
            *,
            base_url: str,
            api_key: str,
            timeout: float | None = None,
            http_client: httpx.Client | None = None,
        ) -> None:
            recorded_clients.append(
                {
                    "base_url": base_url,
                    "api_key": api_key,
                    "timeout": timeout,
                    "http_client": http_client,
                }
            )
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **kwargs: Any) -> SimpleNamespace:
            recorded_creates.append(kwargs)
            return _make_openai_response("SELECT 1")

    monkeypatch.setattr(t2s, "OpenAI", _FakeOpenAI)
    monkeypatch.setattr(t2s, "fetch_jp_appstore_top_grossing_games", lambda: "Rankings")

    byok = t2s.LlmByokConfig(
        provider=provider,
        api_key=TEST_BYOK_SECRET,
        base_url=expected_url if provider == "custom" else "",
        model=expected_model if provider == "custom" else "",
    )

    res = t2s.call_llm_with_meta("ping", temperature=0.9, byok_config=byok)
    assert res.provider == provider
    assert res.model == expected_model
    assert res.used_fallback is False
    assert recorded_clients[-1]["base_url"] == expected_url
    assert recorded_clients[-1]["api_key"] == TEST_BYOK_SECRET
    http_client = recorded_clients[-1]["http_client"]
    assert isinstance(http_client, httpx.Client)
    assert http_client.follow_redirects is False
    assert isinstance(http_client._transport, t2s._SafeLlmHttpTransport)
    assert http_client.is_closed is True
    assert recorded_creates[-1]["temperature"] == t2s.MAX_ANALYTICAL_TEMPERATURE

    sql_res = t2s.generate_sql_with_meta(
        DUMMY_PROJECT_ID,
        "models: []",
        "DAU?",
        byok_config=byok,
        model_override="override-model-v2",
    )
    assert sql_res.model == "override-model-v2"
    assert recorded_creates[-1]["model"] == "override-model-v2"

    sum_res = t2s.summarize_answer_with_meta(
        "DAU?",
        "SELECT 1",
        [{"dau": 10}],
        byok_config=byok,
    )
    assert sum_res.provider == provider
    assert recorded_creates[-1]["temperature"] == t2s.MAX_ANALYTICAL_TEMPERATURE

    kb_res = t2s.answer_kb_only_with_meta("SOP?", byok_config=byok)
    assert kb_res.provider == provider

    with pytest.raises(ValueError, match="does not match"):
        t2s.call_llm_with_meta("ping", provider="gemini", byok_config=byok)


def test_byok_gemini_uses_memory_key_and_never_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BYOK Gemini passes api_key explicitly and never falls back to hosted DeepSeek."""
    _clear_all_provider_envs(monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "platform-deepseek-key")

    captured_client_kwargs: list[dict[str, Any]] = []
    ds_called = {"n": 0}

    class _FakeGenaiClient:
        def __init__(self, **kwargs: Any) -> None:
            captured_client_kwargs.append(kwargs)
            self.models = SimpleNamespace(generate_content=self._gen)

        def _gen(self, **kwargs: Any) -> SimpleNamespace:
            if kwargs.get("contents") == "trigger-503":
                raise TimeoutError("503 Service Unavailable")
            return SimpleNamespace(text="Gemini BYOK OK")

    monkeypatch.setattr(t2s.genai, "Client", _FakeGenaiClient)
    monkeypatch.setattr(
        t2s,
        "_call_deepseek",
        lambda *a, **k: ds_called.__setitem__("n", ds_called["n"] + 1) or "should-not-happen",
    )

    byok = t2s.LlmByokConfig(
        provider="gemini",
        api_key=TEST_BYOK_SECRET,
        model="gemini-3.8-flash",
    )
    res = t2s.call_llm_with_meta("hello", byok_config=byok)
    assert res.text == "Gemini BYOK OK"
    assert res.provider == "gemini"
    assert captured_client_kwargs[0]["api_key"] == TEST_BYOK_SECRET

    with pytest.raises(TimeoutError, match="503"):
        t2s.call_llm_with_meta("trigger-503", byok_config=byok)
    assert ds_called["n"] == 0


def test_byok_gemini_disables_vertexai_inheritance_when_env_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When GOOGLE_GENAI_USE_VERTEXAI=true, Gemini BYOK explicitly forces vertexai=False."""
    _clear_all_provider_envs(monkeypatch)
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    captured_t2s_kwargs: list[dict[str, Any]] = []
    captured_react_kwargs: list[dict[str, Any]] = []

    class _FakeT2SGenaiClient:
        def __init__(self, **kwargs: Any) -> None:
            captured_t2s_kwargs.append(kwargs)
            self.models = SimpleNamespace(
                generate_content=lambda **kw: SimpleNamespace(text="T2S Gemini BYOK")
            )

    class _FakeReactGenaiClient:
        def __init__(self, **kwargs: Any) -> None:
            captured_react_kwargs.append(kwargs)
            self.models = SimpleNamespace(
                generate_content=lambda **kw: SimpleNamespace(
                    text="ReAct Gemini BYOK",
                    function_calls=[],
                    candidates=[],
                    usage_metadata=None,
                )
            )

    monkeypatch.setattr(t2s.genai, "Client", _FakeT2SGenaiClient)
    t2s_out = t2s._call_gemini("hello", 0.0, api_key=TEST_BYOK_SECRET)
    assert t2s_out == "T2S Gemini BYOK"
    assert captured_t2s_kwargs[0]["api_key"] == TEST_BYOK_SECRET
    assert captured_t2s_kwargs[0]["vertexai"] is False

    monkeypatch.setattr(react_agent.genai, "Client", _FakeReactGenaiClient)
    byok = t2s.LlmByokConfig(provider="gemini", api_key=TEST_BYOK_SECRET)
    react_out = react_agent._step_gemini(
        "sys",
        [],
        timeout_seconds=10.0,
        allow_tools=False,
        step_idx=1,
        byok_config=byok,
    )
    assert react_out.text == "ReAct Gemini BYOK"
    assert captured_react_kwargs[0]["api_key"] == TEST_BYOK_SECRET
    assert captured_react_kwargs[0]["vertexai"] is False


# ---------------------------------------------------------------------------
# 4. ReAct Agent Unified OpenAI-Compatible Tool Calling & Zero Global Cache
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("provider", ["openai", "openrouter", "custom"])
def test_react_agent_openai_compatible_tool_calling_and_no_byok_caching(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    provider: str,
) -> None:
    """ReAct executes tool calls via unified OpenAI path, logs actor/is_byok, skips cache."""
    _clear_all_provider_envs(monkeypatch)
    _mock_public_dns(monkeypatch)
    react_agent._reset_llm_client_cache()

    calls: list[dict[str, Any]] = []
    turn_state = {"count": 0}

    class _FakeOpenAI:
        def __init__(
            self,
            *,
            base_url: str,
            api_key: str,
            http_client: httpx.Client | None = None,
        ) -> None:
            calls.append(
                {
                    "base_url": base_url,
                    "api_key": api_key,
                    "http_client": http_client,
                }
            )
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **kwargs: Any) -> SimpleNamespace:
            turn_state["count"] += 1
            if turn_state["count"] == 1:
                tc = SimpleNamespace(
                    id="call_1",
                    function=SimpleNamespace(name="get_dbt_schema", arguments="{}"),
                )
                return _make_openai_response(
                    "", tool_calls=[tc], prompt_tokens=120, completion_tokens=20
                )
            return _make_openai_response(
                "分析完了：正常です。",
                prompt_tokens=200,
                completion_tokens=60,
            )

    monkeypatch.setattr(react_agent, "OpenAI", _FakeOpenAI)
    tstore = observability.TelemetryStore(local_dir=tmp_path)
    byok = t2s.LlmByokConfig(
        provider=provider,
        api_key=TEST_BYOK_SECRET,
        base_url="https://custom-llm.example.com/v1" if provider == "custom" else "",
        model="custom-react-model" if provider == "custom" else "gpt-4o-mini",
    )

    result = react_agent.run_react_agent(
        question="スキーマを確認して要約して",
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
        actor_id="uid_0123456789abcdef",
        telemetry_store=tstore,
        byok_config=byok,
    )
    assert result["answer"] == "分析完了：正常です。"
    assert result["model_used"].startswith(f"{provider}/")
    assert result["tool_trace"][0]["tool"] == "get_dbt_schema"
    assert result["is_byok"] is True
    assert result["actor_id"] == "uid_0123456789abcdef"
    assert len(calls) == 2
    for call_info in calls:
        hc = call_info["http_client"]
        assert isinstance(hc, httpx.Client)
        assert hc.follow_redirects is False
        assert isinstance(
            hc._transport, (t2s._SafeLlmHttpTransport, plain_t2s._SafeLlmHttpTransport)
        )
        assert hc.is_closed is True

    # Module-level client caches must remain empty for BYOK runs!
    assert react_agent._OPENAI_CLIENT_CACHE == {}
    assert react_agent._GEMINI_CLIENT_CACHE == {}

    # Telemetry file must contain is_byok=true, actor_id, and zero secret key leakage
    jsonl_path = tmp_path / "observability" / "chrono_quest" / "agent_runs.jsonl"
    raw = jsonl_path.read_text(encoding="utf-8")
    assert TEST_BYOK_SECRET not in raw
    entry = json.loads(raw.strip())
    assert entry["is_byok"] is True
    assert entry["actor_id"] == "uid_0123456789abcdef"


def test_react_agent_step_deepseek_alias_works(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure legacy _step_deepseek remains callable and delegates cleanly."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test-key")
    react_agent._reset_llm_client_cache()

    class _FakeOpenAI:
        def __init__(self, *, base_url: str, api_key: str) -> None:
            assert base_url == t2s.DEEPSEEK_BASE_URL
            assert api_key == "ds-test-key"
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=lambda **kw: _make_openai_response("DS OK"))
            )

    monkeypatch.setattr(react_agent, "OpenAI", _FakeOpenAI)
    out = react_agent._step_deepseek("sys", "q", [], timeout_seconds=10.0, allow_tools=True)
    assert out.text == "DS OK"


# ---------------------------------------------------------------------------
# 5. Pricing, Daily Quota Circuit Breaker (JST), & 7-Day Cost Leaderboard
# ---------------------------------------------------------------------------


def test_pricing_rules_and_legacy_telemetry_compat() -> None:
    """Verify conservative OpenAI/OpenRouter/Anthropic rates and legacy JSONL compatibility."""
    assert observability.estimate_llm_cost_usd("openai/gpt-4o-mini", 1_000_000, 1_000_000) == (
        pytest.approx(0.75, abs=1e-6)
    )
    assert observability.estimate_llm_cost_usd("openai/gpt-4o", 1_000_000, 1_000_000) == (
        pytest.approx(12.50, abs=1e-6)
    )
    assert observability.estimate_llm_cost_usd("openai/o3-mini", 1_000_000, 1_000_000) == (
        pytest.approx(5.50, abs=1e-6)
    )
    assert observability.estimate_llm_cost_usd(
        "openrouter/anthropic/claude-3.5-sonnet",
        1_000_000,
        1_000_000,
    ) == pytest.approx(18.00, abs=1e-6)

    legacy = observability.AgentRunTelemetry.from_dict(
        {
            "timestamp_utc": "2026-12-10T00:00:00+00:00",
            "game_id": "chrono_quest",
        }
    )
    assert legacy.actor_id == ""
    assert legacy.is_byok is False


def test_daily_quota_env_parsing_jst_reset_and_byok_bypass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify quota limits enforce per-user/platform caps per JST day and BYOK bypasses."""
    _clear_all_provider_envs(monkeypatch)
    monkeypatch.setenv("DAILY_USER_QUERY_LIMIT", "not-an-int")
    monkeypatch.setenv("DAILY_PLATFORM_LLM_BUDGET_USD", "NaN")
    assert observability.get_daily_user_query_limit() is None
    assert observability.get_daily_platform_llm_budget_usd() is None
    err_out = capsys.readouterr().err
    assert "DAILY_USER_QUERY_LIMIT" in err_out
    assert "DAILY_PLATFORM_LLM_BUDGET_USD" in err_out

    monkeypatch.setenv("DAILY_USER_QUERY_LIMIT", "0")
    monkeypatch.setenv("DAILY_PLATFORM_LLM_BUDGET_USD", "0")
    assert observability.get_daily_user_query_limit() is None
    assert observability.get_daily_platform_llm_budget_usd() is None
    assert capsys.readouterr().err == ""

    monkeypatch.setenv("DAILY_USER_QUERY_LIMIT", "-3")
    monkeypatch.setenv("DAILY_PLATFORM_LLM_BUDGET_USD", "-1.5")
    assert observability.get_daily_user_query_limit() is None
    assert observability.get_daily_platform_llm_budget_usd() is None
    neg_err = capsys.readouterr().err
    assert "Negative DAILY_USER_QUERY_LIMIT" in neg_err
    assert "Negative DAILY_PLATFORM_LLM_BUDGET_USD" in neg_err

    store = observability.TelemetryStore(local_dir=tmp_path)
    # 2026-12-19 14:59:59 UTC == 2026-12-19 23:59:59 JST (previous day)
    # 2026-12-19 15:00:00 UTC == 2026-12-20 00:00:00 JST (today)
    store.record(
        observability.AgentRunTelemetry(
            timestamp_utc="2026-12-19T14:59:59+00:00",
            game_id="chrono_quest",
            tool_backend="local",
            model_used="gemini/gemini-3.8-flash",
            fallback_triggered=False,
            tool_calls_count=1,
            bytes_billed_total=0,
            elapsed_seconds=1.0,
            input_tokens=1_000_000,
            output_tokens=0,
            actor_id="uid_aaa",
            is_byok=False,
        )
    )
    # Two hosted runs on JST 2026-12-20 across two games for uid_aaa
    for gid, ts in (
        ("chrono_quest", "2026-12-19T15:00:00+00:00"),
        ("star_blade", "2026-12-20T03:00:00+00:00"),
    ):
        store.record(
            observability.AgentRunTelemetry(
                timestamp_utc=ts,
                game_id=gid,
                tool_backend="local",
                model_used="openai/gpt-4o",
                fallback_triggered=False,
                tool_calls_count=1,
                bytes_billed_total=0,
                elapsed_seconds=1.0,
                input_tokens=100_000,  # $0.25 each
                output_tokens=0,
                actor_id="uid_aaa",
                is_byok=False,
            )
        )
    # One BYOK run today must NOT consume hosted quota or budget
    store.record(
        observability.AgentRunTelemetry(
            timestamp_utc="2026-12-20T04:00:00+00:00",
            game_id="chrono_quest",
            tool_backend="local",
            model_used="openai/gpt-4o",
            fallback_triggered=False,
            tool_calls_count=1,
            bytes_billed_total=0,
            elapsed_seconds=1.0,
            input_tokens=2_000_000,
            output_tokens=0,
            actor_id="uid_aaa",
            is_byok=True,
        )
    )

    now_utc = datetime.datetime(2026, 12, 20, 6, 0, 0, tzinfo=datetime.UTC)
    monkeypatch.setenv("DAILY_USER_QUERY_LIMIT", "2")
    monkeypatch.setenv("DAILY_PLATFORM_LLM_BUDGET_USD", "10.0")

    blocked = observability.evaluate_daily_platform_quota(
        store,
        actor_id="uid_aaa",
        game_ids=["chrono_quest", "star_blade"],
        now_utc=now_utc,
        is_byok=False,
    )
    assert blocked.allowed is False
    assert blocked.reason == "user_query_limit_exceeded"
    assert blocked.user_queries_today == 2
    assert blocked.platform_cost_today_usd == pytest.approx(0.50, abs=1e-6)
    assert "JST 0:00" in blocked.message_ja
    assert "BYOK" in blocked.message_ja

    # Different user still allowed under per-user limit
    other_ok = observability.evaluate_daily_platform_quota(
        store,
        actor_id="uid_bbb",
        game_ids=["chrono_quest", "star_blade"],
        now_utc=now_utc,
        is_byok=False,
    )
    assert other_ok.allowed is True

    # Platform budget cap blocks everyone on hosted quota
    monkeypatch.setenv("DAILY_USER_QUERY_LIMIT", "100")
    monkeypatch.setenv("DAILY_PLATFORM_LLM_BUDGET_USD", "0.40")
    budget_blocked = observability.evaluate_daily_platform_quota(
        store,
        actor_id="uid_bbb",
        game_ids=["chrono_quest", "star_blade"],
        now_utc=now_utc,
        is_byok=False,
    )
    assert budget_blocked.allowed is False
    assert budget_blocked.reason == "platform_budget_exceeded"
    assert "JST 0:00" in budget_blocked.message_ja

    # BYOK bypasses both caps cleanly
    bypassed = observability.evaluate_daily_platform_quota(
        store,
        actor_id="uid_aaa",
        game_ids=["chrono_quest", "star_blade"],
        now_utc=now_utc,
        is_byok=True,
    )
    assert bypassed.allowed is True
    assert bypassed.reason == "byok_bypass"


def test_summarize_7d_cost_leaderboard_window_masking_and_sorting(tmp_path: Path) -> None:
    """Include exactly 7 JST calendar days, mask PII, normalize blanks, and sort descending."""
    store = observability.TelemetryStore(local_dir=tmp_path)
    now_utc = datetime.datetime(2026, 12, 20, 3, 0, 0, tzinfo=datetime.UTC)  # 12:00 JST

    # 8th calendar day ago (2026-12-13 JST) -> excluded
    store.record(
        observability.AgentRunTelemetry(
            timestamp_utc="2026-12-13T14:59:00+00:00",  # 2026-12-13 23:59 JST
            game_id="chrono_quest",
            tool_backend="local",
            model_used="openai/gpt-4o",
            fallback_triggered=False,
            tool_calls_count=1,
            bytes_billed_total=0,
            elapsed_seconds=1.0,
            input_tokens=5_000_000,
            output_tokens=0,
            actor_id="uid_old",
            is_byok=False,
        )
    )
    # Exactly 7th day boundary (2026-12-14 00:00 JST) -> included
    store.record(
        observability.AgentRunTelemetry(
            timestamp_utc="2026-12-13T15:00:00+00:00",
            game_id="star_blade",
            tool_backend="local",
            model_used="openai/gpt-4o",
            fallback_triggered=False,
            tool_calls_count=1,
            bytes_billed_total=0,
            elapsed_seconds=1.0,
            input_tokens=1_000_000,  # $2.50 hosted
            output_tokens=0,
            actor_id="",
            is_byok=False,
        )
    )
    # BYOK run with raw email actor_id -> email MUST be masked
    store.record(
        observability.AgentRunTelemetry(
            timestamp_utc="2026-12-20T01:00:00+00:00",
            game_id="chrono_quest",
            tool_backend="local",
            model_used="openai/gpt-4o",
            fallback_triggered=False,
            tool_calls_count=1,
            bytes_billed_total=0,
            elapsed_seconds=1.0,
            input_tokens=2_000_000,  # $5.00 BYOK
            output_tokens=0,
            actor_id="alice@example.com",
            is_byok=True,
        )
    )

    board = observability.summarize_7d_cost_leaderboard(
        store,
        ["chrono_quest", "star_blade"],
        now_utc=now_utc,
    )
    by_game = board["by_game"]
    assert [r["game_id"] for r in by_game] == ["chrono_quest", "star_blade"]
    assert by_game[0]["byok_runs"] == 1
    assert by_game[0]["hosted_runs"] == 0
    assert by_game[0]["estimated_cost_usd"] == pytest.approx(5.0, abs=1e-6)
    assert by_game[0]["hosted_cost_usd"] == 0.0
    assert by_game[1]["hosted_cost_usd"] == pytest.approx(2.5, abs=1e-6)

    by_actor = board["by_actor"]
    assert [r["actor_id"] for r in by_actor] == ["[MASKED_EMAIL]", "unknown"]
    assert "alice@example.com" not in json.dumps(board, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 6. Streamlit AppTest: Provider Filter, BYOK SSRF, Quota Block, 7d Tables
# ---------------------------------------------------------------------------


def _patch_offline_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("ENABLE_BACKGROUND_COPILOT", "false")
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(pkg_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())
    monkeypatch.setattr(
        dashboard_data,
        "load_dashboard_bundle",
        lambda **kwargs: dashboard_data.DashboardBundle(
            status="empty",
            status_message="",
            game_id=kwargs.get("game_id", "chrono_quest"),
            days=kwargs.get("days", 7),
            latest_metric_date="",
            kpi_daily_df=dashboard_data.pd.DataFrame(),
            kpi_forecast_df=dashboard_data.pd.DataFrame(),
            churn_distribution_df=dashboard_data.pd.DataFrame(),
            high_risk_players_df=dashboard_data.pd.DataFrame(),
            stage_metrics_df=dashboard_data.pd.DataFrame(),
            appstore_ranking_df=dashboard_data.pd.DataFrame(),
            total_bytes_billed=0,
            section_errors={},
        ),
    )


def test_apptest_sidebar_provider_filter_byok_ssrf_and_7d_leaderboards(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify configured-only providers, BYOK 5-provider unlock, SSRF alert, and 7d tables."""
    _clear_all_provider_envs(monkeypatch)
    _patch_offline_app(monkeypatch, tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gem")
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-oa")
    monkeypatch.setenv("DAILY_USER_QUERY_LIMIT", "1")

    tstore = observability.TelemetryStore(local_dir=tmp_path)
    tstore.record(
        observability.AgentRunTelemetry(
            timestamp_utc=datetime.datetime.now(datetime.UTC).isoformat(),
            game_id="chrono_quest",
            tool_backend="local",
            model_used="openai/gpt-4o-mini",
            fallback_triggered=False,
            tool_calls_count=1,
            bytes_billed_total=0,
            elapsed_seconds=0.5,
            input_tokens=10_000,
            output_tokens=2_000,
            actor_id=app.DEFAULT_ACTOR_ID,
            is_byok=False,
        )
    )

    react_spy = MagicMock(
        return_value={
            "trace_id": "byoktrace1",
            "answer": "BYOK で回答しました。",
            "model_used": "openai/gpt-4o-mini",
            "fallback_triggered": False,
            "tool_trace": [],
            "bytes_billed_total": 0,
            "elapsed_seconds": 0.1,
            "input_tokens": 50,
            "output_tokens": 20,
            "llm_steps": 1,
        }
    )
    monkeypatch.setattr(react_agent, "run_react_agent", react_spy)
    monkeypatch.setattr(plain_react_agent, "run_react_agent", react_spy)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        assert not at.exception
        # Only Gemini + OpenAI are shown by default
        assert len(at.sidebar.segmented_control(key="llm_provider_control").options) == 2

        # Enable BYOK -> all 5 providers become selectable
        at.sidebar.toggle(key="byok_enabled").set_value(True).run()
        assert not at.exception
        assert len(at.sidebar.segmented_control(key="llm_provider_control").options) == 5

        # Switch to custom and input SSRF URL -> instant pure-Japanese error
        at.sidebar.segmented_control(key="llm_provider_control").set_value("custom").run()
        at.sidebar.text_input(key="byok_api_key").set_value(TEST_BYOK_SECRET).run()
        at.sidebar.text_input(key="byok_base_url").set_value("http://127.0.0.1:8000/v1").run()
        assert any("URL 検証エラー" in e.value for e in at.sidebar.error)

        # Switching BYOK provider clears stale custom base_url to prevent key misrouting
        at.sidebar.segmented_control(key="llm_provider_control").set_value("openai").run()
        assert not at.exception
        assert at.sidebar.text_input(key="byok_base_url").value == ""

        # Clear button wipes BYOK keys from session_state
        at.sidebar.button(key="byok_clear_btn").click().run()
        assert not at.exception
        assert not at.session_state.get("byok_enabled", False)
        assert not at.session_state.get("byok_api_key", "")

        # Navigate to Copilot & submit -> blocked by daily quota (1/1) without calling ReAct!
        at.segmented_control(key="active_view").set_value(app.VIEW_COPILOT).run()
        at.chat_input(key="chat_input").set_value("昨日の売上を教えて").run()
        assert not at.exception
        assert react_spy.call_count == 0
        assert any("JST 0:00" in w.value for w in at.warning)

        # Open Ops -> FinOps -> verify quota card and 2 cost leaderboard tables render
        at.segmented_control(key="active_view").set_value(app.VIEW_OPS).run()
        assert not at.exception
        metric_labels = {m.label for m in at.metric}
        assert "本日クエリ数（あなた / 上限）" in metric_labels
        subheaders = {s.value for s in at.subheader}
        assert "直近7日間 コストランキング（ゲーム別）" in subheaders
        assert "直近7日間 コストランキング（ユーザーID別）" in subheaders
        assert len(at.dataframe) >= 2
        assert "ゲームID" in at.dataframe[0].value.columns
        assert "ユーザーID" in at.dataframe[1].value.columns
        assert TEST_BYOK_SECRET not in str(at.dataframe[1].value)
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_apptest_user_edition_quota_block_and_byok_recovery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """User edition blocked by quota shows pure-Japanese BYOK recovery and allows continuation."""
    _clear_all_provider_envs(monkeypatch)
    _patch_offline_app(monkeypatch, tmp_path)
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    monkeypatch.setenv("APP_EDITION", "user")
    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "all_readonly")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gem")
    monkeypatch.setenv("DAILY_USER_QUERY_LIMIT", "1")

    user_pid = auth.derive_principal_id("player.ops@example.com")
    tstore = observability.TelemetryStore(local_dir=tmp_path)
    tstore.record(
        observability.AgentRunTelemetry(
            timestamp_utc=datetime.datetime.now(datetime.UTC).isoformat(),
            game_id="chrono_quest",
            tool_backend="local",
            model_used="gemini/gemini-3.8-flash",
            fallback_triggered=False,
            tool_calls_count=1,
            bytes_billed_total=0,
            elapsed_seconds=0.3,
            input_tokens=1000,
            output_tokens=200,
            actor_id=user_pid,
            is_byok=False,
        )
    )

    react_spy = MagicMock(
        return_value={
            "trace_id": "userbyok01",
            "answer": "BYOK キーで継続回答しました。",
            "model_used": "openai/gpt-4o-mini",
            "fallback_triggered": False,
            "tool_trace": [],
            "bytes_billed_total": 0,
            "elapsed_seconds": 0.1,
            "input_tokens": 30,
            "output_tokens": 10,
            "llm_steps": 1,
        }
    )
    monkeypatch.setattr(react_agent, "run_react_agent", react_spy)
    monkeypatch.setattr(plain_react_agent, "run_react_agent", react_spy)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at.user = {
            "is_logged_in": True,
            "email": "player.ops@example.com",
            "name": "Ops User",
        }
        at.run()
        assert not at.exception
        at.segmented_control(key="active_view").set_value(app.VIEW_COPILOT).run()
        assert not at.exception
        assert any("BYOK" in w.value for w in at.warning)

        # Enter quick BYOK key in user recovery expander -> submit succeeds!
        at.selectbox(key="byok_quick_provider").set_value("openai").run()
        at.text_input(key="byok_quick_api_key").set_value(TEST_BYOK_SECRET).run()
        at.chat_input(key="chat_input").set_value("続行して分析して").run()
        assert not at.exception
        assert react_spy.call_count == 1
        called_byok = react_spy.call_args.kwargs.get("byok_config")
        assert isinstance(called_byok, (t2s.LlmByokConfig, plain_t2s.LlmByokConfig))
        assert called_byok.provider == "openai"
        assert called_byok.api_key == TEST_BYOK_SECRET
        assert TEST_BYOK_SECRET not in repr(called_byok)
        assert TEST_BYOK_SECRET not in "\n".join(m.value for m in at.main.markdown)

        # Verify persisted session JSON never contains the BYOK key
        for json_file in tmp_path.rglob("*.json"):
            assert TEST_BYOK_SECRET not in json_file.read_text(encoding="utf-8")
        for jsonl_file in tmp_path.rglob("*.jsonl"):
            assert TEST_BYOK_SECRET not in jsonl_file.read_text(encoding="utf-8")
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_apptest_offline_provider_fallback_options(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """When zero server keys are configured, sidebar falls back to (gemini, deepseek)."""
    _clear_all_provider_envs(monkeypatch)
    _patch_offline_app(monkeypatch, tmp_path)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        assert not at.exception
        assert list(at.sidebar.segmented_control(key="llm_provider_control").options) == [
            "Gemini",
            "DeepSeek",
        ]
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


# ---------------------------------------------------------------------------
# 7. Bare Imports, Zero Circular Dependencies & Pure Japanese Compliance
# ---------------------------------------------------------------------------


def test_bare_imports_and_pure_japanese_compliance() -> None:
    """Ensure bare imports work without cycles and app.py stays pure Japanese."""
    ai_demo_dir = str(PROJECT_ROOT / "ai_demo")
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    code = (
        f"import sys; sys.path.insert(0, {ai_demo_dir!r}); "
        "import tenant_config; "
        "assert 'streamlit' not in sys.modules; "
        "assert 'auth' not in sys.modules; "
        "import observability, text_to_sql_demo, react_liveops_agent, app; "
        "assert len(text_to_sql_demo.SUPPORTED_LLM_PROVIDERS) == 5"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, f"Bare import failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"

    app_src = (PROJECT_ROOT / "ai_demo" / "app.py").read_text(encoding="utf-8")
    assert "use_container_width" not in app_src
    assert "unsafe_allow_html" not in app_src
    bad_chars = _SIMPLIFIED_ONLY_CHARS.intersection(app_src)
    assert not bad_chars, f"Simplified Chinese characters found in app.py: {sorted(bad_chars)}"

    tree = ast.parse(app_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {"dataframe", "table", "echarts_chart"}:
                kw_names = {kw.arg for kw in node.keywords}
                assert "alt" in kw_names, (
                    f"Missing alt= on st.{node.func.attr} at line {node.lineno}"
                )
