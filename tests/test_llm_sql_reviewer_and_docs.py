"""Offline unit and governance validation tests for LLM SQL reviewer, Compose, and docs."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml
from google.genai import errors as genai_errors

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REVIEWER_SCRIPT_PATH = PROJECT_ROOT / ".github" / "scripts" / "llm_sql_reviewer.py"
COMPOSE_PATH = PROJECT_ROOT / "docker-compose.yml"
ENV_EXAMPLE_PATH = PROJECT_ROOT / ".env.example"
GITIGNORE_PATH = PROJECT_ROOT / ".gitignore"
GITATTRIBUTES_PATH = PROJECT_ROOT / ".gitattributes"
AGENTS_MD_PATH = PROJECT_ROOT / "AGENTS.md"
README_MD_PATH = PROJECT_ROOT / "README.md"

CREDENTIAL_SIGNATURES = (
    "AIza",
    "sk-",
    "-----BEGIN",
    "ghp_",
    "github_pat_",
    ".iam.gserviceaccount.com",
)


def _load_reviewer_module() -> ModuleType:
    """Dynamically load .github/scripts/llm_sql_reviewer.py for offline testing."""
    assert REVIEWER_SCRIPT_PATH.is_file(), f"Missing reviewer script: {REVIEWER_SCRIPT_PATH}"
    spec = importlib.util.spec_from_file_location("llm_sql_reviewer", REVIEWER_SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# 1. .github/scripts/llm_sql_reviewer.py offline tests
# ---------------------------------------------------------------------------


def test_resolve_provider_defaults_and_normalizes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default provider is gemini and resolution is case-insensitive."""
    reviewer = _load_reviewer_module()
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert reviewer.resolve_provider() == "gemini"

    monkeypatch.setenv("LLM_PROVIDER", "  ")
    assert reviewer.resolve_provider() == "gemini"

    monkeypatch.setenv("LLM_PROVIDER", "GeMiNi")
    assert reviewer.resolve_provider() == "gemini"

    monkeypatch.setenv("LLM_PROVIDER", " DEEPSEEK ")
    assert reviewer.resolve_provider() == "deepseek"


def test_main_skips_when_diff_missing_or_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Missing or whitespace-only pr_diff.txt skips review with exit 0 and writes no comment."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    # Case 1: pr_diff.txt does not exist
    reviewer.main()
    out = capsys.readouterr().out
    assert "No SQL or YAML changes detected. Skipping LLM SQL Governance Review." in out
    assert not (tmp_path / "review_comment.md").exists()

    # Case 2: pr_diff.txt is whitespace-only
    (tmp_path / "pr_diff.txt").write_text("   \n\t\n", encoding="utf-8")
    reviewer.main()
    out = capsys.readouterr().out
    assert "No SQL or YAML changes detected. Skipping LLM SQL Governance Review." in out
    assert not (tmp_path / "review_comment.md").exists()


def test_main_defaults_to_gemini_and_writes_review_comment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default LLM_PROVIDER uses Gemini client, respects model setting, and writes comment."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")

    (tmp_path / "AGENTS.md").write_text("# Governance Rules\nUse snake_case.", encoding="utf-8")
    (tmp_path / "pr_diff.txt").write_text(
        "+select user_id from raw_game_ops.raw_users", encoding="utf-8"
    )

    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(
        text="1. **总体结论**：`PASS`\n2. **合规性检查**：合规。"
    )
    mock_client_cls = MagicMock(return_value=mock_client)
    monkeypatch.setattr(reviewer.genai, "Client", mock_client_cls)

    reviewer.main()

    mock_client_cls.assert_called_once_with(api_key="dummy-gemini-key")
    mock_client.models.generate_content.assert_called_once()
    call_kwargs = mock_client.models.generate_content.call_args.kwargs
    assert call_kwargs["model"] == reviewer.DEFAULT_GEMINI_MODEL
    assert "Use snake_case." in call_kwargs["contents"]

    comment_text = (tmp_path / "review_comment.md").read_text(encoding="utf-8")
    assert comment_text.startswith("## 🤖 LLM SQL Governance Review (Gemini)\n\n")
    assert "`PASS`" in comment_text


