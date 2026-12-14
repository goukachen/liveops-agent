"""Unit, red-team, bare-import, pure-Japanese, and AppTest E2E tests for background Copilot."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import background_jobs as plain_background_jobs  # noqa: E402
import dashboard_data as plain_dashboard_data  # noqa: E402
import memory_store as plain_memory_store  # noqa: E402
import react_liveops_agent as plain_react_liveops_agent  # noqa: E402
import text_to_sql_demo as plain_text_to_sql_demo  # noqa: E402

import ai_demo.app as app  # noqa: E402
import ai_demo.background_jobs as background_jobs  # noqa: E402
import ai_demo.dashboard_data as dashboard_data  # noqa: E402
import ai_demo.memory_store as memory_store  # noqa: E402
import ai_demo.observability as observability  # noqa: E402
import ai_demo.react_liveops_agent as react_liveops_agent  # noqa: E402
import ai_demo.tenant_config as tenant_config  # noqa: E402
import ai_demo.text_to_sql_demo as text_to_sql_demo  # noqa: E402
from ai_demo.text_to_sql_demo import DEFAULT_GEMINI_MODEL, LLMResult  # noqa: E402

DUMMY_PROJECT_ID = "ci-dummy-project"
_SIMPLIFIED_ONLY_CHARS = set(
    "据连游戏删编创读选输详态权领变对错题该实业计统汇价费资键"
    "码级类组构设启继换转复审签绝许仅从发线图库传载请话语说认证测验"
    "这们为对设历记显获请暂删仅关卡币汇营长氪劝个业东丝严两丧丰临举义乌乐习书买乱争于亏云亚产亲"
)


@pytest.fixture(autouse=True)
def _reset_bg_manager_and_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    background_jobs.reset_copilot_job_manager(wait=True)
    monkeypatch.delenv("ENABLE_BACKGROUND_COPILOT", raising=False)
    yield
    background_jobs.reset_copilot_job_manager(wait=True)


# ---------------------------------------------------------------------------
# 1. Env Flag, Singleton Sharing & CopilotJobManager Lifecycle
# ---------------------------------------------------------------------------


def test_enable_background_copilot_env_flag_and_shared_singleton(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ENABLE_BACKGROUND_COPILOT defaults to True and singleton is shared across import paths."""
    assert background_jobs.is_background_copilot_enabled() is True
    assert plain_background_jobs.is_background_copilot_enabled() is True

    for truthy in ("true", "1", "YES", "on"):
        monkeypatch.setenv("ENABLE_BACKGROUND_COPILOT", truthy)
        assert background_jobs.is_background_copilot_enabled() is True

    for falsy in ("false", "0", "No", "OFF"):
        monkeypatch.setenv("ENABLE_BACKGROUND_COPILOT", falsy)
        assert background_jobs.is_background_copilot_enabled() is False

    monkeypatch.setenv("ENABLE_BACKGROUND_COPILOT", "unexpected_value")
    assert background_jobs.is_background_copilot_enabled() is True

    m1 = background_jobs.get_copilot_job_manager()
    m2 = plain_background_jobs.get_copilot_job_manager()
    assert m1 is m2
    plain_background_jobs.reset_copilot_job_manager(wait=True)
    m3 = background_jobs.get_copilot_job_manager()
    assert m3 is not m1


