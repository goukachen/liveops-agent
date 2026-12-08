"""Offline pytest unit tests for dim_games, dim_fx_rates, and dynamic FX conversion."""

from __future__ import annotations

import csv
import datetime
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = PROJECT_ROOT / "games" / "registry.yaml"
DBT_DIR = PROJECT_ROOT / "dbt_project"
DIM_GAMES_SEED_PATH = DBT_DIR / "seeds" / "dim_games_seed.csv"
DIM_FX_RATES_SEED_PATH = DBT_DIR / "seeds" / "dim_fx_rates_seed.csv"
DIM_GAMES_SQL_PATH = DBT_DIR / "models" / "marts" / "dim_games.sql"
DIM_FX_RATES_SQL_PATH = DBT_DIR / "models" / "marts" / "dim_fx_rates.sql"
STG_PAYMENTS_SQL_PATH = DBT_DIR / "models" / "staging" / "stg_payments.sql"
STAGING_SCHEMA_PATH = DBT_DIR / "models" / "staging" / "schema.yml"
MARTS_SCHEMA_PATH = DBT_DIR / "models" / "marts" / "schema.yml"
FX_SINGULAR_TEST_PATH = DBT_DIR / "tests" / "assert_valid_fx_rates.sql"

SUPPORTED_CURRENCIES = ["JPY", "USD", "KRW", "TWD"]
FORBIDDEN_SENSITIVE_TOKENS = (
    "project_id",
    "gcp_project",
    "api_key",
    "secret",
    "credentials",
    "service_account",
    "wif_provider",
    "private_key",
    "AIza",
    "sk-",
    "-----BEGIN",
    ".iam.gserviceaccount.com",
)


def _load_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _read_csv_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames is not None
        rows = list(reader)
        return list(reader.fieldnames), rows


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


def test_dim_games_seed_matches_registry_and_has_no_sensitive_data() -> None:
    """dim_games_seed.csv must align with games/registry.yaml and exclude sensitive tokens."""
    assert DIM_GAMES_SEED_PATH.is_file()
    raw_text = DIM_GAMES_SEED_PATH.read_text(encoding="utf-8")
    lowered_raw = raw_text.lower()
    for token in FORBIDDEN_SENSITIVE_TOKENS:
        assert token.lower() not in lowered_raw, (
            f"Forbidden sensitive token {token!r} found in dim_games_seed.csv"
        )

    headers, rows = _read_csv_rows(DIM_GAMES_SEED_PATH)
    assert headers == [
        "game_id",
        "display_name",
        "region",
        "enabled",
        "github_environment",
        "base_currency",
        "timezone",
    ]

    registry = _load_yaml(REGISTRY_PATH)["games"]
    assert len(rows) == len(registry)

    rows_by_id = {row["game_id"]: row for row in rows}
    assert len(rows_by_id) == len(rows)

    for entry in registry:
        game_id = entry["game_id"]
        assert game_id in rows_by_id
        seed_row = rows_by_id[game_id]
        assert seed_row["display_name"] == entry["display_name"]
        assert seed_row["region"] == entry["region"]
        assert seed_row["enabled"] == ("true" if entry["enabled"] else "false")
        assert seed_row["github_environment"] == entry["github_environment"]
        assert seed_row["base_currency"] in SUPPORTED_CURRENCIES
        assert seed_row["timezone"].strip() != ""

    chrono = rows_by_id["chrono_quest"]
    assert chrono["base_currency"] == "JPY"
    assert chrono["timezone"] == "Asia/Tokyo"

    aether = rows_by_id["aether_chronicle"]
    assert aether["display_name"] == "Aether Chronicle"
    assert aether["region"] == "asia-northeast1"
    assert aether["enabled"] == "false"
    assert aether["github_environment"] == "aether_chronicle"
    assert aether["base_currency"] == "JPY"
    assert aether["timezone"] == "Asia/Tokyo"


