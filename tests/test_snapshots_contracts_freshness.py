"""Offline pytest tests for PR-1C: SCD Type 2 snapshots, model contracts, and source freshness."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import cleanup_ci_datasets

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DBT_DIR = PROJECT_ROOT / "dbt_project"
DBT_PROJECT_YML_PATH = DBT_DIR / "dbt_project.yml"
PROFILES_YML_PATH = DBT_DIR / "profiles" / "profiles.yml"
SNAPSHOTS_DIR = DBT_DIR / "snapshots"
SNAPSHOTS_SCHEMA_PATH = SNAPSHOTS_DIR / "schema.yml"
SNAP_USERS_PATH = SNAPSHOTS_DIR / "snap_users.sql"
SNAP_CS_TICKETS_PATH = SNAPSHOTS_DIR / "snap_cs_tickets.sql"
SOURCES_YML_PATH = DBT_DIR / "models" / "staging" / "sources.yml"
MARTS_SCHEMA_PATH = DBT_DIR / "models" / "marts" / "schema.yml"
MART_AI_CHURN_SQL_PATH = DBT_DIR / "models" / "marts" / "mart_ai_player_churn_context.sql"
FCT_KPI_SQL_PATH = DBT_DIR / "models" / "marts" / "fct_daily_kpi_summary.sql"

CONTRACTED_MART_MODELS = (
    "dim_games",
    "dim_fx_rates",
    "fct_daily_kpi_summary",
    "fct_game_events",
    "mart_ai_player_churn_context",
    "fct_jp_appstore_daily_ranking",
)
VALID_BIGQUERY_CONTRACT_TYPES = frozenset(
    {"string", "date", "datetime", "int64", "numeric", "bool", "json"}
)
FORBIDDEN_PII_COLUMNS = frozenset(
    {"username", "email", "user_email", "phone", "phone_number", "ip_address", "card_number"}
)


def _load_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _extract_test_names(tests_cfg: list[Any] | None) -> set[str]:
    names: set[str] = set()
    for item in tests_cfg or []:
        if isinstance(item, str):
            names.add(item)
        elif isinstance(item, dict):
            names.update(item.keys())
    return names


def _extract_accepted_values(tests_cfg: list[Any] | None) -> list[str]:
    for item in tests_cfg or []:
        if isinstance(item, dict) and "accepted_values" in item:
            cfg = item["accepted_values"]
            if isinstance(cfg, dict):
                if "arguments" in cfg and isinstance(cfg["arguments"], dict):
                    return list(cfg["arguments"].get("values", []))
                if "values" in cfg:
                    return list(cfg["values"])
    return []


def test_snapshot_sql_definitions_and_schema_yml() -> None:
    """Verify SCD Type 2 snapshot SQL files, check strategy, no SELECT *, and schema tests."""
    project_cfg = _load_yaml(DBT_PROJECT_YML_PATH)
    snap_cfg = project_cfg["snapshots"]["chrono_quest"]
    assert snap_cfg["+schema"] == "{{ 'staging' if target.name == 'prod' else 'snapshots' }}"

    snapshot_specs = {
        "snap_users": {
            "path": SNAP_USERS_PATH,
            "unique_key": "user_id",
            "check_cols": ["platform", "country", "is_test_account"],
            "ref": "stg_users",
            "cols": (
                "game_id",
                "user_id",
                "username",
                "platform",
                "country",
                "is_test_account",
                "created_at_jst",
            ),
        },
        "snap_cs_tickets": {
            "path": SNAP_CS_TICKETS_PATH,
            "unique_key": "ticket_id",
            "check_cols": ["ticket_category", "ticket_status", "ticket_message"],
            "ref": "stg_cs_tickets",
            "cols": (
                "game_id",
                "ticket_id",
                "user_id",
                "ticket_category",
                "ticket_status",
                "ticket_message",
                "created_at_jst",
            ),
        },
    }

    for snap_name, spec in snapshot_specs.items():
        path = spec["path"]
        assert path.is_file(), f"Missing snapshot file: {path}"
        sql = path.read_text(encoding="utf-8")
        sql_lower = sql.lower()
        assert f"{{% snapshot {snap_name} %}}" in sql_lower
        assert "{% endsnapshot %}" in sql_lower
        assert not re.search(r"\bselect\s+\*", sql_lower), f"{snap_name} must not use SELECT *"
        assert "strategy = 'check'" in sql_lower
        assert f"unique_key = '{spec['unique_key']}'" in sql_lower
        for col in spec["check_cols"]:
            assert f"'{col}'" in sql_lower
        assert f"ref('{spec['ref']}')" in sql_lower
        assert 'var("game_id", "chrono_quest")' in sql_lower
        assert "as game_id" in sql_lower
        for col in spec["cols"]:
            assert col in sql_lower

    assert SNAPSHOTS_SCHEMA_PATH.is_file(), f"Missing {SNAPSHOTS_SCHEMA_PATH}"
    snap_schema = _load_yaml(SNAPSHOTS_SCHEMA_PATH)
    snaps_by_name = {s["name"]: s for s in snap_schema["snapshots"]}
    assert set(snaps_by_name.keys()) == {"snap_users", "snap_cs_tickets"}

    for snap_name in ("snap_users", "snap_cs_tickets"):
        snap_def = snaps_by_name[snap_name]
        assert str(snap_def.get("description", "")).strip() != ""
        cols_by_name = {c["name"]: c for c in snap_def["columns"]}
        assert {"unique", "not_null"}.issubset(
            _extract_test_names(cols_by_name["dbt_scd_id"].get("tests"))
        )
        assert "not_null" in _extract_test_names(cols_by_name["game_id"].get("tests"))

    users_cols = {c["name"]: c for c in snaps_by_name["snap_users"]["columns"]}
    assert _extract_accepted_values(users_cols["platform"].get("tests")) == [
        "iOS",
        "Android",
        "PC",
    ]

    tickets_cols = {c["name"]: c for c in snaps_by_name["snap_cs_tickets"]["columns"]}
    assert _extract_accepted_values(tickets_cols["ticket_category"].get("tests")) == [
        "bug_report",
        "billing",
        "account",
    ]
    assert _extract_accepted_values(tickets_cols["ticket_status"].get("tests")) == [
        "open",
        "in_progress",
        "resolved",
        "closed",
    ]


def test_sources_yml_freshness_and_loaded_at_field() -> None:
    """Verify sources.yml defines dbt 1.12 freshness SLAs and loaded_at_field on all 5 tables."""
    sources_cfg = _load_yaml(SOURCES_YML_PATH)
    sources_by_name = {s["name"]: s for s in sources_cfg["sources"]}

    raw_market = sources_by_name["raw_market"]
    assert raw_market["config"]["freshness"] == {
        "warn_after": {"count": 36, "period": "hour"},
        "error_after": {"count": 72, "period": "hour"},
    }
    market_tables = {t["name"]: t for t in raw_market["tables"]}
    assert market_tables["jp_appstore_daily_ranking"]["config"]["loaded_at_field"] == (
        "ingested_at_utc"
    )

    raw_game_ops = sources_by_name["raw_game_ops"]
    assert raw_game_ops["config"]["freshness"] == {
        "warn_after": {"count": 24, "period": "hour"},
        "error_after": {"count": 72, "period": "hour"},
    }
    expected_game_ops_loaded_at = {
        "raw_users": "created_at_utc",
        "raw_events": "event_timestamp_utc",
        "raw_payments": "paid_at_utc",
        "raw_cs_tickets": "created_at_utc",
    }
    ops_tables = {t["name"]: t for t in raw_game_ops["tables"]}
    assert set(ops_tables.keys()) == set(expected_game_ops_loaded_at.keys())
    for table_name, expected_field in expected_game_ops_loaded_at.items():
        assert ops_tables[table_name]["config"]["loaded_at_field"] == expected_field


def _extract_final_select_columns(sql_text: str) -> list[str]:
    """Extract ordered output column names from the final SELECT ... FROM clause."""
    cleaned = re.sub(r"--[^\r\n]*", "", sql_text)
    select_matches = list(re.finditer(r"(?i)\bselect\b", cleaned))
    assert select_matches, "Expected at least one SELECT clause in model SQL"
    last_select = select_matches[-1]
    tail = cleaned[last_select.end() :]

    depth = 0
    in_single_quote = False
    expr_chars: list[str] = []
    expressions: list[str] = []
    idx = 0
    while idx < len(tail):
        ch = tail[idx]
        if ch == "'" and (idx == 0 or tail[idx - 1] != "\\"):
            in_single_quote = not in_single_quote
            expr_chars.append(ch)
        elif not in_single_quote:
            if ch == "(":
                depth += 1
                expr_chars.append(ch)
            elif ch == ")":
                depth -= 1
                expr_chars.append(ch)
            elif depth == 0 and ch == ",":
                expressions.append("".join(expr_chars).strip())
                expr_chars = []
            elif depth == 0 and re.match(r"(?i)\bfrom\b", tail[idx:]):
                expressions.append("".join(expr_chars).strip())
                break
            else:
                expr_chars.append(ch)
        else:
            expr_chars.append(ch)
        idx += 1

    cols: list[str] = []
    for expr in expressions:
        alias_match = re.search(r"(?i)\bas\s+([a-z_][a-z0-9_]*)\s*$", expr)
        if alias_match:
            cols.append(alias_match.group(1).lower())
        else:
            ident_match = re.search(r"(?:[a-z_][a-z0-9_]*\.)?([a-z_][a-z0-9_]*)\s*$", expr)
            assert ident_match, f"Could not determine column name from expression: {expr!r}"
            cols.append(ident_match.group(1).lower())
    return cols


def test_marts_contracts_data_types_bilingual_and_zero_pii() -> None:
    """Verify enforced contracts, valid BigQuery data_types, bilingual docs, and zero PII."""
    marts_schema = _load_yaml(MARTS_SCHEMA_PATH)
    models_by_name = {m["name"]: m for m in marts_schema["models"]}

    assert set(CONTRACTED_MART_MODELS).issubset(set(models_by_name.keys()))

    for model_name in CONTRACTED_MART_MODELS:
        model_def = models_by_name[model_name]
        assert model_def.get("config", {}).get("contract", {}).get("enforced") is True, (
            f"{model_name} must enable config.contract.enforced: true"
        )
        model_desc = model_def.get("description", "")
        assert "[JA]" in model_desc and "[EN]" in model_desc, (
            f"{model_name} missing bilingual [JA]/[EN] description"
        )

        columns = model_def.get("columns", [])
        assert len(columns) > 0
        for col in columns:
            col_name = col["name"]
            col_desc = col.get("description", "")
            assert "[JA]" in col_desc and "[EN]" in col_desc, (
                f"{model_name}.{col_name} missing bilingual [JA]/[EN] description"
            )
            data_type = col.get("data_type")
            assert data_type in VALID_BIGQUERY_CONTRACT_TYPES, (
                f"{model_name}.{col_name} has invalid/missing BigQuery data_type: {data_type!r}"
            )

        sql_path = DBT_DIR / "models" / "marts" / f"{model_name}.sql"
        sql_cols = _extract_final_select_columns(sql_path.read_text(encoding="utf-8"))
        yaml_cols = [col["name"] for col in columns]
        assert sql_cols == yaml_cols, (
            f"Contract column mismatch for {model_name}: SQL={sql_cols} vs YAML={yaml_cols}"
        )

    ai_churn_def = models_by_name["mart_ai_player_churn_context"]
    ai_cols = {c["name"]: c for c in ai_churn_def["columns"]}
    assert "game_id" in ai_cols
    assert ai_cols["game_id"]["data_type"] == "string"
    assert "not_null" in _extract_test_names(ai_cols["game_id"].get("tests"))
    assert FORBIDDEN_PII_COLUMNS.isdisjoint(set(ai_cols.keys()))

    ai_sql = MART_AI_CHURN_SQL_PATH.read_text(encoding="utf-8")
    ai_sql_no_comments = re.sub(r"--[^\r\n]*", "", ai_sql).lower()
    assert not re.search(r"\bselect\s+\*", ai_sql_no_comments)
    assert 'var("game_id", "chrono_quest")' in ai_sql_no_comments
    assert "as game_id" in ai_sql_no_comments
    for pii_col in FORBIDDEN_PII_COLUMNS:
        assert not re.search(rf"\b{re.escape(pii_col)}\b", ai_sql_no_comments), (
            f"Forbidden PII identifier {pii_col!r} found in mart_ai_player_churn_context.sql"
        )

    kpi_sql = FCT_KPI_SQL_PATH.read_text(encoding="utf-8").lower()
    assert "as numeric" in kpi_sql
    assert re.search(
        r"cast\(\s*round\(\s*safe_divide\([\s\S]*?\),\s*2\s*\)\s+as\s+numeric\s*\)\s+as\s+arppu_jpy",
        kpi_sql,
    )


@pytest.mark.parametrize(
    ("target_name", "expected_snapshot_schema"),
    [
        ("dev", "dev_local_snapshots"),
        ("ci", "ci_pr_0_snapshots"),
        ("prod", "staging"),
    ],
)
def test_dbt_parse_snapshots_contracts_freshness_across_targets(
    tmp_path: Path,
    target_name: str,
    expected_snapshot_schema: str,
) -> None:
    """Run offline dbt parse for dev/ci/prod and verify snapshots, contracts, and freshness."""
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    shutil.copy2(PROFILES_YML_PATH, profiles_dir / "profiles.yml")
    target_dir = tmp_path / "target"
    logs_dir = tmp_path / "logs"

    env = dict(os.environ)
    env["GCP_PROJECT_ID"] = "ci-dummy-project"
    env.pop("DBT_USER", None)
    env.pop("DBT_PR_NUMBER", None)

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "dbt.cli.main",
            "parse",
            "--profiles-dir",
            str(profiles_dir),
            "--project-dir",
            str(DBT_DIR),
            "--target-path",
            str(target_dir),
            "--log-path",
            str(logs_dir),
            "--target",
            target_name,
            "--no-partial-parse",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    combined_output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0, f"dbt parse failed ({target_name}):\n{combined_output}"
    assert "Deprecation" not in combined_output, (
        f"Unexpected dbt deprecation warning ({target_name}):\n{combined_output}"
    )

    manifest = json.loads((target_dir / "manifest.json").read_text(encoding="utf-8"))
    nodes = manifest["nodes"]

    for snap_name in ("snap_users", "snap_cs_tickets"):
        snap_node = nodes[f"snapshot.chrono_quest.{snap_name}"]
        assert snap_node["schema"] == expected_snapshot_schema
        assert snap_node["config"]["strategy"] == "check"
        if target_name == "ci":
            assert cleanup_ci_datasets.is_safe_ci_dataset(snap_node["schema"])

    for model_name in CONTRACTED_MART_MODELS:
        model_node = nodes[f"model.chrono_quest.{model_name}"]
        assert model_node["config"]["contract"]["enforced"] is True
        assert all(col.get("data_type") for col in model_node["columns"].values())
        if model_node["config"]["materialized"] == "incremental":
            assert model_node["config"]["on_schema_change"] == "fail"

    sources = manifest["sources"]
    assert (
        sources["source.chrono_quest.raw_market.jp_appstore_daily_ranking"]["loaded_at_field"]
        == "ingested_at_utc"
    )
    assert sources["source.chrono_quest.raw_market.jp_appstore_daily_ranking"]["freshness"] == {
        "warn_after": {"count": 36, "period": "hour"},
        "error_after": {"count": 72, "period": "hour"},
        "filter": None,
    }
    expected_ops_fields = {
        "raw_users": "created_at_utc",
        "raw_events": "event_timestamp_utc",
        "raw_payments": "paid_at_utc",
        "raw_cs_tickets": "created_at_utc",
    }
    for tbl, loaded_field in expected_ops_fields.items():
        src_node = sources[f"source.chrono_quest.raw_game_ops.{tbl}"]
        assert src_node["loaded_at_field"] == loaded_field
        assert src_node["freshness"] == {
            "warn_after": {"count": 24, "period": "hour"},
            "error_after": {"count": 72, "period": "hour"},
            "filter": None,
        }
