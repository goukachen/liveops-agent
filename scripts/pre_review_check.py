"""Cross-platform, zero-dependency local pre-review gate script.

Runs three deterministic checks in order:
1. Hardcoded GCP Project ID scan across code and config directories (skipping
   VCS, venvs, caches, and example templates).
2. Ruff lint check (`uv run ruff check --output-format=concise`).
3. Pytest unit test suite (`uv run pytest -q --tb=short`).

Usage:
    uv run python scripts/pre_review_check.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_SCAN_DIRS: tuple[str, ...] = (
    "src",
    "ai_demo",
    "mcp_server",
    "dbt_project/models",
    "dbt_project/snapshots",
    "dbt_project/tests",
    "dbt_project/profiles",
    "infra/terraform",
    "infra/scripts",
    "scripts",
    "evals",
    "games",
    ".github",
)

SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".terraform",
        "target",
        "dbt_packages",
        "node_modules",
        "logs",
        "reports",
    }
)

SCAN_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py",
        ".sql",
        ".yml",
        ".yaml",
        ".tf",
        ".tfvars",
        ".sh",
        ".ps1",
        ".toml",
        ".ini",
    }
)

EXAMPLE_FILE_MARKERS: tuple[str, ...] = (
    ".example",
    ".sample",
    ".template",
)

# Safe placeholder/dummy project IDs used in offline tests, templates, or eval harnesses.
ALLOWED_PLACEHOLDER_IDS: frozenset[str] = frozenset(
    {
        "ci-dummy-project",
        "eval-dummy-project",
        "test-project-id",
        "dummy-project-id",
        "your-gcp-project-id",
        "my-gcp-project",
        "my-gcp-proj",
        "my-game-gcp-project",
        "example-project",
        "example-project-id",
        "sample-project-id",
    }
)

_PROJECT_ID_TOKEN = r"([a-z][a-z0-9-]{4,28}[a-z0-9])"

# 1. Explicit assignments, YAML keys, HCL args, and quoted JSON/Python dict keys:
#    project_id = "prod-xyz-123", "project_id": "prod-xyz-123", project = "prod-xyz-123"
_ASSIGNMENT_PROJECT_ID_RE = re.compile(
    rf"""(?i)(?:['"]?(?:gcp_project_id|project_id|gcp_project)['"]?|\bproject)\s*[:=]\s*['"]{_PROJECT_ID_TOKEN}['"]"""
)

# 2. Env/template fallback defaults:
#    os.environ.get("GCP_PROJECT_ID", "prod-xyz-123")
#    os.getenv("GCP_PROJECT_ID") or "prod-xyz-123"
#    env_var("GCP_PROJECT_ID", "prod-xyz-123")
_ENV_FALLBACK_PROJECT_ID_RE = re.compile(
    rf"""(?i)(?:os\.environ\.get|os\.getenv|env_var)\(\s*['"]GCP_PROJECT_ID['"]\s*(?:,\s*|\)\s*or\s*)['"]{_PROJECT_ID_TOKEN}['"]"""
)

# 3. GCP resource path literals: projects/<project-id>/(locations|datasets|topics|secrets)
_RESOURCE_PROJECT_ID_RE = re.compile(
    rf"""(?i)\bprojects/{_PROJECT_ID_TOKEN}/(?:locations|datasets|topics|secrets)\b"""
)

# 4. BigQuery fully-qualified dataset literals: `<project-id>.<dataset>`
_BQ_DATASET_PROJECT_ID_RE = re.compile(
    rf"""`?{_PROJECT_ID_TOKEN}\.(?:raw_game_ops|raw_market|staging|analytics_marts)\b"""
)

# 5. GCS bucket URI literals with platform bucket suffixes:
#    gs://<project-id>-(raw|ai-workspace|dbt-artifacts|tfstate)
_GCS_BUCKET_PROJECT_ID_RE = re.compile(
    rf"""(?i)\bgs://{_PROJECT_ID_TOKEN}-(?:raw|ai-workspace|dbt-artifacts|tfstate)\b"""
)

_ALL_PROJECT_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    _ASSIGNMENT_PROJECT_ID_RE,
    _ENV_FALLBACK_PROJECT_ID_RE,
    _RESOURCE_PROJECT_ID_RE,
    _BQ_DATASET_PROJECT_ID_RE,
    _GCS_BUCKET_PROJECT_ID_RE,
)


