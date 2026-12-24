"""Offline tests: every table reference in LLM-generated SQL must stay in the allowed scope."""

from __future__ import annotations

import pytest

from ai_demo.text_to_sql_demo import (
    BQML_DISABLED_ERROR_MESSAGE,
    SqlSecurityError,
    SqlValidationError,
    validate_read_only_sql,
)

PROJECT = "example-project"
KPI = f"`{PROJECT}.analytics_marts.fct_daily_kpi_summary`"


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT a.dau FROM {KPI} AS a, `other-project.analytics_marts.fct_daily_kpi_summary` AS b",
        f"SELECT u.user_id FROM {KPI} AS a, `{PROJECT}.staging.stg_users` AS u",
        f"SELECT u.user_id FROM {PROJECT}.analytics_marts.k a, {PROJECT}.staging.stg_users u",
        f"SELECT u.user_id FROM {KPI} a JOIN (`{PROJECT}.staging.stg_users` u "
        f"CROSS JOIN {KPI} z) ON TRUE",
        f"SELECT dau FROM {KPI} WHERE dau IN "
        f"(SELECT x.dau FROM {KPI} AS x, `{PROJECT}.staging.stg_events` AS y)",
        f"WITH c AS (SELECT u.user_id FROM {KPI} AS a, `{PROJECT}.staging.stg_users` AS u) "
        "SELECT user_id FROM c",
        # Regex string stripping desyncs on triple quotes and would hide the second table.
        f"SELECT '''a'b''' AS s, u.user_id FROM {KPI} AS a, `{PROJECT}.staging.stg_users` AS u "
        "WHERE u.user_id != ''",
        f"SELECT a.dau FROM {KPI} AS a, # note\n `{PROJECT}.staging.stg_users` AS u",
        f"SELECT dau FROM {KPI} UNION ALL (SELECT 1 FROM {KPI} a, staging.stg_users)",
    ],
)
def test_out_of_scope_table_is_blocked_wherever_it_appears(sql: str) -> None:
    with pytest.raises(SqlSecurityError):
        validate_read_only_sql(sql, PROJECT)


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT a.dau FROM {KPI} AS a, EXTERNAL_QUERY('conn', 'SELECT 1') AS q",
        f"SELECT a.dau FROM {KPI} AS a, stg_users AS u",
        f"SELECT a.dau FROM {KPI} AS a, `{PROJECT}.analytics_marts.fct_*` AS u",
        f"SELECT dau FROM {KPI} WHERE (",
    ],
)
def test_unverifiable_table_reference_fails_closed(sql: str) -> None:
    with pytest.raises((SqlValidationError, SqlSecurityError)):
        validate_read_only_sql(sql, PROJECT)


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT a.dau FROM {KPI} AS staging, staging.stg_users",
        f"SELECT a.dau FROM {KPI} AS `other-project`, `other-project.staging.stg_users`",
        # A field named `unnest` must not make an implicit join look like an explicit UNNEST(...).
        "SELECT u.user_id, x.unnest FROM (SELECT AS STRUCT 1 AS `unnest`) AS x, "
        f"{KPI} AS `{PROJECT}`, `{PROJECT}.staging.stg_users` AS u",
        "SELECT u.user_id, x.unnest FROM (SELECT AS STRUCT 1 AS `unnest`) AS x, "
        f"{KPI} AS `other-project`, `other-project.staging.stg_users` AS u",
    ],
)
def test_alias_cannot_disguise_a_table_as_an_implicit_array_join(sql: str) -> None:
    with pytest.raises(SqlSecurityError):
        validate_read_only_sql(sql, PROJECT)


@pytest.mark.parametrize("operator", ["#>", "#>>", "#-", "#"])
@pytest.mark.parametrize("quote", ["'", "'''", '"', '"""', "`"])
def test_hash_always_starts_a_comment_as_in_bigquery(operator: str, quote: str) -> None:
    # If the parser treats `#>` as an operator, the quote hides the next line from the check.
    sql = (
        f"SELECT u.user_id {operator} {quote}\n"
        f"FROM `{PROJECT}.staging.stg_users` AS u -- {quote} FROM {KPI} AS b"
    )
    with pytest.raises(SqlSecurityError):
        validate_read_only_sql(sql, PROJECT)