def test_copilot_job_manager_lifecycle_store_persistence_progress_and_duplicate_guard(
    tmp_path: Path,
) -> None:
    """Verify async execution, progress steps, WorkspaceStore save, and duplicate rejection."""
    ws = memory_store.WorkspaceStore(local_dir=tmp_path / "ws")
    base_sess = ws.save_session(
        "user_a",
        {
            "session_id": None,
            "actor_id": "user_a",
            "messages": [{"role": "user", "content": "DAU の推移を確認して"}],
        },
    )
    sid = str(base_sess["session_id"])

    started_evt = threading.Event()
    release_evt = threading.Event()
    manager = background_jobs.CopilotJobManager(max_workers=2, max_jobs=8, job_ttl_seconds=3600.0)
    try:

        def _worker(on_progress: Any) -> dict[str, Any]:
            on_progress("ステップ 1: user@example.com の問い合わせを検証中")
            started_evt.set()
            assert release_evt.wait(timeout=5.0)
            on_progress("ステップ 2: 回答を整理中")
            return app._build_assistant_message(
                "DAU は 12,500 で安定しています。",
                meta={"mode": app.MODE_REACT, "model_used": "gemini/test", "bytes_billed_total": 0},
            )

        submitted = manager.submit_job(
            actor_id="user_a",
            game_id="chrono_quest",
            session_id=sid,
            question="Please check user@example.com and phone 090-1234-5678 " + ("x" * 160),
            mode=app.MODE_REACT,
            worker_fn=_worker,
            store=ws,
            base_session=base_sess,
        )
        assert submitted.status == "running"
        assert "user@example.com" not in submitted.question_preview
        assert "090-1234-5678" not in submitted.question_preview
        assert "[MASKED_EMAIL]" in submitted.question_preview
        assert len(submitted.question_preview) <= background_jobs.DEFAULT_QUESTION_PREVIEW_CHARS

        assert started_evt.wait(timeout=5.0)
        running_view = manager.get_active_job_for_session(
            actor_id="user_a",
            game_id="chrono_quest",
            session_id=sid,
        )
        assert running_view is not None
        assert running_view.job_id == submitted.job_id
        assert running_view.status == "running"
        assert any("[MASKED_EMAIL]" in step for step in running_view.progress_steps)
        assert all("user@example.com" not in step for step in running_view.progress_steps)

        # Duplicate concurrent submission for same (actor_id, game_id, session_id) must fail
        with pytest.raises(background_jobs.DuplicateSessionJobError):
            manager.submit_job(
                actor_id="user_a",
                game_id="chrono_quest",
                session_id=sid,
                question="重複送信",
                mode=app.MODE_REACT,
                worker_fn=lambda _p: {},
                store=ws,
                base_session=base_sess,
            )

        release_evt.set()
        finished = manager.wait_for_job(submitted.job_id, actor_id="user_a", timeout=5.0)
        assert finished is not None
        assert finished.status == "completed"
        assert finished.finished_at is not None
        assert finished.acknowledged is False
        assert finished.assistant_msg is not None
        assert finished.assistant_msg["content"] == "DAU は 12,500 で安定しています。"
        assert finished.saved_session is not None
        assert [m["role"] for m in finished.saved_session["messages"]] == ["user", "assistant"]

        # Verify persisted directly to WorkspaceStore even before any UI rerun
        reloaded = ws.load_session("user_a", sid)
        assert reloaded is not None
        assert [m["role"] for m in reloaded["messages"]] == ["user", "assistant"]
        assert reloaded["messages"][1]["content"] == "DAU は 12,500 で安定しています。"

        # Active running lookup clears after completion; acknowledge marks consumed
        assert (
            manager.get_active_job_for_session(
                actor_id="user_a",
                game_id="chrono_quest",
                session_id=sid,
            )
            is None
        )
        acked = manager.acknowledge_job(submitted.job_id, actor_id="user_a")
        assert acked is not None
        assert acked.acknowledged is True
        assert (
            manager.list_jobs_for_actor(
                actor_id="user_a",
                game_id="chrono_quest",
                include_acknowledged=False,
            )
            == []
        )
    finally:
        manager.shutdown(wait=True)


def test_copilot_job_manager_failure_masking_capacity_and_ttl_eviction() -> None:
    """Verify failed jobs mask PII in errors and evict oldest finished jobs by capacity & TTL."""
    clock_state = {"now": 100.0}
    manager = background_jobs.CopilotJobManager(
        max_workers=2,
        max_jobs=3,
        job_ttl_seconds=60.0,
        clock=lambda: clock_state["now"],
    )
    try:

        def _failing_worker(_on_progress: Any) -> dict[str, Any]:
            raise RuntimeError("Upstream error for secret@example.com phone 090-1111-2222")

        fail_job = manager.submit_job(
            actor_id="actor_1",
            game_id="chrono_quest",
            session_id="sess_fail",
            question="失敗テスト",
            mode=app.MODE_FAST,
            worker_fn=_failing_worker,
        )
        done_fail = manager.wait_for_job(fail_job.job_id, actor_id="actor_1", timeout=5.0)
        assert done_fail is not None
        assert done_fail.status == "failed"
        assert "secret@example.com" not in done_fail.error_message
        assert "090-1111-2222" not in done_fail.error_message
        assert "[MASKED_EMAIL]" in done_fail.error_message

        # Submit 2 more jobs sequentially at increasing timestamps (max_jobs=3)
        clock_state["now"] = 110.0
        j2 = manager.submit_job(
            actor_id="actor_1",
            game_id="chrono_quest",
            session_id="sess_2",
            question="Q2",
            mode=app.MODE_FAST,
            worker_fn=lambda: {"role": "assistant", "content": "A2", "meta": {}},
        )
        assert manager.wait_for_job(j2.job_id, actor_id="actor_1", timeout=5.0) is not None

        clock_state["now"] = 120.0
        j3 = manager.submit_job(
            actor_id="actor_1",
            game_id="chrono_quest",
            session_id="sess_3",
            question="Q3",
            mode=app.MODE_FAST,
            worker_fn=lambda: {"role": "assistant", "content": "A3", "meta": {}},
        )
        assert manager.wait_for_job(j3.job_id, actor_id="actor_1", timeout=5.0) is not None

        # 4th job at t=130 must evict the oldest finished job (fail_job at t=100)
        clock_state["now"] = 130.0
        j4 = manager.submit_job(
            actor_id="actor_1",
            game_id="chrono_quest",
            session_id="sess_4",
            question="Q4",
            mode=app.MODE_FAST,
            worker_fn=lambda: {"role": "assistant", "content": "A4", "meta": {}},
        )
        assert manager.wait_for_job(j4.job_id, actor_id="actor_1", timeout=5.0) is not None

        assert manager.get_job(fail_job.job_id, actor_id="actor_1") is None
        remaining_ids = {
            j.job_id
            for j in manager.list_jobs_for_actor(actor_id="actor_1", game_id="chrono_quest")
        }
        assert remaining_ids == {j2.job_id, j3.job_id, j4.job_id}

        # Advance clock past TTL of j2 (110 + 60 = 170) and j3 (120 + 60 = 180), before j4 (190)
        clock_state["now"] = 185.0
        assert manager.get_job(j2.job_id, actor_id="actor_1") is None
        assert manager.get_job(j3.job_id, actor_id="actor_1") is None
        assert manager.get_job(j4.job_id, actor_id="actor_1") is not None
    finally:
        manager.shutdown(wait=True)


