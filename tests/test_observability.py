"""Offline unit and integration tests for PR-4C observability and UI FinOps dashboard."""

from __future__ import annotations

import datetime
import json
import subprocess
import sys
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

import ai_demo.app as app
import ai_demo.observability as observability
import ai_demo.react_liveops_agent as react_liveops_agent
from ai_demo.memory_store import WorkspaceStore
from ai_demo.observability import (
    AgentRunTelemetry,
    ObservabilitySummary,
    TelemetryStore,
    build_telemetry_from_react_result,
    summarize_telemetry,
)
from ai_demo.react_liveops_agent import (
    MAX_TOTAL_BYTES_BILLED,
    SecurityViolationError,
    _ModelTurnOutput,
    run_react_agent,
)
from ai_demo.text_to_sql_demo import DEFAULT_GEMINI_MODEL, LLMResult

DUMMY_PROJECT_ID = "ci-dummy-project"
DUMMY_GEMINI_KEY = "test-dummy-gemini-key"
DUMMY_DEEPSEEK_KEY = "test-dummy-deepseek-key"


class _FakeBlob:
    """In-memory fake GCS Blob for offline GCS TelemetryStore testing."""

    def __init__(self, bucket: _FakeBucket, name: str) -> None:
        self._bucket = bucket
        self.name = name

    def exists(self) -> bool:
        return self.name in self._bucket.objects

    def upload_from_string(self, data: str, content_type: str = "text/plain") -> None:
        self._bucket.uploaded_types[self.name] = content_type
        self._bucket.objects[self.name] = data

    def download_as_text(self, encoding: str = "utf-8") -> str:
        del encoding
        if self.name not in self._bucket.objects:
            raise FileNotFoundError(self.name)
        return self._bucket.objects[self.name]


class _FakeBucket:
    """In-memory fake GCS Bucket storing object payloads."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.objects: dict[str, str] = {}
        self.uploaded_types: dict[str, str] = {}

    def blob(self, blob_name: str) -> _FakeBlob:
        return _FakeBlob(self, blob_name)


class _FakeStorageClient:
    """In-memory fake google.cloud.storage.Client."""

    def __init__(self) -> None:
        self.buckets: dict[str, _FakeBucket] = {}

    def bucket(self, bucket_name: str) -> _FakeBucket:
        if bucket_name not in self.buckets:
            self.buckets[bucket_name] = _FakeBucket(bucket_name)
        return self.buckets[bucket_name]


def _make_query_job(
    rows: list[dict[str, Any]],
    bytes_billed: int = 10 * 1024 * 1024,
) -> MagicMock:
    """Create a deterministic mock BigQuery QueryJob."""
    job = MagicMock()
    job.total_bytes_billed = bytes_billed
    job.total_bytes_processed = bytes_billed
    job.result.return_value = rows
    return job


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure deterministic offline env vars and block accidental network calls."""
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", DUMMY_GEMINI_KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", DUMMY_DEEPSEEK_KEY)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("AI_WORKSPACE_BUCKET", raising=False)
    monkeypatch.delenv("TOOL_BACKEND", raising=False)
    monkeypatch.delenv("GAME_ID", raising=False)


# ----------------------------------------------------------------------
# 1. AgentRunTelemetry serialization, deserialization & PII masking
# ----------------------------------------------------------------------


