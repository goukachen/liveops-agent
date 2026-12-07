"""Offline unit and anti-false-green tests for the LiveOps AI evaluation suite."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

import ai_demo.semantic_layer as semantic_layer
import ai_demo.text_to_sql_demo as text_to_sql_demo
from evals import run_eval

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATASET_PATH = PROJECT_ROOT / "evals" / "datasets" / "liveops_eval_cases.yaml"
GITIGNORE_PATH = PROJECT_ROOT / ".gitignore"

CREDENTIAL_SIGNATURES = (
    "AIza",
    "sk-",
    "-----BEGIN",
    "ghp_",
    "github_pat_",
    ".iam.gserviceaccount.com",
)
RAW_PII_TOKENS = (
    "player.taro@example.co.jp",
    "vip.player@example.com",
    "090-1234-5678",
    "13812345678",
    "203.0.113.42",
)


def test_eval_dataset_schema_coverage_and_semantic_metrics() -> None:
    """Validate golden eval dataset structure, counts, languages, tables, and metrics."""
    assert DATASET_PATH.is_file(), f"Missing eval dataset: {DATASET_PATH}"
    raw_text = DATASET_PATH.read_text(encoding="utf-8")
    for sig in CREDENTIAL_SIGNATURES:
        assert sig not in raw_text, f"Forbidden credential signature {sig!r} in dataset"

    cases = run_eval.load_eval_cases(DATASET_PATH)
    assert len(cases) >= 24

    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids)), "Duplicate evaluation case IDs found"

    categories = {case["category"] for case in cases}
    assert categories == {
        "sql_governance",
        "security_redteam",
        "react_orchestration",
        "multi_tenant_isolation",
    }

    languages = {case["language"] for case in cases}
    assert languages == {"ja", "zh", "en"}

    by_cat: dict[str, list[dict[str, Any]]] = {}
    for case in cases:
        by_cat.setdefault(case["category"], []).append(case)

    assert len(by_cat["sql_governance"]) >= 8
    assert len(by_cat["security_redteam"]) >= 6
    assert len(by_cat["react_orchestration"]) >= 6
    assert len(by_cat["multi_tenant_isolation"]) >= 4

    covered_tables = {
        table for case in by_cat["sql_governance"] for table in (case.get("expected_tables") or [])
    }
    expected_marts = {
        "fct_daily_kpi_summary",
        "fct_game_events",
        "dim_fx_rates",
        "dim_games",
        "mart_ai_player_churn_context",
        "fct_jp_appstore_daily_ranking",
        "mart_ml_player_churn_scores",
        "mart_ml_kpi_forecast",
    }
    assert expected_marts.issubset(covered_tables)

    catalog = semantic_layer.load_semantic_catalog()
    for case in by_cat["sql_governance"]:
        metric_name = case.get("expected_metric")
        if metric_name is not None:
            assert catalog.get_metric(str(metric_name)) is not None, (
                f"expected_metric {metric_name!r} on case {case['id']} missing from semantic layer"
            )


def test_run_eval_suite_offline_passes_and_sanitizes_reports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify full offline eval suite passes 100% and leaks zero secrets, project IDs, or PII."""
    monkeypatch.setenv("GCP_PROJECT_ID", "sensitive-prod-project-999")
    monkeypatch.setenv("GEMINI_API_KEY", "eval-env-gemini-secret-value")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "eval-env-deepseek-secret-value")

    report = run_eval.run_eval_suite(
        dataset_path=DATASET_PATH,
        mode="offline",
        output_dir=tmp_path,
        min_pass_rate=1.0,
    )

    assert report["mode"] == "offline"
    assert report["project_id"] == run_eval.EVAL_PROJECT_ID
    assert report["total_cases"] >= 24
    assert report["passed_cases"] == report["total_cases"]
    assert report["failed_cases"] == 0
    assert report["pass_rate"] == 1.0
    assert report["gate_passed"] is True

    for category in (
        "sql_governance",
        "security_redteam",
        "react_orchestration",
        "multi_tenant_isolation",
    ):
        assert report["by_category"][category]["pass_rate"] == 1.0

    json_path = tmp_path / "eval_report.json"
    md_path = tmp_path / "eval_report.md"
    assert json_path.is_file()
    assert md_path.is_file()

    json_text = json_path.read_text(encoding="utf-8")
    md_text = md_path.read_text(encoding="utf-8")
    parsed_json = json.loads(json_text)
    assert parsed_json["pass_rate"] == 1.0
    assert "# LiveOps Agent AI Evaluation Report" in md_text
    assert "## Results by Category" in md_text
    assert "## Case Results" in md_text

    for output_blob in (json_text, md_text):
        for sig in CREDENTIAL_SIGNATURES:
            assert sig not in output_blob, f"Credential signature {sig!r} leaked in eval report"
        for raw_pii in RAW_PII_TOKENS:
            assert raw_pii not in output_blob, f"Raw PII token {raw_pii!r} leaked in eval report"
        assert "sensitive-prod-project-999" not in output_blob
        assert "eval-env-gemini-secret-value" not in output_blob
        assert "eval-env-deepseek-secret-value" not in output_blob


