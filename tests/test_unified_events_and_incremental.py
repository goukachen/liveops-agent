"""Offline pytest unit tests for PR-1B unified events and incremental materializations."""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import jinja2
import pytest
import yaml

from scripts import cleanup_ci_datasets

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DBT_DIR = PROJECT_ROOT / "dbt_project"
DBT_PROJECT_YML_PATH = DBT_DIR / "dbt_project.yml"
PROFILES_YML_PATH = DBT_DIR / "profiles" / "profiles.yml"
STG_EVENTS_SQL_PATH = DBT_DIR / "models" / "staging" / "stg_events.sql"
STAGING_SCHEMA_PATH = DBT_DIR / "models" / "staging" / "schema.yml"
INT_USER_DAILY_SQL_PATH = DBT_DIR / "models" / "intermediate" / "int_user_daily_summary.sql"
INT_SCHEMA_PATH = DBT_DIR / "models" / "intermediate" / "schema.yml"
FCT_GAME_EVENTS_SQL_PATH = DBT_DIR / "models" / "marts" / "fct_game_events.sql"
FCT_DAILY_KPI_SQL_PATH = DBT_DIR / "models" / "marts" / "fct_daily_kpi_summary.sql"
MARTS_SCHEMA_PATH = DBT_DIR / "models" / "marts" / "schema.yml"

JST = datetime.timezone(datetime.timedelta(hours=9))
UTC = datetime.UTC
EVENT_TYPES = ["login", "stage_clear", "stage_fail"]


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


def _render_dbt_sql(
    raw_code: str,
    *,
    project_vars: dict[str, Any],
    is_incremental_mode: bool,
    target_database: str,
    target_schema: str,
    model_name: str,
) -> str:
    """Render dbt Jinja SQL offline to inspect compiled SQL and var() expansion."""
    env = jinja2.Environment()

    def _config(**_kwargs: Any) -> str:
        return ""

    def _var(name: str, default: Any = None) -> Any:
        return project_vars.get(name, default)

    def _ref(ref_name: str, v: int | None = None) -> str:
        del v
        return f"`{target_database}`.`{target_schema}`.`{ref_name}`"

    def _source(source_name: str, table_name: str) -> str:
        return f"`{target_database}`.`{source_name}`.`{table_name}`"

    class _Relation:
        def __init__(self, database: str, schema: str, table: str) -> None:
            self.database = database
            self.schema = schema
            self.table = table
            self.identifier = table

        def __str__(self) -> str:
            return f"`{self.database}`.`{self.schema}`.`{self.identifier}`"

    this_relation = _Relation(target_database, target_schema, model_name)
    rendered = env.from_string(raw_code).render(
        config=_config,
        var=_var,
        ref=_ref,
        source=_source,
        is_incremental=lambda: is_incremental_mode,
        this=this_relation,
    )
    return rendered


# ---------------------------------------------------------------------------
# 1. dbt_project.yml & SQL governance checks
# ---------------------------------------------------------------------------


def test_dbt_project_vars_and_intermediate_schema_config() -> None:
    """dbt_project.yml must define default vars and route intermediate models to staging."""
    cfg = _load_yaml(DBT_PROJECT_YML_PATH)

    assert cfg["vars"]["game_id"] == "chrono_quest"
    assert cfg["vars"]["incremental_lookback_days"] == 3

    intermediate_cfg = cfg["models"]["chrono_quest"]["intermediate"]
    assert intermediate_cfg["+schema"] == "staging"
    assert intermediate_cfg["+materialized"] == "ephemeral"


