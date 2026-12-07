"""Offline tests for CI AI Eval gates, manual live eval workflow, and P2 documentation."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import pre_review_check

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = PROJECT_ROOT / ".github" / "workflows"
CI_LINT_WORKFLOW_PATH = WORKFLOWS_DIR / "ci_lint_and_unit.yml"
EVAL_LIVE_WORKFLOW_PATH = WORKFLOWS_DIR / "eval_live_manual.yml"

AGENTS_MD_PATH = PROJECT_ROOT / "AGENTS.md"
README_MD_PATH = PROJECT_ROOT / "README.md"
HANDOVER_MD_PATH = PROJECT_ROOT / "handover.md"

CREDENTIAL_SIGNATURES: tuple[str, ...] = (
    "AIza",
    "sk-",
    "-----BEGIN",
    "ghp_",
    "github_pat_",
)
_REAL_SA_EMAIL_RE = re.compile(
    r"[A-Za-z0-9._-]+@([a-z][a-z0-9-]{4,28}[a-z0-9])\.iam\.gserviceaccount\.com"
)


def _load_yaml(path: Path) -> dict[str, Any]:
    assert path.is_file(), f"Missing YAML file: {path}"
    parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict), f"Expected YAML mapping in {path}"
    return parsed


def _workflow_on_block(workflow: dict[str, Any]) -> dict[str, Any]:
    """Handle PyYAML parsing unquoted `on:` as boolean True."""
    on_block = workflow.get("on")
    if on_block is None:
        on_block = workflow.get(True)
    assert isinstance(on_block, dict), "Workflow must define an 'on' trigger block."
    return on_block


def _step_index_and_cfg(
    steps: list[dict[str, Any]],
    name_substring: str,
) -> tuple[int, dict[str, Any]]:
    matches = [
        (idx, step) for idx, step in enumerate(steps) if name_substring in str(step.get("name", ""))
    ]
    assert len(matches) == 1, f"Expected 1 step matching {name_substring!r}, got {len(matches)}."
    return matches[0]


def _assert_no_secrets_or_project_leaks(
    raw_text: str,
    label: str,
    *,
    allow_templated_sa_domain: bool = False,
) -> None:
    for sig in CREDENTIAL_SIGNATURES:
        assert sig not in raw_text, f"Forbidden credential signature {sig!r} found in {label}"

    if not allow_templated_sa_domain:
        assert ".iam.gserviceaccount.com" not in raw_text, (
            f"Forbidden service account domain '.iam.gserviceaccount.com' found in {label}"
        )

    for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
        for sa_match in _REAL_SA_EMAIL_RE.finditer(raw_line):
            sa_project = sa_match.group(1)
            if sa_project.lower() not in pre_review_check.ALLOWED_PLACEHOLDER_IDS:
                raise AssertionError(
                    f"Suspected hardcoded service account email {sa_match.group(0)!r} "
                    f"in {label}:{line_no}"
                )

        for pattern in pre_review_check._ALL_PROJECT_ID_PATTERNS:
            for match in pattern.finditer(raw_line):
                candidate = match.group(1)
                if "-" not in candidate:
                    continue
                if candidate.lower() in pre_review_check.ALLOWED_PLACEHOLDER_IDS:
                    continue
                raise AssertionError(
                    f"Suspected hardcoded GCP Project ID {candidate!r} in {label}:{line_no}"
                )


def test_ci_lint_and_unit_runs_offline_ai_eval_gate_and_uploads_reports() -> None:
    """Verify ci_lint_and_unit.yml gates PRs with offline AI eval and uploads reports."""
    raw_text = CI_LINT_WORKFLOW_PATH.read_text(encoding="utf-8")
    _assert_no_secrets_or_project_leaks(raw_text, "ci_lint_and_unit.yml")

    wf = _load_yaml(CI_LINT_WORKFLOW_PATH)
    steps = wf["jobs"]["lint-and-unit-tests"]["steps"]

    pytest_idx, _ = _step_index_and_cfg(steps, "Run offline pytest suite")
    eval_idx, eval_step = _step_index_and_cfg(steps, "Run Offline AI Eval Suite")
    upload_idx, upload_step = _step_index_and_cfg(steps, "Upload Offline AI Eval Report")

    assert pytest_idx < eval_idx < upload_idx
    assert eval_step["env"]["GCP_PROJECT_ID"] == "ci-dummy-project"
    assert (
        "uv run --no-sync python evals/run_eval.py --mode offline --output-dir reports"
        in eval_step["run"]
    )

    assert upload_step["if"] == "always()"
    assert upload_step["uses"] == "actions/upload-artifact@v4"
    assert upload_step["with"]["retention-days"] == 14
    upload_paths = str(upload_step["with"]["path"])
    assert "reports/eval_report.json" in upload_paths
    assert "reports/eval_report.md" in upload_paths


def test_eval_live_manual_workflow_structure_permissions_and_summary() -> None:
    """Verify eval_live_manual.yml dispatch inputs, least privilege, live eval, and summary."""
    raw_text = EVAL_LIVE_WORKFLOW_PATH.read_text(encoding="utf-8")
    _assert_no_secrets_or_project_leaks(raw_text, "eval_live_manual.yml")

    wf = _load_yaml(EVAL_LIVE_WORKFLOW_PATH)
    on_block = _workflow_on_block(wf)
    assert set(on_block.keys()) == {"workflow_dispatch"}

    inputs = on_block["workflow_dispatch"]["inputs"]
    assert inputs["provider"]["type"] == "choice"
    assert inputs["provider"]["default"] == "gemini"
    assert inputs["provider"]["options"] == ["gemini", "deepseek"]
    assert inputs["min_pass_rate"]["type"] == "string"
    assert inputs["min_pass_rate"]["default"] == "0.85"

    assert wf["permissions"] == {"contents": "read"}
    jobs = wf["jobs"]
    assert len(jobs) == 1
    job = next(iter(jobs.values()))
    assert job["permissions"] == {"contents": "read"}

    steps = job["steps"]
    assert any(s.get("uses") == "actions/checkout@v4" for s in steps)

    uv_step = next(s for s in steps if s.get("uses") == "astral-sh/setup-uv@v5")
    assert uv_step["with"]["python-version"] == "3.11"
    assert uv_step["with"]["enable-cache"] is True

    install_step = next(
        s for s in steps if "uv sync --frozen --only-group agent --no-dev" in str(s.get("run", ""))
    )
    assert install_step is not None

    eval_step = next(s for s in steps if "evals/run_eval.py" in str(s.get("run", "")))
    assert eval_step["env"]["GEMINI_API_KEY"] == "${{ secrets.GEMINI_API_KEY }}"
    assert eval_step["env"]["DEEPSEEK_API_KEY"] == "${{ secrets.DEEPSEEK_API_KEY }}"
    assert eval_step["env"]["GCP_PROJECT_ID"] == "ci-dummy-project"
    assert "${{ inputs.provider" in str(eval_step["env"].values())
    assert "${{ inputs.min_pass_rate" in str(eval_step["env"].values())

    run_cmd = " ".join(str(eval_step["run"]).split())
    assert "uv run --no-sync python evals/run_eval.py" in run_cmd
    assert "--mode live" in run_cmd
    assert "--provider" in run_cmd
    assert "--min-pass-rate" in run_cmd
    assert "--output-dir reports" in run_cmd
    # Ensure workflow_dispatch inputs are passed via env rather than shell interpolation.
    assert "${{ inputs." not in eval_step["run"]
    assert "GEMINI_API_KEY" not in eval_step["run"]
    assert "DEEPSEEK_API_KEY" not in eval_step["run"]

    upload_step = next(s for s in steps if s.get("uses") == "actions/upload-artifact@v4")
    assert upload_step["if"] == "always()"
    assert "reports/eval_report.*" in str(upload_step["with"]["path"])

    summary_step = next(s for s in steps if "$GITHUB_STEP_SUMMARY" in str(s.get("run", "")))
    assert summary_step["if"] == "always()"
    assert "reports/eval_report.md" in summary_step["run"]


def test_p2_docs_cover_semantic_layer_and_ai_eval_without_leaks() -> None:
    """Verify AGENTS.md, README.md, and handover.md document P2 artifacts cleanly."""
    agents_text = AGENTS_MD_PATH.read_text(encoding="utf-8")
    readme_text = README_MD_PATH.read_text(encoding="utf-8")
    handover_text = HANDOVER_MD_PATH.read_text(encoding="utf-8")

    _assert_no_secrets_or_project_leaks(agents_text, "AGENTS.md")
    _assert_no_secrets_or_project_leaks(
        readme_text,
        "README.md",
        allow_templated_sa_domain=True,
    )
    _assert_no_secrets_or_project_leaks(handover_text, "handover.md")

    for token in (
        "metricflow_time_spine.sql",
        "semantic_models.yml",
        "metrics.yml",
        "semantic_layer.py",
        "evals/",
        "evals/run_eval.py",
        "eval_live_manual.yml",
        "L0 不可变红线",
        "scripts/pre_review_check.py",
    ):
        assert token in agents_text, f"Missing expected P2 token {token!r} in AGENTS.md"

    for token in (
        "metricflow_time_spine.sql",
        "semantic_models.yml",
        "metrics.yml",
        "semantic_layer.py",
        "get_semantic_metrics",
        "evals/run_eval.py",
        "evals/datasets/liveops_eval_cases.yaml",
        "--mode offline",
        "--mode live",
        "eval_live_manual.yml",
        "ci_lint_and_unit.yml",
        "eval_report.json",
        "eval_report.md",
        "scripts/pre_review_check.py",
    ):
        assert token in readme_text, f"Missing expected P2 token {token!r} in README.md"

    for token in (
        "[已验证]",
        "PR-2D",
        "metricflow_time_spine",
        "prod/manifest.json",
        "MCP",
        "Next Step",
    ):
        assert token in handover_text, f"Missing expected handover token {token!r} in handover.md"


def test_doc_leak_detector_rejects_hardcoded_project_id() -> None:
    """Anti-false-green: doc leak detector rejects hardcoded real GCP Project IDs and SA emails."""
    leaky_doc = "SELECT * FROM `prod-real-game-9988.analytics_marts.fct_daily_kpi_summary`"
    with pytest.raises(AssertionError, match="prod-real-game-9988"):
        _assert_no_secrets_or_project_leaks(leaky_doc, "leaky_doc.md")

    leaky_sa_doc = "--service-account ai-agent-reader@prod-real-game-9988.iam.gserviceaccount.com"
    with pytest.raises(AssertionError, match="prod-real-game-9988"):
        _assert_no_secrets_or_project_leaks(
            leaky_sa_doc,
            "leaky_sa.md",
            allow_templated_sa_domain=True,
        )
