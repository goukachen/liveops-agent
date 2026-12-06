"""Offline unit tests for PR-2A dbt Semantic Layer and lightweight semantic catalog loader."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest
import yaml

import ai_demo.semantic_layer as semantic_layer

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DBT_DIR = PROJECT_ROOT / "dbt_project"
PROFILES_YML_PATH = DBT_DIR / "profiles" / "profiles.yml"
MARTS_DIR = DBT_DIR / "models" / "marts"
MARTS_SCHEMA_PATH = MARTS_DIR / "schema.yml"
TIME_SPINE_SQL_PATH = MARTS_DIR / "metricflow_time_spine.sql"
SEMANTIC_MODELS_YML_PATH = MARTS_DIR / "semantic_models.yml"
METRICS_YML_PATH = MARTS_DIR / "metrics.yml"

EXPECTED_SEMANTIC_MODELS = (
    "daily_kpi_metrics",
    "game_events_metrics",
    "player_churn_metrics",
)

EXPECTED_CORE_METRICS: dict[str, tuple[str, str]] = {
    "dau": ("simple", "fct_daily_kpi_summary"),
    "paying_users": ("simple", "fct_daily_kpi_summary"),
    "total_revenue_jpy": ("simple", "fct_daily_kpi_summary"),
    "arppu_jpy": ("ratio", "fct_daily_kpi_summary"),
    "payer_conversion_rate": ("ratio", "fct_daily_kpi_summary"),
    "stage_fail_rate": ("ratio", "fct_game_events"),
    "high_risk_churn_players": ("simple", "mart_ai_player_churn_context"),
    "avg_ltv_jpy": ("ratio", "mart_ai_player_churn_context"),
}

SUPPORTING_MEASURE_PROXY_METRICS = (
    "stage_fail_events",
    "stage_attempt_events",
    "player_count",
    "cumulative_ltv_jpy",
)

FORBIDDEN_PII_TOKENS = frozenset(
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


def _assert_no_pii_tokens(raw_text: str, source_label: str) -> None:
    lowered = raw_text.lower()
    for pii_token in FORBIDDEN_PII_TOKENS:
        assert not re.search(rf"\b{re.escape(pii_token)}\b", lowered), (
            f"Forbidden PII identifier {pii_token!r} found in {source_label}"
        )


def test_metricflow_time_spine_sql_and_schema_governance() -> None:
    """Validate metricflow_time_spine.sql has no SELECT * and schema.yml meets contracts."""
    assert TIME_SPINE_SQL_PATH.is_file(), f"Missing {TIME_SPINE_SQL_PATH}"
    sql_text = TIME_SPINE_SQL_PATH.read_text(encoding="utf-8")
    sql_lower = re.sub(r"--[^\r\n]*", "", sql_text).lower()

    assert not re.search(r"\bselect\s+\*", sql_lower)
    assert "materialized = 'table'" in sql_lower
    assert "'field': 'date_day'" in sql_lower
    assert "'data_type': 'date'" in sql_lower
    assert "'granularity': 'day'" in sql_lower
    assert "generate_date_array(" in sql_lower
    assert "date('2020-01-01')" in sql_lower
    assert "date('2027-12-31')" in sql_lower
    assert "current_date('asia/tokyo')" in sql_lower
    assert "cast(date_day as date) as date_day" in sql_lower

    marts_schema = _load_yaml(MARTS_SCHEMA_PATH)
    models_by_name = {m["name"]: m for m in marts_schema["models"]}
    assert "metricflow_time_spine" in models_by_name

    ts_model = models_by_name["metricflow_time_spine"]
    assert ts_model.get("config", {}).get("contract", {}).get("enforced") is True
    assert ts_model.get("time_spine") == {"standard_granularity_column": "date_day"}

    model_desc = ts_model.get("description", "")
    assert "[JA]" in model_desc and "[EN]" in model_desc

    cols = {c["name"]: c for c in ts_model.get("columns", [])}
    assert set(cols.keys()) == {"date_day"}
    date_col = cols["date_day"]
    assert date_col.get("data_type") == "date"
    assert date_col.get("granularity") == "day"
    col_desc = date_col.get("description", "")
    assert "[JA]" in col_desc and "[EN]" in col_desc
    assert {"unique", "not_null"}.issubset(_extract_test_names(date_col.get("tests")))


def test_semantic_models_and_metrics_yaml_governance_bilingual_and_zero_pii() -> None:
    """Verify semantic_models.yml and metrics.yml bilingual docs, upstream refs, and zero PII."""
    assert SEMANTIC_MODELS_YML_PATH.is_file(), f"Missing {SEMANTIC_MODELS_YML_PATH}"
    assert METRICS_YML_PATH.is_file(), f"Missing {METRICS_YML_PATH}"

    sm_raw = SEMANTIC_MODELS_YML_PATH.read_text(encoding="utf-8")
    metrics_raw = METRICS_YML_PATH.read_text(encoding="utf-8")
    _assert_no_pii_tokens(sm_raw, "semantic_models.yml")
    _assert_no_pii_tokens(metrics_raw, "metrics.yml")

    sm_doc = yaml.safe_load(sm_raw)
    semantic_models = sm_doc["semantic_models"]
    assert [sm["name"] for sm in semantic_models] == list(EXPECTED_SEMANTIC_MODELS)

    for sm in semantic_models:
        sm_name = sm["name"]
        sm_desc = sm.get("description", "")
        assert "[JA]" in sm_desc and "[EN]" in sm_desc, (
            f"Semantic model {sm_name} missing [JA]/[EN] description"
        )
        ref_match = re.search(r"""ref\(\s*['"]([A-Za-z0-9_]+)['"]\s*\)""", sm["model"])
        assert ref_match, f"Semantic model {sm_name} must reference an upstream dbt model via ref()"
        upstream_model = ref_match.group(1)
        assert (MARTS_DIR / f"{upstream_model}.sql").is_file(), (
            f"Semantic model {sm_name} references missing marts SQL model {upstream_model}"
        )

        for section in ("entities", "dimensions", "measures"):
            for item in sm.get(section, []):
                item_desc = item.get("description", "")
                assert "[JA]" in item_desc and "[EN]" in item_desc, (
                    f"{sm_name}.{section}.{item['name']} missing [JA]/[EN] description"
                )
                if section == "dimensions" and item.get("type") == "time":
                    assert item.get("type_params", {}).get("time_granularity") == "day"

    metrics_doc = yaml.safe_load(metrics_raw)
    metrics_list = metrics_doc["metrics"]
    assert [m["name"] for m in metrics_list] == list(EXPECTED_CORE_METRICS.keys())

    for metric in metrics_list:
        m_name = metric["name"]
        expected_type, expected_source = EXPECTED_CORE_METRICS[m_name]
        assert metric["type"] == expected_type

        m_desc = metric.get("description", "")
        assert "[JA]" in m_desc and "[EN]" in m_desc, (
            f"Metric {m_name} missing [JA]/[EN] description"
        )

        meta = metric.get("config", {}).get("meta", {})
        assert meta.get("source_model") == expected_source
        assert (MARTS_DIR / f"{expected_source}.sql").is_file()
        assert str(meta.get("canonical_sql") or "").strip() != ""
        assert str(meta.get("unit") or "").strip() != ""
        assert isinstance(meta.get("aliases"), list) and len(meta["aliases"]) >= 1

    metrics_by_name = {m["name"]: m for m in metrics_list}
    assert metrics_by_name["arppu_jpy"]["type_params"] == {
        "numerator": "total_revenue_jpy",
        "denominator": "paying_users",
    }
    assert metrics_by_name["payer_conversion_rate"]["type_params"] == {
        "numerator": "paying_users",
        "denominator": "dau",
    }
    assert metrics_by_name["stage_fail_rate"]["type_params"] == {
        "numerator": "stage_fail_events",
        "denominator": "stage_attempt_events",
    }
    assert metrics_by_name["avg_ltv_jpy"]["type_params"] == {
        "numerator": "cumulative_ltv_jpy",
        "denominator": "player_count",
    }


@pytest.mark.parametrize(
    ("target_name", "expected_marts_schema"),
    [
        ("dev", "dev_local_analytics_marts"),
        ("ci", "ci_pr_0_analytics_marts"),
        ("prod", "analytics_marts"),
    ],
)
def test_dbt_parse_registers_semantic_layer_across_targets_without_deprecations(
    tmp_path: Path,
    target_name: str,
    expected_marts_schema: str,
) -> None:
    """Run offline dbt parse for dev/ci/prod and verify semantic manifest registration."""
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

    ts_node = manifest["nodes"]["model.chrono_quest.metricflow_time_spine"]
    assert ts_node["schema"] == expected_marts_schema
    assert ts_node["config"]["materialized"] == "table"
    assert ts_node["config"]["contract"]["enforced"] is True
    assert ts_node["config"]["partition_by"] == {
        "field": "date_day",
        "data_type": "date",
        "granularity": "day",
    }
    assert ts_node["time_spine"]["standard_granularity_column"] == "date_day"
    assert ts_node["columns"]["date_day"]["data_type"] == "date"
    assert ts_node["columns"]["date_day"]["granularity"] == "day"

    manifest_sms = manifest["semantic_models"]
    expected_sm_ids = {f"semantic_model.chrono_quest.{name}" for name in EXPECTED_SEMANTIC_MODELS}
    assert set(manifest_sms.keys()) == expected_sm_ids

    manifest_metrics = manifest["metrics"]
    expected_core_ids = {f"metric.chrono_quest.{name}" for name in EXPECTED_CORE_METRICS}
    expected_proxy_ids = {
        f"metric.chrono_quest.{name}" for name in SUPPORTING_MEASURE_PROXY_METRICS
    }
    assert expected_core_ids.issubset(set(manifest_metrics.keys()))
    assert set(manifest_metrics.keys()) == expected_core_ids | expected_proxy_ids

    for metric_name, (expected_type, expected_source) in EXPECTED_CORE_METRICS.items():
        m_node = manifest_metrics[f"metric.chrono_quest.{metric_name}"]
        assert m_node["type"] == expected_type
        assert m_node["meta"]["source_model"] == expected_source
        assert "[JA]" in m_node["description"] and "[EN]" in m_node["description"]

    semantic_manifest_path = target_dir / "semantic_manifest.json"
    assert semantic_manifest_path.is_file()
    semantic_manifest = json.loads(semantic_manifest_path.read_text(encoding="utf-8"))
    time_spines = semantic_manifest["project_configuration"]["time_spines"]
    assert any(
        ts["node_relation"]["alias"] == "metricflow_time_spine"
        and ts["primary_column"]["name"] == "date_day"
        and ts["primary_column"]["time_granularity"] == "day"
        for ts in time_spines
    )


def test_load_semantic_catalog_structure_immutability_and_error_handling(tmp_path: Path) -> None:
    """Verify load_semantic_catalog links models/metrics, enforces immutability, and validates."""
    catalog = semantic_layer.load_semantic_catalog()
    assert isinstance(catalog, semantic_layer.SemanticCatalog)
    assert len(catalog.metrics) == 8
    assert set(catalog.semantic_models.keys()) == set(EXPECTED_SEMANTIC_MODELS)

    metric_by_name = {m.name: m for m in catalog.metrics}
    assert list(metric_by_name.keys()) == list(EXPECTED_CORE_METRICS.keys())

    arppu = metric_by_name["arppu_jpy"]
    assert isinstance(arppu, semantic_layer.SemanticMetric)
    assert arppu.metric_type == "ratio"
    assert arppu.source_model == "fct_daily_kpi_summary"
    assert arppu.unit == "JPY"
    assert arppu.dimensions == ("metric_date_jst", "game_id")
    assert "SAFE_DIVIDE" in arppu.canonical_sql
    assert "ARPPU" in arppu.aliases

    stage_fail = metric_by_name["stage_fail_rate"]
    assert stage_fail.source_model == "fct_game_events"
    assert stage_fail.dimensions == ("event_date_jst", "game_id", "event_type", "stage_id")

    avg_ltv = metric_by_name["avg_ltv_jpy"]
    assert avg_ltv.source_model == "mart_ai_player_churn_context"
    assert avg_ltv.dimensions == (
        "created_date_jst",
        "game_id",
        "platform",
        "country",
        "churn_risk_level",
    )

    with pytest.raises(FrozenInstanceError):
        arppu.unit = "USD"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        catalog.metrics = ()  # type: ignore[misc]

    # Missing directory / files raise FileNotFoundError
    with pytest.raises(FileNotFoundError):
        semantic_layer.load_semantic_catalog(tmp_path / "does_not_exist")

    partial_dir = tmp_path / "partial_marts"
    partial_dir.mkdir()
    (partial_dir / "semantic_models.yml").write_text(
        SEMANTIC_MODELS_YML_PATH.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    with pytest.raises(FileNotFoundError):
        semantic_layer.load_semantic_catalog(partial_dir)

    # Empty metrics.yml raises ValueError
    (partial_dir / "metrics.yml").write_text("   \n", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        semantic_layer.load_semantic_catalog(partial_dir)


def test_lookup_metric_multilingual_keywords_and_empty_query() -> None:
    """Verify lookup_metric supports empty queries and CN/JA/EN keyword matching."""
    catalog = semantic_layer.load_semantic_catalog()

    all_metrics = semantic_layer.lookup_metric("", catalog=catalog)
    assert len(all_metrics) == 8
    assert [m.name for m in semantic_layer.lookup_metric("   ", catalog=catalog)] == [
        m.name for m in catalog.metrics
    ]

    arppu_hits = semantic_layer.lookup_metric("ARPPU", catalog=catalog)
    assert arppu_hits and arppu_hits[0].name == "arppu_jpy"

    jp_paying_hits = semantic_layer.lookup_metric("課金", catalog=catalog)
    jp_names = {m.name for m in jp_paying_hits}
    assert {"paying_users", "arppu_jpy", "payer_conversion_rate"}.issubset(jp_names)

    cn_churn_hits = semantic_layer.lookup_metric("流失", catalog=catalog)
    assert cn_churn_hits and cn_churn_hits[0].name == "high_risk_churn_players"

    stage_hits = semantic_layer.lookup_metric("stage_fail", catalog=catalog)
    assert stage_hits and stage_hits[0].name == "stage_fail_rate"

    assert semantic_layer.lookup_metric("completely_unknown_metric_xyz", catalog=catalog) == []


def test_format_semantic_metrics_for_prompt_full_and_filtered() -> None:
    """Verify Markdown prompt table includes source table, BigQuery SQL, dimensions, and docs."""
    catalog = semantic_layer.load_semantic_catalog()

    full_md = semantic_layer.format_semantic_metrics_for_prompt(catalog)
    assert "### Governed Semantic Layer Metrics (`analytics_marts`)" in full_md
    for metric_name, (_, source_model) in EXPECTED_CORE_METRICS.items():
        assert f"`{metric_name}`" in full_md
        assert f"`analytics_marts.{source_model}`" in full_md
    assert "ROUND(SAFE_DIVIDE(SUM(total_revenue_jpy), NULLIF(SUM(paying_users), 0)), 2)" in full_md
    assert "`metric_date_jst`" in full_md
    assert "`stage_id`" in full_md
    assert "`churn_risk_level`" in full_md

    subset_md = semantic_layer.format_semantic_metrics_for_prompt(
        catalog,
        metric_names=["arppu_jpy", "stage_fail_rate"],
    )
    assert "`arppu_jpy`" in subset_md
    assert "`stage_fail_rate`" in subset_md
    assert "`dau`" not in subset_md
    assert subset_md.index("`arppu_jpy`") < subset_md.index("`stage_fail_rate`")

    empty_md = semantic_layer.format_semantic_metrics_for_prompt(
        catalog,
        metric_names=["does_not_exist"],
    )
    assert "No matching governed semantic metrics found" in empty_md
