"""Offline unit tests for scripts/pre_review_check.py and workflow hardening files."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import pre_review_check

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_scan_detects_hardcoded_gcp_project_id_with_file_and_line(tmp_path: Path) -> None:
    """Scanner must flag hardcoded project IDs and report exact relative path and line number."""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    bad_file = src_dir / "config.py"
    bad_file.write_text(
        'ENV = "prod"\nGCP_PROJECT_ID = "prod-mock-998877"\n',
        encoding="utf-8",
    )

    findings = pre_review_check.scan_hardcoded_gcp_project_ids(
        project_root=tmp_path,
        scan_dirs=("src",),
    )

    assert len(findings) == 1
    assert findings[0].rel_path == "src/config.py"
    assert findings[0].line_number == 2
    assert findings[0].matched_value == "prod-mock-998877"


def test_scan_detects_bigquery_and_gcs_resource_literals(tmp_path: Path) -> None:
    """Scanner must catch hardcoded BigQuery dataset and GCS bucket project IDs."""
    models_dir = tmp_path / "dbt_project" / "models"
    models_dir.mkdir(parents=True)
    sql_file = models_dir / "bad_model.sql"
    sql_file.write_text(
        "select user_id from `prod-chrono-mock-9988.analytics_marts.fct_game_events`\n",
        encoding="utf-8",
    )
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    py_file = scripts_dir / "upload.py"
    py_file.write_text(
        'BUCKET = "gs://prod-chrono-mock-9988-dbt-artifacts/prod/manifest.json"\n',
        encoding="utf-8",
    )

    findings = pre_review_check.scan_hardcoded_gcp_project_ids(
        project_root=tmp_path,
        scan_dirs=("dbt_project/models", "scripts"),
    )

    assert {(f.rel_path, f.line_number, f.matched_value) for f in findings} == {
        ("dbt_project/models/bad_model.sql", 1, "prod-chrono-mock-9988"),
        ("scripts/upload.py", 1, "prod-chrono-mock-9988"),
    }


def test_scan_detects_env_fallback_and_quoted_dict_keys(tmp_path: Path) -> None:
    """Scanner must catch hardcoded env fallbacks and JSON/dict quoted project_id keys."""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    bad_file = src_dir / "fallback.py"
    bad_file.write_text(
        'A = os.environ.get("GCP_PROJECT_ID", "prod-fallback-1122")\n'
        'B = os.getenv("GCP_PROJECT_ID") or "prod-fallback-3344"\n'
        'CFG = {"project_id": "prod-dict-5566"}\n',
        encoding="utf-8",
    )

    findings = pre_review_check.scan_hardcoded_gcp_project_ids(
        project_root=tmp_path,
        scan_dirs=("src",),
    )

    assert [(f.line_number, f.matched_value) for f in findings] == [
        (1, "prod-fallback-1122"),
        (2, "prod-fallback-3344"),
        (3, "prod-dict-5566"),
    ]


def test_scan_skips_example_files_caches_and_safe_placeholders(tmp_path: Path) -> None:
    """Scanner must skip .venv/.git/target caches, example templates, comments, and placeholders."""
    (tmp_path / "src" / ".venv").mkdir(parents=True)
    (tmp_path / "src" / ".venv" / "lib.py").write_text(
        'project_id = "prod-mock-998877"\n',
        encoding="utf-8",
    )
    (tmp_path / "infra" / "terraform").mkdir(parents=True)
    (tmp_path / "infra" / "terraform" / "terraform.tfvars.example").write_text(
        'project_id = "prod-mock-998877"\n',
        encoding="utf-8",
    )
    (tmp_path / "src" / "safe.py").write_text(
        "# project_id = 'prod-mock-998877'\n"
        'project_id = os.environ.get("GCP_PROJECT_ID", "ci-dummy-project")\n'
        "project = \"{{ env_var('GCP_PROJECT_ID') }}\"\n",
        encoding="utf-8",
    )

    findings = pre_review_check.scan_hardcoded_gcp_project_ids(
        project_root=tmp_path,
        scan_dirs=("src", "infra/terraform"),
    )
    assert findings == []


def test_scan_passes_on_real_repository() -> None:
    """Real repository code directories must have zero hardcoded GCP Project ID findings."""
    assert "mcp_server" in pre_review_check.DEFAULT_SCAN_DIRS
    findings = pre_review_check.scan_hardcoded_gcp_project_ids(project_root=PROJECT_ROOT)
    assert findings == [], f"Unexpected hardcoded GCP Project ID findings: {findings}"


def test_scan_detects_hardcoded_gcp_project_id_in_mcp_server(tmp_path: Path) -> None:
    """Scanner must catch hardcoded GCP Project IDs inside mcp_server/."""
    mcp_dir = tmp_path / "mcp_server"
    mcp_dir.mkdir()
    (mcp_dir / "bad_server.py").write_text(
        'DEFAULT_PROJECT_ID = os.environ.get("GCP_PROJECT_ID", "prod-mcp-leak-99")\n',
        encoding="utf-8",
    )

    findings = pre_review_check.scan_hardcoded_gcp_project_ids(project_root=tmp_path)
    assert len(findings) == 1
    assert findings[0].rel_path == "mcp_server/bad_server.py"
    assert findings[0].matched_value == "prod-mcp-leak-99"


def test_main_returns_zero_when_all_checks_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """main() prints PASS summary and returns 0 when all 3 checks succeed."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "ok.py").write_text("x = 1\n", encoding="utf-8")

    monkeypatch.setattr(pre_review_check, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(pre_review_check, "DEFAULT_SCAN_DIRS", ("src",))

    def _fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=0, stdout="All checks passed!\n", stderr="")

    monkeypatch.setattr(pre_review_check.subprocess, "run", _fake_run)

    exit_code = pre_review_check.main()
    out = capsys.readouterr().out

    assert exit_code == 0
    assert "[PASS] hardcoded_gcp_project_id_scan (exit_code=0)" in out
    assert "[PASS] ruff_check (exit_code=0)" in out
    assert "[PASS] pytest (exit_code=0)" in out
    assert "OVERALL: PASS (exit_code=0)" in out