def test_agent_run_telemetry_sanitized_dict_round_trip_and_pii_masking() -> None:
    """Verify full-field PII masking and non-negative numeric normalization."""
    raw_email = "vip.taro@example.co.jp"
    raw_ipv4 = "203.0.113.42"
    raw_jp_phone = "090-1234-5678"
    raw_cn_phone = "13812345678"

    dirty_entry = AgentRunTelemetry(
        timestamp_utc=f"2026-12-09T10:00:00+00:00 contact {raw_email}",
        game_id=f"chrono_quest {raw_cn_phone}",
        tool_backend=f"local {raw_ipv4}",
        model_used=f"gemini/{DEFAULT_GEMINI_MODEL} {raw_jp_phone}",
        fallback_triggered=True,
        tool_calls_count=-4,
        bytes_billed_total=-2048,
        elapsed_seconds=-3.25,
        security_violations=-1,
        masked_pii_count=-9,
    )

    sanitized = dirty_entry.to_sanitized_dict()
    serialized = json.dumps(sanitized, ensure_ascii=False)
    for leaked in (raw_email, raw_ipv4, raw_jp_phone, raw_cn_phone):
        assert leaked not in serialized

    assert "[MASKED_EMAIL]" in sanitized["timestamp_utc"]
    assert "[MASKED_PHONE]" in sanitized["game_id"]
    assert "[MASKED_IP]" in sanitized["tool_backend"]
    assert "[MASKED_PHONE]" in sanitized["model_used"]
    assert sanitized["fallback_triggered"] is True
    assert sanitized["tool_calls_count"] == 0
    assert sanitized["bytes_billed_total"] == 0
    assert sanitized["elapsed_seconds"] == 0.0
    assert sanitized["security_violations"] == 0
    assert sanitized["masked_pii_count"] == 0

    clean_entry = AgentRunTelemetry(
        timestamp_utc="2026-12-09T12:00:00+00:00",
        game_id="chrono_quest",
        tool_backend="mcp",
        model_used=f"gemini/{DEFAULT_GEMINI_MODEL}",
        fallback_triggered=False,
        tool_calls_count=3,
        bytes_billed_total=10_485_760,
        elapsed_seconds=1.2345,
        security_violations=0,
        masked_pii_count=2,
    )
    rehydrated = AgentRunTelemetry.from_dict(clean_entry.to_sanitized_dict())
    assert rehydrated == clean_entry

    with pytest.raises(ValueError, match="mapping"):
        AgentRunTelemetry.from_dict(["not", "a", "mapping"])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="timestamp_utc"):
        AgentRunTelemetry.from_dict({"game_id": "chrono_quest"})
    with pytest.raises(ValueError, match="game_id"):
        AgentRunTelemetry.from_dict({"timestamp_utc": "2026-12-09T00:00:00+00:00"})


# ----------------------------------------------------------------------
# 2. TelemetryStore local JSONL, concurrency, truncation, isolation & window
# ----------------------------------------------------------------------


