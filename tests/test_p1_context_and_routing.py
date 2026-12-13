"""Offline tests for Phase 2 P1 context trimming, client reuse, token budget, and routing."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml
from mcp.shared.memory import create_connected_server_and_client_session
from starlette.testclient import TestClient
from streamlit.testing.v1 import AppTest

import ai_demo.app as app
import ai_demo.mcp_client as mcp_client
import ai_demo.react_liveops_agent as react_liveops_agent
import ai_demo.semantic_layer as semantic_layer
import mcp_server.server as mcp_server_mod
from ai_demo.attachment_parser import parse_attachment
from ai_demo.mcp_client import (
    DEFAULT_MAX_INPUT_TOKENS,
    AgentBudget,
    McpToolAdapter,
    SecurityViolationError,
    resolve_max_input_tokens,
)
from ai_demo.memory_store import WorkspaceStore
from ai_demo.react_liveops_agent import (
    MAX_KB_SEARCH_RESULTS,
    MAX_KB_SECTION_CHARS,
    MAX_MEMORY_SECTION_CHARS,
    TOOL_DEFINITIONS,
    LiveOpsToolkit,
    _build_gemini_tools,
    _build_openai_tools,
    _build_system_prompt,
    _hash_cache_secret,
    _ModelTurnOutput,
    _reset_llm_client_cache,
    _step_deepseek,
    _step_gemini,
    _try_route_deterministic_metric,
    run_react_agent,
)
from ai_demo.text_to_sql_demo import (
    MAX_SCHEMA_TABLE_NAMES,
    load_dbt_metadata,
    load_dbt_schema_catalog,
    load_dbt_schema_for_tables,
)
from mcp_server.audit import StderrAuditLogger

DUMMY_PROJECT_ID = "ci-dummy-project"
DUMMY_GEMINI_KEY = "test-dummy-gemini-key"
DUMMY_DEEPSEEK_KEY = "test-dummy-deepseek-key"


def _make_query_job(
    rows: list[dict[str, Any]],
    bytes_billed: int = 5 * 1024 * 1024,
) -> MagicMock:
    job = MagicMock()
    job.total_bytes_billed = bytes_billed
    job.total_bytes_processed = bytes_billed
    job.result.return_value = rows
    return job


@pytest.fixture(autouse=True)
def _clean_env_and_caches(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", DUMMY_GEMINI_KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", DUMMY_DEEPSEEK_KEY)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    for var_name in (
        "GOOGLE_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
        "AGENT_MAX_INPUT_TOKENS",
        "ENABLE_DETERMINISTIC_ROUTING",
        "REQUIRE_AUTH_HEADER",
        "TRUST_IAP_HEADERS",
        "ACTOR_ROLE_MAP",
        "MCP_AUTH_TOKEN",
        "GAME_ID",
        "TOOL_BACKEND",
        "GEMINI_SYNTHESIS_MODEL",
        "DEEPSEEK_SYNTHESIS_MODEL",
    ):
        monkeypatch.delenv(var_name, raising=False)
    _reset_llm_client_cache()
    yield
    _reset_llm_client_cache()


# ---------------------------------------------------------------------------
# A. get_dbt_schema Table Catalog vs Targeted Tables & Validation
# ---------------------------------------------------------------------------


def test_get_dbt_schema_tool_definitions_and_catalog_size_reduction() -> None:
    tools_by_name = {tool["name"]: tool for tool in TOOL_DEFINITIONS}
    schema_tool = tools_by_name["get_dbt_schema"]
    props = schema_tool["parameters"]["properties"]
    assert "table_names" in props
    assert props["table_names"]["type"] == "array"
    assert props["table_names"]["items"]["type"] == "string"
    assert schema_tool["parameters"]["additionalProperties"] is False

    # Verify both Gemini and OpenAI tool builders include table_names
    gemini_tools = _build_gemini_tools()
    gemini_fn = next(
        decl for decl in gemini_tools[0].function_declarations if decl.name == "get_dbt_schema"
    )
    assert "table_names" in str(gemini_fn.parameters_json_schema)

    openai_tools = _build_openai_tools()
    openai_fn = next(
        t["function"] for t in openai_tools if t["function"]["name"] == "get_dbt_schema"
    )
    assert "table_names" in openai_fn["parameters"]["properties"]

    full_schema = load_dbt_metadata()
    catalog = load_dbt_schema_catalog()
    toolkit = LiveOpsToolkit(bq_client=MagicMock(), project_id=DUMMY_PROJECT_ID)

    toolkit_catalog = toolkit.get_dbt_schema()
    toolkit_empty = toolkit.get_dbt_schema([])
    assert toolkit_catalog == catalog
    assert toolkit_empty == catalog
    assert toolkit.dispatch("get_dbt_schema", {}) == catalog
    assert toolkit.dispatch("get_dbt_schema", {"table_names": []}) == catalog

    # Catalog size must be < 25% of full schema.yml (both chars and UTF-8 bytes)
    assert len(catalog) < len(full_schema) * 0.25
    assert len(catalog.encode("utf-8")) < len(full_schema.encode("utf-8")) * 0.25

    for expected_table in (
        "fct_daily_kpi_summary",
        "fct_game_events",
        "mart_ai_player_churn_context",
        "fct_jp_appstore_daily_ranking",
        "dim_games",
        "dim_fx_rates",
        "metricflow_time_spine",
        "mart_ml_player_churn_scores",
        "mart_ml_kpi_forecast",
    ):
        assert expected_table in catalog

    assert "table_names" in catalog
    assert "metric_date_jst" in catalog
    assert "event_timestamp_jst" in catalog
    assert "created_at_jst" in catalog
    assert "[JA]" in catalog and "[EN]" in catalog

    prompt_text = _build_system_prompt(DUMMY_PROJECT_ID)
    assert "table_names=[...]" in prompt_text


def test_get_dbt_schema_filtered_tables_unknown_invalid_and_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    toolkit = LiveOpsToolkit(bq_client=MagicMock(), project_id=DUMMY_PROJECT_ID)

    # Specific model + ML source table
    subset_yaml = toolkit.get_dbt_schema(["fct_game_events", "mart_ml_kpi_forecast"])
    parsed_subset = yaml.safe_load(subset_yaml)
    assert [m["name"] for m in parsed_subset["models"]] == ["fct_game_events"]
    assert [t["name"] for t in parsed_subset["sources"][0]["tables"]] == ["mart_ml_kpi_forecast"]
    assert "accepted_values" in subset_yaml
    assert "data_type" in subset_yaml
    assert "fct_daily_kpi_summary" not in subset_yaml
    assert "mart_ai_player_churn_context" not in subset_yaml

    # Unknown table returns unknown_tables + available_tables while keeping known tables
    with_unknown = load_dbt_schema_for_tables(["fct_daily_kpi_summary", "nonexistent_tbl"])
    parsed_unknown = yaml.safe_load(with_unknown)
    assert [m["name"] for m in parsed_unknown["models"]] == ["fct_daily_kpi_summary"]
    assert parsed_unknown["unknown_tables"] == ["nonexistent_tbl"]
    assert "fct_daily_kpi_summary" in parsed_unknown["available_tables"]
    assert "mart_ml_kpi_forecast" in parsed_unknown["available_tables"]

    # Invalid identifier names and >8 limit are rejected
    for bad_names in (
        ["bad;DROP TABLE x"],
        ["../escape"],
        ["analytics_marts.fct_daily_kpi_summary"],
        [""],
        "fct_daily_kpi_summary",
    ):
        with pytest.raises(ValueError):
            toolkit.get_dbt_schema(bad_names)  # type: ignore[arg-type]
        err_out = toolkit.dispatch("get_dbt_schema", {"table_names": bad_names})
        assert err_out.startswith("Tool Error (get_dbt_schema): ValueError:")

    too_many = [f"tbl_{i}" for i in range(MAX_SCHEMA_TABLE_NAMES + 1)]
    with pytest.raises(ValueError, match=str(MAX_SCHEMA_TABLE_NAMES)):
        toolkit.get_dbt_schema(too_many)
    assert toolkit.dispatch("get_dbt_schema", {"table_names": too_many}).startswith(
        "Tool Error (get_dbt_schema): ValueError:"
    )

    # PII masking runs on schema output
    monkeypatch.setattr(
        react_liveops_agent,
        "load_dbt_metadata",
        lambda: "models:\n  - name: fct_x\n    description: contact admin@example.com\n",
    )
    masked_schema = toolkit.get_dbt_schema(["fct_x"])
    assert "admin@example.com" not in masked_schema
    assert "[MASKED_EMAIL]" in masked_schema
    assert toolkit.masked_pii_count >= 1


# ---------------------------------------------------------------------------
# B. search_internal_knowledge No Full Dump, Top-N & Truncation
# ---------------------------------------------------------------------------


def test_search_internal_knowledge_empty_or_miss_returns_titles_only_and_caps_hits(
    tmp_path: Path,
) -> None:
    games_root = tmp_path / "games"
    kb_dir = games_root / "chrono_quest" / "knowledge_base"
    internal_dir = kb_dir / "internal_docs"
    internal_dir.mkdir(parents=True)
    (games_root / "registry.yaml").write_text(
        yaml.safe_dump(
            {
                "games": [
                    {
                        "game_id": "chrono_quest",
                        "display_name": "Chrono Quest",
                        "region": "asia-northeast1",
                        "enabled": True,
                        "github_environment": "chrono_quest",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (games_root / "chrono_quest" / "config.yaml").write_text(
        yaml.safe_dump({"game_id": "chrono_quest", "display_name": "Chrono Quest"}),
        encoding="utf-8",
    )

    (kb_dir / "game_ops_benchmarks.md").write_text(
        "# Benchmarks\nSECRET_BENCH_BODY_ONLY\nkeyword_alpha\n",
        encoding="utf-8",
    )
    for idx in range(1, 5):
        body = "keyword_alpha " * idx + ("A" * (MAX_KB_SECTION_CHARS + 600) if idx == 4 else "")
        (internal_dir / f"doc_{idx}.md").write_text(
            f"# Doc {idx}\nUNIQUE_BODY_{idx}\n{body}\n",
            encoding="utf-8",
        )

    store = WorkspaceStore(local_dir=tmp_path / "ws")
    store.upsert_memory(
        actor_id="lead_jp",
        category="insights",
        title="Long Memory keyword_alpha",
        content="M" * (MAX_MEMORY_SECTION_CHARS + 500) + " secret@example.com",
        evidence="Observation evidence.",
        confidence=0.95,
    )

    toolkit = LiveOpsToolkit(
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
        memory_store=store,
        actor_id="lead_jp",
        game_id="chrono_quest",
        project_root=tmp_path,
    )

    # Empty query and 0-match query must NOT dump full body, must list parsed doc titles
    for q in ("", "zz_completely_unmatched_term_xyz"):
        res = toolkit.search_internal_knowledge(q)
        assert "[Benchmark] game_ops_benchmarks.md" in res
        assert "[Internal] doc_1.md" in res
        assert "[Internal] doc_4.md" in res
        assert "SECRET_BENCH_BODY_ONLY" not in res
        assert "UNIQUE_BODY_1" not in res
        assert "UNIQUE_BODY_4" not in res
        assert "zz_completely_unmatched_term_xyz" not in res

    # Matching query returns Top-N (3) sections, caps oversized doc & oversized memory + masks PII
    hit_res = toolkit.search_internal_knowledge("keyword_alpha")
    kb_part, mem_part = hit_res.split("### Durable Workspace Memories", maxsplit=1)
    assert kb_part.count("--- [") <= MAX_KB_SEARCH_RESULTS
    assert "UNIQUE_BODY_4" in kb_part
    assert "UNIQUE_BODY_3" in kb_part
    assert "UNIQUE_BODY_2" in kb_part
    assert "SECRET_BENCH_BODY_ONLY" not in kb_part
    assert "[truncated;" in kb_part
    assert len(kb_part.split("--- [Internal Doc: doc_3.md] ---")[0]) <= MAX_KB_SECTION_CHARS + 50
    assert "[truncated;" in mem_part
    assert "secret@example.com" not in hit_res
    assert len(mem_part) <= MAX_MEMORY_SECTION_CHARS + 120


# ---------------------------------------------------------------------------
# C. LLM SDK Client Reuse, Per-Request Timeout & Key-Change Rebuild
# ---------------------------------------------------------------------------


def test_llm_sdk_client_reuse_per_request_timeout_and_key_rotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gemini_init_calls: list[dict[str, Any]] = []
    gemini_request_timeouts: list[int | None] = []

    class _FakeGeminiClient:
        def __init__(self, **kwargs: Any) -> None:
            gemini_init_calls.append(kwargs)
            self.models = SimpleNamespace(generate_content=self._generate_content)

        def _generate_content(self, **kwargs: Any) -> SimpleNamespace:
            cfg = kwargs["config"]
            http_opts = getattr(cfg, "http_options", None)
            gemini_request_timeouts.append(getattr(http_opts, "timeout", None))
            return SimpleNamespace(
                function_calls=[],
                candidates=[],
                text="Gemini reused",
                usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=5),
            )

    monkeypatch.setattr(react_liveops_agent.genai, "Client", _FakeGeminiClient)

    out1 = _step_gemini("sys", [], timeout_seconds=15.0, allow_tools=True, step_idx=1)
    out2 = _step_gemini("sys", [], timeout_seconds=4.0, allow_tools=False, step_idx=2)
    assert out1.text == "Gemini reused"
    assert out2.text == "Gemini reused"
    assert len(gemini_init_calls) == 1
    assert gemini_request_timeouts == [15_000, 4_000]

    # Key change invalidates cache and constructs a new client
    assert _hash_cache_secret("") == ""
    monkeypatch.setenv("GEMINI_API_KEY", "rotated-gemini-key")
    _step_gemini("sys", [], timeout_seconds=7.5, allow_tools=True, step_idx=1)
    assert len(gemini_init_calls) == 2
    assert gemini_request_timeouts == [15_000, 4_000, 7_500]
    gemini_cache_repr = repr(react_liveops_agent._GEMINI_CLIENT_CACHE)
    assert DUMMY_GEMINI_KEY not in gemini_cache_repr
    assert "rotated-gemini-key" not in gemini_cache_repr
    assert hashlib.sha256(b"rotated-gemini-key").hexdigest() in gemini_cache_repr

    # _reset_llm_client_cache() clears cache cleanly
    _reset_llm_client_cache()
    _step_gemini("sys", [], timeout_seconds=3.0, allow_tools=True, step_idx=1)
    assert len(gemini_init_calls) == 3

    monkeypatch.setenv("GOOGLE_API_KEY", "rotated-google-key")
    _step_gemini("sys", [], timeout_seconds=3.0, allow_tools=True, step_idx=1)
    assert len(gemini_init_calls) == 4
    gemini_cache_repr_google = repr(react_liveops_agent._GEMINI_CLIENT_CACHE)
    assert "rotated-google-key" not in gemini_cache_repr_google
    assert "rotated-gemini-key" not in gemini_cache_repr_google
    assert hashlib.sha256(b"rotated-google-key").hexdigest() in gemini_cache_repr_google

    # OpenAI / DeepSeek client reuse + per-request timeout + key change rebuild
    openai_init_calls: list[dict[str, Any]] = []
    openai_request_timeouts: list[float | None] = []

    class _FakeOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            openai_init_calls.append(kwargs)
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **kwargs: Any) -> SimpleNamespace:
            openai_request_timeouts.append(kwargs.get("timeout"))
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(message=SimpleNamespace(content="DS reused", tool_calls=[]))
                ],
                usage=SimpleNamespace(prompt_tokens=20, completion_tokens=8),
            )

    monkeypatch.setattr(react_liveops_agent, "OpenAI", _FakeOpenAI)

    ds1 = _step_deepseek("sys", "q", [], timeout_seconds=15.0, allow_tools=True)
    ds2 = _step_deepseek(
        "sys",
        "q",
        [],
        timeout_seconds=4.0,
        allow_tools=False,
        force_final_instruction="Synthesize",
    )
    assert ds1.text == "DS reused"
    assert ds2.text == "DS reused"
    assert len(openai_init_calls) == 1
    assert openai_init_calls[0]["api_key"] == DUMMY_DEEPSEEK_KEY
    assert openai_request_timeouts == [15.0, 4.0]

    monkeypatch.setenv("DEEPSEEK_API_KEY", "rotated-deepseek-key")
    _step_deepseek("sys", "q", [], timeout_seconds=6.5, allow_tools=True)
    assert len(openai_init_calls) == 2
    assert openai_init_calls[0]["api_key"] == DUMMY_DEEPSEEK_KEY
    assert openai_init_calls[1]["api_key"] == "rotated-deepseek-key"
    assert openai_request_timeouts == [15.0, 4.0, 6.5]
    openai_cache_repr = repr(react_liveops_agent._OPENAI_CLIENT_CACHE)
    assert DUMMY_DEEPSEEK_KEY not in openai_cache_repr
    assert "rotated-deepseek-key" not in openai_cache_repr
    assert hashlib.sha256(DUMMY_DEEPSEEK_KEY.encode("utf-8")).hexdigest() in openai_cache_repr
    assert hashlib.sha256(b"rotated-deepseek-key").hexdigest() in openai_cache_repr


# ---------------------------------------------------------------------------
# D. Token Budget Protection & Usage Accumulation
# ---------------------------------------------------------------------------


def test_agent_budget_max_input_tokens_env_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert AgentBudget().max_input_tokens == DEFAULT_MAX_INPUT_TOKENS == 80_000
    monkeypatch.setenv("AGENT_MAX_INPUT_TOKENS", "12500")
    assert resolve_max_input_tokens() == 12_500
    assert AgentBudget().max_input_tokens == 12_500

    for bad_val in ("", "   ", "0", "-100", "abc", "12.5"):
        monkeypatch.setenv("AGENT_MAX_INPUT_TOKENS", bad_val)
        assert resolve_max_input_tokens() == DEFAULT_MAX_INPUT_TOKENS


def test_token_budget_stops_tool_loop_and_degrades_on_exhausted_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Missing usage metadata is safely treated as 0
    class _FakeNoUsageGemini:
        def __init__(self, **kwargs: Any) -> None:
            self.models = SimpleNamespace(
                generate_content=lambda **kw: SimpleNamespace(
                    function_calls=[],
                    candidates=[],
                    text="No usage ok",
                    usage_metadata=None,
                )
            )

    monkeypatch.setattr(react_liveops_agent.genai, "Client", _FakeNoUsageGemini)
    no_usage_res = run_react_agent(
        question="Analyze general LiveOps roadmap.",
        provider="gemini",
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
    )
    assert no_usage_res["input_tokens"] == 0
    assert no_usage_res["output_tokens"] == 0

    # 2. Exceeding AGENT_MAX_INPUT_TOKENS after step 1 stops further tool steps and enters synthesis
    _reset_llm_client_cache()
    monkeypatch.setenv("AGENT_MAX_INPUT_TOKENS", "1000")
    allow_tools_history: list[bool] = []

    def _fake_step_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        del system_prompt, gemini_contents, timeout_seconds
        allow_tools_history.append(allow_tools)
        if allow_tools and step_idx == 1:
            return _ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "t_tok_1",
                        "name": "get_dbt_schema",
                        "arguments": {},
                    }
                ],
                input_tokens=1100,
                output_tokens=40,
            )
        assert allow_tools is False
        return _ModelTurnOutput(
            text="Synthesized after token budget limit.",
            tool_calls=[],
            input_tokens=300,
            output_tokens=60,
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)
    capped_res = run_react_agent(
        question="Run broad LiveOps investigation.",
        provider="gemini",
        max_steps=5,
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
    )
    assert allow_tools_history == [True, False]
    assert capped_res["answer"] == "Synthesized after token budget limit."
    assert capped_res["input_tokens"] == 1400
    assert capped_res["output_tokens"] == 100
    assert len(capped_res["tool_trace"]) == 1

    # 3. DeepSeek usage extraction + token cap + deadline exhaustion -> degraded summary
    now_val = {"t": 500.0}
    monkeypatch.setattr(react_liveops_agent.time, "monotonic", lambda: now_val["t"])
    monkeypatch.setattr(mcp_client.time, "monotonic", lambda: now_val["t"])

    class _FakeDeepSeekClient:
        def __init__(self, **kwargs: Any) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self._create_ds),
            )

        def _create_ds(self, **kwargs: Any) -> SimpleNamespace:
            assert kwargs.get("tools")  # Never called with allow_tools=False when deadline gone
            now_val["t"] = 544.5  # 0.5s remaining <= 1.0s
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="",
                            tool_calls=[
                                SimpleNamespace(
                                    id="ds_1",
                                    function=SimpleNamespace(
                                        name="get_dbt_schema",
                                        arguments="{}",
                                    ),
                                )
                            ],
                        )
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=1500, completion_tokens=50),
            )

    monkeypatch.setattr(react_liveops_agent, "OpenAI", _FakeDeepSeekClient)
    ds_degraded = run_react_agent(
        question="Run broad DeepSeek investigation.",
        provider="deepseek",
        max_steps=5,
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
    )
    assert "処理時間の上限" in ds_degraded["answer"]
    assert ds_degraded["input_tokens"] == 1500
    assert ds_degraded["output_tokens"] == 50


# ---------------------------------------------------------------------------
# E. Deterministic Semantic Metric Lightweight Routing
# ---------------------------------------------------------------------------


def test_deterministic_metric_routing_hits_and_misses(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    catalog = semantic_layer.load_semantic_catalog()

    # Hits: single unambiguous metric across JA / EN / ZH
    hit_ja = _try_route_deterministic_metric("直近7日間のARPPUを教えてください", catalog)
    assert hit_ja is not None
    assert hit_ja.metric.name == "arppu_jpy"
    assert hit_ja.prompt_block.startswith("### Deterministic Metric Route")
    assert "SAFE_DIVIDE" in hit_ja.prompt_block
    assert "fct_daily_kpi_summary" in hit_ja.prompt_block
    assert "metric_date_jst" in hit_ja.prompt_block

    hit_en = _try_route_deterministic_metric("What is the stage_fail_rate?", catalog)
    assert hit_en is not None
    assert hit_en.metric.name == "stage_fail_rate"

    hit_zh = _try_route_deterministic_metric("最近7天的平均生命周期价值是多少", catalog)
    assert hit_zh is not None
    assert hit_zh.metric.name == "avg_ltv_jpy"

    # Misses: multiple metrics, multi-hop/attribution/SOP/ranking/forecast keywords, attachments
    assert _try_route_deterministic_metric("直近7日のDAUとARPPUを集計して", catalog) is None
    for open_q in (
        "なぜARPPUが下がったのか原因を教えて",
        "为什么昨天ARPPU下降了？",
        "Why did ARPPU drop and what is the root cause?",
        "ARPPU and VIP ticket SOP compensation",
        "ARPPUと日本App Storeランキング競合比較",
        "7-day DAU forecast",
        "churn probability for high-risk players",
        "高リスクプレイヤーの離脱確率予測",
    ):
        assert _try_route_deterministic_metric(open_q, catalog) is None, open_q

    assert (
        _try_route_deterministic_metric("直近7日間のARPPU", catalog, has_attachments=True) is None
    )

    monkeypatch.setenv("ENABLE_DETERMINISTIC_ROUTING", "false")
    assert _try_route_deterministic_metric("直近7日間のARPPU", catalog) is None
    monkeypatch.delenv("ENABLE_DETERMINISTIC_ROUTING", raising=False)

    toolkit_for_metrics = LiveOpsToolkit(bq_client=MagicMock(), project_id=DUMMY_PROJECT_ID)

    # Alias span-subsumption suppression: ARPPU aliases must not also trigger revenue/payers
    for arppu_q in (
        "What is the Average Revenue Per Paying User?",
        "直近7日間の課金ユーザー平均売上は？",
    ):
        matched = semantic_layer.lookup_metric(arppu_q, catalog=catalog)
        assert [m.name for m in matched] == ["arppu_jpy"]
        tool_res = toolkit_for_metrics.get_semantic_metrics(arppu_q)
        assert [m["name"] for m in tool_res["metrics"]] == ["arppu_jpy"]
        routed = _try_route_deterministic_metric(arppu_q, catalog)
        assert routed is not None
        assert routed.metric.name == "arppu_jpy"

    # Non-subsumed multi-metric queries stay multi-match and bypass deterministic routing
    multi_q = "What is the payer conversion rate and DAU?"
    multi_matched = semantic_layer.lookup_metric(multi_q, catalog=catalog)
    assert {m.name for m in multi_matched} == {"payer_conversion_rate", "dau"}
    assert len(multi_matched) == 2
    multi_tool_res = toolkit_for_metrics.get_semantic_metrics(multi_q)
    assert [m["name"] for m in multi_tool_res["metrics"]] == [m.name for m in multi_matched]
    assert _try_route_deterministic_metric(multi_q, catalog) is None

    # ASCII word-boundary guard: 'today' and 'purchase' must never match 'dau' or 'pur'
    for non_metric_q in ("today", "purchase"):
        assert semantic_layer.lookup_metric(non_metric_q, catalog=catalog) == []
        non_metric_res = toolkit_for_metrics.get_semantic_metrics(non_metric_q)
        assert non_metric_res["match_count"] == 0
        assert non_metric_res["metrics"] == []
        assert _try_route_deterministic_metric(non_metric_q, catalog) is None

    # End-to-end hit in run_react_agent: injects prompt block, tightens max_steps to 3
    bq_client = MagicMock()
    bq_client.query.return_value = _make_query_job([{"arppu_jpy": 4500.0}])
    captured_first_prompt: list[str] = []
    step_indices: list[int] = []

    def _routed_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        del system_prompt, timeout_seconds
        step_indices.append(step_idx)
        if step_idx == 1 and allow_tools:
            captured_first_prompt.append(gemini_contents[0].parts[0].text)
            return _ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "sql_r1",
                        "name": "execute_readonly_bigquery",
                        "arguments": {
                            "sql": (
                                "SELECT ROUND(SAFE_DIVIDE(SUM(total_revenue_jpy), "
                                "NULLIF(SUM(paying_users), 0)), 2) AS arppu_jpy "
                                f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` "
                                "LIMIT 7"
                            )
                        },
                    }
                ],
            )
        if allow_tools:
            return _ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": f"extra_{step_idx}",
                        "name": "get_semantic_metrics",
                        "arguments": {"query": "ARPPU"},
                    }
                ],
            )
        return _ModelTurnOutput(text="直近7日のARPPUは4,500円です。", tool_calls=[])

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _routed_gemini)
    routed_res = run_react_agent(
        question="直近7日間のARPPUを教えてください",
        provider="gemini",
        max_steps=5,
        bq_client=bq_client,
        project_id=DUMMY_PROJECT_ID,
    )
    assert routed_res["routing"] == "deterministic_metric"
    assert routed_res["routed_metric"] == "arppu_jpy"
    assert "### Deterministic Metric Route" in captured_first_prompt[0]
    assert "ROUND(SAFE_DIVIDE(" in captured_first_prompt[0]
    # Tightened max_steps = min(5, 3) = 3 -> steps 1, 2, 3 then synthesis step 4
    assert step_indices == [1, 2, 3, 4]

    # Attachment disables deterministic routing even for single-metric text
    txt_att = parse_attachment("notes.txt", b"ARPPU note", "text/plain")
    att_res = run_react_agent(
        question="直近7日間のARPPUを教えてください",
        provider="gemini",
        max_steps=5,
        bq_client=bq_client,
        project_id=DUMMY_PROJECT_ID,
        attachments=[txt_att],
    )
    assert att_res["routing"] == "react"
    assert att_res["routed_metric"] is None

    # Security guardrails stay fully enforced under deterministic routing
    def _evil_routed_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        del system_prompt, gemini_contents, timeout_seconds, allow_tools, step_idx
        return _ModelTurnOutput(
            text="",
            tool_calls=[
                {
                    "call_id": "evil_1",
                    "name": "execute_readonly_bigquery",
                    "arguments": {
                        "sql": (
                            f"DROP TABLE `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary`"
                        )
                    },
                }
            ],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _evil_routed_gemini)
    bq_client.query.reset_mock()
    with pytest.raises(SecurityViolationError):
        run_react_agent(
            question="直近7日間のARPPUを教えてください",
            provider="gemini",
            bq_client=bq_client,
            project_id=DUMMY_PROJECT_ID,
        )
    bq_client.query.assert_not_called()


# ---------------------------------------------------------------------------
# F. MCP Server Parity & Phase 1 Residual Fixes
# ---------------------------------------------------------------------------


def test_mcp_server_get_dbt_schema_and_kb_parity() -> None:
    server = mcp_server_mod.create_mcp_server(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=MagicMock(),
    )

    async def _check_mcp() -> dict[str, Any]:
        async with create_connected_server_and_client_session(server) as session:
            tools_res = await session.list_tools()
            schema_tool = next(t for t in tools_res.tools if t.name == "get_dbt_schema")
            cat_res = await session.call_tool("get_dbt_schema", {})
            sub_res = await session.call_tool(
                "get_dbt_schema",
                {"table_names": ["fct_daily_kpi_summary", "unknown_tbl"]},
            )
            bad_res = await session.call_tool("get_dbt_schema", {"table_names": ["bad;name"]})
            kb_empty = await session.call_tool("search_internal_knowledge", {"query": ""})
            return {
                "input_schema": schema_tool.inputSchema,
                "catalog": cat_res.content[0].text,
                "subset": sub_res.content[0].text,
                "bad": bad_res.content[0].text,
                "kb_empty": kb_empty.content[0].text,
            }

    mcp_out = asyncio.run(_check_mcp())
    assert "table_names" in mcp_out["input_schema"]["properties"]

    toolkit = LiveOpsToolkit(bq_client=MagicMock(), project_id=DUMMY_PROJECT_ID)
    assert mcp_out["catalog"] == toolkit.get_dbt_schema()
    assert mcp_out["subset"] == toolkit.get_dbt_schema(["fct_daily_kpi_summary", "unknown_tbl"])
    assert "unknown_tables" in mcp_out["subset"]
    assert "tool_execution_error" in mcp_out["bad"]
    assert mcp_out["kb_empty"] == toolkit.search_internal_knowledge("")

    # Also verify via McpToolAdapter parity
    with McpToolAdapter(
        session_context_factory=lambda: create_connected_server_and_client_session(server)
    ) as adapter:
        assert adapter.dispatch("get_dbt_schema", {"table_names": ["dim_games"]}) == (
            toolkit.get_dbt_schema(["dim_games"])
        )


def test_mcp_runtime_get_dbt_schema_fallback_audits_masked_pii(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample_schema = yaml.safe_dump(
        {
            "version": 2,
            "models": [
                {
                    "name": "fct_x",
                    "description": "[JA] 連絡先 owner@example.com [EN] Contact owner@example.com",
                    "columns": [
                        {"name": "id", "data_type": "STRING", "description": "PK"},
                    ],
                }
            ],
        },
        sort_keys=False,
    )
    monkeypatch.setattr(react_liveops_agent, "load_dbt_metadata", lambda: sample_schema)
    audit_stream = io.StringIO()
    runtime = mcp_server_mod.LiveOpsMcpRuntime(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=MagicMock(),
        project_root=None,
        audit_logger=StderrAuditLogger(stream=audit_stream),
    )

    out = runtime.get_dbt_schema(table_names=["fct_x"], session_id="audit-test")
    assert "owner@example.com" not in out
    assert "[MASKED_EMAIL]" in out

    audit_lines = [line for line in audit_stream.getvalue().splitlines() if line.strip()]
    assert len(audit_lines) == 1
    audit_rec = json.loads(audit_lines[0])
    assert audit_rec["tool_name"] == "get_dbt_schema"
    assert audit_rec["status"] == "ok"
    assert audit_rec["masked_pii_count"] >= 1


def test_bearer_auth_middleware_handles_non_ascii_headers_with_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MCP_AUTH_TOKEN", "ascii-secret-token")
    server = mcp_server_mod.create_mcp_server(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=MagicMock(),
    )
    asgi_app = server.streamable_http_app()

    # Raw ASGI scope test for non-ASCII UTF-8 bytes and invalid UTF-8 bytes (401, not 500)
    async def _send_raw_auth_header(raw_header_bytes: bytes) -> tuple[int, dict[str, Any]]:
        sent_messages: list[dict[str, Any]] = []
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "headers": [(b"authorization", raw_header_bytes)],
        }

        async def _receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"{}", "more_body": False}

        async def _send(msg: dict[str, Any]) -> None:
            sent_messages.append(msg)

        middleware = mcp_server_mod.BearerTokenAuthMiddleware(
            lambda s, r, snd: (_ for _ in ()).throw(AssertionError("Downstream app must not run"))
        )
        await middleware(scope, _receive, _send)
        start = next(m for m in sent_messages if m["type"] == "http.response.start")
        body = next(m for m in sent_messages if m["type"] == "http.response.body")["body"]
        return int(start["status"]), json.loads(body.decode("utf-8"))

    for bad_bytes in (
        "Bearer 日本語トークン".encode(),
        b"Bearer \xff\xfe\xfd",
        "Bearer café".encode("latin-1"),
    ):
        status, payload = asyncio.run(_send_raw_auth_header(bad_bytes))
        assert status == 401
        assert payload["error"] == "unauthorized"

    # Also verify valid UTF-8 token matching UTF-8 expected token passes cleanly
    monkeypatch.setenv("MCP_AUTH_TOKEN", "トークン-secret")

    async def _send_valid_utf8() -> int:
        reached = {"status": 0}

        async def _ok_app(scope: Any, receive: Any, send: Any) -> None:
            del scope, receive, send
            reached["status"] = 200

        mw = mcp_server_mod.BearerTokenAuthMiddleware(_ok_app)
        await mw(
            {
                "type": "http",
                "headers": [(b"authorization", "Bearer トークン-secret".encode())],
            },
            lambda: None,
            lambda m: None,
        )
        return reached["status"]

    assert asyncio.run(_send_valid_utf8()) == 200

    # Ensure TestClient with regular invalid ASCII header still returns 401
    monkeypatch.setenv("MCP_AUTH_TOKEN", "ascii-secret-token")
    with TestClient(asgi_app, base_url="http://127.0.0.1:8090") as client:
        resp = client.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": "Bearer bad",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert resp.status_code == 401


def test_trust_iap_headers_toggle_and_fail_closed_behavior(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import google.cloud.bigquery as bigquery_mod
    import memory_store
    import streamlit as st

    import ai_demo.memory_store as pkg_memory_store

    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(pkg_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(bigquery_mod, "Client", lambda **kwargs: MagicMock())
    monkeypatch.setenv("ACTOR_ROLE_MAP", json.dumps({"lead@example.com": "liveops_lead"}))

    spoofed_headers = {"X-Goog-Authenticated-User-Email": "accounts.google.com:lead@example.com"}

    # 1. Default (REQUIRE_AUTH_HEADER unset, TRUST_IAP_HEADERS unset) -> untrusted, keeps selectbox
    monkeypatch.setattr(st, "context", SimpleNamespace(headers=spoofed_headers), raising=False)
    st.cache_resource.clear()
    try:
        at_untrusted = AppTest.from_file(str(Path(app.__file__)), default_timeout=10).run()
        assert not at_untrusted.exception
        assert not at_untrusted.error
        assert len(at_untrusted.sidebar.selectbox) == 1
    finally:
        st.cache_resource.clear()

    # 2. REQUIRE_AUTH_HEADER=true defaults TRUST_IAP_HEADERS=true -> accepts & locks identity
    monkeypatch.setenv("REQUIRE_AUTH_HEADER", "true")
    actor_req_default = app._resolve_authenticated_actor(headers=spoofed_headers)
    assert actor_req_default.actor_id == "liveops_lead"
    assert actor_req_default.locked is True

    # 3. REQUIRE_AUTH_HEADER=true with TRUST_IAP_HEADERS=false -> ignores header and fails closed
    monkeypatch.setenv("TRUST_IAP_HEADERS", "false")
    st.cache_resource.clear()
    try:
        at_fail_closed = AppTest.from_file(str(Path(app.__file__)), default_timeout=10).run()
        assert not at_fail_closed.exception
        assert len(at_fail_closed.error) == 1
        assert len(at_fail_closed.sidebar.selectbox) == 0
    finally:
        st.cache_resource.clear()

    # 4. REQUIRE_AUTH_HEADER=false with TRUST_IAP_HEADERS=true -> locks identity when present
    monkeypatch.delenv("REQUIRE_AUTH_HEADER", raising=False)
    monkeypatch.setenv("TRUST_IAP_HEADERS", "true")
    actor_explicit_trust = app._resolve_authenticated_actor(headers=spoofed_headers)
    assert actor_explicit_trust.actor_id == "liveops_lead"
    assert actor_explicit_trust.masked_email == "l***@example.com"
    assert actor_explicit_trust.locked is True