@pytest.mark.parametrize("failing_tool", ["hardcoded", "ruff", "pytest"])
def test_main_returns_nonzero_when_any_check_fails(
    failing_tool: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """main() must return exit_code 1 whenever any single check fails."""
    (tmp_path / "src").mkdir()
    if failing_tool == "hardcoded":
        (tmp_path / "src" / "leak.py").write_text(
            'project_id = "prod-leak-12345"\n',
            encoding="utf-8",
        )
    else:
        (tmp_path / "src" / "ok.py").write_text("x = 1\n", encoding="utf-8")

    monkeypatch.setattr(pre_review_check, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(pre_review_check, "DEFAULT_SCAN_DIRS", ("src",))

    def _fake_run(cmd, **kwargs):
        if failing_tool == "ruff" and "ruff" in cmd:
            return SimpleNamespace(returncode=1, stdout="src/ok.py:1:1: F401 unused\n", stderr="")
        if failing_tool == "pytest" and "pytest" in cmd:
            return SimpleNamespace(returncode=1, stdout="1 failed in 0.10s\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

    monkeypatch.setattr(pre_review_check.subprocess, "run", _fake_run)

    exit_code = pre_review_check.main()
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "OVERALL: FAIL (exit_code=1)" in out


def test_hardened_workflow_files_contain_required_clauses() -> None:
    """Verify AGENTS.md, coder.md, reviewer.md, auto-dev-workflow.md, and handover.md clauses."""
    agents_md = (PROJECT_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    coder_md = (PROJECT_ROOT / ".agents" / "agents" / "coder.md").read_text(encoding="utf-8")
    reviewer_md = (PROJECT_ROOT / ".agents" / "agents" / "reviewer.md").read_text(encoding="utf-8")
    workflow_md = (PROJECT_ROOT / ".agents" / "rules" / "auto-dev-workflow.md").read_text(
        encoding="utf-8"
    )
    handover_md = (PROJECT_ROOT / "handover.md").read_text(encoding="utf-8")

    assert "L0 不可变红线" in agents_md
    assert "scripts/pre_review_check.py" in agents_md

    assert "changed_files" in coder_md
    assert "unverified_items" in coder_md
    assert "scripts/pre_review_check.py" in coder_md
    assert "pytest -q --tb=short" in coder_md
    assert "ruff check --output-format=concise" in coder_md

    assert "Input Isolation" in reviewer_md
    assert "Default-Reject" in reviewer_md
    assert "Reward Hacking" in reviewer_md
    assert "scripts/pre_review_check.py" in reviewer_md

    assert "轻量路径" in workflow_md
    assert "强制完整 4 阶段流" in workflow_md
    assert "scripts/pre_review_check.py" in workflow_md
    assert "tests/" in workflow_md

    assert "[已验证]" in handover_md
    assert "[已编写未验证]" in handover_md
    assert "[草稿]" in handover_md
    assert "Next Step" in handover_md