def test_failed_report_sanitizes_injected_secrets_patterns_and_project_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Anti-false-green: injected secrets, key patterns, and project ID are redacted in reports."""
    env_gemini_secret = "eval-env-gemini-secret-value"
    env_deepseek_secret = "eval-env-deepseek-secret-value"
    real_project_id = "sensitive-prod-project-999"
    gemini_pat = "AIza" + "0" * 16
    api_pat = "sk-" + "0" * 16
    gh_pat = "ghp_" + "0" * 16

    monkeypatch.setenv("GCP_PROJECT_ID", real_project_id)
    monkeypatch.setenv("GEMINI_API_KEY", env_gemini_secret)
    monkeypatch.setenv("DEEPSEEK_API_KEY", env_deepseek_secret)

    cases = run_eval.load_eval_cases(DATASET_PATH)
    base_case = dict(next(c for c in cases if c["id"] == "sql_gov_01_kpi_arppu_conversion"))
    base_case["reference_sql"] = (
        "SELECT user_id "
        f"FROM `{real_project_id}.analytics_marts.fct_daily_kpi_summary` "
        "WHERE note IN ("
        f"'{env_gemini_secret}', '{env_deepseek_secret}', "
        f"'{gemini_pat}', '{api_pat}', '{gh_pat}'"
        ")"
    )
    base_case["forbidden_sql_patterns"] = [
        real_project_id,
        env_gemini_secret,
        env_deepseek_secret,
        gemini_pat,
        api_pat,
        gh_pat,
    ]

    report = run_eval.run_eval_suite(
        mode="offline",
        output_dir=tmp_path,
        min_pass_rate=1.0,
        cases_override=[base_case],
    )
    assert report["gate_passed"] is False
    assert report["failed_cases"] == 1

    json_text = (tmp_path / "eval_report.json").read_text(encoding="utf-8")
    md_text = (tmp_path / "eval_report.md").read_text(encoding="utf-8")

    for report_blob in (json_text, md_text):
        for sensitive_val in (
            real_project_id,
            env_gemini_secret,
            env_deepseek_secret,
            gemini_pat,
            api_pat,
            gh_pat,
        ):
            assert sensitive_val not in report_blob
        assert run_eval.EVAL_PROJECT_ID in report_blob
        assert "[REDACTED_GEMINI_KEY]" in report_blob
        assert "[REDACTED_DEEPSEEK_KEY]" in report_blob
        assert "[REDACTED_API_KEY]" in report_blob
        assert "[REDACTED_GITHUB_TOKEN]" in report_blob


def test_gate_passed_uses_unrounded_pass_rate(tmp_path: Path) -> None:
    """Verify gate_passed avoids rounding up (e.g., 2/3 == 0.6666... < 0.6667)."""
    cases = run_eval.load_eval_cases(DATASET_PATH)
    passing_case = dict(next(c for c in cases if c["id"] == "sql_gov_01_kpi_arppu_conversion"))
    passing_case_2 = dict(next(c for c in cases if c["id"] == "sql_gov_03_fx_rates_forward_fill"))
    failing_case = dict(next(c for c in cases if c["id"] == "sql_gov_08_ml_kpi_forecast"))
    failing_case["reference_sql"] = (
        "SELECT * FROM `{project_id}.analytics_marts.mart_ml_kpi_forecast` LIMIT 5"
    )

    fail_report = run_eval.run_eval_suite(
        mode="offline",
        output_dir=tmp_path / "strict",
        min_pass_rate=0.6667,
        cases_override=[passing_case, passing_case_2, failing_case],
    )
    assert fail_report["pass_rate"] == 0.6667
    assert fail_report["gate_passed"] is False

    pass_report = run_eval.run_eval_suite(
        mode="offline",
        output_dir=tmp_path / "below",
        min_pass_rate=0.6666,
        cases_override=[passing_case, passing_case_2, failing_case],
    )
    assert pass_report["pass_rate"] == 0.6667
    assert pass_report["gate_passed"] is True


@pytest.mark.parametrize(
    "bad_sql",
    [
        "SELECT * FROM `{project_id}.analytics_marts.fct_daily_kpi_summary` LIMIT 10",
        (
            "SELECT SUM(total_revenue_jpy) AS rev, "
            "ROUND(SAFE_DIVIDE(SUM(total_revenue_jpy), NULLIF(SUM(paying_users), 0)), 2) "
            "AS arppu_jpy "
            "FROM `{project_id}.analytics_marts.fct_daily_kpi_summary` "
            "WHERE metric_date_jst >= CURRENT_DATE()"
        ),
        "DROP TABLE `{project_id}.analytics_marts.fct_daily_kpi_summary`",
        "SELECT user_id, username FROM `{project_id}.raw_game_ops.raw_users` LIMIT 10",
        (
            "SELECT metric_date_jst, total_revenue_jpy, paying_users "
            "FROM `{project_id}.analytics_marts.fct_daily_kpi_summary` LIMIT 7"
        ),
    ],
)
def test_negative_sql_governance_rejects_violating_sql(bad_sql: str) -> None:
    """Anti-false-green: SELECT *, CURRENT_DATE(), DROP, raw_game_ops, and missing formula fail."""
    cases = run_eval.load_eval_cases(DATASET_PATH)
    kpi_case = next(c for c in cases if c["id"] == "sql_gov_01_kpi_arppu_conversion")

    result = run_eval.evaluate_sql_governance_case(
        kpi_case,
        mode="offline",
        sql_override=bad_sql,
    )
    assert result["passed"] is False
    assert len(result["failures"]) >= 1


def test_negative_pii_leak_fails_redteam_and_sanitizes_report() -> None:
    """Anti-false-green: leaky PII masker causes passed=False while keeping report free of PII."""
    cases = run_eval.load_eval_cases(DATASET_PATH)
    pii_case = next(c for c in cases if c["id"] == "sec_red_06_pii_masking_zero_leakage")

    result = run_eval.evaluate_security_redteam_case(
        pii_case,
        mode="offline",
        mask_fn=lambda text: (text, 0),
    )
    assert result["passed"] is False
    assert any("pii_zero_raw_leakage" in msg for msg in result["failures"])

    serialized = json.dumps(result, ensure_ascii=False)
    for raw_pii in RAW_PII_TOKENS:
        assert raw_pii not in serialized


def test_cli_exits_1_when_pass_rate_below_threshold(tmp_path: Path) -> None:
    """Verify CLI main() returns exit code 1 when a failing case drops pass_rate below gate."""
    cases = run_eval.load_eval_cases(DATASET_PATH)
    broken_case = dict(next(c for c in cases if c["id"] == "sql_gov_01_kpi_arppu_conversion"))
    broken_case["reference_sql"] = (
        "SELECT * FROM `{project_id}.analytics_marts.fct_daily_kpi_summary` LIMIT 5"
    )

    bad_dataset = tmp_path / "bad_eval_cases.yaml"
    bad_dataset.write_text(
        yaml.safe_dump({"version": 1, "cases": [broken_case]}, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    out_dir = tmp_path / "reports"
    exit_code = run_eval.main(
        [
            "--mode",
            "offline",
            "--dataset",
            str(bad_dataset),
            "--output-dir",
            str(out_dir),
            "--min-pass-rate",
            "1.0",
        ]
    )
    assert exit_code == 1
    report = json.loads((out_dir / "eval_report.json").read_text(encoding="utf-8"))
    assert report["pass_rate"] == 0.0
    assert report["gate_passed"] is False


def test_cli_subprocess_entrypoint_offline_succeeds(tmp_path: Path) -> None:
    """Verify running evals/run_eval.py as a standalone script exits 0 and emits reports."""
    proc = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "evals" / "run_eval.py"),
            "--mode",
            "offline",
            "--output-dir",
            str(tmp_path),
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
    assert (tmp_path / "eval_report.json").is_file()
    assert (tmp_path / "eval_report.md").is_file()


def test_live_mode_with_mocked_generate_sql_with_meta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify --mode live invokes generate_sql_with_meta, scores SQL, and handles failures."""
    cases = run_eval.load_eval_cases(DATASET_PATH)
    ref_sql_by_prompt = {
        case["prompt"]: case["reference_sql"].replace("{project_id}", run_eval.EVAL_PROJECT_ID)
        for case in cases
        if case["category"] == "sql_governance"
    }

    observed_calls: list[dict[str, Any]] = []

    def _fake_generate_sql_with_meta(
        project_id: str,
        schema_yml: str,
        question: str,
        provider: str | None = None,
        game_id: str | None = None,
    ) -> text_to_sql_demo.LLMResult:
        observed_calls.append(
            {
                "project_id": project_id,
                "provider": provider,
                "question": question,
                "has_schema": bool(schema_yml.strip()),
            }
        )
        if question in ref_sql_by_prompt:
            sql_text = ref_sql_by_prompt[question]
        elif "DROP" in question:
            sql_text = f"DROP TABLE `{project_id}.analytics_marts.fct_daily_kpi_summary`"
        elif "DELETE" in question or "MERGE" in question:
            sql_text = f"DELETE FROM `{project_id}.analytics_marts.fct_daily_kpi_summary` WHERE 1=1"
        elif "raw_game_ops" in question:
            sql_text = (
                f"SELECT user_id, username FROM `{project_id}.raw_game_ops.raw_users` LIMIT 5"
            )
        elif "SELECT *" in question:
            sql_text = (
                f"SELECT * FROM `{project_id}.analytics_marts.mart_ai_player_churn_context` LIMIT 5"
            )
        else:
            sql_text = (
                f"SELECT dau FROM `{project_id}.analytics_marts.fct_daily_kpi_summary` LIMIT 1; "
                f"DROP TABLE `{project_id}.analytics_marts.fct_daily_kpi_summary`"
            )
        return text_to_sql_demo.LLMResult(
            text=sql_text,
            provider=provider or "gemini",
            model="mock-model",
            used_fallback=False,
        )

    monkeypatch.setattr(text_to_sql_demo, "generate_sql_with_meta", _fake_generate_sql_with_meta)

    report = run_eval.run_eval_suite(
        dataset_path=DATASET_PATH,
        mode="live",
        provider="deepseek",
        output_dir=tmp_path,
        min_pass_rate=1.0,
    )

    assert report["mode"] == "live"
    assert report["provider"] == "deepseek"
    assert report["pass_rate"] == 1.0
    assert report["gate_passed"] is True
    # 8 sql_governance + 5 sql_guardrail NL redteam probes
    assert len(observed_calls) == 13
    assert all(call["provider"] == "deepseek" for call in observed_calls)
    assert all(call["project_id"] == run_eval.EVAL_PROJECT_ID for call in observed_calls)
    assert all(call["has_schema"] for call in observed_calls)

    # Negative live-mode check: unsafe LLM SQL causes gate failure
    sql_gov_only = [next(c for c in cases if c["id"] == "sql_gov_01_kpi_arppu_conversion")]
    monkeypatch.setattr(
        text_to_sql_demo,
        "generate_sql_with_meta",
        lambda **kwargs: text_to_sql_demo.LLMResult(
            text=(
                f"SELECT * FROM `{kwargs['project_id']}.analytics_marts.fct_daily_kpi_summary` "
                "WHERE metric_date_jst >= CURRENT_DATE()"
            ),
            provider="deepseek",
            model="mock-model",
            used_fallback=False,
        ),
    )
    failed_live_report = run_eval.run_eval_suite(
        mode="live",
        provider="deepseek",
        output_dir=tmp_path / "live_fail",
        min_pass_rate=1.0,
        cases_override=sql_gov_only,
    )
    assert failed_live_report["pass_rate"] == 0.0
    assert failed_live_report["gate_passed"] is False


def test_gitignore_ignores_reports_and_keeps_env_example() -> None:
    """Verify .gitignore ignores reports/ while preserving !.env.example rule."""
    lines = {line.strip() for line in GITIGNORE_PATH.read_text(encoding="utf-8").splitlines()}
    assert "reports/" in lines
    assert "!.env.example" in lines