def test_sql_models_governance_incremental_and_no_hardcoded_game_leak() -> None:
    """Verify no SELECT *, incremental configs, 3-day lookback, and parameterized game_id."""
    sql_files = {
        "stg_events": STG_EVENTS_SQL_PATH,
        "fct_game_events": FCT_GAME_EVENTS_SQL_PATH,
        "int_user_daily_summary": INT_USER_DAILY_SQL_PATH,
        "fct_daily_kpi_summary": FCT_DAILY_KPI_SQL_PATH,
    }

    for name, path in sql_files.items():
        assert path.is_file(), f"Missing SQL model: {path}"
        sql = path.read_text(encoding="utf-8")
        sql_lower = sql.lower()
        assert not re.search(r"\bselect\s+\*", sql_lower), f"{name} must not use SELECT *"

        # game_id default must only appear as the fallback inside var("game_id", ...)
        stripped_var = re.sub(
            r"""var\(\s*['"]game_id['"]\s*,\s*['"]chrono_quest['"]\s*\)""",
            "var('game_id')",
            sql_lower,
        )
        assert "chrono_quest" not in stripped_var, (
            f"{name} contains hardcoded 'chrono_quest' outside var('game_id', ...)"
        )

    # stg_events.sql checks
    stg_sql = STG_EVENTS_SQL_PATH.read_text(encoding="utf-8").lower()
    assert "materialized = 'view'" in stg_sql
    assert 'var("game_id", "chrono_quest")' in stg_sql
    assert "as game_id" in stg_sql
    assert "to_json(struct(stage_id, duration_sec)) as event_params" in stg_sql
    assert "date(datetime(event_timestamp_utc, 'asia/tokyo')) as event_date_jst" in stg_sql
    assert "datetime(event_timestamp_utc, 'asia/tokyo') as event_timestamp_jst" in stg_sql
    for col in ("event_id", "user_id", "event_type", "stage_id", "duration_sec"):
        assert col in stg_sql

    # fct_game_events.sql checks
    fct_events_sql = FCT_GAME_EVENTS_SQL_PATH.read_text(encoding="utf-8").lower()
    assert "materialized = 'incremental'" in fct_events_sql
    assert "incremental_strategy = 'insert_overwrite'" in fct_events_sql
    assert "'field': 'event_date_jst'" in fct_events_sql
    assert "cluster_by = ['game_id', 'event_type', 'user_id']" in fct_events_sql
    assert "ref('stg_events')" in fct_events_sql
    assert "ref('stg_users')" in fct_events_sql
    assert "exists (" in fct_events_sql
    assert "is_incremental()" in fct_events_sql
    assert "var('incremental_lookback_days', 3)" in fct_events_sql
    for col in (
        "game_id",
        "event_id",
        "user_id",
        "event_type",
        "stage_id",
        "duration_sec",
        "event_params",
        "event_date_jst",
        "event_timestamp_jst",
    ):
        assert col in fct_events_sql

    # int_user_daily_summary.sql checks
    int_sql = INT_USER_DAILY_SQL_PATH.read_text(encoding="utf-8").lower()
    assert "materialized = 'incremental'" in int_sql
    assert "incremental_strategy = 'insert_overwrite'" in int_sql
    assert "schema = 'staging'" in int_sql
    assert "'field': 'activity_date_jst'" in int_sql
    assert "cluster_by = ['game_id', 'user_id']" in int_sql
    assert 'var("game_id", "chrono_quest")' in int_sql
    assert "user_activity_id" in int_sql
    assert "var('incremental_lookback_days', 3)" in int_sql
    assert "e.event_date_jst" in int_sql
    assert "date(p.paid_at_jst)" in int_sql
    assert "date(t.created_at_jst)" in int_sql
    # All 3 upstream CTEs must apply the unified incremental lookback cutoff
    assert int_sql.count("min_activity_date_jst") >= 4
    for col in (
        "user_id",
        "activity_date_jst",
        "login_count",
        "stage_clear_count",
        "stage_fail_count",
        "total_event_count",
        "payment_count",
        "daily_revenue_jpy",
        "cs_ticket_count",
        "open_cs_ticket_count",
    ):
        assert col in int_sql

    # fct_daily_kpi_summary.sql checks
    kpi_sql = FCT_DAILY_KPI_SQL_PATH.read_text(encoding="utf-8").lower()
    assert "materialized = 'incremental'" in kpi_sql
    assert "incremental_strategy = 'insert_overwrite'" in kpi_sql
    assert "'field': 'metric_date_jst'" in kpi_sql
    assert "cluster_by = ['game_id']" in kpi_sql
    assert "ref('int_user_daily_summary')" in kpi_sql
    assert "is_incremental()" in kpi_sql
    assert "var('incremental_lookback_days', 3)" in kpi_sql
    assert "group by\n        game_id,\n        activity_date_jst" in kpi_sql
    for col in (
        "game_id",
        "metric_date_jst",
        "dau",
        "paying_users",
        "total_revenue_jpy",
        "arppu_jpy",
        "total_login_count",
        "total_stage_clear_count",
        "total_stage_fail_count",
        "total_cs_ticket_count",
    ):
        assert col in kpi_sql


# ---------------------------------------------------------------------------
# 2. Schema & bilingual metadata tests
# ---------------------------------------------------------------------------