@dataclass(frozen=True)
class HardcodedProjectFinding:
    """Single hardcoded GCP Project ID finding with relative path and 1-based line number."""

    rel_path: str
    line_number: int
    matched_value: str
    line_preview: str


@dataclass(frozen=True)
class CheckResult:
    """Outcome of a single pre-review gate check."""

    name: str
    passed: bool
    exit_code: int
    summary: str
    details: tuple[str, ...] = ()


def _is_example_file(path: Path) -> bool:
    name_lower = path.name.lower()
    return any(marker in name_lower for marker in EXAMPLE_FILE_MARKERS)


def _should_skip_line(line: str, suffix: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    if suffix in {".py", ".yml", ".yaml", ".tf", ".tfvars", ".sh", ".ps1", ".toml", ".ini"}:
        if stripped.startswith("#"):
            return True
    if suffix == ".sql" and stripped.startswith("--"):
        return True
    if suffix in {".tf", ".tfvars"} and stripped.startswith("//"):
        return True
    return False


def _get_runtime_forbidden_ids() -> set[str]:
    """Read optional runtime forbidden project IDs from environment without hardcoding them."""
    forbidden: set[str] = set()
    env_project = os.environ.get("GCP_PROJECT_ID", "").strip().lower()
    if env_project and "-" in env_project and env_project not in ALLOWED_PLACEHOLDER_IDS:
        forbidden.add(env_project)

    extra = os.environ.get("PRE_REVIEW_FORBIDDEN_PROJECT_IDS", "")
    for item in extra.split(","):
        cleaned = item.strip().lower()
        if cleaned and cleaned not in ALLOWED_PLACEHOLDER_IDS:
            forbidden.add(cleaned)
    return forbidden


def _iter_scannable_files(
    project_root: Path,
    scan_dirs: Sequence[str] = DEFAULT_SCAN_DIRS,
) -> list[Path]:
    files: list[Path] = []
    for rel_dir in scan_dirs:
        base_dir = project_root / rel_dir
        if not base_dir.is_dir():
            continue
        for current_root, dirnames, filenames in os.walk(base_dir):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIR_NAMES)
            root_path = Path(current_root)
            for filename in sorted(filenames):
                file_path = root_path / filename
                if _is_example_file(file_path):
                    continue
                if file_path.suffix.lower() not in SCAN_EXTENSIONS:
                    continue
                files.append(file_path)
    return files


def scan_hardcoded_gcp_project_ids(
    project_root: Path | None = None,
    scan_dirs: Sequence[str] | None = None,
) -> list[HardcodedProjectFinding]:
    """Scan code and config directories for suspected hardcoded GCP Project IDs."""
    resolved_root = PROJECT_ROOT if project_root is None else project_root
    resolved_dirs = DEFAULT_SCAN_DIRS if scan_dirs is None else scan_dirs
    runtime_forbidden = _get_runtime_forbidden_ids()
    findings: list[HardcodedProjectFinding] = []
    self_path = Path(__file__).resolve()

    for file_path in _iter_scannable_files(resolved_root, scan_dirs=resolved_dirs):
        if file_path.resolve() == self_path:
            continue

        try:
            content = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        rel_path = file_path.relative_to(resolved_root).as_posix()
        suffix = file_path.suffix.lower()

        for line_no, raw_line in enumerate(content.splitlines(), start=1):
            if _should_skip_line(raw_line, suffix):
                continue

            matched_values: list[str] = []

            lowered_line = raw_line.lower()
            for forbidden_id in sorted(runtime_forbidden):
                if forbidden_id in lowered_line:
                    matched_values.append(forbidden_id)

            for pattern in _ALL_PROJECT_ID_PATTERNS:
                for match in pattern.finditer(raw_line):
                    candidate = match.group(1)
                    # Real GCP project IDs contain at least one hyphen and are not
                    # allowlisted offline placeholders.
                    if "-" not in candidate:
                        continue
                    if candidate.lower() in ALLOWED_PLACEHOLDER_IDS:
                        continue
                    matched_values.append(candidate)

            seen_in_line: set[str] = set()
            for value in matched_values:
                if value in seen_in_line:
                    continue
                seen_in_line.add(value)
                findings.append(
                    HardcodedProjectFinding(
                        rel_path=rel_path,
                        line_number=line_no,
                        matched_value=value,
                        line_preview=raw_line.strip()[:120],
                    )
                )

    return findings


