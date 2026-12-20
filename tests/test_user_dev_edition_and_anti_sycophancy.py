"""Tests for APP_EDITION user/developer dual views and anti-sycophancy prompt hardening."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import memory_store as plain_memory_store  # noqa: E402
import react_liveops_agent as plain_react_liveops_agent  # noqa: E402

import ai_demo.app as app  # noqa: E402
import ai_demo.auth as auth  # noqa: E402
import ai_demo.dashboard_data as dashboard_data  # noqa: E402
import ai_demo.memory_store as memory_store  # noqa: E402
import ai_demo.react_liveops_agent as react_liveops_agent  # noqa: E402
import ai_demo.text_to_sql_demo as text_to_sql_demo  # noqa: E402

_SIMPLIFIED_ONLY_CHARS = set(
    "据连游戏删编创读选输详态权领变对错题该实业计统汇价费资键"
    "码级类组构设启继换转复审签绝许仅从发线图库传载请话语说认证测验"
    "这们为对设历记显获请暂删仅关卡币汇营长氪劝个业东丝严两丧丰临举义乌乐习书买乱争于亏云亚产亲"
)


def _make_principal(*, is_admin: bool, label: str = "User") -> auth.Principal:
    email = "admin@example.com" if is_admin else "user@example.com"
    return auth.Principal(
        principal_id=auth.derive_principal_id(email),
        masked_email=auth.mask_email_for_display(email),
        display_name=label,
        is_admin=is_admin,
        auth_source="oidc",
    )


def _seed_copilot_session_with_trace(
    ws_dir: Path,
    actor_id: str,
) -> None:
    store = memory_store.WorkspaceStore(local_dir=ws_dir)
    session = app._create_empty_session(actor_id)
    session["messages"] = [
        app._build_user_message(
            "直近のDAUを確認して",
            attachments=[
                {
                    "filename": "memo.txt",
                    "kind": "text",
                    "summary": "補足メモ (12 chars)",
                    "pii_masked_count": 0,
                    "warnings": [],
                }
            ],
        ),
        app._build_assistant_message(
            "結論：直近のDAUは42,500人です。",
            meta={
                "mode": app.MODE_REACT,
                "trace_id": "traceabc1234",
                "model_used": "gemini/gemini-3.8-flash",
                "fallback_triggered": False,
                "bytes_billed_total": 1_048_576,
                "elapsed_seconds": 0.9,
                "llm_steps": 2,
                "input_tokens": 1200,
                "output_tokens": 300,
                "sql": "SELECT metric_date_jst, dau FROM analytics_marts.fct_daily_kpi_summary",
                "rows": [{"metric_date_jst": "2026-12-06", "dau": 42500}],
                "tool_trace": [
                    {
                        "step": 1,
                        "tool": "execute_readonly_bigquery",
                        "status": "ok",
                        "provider": "gemini",
                        "backend": "local",
                        "elapsed_s": 0.4,
                    }
                ],
            },
        ),
    ]
    store.save_session(actor_id, session)


# ---------------------------------------------------------------------------
# 1. APP_EDITION Resolution Matrix
# ---------------------------------------------------------------------------


def test_get_app_edition_setting_valid_and_invalid_fallback(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify APP_EDITION parsing accepts auto/user/developer and warns on invalid values."""
    monkeypatch.delenv("APP_EDITION", raising=False)
    assert auth.get_app_edition_setting() == "auto"

    for raw, expected in (
        ("", "auto"),
        ("auto", "auto"),
        ("  AUTO  ", "auto"),
        ("user", "user"),
        ("USER", "user"),
        ("developer", "developer"),
        ("Developer", "developer"),
    ):
        monkeypatch.setenv("APP_EDITION", raw)
        assert auth.get_app_edition_setting() == expected

    monkeypatch.setenv("APP_EDITION", "beta_invalid")
    assert auth.get_app_edition_setting() == "auto"
    captured = capsys.readouterr()
    assert "Invalid APP_EDITION" in captured.err
    assert "beta_invalid" in captured.err