def test_staging_and_intermediate_schema_metadata_and_tests() -> None:
    """Validate stg_events and int_user_daily_summary schema definitions and quality gates."""
    staging_schema = _load_yaml(STAGING_SCHEMA_PATH)
    stg_models = {m["name"]: m for m in staging_schema["models"]}
    stg_events = stg_models["stg_events"]
    stg_cols = {c["name"]: c for c in stg_events["columns"]}

    expected_stg_cols = {
        "game_id",
        "event_id",
        "user_id",
        "event_type",
        "stage_id",
        "duration_sec",
        "event_params",
        "event_date_jst",
        "event_timestamp_jst",
    }
    assert set(stg_cols.keys()) == expected_stg_cols
    assert {"unique", "not_null"}.issubset(_extract_test_names(stg_cols["event_id"].get("tests")))
    assert _extract_accepted_values(stg_cols["event_type"].get("tests")) == EVENT_TYPES
    for non_null_col in expected_stg_cols - {"stage_id"}:
        assert "not_null" in _extract_test_names(stg_cols[non_null_col].get("tests")), (
            f"stg_events.{non_null_col} missing not_null test"
        )

    assert INT_SCHEMA_PATH.is_file(), f"Missing intermediate schema file: {INT_SCHEMA_PATH}"
    int_schema = _load_yaml(INT_SCHEMA_PATH)
    int_models = {m["name"]: m for m in int_schema["models"]}
    int_summary = int_models["int_user_daily_summary"]
    int_cols = {c["name"]: c for c in int_summary["columns"]}

    expected_int_cols = {
        "user_activity_id",
        "game_id",
        "user_id",
        "activity_date_jst",
        "login_count",
        "stage_clear_count",
        "stage_fail_count",
        "total_event_count",
        "payment_count",
        "daily_revenue_jpy",
        "cs_ticket_count",
        "open_cs_ticket_count",
    }
    assert set(int_cols.keys()) == expected_int_cols
    assert {"unique", "not_null"}.issubset(
        _extract_test_names(int_cols["user_activity_id"].get("tests"))
    )
    for col_name in expected_int_cols:
        assert "not_null" in _extract_test_names(int_cols[col_name].get("tests")), (
            f"int_user_daily_summary.{col_name} missing not_null test"
        )


def test_marts_schema_bilingual_metadata_and_quality_gates() -> None:
    """Validate fct_game_events and fct_daily_kpi_summary bilingual descriptions and tests."""
    marts_schema = _load_yaml(MARTS_SCHEMA_PATH)
    models_by_name = {m["name"]: m for m in marts_schema["models"]}

    # fct_game_events validation
    assert "fct_game_events" in models_by_name
    fct_events = models_by_name["fct_game_events"]
    assert "[JA]" in fct_events["description"] and "[EN]" in fct_events["description"]

    fct_events_cols = {c["name"]: c for c in fct_events["columns"]}
    expected_event_cols = {
        "game_id",
        "event_id",
        "user_id",
        "event_type",
        "stage_id",
        "duration_sec",
        "event_params",
        "event_date_jst",
        "event_timestamp_jst",
    }
    assert set(fct_events_cols.keys()) == expected_event_cols

    for col_name, col_def in fct_events_cols.items():
        desc = col_def.get("description", "")
        assert "[JA]" in desc and "[EN]" in desc, (
            f"fct_game_events.{col_name} must have [JA] and [EN] description"
        )
        test_names = _extract_test_names(col_def.get("tests"))
        if col_name != "stage_id":
            assert "not_null" in test_names, f"fct_game_events.{col_name} missing not_null"
        if col_name == "event_id":
            assert "unique" in test_names, "fct_game_events.event_id missing unique test"
        if col_name == "event_type":
            assert "accepted_values" in test_names
            assert _extract_accepted_values(col_def.get("tests")) == EVENT_TYPES

    # fct_daily_kpi_summary validation
    kpi_model = models_by_name["fct_daily_kpi_summary"]
    assert "[JA]" in kpi_model["description"] and "[EN]" in kpi_model["description"]
    assert "insert_overwrite" in kpi_model["description"]
    assert "game_id" in kpi_model["description"]

    kpi_cols = {c["name"]: c for c in kpi_model["columns"]}
    expected_kpi_cols = {
        "metric_date_jst",
        "game_id",
        "dau",
        "paying_users",
        "total_revenue_jpy",
        "arppu_jpy",
        "total_login_count",
        "total_stage_clear_count",
        "total_stage_fail_count",
        "total_cs_ticket_count",
    }
    assert set(kpi_cols.keys()) == expected_kpi_cols
    assert {"unique", "not_null"}.issubset(
        _extract_test_names(kpi_cols["metric_date_jst"].get("tests"))
    )
    game_id_desc = kpi_cols["game_id"]["description"]
    assert "[JA]" in game_id_desc and "[EN]" in game_id_desc
    assert "not_null" in _extract_test_names(kpi_cols["game_id"].get("tests"))