def test_telemetry_store_local_concurrency_truncation_isolation_and_window(
    tmp_path: Path,
) -> None:
    """Verify local JSONL concurrency, max_entries, tenant isolation, and 24h window."""
    store = TelemetryStore(local_dir=tmp_path)
    assert store.backend_name == "local"

    # Multi-thread concurrent writes must produce valid JSONL with all 32 entries intact
    now = datetime.datetime.now(datetime.UTC)

    def _write_worker(idx: int) -> dict[str, Any]:
        ts = (now - datetime.timedelta(minutes=60 - idx)).isoformat()
        entry = AgentRunTelemetry(
            timestamp_utc=ts,
            game_id="chrono_quest",
            tool_backend="local",
            model_used=f"gemini/model-{idx} player{idx}@example.com",
            fallback_triggered=(idx % 5 == 0),
            tool_calls_count=2,
            bytes_billed_total=1_048_576,
            elapsed_seconds=0.5 + idx * 0.01,
            security_violations=0,
            masked_pii_count=1,
        )
        return store.record(entry)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_write_worker, range(32)))

    assert len(results) == 32
    jsonl_path = tmp_path / "observability" / "chrono_quest" / "agent_runs.jsonl"
    assert jsonl_path.is_file()
    raw_lines = [ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(raw_lines) == 32
    for raw_line in raw_lines:
        parsed = json.loads(raw_line)
        assert parsed["game_id"] == "chrono_quest"
        assert "@example.com" not in raw_line
        assert "[MASKED_EMAIL]" in parsed["model_used"]

    # Newest-first ordering & limit truncation
    recent_5 = store.load_recent("chrono_quest", limit=5)
    assert len(recent_5) == 5
    timestamps_5 = [item.timestamp_utc for item in recent_5]
    assert timestamps_5 == sorted(timestamps_5, reverse=True)
    assert len(store.load_recent("chrono_quest", limit=100)) == 32

    # max_entries truncation keeps most recent N lines
    capped_dir = tmp_path / "capped"
    capped_store = TelemetryStore(local_dir=capped_dir, max_entries=5)
    for i in range(12):
        capped_store.record(
            AgentRunTelemetry(
                timestamp_utc=(now - datetime.timedelta(minutes=20 - i)).isoformat(),
                game_id="chrono_quest",
                tool_backend="local",
                model_used=f"run-{i:02d}",
                fallback_triggered=False,
                tool_calls_count=i,
                bytes_billed_total=1000,
                elapsed_seconds=1.0,
            )
        )
    capped_file = capped_dir / "observability" / "chrono_quest" / "agent_runs.jsonl"
    capped_lines = [ln for ln in capped_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(capped_lines) == 5
    loaded_capped = capped_store.load_recent("chrono_quest", limit=50)
    assert [entry.model_used for entry in loaded_capped] == [
        "run-11",
        "run-10",
        "run-09",
        "run-08",
        "run-07",
    ]

    # Cross-tenant isolation (chrono_quest vs aether_chronicle)
    store.record(
        AgentRunTelemetry(
            timestamp_utc=now.isoformat(),
            game_id="aether_chronicle",
            tool_backend="mcp",
            model_used="deepseek/deepseek-chat",
            fallback_triggered=True,
            tool_calls_count=1,
            bytes_billed_total=2_097_152,
            elapsed_seconds=2.5,
        )
    )
    aether_runs = store.load_recent("aether_chronicle", limit=50)
    assert len(aether_runs) == 1
    assert aether_runs[0].game_id == "aether_chronicle"
    assert aether_runs[0].tool_backend == "mcp"
    assert len(store.load_recent("chrono_quest", limit=50)) == 32

    # 24h time window filtering + corrupted JSONL line tolerance
    window_dir = tmp_path / "window"
    window_store = TelemetryStore(local_dir=window_dir)
    for hours_ago, tag in ((48, "old-48h"), (25, "old-25h"), (23, "in-23h"), (1, "in-1h")):
        window_store.record(
            AgentRunTelemetry(
                timestamp_utc=(now - datetime.timedelta(hours=hours_ago)).isoformat(),
                game_id="chrono_quest",
                tool_backend="local",
                model_used=tag,
                fallback_triggered=False,
                tool_calls_count=1,
                bytes_billed_total=1024,
                elapsed_seconds=1.0,
            )
        )
    window_file = window_dir / "observability" / "chrono_quest" / "agent_runs.jsonl"
    corrupt_payload = "\n".join(
        [
            "{not valid json",
            "[1, 2, 3]",
            '{"unexpected": "missing required keys"}',
            '{"timestamp_utc": "2026-12-09T00:00:00+00:00", "game_id": "chrono_quest", '
            '"bytes_billed_total": "not_an_int"}',
            '{"timestamp_utc": "bad-ts", "game_id": "chrono_quest", "model_used": "bad-ts-row"}',
            "",
        ]
    )
    with window_file.open("a", encoding="utf-8") as fh:
        fh.write(corrupt_payload + "\n")

    recent_24h = window_store.load_recent("chrono_quest", limit=50, since_hours=24.0)
    assert [item.model_used for item in recent_24h] == ["in-1h", "in-23h"]

    all_valid = window_store.load_recent("chrono_quest", limit=50, since_hours=None)
    assert [item.model_used for item in all_valid] == [
        "in-1h",
        "in-23h",
        "old-25h",
        "old-48h",
        "bad-ts-row",
    ]


@pytest.mark.parametrize(
    "bad_game_id",
    [
        "../secret",
        "chrono/../aether",
        "chrono/quest",
        "chrono\\quest",
        "Chrono_Quest",
        "1chrono",
        "_chrono",
        "",
        "   ",
        "chrono quest",
    ],
)
def test_telemetry_store_rejects_path_traversal_and_invalid_game_id(
    tmp_path: Path,
    bad_game_id: str,
) -> None:
    """Ensure strict ^[a-z][a-z0-9_]*$ check blocks path traversal on read and write."""
    store = TelemetryStore(local_dir=tmp_path)
    bad_entry = AgentRunTelemetry(
        timestamp_utc="2026-12-09T12:00:00+00:00",
        game_id=bad_game_id,
        tool_backend="local",
        model_used="gemini/gemini-3.8-flash",
        fallback_triggered=False,
        tool_calls_count=0,
        bytes_billed_total=0,
        elapsed_seconds=0.1,
    )
    with pytest.raises(ValueError, match="Invalid game_id"):
        store.record(bad_entry)
    with pytest.raises(ValueError, match="Invalid game_id"):
        store.load_recent(bad_game_id)


# ----------------------------------------------------------------------
# 3. TelemetryStore with mocked GCS WorkspaceStore
# ----------------------------------------------------------------------


def test_telemetry_store_gcs_backend_via_workspace_store_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify TelemetryStore reads/writes observability/<game_id>/agent_runs.jsonl on GCS."""
    fake_client = _FakeStorageClient()
    ws = WorkspaceStore(bucket_name="test-ai-workspace-bucket", storage_client=fake_client)
    store = TelemetryStore(workspace_store=ws)
    assert store.backend_name == "gcs"

    ts = datetime.datetime.now(datetime.UTC).isoformat()
    recorded = store.record(
        AgentRunTelemetry(
            timestamp_utc=ts,
            game_id="aether_chronicle",
            tool_backend="mcp",
            model_used="gemini/gemini-3.8-flash contact ops@example.com 090-1111-2222",
            fallback_triggered=False,
            tool_calls_count=2,
            bytes_billed_total=5_242_880,
            elapsed_seconds=1.8,
            security_violations=0,
            masked_pii_count=2,
        )
    )
    assert "ops@example.com" not in recorded["model_used"]
    assert "090-1111-2222" not in recorded["model_used"]

    expected_obj = "observability/aether_chronicle/agent_runs.jsonl"
    bucket = fake_client.buckets["test-ai-workspace-bucket"]
    assert expected_obj in bucket.objects
    assert "ops@example.com" not in bucket.objects[expected_obj]
    assert "090-1111-2222" not in bucket.objects[expected_obj]

    loaded = store.load_recent("aether_chronicle", limit=10, since_hours=24.0)
    assert len(loaded) == 1
    assert loaded[0].bytes_billed_total == 5_242_880
    assert loaded[0].masked_pii_count == 2

    # Also verify AI_WORKSPACE_BUCKET auto-wiring when workspace_store=None & local_dir=None
    lazy_client = _FakeStorageClient()
    fake_storage_mod = types.ModuleType("google.cloud.storage")
    fake_storage_mod.Client = lambda: lazy_client  # type: ignore[attr-defined]
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "env-observability-bucket")
    monkeypatch.setitem(sys.modules, "google.cloud.storage", fake_storage_mod)

    auto_store = TelemetryStore()
    assert auto_store.backend_name == "gcs"
    auto_store.record(
        AgentRunTelemetry(
            timestamp_utc=ts,
            game_id="chrono_quest",
            tool_backend="local",
            model_used="gemini/gemini-3.8-flash",
            fallback_triggered=False,
            tool_calls_count=1,
            bytes_billed_total=1_048_576,
            elapsed_seconds=0.5,
        )
    )
    assert (
        "observability/chrono_quest/agent_runs.jsonl"
        in lazy_client.buckets["env-observability-bucket"].objects
    )


# ----------------------------------------------------------------------
# 4. summarize_telemetry aggregation precision
# ----------------------------------------------------------------------


def test_summarize_telemetry_empty_and_mixed_runs() -> None:
    """Verify exact aggregation for empty sequences and mixed fallback/security runs."""
    empty_summary = summarize_telemetry([])
    assert empty_summary == ObservabilitySummary(
        total_runs=0,
        avg_elapsed_seconds=0.0,
        total_bytes_billed=0,
        total_bytes_billed_mb=0.0,
        fallback_count=0,
        fallback_rate=0.0,
        total_tool_calls=0,
        total_security_violations=0,
        total_masked_pii_count=0,
    )

    entries = [
        AgentRunTelemetry(
            timestamp_utc="2026-12-09T10:00:00+00:00",
            game_id="chrono_quest",
            tool_backend="local",
            model_used=f"gemini/{DEFAULT_GEMINI_MODEL}",
            fallback_triggered=False,
            tool_calls_count=3,
            bytes_billed_total=2 * 1024 * 1024,
            elapsed_seconds=1.5,
            security_violations=0,
            masked_pii_count=2,
        ),
        AgentRunTelemetry(
            timestamp_utc="2026-12-09T11:00:00+00:00",
            game_id="chrono_quest",
            tool_backend="mcp",
            model_used="deepseek/deepseek-chat",
            fallback_triggered=True,
            tool_calls_count=2,
            bytes_billed_total=3 * 1024 * 1024,
            elapsed_seconds=2.5,
            security_violations=1,
            masked_pii_count=1,
        ),
        AgentRunTelemetry(
            timestamp_utc="2026-12-09T12:00:00+00:00",
            game_id="chrono_quest",
            tool_backend="fast_mode",
            model_used=f"gemini/{DEFAULT_GEMINI_MODEL}",
            fallback_triggered=False,
            tool_calls_count=1,
            bytes_billed_total=1 * 1024 * 1024,
            elapsed_seconds=2.0,
            security_violations=2,
            masked_pii_count=4,
        ),
    ]
    summary = summarize_telemetry(entries)
    assert summary.total_runs == 3
    assert summary.avg_elapsed_seconds == pytest.approx(2.0)
    assert summary.total_bytes_billed == 6 * 1024 * 1024
    assert summary.total_bytes_billed_mb == pytest.approx(6.0)
    assert summary.fallback_count == 1
    assert summary.fallback_rate == pytest.approx(1 / 3)
    assert summary.total_tool_calls == 6
    assert summary.total_security_violations == 3
    assert summary.total_masked_pii_count == 7

    built = build_telemetry_from_react_result(
        {
            "model_used": "gemini/gemini-3.8-flash",
            "fallback_triggered": True,
            "tool_trace": [{"step": 1, "tool": "get_dbt_schema"}],
            "bytes_billed_total": 4_194_304,
            "elapsed_seconds": 1.25,
            "tool_backend": "local",
        },
        game_id="chrono_quest",
        security_violations=0,
        masked_pii_count=5,
    )
    assert built.tool_calls_count == 1
    assert built.bytes_billed_total == 4_194_304
    assert built.fallback_triggered is True
    assert built.masked_pii_count == 5


# ----------------------------------------------------------------------
# 5. run_react_agent integration with TelemetryStore
# ----------------------------------------------------------------------


def test_run_react_agent_telemetry_default_none_and_store_recording(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify zero side effects when telemetry_store=None and safe recording on normal/violation."""
    import ai_demo.memory_store as pkg_memory_store

    isolated_default_dir = tmp_path / "unused_default_workspace"
    monkeypatch.setattr(pkg_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", isolated_default_dir)

    bq_client = MagicMock()
    bq_client.query.return_value = _make_query_job(
        [
            {
                "user_id": "u_obs_1",
                "note": "Contact alice@example.com from 192.168.1.10 or 090-1234-5678",
            }
        ],
        bytes_billed=8 * 1024 * 1024,
    )

    def _fake_step_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        del system_prompt, gemini_contents, timeout_seconds, allow_tools
        if step_idx == 1:
            return _ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "sql_obs_1",
                        "name": "execute_readonly_bigquery",
                        "arguments": {
                            "sql": (
                                "SELECT user_id, note "
                                f"FROM `{DUMMY_PROJECT_ID}.analytics_marts."
                                "mart_ai_player_churn_context` LIMIT 5"
                            )
                        },
                    }
                ],
            )
        return _ModelTurnOutput(text="Conclusion: VIP ticket reviewed safely.", tool_calls=[])

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)

    # Case A: telemetry_store=None -> returns telemetry dict with zero filesystem side effects
    res_no_store = run_react_agent(
        question="Review ticket for bob@example.com",
        provider="gemini",
        bq_client=bq_client,
        project_id=DUMMY_PROJECT_ID,
    )
    assert not isolated_default_dir.exists()
    assert {
        "answer",
        "model_used",
        "fallback_triggered",
        "tool_trace",
        "bytes_billed_total",
        "elapsed_seconds",
        "tool_backend",
        "telemetry",
    }.issubset(res_no_store.keys())
    assert res_no_store["telemetry"]["game_id"] == "chrono_quest"
    assert res_no_store["telemetry"]["bytes_billed_total"] == 8 * 1024 * 1024
    assert res_no_store["telemetry"]["masked_pii_count"] >= 4
    assert res_no_store["telemetry"]["security_violations"] == 0

    # Case B: telemetry_store provided -> JSONL written cleanly for aether_chronicle
    t_store = TelemetryStore(local_dir=tmp_path / "obs_store")
    res_with_store = run_react_agent(
        question="Review ticket for carol@example.com and 13812345678",
        provider="gemini",
        bq_client=bq_client,
        project_id=DUMMY_PROJECT_ID,
        game_id="aether_chronicle",
        telemetry_store=t_store,
    )
    assert res_with_store["telemetry"]["game_id"] == "aether_chronicle"
    loaded_ac = t_store.load_recent("aether_chronicle", limit=10)
    assert len(loaded_ac) == 1
    assert loaded_ac[0].bytes_billed_total == 8 * 1024 * 1024
    assert loaded_ac[0].tool_calls_count == 1
    assert loaded_ac[0].security_violations == 0
    assert loaded_ac[0].masked_pii_count >= 5

    # Case C: SecurityViolationError -> records security_violations=1 and re-raises untouched
    def _evil_step_gemini(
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
                    "call_id": "bad_drop",
                    "name": "execute_readonly_bigquery",
                    "arguments": {
                        "sql": (
                            f"DROP TABLE `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary`"
                        )
                    },
                }
            ],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _evil_step_gemini)
    with pytest.raises(SecurityViolationError):
        run_react_agent(
            question="Drop KPI table please",
            provider="gemini",
            bq_client=bq_client,
            project_id=DUMMY_PROJECT_ID,
            game_id="aether_chronicle",
            telemetry_store=t_store,
        )

    loaded_after_sec = t_store.load_recent("aether_chronicle", limit=10)
    assert len(loaded_after_sec) == 2
    assert loaded_after_sec[0].security_violations == 1

    # Case D: Failing TelemetryStore never blocks normal answer or hides SecurityViolationError
    failing_store = MagicMock()
    failing_store.record.side_effect = RuntimeError("simulated disk full")
    capsys.readouterr()
    with pytest.raises(SecurityViolationError):
        run_react_agent(
            question="Drop KPI table again",
            provider="gemini",
            bq_client=bq_client,
            project_id=DUMMY_PROJECT_ID,
            telemetry_store=failing_store,
        )
    assert "Observability Warning" in capsys.readouterr().err

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)
    capsys.readouterr()
    res_fail_open = run_react_agent(
        question="Safe question",
        provider="gemini",
        bq_client=bq_client,
        project_id=DUMMY_PROJECT_ID,
        telemetry_store=failing_store,
    )
    assert res_fail_open["answer"] == "Conclusion: VIP ticket reviewed safely."
    assert "Observability Warning" in capsys.readouterr().err