@pytest.mark.parametrize(
    ("app_edition", "oidc_enabled", "principal_kind", "preview", "expected_edition", "can_toggle"),
    [
        # APP_EDITION=user always forces user edition and disables preview toggle
        ("user", False, "none", False, "user", False),
        ("user", False, "none", True, "user", False),
        ("user", True, "none", False, "user", False),
        ("user", True, "user", False, "user", False),
        ("user", True, "admin", False, "user", False),
        ("user", True, "admin", True, "user", False),
        # APP_EDITION=developer stays developer unless OIDC admin turns preview ON
        ("developer", False, "none", False, "developer", False),
        ("developer", False, "none", True, "developer", False),
        ("developer", True, "none", True, "developer", False),
        ("developer", True, "user", False, "developer", False),
        ("developer", True, "user", True, "developer", False),
        ("developer", True, "admin", False, "developer", True),
        ("developer", True, "admin", True, "user", True),
        # APP_EDITION=auto preserves developer when OIDC is off, splits roles when OIDC is on
        ("auto", False, "none", False, "developer", False),
        ("auto", False, "none", True, "developer", False),
        ("auto", False, "admin", True, "developer", False),
        ("auto", True, "none", False, "user", False),
        ("auto", True, "none", True, "user", False),
        ("auto", True, "user", False, "user", False),
        ("auto", True, "user", True, "user", False),
        ("auto", True, "admin", False, "developer", True),
        ("auto", True, "admin", True, "user", True),
        # Invalid APP_EDITION falls back to auto semantics
        ("unknown", True, "user", False, "user", False),
        ("unknown", True, "admin", False, "developer", True),
    ],
)
def test_app_edition_resolution_matrix(
    monkeypatch: pytest.MonkeyPatch,
    app_edition: str,
    oidc_enabled: bool,
    principal_kind: str,
    preview: bool,
    expected_edition: str,
    can_toggle: bool,
) -> None:
    """Exhaustively test APP_EDITION x OIDC x role x preview matrix."""
    monkeypatch.setenv("APP_EDITION", app_edition)
    principal = (
        None if principal_kind == "none" else _make_principal(is_admin=(principal_kind == "admin"))
    )
    assert auth.can_toggle_user_edition_preview(principal, oidc_enabled=oidc_enabled) is can_toggle
    assert (
        auth.resolve_app_edition(
            principal,
            oidc_enabled=oidc_enabled,
            preview_user_edition=preview,
        )
        == expected_edition
    )


# ---------------------------------------------------------------------------
# 2. Streamlit AppTest E2E: Minimal User Edition vs. Developer Edition & Toggle
# ---------------------------------------------------------------------------