def test_main_gemini_respects_model_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit LLM_PROVIDER=gemini and GEMINI_MODEL override are passed to Gemini SDK."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", "GEMINI")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-4-neon")
    (tmp_path / "pr_diff.txt").write_text("+select 1 as one", encoding="utf-8")

    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(text="PASS")
    monkeypatch.setattr(reviewer.genai, "Client", MagicMock(return_value=mock_client))

    reviewer.main()

    call_kwargs = mock_client.models.generate_content.call_args.kwargs
    assert call_kwargs["model"] == "gemini-4-neon"
    assert (
        (tmp_path / "review_comment.md")
        .read_text(encoding="utf-8")
        .startswith("## 🤖 LLM SQL Governance Review (Gemini)")
    )


def test_main_deepseek_uses_openai_sdk_and_writes_review_comment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LLM_PROVIDER=deepseek uses OpenAI client with configurable base_url/model."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", "DeepSeek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-deepseek-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://custom.deepseek.example")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-reasoner")
    (tmp_path / "pr_diff.txt").write_text(
        "+select user_id from staging.stg_users",
        encoding="utf-8",
    )

    mock_message = SimpleNamespace(content="1. **总体结论**：`WARNING`\n建议补充测试。")
    mock_response = SimpleNamespace(choices=[SimpleNamespace(message=mock_message)])
    mock_openai = MagicMock()
    mock_openai.chat.completions.create.return_value = mock_response
    mock_openai_cls = MagicMock(return_value=mock_openai)
    monkeypatch.setattr(reviewer, "OpenAI", mock_openai_cls)

    reviewer.main()

    mock_openai_cls.assert_called_once_with(
        base_url="https://custom.deepseek.example",
        api_key="dummy-deepseek-key",
    )
    create_kwargs = mock_openai.chat.completions.create.call_args.kwargs
    assert create_kwargs["model"] == "deepseek-reasoner"
    assert "stg_users" in create_kwargs["messages"][0]["content"]

    comment_text = (tmp_path / "review_comment.md").read_text(encoding="utf-8")
    assert comment_text.startswith("## 🤖 LLM SQL Governance Review (DeepSeek)\n\n")
    assert "`WARNING`" in comment_text


def test_main_invalid_provider_exits_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Unsupported LLM_PROVIDER prints an error to stderr and exits with code 1."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    (tmp_path / "pr_diff.txt").write_text("+select 1", encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        reviewer.main()

    assert exc_info.value.code == 1
    assert "Unsupported LLM_PROVIDER 'anthropic'" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("provider", "missing_env_var"),
    [
        ("gemini", "GEMINI_API_KEY"),
        ("deepseek", "DEEPSEEK_API_KEY"),
    ],
)
def test_main_missing_api_key_exits_1(
    provider: str,
    missing_env_var: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Missing provider API key prints an error to stderr and exits with code 1."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    (tmp_path / "pr_diff.txt").write_text("+select 1", encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        reviewer.main()

    assert exc_info.value.code == 1
    assert missing_env_var in capsys.readouterr().err


def test_build_review_prompt_truncates_large_diff() -> None:
    """build_review_prompt includes AGENTS.md and caps diff snippet at MAX_DIFF_CHARS."""
    reviewer = _load_reviewer_module()
    oversized_diff = "x" * (reviewer.MAX_DIFF_CHARS + 500)
    prompt = reviewer.build_review_prompt("RULE_ONE", oversized_diff)

    assert "RULE_ONE" in prompt
    assert "x" * reviewer.MAX_DIFF_CHARS in prompt
    assert "x" * (reviewer.MAX_DIFF_CHARS + 1) not in prompt


@pytest.mark.parametrize("provider", ["gemini", "deepseek"])
def test_main_empty_llm_response_exits_1(
    provider: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Empty review text from either LLM provider exits cleanly with status 1."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-deepseek-key")
    (tmp_path / "pr_diff.txt").write_text("+select 1", encoding="utf-8")

    if provider == "gemini":
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = SimpleNamespace(text="   ")
        monkeypatch.setattr(reviewer.genai, "Client", MagicMock(return_value=mock_client))
    else:
        mock_openai = MagicMock()
        mock_openai.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=""))]
        )
        monkeypatch.setattr(reviewer, "OpenAI", MagicMock(return_value=mock_openai))

    with pytest.raises(SystemExit) as exc_info:
        reviewer.main()

    assert exc_info.value.code == 1
    assert "empty review response" in capsys.readouterr().err


