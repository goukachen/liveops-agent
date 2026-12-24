"""Minimal, read-only, metadata-driven Text-to-SQL CLI demo for LiveOps."""

from __future__ import annotations

import datetime
import decimal
import inspect
import ipaddress
import json
import math
import os
import re
import socket
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml
from google import genai
from google.cloud import bigquery
from openai import OpenAI
from sqlglot import exp as sql_exp
from sqlglot import parse as parse_sql
from sqlglot.dialects.bigquery import BigQuery

_MODULE_DIR = Path(__file__).resolve().parent
if str(_MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(_MODULE_DIR))

from security_guardrails import mask_pii_data  # noqa: E402

try:
    from ai_demo import notifier as _notifier  # noqa: E402
    from ai_demo import semantic_layer as _semantic_layer  # noqa: E402
    from ai_demo import tenant_config as _tenant_config  # noqa: E402
except ImportError:
    import notifier as _notifier  # noqa: E402
    import semantic_layer as _semantic_layer  # noqa: E402
    import tenant_config as _tenant_config  # noqa: E402

ALLOWED_DATASET = "analytics_marts"
BQML_DISABLED_ERROR_MESSAGE = (
    "このテナントでは BigQuery ML 予測機能（mart_ml_*）が無効化されています。"
    "BYOC 設定で有効にしてから再度お試しください。"
)
BQML_TABLE_NAMES: tuple[str, ...] = (
    "mart_ml_player_churn_scores",
    "mart_ml_kpi_forecast",
)
MAX_BYTES_BILLED = 100 * 1024 * 1024  # 100 MB cost circuit breaker
MAX_PREVIEW_ROWS = 50
LLM_TIMEOUT_SECONDS = 20.0
LLM_TIMEOUT_MS = 20_000
MAX_ANALYTICAL_TEMPERATURE = 0.2
DEFAULT_LLM_PROVIDER = "gemini"
SUPPORTED_LLM_PROVIDERS: tuple[str, ...] = (
    "gemini",
    "deepseek",
    "openai",
    "openrouter",
    "custom",
)
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-chat"
OPENAI_BASE_URL = "https://api.openai.com/v1"
OPENAI_DEFAULT_MODEL = "gpt-4o-mini"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_DEFAULT_MODEL = "openai/gpt-4o-mini"


@dataclass(frozen=True)
class LLMProviderSpec:
    """Metadata describing a supported native or OpenAI-compatible LLM provider."""

    provider: str
    display_name: str
    protocol: str  # "gemini_native" or "openai_compatible"
    default_base_url: str
    default_model: str
    api_key_env_vars: tuple[str, ...]
    model_env_var: str = ""
    synthesis_model_env_var: str = ""
    base_url_env_var: str = ""
    requires_custom_base_url: bool = False
    requires_custom_model: bool = False


LLM_PROVIDER_REGISTRY: dict[str, LLMProviderSpec] = {
    "gemini": LLMProviderSpec(
        provider="gemini",
        display_name="Gemini",
        protocol="gemini_native",
        default_base_url="",
        default_model=DEFAULT_GEMINI_MODEL,
        api_key_env_vars=("GOOGLE_API_KEY", "GEMINI_API_KEY"),
        model_env_var="GEMINI_MODEL",
        synthesis_model_env_var="GEMINI_SYNTHESIS_MODEL",
    ),
    "deepseek": LLMProviderSpec(
        provider="deepseek",
        display_name="DeepSeek",
        protocol="openai_compatible",
        default_base_url=DEEPSEEK_BASE_URL,
        default_model=DEEPSEEK_MODEL,
        api_key_env_vars=("DEEPSEEK_API_KEY",),
        model_env_var="DEEPSEEK_MODEL",
        synthesis_model_env_var="DEEPSEEK_SYNTHESIS_MODEL",
    ),
    "openai": LLMProviderSpec(
        provider="openai",
        display_name="OpenAI",
        protocol="openai_compatible",
        default_base_url=OPENAI_BASE_URL,
        default_model=OPENAI_DEFAULT_MODEL,
        api_key_env_vars=("OPENAI_API_KEY",),
        model_env_var="OPENAI_MODEL",
        synthesis_model_env_var="OPENAI_SYNTHESIS_MODEL",
    ),
    "openrouter": LLMProviderSpec(
        provider="openrouter",
        display_name="OpenRouter",
        protocol="openai_compatible",
        default_base_url=OPENROUTER_BASE_URL,
        default_model=OPENROUTER_DEFAULT_MODEL,
        api_key_env_vars=("OPENROUTER_API_KEY",),
        model_env_var="OPENROUTER_MODEL",
        synthesis_model_env_var="OPENROUTER_SYNTHESIS_MODEL",
    ),
    "custom": LLMProviderSpec(
        provider="custom",
        display_name="Custom (OpenAI 互換)",
        protocol="openai_compatible",
        default_base_url="",
        default_model="",
        api_key_env_vars=("CUSTOM_LLM_API_KEY",),
        model_env_var="CUSTOM_LLM_MODEL",
        synthesis_model_env_var="CUSTOM_LLM_SYNTHESIS_MODEL",
        base_url_env_var="CUSTOM_LLM_BASE_URL",
        requires_custom_base_url=True,
        requires_custom_model=True,
    ),
}
DEFAULT_BQ_LOCATION = "asia-northeast1"
JST = datetime.timezone(datetime.timedelta(hours=9))
_DEFAULT_KB_DIR = _tenant_config.get_tenant_knowledge_base_dir(_tenant_config.DEFAULT_GAME_ID)
_DEFAULT_BENCHMARKS_PATH = _DEFAULT_KB_DIR / "game_ops_benchmarks.md"
_DEFAULT_INTERNAL_DOCS_DIR = _DEFAULT_KB_DIR / "internal_docs"
KNOWLEDGE_BASE_DIR = _DEFAULT_KB_DIR
GAME_OPS_BENCHMARKS_PATH = _DEFAULT_BENCHMARKS_PATH
INTERNAL_DOCS_DIR = _DEFAULT_INTERNAL_DOCS_DIR
JP_APPSTORE_RSS_URL_TEMPLATE = (
    "https://itunes.apple.com/jp/rss/topgrossingapplications/limit={limit}/genre=6014/json"
)
APPSTORE_RSS_TIMEOUT_SECONDS = 5
APPSTORE_CACHE_TTL_SECONDS = 3600  # 1 hour TTL
APPSTORE_FALLBACK_MESSAGE = (
    "（本日分のApp Storeリアルタイムランキングは一時的に取得できませんでした）"
)
_APPSTORE_RANKING_CACHE: dict[int, tuple[float, str]] = {}
MARTS_SCHEMA_PATH = (
    Path(__file__).resolve().parent.parent / "dbt_project" / "models" / "marts" / "schema.yml"
)
MAX_SCHEMA_TABLE_NAMES = 8
_CATALOG_DESCRIPTION_MAX_CHARS = 240
_TIME_COLUMN_DATA_TYPES = frozenset({"date", "datetime", "timestamp", "time"})

FORBIDDEN_SQL_KEYWORDS = (
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "CREATE",
    "MERGE",
    "GRANT",
    "REVOKE",
    "TRUNCATE",
    "EXECUTE",
    "CALL",
    "EXPORT",
    "LOAD",
    "COPY",
    "BEGIN",
    "COMMIT",
    "ROLLBACK",
    "SET",
    "DECLARE",
    "ASSERT",
)

_COMMENT_AND_STRING_RE = re.compile(
    r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|--[^\r\n]*|/\*[\s\S]*?\*/"
)
_FORBIDDEN_KEYWORD_RE = re.compile(
    rf"\b(?:{'|'.join(FORBIDDEN_SQL_KEYWORDS)})\b",
    re.IGNORECASE,
)
_SELECT_STAR_RE = re.compile(r"(?i)\bSELECT\s+(?:ALL\s+|DISTINCT\s+)?(?:`?[A-Za-z_][\w]*`?\.)?\*")
_COMMA_STAR_RE = re.compile(r"(?i),\s*(?:`?[A-Za-z_][\w]*`?\.)?\*")
_VALID_IDENT_RE = re.compile(r"^[A-Za-z_][\w-]*$")


class SqlSecurityError(ValueError):
    """Raised when SQL violates read-only, project, or dataset security boundaries."""


class SqlValidationError(ValueError):
    """Raised when SQL has recoverable formatting, projection, or table reference issues."""


def load_marts_metadata() -> str:
    """Load the bilingual marts schema.yml metadata as prompt context."""
    if not MARTS_SCHEMA_PATH.is_file():
        raise FileNotFoundError(f"Marts schema metadata file not found: {MARTS_SCHEMA_PATH}")
    content = MARTS_SCHEMA_PATH.read_text(encoding="utf-8").strip()
    if not content:
        raise FileNotFoundError(f"Marts schema metadata file is empty: {MARTS_SCHEMA_PATH}")
    return content


load_dbt_metadata = load_marts_metadata