def test_apptest_non_admin_oidc_user_gets_minimal_user_edition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-admin OIDC user defaults to minimal user edition hiding Ops/debug/logs/Trace ID."""
    ws_dir = tmp_path / "ws_user"
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    monkeypatch.setenv("APP_EDITION", "auto")
    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "all_readonly")
    monkeypatch.setenv("ENABLE_BACKGROUND_COPILOT", "false")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", ws_dir)
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", ws_dir)
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())

    user_pid = auth.derive_principal_id("member@example.com")
    _seed_copilot_session_with_trace(ws_dir, user_pid)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at.user = {
            "is_logged_in": True,
            "email": "member@example.com",
            "name": "Ops Member",
        }
        # Stale active_view pointing at hidden VIEW_OPS must fall back to VIEW_DASHBOARD
        at.session_state["active_view"] = app.VIEW_OPS
        at.run()
        assert not at.exception
        assert not at.error

        view_ctrl = at.segmented_control(key="active_view")
        assert view_ctrl.value == app.VIEW_DASHBOARD
        assert all(app.VIEW_OPS not in str(opt) for opt in view_ctrl.options)
        assert len(view_ctrl.options) == 2

        # Header hides Backend debug badge
        header_md = "\n".join(m.value for m in at.main.markdown)
        assert "Backend:" not in header_md
        assert "MCP→Local" not in header_md

        # Sidebar hides mode, LLM provider, model, Tool Backend, GCP Project, preview toggle
        sidebar_seg_keys = {s.key for s in at.sidebar.segmented_control}
        assert "execution_mode_control" not in sidebar_seg_keys
        assert "llm_provider_control" not in sidebar_seg_keys
        assert "preview_user_edition" not in {t.key for t in at.sidebar.toggle}
        sidebar_caps = "\n".join(c.value for c in at.sidebar.caption)
        assert "Tool Backend" not in sidebar_caps
        assert "GCP Project" not in sidebar_caps
        assert "BYOC Project" not in sidebar_caps
        assert "モデル:" not in sidebar_caps

        # Core business controls remain accessible
        sidebar_btn_keys = {b.key for b in at.sidebar.button}
        assert "sidebar_new_game_btn" in sidebar_btn_keys
        assert "oidc_logout_btn" in sidebar_btn_keys
        assert "new_session_btn" in sidebar_btn_keys
        assert len(at.sidebar.get("menu_button")) == 1
        open_sess_keys = [k for k in sidebar_btn_keys if k and k.startswith("open_sess_")]
        assert len(open_sess_keys) == 1

        # Open saved session in Copilot -> clean answer + attachment kept, trace/footer hidden
        at.sidebar.button(key=open_sess_keys[0]).click().run()
        assert not at.exception
        assert not at.error
        assert at.segmented_control(key="active_view").value == app.VIEW_COPILOT
        assert len(at.main.expander) == 0

        copilot_md = "\n".join(m.value for m in at.main.markdown)
        copilot_caps = "\n".join(c.value for c in at.main.caption)
        assert "結論：直近のDAUは42,500人です。" in copilot_md
        assert "memo.txt" in copilot_md
        assert "エージェント思考・ツール実行ログ" not in copilot_md
        assert "Trace ID" not in copilot_caps
        assert "Tokens:" not in copilot_caps
        assert "LLM Steps:" not in copilot_caps
        assert "traceabc1234" not in copilot_caps

        # Verify pure Japanese rendered copy in user edition
        all_visible = copilot_md + "\n" + copilot_caps + "\n" + sidebar_caps
        assert not (_SIMPLIFIED_ONLY_CHARS & set(all_visible))

        # Trigger error turn -> error alert & retry button stay visible, no trace expander
        for mod in (react_liveops_agent, plain_react_liveops_agent):
            monkeypatch.setattr(
                mod,
                "run_react_agent",
                MagicMock(side_effect=RuntimeError("simulated failure")),
            )
        at.chat_input(key="chat_input").set_value("次の施策を教えて").run()
        assert not at.exception
        assert any("simulated failure" in e.value for e in at.error)
        assert len(at.main.expander) == 0
        at.run()
        assert "copilot_retry_btn" in {b.key for b in at.button}
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_apptest_fast_turn_error_hides_sql_expander_in_user_edition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fast Mode blocked SQL keeps st.error while hiding the SQL expander in user edition."""
    expanders_opened: list[str] = []
    errors_shown: list[str] = []

    class _Ctx:
        def __enter__(self) -> _Ctx:
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

    class _StubSt:
        def spinner(self, *args: Any, **kwargs: Any) -> _Ctx:
            return _Ctx()

        def expander(self, label: str, *args: Any, **kwargs: Any) -> _Ctx:
            expanders_opened.append(label)
            return _Ctx()

        def error(self, msg: str, *args: Any, **kwargs: Any) -> None:
            errors_shown.append(msg)

        def markdown(self, *args: Any, **kwargs: Any) -> None:
            pass

        def code(self, *args: Any, **kwargs: Any) -> None:
            pass

    monkeypatch.setattr(app, "st", _StubSt())
    monkeypatch.setattr(
        app,
        "_run_fast_turn_worker",
        MagicMock(
            side_effect=app._FastTurnError(
                "読み取り専用ガードレールによりブロックされました",
                blocked_sql="DROP TABLE analytics_marts.fct_daily_kpi_summary",
            )
        ),
    )
    monkeypatch.setattr(app, "get_dbt_metadata", lambda: "models: []")

    assert (
        app._execute_fast_turn(
            question="DROPして",
            selected_provider="gemini",
            project_id="ci-dummy-project",
            bq_location="asia-northeast1",
            attachments=[],
            show_execution_details=False,
        )
        is None
    )
    assert len(errors_shown) == 1
    assert expanders_opened == []

    assert (
        app._execute_fast_turn(
            question="DROPして",
            selected_provider="gemini",
            project_id="ci-dummy-project",
            bq_location="asia-northeast1",
            attachments=[],
            show_execution_details=True,
        )
        is None
    )
    assert len(errors_shown) == 2
    assert expanders_opened == ["エージェント思考・ツール実行ログ"]