@pytest.mark.parametrize("provider", ["gemini", "deepseek"])
def test_main_sdk_or_network_exception_exits_1(
    provider: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Unexpected SDK/network errors from Gemini or DeepSeek exit cleanly with code 1."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-deepseek-key")
    (tmp_path / "pr_diff.txt").write_text("+select 1", encoding="utf-8")

    if provider == "gemini":
        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = OSError("Gemini API bad request (400)")
        monkeypatch.setattr(reviewer.genai, "Client", MagicMock(return_value=mock_client))
        expected_msg = "Gemini API bad request (400)"
    else:
        mock_openai = MagicMock()
        mock_openai.chat.completions.create.side_effect = OSError("DeepSeek connection reset")
        monkeypatch.setattr(reviewer, "OpenAI", MagicMock(return_value=mock_openai))
        expected_msg = "DeepSeek connection reset"

    with pytest.raises(SystemExit) as exc_info:
        reviewer.main()

    assert exc_info.value.code == 1
    if provider == "gemini":
        assert mock_client.models.generate_content.call_count == 1
    else:
        assert mock_openai.chat.completions.create.call_count == 1
    err = capsys.readouterr().err
    assert "Error:" in err
    assert expected_msg in err


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (
            genai_errors.ServerError(
                503,
                {
                    "error": {
                        "code": 503,
                        "message": "This model is currently experiencing high demand.",
                        "status": "UNAVAILABLE",
                    }
                },
            ),
            True,
        ),
        (RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded"), True),
        (RuntimeError("HTTP 500 Internal Server Error"), True),
        (RuntimeError("502 Bad Gateway"), True),
        (RuntimeError("504 Gateway Timeout"), True),
        (RuntimeError("Model overloaded, please try again"), True),
        (RuntimeError("Rate limit reached"), True),
        (RuntimeError("Request timed out"), True),
        (OSError("Gemini API timeout"), True),
        (TimeoutError("deadline exceeded"), True),
        (RuntimeError("Gemini API returned an empty review response."), False),
        (RuntimeError("DeepSeek API returned an empty review response."), False),
        (RuntimeError("Unexpected response from DeepSeek API: None"), False),
        (ValueError("400 INVALID_ARGUMENT"), False),
        (OSError("DeepSeek connection reset"), False),
    ],
)
def test_is_transient_llm_error_classification(exc: Exception, expected: bool) -> None:
    """Verify transient 503/429/timeout detection never misclassifies empty-response errors."""
    reviewer = _load_reviewer_module()
    assert reviewer.is_transient_llm_error(exc) is expected