def test_dim_fx_rates_seed_coverage_positivity_and_uniqueness() -> None:
    """dim_fx_rates_seed.csv must cover JPY/USD/KRW/TWD, positive rates, JPY=1, unique keys."""
    assert DIM_FX_RATES_SEED_PATH.is_file()
    headers, rows = _read_csv_rows(DIM_FX_RATES_SEED_PATH)
    assert headers == ["rate_date_jst", "currency", "fx_rate_to_jpy", "source_name"]
    assert len(rows) > 0

    seen_keys: set[tuple[str, str]] = set()
    dates_by_currency: dict[str, set[datetime.date]] = {}

    for row in rows:
        parsed_date = datetime.date.fromisoformat(row["rate_date_jst"])
        currency = row["currency"]
        assert currency in SUPPORTED_CURRENCIES

        key = (row["rate_date_jst"], currency)
        assert key not in seen_keys, f"Duplicate primary key in dim_fx_rates_seed: {key}"
        seen_keys.add(key)

        rate = Decimal(row["fx_rate_to_jpy"])
        assert rate > Decimal("0"), f"Non-positive rate for {key}: {rate}"
        if currency == "JPY":
            assert rate == Decimal("1"), f"JPY rate must equal 1, got {rate} on {parsed_date}"

        assert row["source_name"].strip() != ""
        dates_by_currency.setdefault(currency, set()).add(parsed_date)

    assert set(dates_by_currency.keys()) == set(SUPPORTED_CURRENCIES)

    expected_dates = {
        datetime.date(2020, 1, 1),
        datetime.date(2026, 1, 1),
        datetime.date(2026, 6, 1),
        datetime.date(2026, 11, 1),
        datetime.date(2026, 11, 20),
        datetime.date(2026, 12, 1),
    }
    for currency in SUPPORTED_CURRENCIES:
        assert expected_dates.issubset(dates_by_currency[currency]), (
            f"Currency {currency} missing required anchor/2026 dates"
        )


def test_dim_games_and_dim_fx_rates_sql_governance_and_config() -> None:
    """Validate SQL modeling, partitioning/clustering, and no SELECT * for new mart models."""
    dim_games_sql = DIM_GAMES_SQL_PATH.read_text(encoding="utf-8")
    dim_games_lower = dim_games_sql.lower()
    assert not re.search(r"\bselect\s+\*", dim_games_lower)
    assert "ref('dim_games_seed')" in dim_games_sql
    for col in (
        "game_id",
        "display_name",
        "region",
        "is_enabled",
        "github_environment",
        "base_currency",
        "timezone",
    ):
        assert col in dim_games_lower

    dim_fx_sql = DIM_FX_RATES_SQL_PATH.read_text(encoding="utf-8")
    dim_fx_lower = dim_fx_sql.lower()
    assert not re.search(r"\bselect\s+\*", dim_fx_lower)
    assert "ref('dim_fx_rates_seed')" in dim_fx_sql
    assert "'field': 'rate_date_jst'" in dim_fx_lower
    assert "cluster_by = ['currency']" in dim_fx_lower
    assert "generate_date_array(" in dim_fx_lower
    assert "current_date('asia/tokyo')" in dim_fx_lower
    assert "ignore nulls" in dim_fx_lower
    assert "last_value(" in dim_fx_lower
    assert "rows between unbounded preceding and current row" in dim_fx_lower
    assert "concat(cast(rate_date_jst as string), '_', currency) as fx_rate_id" in dim_fx_lower
    for col in (
        "fx_rate_id",
        "rate_date_jst",
        "currency",
        "fx_rate_to_jpy",
        "is_forward_filled",
        "source_name",
    ):
        assert col in dim_fx_lower


def test_stg_payments_uses_dim_fx_rates_without_hardcoded_150() -> None:
    """stg_payments must join dim_fx_rates dynamically and remove hardcoded * 150 logic."""
    sql = STG_PAYMENTS_SQL_PATH.read_text(encoding="utf-8")
    sql_lower = sql.lower()

    assert "150" not in sql
    assert not re.search(r"\bselect\s+\*", sql_lower)
    assert "ref('dim_fx_rates')" in sql
    assert "left join" in sql_lower
    assert "fx_rate_to_jpy" in sql_lower
    assert "cast(round(p.original_amount * fx.fx_rate_to_jpy, 2) as numeric) as amount_jpy" in (
        sql_lower
    )

    staging_schema = _load_yaml(STAGING_SCHEMA_PATH)
    models_by_name = {m["name"]: m for m in staging_schema["models"]}
    stg_payments_def = models_by_name["stg_payments"]
    assert "150" not in stg_payments_def["description"]

    cols = {c["name"]: c for c in stg_payments_def["columns"]}
    assert "fx_rate_to_jpy" in cols
    assert "not_null" in _extract_test_names(cols["fx_rate_to_jpy"].get("tests"))
    assert "150" not in cols["amount_jpy"]["description"]
    assert _extract_accepted_values(cols["currency"].get("tests")) == SUPPORTED_CURRENCIES