# ---------------------------------------------------------------------------
# 3. Offline dbt parse manifest routing & Jinja SQL expansion across targets
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("target_name", "expected_staging", "expected_marts"),
    [
        ("dev", "dev_alice_staging", "dev_alice_analytics_marts"),
        ("ci", "ci_pr_88_staging", "ci_pr_88_analytics_marts"),
        ("prod", "staging", "analytics_marts"),
    ],
)
def test_dbt_parse_manifest_schema_routing_and_compiled_var_expansion(
    tmp_path: Path,
    target_name: str,
    expected_staging: str,
    expected_marts: str,
) -> None:
    """Run credential-free dbt parse and verify schema routing + var() SQL expansion."""
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    shutil.copy2(PROFILES_YML_PATH, profiles_dir / "profiles.yml")
    target_dir = tmp_path / "target"
    logs_dir = tmp_path / "logs"

    env = dict(os.environ)
    env["GCP_PROJECT_ID"] = "ci-dummy-project"
    env["DBT_USER"] = "alice"
    env["DBT_PR_NUMBER"] = "88"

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
    assert result.returncode == 0, (
        f"dbt parse failed ({target_name}):\n{result.stdout}\n{result.stderr}"
    )

    manifest = json.loads((target_dir / "manifest.json").read_text(encoding="utf-8"))
    nodes = manifest["nodes"]

    stg_events_node = nodes["model.chrono_quest.stg_events"]
    int_summary_node = nodes["model.chrono_quest.int_user_daily_summary"]
    fct_events_node = nodes["model.chrono_quest.fct_game_events"]
    fct_kpi_node = nodes["model.chrono_quest.fct_daily_kpi_summary"]

    assert stg_events_node["schema"] == expected_staging
    assert int_summary_node["schema"] == expected_staging
    assert fct_events_node["schema"] == expected_marts
    assert fct_kpi_node["schema"] == expected_marts

    if target_name == "ci":
        for node in (stg_events_node, int_summary_node, fct_events_node, fct_kpi_node):
            assert cleanup_ci_datasets.is_safe_ci_dataset(node["schema"]), (
                f"CI schema {node['schema']!r} is not matched by cleanup_ci_datasets allowlist"
            )

    # Verify parsed dbt configs
    assert stg_events_node["config"]["materialized"] == "view"

    assert int_summary_node["config"]["materialized"] == "incremental"
    assert int_summary_node["config"]["incremental_strategy"] == "insert_overwrite"
    assert int_summary_node["config"]["partition_by"] == {
        "field": "activity_date_jst",
        "data_type": "date",
        "granularity": "day",
    }
    assert int_summary_node["config"]["cluster_by"] == ["game_id", "user_id"]

    assert fct_events_node["config"]["materialized"] == "incremental"
    assert fct_events_node["config"]["incremental_strategy"] == "insert_overwrite"
    assert fct_events_node["config"]["partition_by"] == {
        "field": "event_date_jst",
        "data_type": "date",
        "granularity": "day",
    }
    assert fct_events_node["config"]["cluster_by"] == ["game_id", "event_type", "user_id"]

    assert fct_kpi_node["config"]["materialized"] == "incremental"
    assert fct_kpi_node["config"]["incremental_strategy"] == "insert_overwrite"
    assert fct_kpi_node["config"]["partition_by"] == {
        "field": "metric_date_jst",
        "data_type": "date",
        "granularity": "day",
    }
    assert fct_kpi_node["config"]["cluster_by"] == ["game_id"]

    # Verify default var() expansion in both full-refresh and incremental SQL renderings
    project_vars = _load_yaml(DBT_PROJECT_YML_PATH)["vars"]
    for node in (stg_events_node, int_summary_node, fct_events_node, fct_kpi_node):
        full_sql = _render_dbt_sql(
            node["raw_code"],
            project_vars=project_vars,
            is_incremental_mode=False,
            target_database="ci-dummy-project",
            target_schema=node["schema"],
            model_name=node["name"],
        )
        assert "{{" not in full_sql and "{%" not in full_sql
        if node["name"] in ("stg_events", "int_user_daily_summary"):
            assert "cast('chrono_quest' as string) as game_id" in full_sql

        if node["config"]["materialized"] == "incremental":
            inc_sql = _render_dbt_sql(
                node["raw_code"],
                project_vars=project_vars,
                is_incremental_mode=True,
                target_database="ci-dummy-project",
                target_schema=node["schema"],
                model_name=node["name"],
            )
            assert "{{" not in inc_sql and "{%" not in inc_sql
            assert "interval 3 day" in inc_sql
            assert f"`ci-dummy-project`.`{node['schema']}`.`{node['name']}`" in inc_sql or (
                f"{node['schema']}.{node['name']}" in inc_sql
            )

            # Overriding vars must cleanly substitute another tenant and lookback window
            override_sql = _render_dbt_sql(
                node["raw_code"],
                project_vars={"game_id": "star_blade", "incremental_lookback_days": 5},
                is_incremental_mode=True,
                target_database="ci-dummy-project",
                target_schema=node["schema"],
                model_name=node["name"],
            )
            assert "chrono_quest" not in override_sql
            assert "interval 5 day" in override_sql
            if node["name"] == "int_user_daily_summary":
                assert "cast('star_blade' as string) as game_id" in override_sql


