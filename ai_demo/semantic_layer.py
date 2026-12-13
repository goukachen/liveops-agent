"""Lightweight semantic layer catalog loader and prompt formatter for LiveOps agents."""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MARTS_DIR = PROJECT_ROOT / "dbt_project" / "models" / "marts"

_REF_PATTERN = re.compile(r"""ref\(\s*['"]([A-Za-z0-9_]+)['"]\s*\)""")
_WHITESPACE_PATTERN = re.compile(r"\s+")

DETERMINISTIC_ROUTING_EXCLUSION_KEYWORDS: tuple[str, ...] = (
    # Chinese
    "为什么",
    "原因",
    "归因",
    "工单",
    "客诉",
    "竞品",
    "排名",
    "补偿",
    "预测",
    "预测值",
    "流失概率",
    "流失原因",
    "策略",
    "建议",
    "多跳",
    "故障",
    "异常",
    "健康",
    # Japanese
    "なぜ",
    "理由",
    "問い合わせ",
    "チケット",
    "競合",
    "ランキング",
    "補償",
    "予測",
    "確率",
    "離脱確率",
    "異常",
    "健全性",
    "多段階",
    "対策",
    "施策",
    # English
    "why",
    "reason",
    "root cause",
    "attribution",
    "ticket",
    "competitor",
    "ranking",
    "sop",
    "compensation",
    "forecast",
    "churn probability",
    "anomaly",
    "health",
    "multi-step",
    "drill-down",
    "drilldown",
    "app store",
    "appstore",
)


@dataclass(frozen=True)
class SemanticMetric:
    """Immutable definition of one governed semantic metric and its BigQuery SQL contract."""

    name: str
    label: str
    metric_type: str
    description: str
    source_model: str
    canonical_sql: str
    unit: str
    dimensions: tuple[str, ...]
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class SemanticCatalog:
    """In-memory catalog of governed semantic metrics and semantic models."""

    metrics: tuple[SemanticMetric, ...]
    semantic_models: dict[str, dict[str, Any]]

    def get_metric(self, name: str) -> SemanticMetric | None:
        """Return a metric by exact name (case-sensitive), or None if absent."""
        for metric in self.metrics:
            if metric.name == name:
                return metric
        return None


@dataclass(frozen=True)
class RoutedMetric:
    """Deterministic single-metric routing payload for prompt-injected single-query flows."""

    metric: SemanticMetric
    prompt_block: str


def _read_yaml_mapping(path: Path, expected_key: str) -> list[dict[str, Any]]:
    """Read and validate a YAML file containing a non-empty list under expected_key."""
    if not path.is_file():
        raise FileNotFoundError(f"Semantic layer file not found: {path}")

    raw_text = path.read_text(encoding="utf-8")
    if not raw_text.strip():
        raise ValueError(f"Semantic layer file is empty: {path}")

    try:
        parsed = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML in semantic layer file {path}: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValueError(f"Invalid semantic YAML in {path}: expected a top-level mapping.")

    items = parsed.get(expected_key)
    if not isinstance(items, list) or not items:
        raise ValueError(
            f"Invalid or empty '{expected_key}' section in {path}: expected a non-empty list."
        )

    validated: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict) or not str(item.get("name") or "").strip():
            raise ValueError(
                f"Invalid entry under '{expected_key}' in {path}: each item must define 'name'."
            )
        validated.append(item)
    return validated


def _extract_model_name(model_expr: Any, sm_name: str, path: Path) -> str:
    """Extract referenced dbt model name from a semantic model's `model: ref('...')` field."""
    if not isinstance(model_expr, str) or not model_expr.strip():
        raise ValueError(f"Semantic model {sm_name!r} in {path} is missing 'model'.")
    match = _REF_PATTERN.search(model_expr)
    if match:
        return match.group(1).strip()
    return model_expr.strip()


def _normalize_str_tuple(raw_values: Any) -> tuple[str, ...]:
    """Normalize an optional list or scalar string into a deduplicated tuple of non-empty strs."""
    if raw_values is None:
        return ()
    if isinstance(raw_values, str):
        items = [raw_values]
    elif isinstance(raw_values, list):
        items = [str(item) for item in raw_values]
    else:
        raise ValueError(f"Expected string or list of strings, got {type(raw_values).__name__}.")

    deduped: list[str] = []
    seen: set[str] = set()
    for item in items:
        cleaned = item.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            deduped.append(cleaned)
    return tuple(deduped)


def _extract_input_name(value: Any) -> str | None:
    """Extract measure or metric name from either string or dict MetricInput YAML form."""
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    if isinstance(value, dict):
        raw_name = value.get("name")
        if isinstance(raw_name, str) and raw_name.strip():
            return raw_name.strip()
    return None