def test_marts_schema_dim_games_and_fx_rates_bilingual_metadata_and_tests() -> None:
    """Verify bilingual [JA]/[EN] descriptions, PK/enum tests, and removal of 150 JPY refs."""
    marts_schema = _load_yaml(MARTS_SCHEMA_PATH)
    models_by_name = {m["name"]: m for m in marts_schema["models"]}

    expected_models = {
        "dim_games": {
            "pk": "game_id",
            "required_non_null": {
                "game_id",
                "display_name",
                "region",
                "is_enabled",
                "github_environment",
                "base_currency",
                "timezone",
            },
            "enums": {"base_currency": SUPPORTED_CURRENCIES},
        },
        "dim_fx_rates": {
            "pk": "fx_rate_id",
            "required_non_null": {
                "fx_rate_id",
                "rate_date_jst",
                "currency",
                "fx_rate_to_jpy",
                "is_forward_filled",
                "source_name",
            },
            "enums": {"currency": SUPPORTED_CURRENCIES},
        },
    }

    for model_name, spec in expected_models.items():
        assert model_name in models_by_name
        model_def = models_by_name[model_name]
        model_desc = model_def.get("description", "")
        assert "[JA]" in model_desc and "[EN]" in model_desc, (
            f"Model {model_name} must have [JA] and [EN] description"
        )

        cols_by_name = {c["name"]: c for c in model_def.get("columns", [])}
        assert set(cols_by_name.keys()) == spec["required_non_null"]

        for col_name, col_def in cols_by_name.items():
            col_desc = col_def.get("description", "")
            assert "[JA]" in col_desc and "[EN]" in col_desc, (
                f"Column {model_name}.{col_name} must have [JA] and [EN] description"
            )
            test_names = _extract_test_names(col_def.get("tests"))
            assert "not_null" in test_names, f"{model_name}.{col_name} missing not_null test"
            if col_name == spec["pk"]:
                assert "unique" in test_names, f"PK {model_name}.{col_name} missing unique test"
            if col_name in spec["enums"]:
                assert "accepted_values" in test_names
                assert _extract_accepted_values(col_def.get("tests")) == spec["enums"][col_name]

    # Ensure downstream mart metadata no longer references static 1 USD = 150 JPY
    fct_cols = {c["name"]: c for c in models_by_name["fct_daily_kpi_summary"]["columns"]}
    assert "150" not in fct_cols["total_revenue_jpy"]["description"]
    assert "dim_fx_rates" in fct_cols["total_revenue_jpy"]["description"]

    ai_cols = {c["name"]: c for c in models_by_name["mart_ai_player_churn_context"]["columns"]}
    assert "150" not in ai_cols["lifetime_value_jpy"]["description"]
    assert "dim_fx_rates" in ai_cols["lifetime_value_jpy"]["description"]

    ml_sources = {s["name"]: s for s in marts_schema["sources"]}
    ml_tables = {t["name"]: t for t in ml_sources["analytics_marts_ml"]["tables"]}
    ml_churn_cols = {c["name"]: c for c in ml_tables["mart_ml_player_churn_scores"]["columns"]}
    assert "150" not in ml_churn_cols["lifetime_value_jpy"]["description"]
    assert "dim_fx_rates" in ml_churn_cols["lifetime_value_jpy"]["description"]


def test_assert_valid_fx_rates_singular_test_sql() -> None:
    """Singular dbt test assert_valid_fx_rates.sql must validate positive rates and JPY = 1."""
    assert FX_SINGULAR_TEST_PATH.is_file()
    sql = FX_SINGULAR_TEST_PATH.read_text(encoding="utf-8")
    sql_lower = sql.lower()

    assert not re.search(r"\bselect\s+\*", sql_lower)
    assert "ref('dim_fx_rates')" in sql
    assert "fx_rate_to_jpy is null" in sql_lower
    assert "fx_rate_to_jpy <= 0" in sql_lower
    assert "currency = 'jpy' and fx_rate_to_jpy != 1" in sql_lower