def test_apptest_admin_developer_edition_toggle_preview_roundtrip_and_logout_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Admin defaults to developer edition, toggles user preview on/off, and logout clears it."""
    ws_dir = tmp_path / "ws_admin"
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    monkeypatch.setenv("APP_EDITION", "auto")
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "admin_only")
    monkeypatch.setenv("ENABLE_BACKGROUND_COPILOT", "false")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", ws_dir)
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", ws_dir)
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())

    admin_pid = auth.derive_principal_id("admin@example.com")
    _seed_copilot_session_with_trace(ws_dir, admin_pid)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at.user = {
            "is_logged_in": True,
            "email": "admin@example.com",
            "name": "Ops Admin",
        }
        at.run()
        assert not at.exception
        assert not at.error

        # Developer edition default
        assert len(at.segmented_control(key="active_view").options) == 3
        assert any(
            app.VIEW_OPS in str(opt) for opt in at.segmented_control(key="active_view").options
        )
        assert "execution_mode_control" in {s.key for s in at.sidebar.segmented_control}
        assert "llm_provider_control" in {s.key for s in at.sidebar.segmented_control}
        assert "Tool Backend" in "\n".join(c.value for c in at.sidebar.caption)
        assert at.sidebar.toggle(key="preview_user_edition").value is False
        assert at.sidebar.toggle(key="preview_user_edition").label == "ユーザー版プレビュー"

        # Navigate to VIEW_OPS, then toggle preview ON -> falls back cleanly to VIEW_DASHBOARD
        at.segmented_control(key="active_view").set_value(app.VIEW_OPS).run()
        assert at.segmented_control(key="active_view").value == app.VIEW_OPS

        at.sidebar.toggle(key="preview_user_edition").set_value(True).run()
        assert not at.exception
        assert not at.error
        assert at.segmented_control(key="active_view").value == app.VIEW_DASHBOARD
        assert all(
            app.VIEW_OPS not in str(opt) for opt in at.segmented_control(key="active_view").options
        )
        assert "execution_mode_control" not in {s.key for s in at.sidebar.segmented_control}
        # Toggle remains visible so admin can switch back!
        assert at.sidebar.toggle(key="preview_user_edition").value is True

        # Open saved session while previewing user edition -> trace/footer hidden
        open_sess_key = next(
            b.key for b in at.sidebar.button if b.key and b.key.startswith("open_sess_")
        )
        at.sidebar.button(key=open_sess_key).click().run()
        assert not at.exception
        assert len(at.main.expander) == 0
        assert "Trace ID" not in "\n".join(c.value for c in at.main.caption)

        # Toggle preview OFF -> developer edition restored with trace/footer & VIEW_OPS back
        at.sidebar.toggle(key="preview_user_edition").set_value(False).run()
        assert not at.exception
        assert any(
            app.VIEW_OPS in str(opt) for opt in at.segmented_control(key="active_view").options
        )
        assert "execution_mode_control" in {s.key for s in at.sidebar.segmented_control}
        assert len(at.main.expander) >= 1
        assert "Trace ID: `traceabc1234`" in "\n".join(c.value for c in at.main.caption)

        # Logout clears preview_user_edition state (AppTest continues to st.toggle -> False)
        at.sidebar.toggle(key="preview_user_edition").set_value(True).run()
        assert at.session_state["preview_user_edition"] is True
        at.sidebar.button(key="oidc_logout_btn").click().run()
        assert not at.exception
        assert not at.session_state.get("preview_user_edition", False)
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_apptest_forced_user_edition_locks_admin_and_offline_dev_stays_developer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """APP_EDITION=user locks even admin; offline APP_EDITION=auto stays developer."""
    ws_dir = tmp_path / "ws_modes"
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", ws_dir)
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", ws_dir)
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        # 1. Forced APP_EDITION=user locks admin & hides toggle
        monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
        monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
        monkeypatch.setenv("APP_EDITION", "user")
        at_forced = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at_forced.user = {
            "is_logged_in": True,
            "email": "admin@example.com",
            "name": "Ops Admin",
        }
        at_forced.run()
        assert not at_forced.exception
        assert all(
            app.VIEW_OPS not in str(opt)
            for opt in at_forced.segmented_control(key="active_view").options
        )
        assert "preview_user_edition" not in {t.key for t in at_forced.sidebar.toggle}
        assert "execution_mode_control" not in {s.key for s in at_forced.sidebar.segmented_control}

        # 2. Offline dev (OIDC off + APP_EDITION=auto) keeps full developer view without toggle
        monkeypatch.setenv("ENABLE_OIDC_LOGIN", "false")
        monkeypatch.setenv("APP_EDITION", "auto")
        at_dev = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        assert not at_dev.exception
        assert any(
            app.VIEW_OPS in str(opt) for opt in at_dev.segmented_control(key="active_view").options
        )
        assert "execution_mode_control" in {s.key for s in at_dev.sidebar.segmented_control}
        assert "preview_user_edition" not in {t.key for t in at_dev.sidebar.toggle}
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


# ---------------------------------------------------------------------------
# 3. Anti-Sycophancy Prompts & Temperature <= 0.2 Locking
# ---------------------------------------------------------------------------


def test_anti_sycophancy_prompts_in_react_and_fast_modes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ReAct, Fast summary, and KB-only prompts enforce anti-sycophancy rules."""
    required_clauses = (
        "Anti-Sycophancy",
        "データ不足のため断定できません",
        "根拠データ",
        "反証・注意点・データ制約",
    )

    for kb_only in (False, True):
        sys_prompt = react_liveops_agent._build_system_prompt(
            "" if kb_only else "ci-dummy-project",
            kb_only=kb_only,
        )
        for clause in required_clauses:
            assert clause in sys_prompt, f"Missing {clause!r} in ReAct prompt (kb_only={kb_only})"

    captured_calls: list[dict[str, Any]] = []

    def _fake_call_llm_with_meta(
        prompt: str,
        temperature: float = 0.0,
        provider: str | None = None,
        timeout_seconds: float | None = None,
        tenant_config: Any = None,
    ) -> text_to_sql_demo.LLMResult:
        del timeout_seconds, tenant_config
        captured_calls.append({"prompt": prompt, "temperature": temperature, "provider": provider})
        return text_to_sql_demo.LLMResult(
            text="ok",
            provider=provider or "gemini",
            model="mock-model",
        )

    monkeypatch.setattr(text_to_sql_demo, "call_llm_with_meta", _fake_call_llm_with_meta)
    monkeypatch.setattr(
        text_to_sql_demo,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "mock ranking",
    )

    text_to_sql_demo.summarize_answer_with_meta(
        question="DAU暴跌はSTG_08のせいですよね？",
        sql="SELECT dau FROM analytics_marts.fct_daily_kpi_summary LIMIT 1",
        rows=[{"dau": 42500}],
        provider="gemini",
    )
    text_to_sql_demo.answer_kb_only_with_meta(
        question="施策だけで売上が倍増したはずですよね？",
        provider="gemini",
        dynamic_kb_docs=[("note.md", "売上データなし")],
    )

    assert len(captured_calls) == 2
    for idx, call in enumerate(captured_calls):
        assert call["temperature"] <= 0.2
        for clause in required_clauses:
            assert clause in call["prompt"], f"Missing {clause!r} in text_to_sql prompt #{idx}"