def _extract_metric_meta(entry: dict[str, Any]) -> dict[str, Any]:
    """Merge metric metadata from top-level `meta` and dbt 1.12 `config.meta`."""
    merged: dict[str, Any] = {}
    top_meta = entry.get("meta")
    if isinstance(top_meta, dict):
        merged.update(top_meta)
    config_block = entry.get("config")
    if isinstance(config_block, dict) and isinstance(config_block.get("meta"), dict):
        merged.update(config_block["meta"])
    return merged


def _resolve_metric_semantic_models(
    metric_name: str,
    raw_metrics_by_name: dict[str, dict[str, Any]],
    measure_to_sm: dict[str, str],
    visiting: set[str],
) -> tuple[str, ...]:
    """Resolve the ordered, deduplicated semantic model names backing a metric."""
    if metric_name in visiting:
        raise ValueError(f"Circular metric dependency detected involving {metric_name!r}.")

    entry = raw_metrics_by_name.get(metric_name)
    if entry is None:
        if metric_name in measure_to_sm:
            return (measure_to_sm[metric_name],)
        raise ValueError(f"Referenced metric or measure {metric_name!r} could not be resolved.")

    visiting.add(metric_name)
    try:
        metric_type = str(entry.get("type") or "simple").strip().lower()
        type_params = entry.get("type_params")
        resolved: list[str] = []

        if metric_type in {"simple", "cumulative"}:
            measure_name = (
                _extract_input_name(type_params.get("measure"))
                if isinstance(type_params, dict)
                else None
            )
            if not measure_name:
                input_metric_name = (
                    _extract_input_name(entry.get("input_metric"))
                    if entry.get("input_metric") is not None
                    else None
                )
                if input_metric_name:
                    resolved.extend(
                        _resolve_metric_semantic_models(
                            input_metric_name,
                            raw_metrics_by_name,
                            measure_to_sm,
                            visiting,
                        )
                    )
                else:
                    raise ValueError(
                        f"Metric {metric_name!r} of type {metric_type!r} is missing a measure."
                    )
            elif measure_name in measure_to_sm:
                resolved.append(measure_to_sm[measure_name])
            else:
                raise ValueError(
                    f"Metric {metric_name!r} references unknown measure {measure_name!r}."
                )
        elif metric_type == "ratio":
            num_raw = (
                type_params.get("numerator")
                if isinstance(type_params, dict)
                else entry.get("numerator")
            )
            den_raw = (
                type_params.get("denominator")
                if isinstance(type_params, dict)
                else entry.get("denominator")
            )
            num_name = _extract_input_name(num_raw)
            den_name = _extract_input_name(den_raw)
            if not num_name or not den_name:
                raise ValueError(
                    f"Ratio metric {metric_name!r} must specify both numerator and denominator."
                )
            for dep in (num_name, den_name):
                resolved.extend(
                    _resolve_metric_semantic_models(
                        dep,
                        raw_metrics_by_name,
                        measure_to_sm,
                        visiting,
                    )
                )
        elif metric_type == "derived":
            raw_inputs = (
                type_params.get("metrics")
                if isinstance(type_params, dict)
                else entry.get("input_metrics")
            )
            if not isinstance(raw_inputs, list) or not raw_inputs:
                raise ValueError(f"Derived metric {metric_name!r} must specify input metrics.")
            for raw_input in raw_inputs:
                dep_name = _extract_input_name(raw_input)
                if dep_name:
                    resolved.extend(
                        _resolve_metric_semantic_models(
                            dep_name,
                            raw_metrics_by_name,
                            measure_to_sm,
                            visiting,
                        )
                    )
        elif metric_type == "conversion":
            conv_params = (
                type_params.get("conversion_type_params")
                if isinstance(type_params, dict)
                else entry
            )
            if isinstance(conv_params, dict):
                for key in (
                    "base_measure",
                    "conversion_measure",
                    "base_metric",
                    "conversion_metric",
                ):
                    dep_name = _extract_input_name(conv_params.get(key))
                    if dep_name:
                        resolved.extend(
                            _resolve_metric_semantic_models(
                                dep_name,
                                raw_metrics_by_name,
                                measure_to_sm,
                                visiting,
                            )
                        )
        else:
            raise ValueError(f"Unsupported metric type {metric_type!r} on metric {metric_name!r}.")
    finally:
        visiting.remove(metric_name)

    return tuple(dict.fromkeys(resolved))