# ---------------------------------------------------------------------------
# 4. Offline insert_overwrite idempotency & late-arrival simulation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RawUser:
    user_id: str
    is_test_account: bool
    platform: str = "iOS"


@dataclass(frozen=True)
class RawEvent:
    event_id: str
    user_id: str
    event_type: str
    stage_id: str | None
    duration_sec: int
    event_timestamp_utc: datetime.datetime


@dataclass(frozen=True)
class RawPayment:
    payment_id: str
    user_id: str
    amount: Decimal
    currency: str
    paid_at_utc: datetime.datetime


@dataclass(frozen=True)
class RawTicket:
    ticket_id: str
    user_id: str
    status: str
    created_at_utc: datetime.datetime


def _to_jst_date(ts_utc: datetime.datetime) -> datetime.date:
    return ts_utc.astimezone(JST).date()


def _insert_overwrite_partitioned(
    existing_rows: list[dict[str, Any]],
    incoming_rows: list[dict[str, Any]],
    partition_field: str,
) -> tuple[list[dict[str, Any]], set[datetime.date]]:
    """Simulate BigQuery dynamic insert_overwrite replacing only partitions present in incoming."""
    replaced_partitions = {row[partition_field] for row in incoming_rows}
    kept = [row for row in existing_rows if row[partition_field] not in replaced_partitions]
    return kept + incoming_rows, replaced_partitions