# ---------------------------------------------------------------------------
# 2. Cross-Actor & Cross-Tenant Isolation Red-Team Tests
# ---------------------------------------------------------------------------


def test_cross_actor_and_cross_tenant_job_isolation_red_team() -> None:
    """User B cannot read, list, wait on, or acknowledge User A's background jobs."""
    manager = background_jobs.CopilotJobManager(max_workers=2)
    release_a = threading.Event()
    try:

        def _worker_a(on_progress: Any) -> dict[str, Any]:
            on_progress("極秘データ分析中")
            release_a.wait(timeout=5.0)
            return {"role": "assistant", "content": "User A secret answer", "meta": {}}

        job_a = manager.submit_job(
            actor_id="uid_user_a_00000001",
            game_id="chrono_quest",
            session_id="shared_session_name",
            question="User A confidential prompt",
            mode=app.MODE_REACT,
            worker_fn=_worker_a,
        )

        # User B probing with the exact job_id / session_id / game_id gets nothing
        assert manager.get_job(job_a.job_id, actor_id="uid_user_b_00000002") is None
        assert (
            manager.get_active_job_for_session(
                actor_id="uid_user_b_00000002",
                game_id="chrono_quest",
                session_id="shared_session_name",
            )
            is None
        )
        assert manager.list_jobs_for_actor(actor_id="uid_user_b_00000002") == []
        assert (
            manager.list_jobs_for_actor(
                actor_id="uid_user_b_00000002",
                game_id="chrono_quest",
            )
            == []
        )
        assert manager.acknowledge_job(job_a.job_id, actor_id="uid_user_b_00000002") is None
        assert (
            manager.wait_for_job(job_a.job_id, actor_id="uid_user_b_00000002", timeout=0.05) is None
        )

        # User B CAN run concurrently on a different actor_id even with the same session_id
        job_b = manager.submit_job(
            actor_id="uid_user_b_00000002",
            game_id="chrono_quest",
            session_id="shared_session_name",
            question="User B prompt",
            mode=app.MODE_FAST,
            worker_fn=lambda: {"role": "assistant", "content": "User B answer", "meta": {}},
        )
        done_b = manager.wait_for_job(job_b.job_id, actor_id="uid_user_b_00000002", timeout=5.0)
        assert done_b is not None and done_b.status == "completed"

        # Same actor across different game_ids is also isolated when filtering by game_id
        job_a_game2 = manager.submit_job(
            actor_id="uid_user_a_00000001",
            game_id="star_odyssey",
            session_id="shared_session_name",
            question="Game 2 prompt",
            mode=app.MODE_FAST,
            worker_fn=lambda: {"role": "assistant", "content": "Game 2 answer", "meta": {}},
        )
        done_a2 = manager.wait_for_job(
            job_a_game2.job_id, actor_id="uid_user_a_00000001", timeout=5.0
        )
        assert done_a2 is not None

        release_a.set()
        done_a = manager.wait_for_job(job_a.job_id, actor_id="uid_user_a_00000001", timeout=5.0)
        assert done_a is not None and done_a.status == "completed"

        # User B still cannot acknowledge or read completed User A job
        assert manager.get_job(job_a.job_id, actor_id="uid_user_b_00000002") is None
        assert manager.acknowledge_job(job_a.job_id, actor_id="uid_user_b_00000002") is None
        recheck_a = manager.get_job(job_a.job_id, actor_id="uid_user_a_00000001")
        assert recheck_a is not None and recheck_a.acknowledged is False

        # Game filter returns only jobs for that game_id
        cq_jobs = manager.list_jobs_for_actor(
            actor_id="uid_user_a_00000001", game_id="chrono_quest"
        )
        assert [j.job_id for j in cq_jobs] == [job_a.job_id]
        so_jobs = manager.list_jobs_for_actor(
            actor_id="uid_user_a_00000001", game_id="star_odyssey"
        )
        assert [j.job_id for j in so_jobs] == [job_a_game2.job_id]
    finally:
        release_a.set()
        manager.shutdown(wait=True)