def load_semantic_catalog(marts_dir: Path | None = None) -> SemanticCatalog:
    """Load and cross-link semantic_models.yml and metrics.yml from dbt marts."""
    resolved_marts_dir = (marts_dir or DEFAULT_MARTS_DIR).resolve()
    if not resolved_marts_dir.is_dir():
        raise FileNotFoundError(f"Marts directory not found: {resolved_marts_dir}")

    semantic_models_path = resolved_marts_dir / "semantic_models.yml"
    metrics_path = resolved_marts_dir / "metrics.yml"

    raw_semantic_models = _read_yaml_mapping(semantic_models_path, "semantic_models")
    raw_metrics = _read_yaml_mapping(metrics_path, "metrics")

    semantic_models: dict[str, dict[str, Any]] = {}
    measure_to_sm: dict[str, str] = {}

    for sm in raw_semantic_models:
        sm_name = str(sm["name"]).strip()
        if sm_name in semantic_models:
            raise ValueError(f"Duplicate semantic model {sm_name!r} in {semantic_models_path}.")

        model_name = _extract_model_name(sm.get("model"), sm_name, semantic_models_path)
        dimensions = tuple(
            str(dim["name"]).strip()
            for dim in (sm.get("dimensions") or [])
            if isinstance(dim, dict) and str(dim.get("name") or "").strip()
        )
        measures = tuple(
            str(msr["name"]).strip()
            for msr in (sm.get("measures") or [])
            if isinstance(msr, dict) and str(msr.get("name") or "").strip()
        )
        for measure_name in measures:
            if measure_name in measure_to_sm:
                raise ValueError(
                    f"Duplicate measure {measure_name!r} across semantic models "
                    f"{measure_to_sm[measure_name]!r} and {sm_name!r}."
                )
            measure_to_sm[measure_name] = sm_name

        enriched_sm = dict(sm)
        enriched_sm["model_name"] = model_name
        enriched_sm["dimension_names"] = dimensions
        enriched_sm["measure_names"] = measures
        semantic_models[sm_name] = enriched_sm

    raw_metrics_by_name: dict[str, dict[str, Any]] = {}
    for entry in raw_metrics:
        metric_name = str(entry["name"]).strip()
        if metric_name in raw_metrics_by_name:
            raise ValueError(f"Duplicate metric {metric_name!r} in {metrics_path}.")
        raw_metrics_by_name[metric_name] = entry

    parsed_metrics: list[SemanticMetric] = []
    for entry in raw_metrics:
        metric_name = str(entry["name"]).strip()
        backing_sms = _resolve_metric_semantic_models(
            metric_name,
            raw_metrics_by_name,
            measure_to_sm,
            set(),
        )

        dimensions: list[str] = []
        seen_dims: set[str] = set()
        inferred_models: list[str] = []
        for sm_name in backing_sms:
            sm_info = semantic_models[sm_name]
            model_name = str(sm_info["model_name"])
            if model_name not in inferred_models:
                inferred_models.append(model_name)
            for dim_name in sm_info["dimension_names"]:
                if dim_name not in seen_dims:
                    seen_dims.add(dim_name)
                    dimensions.append(dim_name)

        meta = _extract_metric_meta(entry)
        source_model = str(meta.get("source_model") or "").strip() or ", ".join(inferred_models)
        canonical_sql = _WHITESPACE_PATTERN.sub(
            " ",
            str(meta.get("canonical_sql") or "").strip(),
        )
        unit = str(meta.get("unit") or "").strip()
        aliases = _normalize_str_tuple(meta.get("aliases"))
        description = _WHITESPACE_PATTERN.sub(" ", str(entry.get("description") or "").strip())
        label = str(entry.get("label") or metric_name).strip()
        metric_type = str(entry.get("type") or "simple").strip().lower()

        parsed_metrics.append(
            SemanticMetric(
                name=metric_name,
                label=label,
                metric_type=metric_type,
                description=description,
                source_model=source_model,
                canonical_sql=canonical_sql,
                unit=unit,
                dimensions=tuple(dimensions),
                aliases=aliases,
            )
        )

    return SemanticCatalog(
        metrics=tuple(parsed_metrics),
        semantic_models=semantic_models,
    )


def _score_metric_match(metric: SemanticMetric, query_lower: str, tokens: list[str]) -> int:
    """Compute relevance score (>0 if matched) across name, label, aliases, and description."""
    name_lower = metric.name.lower()
    label_lower = metric.label.lower()
    aliases_lower = [alias.lower() for alias in metric.aliases]
    desc_lower = metric.description.lower()

    if query_lower == name_lower or query_lower == label_lower or query_lower in aliases_lower:
        return 100

    score = 0
    if query_lower in name_lower:
        score = max(score, 50)
    if query_lower in label_lower:
        score = max(score, 40)
    if any(query_lower in alias for alias in aliases_lower):
        score = max(score, 35)
    if query_lower in desc_lower:
        score = max(score, 20)

    if score == 0 and len(tokens) > 1:
        searchable = " ".join([name_lower, label_lower, *aliases_lower, desc_lower])
        if all(token in searchable for token in tokens):
            score = 10

    return score