# ----------------------------------------------------------------------
# 6. app.py FinOps helpers, Fast Mode recording & Streamlit AppTest UI
# ----------------------------------------------------------------------


def test_compute_budget_usage_boundaries() -> None:
    """Verify _compute_budget_usage handles 0, normal, over-cap clamping, negative, and zero cap."""
    used_0, cap_0, ratio_0 = app._compute_budget_usage(0)
    assert used_0 == 0.0
    assert cap_0 == pytest.approx(100.0)
    assert ratio_0 == 0.0

    used_half, cap_half, ratio_half = app._compute_budget_usage(50 * 1024 * 1024)
    assert used_half == pytest.approx(50.0)
    assert cap_half == pytest.approx(100.0)
    assert ratio_half == pytest.approx(0.5)

    used_over, cap_over, ratio_over = app._compute_budget_usage(150 * 1024 * 1024)
    assert used_over == pytest.approx(150.0)
    assert cap_over == pytest.approx(100.0)
    assert ratio_over == 1.0

    used_neg, cap_neg, ratio_neg = app._compute_budget_usage(-1024)
    assert used_neg == 0.0
    assert cap_neg == pytest.approx(100.0)
    assert ratio_neg == 0.0

    used_bool, _, ratio_bool = app._compute_budget_usage(True)  # type: ignore[arg-type]
    assert used_bool == 0.0
    assert ratio_bool == 0.0

    used_zero_cap, cap_zero_cap, ratio_zero_cap = app._compute_budget_usage(1024, max_bytes=0)
    assert used_zero_cap == pytest.approx(1024 / (1024 * 1024))
    assert cap_zero_cap == 0.0
    assert ratio_zero_cap == 0.0
    assert MAX_TOTAL_BYTES_BILLED == 100 * 1024 * 1024