def _parse_marts_schema_entries(
    schema_text: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Parse marts schema.yml into raw dict plus ordered table metadata records."""
    raw_yaml = schema_text if schema_text is not None else load_marts_metadata()
    parsed = yaml.safe_load(raw_yaml)
    if not isinstance(parsed, dict):
        raise ValueError("Invalid marts schema.yml: expected a top-level mapping.")

    entries: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for model in parsed.get("models") or ():
        if not isinstance(model, dict):
            continue
        name = str(model.get("name") or "").strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        entries.append(
            {
                "name": name,
                "kind": "model",
                "source_name": "",
                "source_schema": "",
                "raw": model,
            }
        )

    for source in parsed.get("sources") or ():
        if not isinstance(source, dict):
            continue
        source_name = str(source.get("name") or "").strip()
        source_schema = str(source.get("schema") or "").strip()
        for table in source.get("tables") or ():
            if not isinstance(table, dict):
                continue
            name = str(table.get("name") or "").strip()
            if not name or name in seen_names:
                continue
            seen_names.add(name)
            entries.append(
                {
                    "name": name,
                    "kind": "source",
                    "source_name": source_name,
                    "source_schema": source_schema,
                    "raw": table,
                }
            )

    return parsed, entries


def _column_has_unique_test(column: dict[str, Any]) -> bool:
    """Return True if a schema.yml column configures a `unique` test."""
    for tests_key in ("tests", "data_tests"):
        for test_item in column.get(tests_key) or ():
            if isinstance(test_item, str) and test_item.strip() == "unique":
                return True
            if isinstance(test_item, dict) and "unique" in test_item:
                return True
    return False


def _extract_primary_keys(columns: Sequence[Any]) -> list[str]:
    """Extract primary key column names marked with a `unique` dbt test."""
    pks: list[str] = []
    for col in columns:
        if not isinstance(col, dict):
            continue
        col_name = str(col.get("name") or "").strip()
        if col_name and _column_has_unique_test(col):
            pks.append(col_name)
    return pks


def _extract_time_columns(columns: Sequence[Any]) -> list[str]:
    """Extract JST timestamp/date columns from schema.yml column metadata."""
    time_cols: list[str] = []
    for col in columns:
        if not isinstance(col, dict):
            continue
        col_name = str(col.get("name") or "").strip()
        if not col_name:
            continue
        data_type = str(col.get("data_type") or "").strip().lower()
        has_time_name = col_name.endswith(("_at_jst", "_date_jst")) or col_name == "date_day"
        if has_time_name or data_type in _TIME_COLUMN_DATA_TYPES or bool(col.get("granularity")):
            time_cols.append(col_name)
    return time_cols


def _truncate_text_snippet(text: str, max_chars: int) -> str:
    """Truncate text cleanly to at most max_chars characters."""
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    return text[: max_chars - 3].rstrip() + "..."


def _truncate_catalog_description(
    description: str,
    max_chars: int = _CATALOG_DESCRIPTION_MAX_CHARS,
) -> str:
    """Normalize whitespace and keep compact bilingual [JA]/[EN] summary within max_chars."""
    cleaned = re.sub(r"\s+", " ", str(description or "")).strip()
    if not cleaned:
        return "-"
    if len(cleaned) <= max_chars:
        return cleaned

    en_idx = cleaned.find("[EN]")
    ja_idx = cleaned.find("[JA]")
    if ja_idx != -1 and en_idx > ja_idx:
        ja_part = cleaned[ja_idx:en_idx].strip()
        en_part = cleaned[en_idx:].strip()
        half_budget = max(24, (max_chars - 1) // 2)
        ja_short = _truncate_text_snippet(ja_part, half_budget)
        en_short = _truncate_text_snippet(en_part, max_chars - len(ja_short) - 1)
        return f"{ja_short} {en_short}"

    return _truncate_text_snippet(cleaned, max_chars)


def validate_schema_table_names(table_names: Any) -> list[str]:
    """Validate optional schema table_names list (max 8, valid identifiers, deduplicated)."""
    if table_names is None:
        return []
    if isinstance(table_names, (str, bytes, bytearray)) or not isinstance(table_names, Sequence):
        raise ValueError("table_names must be a list of table name strings.")
    if len(table_names) > MAX_SCHEMA_TABLE_NAMES:
        raise ValueError(
            f"Too many table_names requested ({len(table_names)} > max {MAX_SCHEMA_TABLE_NAMES})."
        )

    deduped: list[str] = []
    seen: set[str] = set()
    for raw_name in table_names:
        if not isinstance(raw_name, str):
            raise ValueError(f"Invalid table name type {type(raw_name).__name__}: expected string.")
        cleaned = raw_name.strip()
        if not cleaned or not _VALID_IDENT_RE.match(cleaned):
            raise ValueError(
                f"Invalid table identifier {raw_name!r}: must match {_VALID_IDENT_RE.pattern}."
            )
        if cleaned not in seen:
            seen.add(cleaned)
            deduped.append(cleaned)
    return deduped


def load_dbt_schema_catalog(schema_text: str | None = None) -> str:
    """Return a compact table-level catalog of marts models/sources with PK and time columns."""
    _, entries = _parse_marts_schema_entries(schema_text=schema_text)
    lines = [
        f"### dbt `{ALLOWED_DATASET}` Table Catalog ({len(entries)} tables)",
        (
            f"Pass `table_names=[...]` (max {MAX_SCHEMA_TABLE_NAMES}) to `get_dbt_schema` "
            "to retrieve full column definitions, data types, and accepted_values."
        ),
        "",
    ]
    for entry in entries:
        raw = entry["raw"]
        columns = raw.get("columns") or ()
        pk_cols = _extract_primary_keys(columns)
        time_cols = _extract_time_columns(columns)
        pk_text = ", ".join(pk_cols) if pk_cols else "-"
        time_text = ", ".join(time_cols) if time_cols else "-"
        desc_text = _truncate_catalog_description(str(raw.get("description") or ""))
        kind_tag = "model" if entry["kind"] == "model" else f"source:{entry['source_name']}"
        lines.append(
            f"- `{entry['name']}` ({kind_tag}) | pk: `{pk_text}` | "
            f"time: `{time_text}` | {desc_text}"
        )
    return "\n".join(lines)


def load_dbt_schema_for_tables(
    table_names: Sequence[str] | None,
    schema_text: str | None = None,
) -> str:
    """Return full YAML column definitions for selected marts tables, or catalog if empty."""
    cleaned_names = validate_schema_table_names(table_names)
    if not cleaned_names:
        return load_dbt_schema_catalog(schema_text=schema_text)

    parsed, entries = _parse_marts_schema_entries(schema_text=schema_text)
    by_name = {entry["name"]: entry for entry in entries}
    available_tables = [entry["name"] for entry in entries]

    matched_models: list[dict[str, Any]] = []
    matched_sources_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    unknown_tables: list[str] = []

    for name in cleaned_names:
        entry = by_name.get(name)
        if entry is None:
            unknown_tables.append(name)
            continue
        if entry["kind"] == "model":
            matched_models.append(entry["raw"])
        else:
            src_key = (entry["source_name"], entry["source_schema"])
            matched_sources_by_key.setdefault(src_key, []).append(entry["raw"])

    payload: dict[str, Any] = {"version": parsed.get("version", 2)}
    if matched_models:
        payload["models"] = matched_models
    if matched_sources_by_key:
        payload["sources"] = [
            {
                "name": src_name,
                **({"schema": src_schema} if src_schema else {}),
                "tables": tables,
            }
            for (src_name, src_schema), tables in matched_sources_by_key.items()
        ]
    if unknown_tables:
        payload["unknown_tables"] = unknown_tables
        payload["available_tables"] = available_tables

    return yaml.safe_dump(payload, sort_keys=False, allow_unicode=True).strip()


def extract_sql(raw_text: str) -> str:
    """Strip optional markdown code fences and surrounding whitespace from SQL."""
    text = raw_text.strip()
    fence_match = re.match(
        r"^```(?:sql|bigquery)?\s*\n?([\s\S]*?)\n?```$",
        text,
        re.IGNORECASE,
    )
    if fence_match:
        return fence_match.group(1).strip()
    return text


def _strip_comments_and_strings(sql: str) -> str:
    """Replace string literals and SQL comments with spaces for safe inspection."""
    sanitized = _COMMENT_AND_STRING_RE.sub(" ", sql)
    if "/*" in sanitized:
        raise SqlValidationError("Unclosed block comment ('/*') is not allowed.")
    return sanitized.strip()


class _TableScopeBigQuery(BigQuery):
    """BigQuery dialect without the sqlglot conveniences that could hide a table from the check."""

    class Tokenizer(BigQuery.Tokenizer):
        # BigQuery has no `#>` operators (`#` always starts a comment) and no Jinja syntax. Reading
        # them differently from BigQuery would mean checking other SQL than the one executed.
        # Pipe syntax (`|>`) is refused: sqlglot drops some clauses, and their tables, rewriting it.
        KEYWORDS = {
            key: token
            for key, token in BigQuery.Tokenizer.KEYWORDS.items()
            if key != "|>" and not any(char in key for char in "#{}")
        }

    class Parser(BigQuery.Parser):
        # Keep `FROM t AS a, a.b` as a table: the stock parser turns it into an implicit UNNEST,
        # so an alias named after a project or dataset could disguise a real table.
        SUPPORTS_IMPLICIT_UNNEST = False


# sqlglot adds Jinja comments to every dialect after class creation; BigQuery has none.
_TableScopeBigQuery.Tokenizer._COMMENTS.pop("{#", None)


def extract_table_references(sql: str) -> list[tuple[str, str, str]]:
    """Return every (project, dataset, table) read by a query; project is "" when omitted.

    Works on the BigQuery syntax tree, so comma joins, nested joins and subqueries are all
    covered. Anything that cannot be resolved to a plain table name raises instead of passing.
    """
    try:
        statements = parse_sql(sql, read=_TableScopeBigQuery)
    except Exception as exc:  # sqlglot also leaks AttributeError etc. on some input; fail closed
        raise SqlValidationError("SQL could not be parsed as BigQuery Standard SQL.") from exc

    if len(statements) != 1:
        raise SqlSecurityError("Multiple SQL statements are not allowed.")
    root = statements[0]
    if not isinstance(root, sql_exp.Query):
        raise SqlSecurityError("Only read-only queries starting with SELECT or WITH are allowed.")

    cte_names = {cte.alias.lower() for cte in root.find_all(sql_exp.CTE)}
    references: list[tuple[str, str, str]] = []
    for node in root.find_all(sql_exp.Table):
        if not isinstance(node.this, sql_exp.Identifier):
            raise SqlValidationError(
                f"Unsupported table expression '{node.sql(dialect='bigquery')}'."
            )
        if not node.db:
            if node.name.lower() in cte_names:
                continue
            raise SqlValidationError(
                f"Unqualified table reference '{node.name}'. "
                f"Must reference `<project>.{ALLOWED_DATASET}.<table>`."
            )
        references.append((node.catalog, node.db, node.name))
    return references


def validate_read_only_sql(
    sql: str,
    project_id: str,
    *,
    allow_bqml: bool = True,
) -> str:
    """Validate that SQL is single-statement, read-only, non-SELECT*, and marts-scoped."""
    cleaned = extract_sql(sql).strip()
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].rstrip()
    if not cleaned:
        raise SqlValidationError("Generated SQL is empty.")

    sanitized = _strip_comments_and_strings(cleaned)
    if not sanitized:
        raise SqlValidationError("Generated SQL contains no executable statements.")

    if ";" in sanitized:
        raise SqlSecurityError("Multiple SQL statements are not allowed.")

    if not re.match(r"^(?:SELECT|WITH)\b", sanitized, re.IGNORECASE):
        raise SqlSecurityError("Only read-only queries starting with SELECT or WITH are allowed.")

    forbidden_match = _FORBIDDEN_KEYWORD_RE.search(sanitized)
    if forbidden_match:
        raise SqlSecurityError(
            f"Forbidden SQL keyword detected: {forbidden_match.group(0).upper()}."
        )

    if re.search(r"\bINFORMATION_SCHEMA\b", sanitized, re.IGNORECASE):
        raise SqlSecurityError("Access to INFORMATION_SCHEMA is not allowed.")

    if _SELECT_STAR_RE.search(sanitized) or _COMMA_STAR_RE.search(sanitized):
        raise SqlValidationError("SELECT * is prohibited; specify explicit column names.")

    references = extract_table_references(cleaned)
    for project, dataset, table in references:
        if project and project != project_id:
            raise SqlSecurityError(f"Cross-project query blocked: '{project}' != '{project_id}'.")
        if dataset != ALLOWED_DATASET:
            raise SqlSecurityError(
                f"Only dataset '{ALLOWED_DATASET}' may be queried (got '{dataset}')."
            )
        if not _VALID_IDENT_RE.match(table):
            raise SqlValidationError(f"Invalid table identifier: '{table}'.")
        if not allow_bqml and table.lower().startswith("mart_ml_"):
            raise SqlValidationError(BQML_DISABLED_ERROR_MESSAGE)

    if not references:
        raise SqlValidationError(
            f"Query must reference at least one table in `{project_id}.{ALLOWED_DATASET}`."
        )

    return cleaned


def _parse_positive_finite_float(raw_value: Any) -> float | None:
    """Parse a finite positive float, returning None for invalid or non-positive values."""
    if isinstance(raw_value, bool):
        return None
    try:
        parsed = float(raw_value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed <= 0:
        return None
    return parsed


def resolve_llm_timeout_seconds(timeout_seconds: float | None = None) -> float:
    """Resolve LLM request timeout in seconds from explicit arg, env var, or default."""
    if timeout_seconds is not None:
        parsed = _parse_positive_finite_float(timeout_seconds)
        if parsed is None:
            raise ValueError(
                f"timeout_seconds must be a finite positive number, got {timeout_seconds!r}."
            )
        return parsed

    raw_env = os.environ.get("LLM_TIMEOUT_SECONDS", "").strip()
    if raw_env:
        parsed_env = _parse_positive_finite_float(raw_env)
        if parsed_env is not None:
            return parsed_env
    return LLM_TIMEOUT_SECONDS


def _accepts_kwarg(func: Any, kwarg_name: str) -> bool:
    """Return True if func accepts the given keyword argument or **kwargs."""
    try:
        params = inspect.signature(func).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        or (
            param.name == kwarg_name
            and param.kind
            in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            )
        )
        for param in params
    )


def _filter_supported_kwargs(func: Any, candidate_kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """Return subset of candidate_kwargs accepted by func (or all if **kwargs exists)."""
    return {key: val for key, val in candidate_kwargs.items() if _accepts_kwarg(func, key)}


def _accepts_timeout_kwarg(func: Any) -> bool:
    """Return True if func accepts a `timeout_seconds` keyword argument or **kwargs."""
    return _accepts_kwarg(func, "timeout_seconds")


def call_with_optional_timeout(
    func: Any,
    *args: Any,
    timeout_seconds: float | None = None,
    **kwargs: Any,
) -> Any:
    """Invoke func, passing timeout_seconds only when non-None and accepted by func."""
    if timeout_seconds is not None and _accepts_timeout_kwarg(func):
        kwargs["timeout_seconds"] = timeout_seconds
    return func(*args, **kwargs)


def _is_ip_literal(hostname: str) -> bool:
    """Return True if hostname parses as a literal IPv4 or IPv6 address."""
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return True


def _validate_and_resolve_llm_url(
    url: str,
    *,
    resolve_dns: bool = True,
    reject_query_fragment: bool = True,
) -> tuple[str, str, int, tuple[str, ...]]:
    """Validate an HTTPS LLM URL against SSRF and return (url, hostname, port, public_ips)."""
    if not isinstance(url, str):
        raise ValueError("LLM base URL must be a string.")
    candidate = url.strip()
    if not candidate:
        raise ValueError("LLM base URL must not be empty.")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in candidate):
        raise ValueError("LLM base URL must not contain whitespace or control characters.")

    try:
        parsed = urllib.parse.urlsplit(candidate)
    except ValueError as exc:
        raise ValueError("LLM base URL is malformed.") from exc

    if parsed.scheme.lower() != "https":
        raise ValueError("LLM base URL must use the https:// scheme.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("LLM base URL must not contain embedded credentials (userinfo).")
    if reject_query_fragment and (parsed.query or parsed.fragment):
        raise ValueError("LLM base URL must not contain query parameters or fragments.")

    raw_hostname = parsed.hostname
    if not raw_hostname:
        raise ValueError("LLM base URL must include a valid hostname.")

    hostname = raw_hostname.strip().rstrip(".").lower()
    if not hostname:
        raise ValueError("LLM base URL must include a valid hostname.")
    if "%" in hostname:
        raise ValueError("LLM base URL hostname must not contain a scoped IPv6 zone identifier.")

    try:
        port = 443 if parsed.port is None else parsed.port
    except ValueError as exc:
        raise ValueError("LLM base URL contains an invalid port.") from exc
    if port <= 0 or port > 65535:
        raise ValueError("LLM base URL contains an out-of-range port.")

    if hostname in _notifier._FORBIDDEN_HOSTNAMES or hostname.endswith(
        _notifier._FORBIDDEN_HOST_SUFFIXES
    ):
        raise ValueError("LLM base URL hostname points to a forbidden local or internal domain.")

    is_ip = False
    resolved_ips: list[str] = []
    try:
        _notifier._ensure_public_ip(hostname)
        is_ip = True
        resolved_ips.append(hostname)
    except ValueError as exc:
        if _is_ip_literal(hostname):
            raise ValueError("LLM base URL target IP address must be globally routable.") from exc

    if resolve_dns:
        try:
            addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ValueError("LLM base URL hostname DNS resolution failed.") from exc
        if not addr_infos:
            raise ValueError("LLM base URL hostname DNS resolution returned no addresses.")
        dns_ips: list[str] = []
        for info in addr_infos:
            sockaddr = info[4]
            if not sockaddr:
                raise ValueError("LLM base URL hostname DNS resolution returned an invalid entry.")
            ip_str = str(sockaddr[0])
            try:
                _notifier._ensure_public_ip(ip_str)
            except ValueError as exc:
                raise ValueError(
                    "LLM base URL hostname resolved to a non-public IP address."
                ) from exc
            if ip_str not in dns_ips:
                dns_ips.append(ip_str)
        resolved_ips = dns_ips
    elif not is_ip and "." not in hostname:
        raise ValueError("LLM base URL hostname must be a fully qualified domain name.")

    return candidate.rstrip("/"), hostname, port, tuple(resolved_ips)


def validate_llm_base_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate an HTTPS OpenAI-compatible LLM base URL against SSRF and unsafe schemes."""
    cleaned_url, _, _, _ = _validate_and_resolve_llm_url(
        url,
        resolve_dns=resolve_dns,
        reject_query_fragment=True,
    )
    return cleaned_url


class _SafeLlmHttpTransport(httpx.HTTPTransport):
    """SSRF-hardened HTTPTransport pinning verified public IPs and blocking 3xx redirects."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.userinfo:
            raise ValueError("LLM request URL must not contain embedded credentials (userinfo).")
        origin_url = urllib.parse.urlunsplit(
            (request.url.scheme, request.url.netloc.decode("ascii"), "", "", "")
        )
        _, hostname, port, resolved_ips = _validate_and_resolve_llm_url(
            origin_url,
            resolve_dns=True,
            reject_query_fragment=True,
        )
        pinned_request = request
        if resolved_ips and not _is_ip_literal(hostname):
            pinned_ip = resolved_ips[0]
            host_header = hostname if port == 443 else f"{hostname}:{port}"
            headers = request.headers.copy()
            if "host" not in {k.lower() for k in headers}:
                headers["Host"] = host_header
            extensions = dict(request.extensions)
            extensions.setdefault("sni_hostname", hostname)
            pinned_request = httpx.Request(
                method=request.method,
                url=request.url.copy_with(host=pinned_ip),
                headers=headers,
                stream=request.stream,
                extensions=extensions,
            )

        response = super().handle_request(pinned_request)
        if 300 <= response.status_code < 400:
            response.close()
            raise ValueError(
                f"LLM endpoint HTTP redirect ({response.status_code}) blocked for SSRF protection."
            )
        return response


def _create_safe_openai_http_client(timeout_seconds: float | None = None) -> httpx.Client:
    """Create a redirect-disabled, IP-pinned httpx.Client for OpenAI-compatible endpoints."""
    resolved_timeout = resolve_llm_timeout_seconds(timeout_seconds)
    return httpx.Client(
        follow_redirects=False,
        timeout=resolved_timeout,
        transport=_SafeLlmHttpTransport(),
    )


@dataclass(frozen=True)
class LlmByokConfig:
    """Session-only in-memory BYOK credentials (API key never exposed in repr/str/logs)."""

    provider: str
    api_key: str = field(repr=False)
    base_url: str = ""
    model: str = ""

    def __post_init__(self) -> None:
        normalized_provider = str(self.provider or "").strip().lower()
        if normalized_provider not in SUPPORTED_LLM_PROVIDERS:
            supported = ", ".join(SUPPORTED_LLM_PROVIDERS)
            raise ValueError(
                f"Unsupported LLM provider '{normalized_provider}'. Expected one of: {supported}."
            )
        cleaned_key = str(self.api_key or "").strip()
        if not cleaned_key:
            raise ValueError("BYOK API key must not be empty.")
        cleaned_url = str(self.base_url or "").strip()
        if cleaned_url:
            cleaned_url = validate_llm_base_url(cleaned_url, resolve_dns=False)
        elif normalized_provider == "custom":
            raise ValueError("Custom OpenAI-compatible provider requires an HTTPS base_url.")
        cleaned_model = str(self.model or "").strip()
        if normalized_provider == "custom" and not cleaned_model:
            raise ValueError("Custom OpenAI-compatible provider requires a model name.")
        object.__setattr__(self, "provider", normalized_provider)
        object.__setattr__(self, "api_key", cleaned_key)
        object.__setattr__(self, "base_url", cleaned_url)
        object.__setattr__(self, "model", cleaned_model)

    def __str__(self) -> str:
        return (
            f"LlmByokConfig(provider={self.provider!r}, "
            f"base_url={self.base_url!r}, model={self.model!r}, api_key='[REDACTED]')"
        )


def _get_first_env(env_vars: Sequence[str]) -> str:
    """Return the first non-empty stripped environment variable value from env_vars."""
    for name in env_vars:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    return ""


def is_server_provider_configured(provider: str) -> bool:
    """Return True when server environment credentials are configured for provider."""
    normalized = str(provider or "").strip().lower()
    spec = LLM_PROVIDER_REGISTRY.get(normalized)
    if spec is None:
        return False
    if normalized == "gemini":
        if _get_first_env(spec.api_key_env_vars):
            return True
        vertex_flag = os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "").strip().lower()
        return vertex_flag in {"true", "1", "yes"}
    if not _get_first_env(spec.api_key_env_vars):
        return False
    if spec.requires_custom_base_url:
        raw_url = os.environ.get(spec.base_url_env_var, "").strip()
        if not raw_url:
            return False
        try:
            validate_llm_base_url(raw_url, resolve_dns=False)
        except ValueError:
            return False
    if spec.requires_custom_model:
        if not os.environ.get(spec.model_env_var, "").strip():
            return False
    return True


def list_configured_server_providers() -> tuple[str, ...]:
    """Return supported LLM providers that currently have valid server-side configuration."""
    return tuple(p for p in SUPPORTED_LLM_PROVIDERS if is_server_provider_configured(p))


def resolve_provider_model(
    provider: str,
    *,
    model_override: str | None = None,
    synthesis: bool = False,
) -> str:
    """Resolve effective model name for provider from override, env vars, or registry default."""
    normalized = str(provider or "").strip().lower()
    spec = LLM_PROVIDER_REGISTRY.get(normalized)
    if spec is None:
        supported = ", ".join(SUPPORTED_LLM_PROVIDERS)
        raise ValueError(f"Unsupported LLM_PROVIDER '{normalized}'. Expected one of: {supported}.")
    override = str(model_override or "").strip()
    if override:
        return override
    if synthesis and spec.synthesis_model_env_var:
        synth = os.environ.get(spec.synthesis_model_env_var, "").strip()
        if synth:
            return synth
    if normalized == "gemini":
        return os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    if normalized == "deepseek":
        return os.environ.get("DEEPSEEK_MODEL", "").strip() or DEEPSEEK_MODEL
    if spec.model_env_var:
        env_model = os.environ.get(spec.model_env_var, "").strip()
        if env_model:
            return env_model
    return spec.default_model


def resolve_openai_compat_config(
    provider: str,
    *,
    byok_config: LlmByokConfig | None = None,
    model_override: str | None = None,
    synthesis: bool = False,
    resolve_dns: bool = True,
) -> tuple[str, str, str]:
    """Resolve (api_key, base_url, model_name) for an OpenAI-compatible provider."""
    normalized = str(provider or "").strip().lower()
    spec = LLM_PROVIDER_REGISTRY.get(normalized)
    if spec is None or spec.protocol != "openai_compatible":
        raise ValueError(f"Provider '{normalized}' is not an OpenAI-compatible provider.")

    if byok_config is not None:
        if byok_config.provider != normalized:
            raise ValueError(
                f"BYOK provider '{byok_config.provider}' does not match requested '{normalized}'."
            )
        api_key = byok_config.api_key
        if byok_config.base_url:
            base_url = validate_llm_base_url(byok_config.base_url, resolve_dns=resolve_dns)
        elif spec.requires_custom_base_url:
            raise ValueError(f"Provider '{normalized}' requires an HTTPS base_url.")
        else:
            base_url = spec.default_base_url
        model_name = (
            str(model_override or "").strip() or byok_config.model.strip() or spec.default_model
        )
        if not model_name:
            raise ValueError(f"Provider '{normalized}' requires a model name.")
        return api_key, base_url, model_name

    api_key = _get_first_env(spec.api_key_env_vars)
    if not api_key:
        raise RuntimeError(f"{spec.api_key_env_vars[0]} environment variable is not set.")
    if spec.requires_custom_base_url:
        raw_base_url = os.environ.get(spec.base_url_env_var, "").strip()
        if not raw_base_url:
            raise RuntimeError(f"{spec.base_url_env_var} environment variable is not set.")
        base_url = validate_llm_base_url(raw_base_url, resolve_dns=resolve_dns)
    else:
        base_url = spec.default_base_url
    model_name = resolve_provider_model(
        normalized,
        model_override=model_override,
        synthesis=synthesis,
    )
    if not model_name:
        raise RuntimeError(f"{spec.model_env_var} environment variable is not set.")
    return api_key, base_url, model_name


def _get_llm_provider() -> str:
    """Resolve and validate the configured primary LLM provider."""
    provider = (
        os.environ.get("LLM_PROVIDER", DEFAULT_LLM_PROVIDER).strip().lower() or DEFAULT_LLM_PROVIDER
    )
    if provider not in SUPPORTED_LLM_PROVIDERS:
        supported = ", ".join(SUPPORTED_LLM_PROVIDERS)
        raise ValueError(f"Unsupported LLM_PROVIDER '{provider}'. Expected one of: {supported}.")
    return provider


def _call_openai_compatible(
    provider: str,
    prompt: str,
    temperature: float,
    timeout_seconds: float | None = None,
    *,
    byok_config: LlmByokConfig | None = None,
    model_override: str | None = None,
) -> tuple[str, str]:
    """Invoke any registered OpenAI-compatible chat completion API and return (text, model)."""
    resolved_timeout = resolve_llm_timeout_seconds(timeout_seconds)
    api_key, base_url, model_name = resolve_openai_compat_config(
        provider,
        byok_config=byok_config,
        model_override=model_override,
        synthesis=False,
        resolve_dns=True,
    )
    http_client: httpx.Client | None = None
    client_kwargs: dict[str, Any] = {
        "base_url": base_url,
        "api_key": api_key,
        "timeout": resolved_timeout,
    }
    try:
        if _accepts_kwarg(OpenAI, "http_client"):
            http_client = _create_safe_openai_http_client(resolved_timeout)
            client_kwargs["http_client"] = http_client
        client = OpenAI(**client_kwargs)
        response = client.chat.completions.create(
            model=model_name,
            temperature=temperature,
            messages=[{"role": "user", "content": prompt}],
        )
    finally:
        if http_client is not None:
            http_client.close()
    if not getattr(response, "choices", None):
        raise RuntimeError(f"Unexpected {provider} response: {type(response).__name__}")
    content = (response.choices[0].message.content or "").strip()
    if not content:
        raise RuntimeError(f"{provider} returned an empty response.")
    return content, model_name


def _call_deepseek(
    prompt: str,
    temperature: float,
    timeout_seconds: float | None = None,
) -> str:
    """Invoke DeepSeek chat completion API via the unified OpenAI-compatible path."""
    content, _ = _call_openai_compatible(
        "deepseek",
        prompt,
        temperature,
        timeout_seconds=timeout_seconds,
    )
    return content


def _get_gemini_model() -> str:
    """Resolve the configured Gemini model name, defaulting to the latest Flash model."""
    return resolve_provider_model("gemini")


def _call_gemini(
    prompt: str,
    temperature: float,
    timeout_seconds: float | None = None,
    *,
    api_key: str | None = None,
    model_override: str | None = None,
) -> str:
    """Invoke Gemini generate_content API via google-genai."""
    resolved_timeout = resolve_llm_timeout_seconds(timeout_seconds)
    timeout_ms = max(1, int(round(resolved_timeout * 1000)))
    client_kwargs: dict[str, Any] = {
        "http_options": genai.types.HttpOptions(timeout=timeout_ms),
    }
    if api_key is not None and api_key.strip():
        client_kwargs["api_key"] = api_key.strip()
        # Explicitly disable Vertex AI inheritance when GOOGLE_GENAI_USE_VERTEXAI=true is set.
        client_kwargs["vertexai"] = False
    client = genai.Client(**client_kwargs)
    model_name = resolve_provider_model("gemini", model_override=model_override)
    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=genai.types.GenerateContentConfig(temperature=temperature),
    )
    content = (response.text or "").strip()
    if not content:
        raise RuntimeError("Gemini returned an empty response.")
    return content


def _is_gemini_fallback_error(exc: Exception) -> bool:
    """Check whether a Gemini exception represents a 503/429 or timeout error."""
    if isinstance(exc, TimeoutError):
        return True
    if any("timeout" in cls.__name__.lower() for cls in type(exc).__mro__):
        return True
    if getattr(exc, "code", None) in {429, 503, 504}:
        return True
    if getattr(exc, "status_code", None) in {429, 503, 504}:
        return True
    err_upper = str(exc).upper()
    return any(
        token in err_upper
        for token in (
            "503",
            "UNAVAILABLE",
            "429",
            "RESOURCE_EXHAUSTED",
            "504",
            "TIMEOUT",
            "TIMED OUT",
            "DEADLINE_EXCEEDED",
        )
    )


@dataclass(frozen=True)
class LLMResult:
    """Response payload paired with the actual responding provider and model."""

    text: str
    provider: str
    model: str
    used_fallback: bool = False


def call_llm_with_meta(
    prompt: str,
    temperature: float = 0.0,
    provider: str | None = None,
    timeout_seconds: float | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    *,
    byok_config: LlmByokConfig | None = None,
    model_override: str | None = None,
) -> LLMResult:
    """Call the configured or BYOK LLM provider with 503/429 fallback and return metadata."""
    if byok_config is not None:
        if provider is not None and provider.strip().lower() != byok_config.provider:
            raise ValueError(
                f"BYOK provider '{byok_config.provider}' does not match requested "
                f"provider '{provider.strip().lower()}'."
            )
        resolved_provider = byok_config.provider
    elif provider is not None:
        resolved_provider = provider.strip().lower()
        if resolved_provider not in SUPPORTED_LLM_PROVIDERS:
            supported = ", ".join(SUPPORTED_LLM_PROVIDERS)
            raise ValueError(
                f"Unsupported LLM_PROVIDER '{resolved_provider}'. Expected one of: {supported}."
            )
    else:
        resolved_provider = _get_llm_provider()

    resolved_timeout = resolve_llm_timeout_seconds(timeout_seconds)
    effective_temperature = min(max(0.0, float(temperature)), MAX_ANALYTICAL_TEMPERATURE)
    spec = LLM_PROVIDER_REGISTRY[resolved_provider]

    if spec.protocol == "openai_compatible":
        if resolved_provider == "deepseek" and byok_config is None and model_override is None:
            text = call_with_optional_timeout(
                _call_deepseek,
                prompt,
                effective_temperature,
                timeout_seconds=resolved_timeout,
            )
            return LLMResult(
                text=text,
                provider="deepseek",
                model=resolve_provider_model("deepseek"),
                used_fallback=False,
            )
        text, used_model = call_with_optional_timeout(
            _call_openai_compatible,
            resolved_provider,
            prompt,
            effective_temperature,
            timeout_seconds=resolved_timeout,
            byok_config=byok_config,
            model_override=model_override,
        )
        return LLMResult(
            text=text,
            provider=resolved_provider,
            model=used_model,
            used_fallback=False,
        )

    effective_model = (
        str(model_override or "").strip()
        or (byok_config.model.strip() if byok_config is not None else "")
        or _get_gemini_model()
    )
    gemini_extra: dict[str, Any] = {}
    if byok_config is not None:
        gemini_extra["api_key"] = byok_config.api_key
    if model_override is not None or (byok_config is not None and byok_config.model):
        gemini_extra["model_override"] = effective_model
    gemini_extra = _filter_supported_kwargs(_call_gemini, gemini_extra)

    try:
        return LLMResult(
            text=call_with_optional_timeout(
                _call_gemini,
                prompt,
                effective_temperature,
                timeout_seconds=resolved_timeout,
                **gemini_extra,
            ),
            provider="gemini",
            model=effective_model,
            used_fallback=False,
        )
    except Exception as exc:
        if byok_config is not None:
            # Never fall back to platform-hosted keys when the user supplied BYOK credentials.
            raise
        if _is_gemini_fallback_error(exc):
            if not _tenant_config.resolve_allow_external_llm_fallback(tenant_config):
                print(
                    "[Fallback Disabled] Gemini API returned 503/429/timeout and external LLM "
                    "fallback to DeepSeek is disabled by tenant/environment policy.",
                    file=sys.stderr,
                )
                raise
            if os.environ.get("DEEPSEEK_API_KEY", "").strip():
                print(
                    f"[Fallback] Gemini API unavailable or timed out ({resolved_timeout:g}s). "
                    "Falling back to DeepSeek..."
                )
                return LLMResult(
                    text=call_with_optional_timeout(
                        _call_deepseek,
                        prompt,
                        effective_temperature,
                        timeout_seconds=resolved_timeout,
                    ),
                    provider="deepseek",
                    model=resolve_provider_model("deepseek"),
                    used_fallback=True,
                )
            print(
                "[Hint] Gemini API returned 503/429/timeout and DEEPSEEK_API_KEY is not set; "
                "set DEEPSEEK_API_KEY to enable automatic fallback.",
                file=sys.stderr,
            )
        raise


def call_llm(
    prompt: str,
    temperature: float = 0.0,
    provider: str | None = None,
    timeout_seconds: float | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    *,
    byok_config: LlmByokConfig | None = None,
    model_override: str | None = None,
) -> str:
    """Call the configured or BYOK LLM provider with automatic 503/429 fallback."""
    candidate_kwargs: dict[str, Any] = {}
    if tenant_config is not None:
        candidate_kwargs["tenant_config"] = tenant_config
    if byok_config is not None:
        candidate_kwargs["byok_config"] = byok_config
    if model_override is not None:
        candidate_kwargs["model_override"] = model_override
    extra_kwargs = (
        _filter_supported_kwargs(call_llm_with_meta, candidate_kwargs) if candidate_kwargs else {}
    )
    return call_with_optional_timeout(
        call_llm_with_meta,
        prompt,
        timeout_seconds=timeout_seconds,
        temperature=temperature,
        provider=provider,
        **extra_kwargs,
    ).text


def format_tenant_context_for_prompt(tenant_cfg: _tenant_config.TenantConfig) -> str:
    """Format non-sensitive active game tenant configuration for LLM prompts."""
    focus_stages = ", ".join(tenant_cfg.focus_stages) if tenant_cfg.focus_stages else "None"
    thresholds = (
        json.dumps(tenant_cfg.alert_thresholds, ensure_ascii=False, sort_keys=True)
        if tenant_cfg.alert_thresholds
        else "{}"
    )
    keywords = (
        ", ".join(tenant_cfg.appstore_watchlist_keywords)
        if tenant_cfg.appstore_watchlist_keywords
        else "None"
    )
    lines = [
        "### Active Game Tenant Context",
        f"- **Game Title (`display_name`)**: "
        f"{tenant_cfg.display_name} (`game_id={tenant_cfg.game_id}`)",
        f"- **Base Currency (`base_currency`)**: {tenant_cfg.base_currency}",
        f"- **Timezone (`timezone`)**: {tenant_cfg.timezone}",
        f"- **Focus Stages (`focus_stages`)**: {focus_stages}",
        f"- **Alert Thresholds (`alert_thresholds`)**: `{thresholds}`",
        f"- **App Store Watchlist Keywords**: {keywords}",
    ]
    if not bool(getattr(tenant_cfg, "enable_bqml", True)):
        lines.append(
            "- **BigQuery ML Predictions (`enable_bqml`)**: Disabled — "
            "BQML 予測テーブル（`mart_ml_*`）は無効です。"
            "`mart_ml_player_churn_scores` および `mart_ml_kpi_forecast` を"
            "クエリしないでください。"
        )
    return "\n".join(lines)


def _format_dynamic_knowledge_base(
    dynamic_kb_docs: Sequence[Mapping[str, str] | tuple[str, str]] | None,
) -> str:
    """Format tenant-isolated dynamic knowledge base documents for Fast Mode prompts."""
    if not dynamic_kb_docs:
        return ""
    sections: list[str] = []
    for idx, entry in enumerate(dynamic_kb_docs):
        if isinstance(entry, Mapping):
            fname = str(entry.get("filename") or f"doc_{idx + 1}.md").strip()
            content = str(entry.get("content") or "").strip()
        elif isinstance(entry, tuple) and len(entry) >= 2:
            fname = str(entry[0] or f"doc_{idx + 1}.md").strip()
            content = str(entry[1] or "").strip()
        else:
            continue
        if content:
            sections.append(f"--- [Tenant KB Doc: {fname}] ---\n{content}")
    return "\n\n".join(sections)


def build_text_to_sql_prompt(
    project_id: str,
    schema_yml: str,
    question: str,
    game_id: str | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
) -> str:
    """Build the Text-to-SQL prompt enriched with active tenant config and semantic metrics."""
    tenant_cfg = (
        tenant_config
        if tenant_config is not None
        else _tenant_config.load_tenant_config(game_id=game_id)
    )
    tenant_context = format_tenant_context_for_prompt(tenant_cfg)
    semantic_metrics_md = _semantic_layer.format_semantic_metrics_for_prompt()
    bqml_enabled = bool(getattr(tenant_cfg, "enable_bqml", True))
    if bqml_enabled:
        allowed_tables_block = "\n".join(
            [
                f"   - `{project_id}.{ALLOWED_DATASET}.fct_daily_kpi_summary`",
                f"   - `{project_id}.{ALLOWED_DATASET}.fct_game_events`",
                f"   - `{project_id}.{ALLOWED_DATASET}.mart_ai_player_churn_context`",
                f"   - `{project_id}.{ALLOWED_DATASET}.fct_jp_appstore_daily_ranking`",
                f"   - `{project_id}.{ALLOWED_DATASET}.dim_games`",
                f"   - `{project_id}.{ALLOWED_DATASET}.dim_fx_rates`",
                f"   - `{project_id}.{ALLOWED_DATASET}.mart_ml_player_churn_scores`",
                f"   - `{project_id}.{ALLOWED_DATASET}.mart_ml_kpi_forecast`",
            ]
        )
        bqml_rule_line = ""
    else:
        allowed_tables_block = "\n".join(
            [
                f"   - `{project_id}.{ALLOWED_DATASET}.fct_daily_kpi_summary`",
                f"   - `{project_id}.{ALLOWED_DATASET}.fct_game_events`",
                f"   - `{project_id}.{ALLOWED_DATASET}.mart_ai_player_churn_context`",
                f"   - `{project_id}.{ALLOWED_DATASET}.fct_jp_appstore_daily_ranking`",
                f"   - `{project_id}.{ALLOWED_DATASET}.dim_games`",
                f"   - `{project_id}.{ALLOWED_DATASET}.dim_fx_rates`",
            ]
        )
        bqml_rule_line = (
            "\n10. BigQuery ML predictions (`enable_bqml=false`) are DISABLED for this tenant. "
            "NEVER query `mart_ml_player_churn_scores`, `mart_ml_kpi_forecast`, or any "
            "`mart_ml_*` table."
        )

    return f"""You are a senior BigQuery analytics engineer for the mobile game
{tenant_cfg.display_name}.
Convert the user's operations question into a single read-only BigQuery Standard SQL query.

{tenant_context}

### Strict Rules
1. Output ONLY raw BigQuery Standard SQL. Do NOT include markdown fences (```), explanations,
   or comments.
2. The query MUST start with `SELECT` or `WITH` and be strictly read-only.
3. ONLY query tables inside `{project_id}.{ALLOWED_DATASET}` using fully-qualified backticked names:
{allowed_tables_block}
4. NEVER use `SELECT *` or `table.*`. Always list explicit column names (`COUNT(*)` is allowed).
5. Respect the tenant timezone (`{tenant_cfg.timezone}`), base currency
   (`{tenant_cfg.base_currency}`, converted via `dim_fx_rates`), and business definitions in
   the Semantic Layer and schema metadata.
6. Strictly follow the Canonical BigQuery SQL formulas in the Governed Semantic Layer Metrics
   section below (e.g., use `SAFE_DIVIDE` and `NULLIF` for `arppu_jpy`,
   `payer_conversion_rate`, `stage_fail_rate`, and `avg_ltv_jpy` instead of averaging daily ratios).
7. Never query or expose PII; only `user_id` is available and permitted.
8. Add a sensible `LIMIT` (e.g., `LIMIT 50`) when returning row-level player, event,
   or ticket records.
9. For relative time ranges such as "last N days", "最近 N 天", or "直近 N 日", NEVER use
   `CURRENT_DATE()` or `CURRENT_TIMESTAMP()`. Always anchor to the actual latest date present
   in the table (e.g., `ORDER BY metric_date_jst DESC LIMIT N` or filtering relative to
   `MAX(metric_date_jst)` via a subquery/CTE) so static demo datasets do not return 0 rows due
   to date drift.{bqml_rule_line}

{semantic_metrics_md}

### Governed Marts Metadata (dbt schema.yml)
```yaml
{schema_yml}
```

### User Operations Question
{question}
""".strip()


def generate_sql_with_meta(
    project_id: str,
    schema_yml: str,
    question: str,
    provider: str | None = None,
    game_id: str | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    *,
    byok_config: LlmByokConfig | None = None,
    model_override: str | None = None,
) -> LLMResult:
    """Translate a natural-language operations question into BigQuery SQL with metadata."""
    resolved_game_id = tenant_config.game_id if tenant_config is not None else game_id
    prompt = build_text_to_sql_prompt(
        project_id=project_id,
        schema_yml=schema_yml,
        question=question,
        game_id=resolved_game_id,
        tenant_config=tenant_config,
    )
    candidate_kwargs: dict[str, Any] = {}
    if tenant_config is not None:
        candidate_kwargs["tenant_config"] = tenant_config
    if byok_config is not None:
        candidate_kwargs["byok_config"] = byok_config
    if model_override is not None:
        candidate_kwargs["model_override"] = model_override
    extra_kwargs = (
        _filter_supported_kwargs(call_llm_with_meta, candidate_kwargs) if candidate_kwargs else {}
    )
    return call_llm_with_meta(prompt, temperature=0.0, provider=provider, **extra_kwargs)


def generate_sql(
    project_id: str,
    schema_yml: str,
    question: str,
    provider: str | None = None,
    game_id: str | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    *,
    byok_config: LlmByokConfig | None = None,
    model_override: str | None = None,
) -> str:
    """Translate a natural-language operations question into BigQuery SQL."""
    extra_kwargs: dict[str, Any] = {}
    if tenant_config is not None:
        extra_kwargs["tenant_config"] = tenant_config
    if byok_config is not None:
        extra_kwargs["byok_config"] = byok_config
    if model_override is not None:
        extra_kwargs["model_override"] = model_override
    return generate_sql_with_meta(
        project_id,
        schema_yml,
        question,
        provider=provider,
        game_id=game_id,
        **extra_kwargs,
    ).text


def _to_json_safe(value: Any) -> Any:
    """Convert BigQuery row values into JSON-serializable primitives."""
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, list):
        return [_to_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {k: _to_json_safe(v) for k, v in value.items()}
    return value


def run_bigquery_query(
    bq_client: bigquery.Client,
    sql: str,
) -> tuple[list[dict[str, Any]], int, int]:
    """Execute a validated read-only query against BigQuery with a 100MB billing cap."""
    job_config = bigquery.QueryJobConfig(maximum_bytes_billed=MAX_BYTES_BILLED)
    query_job = bq_client.query(sql, job_config=job_config)
    rows = [{key: _to_json_safe(val) for key, val in row.items()} for row in query_job.result()]
    bytes_processed = int(query_job.total_bytes_processed or 0)
    bytes_billed = int(query_job.total_bytes_billed or 0)
    return rows, bytes_processed, bytes_billed


run_safe_query = run_bigquery_query


def _resolve_kb_paths(
    game_id: str | None = None,
    *,
    project_root: Path | None = None,
) -> tuple[Path, Path]:
    """Resolve benchmarks file and internal_docs dir via tenant_config or monkeypatched globals."""
    if (
        game_id is None
        and project_root is None
        and (
            KNOWLEDGE_BASE_DIR != _DEFAULT_KB_DIR
            or GAME_OPS_BENCHMARKS_PATH != _DEFAULT_BENCHMARKS_PATH
            or INTERNAL_DOCS_DIR != _DEFAULT_INTERNAL_DOCS_DIR
        )
    ):
        benchmarks_path = (
            GAME_OPS_BENCHMARKS_PATH
            if GAME_OPS_BENCHMARKS_PATH != _DEFAULT_BENCHMARKS_PATH
            else KNOWLEDGE_BASE_DIR / "game_ops_benchmarks.md"
        )
        internal_docs_dir = (
            INTERNAL_DOCS_DIR
            if INTERNAL_DOCS_DIR != _DEFAULT_INTERNAL_DOCS_DIR
            else KNOWLEDGE_BASE_DIR / "internal_docs"
        )
        return benchmarks_path, internal_docs_dir

    tenant_cfg = _tenant_config.load_tenant_config(game_id=game_id, project_root=project_root)
    return tenant_cfg.game_ops_benchmarks_path, tenant_cfg.internal_docs_dir


def load_game_ops_benchmarks(
    game_id: str | None = None,
    *,
    project_root: Path | None = None,
) -> str:
    """Load optional static game operations benchmarks Markdown for the active tenant."""
    benchmarks_path, _ = _resolve_kb_paths(game_id=game_id, project_root=project_root)
    if not benchmarks_path.is_file():
        return ""
    try:
        return benchmarks_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        print(
            f"[Warning] Failed to read {benchmarks_path.name}: {exc}",
            file=sys.stderr,
        )
        return ""


def load_knowledge_base(
    game_id: str | None = None,
    *,
    project_root: Path | None = None,
) -> str:
    """Load game_ops_benchmarks.md and all internal_docs/*.md files for the active tenant."""
    benchmarks_path, internal_docs_dir = _resolve_kb_paths(
        game_id=game_id,
        project_root=project_root,
    )
    sections: list[str] = []

    if game_id is None and project_root is None:
        benchmarks = load_game_ops_benchmarks()
    else:
        benchmarks = load_game_ops_benchmarks(game_id=game_id, project_root=project_root)
    if benchmarks:
        sections.append(f"--- [Benchmark Doc: {benchmarks_path.name}] ---\n{benchmarks}")

    if internal_docs_dir.is_dir():
        for doc_path in sorted(internal_docs_dir.glob("*.md")):
            try:
                content = doc_path.read_text(encoding="utf-8").strip()
            except OSError as exc:
                print(
                    f"[Warning] Failed to read internal doc {doc_path.name}: {exc}",
                    file=sys.stderr,
                )
                continue
            if content:
                sections.append(f"--- [Internal Doc: {doc_path.name}] ---\n{content}")

    return "\n\n".join(sections)


def fetch_jp_appstore_top_grossing_games(limit: int = 20) -> str:
    """Fetch and cache (1h TTL) Japan App Store Top Grossing Games (genre=6014)."""
    resolved_limit = max(1, int(limit))
    now = time.monotonic()
    cached = _APPSTORE_RANKING_CACHE.get(resolved_limit)
    if cached is not None:
        cached_at, cached_text = cached
        if now - cached_at < APPSTORE_CACHE_TTL_SECONDS:
            return cached_text

    url = JP_APPSTORE_RSS_URL_TEMPLATE.format(limit=resolved_limit)
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "LiveOpsAgentPlatform/1.0"},
        )
        with urllib.request.urlopen(req, timeout=APPSTORE_RSS_TIMEOUT_SECONDS) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        entries = payload.get("feed", {}).get("entry", [])
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list) or not entries:
            raise ValueError("App Store RSS feed contained no entries.")

        fetched_at_jst = datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
        lines = [
            f"### Japan App Store Top {min(resolved_limit, len(entries))} Grossing Games "
            f"(genre=6014, Fetched: {fetched_at_jst})"
        ]
        for idx, entry in enumerate(entries[:resolved_limit], start=1):
            name = str(entry.get("im:name", {}).get("label", "Unknown")).strip()
            publisher = str(entry.get("im:artist", {}).get("label", "Unknown")).strip()
            category = str(
                entry.get("category", {}).get("attributes", {}).get("label", "Games")
            ).strip()
            lines.append(f"{idx}. **{name}** — {publisher} (`{category}`)")

        formatted = "\n".join(lines)
        _APPSTORE_RANKING_CACHE[resolved_limit] = (now, formatted)
        return formatted
    except Exception as exc:
        print(
            f"[Warning] Failed to fetch JP App Store Top Grossing RSS: {exc}",
            file=sys.stderr,
        )
        return APPSTORE_FALLBACK_MESSAGE


def summarize_answer_with_meta(
    question: str,
    sql: str,
    rows: list[dict[str, Any]],
    provider: str | None = None,
    game_id: str | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    dynamic_kb_docs: Sequence[Mapping[str, str] | tuple[str, str]] | None = None,
    *,
    byok_config: LlmByokConfig | None = None,
    model_override: str | None = None,
) -> LLMResult:
    """Summarize BigQuery results and provide operations recommendations with metadata."""
    tenant_cfg = (
        tenant_config
        if tenant_config is not None
        else _tenant_config.load_tenant_config(game_id=game_id)
    )
    tenant_context = format_tenant_context_for_prompt(tenant_cfg)
    preview_rows = rows[:MAX_PREVIEW_ROWS]
    raw_rows_json = json.dumps(preview_rows, ensure_ascii=False, indent=2)
    rows_json, masked_count = mask_pii_data(raw_rows_json)
    if masked_count > 0:
        print(f"[Security] Masked {masked_count} PII items before sending to LLM.")

    effective_dynamic_docs = (
        dynamic_kb_docs
        if dynamic_kb_docs is not None
        else getattr(tenant_cfg, "kb_docs_override", None)
    )
    if getattr(tenant_cfg, "is_dynamic", False) or effective_dynamic_docs is not None:
        # Strict multi-tenant isolation: never load built-in static KB for dynamic tenants.
        knowledge_base_md = _format_dynamic_knowledge_base(effective_dynamic_docs)
    else:
        knowledge_base_md = (
            load_knowledge_base()
            if game_id is None and tenant_config is None
            else load_knowledge_base(game_id=tenant_cfg.game_id)
        )
    appstore_ranking_md = fetch_jp_appstore_top_grossing_games()

    knowledge_section = (
        f"\n\n### Internal Knowledge Base & Operational Benchmarks\n{knowledge_base_md}"
        if knowledge_base_md
        else ""
    )

    prompt = f"""You are a senior LiveOps & Data Analyst for the cross-platform game
{tenant_cfg.display_name}.
{tenant_context}

Given the user's question, the executed BigQuery SQL, and the query results:
1. Reply strictly in natural, polished business Japanese ONLY, regardless of the language of
   the user's question (Japanese, Chinese, or English). You may keep standard English metric
   abbreviations, column names, status labels, or internal document filenames (e.g., DAU,
   ARPPU, LTV, SLA, KPI, user_id, High, cs_vip_retention_sop.md), but NEVER output Chinese
   headings, Chinese summary prefixes, or Chinese phrases.
   - **Japanese Mobile Gaming Community Terminology**: Use authentic Japanese mobile gaming
     (ソシャゲ / モバイルゲーム運営) expressions natural to Japanese players and LiveOps teams,
     such as 「虚無期間」「イベントの谷間（凪期間）」「ガチャ更新の端境期」
     「課金モチベーション / 課金控え」「高難度ステージでの詰まり」
     「離脱防止施策 / リテンション対策」「スタミナ消費先・周回目標」.
     Strictly NEVER use Chinese gaming community expressions or their literal kanji calques
     (such as 「長草期」「长草期」「氪金」「劝退」「白嫖」「欧皇」).
2. Summarize the core data conclusions clearly and concisely based strictly on the returned
   rows (if 0 rows were returned, state that clearly and explain possible reasons).
3. Provide concrete, actionable game operations (LiveOps / CS / product) recommendations
   grounded in the observed numbers AND proactively grounded in our internal knowledge base:
   - For high-churn-risk players, VIPs, or open CS tickets, apply the exact response SLAs,
     compensation caps, and retention actions from `cs_vip_retention_sop.md`.
   - For revenue, DAU, or ARPPU trends, connect the analysis to historical lessons from
     `event_postmortem_limited_gacha.md` and upcoming milestones/KPI targets in
     `liveops_roadmap_next_month.md`.
   - Naturally cite the internal source title in Japanese in your response (e.g.,
     "社内の『VIP離脱防止SOP』(cs_vip_retention_sop.md) に基づき…") so the briefing reads
     like an experienced internal LiveOps lead.
4. When the question involves revenue, monetization, ARPPU, LiveOps event performance, or market
   positioning, naturally compare against today's real-time Japan App Store Top Grossing Games
   ranking. If the user only asks about micro-level details such as an individual player's CS
   ticket or bug report, do NOT force-mention the App Store ranking.
Do not invent numbers that are not present in the query results, internal documents, or market
context.

### Anti-Sycophancy & Evidence-Based Objectivity (CRITICAL)
- **Independent Verification of Leading Assumptions**: If the user's question contains a
  presupposition or leading hypothesis, verify it strictly against the returned BigQuery rows
  and internal knowledge base documents before accepting any premise.
- **Politely but Explicitly Refute Contradicted Premises**: If observed data contradicts the
  user's premise, politely and clearly cite the counter-evidence numbers; NEVER agree with or
  build recommendations on a refuted assumption.
- **Explicit Uncertainty When Evidence Is Insufficient**: If rows are empty, sample size is too
  small, or available evidence cannot establish causation, explicitly state
  `データ不足のため断定できません`.
- **Mandatory Two-Sided Structure**: For important attributions and operational recommendations,
  ALWAYS include both explicitly labeled sections:
  - **「根拠データ」**: Supporting observed metrics, dates, and cited internal documents.
  - **「反証・注意点・データ制約」**: Counter-evidence, risks, alternative explanations, and
    data limitations.{knowledge_section}

### Real-Time Market Context (Apple App Store JP)
{appstore_ranking_md}

User Question:
{question}

Executed SQL:
{sql}

Total Rows Returned: {len(rows)} (showing up to {MAX_PREVIEW_ROWS})
Query Results (JSON):
{rows_json}
""".strip()
    candidate_kwargs: dict[str, Any] = {}
    if tenant_config is not None:
        candidate_kwargs["tenant_config"] = tenant_cfg
    if byok_config is not None:
        candidate_kwargs["byok_config"] = byok_config
    if model_override is not None:
        candidate_kwargs["model_override"] = model_override
    extra_kwargs = (
        _filter_supported_kwargs(call_llm_with_meta, candidate_kwargs) if candidate_kwargs else {}
    )
    return call_llm_with_meta(
        prompt,
        temperature=MAX_ANALYTICAL_TEMPERATURE,
        provider=provider,
        **extra_kwargs,
    )


def summarize_answer(
    question: str,
    sql: str,
    rows: list[dict[str, Any]],
    provider: str | None = None,
    game_id: str | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    dynamic_kb_docs: Sequence[Mapping[str, str] | tuple[str, str]] | None = None,
    *,
    byok_config: LlmByokConfig | None = None,
    model_override: str | None = None,
) -> str:
    """Summarize BigQuery results and provide operations recommendations."""
    extra_kwargs: dict[str, Any] = {}
    if tenant_config is not None:
        extra_kwargs["tenant_config"] = tenant_config
    if dynamic_kb_docs is not None:
        extra_kwargs["dynamic_kb_docs"] = dynamic_kb_docs
    if byok_config is not None:
        extra_kwargs["byok_config"] = byok_config
    if model_override is not None:
        extra_kwargs["model_override"] = model_override
    return summarize_answer_with_meta(
        question,
        sql,
        rows,
        provider=provider,
        game_id=game_id,
        **extra_kwargs,
    ).text


def answer_kb_only_with_meta(
    question: str,
    provider: str | None = None,
    game_id: str | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    dynamic_kb_docs: Sequence[Mapping[str, str] | tuple[str, str]] | None = None,
    *,
    byok_config: LlmByokConfig | None = None,
    model_override: str | None = None,
) -> LLMResult:
    """Answer using only tenant-isolated knowledge base context (zero BigQuery execution)."""
    tenant_cfg = (
        tenant_config
        if tenant_config is not None
        else _tenant_config.load_tenant_config(game_id=game_id)
    )
    tenant_context = format_tenant_context_for_prompt(tenant_cfg)
    effective_dynamic_docs = (
        dynamic_kb_docs
        if dynamic_kb_docs is not None
        else getattr(tenant_cfg, "kb_docs_override", None)
    )
    if getattr(tenant_cfg, "is_dynamic", False) or effective_dynamic_docs is not None:
        knowledge_base_md = _format_dynamic_knowledge_base(effective_dynamic_docs)
    else:
        knowledge_base_md = (
            load_knowledge_base()
            if game_id is None and tenant_config is None
            else load_knowledge_base(game_id=tenant_cfg.game_id)
        )

    kb_body = (
        knowledge_base_md
        if knowledge_base_md
        else "(No internal knowledge base documents are currently registered for this tenant.)"
    )
    masked_question, _ = mask_pii_data(str(question or "").strip())

    prompt = f"""You are a senior LiveOps & Knowledge Assistant for the mobile game
{tenant_cfg.display_name}.
{tenant_context}

### Mode Notice: Knowledge Base Only Mode (No BigQuery Connection)
This tenant is currently running in **Knowledge Base Only Mode (`ナレッジベース専用モード`)**.
BigQuery is NOT connected (`gcp_project_id` is unset), and NO SQL queries or KPI warehouse scans
are available.

Strict Rules:
1. Reply strictly in natural, polished business Japanese ONLY.
2. Answer based ONLY on the tenant's internal knowledge base documents below and any
   user-provided attachment context in the question.
3. NEVER fabricate KPI numbers, DAU/revenue metrics, SQL queries, or BigQuery table results.
4. If the question requires BigQuery KPI/player data that is not present in the knowledge base,
   clearly state that this tenant is in ナレッジベース専用モード (BigQuery 未接続) and suggest
   setting a GCP Project ID in 「ゲーム接続・管理」 if BigQuery analysis is needed.
5. Naturally cite matching document filenames when referencing knowledge base content.

### Anti-Sycophancy & Evidence-Based Objectivity (CRITICAL)
- **Independent Verification of Leading Assumptions**: If the user's question contains a
  presupposition or leading hypothesis, verify it strictly against the tenant's knowledge base
  documents and attachments before accepting any premise.
- **Politely but Explicitly Refute Contradicted Premises**: If the knowledge base contradicts
  the user's premise, politely and clearly cite the counter-evidence; NEVER agree with a false
  assumption.
- **Explicit Uncertainty When Evidence Is Insufficient**: If the knowledge base lacks enough
  evidence or BigQuery data is unavailable, explicitly state `データ不足のため断定できません`.
- **Mandatory Two-Sided Structure**: For important attributions and operational recommendations,
  ALWAYS include both explicitly labeled sections:
  - **「根拠データ」**: Supporting facts cited from tenant knowledge base documents or attachments.
  - **「反証・注意点・データ制約」**: Counter-evidence, caveats, risks, and missing-data
    limitations (including BigQuery 未接続 constraints when relevant).

### Tenant Knowledge Base Documents
{kb_body}

### User Question
{masked_question}
""".strip()
    candidate_kwargs: dict[str, Any] = {}
    if tenant_config is not None:
        candidate_kwargs["tenant_config"] = tenant_cfg
    if byok_config is not None:
        candidate_kwargs["byok_config"] = byok_config
    if model_override is not None:
        candidate_kwargs["model_override"] = model_override
    extra_kwargs = (
        _filter_supported_kwargs(call_llm_with_meta, candidate_kwargs) if candidate_kwargs else {}
    )
    return call_llm_with_meta(
        prompt,
        temperature=MAX_ANALYTICAL_TEMPERATURE,
        provider=provider,
        **extra_kwargs,
    )


def _require_env(name: str) -> str:
    """Read a required environment variable or exit with a clear message."""
    value = os.environ.get(name, "").strip()
    if not value:
        print(
            f"Error: Required environment variable '{name}' is not set.",
            file=sys.stderr,
        )
        sys.exit(1)
    return value


def main() -> None:
    """Run the interactive read-only Text-to-SQL operations Q&A CLI loop."""
    try:
        provider = _get_llm_provider()
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    try:
        tenant_cfg = _tenant_config.load_tenant_config()
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    project_id = _tenant_config.resolve_effective_project_id(tenant_cfg)
    if not project_id:
        project_id = _require_env("GCP_PROJECT_ID")
    if provider == "gemini":
        if not is_server_provider_configured("gemini"):
            _require_env("GEMINI_API_KEY")
        primary_display = f"{provider} ({_get_gemini_model()})"
        fallback_allowed = _tenant_config.resolve_allow_external_llm_fallback(tenant_cfg)
        fallback_enabled = fallback_allowed and bool(os.environ.get("DEEPSEEK_API_KEY", "").strip())
        if not fallback_allowed:
            fallback_display = "Disabled (external LLM fallback disallowed)"
        elif fallback_enabled:
            fallback_display = f"Enabled ({resolve_provider_model('deepseek')} on 503/429)"
        else:
            fallback_display = "Disabled (set DEEPSEEK_API_KEY to enable)"
    else:
        spec = LLM_PROVIDER_REGISTRY[provider]
        _require_env(spec.api_key_env_vars[0])
        if spec.requires_custom_base_url:
            raw_url = _require_env(spec.base_url_env_var)
            try:
                validate_llm_base_url(raw_url, resolve_dns=True)
            except ValueError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                sys.exit(1)
        if spec.requires_custom_model:
            _require_env(spec.model_env_var)
        primary_display = f"{provider} ({resolve_provider_model(provider)})"
        fallback_display = f"N/A ({spec.display_name} is primary)"

    bq_location = os.environ.get("BQ_LOCATION", DEFAULT_BQ_LOCATION).strip()

    try:
        schema_yml = load_marts_metadata()
    except OSError as exc:
        print(f"Error loading marts metadata: {exc}", file=sys.stderr)
        sys.exit(1)

    bq_client = bigquery.Client(project=project_id, location=bq_location)

    print("=" * 64)
    print(
        f"{tenant_cfg.display_name} ({tenant_cfg.game_id}) - "
        "Read-Only Text-to-SQL Operations Q&A Demo"
    )
    print(f"Project: {project_id} | Dataset: {ALLOWED_DATASET} | Location: {bq_location}")
    print(f"Primary LLM (LLM_PROVIDER): {primary_display}")
    print(f"DeepSeek Fallback: {fallback_display}")
    print(f"Max Bytes Billed: {MAX_BYTES_BILLED // (1024 * 1024)} MB")
    print("Supports Chinese / Japanese / English. Type 'exit' to quit.")
    print("=" * 64)

    while True:
        try:
            question = input("\nAsk a question > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            break

        if not question:
            continue
        if question.lower() in {"exit", "quit"}:
            print("Goodbye.")
            break

        try:
            raw_sql = generate_sql(project_id, schema_yml, question)
            safe_sql = validate_read_only_sql(raw_sql, project_id)
        except ValueError as exc:
            print(f"\n[Blocked by Read-Only Gate] {exc}")
            continue
        except Exception as exc:
            print(f"\n[SQL Generation Error] {exc}")
            continue

        print("\n--- Generated Read-Only BigQuery SQL ---")
        print(safe_sql)

        try:
            rows, bytes_processed, bytes_billed = run_bigquery_query(bq_client, safe_sql)
        except Exception as exc:
            print(f"\n[BigQuery Execution Error] {exc}")
            continue

        print(
            f"\n[BigQuery] Rows: {len(rows)} | "
            f"Bytes Processed: {bytes_processed:,} | Bytes Billed: {bytes_billed:,}"
        )

        try:
            summary = summarize_answer(question, safe_sql, rows)
        except Exception as exc:
            print(f"\n[Summarization Error] {exc}")
            continue

        print("\n--- Analysis & Recommendations ---")
        print(summary)


if __name__ == "__main__":
    main()