# ---------------------------------------------------------------------------
# 3. Bare-Import & Circular-Import Regression Check (Container Simulation)
# ---------------------------------------------------------------------------


def test_bare_imports_background_jobs_no_circular_import_and_no_streamlit_dependency(
    tmp_path: Path,
) -> None:
    """Verify bare container imports succeed in forward & reverse order without Streamlit."""
    ai_demo_dir = str((PROJECT_ROOT / "ai_demo").resolve())
    repo_root = str(PROJECT_ROOT.resolve())
    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    clean_env["GCP_PROJECT_ID"] = "ci-dummy-project"

    path_setup = (
        "import importlib.util, sys\n"
        f"ai_demo_dir = {ai_demo_dir!r}\n"
        f"repo_root = {repo_root!r}\n"
        "sys.path[:] = [\n"
        "    ai_demo_dir,\n"
        "    *[p for p in sys.path if p not in ('', '.', repo_root, ai_demo_dir)],\n"
        "]\n"
        "assert importlib.util.find_spec('ai_demo') is None\n"
    )

    standalone_bg = (
        path_setup
        + "import background_jobs\n"
        + "assert 'streamlit' not in sys.modules\n"
        + "assert background_jobs.is_background_copilot_enabled() is True\n"
        + "mgr = background_jobs.get_copilot_job_manager()\n"
        + "assert mgr is not None\n"
        + "background_jobs.reset_copilot_job_manager(wait=True)\n"
    )
    proc_bg = subprocess.run(
        [sys.executable, "-c", standalone_bg],
        cwd=tmp_path,
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_bg.returncode == 0, f"{proc_bg.stdout}\n{proc_bg.stderr}"

    full_sequence = (
        path_setup
        + "import security_guardrails, background_jobs, react_liveops_agent, app\n"
        + "assert callable(app._run_react_turn_worker)\n"
        + "assert callable(app._run_fast_turn_worker)\n"
        + "assert callable(background_jobs.get_copilot_job_manager)\n"
    )
    proc_seq = subprocess.run(
        [sys.executable, "-c", full_sequence],
        cwd=tmp_path,
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_seq.returncode == 0, f"{proc_seq.stdout}\n{proc_seq.stderr}"

    reverse_sequence = (
        path_setup
        + "import app, background_jobs, react_liveops_agent\n"
        + "assert callable(app.main)\n"
    )
    proc_rev = subprocess.run(
        [sys.executable, "-c", reverse_sequence],
        cwd=tmp_path,
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_rev.returncode == 0, f"{proc_rev.stdout}\n{proc_rev.stderr}"


# ---------------------------------------------------------------------------
# 4. Pure UI-Free Worker Functions (_run_react_turn_worker & _run_fast_turn_worker)
# ---------------------------------------------------------------------------


def test_pure_workers_execute_without_streamlit_calls_and_forward_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Workers never touch st.* and emit progress callbacks for both ReAct and Fast modes."""

    class _ForbiddenSt:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"Worker thread must never call st.{name}")

    monkeypatch.setattr(app, "st", _ForbiddenSt())
    ws = memory_store.WorkspaceStore(local_dir=tmp_path / "ws")
    t_store = observability.TelemetryStore(workspace_store=ws)

    # ReAct worker with progress callback
    react_steps: list[str] = []

    def _fake_react(**kwargs: Any) -> dict[str, Any]:
        cb = kwargs.get("on_progress")
        assert callable(cb)
        cb("推論ステップ 1/5 を実行中…")
        return {
            "trace_id": "workertrace01",
            "answer": "DAU 分析を完了しました。",
            "model_used": f"gemini/{DEFAULT_GEMINI_MODEL}",
            "fallback_triggered": False,
            "tool_trace": [],
            "bytes_billed_total": 1024,
            "elapsed_seconds": 0.2,
            "input_tokens": 100,
            "output_tokens": 40,
            "llm_steps": 1,
        }

    monkeypatch.setattr(app, "run_react_agent", _fake_react)
    react_msg = app._run_react_turn_worker(
        question="DAU を確認して",
        selected_provider="gemini",
        project_id=DUMMY_PROJECT_ID,
        bq_location="asia-northeast1",
        chat_history=[],
        attachments=[],
        store=ws,
        actor_id="default_operator",
        telemetry_store=t_store,
        game_id="chrono_quest",
        bq_client=MagicMock(),
        on_progress=react_steps.append,
    )
    assert react_msg["role"] == "assistant"
    assert react_msg["content"] == "DAU 分析を完了しました。"
    assert react_msg["meta"]["trace_id"] == "workertrace01"
    assert any("推論ステップ" in s for s in react_steps)

    # Tenant RBAC enforcement inside worker
    cq_cfg = tenant_config.load_tenant_config("chrono_quest")
    with pytest.raises(PermissionError):
        app._run_react_turn_worker(
            question="Blocked",
            selected_provider="gemini",
            project_id=DUMMY_PROJECT_ID,
            bq_location="asia-northeast1",
            chat_history=[],
            attachments=[],
            store=ws,
            actor_id="default_operator",
            tenant_config=cq_cfg,
            bq_client=MagicMock(),
            allowed_game_ids={"other_game"},
            enforce_ownership=True,
        )

    # Fast worker with progress callback & zero st.* calls
    fast_steps: list[str] = []
    monkeypatch.setattr(
        app,
        "generate_sql_with_meta",
        lambda **kw: LLMResult(
            text=(
                "SELECT metric_date_jst, dau "
                f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` LIMIT 3"
            ),
            provider="gemini",
            model=DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        ),
    )
    monkeypatch.setattr(
        app,
        "run_safe_query",
        lambda client, sql: ([{"metric_date_jst": "2026-12-10", "dau": 5000}], 1024, 1024),
    )
    monkeypatch.setattr(
        app,
        "summarize_answer_with_meta",
        lambda **kw: LLMResult(
            text="Fast モードで DAU 5,000 を確認しました。",
            provider="gemini",
            model=DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        ),
    )
    fast_msg = app._run_fast_turn_worker(
        question="Fast DAU",
        selected_provider="gemini",
        project_id=DUMMY_PROJECT_ID,
        bq_location="asia-northeast1",
        attachments=[],
        telemetry_store=t_store,
        game_id="chrono_quest",
        schema_yml="models: []",
        bq_client=MagicMock(),
        on_progress=fast_steps.append,
    )
    assert fast_msg["role"] == "assistant"
    assert fast_msg["meta"]["mode"] == app.MODE_FAST
    assert len(fast_steps) >= 4
    assert len(t_store.load_recent("chrono_quest", limit=5)) == 1


# ---------------------------------------------------------------------------
# 5. AppTest End-to-End Background Tab-Switch, Completion, Retry & Isolation
# ---------------------------------------------------------------------------


def _sample_dashboard_bundle() -> dashboard_data.DashboardBundle:
    import pandas as pd

    return dashboard_data.DashboardBundle(
        status="ready",
        status_message="",
        game_id="chrono_quest",
        days=7,
        latest_metric_date="2026-12-10",
        kpi_daily_df=pd.DataFrame(
            [
                {
                    "metric_date_jst": "2026-12-10",
                    "game_id": "chrono_quest",
                    "dau": 10000,
                    "paying_users": 400,
                    "total_revenue_jpy": 1600000,
                    "arppu_jpy": 4000,
                    "total_login_count": 20000,
                    "total_stage_clear_count": 5000,
                    "total_stage_fail_count": 1000,
                    "total_cs_ticket_count": 10,
                }
            ]
        ),
    )


def test_apptest_e2e_background_execution_tab_switch_completion_and_pure_japanese(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Submit in Copilot -> switch to Dashboard while running -> finish -> switch back & verify."""
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "false")
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.delenv("ENABLE_BACKGROUND_COPILOT", raising=False)

    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_e2e")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_e2e")
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())
    monkeypatch.setattr(plain_dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())
    monkeypatch.setattr(
        dashboard_data, "load_dashboard_bundle", lambda **kwargs: _sample_dashboard_bundle()
    )
    monkeypatch.setattr(
        plain_dashboard_data, "load_dashboard_bundle", lambda **kwargs: _sample_dashboard_bundle()
    )

    worker_started = threading.Event()
    worker_release = threading.Event()

    def _blocking_react(**kwargs: Any) -> dict[str, Any]:
        on_progress = kwargs.get("on_progress")
        if callable(on_progress):
            on_progress("ツール実行中 (1): スキーマ定義を取得中 (`get_dbt_schema`)")
        worker_started.set()
        assert worker_release.wait(timeout=10.0)
        return {
            "trace_id": "bgtrace007",
            "answer": "バックグラウンド分析が完了し、STG_12 の改善案をまとめました。",
            "model_used": f"gemini/{DEFAULT_GEMINI_MODEL}",
            "fallback_triggered": False,
            "tool_trace": [
                {
                    "step": 1,
                    "tool": "get_dbt_schema",
                    "status": "ok",
                    "provider": "gemini",
                    "backend": "local",
                    "elapsed_s": 0.12,
                }
            ],
            "bytes_billed_total": 2_097_152,
            "elapsed_seconds": 0.35,
            "input_tokens": 120,
            "output_tokens": 45,
            "llm_steps": 1,
        }

    for mod in (react_liveops_agent, plain_react_liveops_agent):
        monkeypatch.setattr(mod, "run_react_agent", _blocking_react)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        assert not at.exception
        assert not at.error

        # Switch to Copilot and submit a prompt while worker blocks on worker_release
        at.segmented_control(key="active_view").set_value(app.VIEW_COPILOT).run()
        at.chat_input(key="chat_input").set_value("STG_12 の離脱要因を調査して").run()
        assert not at.exception
        assert not at.error
        assert worker_started.wait(timeout=5.0)

        # Rerender Copilot while running -> shows progress card & disables duplicate input
        at.run()
        assert not at.exception
        assert at.chat_input(key="chat_input").disabled is True
        copilot_running_text = "\n".join(
            [c.value for c in at.caption] + [m.value for m in at.markdown]
        )
        assert "バックグラウンドで分析中…（他のタブに移動しても処理は継続します）" in (
            copilot_running_text
        )
        assert not (_SIMPLIFIED_ONLY_CHARS & set(copilot_running_text))

        # Switch to Dashboard while job is STILL running -> shows compact Japanese status banner
        at.segmented_control(key="active_view").set_value(app.VIEW_DASHBOARD).run()
        assert not at.exception
        assert not at.error
        dash_running_text = "\n".join(
            [m.value for m in at.markdown] + [c.value for c in at.caption]
        )
        assert "AI コパイロットがバックグラウンドで分析中…" in dash_running_text
        assert "bg_banner_back_to_copilot_btn" in {b.key for b in at.button}
        assert not (_SIMPLIFIED_ONLY_CHARS & set(dash_running_text))

        # Switch to Ops view while running -> banner also visible there
        at.segmented_control(key="active_view").set_value(app.VIEW_OPS).run()
        assert not at.exception
        assert "bg_banner_back_to_copilot_btn" in {b.key for b in at.button}

        # Now release background worker and wait for completion
        worker_release.set()
        mgr = background_jobs.get_copilot_job_manager()
        jobs_a = mgr.list_jobs_for_actor(actor_id="default_operator", game_id="chrono_quest")
        assert len(jobs_a) == 1
        done_job = mgr.wait_for_job(jobs_a[0].job_id, actor_id="default_operator", timeout=5.0)
        assert done_job is not None and done_job.status == "completed"

        # On Dashboard after completion -> shows static completion banner
        at.segmented_control(key="active_view").set_value(app.VIEW_DASHBOARD).run()
        assert not at.exception
        dash_done_text = "\n".join([m.value for m in at.markdown] + [c.value for c in at.caption])
        assert "バックグラウンド分析が完了しました" in dash_done_text
        assert not (_SIMPLIFIED_ONLY_CHARS & set(dash_done_text))
        view_result_btns = [
            b for b in at.button if b.key and b.key.startswith("bg_view_result_btn_")
        ]
        assert len(view_result_btns) == 1
        assert view_result_btns[0].label == "結果を見る"

        # Switch back to Copilot -> assistant_msg is rendered completely and chat_input re-enabled
        at.segmented_control(key="active_view").set_value(app.VIEW_COPILOT).run()
        assert not at.exception
        assert not at.error
        assert at.chat_input(key="chat_input").disabled is False
        msgs = at.session_state["current_session"]["messages"]
        assert [m["role"] for m in msgs] == ["user", "assistant"]
        assert msgs[0]["content"] == "STG_12 の離脱要因を調査して"
        assert "STG_12 の改善案をまとめました" in msgs[1]["content"]
        assert len(at.chat_message) == 2
        assert any(
            "STG_12 の改善案をまとめました" in md.value for md in at.chat_message[1].markdown
        )
        assert any("bgtrace007" in c.value for c in at.caption)
        assert len(at.main.dataframe) >= 1

        # Job is now acknowledged -> Dashboard shows zero polling/completion banner
        at.segmented_control(key="active_view").set_value(app.VIEW_DASHBOARD).run()
        assert not at.exception
        assert not any(
            b.key
            and (
                b.key.startswith("bg_view_result_btn_") or b.key == "bg_banner_back_to_copilot_btn"
            )
            for b in at.button
        )
    finally:
        worker_release.set()
        st.cache_data.clear()
        st.cache_resource.clear()