def _find_contained_metric_matches(
    query_lower: str,
    metrics: Sequence[SemanticMetric],
) -> list[SemanticMetric]:
    """Match metric name/label/aliases embedded inside a natural-language question.

    Uses ASCII boundary checks for pure-ASCII terms (so 'dau' does not match 'today')
    and suppresses spans strictly subsumed by longer matches from another metric
    (so 'Average Revenue Per Paying User' does not also match 'Revenue').
    """
    spans: list[tuple[int, int, int, SemanticMetric]] = []
    for idx, metric in enumerate(metrics):
        raw_terms = (metric.name, metric.label, *metric.aliases)
        seen_terms: set[str] = set()
        for raw_term in raw_terms:
            term = str(raw_term or "").strip().lower()
            if not term or term in seen_terms:
                continue
            seen_terms.add(term)
            if term.isascii():
                pattern = re.compile(rf"(?<![a-z0-9_]){re.escape(term)}(?![a-z0-9_])")
                for match in pattern.finditer(query_lower):
                    spans.append((match.start(), match.end(), idx, metric))
            else:
                start = 0
                while True:
                    pos = query_lower.find(term, start)
                    if pos == -1:
                        break
                    spans.append((pos, pos + len(term), idx, metric))
                    start = pos + 1

    if not spans:
        return []

    kept_by_idx: dict[int, tuple[int, SemanticMetric]] = {}
    for start, end, idx, metric in spans:
        span_len = end - start
        subsumed = any(
            other_idx != idx
            and other_start <= start
            and end <= other_end
            and (other_end - other_start) > span_len
            for other_start, other_end, other_idx, _ in spans
        )
        if subsumed:
            continue
        prev = kept_by_idx.get(idx)
        if prev is None or span_len > prev[0]:
            kept_by_idx[idx] = (span_len, metric)

    ordered = sorted(kept_by_idx.items(), key=lambda item: (-item[1][0], item[0]))
    return [item[1][1] for item in ordered]


def lookup_metric(
    query: str,
    *,
    catalog: SemanticCatalog | None = None,
) -> list[SemanticMetric]:
    """Search governed metrics by Chinese, Japanese, or English keyword."""
    resolved_catalog = catalog or load_semantic_catalog()
    cleaned = query.strip()
    if not cleaned:
        return list(resolved_catalog.metrics)

    query_lower = cleaned.lower()
    tokens = [tok for tok in re.split(r"[\s,、。・/]+", query_lower) if tok]

    scored: list[tuple[int, int, SemanticMetric]] = []
    for idx, metric in enumerate(resolved_catalog.metrics):
        score = _score_metric_match(metric, query_lower, tokens)
        if score > 0:
            scored.append((-score, idx, metric))

    if scored:
        scored.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in scored]

    return _find_contained_metric_matches(query_lower, resolved_catalog.metrics)


def is_deterministic_routing_enabled() -> bool:
    """Return True unless ENABLE_DETERMINISTIC_ROUTING explicitly disables routing."""
    raw = os.environ.get("ENABLE_DETERMINISTIC_ROUTING", "").strip().lower()
    if not raw:
        return True
    if raw in {"false", "0", "no", "off"}:
        return False
    if raw in {"true", "1", "yes", "on"}:
        return True
    return True


def _contains_multihop_exclusion_keyword(question: str) -> bool:
    """Return True if the question asks for multi-hop attribution, SOPs, ranking, or forecasts."""
    q_lower = question.lower()
    for keyword in DETERMINISTIC_ROUTING_EXCLUSION_KEYWORDS:
        kw_lower = keyword.lower()
        if kw_lower.isascii() and len(kw_lower) <= 4:
            if re.search(rf"(?<![a-z0-9_]){re.escape(kw_lower)}(?![a-z0-9_])", q_lower):
                return True
        elif kw_lower in q_lower:
            return True
    return False