def test_main_transient_503_retries_and_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """503 UNAVAILABLE triggers exponential backoff retries and succeeds on later attempt."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    (tmp_path / "pr_diff.txt").write_text("+select 1", encoding="utf-8")

    err_503 = genai_errors.ServerError(
        503,
        {
            "error": {
                "code": 503,
                "message": "This model is currently experiencing high demand.",
                "status": "UNAVAILABLE",
            }
        },
    )
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = [
        err_503,
        err_503,
        SimpleNamespace(text="1. **总体结论**：`PASS`\n重试成功。"),
    ]
    monkeypatch.setattr(reviewer.genai, "Client", MagicMock(return_value=mock_client))

    sleep_calls: list[float] = []
    reviewer.main(sleep_fn=sleep_calls.append)

    assert mock_client.models.generate_content.call_count == 3
    assert sleep_calls == [2.0, 4.0]
    comment_text = (tmp_path / "review_comment.md").read_text(encoding="utf-8")
    assert comment_text.startswith("## 🤖 LLM SQL Governance Review (Gemini)\n\n")
    assert "重试成功。" in comment_text
    assert "retrying in" in capsys.readouterr().err


def test_main_gemini_503_exhausts_retries_and_falls_back_to_deepseek(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Persistent Gemini 503 errors fall back to DeepSeek and use DeepSeek's comment header."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-deepseek-key")
    (tmp_path / "pr_diff.txt").write_text(
        "+select user_id from staging.stg_users",
        encoding="utf-8",
    )

    err_503 = genai_errors.ServerError(
        503,
        {
            "error": {
                "code": 503,
                "message": "This model is currently experiencing high demand.",
                "status": "UNAVAILABLE",
            }
        },
    )
    mock_gemini = MagicMock()
    mock_gemini.models.generate_content.side_effect = err_503
    monkeypatch.setattr(reviewer.genai, "Client", MagicMock(return_value=mock_gemini))

    mock_openai = MagicMock()
    mock_openai.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content="1. **总体结论**：`PASS`\n降级完成。"))
        ]
    )
    monkeypatch.setattr(reviewer, "OpenAI", MagicMock(return_value=mock_openai))

    sleep_calls: list[float] = []
    reviewer.main(sleep_fn=sleep_calls.append)

    assert mock_gemini.models.generate_content.call_count == reviewer.DEFAULT_MAX_RETRIES + 1
    assert sleep_calls == [2.0, 4.0, 8.0]
    assert mock_openai.chat.completions.create.call_count == 1

    comment_text = (tmp_path / "review_comment.md").read_text(encoding="utf-8")
    assert comment_text.startswith("## 🤖 LLM SQL Governance Review (DeepSeek)\n\n")
    assert "降级完成。" in comment_text

    err = capsys.readouterr().err
    assert "Falling back to DeepSeek" in err


def test_main_gemini_503_without_fallback_key_exits_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Persistent Gemini 503 without DEEPSEEK_API_KEY exits 1 after exhausting retries."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    (tmp_path / "pr_diff.txt").write_text("+select 1", encoding="utf-8")

    err_503 = genai_errors.ServerError(
        503,
        {
            "error": {
                "code": 503,
                "message": "This model is currently experiencing high demand.",
                "status": "UNAVAILABLE",
            }
        },
    )
    mock_gemini = MagicMock()
    mock_gemini.models.generate_content.side_effect = err_503
    monkeypatch.setattr(reviewer.genai, "Client", MagicMock(return_value=mock_gemini))

    sleep_calls: list[float] = []
    monkeypatch.setattr(reviewer.time, "sleep", sleep_calls.append)

    with pytest.raises(SystemExit) as exc_info:
        reviewer.main()

    assert exc_info.value.code == 1
    assert mock_gemini.models.generate_content.call_count == reviewer.DEFAULT_MAX_RETRIES + 1
    assert sleep_calls == [2.0, 4.0, 8.0]
    assert not (tmp_path / "review_comment.md").exists()
    err = capsys.readouterr().err
    assert "503" in err
    assert "UNAVAILABLE" in err


def test_main_deepseek_429_falls_back_to_gemini(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Symmetric fallback: persistent DeepSeek 429 falls back to Gemini when key is set."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-deepseek-key")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    (tmp_path / "pr_diff.txt").write_text("+select 1", encoding="utf-8")

    mock_openai = MagicMock()
    mock_openai.chat.completions.create.side_effect = RuntimeError("429 Too Many Requests")
    monkeypatch.setattr(reviewer, "OpenAI", MagicMock(return_value=mock_openai))

    mock_gemini = MagicMock()
    mock_gemini.models.generate_content.return_value = SimpleNamespace(text="Gemini fallback OK")
    monkeypatch.setattr(reviewer.genai, "Client", MagicMock(return_value=mock_gemini))

    sleep_calls: list[float] = []
    reviewer.main(sleep_fn=sleep_calls.append)

    assert mock_openai.chat.completions.create.call_count == reviewer.DEFAULT_MAX_RETRIES + 1
    assert sleep_calls == [2.0, 4.0, 8.0]
    assert mock_gemini.models.generate_content.call_count == 1
    comment_text = (tmp_path / "review_comment.md").read_text(encoding="utf-8")
    assert comment_text.startswith("## 🤖 LLM SQL Governance Review (Gemini)\n\n")
    assert "Gemini fallback OK" in comment_text
    assert "Falling back to Gemini" in capsys.readouterr().err


def test_main_gemini_503_and_deepseek_fallback_failure_exits_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """When both primary Gemini and fallback DeepSeek fail, exits with code 1."""
    reviewer = _load_reviewer_module()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-deepseek-key")
    (tmp_path / "pr_diff.txt").write_text("+select 1", encoding="utf-8")

    mock_gemini = MagicMock()
    mock_gemini.models.generate_content.side_effect = RuntimeError("503 UNAVAILABLE")
    monkeypatch.setattr(reviewer.genai, "Client", MagicMock(return_value=mock_gemini))

    mock_openai = MagicMock()
    mock_openai.chat.completions.create.side_effect = RuntimeError("DeepSeek 502 Bad Gateway")
    monkeypatch.setattr(reviewer, "OpenAI", MagicMock(return_value=mock_openai))

    sleep_calls: list[float] = []
    with pytest.raises(SystemExit) as exc_info:
        reviewer.main(sleep_fn=sleep_calls.append)

    assert exc_info.value.code == 1
    assert mock_gemini.models.generate_content.call_count == reviewer.DEFAULT_MAX_RETRIES + 1
    assert mock_openai.chat.completions.create.call_count == reviewer.DEFAULT_MAX_RETRIES + 1
    assert len(sleep_calls) == reviewer.DEFAULT_MAX_RETRIES * 2
    assert not (tmp_path / "review_comment.md").exists()
    err = capsys.readouterr().err
    assert "503 UNAVAILABLE" in err
    assert "502 Bad Gateway" in err


# ---------------------------------------------------------------------------
# 2. docker-compose.yml, .env.example, and .gitattributes validation
# ---------------------------------------------------------------------------


def test_docker_compose_structure_and_security() -> None:
    """Verify docker-compose.yml defines agent-ui and dbt services without hardcoded secrets."""
    assert COMPOSE_PATH.is_file(), f"Missing {COMPOSE_PATH}"
    raw_text = COMPOSE_PATH.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw_text)

    for sig in CREDENTIAL_SIGNATURES:
        assert sig not in raw_text, f"Forbidden credential signature {sig!r} in docker-compose.yml"

    services = parsed["services"]
    assert {"agent-ui", "dbt"}.issubset(set(services.keys()))

    agent_ui = services["agent-ui"]
    assert agent_ui["build"] == "."
    assert "8080:8080" in agent_ui["ports"]
    agent_env = agent_ui["environment"]
    assert agent_env["GCP_PROJECT_ID"] == "${GCP_PROJECT_ID:-}"
    assert agent_env["LLM_PROVIDER"] == "${LLM_PROVIDER:-gemini}"
    assert agent_env["GEMINI_API_KEY"] == "${GEMINI_API_KEY:-}"
    assert agent_env["DEEPSEEK_API_KEY"] == "${DEEPSEEK_API_KEY:-}"
    assert agent_env["AI_WORKSPACE_BUCKET"] == "${AI_WORKSPACE_BUCKET:-}"
    assert (
        agent_env["GOOGLE_APPLICATION_CREDENTIALS"]
        == "/root/.config/gcloud/application_default_credentials.json"
    )
    assert any(":/root/.config/gcloud:ro" in vol for vol in agent_ui["volumes"])

    dbt_svc = services["dbt"]
    assert dbt_svc["profiles"] == ["dbt"]
    assert dbt_svc["image"] == "python:3.11-slim"
    assert dbt_svc["working_dir"] == "/workspace"
    assert ".:/workspace" in dbt_svc["volumes"]
    assert any(":/root/.config/gcloud:ro" in vol for vol in dbt_svc["volumes"])
    dbt_env = dbt_svc["environment"]
    assert dbt_env["GCP_PROJECT_ID"] == "${GCP_PROJECT_ID:-}"
    assert dbt_env["DBT_USER"] == "${DBT_USER:-local}"


def test_env_example_and_gitignore_rules() -> None:
    """Verify .env.example has expected placeholders, no secrets, and is unignored."""
    assert ENV_EXAMPLE_PATH.is_file(), f"Missing {ENV_EXAMPLE_PATH}"
    env_text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")

    for sig in CREDENTIAL_SIGNATURES:
        assert sig not in env_text, f"Forbidden credential signature {sig!r} in .env.example"

    expected_lines = (
        "GCP_PROJECT_ID=<YOUR_GCP_PROJECT_ID>",
        "DBT_USER=local",
        "LLM_PROVIDER=gemini",
        "GEMINI_API_KEY=",
        "DEEPSEEK_API_KEY=",
        "AI_WORKSPACE_BUCKET=",
        "GCLOUD_ADC_DIR=",
    )
    lines = {
        line.strip() for line in env_text.splitlines() if line.strip() and not line.startswith("#")
    }
    for expected in expected_lines:
        assert expected in lines, f"Missing {expected!r} in .env.example"

    gitignore_lines = {
        line.strip() for line in GITIGNORE_PATH.read_text(encoding="utf-8").splitlines()
    }
    assert "!.env.example" in gitignore_lines


def test_gitattributes_enforces_lf_for_shell_scripts() -> None:
    """Verify .gitattributes enforces LF line endings for *.sh files."""
    assert GITATTRIBUTES_PATH.is_file(), f"Missing {GITATTRIBUTES_PATH}"
    content = GITATTRIBUTES_PATH.read_text(encoding="utf-8")
    assert "*.sh text eol=lf" in content


# ---------------------------------------------------------------------------
# 3. AGENTS.md and README.md governance & anti-staleness checks
# ---------------------------------------------------------------------------


def test_agents_md_covers_new_tooling_structure_and_env_isolation() -> None:
    """Verify AGENTS.md documents uv, pre-commit, Docker Compose, new dirs, and dev/ci/prod."""
    agents_text = AGENTS_MD_PATH.read_text(encoding="utf-8")

    required_tokens = (
        "uv",
        "pyproject.toml",
        "uv.lock",
        "pre-commit",
        "ruff",
        "sqlfluff",
        "tflint",
        "checkov",
        "gitleaks",
        "Docker Compose",
        "BigQuery ML",
        "infra/terraform/modules/game_project/",
        "infra/terraform/games/<game_id>/",
        "infra/scripts/",
        "dbt_project/profiles/profiles.yml",
        "docker-compose.yml",
        ".github/workflows/",
        "dev_<DBT_USER>_staging",
        "ci_pr_<PR号>_staging",
        "5 GB",
        "1 GB",
        "72h",
        "dbt-ci",
        "dbt-runner",
        "raw_game_ops",
        "raw_market",
        "generate_schema_name",
        "target.name == 'prod'",
        "mart_ai_*",
    )
    for token in required_tokens:
        assert token in agents_text, f"Missing expected governance token {token!r} in AGENTS.md"


def test_readme_md_removes_legacy_paths_and_documents_current_architecture() -> None:
    """Verify README.md contains zero deleted legacy paths and reflects current architecture."""
    readme_text = README_MD_PATH.read_text(encoding="utf-8")

    forbidden_legacy_refs = (
        "ai_demo/requirements.txt",
        "python_and_terraform_ci.yml",
        "dbt_ci_and_ai_review.yml",
        "dbt_project/ci_profiles",
        "dbt_project/profiles.yml.example",
        "infra/terraform/main.tf",
        "ai_sql_reviewer.py",
    )
    for legacy_ref in forbidden_legacy_refs:
        assert legacy_ref not in readme_text, (
            f"Stale legacy path/reference {legacy_ref!r} still present in README.md"
        )

    required_current_refs = (
        "ci_lint_and_unit.yml",
        "ci_dbt_slim.yml",
        "ci_dbt_cleanup.yml",
        "daily_liveops_report.yml",
        "llm_sql_reviewer.py",
        "LLM SQL Governance Review",
        "docker-compose.yml",
        ".env.example",
        ".pre-commit-config.yaml",
        "pyproject.toml",
        "uv.lock",
        "infra/terraform/modules/game_project/",
        "infra/terraform/games/chrono_quest/",
        "infra/scripts/",
        "dbt_project/profiles/profiles.yml",
        "games/registry.yaml",
    )
    for current_ref in required_current_refs:
        assert current_ref in readme_text, (
            f"Missing current platform reference {current_ref!r} in README.md"
        )