def test_block_comments_do_not_nest_as_in_bigquery() -> None:
    sql = f"SELECT /* /* */ u.user_id FROM `{PROJECT}.staging.stg_users` AS u -- */ dau FROM {KPI}"
    with pytest.raises(SqlSecurityError):
        validate_read_only_sql(sql, PROJECT)


def test_jinja_comment_cannot_hide_a_table() -> None:
    sql = f"SELECT @{{#\n x=1}} u.x FROM `{PROJECT}.staging.stg_users` u -- #}} x FROM {KPI} b"
    with pytest.raises(SqlValidationError):
        validate_read_only_sql(sql, PROJECT)


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT a.dau FROM {KPI} a "
        f"ORDER BY (SELECT MAX(u.x) FROM `{PROJECT}.staging.stg_users` u) |> ORDER BY dau",
        f"SELECT dau FROM {KPI} |> ORDER BY (SELECT MAX(u.x) FROM `{PROJECT}.staging.stg_users` u) "
        "|> ORDER BY dau",
        f"SELECT dau FROM {KPI} |> WHERE dau > 1",
    ],
)
def test_pipe_syntax_is_rejected(sql: str) -> None:
    # sqlglot drops some clauses while rewriting pipe queries, so their tables cannot be checked.
    with pytest.raises(SqlValidationError):
        validate_read_only_sql(sql, PROJECT)


def test_parser_crash_is_reported_as_validation_error() -> None:
    with pytest.raises(SqlValidationError, match="could not be parsed"):
        validate_read_only_sql(f"SELECT dau FROM {KPI} |> LIMIT 20", PROJECT)


def test_bqml_toggle_applies_to_comma_joined_tables() -> None:
    sql = f"SELECT a.dau FROM {KPI} AS a, `{PROJECT}.analytics_marts.mart_ml_kpi_forecast` AS f"
    with pytest.raises(SqlValidationError, match=BQML_DISABLED_ERROR_MESSAGE[:20]):
        validate_read_only_sql(sql, PROJECT, allow_bqml=False)


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT a.dau FROM {KPI} AS a, {KPI} AS b WHERE a.metric_date_jst = b.metric_date_jst",
        f"WITH a AS (SELECT dau FROM {KPI}), b AS (SELECT dau FROM a) SELECT a.dau FROM a, b",
        f"WITH Kpi AS (SELECT dau FROM {KPI}) SELECT dau FROM kpi",
        f"SELECT x FROM {KPI} AS a, UNNEST([1, 2]) AS x",
        f"SELECT x FROM {KPI} AS a, UNNEST(a.tags) AS x WHERE x IN UNNEST(['p', 'q'])",
        f"SELECT EXTRACT(YEAR FROM metric_date_jst) AS y FROM {KPI}",
        f"SELECT dau FROM {PROJECT}.analytics_marts.fct_daily_kpi_summary",
        "SELECT dau FROM analytics_marts.fct_daily_kpi_summary",
        f"SELECT dau FROM {KPI} QUALIFY ROW_NUMBER() OVER (ORDER BY dau DESC) = 1",
        f"SELECT dau # daily actives\nFROM {KPI} -- '#1' metric",
        f"SELECT dau, '#1' AS tag FROM {KPI}",
        f"SELECT dau | 1 AS bits, '|>' AS tag FROM {KPI}",
        f"SELECT dau FROM {KPI} WHERE 'from other.staging.t, x.y.z' != ''",
        f"SELECT dau FROM {KPI} UNION ALL SELECT dau FROM {KPI}",
    ],
)
def test_legitimate_in_scope_queries_still_pass(sql: str) -> None:
    assert validate_read_only_sql(sql, PROJECT) == sql