def test_analytical_temperature_locked_at_or_below_0_2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify MAX_ANALYTICAL_TEMPERATURE <= 0.2 and clamping across Gemini/DeepSeek paths."""
    assert text_to_sql_demo.MAX_ANALYTICAL_TEMPERATURE <= 0.2
    assert react_liveops_agent.MAX_ANALYTICAL_TEMPERATURE <= 0.2

    observed_temps: list[float] = []
    monkeypatch.setattr(
        text_to_sql_demo,
        "_call_gemini",
        lambda prompt, temperature, timeout_seconds=None: (
            observed_temps.append(temperature) or "ok"
        ),
    )
    text_to_sql_demo.call_llm_with_meta("p", temperature=0.95, provider="gemini")
    text_to_sql_demo.call_llm_with_meta("p", temperature=-0.5, provider="gemini")
    assert observed_temps == [pytest.approx(0.2), pytest.approx(0.0)]

    # Verify ReAct _step_gemini and _step_deepseek pass temperature <= 0.2
    gemini_temps: list[float] = []
    fake_gemini_client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=lambda **kwargs: (
                gemini_temps.append(float(kwargs["config"].temperature))
                or SimpleNamespace(
                    function_calls=[],
                    candidates=[],
                    usage_metadata=None,
                    text="done",
                )
            )
        )
    )
    monkeypatch.setattr(
        react_liveops_agent,
        "_get_cached_gemini_client",
        lambda: fake_gemini_client,
    )
    for allow_tools in (True, False):
        react_liveops_agent._step_gemini(
            system_prompt="sys",
            gemini_contents=[],
            timeout_seconds=10.0,
            allow_tools=allow_tools,
            step_idx=1,
        )
    assert gemini_temps == [pytest.approx(0.0), pytest.approx(0.2)]

    ds_temps: list[float] = []
    fake_openai_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **kwargs: (
                    ds_temps.append(float(kwargs["temperature"]))
                    or SimpleNamespace(
                        choices=[
                            SimpleNamespace(message=SimpleNamespace(content="done", tool_calls=[]))
                        ],
                        usage=None,
                    )
                )
            )
        )
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-ds-key")
    monkeypatch.setattr(
        react_liveops_agent,
        "_get_cached_openai_client",
        lambda api_key, base_url: fake_openai_client,
    )
    for allow_tools in (True, False):
        react_liveops_agent._step_deepseek(
            system_prompt="sys",
            question="q",
            canonical_turns=[],
            timeout_seconds=10.0,
            allow_tools=allow_tools,
        )
    assert ds_temps == [pytest.approx(0.0), pytest.approx(0.2)]


# ---------------------------------------------------------------------------
# 4. Bare Import Compatibility & UI Governance Hygiene
# ---------------------------------------------------------------------------


def test_bare_imports_and_streamlit_168_hygiene(tmp_path: Path) -> None:
    """Verify bare imports work without repo root on sys.path and zero deprecated APIs."""
    for rel_path in (
        "ai_demo/auth.py",
        "ai_demo/app.py",
        "ai_demo/react_liveops_agent.py",
        "ai_demo/text_to_sql_demo.py",
    ):
        src = (PROJECT_ROOT / rel_path).read_text(encoding="utf-8")
        assert "use_container_width" not in src, f"use_container_width found in {rel_path}"
        assert "unsafe_allow_html" not in src, f"unsafe_allow_html found in {rel_path}"
        if rel_path in {"ai_demo/auth.py", "ai_demo/app.py"}:
            bad_chars = _SIMPLIFIED_ONLY_CHARS & set(src)
            assert not bad_chars, f"Simplified Chinese chars {sorted(bad_chars)} in {rel_path}"

    ai_demo_dir = str((PROJECT_ROOT / "ai_demo").resolve())
    repo_root = str(PROJECT_ROOT.resolve())
    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    clean_env["GCP_PROJECT_ID"] = "ci-dummy-project"
    clean_env["APP_EDITION"] = "auto"

    script = (
        "import importlib.util, sys\n"
        f"ai_demo_dir = {ai_demo_dir!r}\n"
        f"repo_root = {repo_root!r}\n"
        "sys.path[:] = [\n"
        "    ai_demo_dir,\n"
        "    *[p for p in sys.path if p not in ('', '.', repo_root, ai_demo_dir)],\n"
        "]\n"
        "assert importlib.util.find_spec('ai_demo') is None\n"
        "import tenant_config\n"
        "assert 'streamlit' not in sys.modules\n"
        "assert 'auth' not in sys.modules\n"
        "import auth\n"
        "import text_to_sql_demo\n"
        "import react_liveops_agent\n"
        "import app\n"
        "assert auth.get_app_edition_setting() == 'auto'\n"
        "assert auth.resolve_app_edition(None, oidc_enabled=False) == 'developer'\n"
        "assert text_to_sql_demo.MAX_ANALYTICAL_TEMPERATURE <= 0.2\n"
        "assert react_liveops_agent.MAX_ANALYTICAL_TEMPERATURE <= 0.2\n"
        "assert callable(app._resolve_session_app_edition)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, f"Bare import failed:\n{proc.stdout}\n{proc.stderr}"
