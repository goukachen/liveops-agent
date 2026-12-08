"""Offline pytest suite for configurable LLM timeouts and backward compatibility."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

import ai_demo.daily_report_agent as daily_report_agent
import ai_demo.text_to_sql_demo as text_to_sql_demo

DUMMY_PROJECT_ID = "test-gcp-project"
DUMMY_GEMINI_KEY = "test-dummy-gemini-key"
DUMMY_DEEPSEEK_KEY = "test-dummy-deepseek-key"


@pytest.fixture(autouse=True)
def _isolate_timeout_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provide deterministic dummy env vars and clear timeout overrides per test."""
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", DUMMY_GEMINI_KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", DUMMY_DEEPSEEK_KEY)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("LLM_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("DAILY_REPORT_LLM_TIMEOUT_SECONDS", raising=False)


def test_resolve_llm_timeout_seconds_defaults_and_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default stays 20.0s, env var overrides default, explicit arg takes precedence."""
    assert text_to_sql_demo.LLM_TIMEOUT_SECONDS == 20.0
    assert text_to_sql_demo.LLM_TIMEOUT_MS == 20_000
    assert text_to_sql_demo.resolve_llm_timeout_seconds() == 20.0

    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "35.5")
    assert text_to_sql_demo.resolve_llm_timeout_seconds() == pytest.approx(35.5)

    assert text_to_sql_demo.resolve_llm_timeout_seconds(90) == 90.0
    assert text_to_sql_demo.resolve_llm_timeout_seconds(45.25) == pytest.approx(45.25)


@pytest.mark.parametrize("raw_env", ["", "   ", "invalid", "0", "-10", "nan", "inf", "-inf"])
def test_resolve_llm_timeout_seconds_invalid_env_falls_back(
    monkeypatch: pytest.MonkeyPatch,
    raw_env: str,
) -> None:
    """Invalid LLM_TIMEOUT_SECONDS env values safely fall back to 20.0s."""
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", raw_env)
    assert text_to_sql_demo.resolve_llm_timeout_seconds() == 20.0


@pytest.mark.parametrize(
    "bad_value",
    [0, 0.0, -1, -0.25, math.nan, math.inf, -math.inf, True, "abc"],
)
def test_resolve_llm_timeout_seconds_invalid_explicit_raises(bad_value: Any) -> None:
    """Explicit zero, negative, non-finite, bool, or non-numeric values raise ValueError."""
    with pytest.raises(ValueError, match="finite positive number"):
        text_to_sql_demo.resolve_llm_timeout_seconds(bad_value)


def test_call_deepseek_passes_resolved_timeout_to_openai(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_call_deepseek forwards resolved timeout_seconds to OpenAI(timeout=...)."""
    recorded_timeouts: list[float] = []

    class _FakeOpenAI:
        def __init__(self, *, base_url: str, api_key: str, timeout: float) -> None:
            del base_url, api_key
            recorded_timeouts.append(timeout)
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kwargs: SimpleNamespace(
                        choices=[SimpleNamespace(message=SimpleNamespace(content="deepseek ok"))]
                    )
                )
            )

    monkeypatch.setattr(text_to_sql_demo, "OpenAI", _FakeOpenAI)

    assert text_to_sql_demo._call_deepseek("hello", 0.0) == "deepseek ok"
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "42.5")
    assert text_to_sql_demo._call_deepseek("hello", 0.0) == "deepseek ok"
    assert text_to_sql_demo._call_deepseek("hello", 0.0, timeout_seconds=90.0) == "deepseek ok"

    assert recorded_timeouts == [20.0, 42.5, 90.0]


def test_call_gemini_passes_resolved_timeout_ms_to_http_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_call_gemini converts resolved seconds to milliseconds in HttpOptions."""
    recorded_ms: list[int] = []

    class _FakeHttpOptions:
        def __init__(self, *, timeout: int) -> None:
            recorded_ms.append(timeout)

    class _FakeClient:
        def __init__(self, *, http_options: _FakeHttpOptions) -> None:
            del http_options
            self.models = SimpleNamespace(
                generate_content=lambda **kwargs: SimpleNamespace(text="gemini ok")
            )

    fake_types = SimpleNamespace(
        HttpOptions=_FakeHttpOptions,
        GenerateContentConfig=lambda **kwargs: kwargs,
    )
    monkeypatch.setattr(
        text_to_sql_demo,
        "genai",
        SimpleNamespace(Client=_FakeClient, types=fake_types),
    )

    assert text_to_sql_demo._call_gemini("hello", 0.0) == "gemini ok"
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "30.5")
    assert text_to_sql_demo._call_gemini("hello", 0.0) == "gemini ok"
    assert text_to_sql_demo._call_gemini("hello", 0.0, timeout_seconds=90.0) == "gemini ok"
    assert text_to_sql_demo._call_gemini("hello", 0.0, timeout_seconds=0.0001) == "gemini ok"

    assert recorded_ms == [20_000, 30_500, 90_000, 1]


def test_call_llm_with_meta_fallback_passes_90s_and_logs_dynamic_timeout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Gemini timeout/503 fallback propagates timeout_seconds=90.0 and logs (90s)."""
    gemini_timeouts: list[float | None] = []
    deepseek_timeouts: list[float | None] = []

    class _FakeAPITimeoutError(Exception):
        pass

    def _fake_gemini(
        prompt: str,
        temperature: float,
        timeout_seconds: float | None = None,
    ) -> str:
        del prompt, temperature
        gemini_timeouts.append(timeout_seconds)
        raise _FakeAPITimeoutError("Request timed out.")

    def _fake_deepseek(
        prompt: str,
        temperature: float,
        timeout_seconds: float | None = None,
    ) -> str:
        del prompt, temperature
        deepseek_timeouts.append(timeout_seconds)
        return "DeepSeek fallback report"

    monkeypatch.setattr(text_to_sql_demo, "_call_gemini", _fake_gemini)
    monkeypatch.setattr(text_to_sql_demo, "_call_deepseek", _fake_deepseek)

    result = text_to_sql_demo.call_llm_with_meta(
        "long report prompt",
        temperature=0.2,
        timeout_seconds=90.0,
    )

    assert result.text == "DeepSeek fallback report"
    assert result.provider == "deepseek"
    assert result.used_fallback is True
    assert gemini_timeouts == [90.0]
    assert deepseek_timeouts == [90.0]

    captured = capsys.readouterr()
    assert "(90s)" in captured.out
    assert "(20s)" not in captured.out