def test_apptest_background_failure_retry_and_cross_actor_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify background job failure keeps retry button, retries cleanly, and isolates actors."""
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "false")
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.delenv("ENABLE_BACKGROUND_COPILOT", raising=False)

    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_fail")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_fail")
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())
    monkeypatch.setattr(plain_dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())

    fail_started = threading.Event()
    fail_release = threading.Event()

    def _blocking_failing_react(**kwargs: Any) -> dict[str, Any]:
        del kwargs
        fail_started.set()
        assert fail_release.wait(timeout=10.0)
        raise RuntimeError("transient error for ops@example.com")

    for mod in (react_liveops_agent, plain_react_liveops_agent):
        monkeypatch.setattr(mod, "run_react_agent", _blocking_failing_react)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        at.segmented_control(key="active_view").set_value(app.VIEW_COPILOT).run()
        at.chat_input(key="chat_input").set_value("昨日の離脱理由を確認して").run()
        assert fail_started.wait(timeout=5.0)

        # User switches to Dashboard before the job fails
        at.segmented_control(key="active_view").set_value(app.VIEW_DASHBOARD).run()
        fail_release.set()

        mgr = background_jobs.get_copilot_job_manager()
        jobs_op = mgr.list_jobs_for_actor(actor_id="default_operator", game_id="chrono_quest")
        assert len(jobs_op) == 1
        failed_job = mgr.wait_for_job(jobs_op[0].job_id, actor_id="default_operator", timeout=5.0)
        assert failed_job is not None and failed_job.status == "failed"

        # Dashboard shows masked failure notice for default_operator, invisible to liveops_lead
        at.run()
        assert any(b.key and b.key.startswith("bg_view_failed_btn_") for b in at.button)

        at.sidebar.selectbox(key="actor_id_select").select("liveops_lead").run()
        assert not any(
            b.key and b.key.startswith(("bg_view_failed_btn_", "bg_view_result_btn_"))
            for b in at.button
        )

        # Switch back to default_operator and open the session -> sees masked error & retry button
        at.sidebar.selectbox(key="actor_id_select").select("default_operator").run()
        sessions = memory_store.WorkspaceStore(local_dir=tmp_path / "ws_fail").list_sessions(
            "default_operator"
        )
        assert len(sessions) == 1
        at.sidebar.button(key=f"open_sess_{sessions[0]['session_id']}").click().run()
        assert not at.exception
        assert any("[MASKED_EMAIL]" in err.value for err in at.error)
        assert all("ops@example.com" not in err.value for err in at.error)
        assert "copilot_retry_btn" in {b.key for b in at.button}

        # Mock success with blocking gate -> retry runs in background without duplicating user msg
        retry_started = threading.Event()
        retry_release = threading.Event()
        ok_res = {
            "trace_id": "retrytrace01",
            "answer": "再実行により正常に回答を取得しました。",
            "model_used": f"gemini/{DEFAULT_GEMINI_MODEL}",
            "fallback_triggered": False,
            "tool_trace": [],
            "bytes_billed_total": 0,
            "elapsed_seconds": 0.1,
        }

        def _blocking_retry_react(**kwargs: Any) -> dict[str, Any]:
            del kwargs
            retry_started.set()
            assert retry_release.wait(timeout=10.0)
            return ok_res

        for mod in (react_liveops_agent, plain_react_liveops_agent):
            monkeypatch.setattr(mod, "run_react_agent", _blocking_retry_react)

        at.button(key="copilot_retry_btn").click().run()
        assert retry_started.wait(timeout=5.0)
        retry_jobs = mgr.list_jobs_for_actor(
            actor_id="default_operator",
            game_id="chrono_quest",
            include_acknowledged=False,
        )
        assert len(retry_jobs) == 1
        retry_release.set()
        done_retry = mgr.wait_for_job(
            retry_jobs[0].job_id,
            actor_id="default_operator",
            timeout=5.0,
        )
        assert done_retry is not None and done_retry.status == "completed"

        at.run()
        assert not at.exception
        assert not at.error
        final_msgs = at.session_state["current_session"]["messages"]
        assert [m["role"] for m in final_msgs] == ["user", "assistant"]
        assert "再実行により正常に回答を取得しました。" in final_msgs[1]["content"]
    finally:
        fail_release.set()
        if "retry_release" in locals():
            retry_release.set()
        st.cache_data.clear()
        st.cache_resource.clear()


def test_apptest_fast_mode_background_and_sync_fallback_and_pure_japanese_ast(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify background Fast Mode, sync fallback when disabled, and pure Japanese."""
    # 1. AST hygiene & pure Japanese across modified modules
    for path in (
        PROJECT_ROOT / "ai_demo" / "background_jobs.py",
        PROJECT_ROOT / "ai_demo" / "app.py",
        PROJECT_ROOT / "ai_demo" / "react_liveops_agent.py",
    ):
        src = path.read_text(encoding="utf-8")
        if path.name in ("background_jobs.py", "app.py"):
            assert not (_SIMPLIFIED_ONLY_CHARS & set(src)), f"Simplified chars in {path}"
        if path.name == "background_jobs.py":
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    assert all(alias.name != "streamlit" for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    assert node.module != "streamlit"
        if path.name == "app.py":
            assert "use_container_width" not in src
            assert "unsafe_allow_html" not in src

    # 2. Fast Mode in background mode via AppTest
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "false")
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_fast")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_fast")
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())
    monkeypatch.setattr(plain_dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())

    for mod in (text_to_sql_demo, plain_text_to_sql_demo):
        monkeypatch.setattr(
            mod,
            "generate_sql_with_meta",
            lambda **kw: LLMResult(
                text=(
                    "SELECT metric_date_jst, dau "
                    f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` LIMIT 3"
                ),
                provider="gemini",
                model=DEFAULT_GEMINI_MODEL,
                used_fallback=False,
            ),
        )
        monkeypatch.setattr(
            mod,
            "run_safe_query",
            lambda client, sql: ([{"metric_date_jst": "2026-12-10", "dau": 7777}], 1024, 1024),
        )
        monkeypatch.setattr(
            mod,
            "summarize_answer_with_meta",
            lambda **kw: LLMResult(
                text="高速 SQL モードの集計結果：DAU は 7,777 です。",
                provider="gemini",
                model=DEFAULT_GEMINI_MODEL,
                used_fallback=False,
            ),
        )

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        at.sidebar.segmented_control(key="execution_mode_control").set_value(app.MODE_FAST).run()
        at.segmented_control(key="active_view").set_value(app.VIEW_COPILOT).run()
        at.chat_input(key="chat_input").set_value("最新 DAU を高速 SQL で確認して").run()

        mgr = background_jobs.get_copilot_job_manager()
        jobs = mgr.list_jobs_for_actor(actor_id="default_operator", game_id="chrono_quest")
        assert len(jobs) == 1
        done = mgr.wait_for_job(jobs[0].job_id, actor_id="default_operator", timeout=5.0)
        assert done is not None and done.status == "completed"

        at.run()
        assert not at.exception
        msgs = at.session_state["current_session"]["messages"]
        assert [m["role"] for m in msgs] == ["user", "assistant"]
        assert "7,777" in msgs[1]["content"]

        # 3. Sync fallback when ENABLE_BACKGROUND_COPILOT=false creates NO background jobs
        background_jobs.reset_copilot_job_manager(wait=True)
        monkeypatch.setenv("ENABLE_BACKGROUND_COPILOT", "false")
        at_sync = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        at_sync.sidebar.segmented_control(key="execution_mode_control").set_value(
            app.MODE_FAST
        ).run()
        at_sync.segmented_control(key="active_view").set_value(app.VIEW_COPILOT).run()
        at_sync.chat_input(key="chat_input").set_value("同期モード DAU 確認").run()
        assert not at_sync.exception
        assert (
            background_jobs.get_copilot_job_manager().list_jobs_for_actor(
                actor_id="default_operator"
            )
            == []
        )
        assert [m["role"] for m in at_sync.session_state["current_session"]["messages"]] == [
            "user",
            "assistant",
        ]
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()