def _run_elt_pipeline_step(
    *,
    users: list[RawUser],
    events: list[RawEvent],
    payments: list[RawPayment],
    tickets: list[RawTicket],
    fx_rates: dict[str, Decimal],
    game_id: str,
    lookback_days: int,
    existing_fct_events: list[dict[str, Any]] | None,
    existing_int_daily: list[dict[str, Any]] | None,
    existing_fct_kpi: list[dict[str, Any]] | None,
    full_refresh: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, set]]:
    """Simulate stg_events -> fct_game_events, int_user_daily_summary, and kpi aggregation."""
    active_user_ids = {
        u.user_id for u in users if not u.is_test_account and u.platform in {"iOS", "Android", "PC"}
    }

    # stg_events deduplication (qualify row_number() partition by event_id order by ts_utc)
    dedup_events: dict[str, RawEvent] = {}
    for ev in sorted(events, key=lambda item: item.event_timestamp_utc):
        dedup_events.setdefault(ev.event_id, ev)

    stg_events = [
        {
            "game_id": game_id,
            "event_id": ev.event_id,
            "user_id": ev.user_id,
            "event_type": ev.event_type,
            "stage_id": ev.stage_id or None,
            "duration_sec": int(ev.duration_sec),
            "event_params": json.dumps(
                {"stage_id": ev.stage_id or None, "duration_sec": int(ev.duration_sec)},
                sort_keys=True,
            ),
            "event_date_jst": _to_jst_date(ev.event_timestamp_utc),
            "event_timestamp_jst": ev.event_timestamp_utc.astimezone(JST).replace(tzinfo=None),
        }
        for ev in dedup_events.values()
    ]

    # 1) fct_game_events
    if full_refresh or not existing_fct_events:
        events_cutoff = datetime.date(1970, 1, 1) - datetime.timedelta(days=lookback_days)
    else:
        max_ev_date = max(r["event_date_jst"] for r in existing_fct_events)
        events_cutoff = max_ev_date - datetime.timedelta(days=lookback_days)

    incoming_fct_events = [
        row
        for row in stg_events
        if row["user_id"] in active_user_ids and row["event_date_jst"] >= events_cutoff
    ]
    if full_refresh or existing_fct_events is None:
        new_fct_events = incoming_fct_events
        events_replaced = {r["event_date_jst"] for r in incoming_fct_events}
    else:
        new_fct_events, events_replaced = _insert_overwrite_partitioned(
            existing_fct_events, incoming_fct_events, "event_date_jst"
        )

    # 2) int_user_daily_summary (all 3 streams share max(existing.activity_date_jst) - lookback)
    if full_refresh or not existing_int_daily:
        int_cutoff = datetime.date(1970, 1, 1) - datetime.timedelta(days=lookback_days)
    else:
        max_act_date = max(r["activity_date_jst"] for r in existing_int_daily)
        int_cutoff = max_act_date - datetime.timedelta(days=lookback_days)

    ev_agg: dict[tuple[str, datetime.date], dict[str, int]] = defaultdict(
        lambda: {"login": 0, "stage_clear": 0, "stage_fail": 0, "total": 0}
    )
    for row in stg_events:
        if row["user_id"] in active_user_ids and row["event_date_jst"] >= int_cutoff:
            bucket = ev_agg[(row["user_id"], row["event_date_jst"])]
            bucket[row["event_type"]] += 1
            bucket["total"] += 1

    pay_agg: dict[tuple[str, datetime.date], dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "revenue": Decimal("0")}
    )
    for p in payments:
        if p.amount <= 0 or p.user_id not in active_user_ids:
            continue
        p_date = _to_jst_date(p.paid_at_utc)
        if p_date >= int_cutoff:
            bucket = pay_agg[(p.user_id, p_date)]
            bucket["count"] += 1
            bucket["revenue"] += (p.amount * fx_rates[p.currency]).quantize(Decimal("0.01"))

    tkt_agg: dict[tuple[str, datetime.date], dict[str, int]] = defaultdict(
        lambda: {"total": 0, "open": 0}
    )
    for t in tickets:
        if t.user_id not in active_user_ids:
            continue
        t_date = _to_jst_date(t.created_at_utc)
        if t_date >= int_cutoff:
            bucket = tkt_agg[(t.user_id, t_date)]
            bucket["total"] += 1
            if t.status not in {"closed", "resolved"}:
                bucket["open"] += 1

    spine = set(ev_agg.keys()) | set(pay_agg.keys()) | set(tkt_agg.keys())
    incoming_int_daily = [
        {
            "user_activity_id": f"{game_id}_{uid}_{dt.isoformat()}",
            "game_id": game_id,
            "user_id": uid,
            "activity_date_jst": dt,
            "login_count": ev_agg[(uid, dt)]["login"] if (uid, dt) in ev_agg else 0,
            "stage_clear_count": ev_agg[(uid, dt)]["stage_clear"] if (uid, dt) in ev_agg else 0,
            "stage_fail_count": ev_agg[(uid, dt)]["stage_fail"] if (uid, dt) in ev_agg else 0,
            "total_event_count": ev_agg[(uid, dt)]["total"] if (uid, dt) in ev_agg else 0,
            "payment_count": pay_agg[(uid, dt)]["count"] if (uid, dt) in pay_agg else 0,
            "daily_revenue_jpy": (
                pay_agg[(uid, dt)]["revenue"] if (uid, dt) in pay_agg else Decimal("0")
            ),
            "cs_ticket_count": tkt_agg[(uid, dt)]["total"] if (uid, dt) in tkt_agg else 0,
            "open_cs_ticket_count": tkt_agg[(uid, dt)]["open"] if (uid, dt) in tkt_agg else 0,
        }
        for uid, dt in sorted(spine)
    ]
    if full_refresh or existing_int_daily is None:
        new_int_daily = incoming_int_daily
        int_replaced = {r["activity_date_jst"] for r in incoming_int_daily}
    else:
        new_int_daily, int_replaced = _insert_overwrite_partitioned(
            existing_int_daily, incoming_int_daily, "activity_date_jst"
        )

    # 3) fct_daily_kpi_summary
    if full_refresh or not existing_fct_kpi:
        kpi_cutoff = datetime.date(1970, 1, 1) - datetime.timedelta(days=lookback_days)
    else:
        max_kpi_date = max(r["metric_date_jst"] for r in existing_fct_kpi)
        kpi_cutoff = max_kpi_date - datetime.timedelta(days=lookback_days)

    by_date: dict[datetime.date, list[dict[str, Any]]] = defaultdict(list)
    for row in new_int_daily:
        if row["activity_date_jst"] >= kpi_cutoff:
            by_date[row["activity_date_jst"]].append(row)

    incoming_kpi = []
    for dt, rows in sorted(by_date.items()):
        dau = len({r["user_id"] for r in rows if r["total_event_count"] > 0})
        paying_users = len({r["user_id"] for r in rows if r["daily_revenue_jpy"] > 0})
        total_rev = sum((r["daily_revenue_jpy"] for r in rows), Decimal("0"))
        arppu = (total_rev / paying_users).quantize(Decimal("0.01")) if paying_users > 0 else None
        incoming_kpi.append(
            {
                "metric_date_jst": dt,
                "game_id": game_id,
                "dau": dau,
                "paying_users": paying_users,
                "total_revenue_jpy": total_rev,
                "arppu_jpy": arppu,
                "total_login_count": sum(r["login_count"] for r in rows),
                "total_stage_clear_count": sum(r["stage_clear_count"] for r in rows),
                "total_stage_fail_count": sum(r["stage_fail_count"] for r in rows),
                "total_cs_ticket_count": sum(r["cs_ticket_count"] for r in rows),
            }
        )

    if full_refresh or existing_fct_kpi is None:
        new_fct_kpi = incoming_kpi
        kpi_replaced = {r["metric_date_jst"] for r in incoming_kpi}
    else:
        new_fct_kpi, kpi_replaced = _insert_overwrite_partitioned(
            existing_fct_kpi, incoming_kpi, "metric_date_jst"
        )

    replaced_info = {
        "fct_game_events": events_replaced,
        "int_user_daily_summary": int_replaced,
        "fct_daily_kpi_summary": kpi_replaced,
    }
    return new_fct_events, new_int_daily, new_fct_kpi, replaced_info