def test_app_fast_mode_telemetry_and_streamlit_finops_dashboard(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify Fast Mode telemetry persistence and end-to-end AppTest FinOps & sidebar rendering."""
    import google.cloud.bigquery as bigquery_mod
    import memory_store
    import react_liveops_agent as plain_react_liveops_agent
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    import ai_demo.memory_store as pkg_memory_store

    # Part 1: Fast Mode records tool_backend='fast_mode' safely into TelemetryStore
    ws_fast = WorkspaceStore(local_dir=tmp_path / "fast_ws")
    t_fast = TelemetryStore(workspace_store=ws_fast)

    class _StubSt:
        def error(self, *args: Any, **kwargs: Any) -> None:
            pass

        def spinner(self, *args: Any, **kwargs: Any) -> Any:
            class _Ctx:
                def __enter__(self) -> None:
                    return None

                def __exit__(self, *a: Any) -> bool:
                    return False

            return _Ctx()

        def expander(self, *args: Any, **kwargs: Any) -> Any:
            return self.spinner()

        def markdown(self, *args: Any, **kwargs: Any) -> None:
            pass

        def code(self, *args: Any, **kwargs: Any) -> None:
            pass

    monkeypatch.setattr(app, "st", _StubSt())
    monkeypatch.setattr(app, "get_dbt_metadata", lambda: "models: []")
    monkeypatch.setattr(app, "get_bq_client", lambda project_id, location: MagicMock())
    monkeypatch.setattr(
        app,
        "generate_sql_with_meta",
        lambda **kwargs: LLMResult(
            text=(
                "SELECT metric_date_jst, dau "
                f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` LIMIT 5"
            ),
            provider="gemini",
            model=DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        ),
    )
    monkeypatch.setattr(
        app,
        "run_safe_query",
        lambda client, sql: ([{"metric_date_jst": "2026-12-09", "dau": 1000}], 2048, 5_242_880),
    )
    monkeypatch.setattr(
        app,
        "summarize_answer_with_meta",
        lambda **kwargs: LLMResult(
            text="DAU is 1,000.",
            provider="gemini",
            model=DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        ),
    )

    fast_msg = app._execute_fast_turn(
        question="Show DAU for lead@example.com",
        selected_provider="gemini",
        project_id=DUMMY_PROJECT_ID,
        bq_location="asia-northeast1",
        attachments=[],
        telemetry_store=t_fast,
        game_id="chrono_quest",
    )
    assert fast_msg is not None
    fast_runs = t_fast.load_recent("chrono_quest", limit=10)
    assert len(fast_runs) == 1
    assert fast_runs[0].tool_backend == "fast_mode"
    assert fast_runs[0].bytes_billed_total == 5_242_880
    assert fast_runs[0].masked_pii_count >= 1
    assert fast_runs[0].security_violations == 0

    # Part 2: AppTest verifies Sidebar Tool Backend + FinOps dashboard expander, progress, metrics
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ui_ws")
    monkeypatch.setattr(pkg_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ui_ws")
    monkeypatch.setattr(bigquery_mod, "Client", lambda **kwargs: MagicMock())

    ui_telemetry = TelemetryStore(local_dir=tmp_path / "ui_ws")
    now = datetime.datetime.now(datetime.UTC)
    ui_telemetry.record(
        AgentRunTelemetry(
            timestamp_utc=(now - datetime.timedelta(hours=1)).isoformat(),
            game_id="chrono_quest",
            tool_backend="mcp",
            model_used=f"gemini/{DEFAULT_GEMINI_MODEL}",
            fallback_triggered=False,
            tool_calls_count=2,
            bytes_billed_total=20 * 1024 * 1024,
            elapsed_seconds=1.5,
            security_violations=0,
            masked_pii_count=1,
        )
    )
    ui_telemetry.record(
        AgentRunTelemetry(
            timestamp_utc=(now - datetime.timedelta(minutes=10)).isoformat(),
            game_id="chrono_quest",
            tool_backend="mcp",
            model_used="deepseek/deepseek-chat",
            fallback_triggered=True,
            tool_calls_count=1,
            bytes_billed_total=5 * 1024 * 1024,
            elapsed_seconds=3.5,
            security_violations=1,
            masked_pii_count=0,
        )
    )

    def _fake_run_react_agent(**kwargs: Any) -> dict[str, Any]:
        t_store = kwargs.get("telemetry_store")
        res = {
            "answer": "结论：今日 DAU 正常，已检查重点关卡。",
            "model_used": f"gemini/{DEFAULT_GEMINI_MODEL}",
            "fallback_triggered": False,
            "tool_trace": [
                {
                    "step": 1,
                    "tool": "execute_readonly_bigquery",
                    "status": "ok",
                    "provider": "gemini",
                    "backend": "mcp",
                    "elapsed_s": 0.42,
                }
            ],
            "bytes_billed_total": 10 * 1024 * 1024,
            "elapsed_seconds": 0.5,
            "tool_backend": "mcp",
        }
        if t_store is not None:
            t_store.record(
                build_telemetry_from_react_result(
                    res,
                    game_id=kwargs.get("game_id") or "chrono_quest",
                )
            )
        return res

    monkeypatch.setattr(react_liveops_agent, "run_react_agent", _fake_run_react_agent)
    monkeypatch.setattr(plain_react_liveops_agent, "run_react_agent", _fake_run_react_agent)
    monkeypatch.setenv("TOOL_BACKEND", "mcp")
    monkeypatch.setenv("ENABLE_BACKGROUND_COPILOT", "false")

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=10).run()
        assert not at.exception
        assert not at.error

        sidebar_captions = [c.value for c in at.sidebar.caption]
        assert any("chrono_quest" in cap and "Chrono Quest" in cap for cap in sidebar_captions)
        assert any("**Tool Backend:** `mcp`" in cap for cap in sidebar_captions)

        # Switch to Ops view: 2 persisted runs -> 25.00 MB cumulative, fallback 50.0%, security 1
        at.segmented_control(key="active_view").set_value(app.VIEW_OPS).run()
        assert not at.exception
        assert not at.error
        assert len(at.metric) >= 5
        metric_map = {m.label: m.value for m in at.metric}
        assert metric_map["24h 実行回数"] == "2"
        assert metric_map["平均応答時間"] == "2.50 s"
        assert metric_map["24h 累計課金 MB"] == "25.00 MB"
        assert metric_map["フォールバック率 %"] == "50.0%"
        assert metric_map["セキュリティブロック数"] == "1"

        assert len(at.progress) == 1
        assert "5.00 MB / 100.00 MB" in at.progress[0].text

        # Execute a ReAct turn in AI Copilot view -> updates session budget (10 MB) + trace summary
        at.segmented_control(key="active_view").set_value(app.VIEW_COPILOT).run()
        at.chat_input(key="chat_input").set_value("检查今日 KPI 与重点关卡").run()
        assert not at.exception
        assert not at.error

        at.segmented_control(key="active_view").set_value(app.VIEW_OPS).run()
        assert not at.exception
        assert not at.error
        updated_metrics = {m.label: m.value for m in at.metric}
        assert updated_metrics["24h 実行回数"] == "3"
        assert updated_metrics["24h 累計課金 MB"] == "35.00 MB"
        assert "10.00 MB / 100.00 MB" in at.progress[0].text
        assert any("execute_readonly_bigquery(ok)" in c.value for c in at.caption)
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_observability_module_supports_direct_script_import() -> None:
    """Verify ai_demo/observability.py can be imported directly without package context."""
    obs_path = Path(observability.__file__).resolve()
    cmd = [
        sys.executable,
        "-c",
        (
            f"import sys; sys.path.insert(0, {str(obs_path.parent)!r}); "
            "import observability; "
            "assert hasattr(observability, 'TelemetryStore')"
        ),
    ]
    completed = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stderr