def _try_route_deterministic_metric(
    question: str,
    catalog: SemanticCatalog | None = None,
    *,
    has_attachments: bool = False,
) -> RoutedMetric | None:
    """Route unambiguous single-metric queries to prompt-injected canonical BigQuery SQL.

    Never executes SQL directly; enriches the first user turn so the LLM validates and
    runs `execute_readonly_bigquery` through standard read-only guardrails.
    """
    if not is_deterministic_routing_enabled() or has_attachments:
        return None
    cleaned = str(question or "").strip()
    if not cleaned or _contains_multihop_exclusion_keyword(cleaned):
        return None

    resolved_catalog = catalog or load_semantic_catalog()
    matches = lookup_metric(cleaned, catalog=resolved_catalog)
    if len(matches) != 1:
        return None

    metric = matches[0]
    if not metric.canonical_sql or not metric.source_model:
        return None

    dims_text = ", ".join(f"`{dim}`" for dim in metric.dimensions) if metric.dimensions else "-"
    unit_text = f"`{metric.unit}`" if metric.unit else "-"
    prompt_block = "\n".join(
        [
            "### Deterministic Metric Route",
            f"- **Matched Metric**: `{metric.name}` ({metric.label})",
            f"- **Source Model**: `analytics_marts.{metric.source_model}`",
            f"- **Canonical SQL Expression**: `{metric.canonical_sql}`",
            f"- **Available Dimensions**: {dims_text}",
            f"- **Unit**: {unit_text}",
            (
                "- **Execution Guidance**: Directly construct a complete read-only BigQuery "
                f"`SELECT` query against `analytics_marts.{metric.source_model}` based on the "
                "canonical SQL above (adding explicit columns, any requested `GROUP BY` "
                "dimensions, and date filters anchored to `MAX(...)` / `ORDER BY ... DESC LIMIT N` "
                "instead of `CURRENT_DATE()`), execute it via `execute_readonly_bigquery` "
                "(no need to call `get_dbt_schema` or `get_semantic_metrics`), and then provide "
                "your concise Japanese LiveOps response."
            ),
        ]
    )
    return RoutedMetric(metric=metric, prompt_block=prompt_block)


def _escape_md_cell(text: str) -> str:
    """Escape pipe characters and normalize whitespace for Markdown table cells."""
    return _WHITESPACE_PATTERN.sub(" ", text).strip().replace("|", "\\|")


def format_semantic_metrics_for_prompt(
    catalog: SemanticCatalog | None = None,
    *,
    metric_names: Sequence[str] | None = None,
) -> str:
    """Format governed semantic metrics as a compact Markdown table for LLM prompts."""
    resolved_catalog = catalog or load_semantic_catalog()

    if metric_names is None:
        selected_metrics = list(resolved_catalog.metrics)
    else:
        by_name = {metric.name: metric for metric in resolved_catalog.metrics}
        selected_metrics = []
        seen: set[str] = set()
        for raw_name in metric_names:
            name = str(raw_name).strip()
            if name and name not in seen and name in by_name:
                seen.add(name)
                selected_metrics.append(by_name[name])

    if not selected_metrics:
        return (
            "### Governed Semantic Layer Metrics (`analytics_marts`)\n\n"
            "_No matching governed semantic metrics found._"
        )

    lines = [
        "### Governed Semantic Layer Metrics (`analytics_marts`)",
        "",
        (
            "| Metric | Type | Source Model (`analytics_marts`) | Unit | "
            "Canonical BigQuery SQL | Dimensions | Definition |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for metric in selected_metrics:
        metric_col = f"`{_escape_md_cell(metric.name)}` ({_escape_md_cell(metric.label)})"
        type_col = f"`{_escape_md_cell(metric.metric_type)}`"
        source_col = (
            f"`analytics_marts.{_escape_md_cell(metric.source_model)}`"
            if metric.source_model
            else "`analytics_marts`"
        )
        unit_col = f"`{_escape_md_cell(metric.unit)}`" if metric.unit else "-"
        sql_col = f"`{_escape_md_cell(metric.canonical_sql)}`" if metric.canonical_sql else "-"
        dims_col = (
            ", ".join(f"`{_escape_md_cell(dim)}`" for dim in metric.dimensions)
            if metric.dimensions
            else "-"
        )
        desc_col = _escape_md_cell(metric.description) if metric.description else "-"
        lines.append(
            f"| {metric_col} | {type_col} | {source_col} | {unit_col} | "
            f"{sql_col} | {dims_col} | {desc_col} |"
        )

    return "\n".join(lines)


__all__ = [
    "DEFAULT_MARTS_DIR",
    "DETERMINISTIC_ROUTING_EXCLUSION_KEYWORDS",
    "PROJECT_ROOT",
    "RoutedMetric",
    "SemanticCatalog",
    "SemanticMetric",
    "_try_route_deterministic_metric",
    "format_semantic_metrics_for_prompt",
    "is_deterministic_routing_enabled",
    "load_semantic_catalog",
    "lookup_metric",
]