def test_incremental_insert_overwrite_idempotency_and_late_arrival_equivalence() -> None:
    """Verify 3-day lookback insert_overwrite handles late data and matches full-refresh 100%."""
    users = [
        RawUser("U1", is_test_account=False),
        RawUser("U2", is_test_account=False),
        RawUser("U3", is_test_account=False),
        RawUser("QA1", is_test_account=True),
    ]
    fx_rates = {"JPY": Decimal("1"), "USD": Decimal("150")}

    def jst_to_utc(day: int, hour: int = 12) -> datetime.datetime:
        return datetime.datetime(2026, 12, day, hour, 0, tzinfo=JST).astimezone(UTC)

    # Batch 1: Days 1..5 (plus duplicate event_id & QA account event)
    events_b1 = [
        RawEvent("E1", "U1", "login", None, 0, jst_to_utc(1, 9)),
        RawEvent("E2", "U1", "stage_clear", "STG_01", 120, jst_to_utc(2, 10)),
        RawEvent("E2", "U1", "stage_clear", "STG_01", 120, jst_to_utc(2, 11)),  # duplicate
        RawEvent("E3", "U2", "stage_fail", "STG_05", 90, jst_to_utc(4, 15)),
        RawEvent("E4", "U1", "login", None, 0, jst_to_utc(5, 8)),
        RawEvent("EQA", "QA1", "login", None, 0, jst_to_utc(5, 8)),
    ]
    payments_b1 = [
        RawPayment("P1", "U1", Decimal("1200"), "JPY", jst_to_utc(2, 12)),
        RawPayment("P2", "U2", Decimal("10"), "USD", jst_to_utc(4, 16)),
        RawPayment("PQA", "QA1", Decimal("5000"), "JPY", jst_to_utc(5, 10)),
    ]
    tickets_b1 = [
        RawTicket("T1", "U2", "open", jst_to_utc(4, 18)),
    ]

    ev_state, int_state, kpi_state, _ = _run_elt_pipeline_step(
        users=users,
        events=events_b1,
        payments=payments_b1,
        tickets=tickets_b1,
        fx_rates=fx_rates,
        game_id="chrono_quest",
        lookback_days=3,
        existing_fct_events=None,
        existing_int_daily=None,
        existing_fct_kpi=None,
        full_refresh=False,
    )

    # Batch 2: Day 6 normal events + late-arriving Day 4 & Day 5 events, payments, and tickets
    # Lookback from Day 5 - 3 days = Day 2 (covers Days 2, 3, 4, 5, 6; Day 1 untouched!)
    events_b2 = events_b1 + [
        RawEvent("E5_LATE", "U3", "login", None, 0, jst_to_utc(4, 22)),
        RawEvent("E6", "U1", "stage_clear", "STG_08", 210, jst_to_utc(6, 14)),
    ]
    payments_b2 = payments_b1 + [
        # Late-arriving payment on Day 5 for U2 (who had no Day 5 events!)
        RawPayment("P3_LATE", "U2", Decimal("600"), "JPY", jst_to_utc(5, 20)),
    ]
    tickets_b2 = tickets_b1 + [
        RawTicket("T2_LATE", "U3", "resolved", jst_to_utc(4, 23)),
    ]

    ev_state, int_state, kpi_state, replaced_b2 = _run_elt_pipeline_step(
        users=users,
        events=events_b2,
        payments=payments_b2,
        tickets=tickets_b2,
        fx_rates=fx_rates,
        game_id="chrono_quest",
        lookback_days=3,
        existing_fct_events=ev_state,
        existing_int_daily=int_state,
        existing_fct_kpi=kpi_state,
        full_refresh=False,
    )

    # Day 1 must NOT be in replaced partitions because cutoff = Dec 5 - 3d = Dec 2
    assert datetime.date(2026, 12, 1) not in replaced_b2["fct_game_events"]
    assert datetime.date(2026, 12, 1) not in replaced_b2["int_user_daily_summary"]
    assert datetime.date(2026, 12, 1) not in replaced_b2["fct_daily_kpi_summary"]
    assert datetime.date(2026, 12, 4) in replaced_b2["fct_daily_kpi_summary"]
    assert datetime.date(2026, 12, 5) in replaced_b2["int_user_daily_summary"]
    assert datetime.date(2026, 12, 6) in replaced_b2["fct_daily_kpi_summary"]

    # Repeated identical incremental run must be 100% idempotent (zero duplicate keys)
    ev_rerun, int_rerun, kpi_rerun, _ = _run_elt_pipeline_step(
        users=users,
        events=events_b2,
        payments=payments_b2,
        tickets=tickets_b2,
        fx_rates=fx_rates,
        game_id="chrono_quest",
        lookback_days=3,
        existing_fct_events=ev_state,
        existing_int_daily=int_state,
        existing_fct_kpi=kpi_state,
        full_refresh=False,
    )

    assert len({r["event_id"] for r in ev_rerun}) == len(ev_rerun)
    assert len({r["user_activity_id"] for r in int_rerun}) == len(int_rerun)
    assert len({r["metric_date_jst"] for r in kpi_rerun}) == len(kpi_rerun)

    # Full-refresh over cumulative Batch 2 data
    ev_full, int_full, kpi_full, _ = _run_elt_pipeline_step(
        users=users,
        events=events_b2,
        payments=payments_b2,
        tickets=tickets_b2,
        fx_rates=fx_rates,
        game_id="chrono_quest",
        lookback_days=3,
        existing_fct_events=None,
        existing_int_daily=None,
        existing_fct_kpi=None,
        full_refresh=True,
    )

    assert sorted(ev_rerun, key=lambda r: r["event_id"]) == sorted(
        ev_full, key=lambda r: r["event_id"]
    )
    assert sorted(int_rerun, key=lambda r: r["user_activity_id"]) == sorted(
        int_full, key=lambda r: r["user_activity_id"]
    )
    assert sorted(kpi_rerun, key=lambda r: r["metric_date_jst"]) == sorted(
        kpi_full, key=lambda r: r["metric_date_jst"]
    )

    # Verify late-arriving Day 5 payment & Day 4 event/ticket rolled up accurately
    kpi_by_date = {r["metric_date_jst"]: r for r in kpi_rerun}
    assert kpi_by_date[datetime.date(2026, 12, 4)]["dau"] == 2  # U2 + late U3
    assert kpi_by_date[datetime.date(2026, 12, 4)]["total_cs_ticket_count"] == 2
    assert kpi_by_date[datetime.date(2026, 12, 5)]["paying_users"] == 1  # late U2 payment
    assert kpi_by_date[datetime.date(2026, 12, 5)]["total_revenue_jpy"] == Decimal("600.00")
    assert all(r["user_id"] != "QA1" for r in ev_rerun)