def _run_subprocess_check(
    name: str,
    cmd: Sequence[str],
    cwd: Path,
    env: dict[str, str],
) -> CheckResult:
    try:
        completed = subprocess.run(
            list(cmd),
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        return CheckResult(
            name=name,
            passed=False,
            exit_code=1,
            summary=f"command failed to start: {exc}",
        )

    combined_lines = [
        line.rstrip()
        for line in (completed.stdout + "\n" + completed.stderr).splitlines()
        if line.strip()
    ]
    if completed.returncode == 0:
        summary = combined_lines[-1] if combined_lines else "ok"
        return CheckResult(
            name=name,
            passed=True,
            exit_code=0,
            summary=summary,
        )

    tail = tuple(combined_lines[-20:])
    summary = combined_lines[-1] if combined_lines else f"exit_code={completed.returncode}"
    return CheckResult(
        name=name,
        passed=False,
        exit_code=completed.returncode,
        summary=summary,
        details=tail,
    )


def run_all_checks(
    project_root: Path | None = None,
    scan_dirs: Sequence[str] | None = None,
) -> list[CheckResult]:
    """Execute all 3 deterministic pre-review checks in sequence."""
    resolved_root = PROJECT_ROOT if project_root is None else project_root
    resolved_dirs = DEFAULT_SCAN_DIRS if scan_dirs is None else scan_dirs
    results: list[CheckResult] = []

    # 1. Hardcoded GCP Project ID scan
    findings = scan_hardcoded_gcp_project_ids(
        project_root=resolved_root,
        scan_dirs=resolved_dirs,
    )
    if findings:
        details = tuple(f"{f.rel_path}:{f.line_number}: {f.matched_value}" for f in findings)
        results.append(
            CheckResult(
                name="hardcoded_gcp_project_id_scan",
                passed=False,
                exit_code=1,
                summary=f"{len(findings)} suspected hardcoded GCP Project ID(s) found",
                details=details,
            )
        )
    else:
        results.append(
            CheckResult(
                name="hardcoded_gcp_project_id_scan",
                passed=True,
                exit_code=0,
                summary="0 findings",
            )
        )

    env = os.environ.copy()
    env.setdefault("GCP_PROJECT_ID", "ci-dummy-project")

    # 2. Ruff lint check (concise output)
    results.append(
        _run_subprocess_check(
            name="ruff_check",
            cmd=("uv", "run", "ruff", "check", "--output-format=concise"),
            cwd=resolved_root,
            env=env,
        )
    )

    # 3. Pytest unit test suite (short summary)
    results.append(
        _run_subprocess_check(
            name="pytest",
            cmd=("uv", "run", "pytest", "-q", "--tb=short"),
            cwd=resolved_root,
            env=env,
        )
    )

    return results


def format_summary(results: Sequence[CheckResult]) -> str:
    """Format a concise, deterministic PASS/FAIL summary table."""
    lines: list[str] = ["=== Pre-Review Gate Summary ==="]
    for item in results:
        status = "PASS" if item.passed else "FAIL"
        lines.append(f"[{status}] {item.name} (exit_code={item.exit_code}): {item.summary}")
        for detail in item.details:
            lines.append(f"  - {detail}")

    all_passed = all(item.passed for item in results)
    overall = "PASS" if all_passed else "FAIL"
    lines.append(f"OVERALL: {overall} (exit_code={0 if all_passed else 1})")
    return "\n".join(lines)


def main() -> int:
    """Run all pre-review checks, print summary, and return 0 iff all checks pass."""
    results = run_all_checks()
    print(format_summary(results))
    return 0 if all(item.passed for item in results) else 1


if __name__ == "__main__":
    sys.exit(main())