def test_call_llm_forwards_timeout_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    """call_llm forwards explicit timeout_seconds to call_llm_with_meta."""
    captured_timeouts: list[float | None] = []

    def _fake_gemini(
        prompt: str,
        temperature: float,
        timeout_seconds: float | None = None,
    ) -> str:
        del prompt, temperature
        captured_timeouts.append(timeout_seconds)
        return "ok"

    monkeypatch.setattr(text_to_sql_demo, "_call_gemini", _fake_gemini)

    assert text_to_sql_demo.call_llm("short prompt") == "ok"
    assert text_to_sql_demo.call_llm("triage prompt", timeout_seconds=45.0) == "ok"
    assert captured_timeouts == [20.0, 45.0]


def test_two_arg_monkeypatch_backward_compatibility(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """2-arg mock callables in existing tests continue working without TypeError."""
    # 1. 2-arg _call_gemini and _call_deepseek inside call_llm_with_meta (with fallback)
    monkeypatch.setattr(
        text_to_sql_demo,
        "_call_gemini",
        lambda prompt, temperature: (_ for _ in ()).throw(TimeoutError("503 unavailable")),
    )
    monkeypatch.setattr(
        text_to_sql_demo,
        "_call_deepseek",
        lambda prompt, temperature: f"legacy-ds:{temperature}",
    )
    res = text_to_sql_demo.call_llm_with_meta("p", temperature=0.2, timeout_seconds=90.0)
    assert res.text == "legacy-ds:0.2"
    assert res.used_fallback is True
    assert "(90s)" in capsys.readouterr().out

    # 2. 3-arg call_llm_with_meta mock called through call_llm(..., timeout_seconds=45.0)
    monkeypatch.setattr(
        text_to_sql_demo,
        "call_llm_with_meta",
        lambda prompt, temperature=0.0, provider=None: text_to_sql_demo.LLMResult(
            text="legacy-meta",
            provider="gemini",
            model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        ),
    )
    assert text_to_sql_demo.call_llm("p", timeout_seconds=45.0) == "legacy-meta"

    # 3. 2-arg mocks on daily_report_agent.call_llm / call_llm_with_meta
    monkeypatch.setattr(
        daily_report_agent,
        "call_llm",
        lambda prompt, temperature=0.0: (
            '{"needs_drilldown": false, "reason": "ok"}'
            if "needs_drilldown" in prompt
            else '{"should_update_kb": false, "confidence": 0.0}'
        ),
    )
    monkeypatch.setattr(
        daily_report_agent,
        "call_llm_with_meta",
        lambda prompt, temperature=0.0: text_to_sql_demo.LLMResult(
            text="# Legacy Report",
            provider="gemini",
            model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        ),
    )
    monkeypatch.setattr(
        daily_report_agent,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Chrono Quest** — Studio",
    )

    drilldown = daily_report_agent.run_autonomous_drilldown(
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
        schema_yml="models: []",
        kpi_rows=[{"metric_date_jst": "2026-12-08", "dau": 100}],
        high_risk_rows=[],
    )
    assert drilldown.needs_drilldown is False

    report = daily_report_agent.generate_daily_report(
        report_date_jst="2026-12-08",
        generated_at_jst="2026-12-08 09:00 JST",
        kpi_rows=[{"metric_date_jst": "2026-12-08", "dau": 100}],
        high_risk_rows=[],
        drilldown=drilldown,
    )
    assert report.text == "# Legacy Report"

    insight = daily_report_agent.extract_kb_insight(
        kpi_data="{}",
        drilldown_data="{}",
        daily_report=report.text,
    )
    assert insight["should_update_kb"] is False


def test_daily_report_agent_report_timeout_default_and_env_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """generate_daily_report uses 90.0s default and honors DAILY_REPORT_LLM_TIMEOUT_SECONDS."""
    assert daily_report_agent.REPORT_LLM_TIMEOUT_SECONDS == 90.0
    captured_timeouts: list[float | None] = []

    def _fake_call_llm_with_meta(
        prompt: str,
        temperature: float = 0.0,
        provider: str | None = None,
        timeout_seconds: float | None = None,
    ) -> text_to_sql_demo.LLMResult:
        del prompt, temperature, provider
        captured_timeouts.append(timeout_seconds)
        return text_to_sql_demo.LLMResult(
            text="# Daily Report",
            provider="gemini",
            model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        )

    monkeypatch.setattr(daily_report_agent, "call_llm_with_meta", _fake_call_llm_with_meta)
    monkeypatch.setattr(
        daily_report_agent,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Chrono Quest** — Studio",
    )

    drilldown = daily_report_agent.DrilldownResult(
        needs_drilldown=False,
        reason="Stable KPIs",
        executed=False,
    )

    daily_report_agent.generate_daily_report(
        report_date_jst="2026-12-08",
        generated_at_jst="2026-12-08 09:00 JST",
        kpi_rows=[{"metric_date_jst": "2026-12-08", "dau": 100}],
        high_risk_rows=[],
        drilldown=drilldown,
    )

    monkeypatch.setenv("DAILY_REPORT_LLM_TIMEOUT_SECONDS", "120.5")
    daily_report_agent.generate_daily_report(
        report_date_jst="2026-12-08",
        generated_at_jst="2026-12-08 09:00 JST",
        kpi_rows=[{"metric_date_jst": "2026-12-08", "dau": 100}],
        high_risk_rows=[],
        drilldown=drilldown,
    )

    for invalid_env in ("0", "-5", "nan", "inf", "bad"):
        monkeypatch.setenv("DAILY_REPORT_LLM_TIMEOUT_SECONDS", invalid_env)
        assert daily_report_agent.resolve_report_llm_timeout_seconds() == 90.0

    assert captured_timeouts == [90.0, 120.5]


def test_daily_report_agent_fallback_reaches_deepseek_with_90s_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end daily report fallback propagates 90.0s timeout into OpenAI client."""
    recorded_openai_timeouts: list[float] = []

    class _FakeOpenAI:
        def __init__(self, *, base_url: str, api_key: str, timeout: float) -> None:
            del base_url, api_key
            recorded_openai_timeouts.append(timeout)
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kwargs: SimpleNamespace(
                        choices=[SimpleNamespace(message=SimpleNamespace(content="# Fallback OK"))]
                    )
                )
            )

    monkeypatch.setattr(text_to_sql_demo, "OpenAI", _FakeOpenAI)
    monkeypatch.setattr(
        text_to_sql_demo,
        "_call_gemini",
        lambda prompt, temperature, timeout_seconds=None: (_ for _ in ()).throw(
            TimeoutError("Gemini timed out")
        ),
    )
    monkeypatch.setattr(
        daily_report_agent,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Chrono Quest** — Studio",
    )

    res = daily_report_agent.generate_daily_report(
        report_date_jst="2026-12-08",
        generated_at_jst="2026-12-08 09:00 JST",
        kpi_rows=[{"metric_date_jst": "2026-12-08", "dau": 100}],
        high_risk_rows=[],
        drilldown=daily_report_agent.DrilldownResult(
            needs_drilldown=False,
            reason="Stable KPIs",
            executed=False,
        ),
    )

    assert res.text == "# Fallback OK"
    assert res.used_fallback is True
    assert recorded_openai_timeouts == [90.0]


def test_daily_report_agent_triage_and_kb_insight_use_45s_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Step B run_autonomous_drilldown and Step D extract_kb_insight use 45.0s timeout."""
    assert daily_report_agent.TRIAGE_LLM_TIMEOUT_SECONDS == 45.0
    captured_timeouts: list[float | None] = []

    def _fake_call_llm(
        prompt: str,
        temperature: float = 0.0,
        provider: str | None = None,
        timeout_seconds: float | None = None,
    ) -> str:
        del temperature, provider
        captured_timeouts.append(timeout_seconds)
        if "needs_drilldown" in prompt:
            return '{"needs_drilldown": false, "reason": "No anomaly", "followup_sql": ""}'
        return '{"should_update_kb": false, "confidence": 0.0}'

    monkeypatch.setattr(daily_report_agent, "call_llm", _fake_call_llm)

    drilldown = daily_report_agent.run_autonomous_drilldown(
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
        schema_yml="models: []",
        kpi_rows=[{"metric_date_jst": "2026-12-08", "dau": 100}],
        high_risk_rows=[],
    )
    insight = daily_report_agent.extract_kb_insight(
        kpi_data="{}",
        drilldown_data="{}",
        daily_report="# Report",
    )

    assert drilldown.needs_drilldown is False
    assert insight["should_update_kb"] is False
    assert captured_timeouts == [45.0, 45.0]
