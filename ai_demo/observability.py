"""Structured per-tenant telemetry storage and FinOps observability helpers."""

from __future__ import annotations

import datetime
import json
import math
import os
import re
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if __package__:
    from .memory_store import WorkspaceStore
    from .security_guardrails import mask_pii_data
else:
    _MODULE_DIR = Path(__file__).resolve().parent
    if str(_MODULE_DIR) not in sys.path:
        sys.path.insert(0, str(_MODULE_DIR))
    from memory_store import WorkspaceStore
    from security_guardrails import mask_pii_data

DEFAULT_MAX_TELEMETRY_ENTRIES = 500
JST = datetime.timezone(datetime.timedelta(hours=9))
_BYTES_PER_MB = 1024 * 1024
_TOKENS_PER_MILLION = 1_000_000.0
_SAFE_GAME_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")

# Conservative USD reference rates per 1M tokens (input, output) for FinOps estimation only.
_DEFAULT_LLM_PRICING_PER_1M: tuple[float, float] = (0.30, 2.50)
_LLM_PRICING_RULES_PER_1M: tuple[tuple[tuple[str, ...], tuple[float, float]], ...] = (
    (("deepseek-reasoner",), (0.55, 2.19)),
    (("deepseek",), (0.27, 1.10)),
    (("gemini", "pro"), (1.25, 10.00)),
    (("gemini", "flash-lite"), (0.10, 0.40)),
    (("gemini", "flash"), (0.30, 2.50)),
    (("gemini",), (0.30, 2.50)),
    (("gpt-4o-mini",), (0.15, 0.60)),
    (("gpt-4o",), (2.50, 10.00)),
    (("o3-mini",), (1.10, 4.40)),
    (("claude", "opus"), (15.00, 75.00)),
    (("claude", "haiku"), (0.80, 4.00)),
    (("claude",), (3.00, 15.00)),
)


def _validate_game_id(game_id: str) -> str:
    """Validate tenant game_id strictly to prevent path traversal or unsafe object keys."""
    if not isinstance(game_id, str):
        raise ValueError(f"Invalid game_id: expected str, got {type(game_id).__name__}.")
    if not _SAFE_GAME_ID_RE.fullmatch(game_id):
        raise ValueError(f"Invalid game_id {game_id!r}: must match ^[a-z][a-z0-9_]*$.")
    return game_id


def _mask_text(value: Any) -> str:
    """Convert any value to stripped text and apply mask_pii_data()."""
    raw = "" if value is None else str(value).strip()
    masked, _ = mask_pii_data(raw)
    return masked


def _coerce_non_negative_int(value: Any, *, field_name: str, strict: bool = False) -> int:
    """Normalize an integer value to >= 0, rejecting invalid types or negatives when strict=True."""
    if isinstance(value, bool):
        if strict:
            raise ValueError(f"Invalid integer for {field_name}: bool is not allowed.")
        return 0
    if value is None:
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        if strict:
            raise ValueError(f"Invalid integer for {field_name}: {value!r}.") from exc
        return 0
    if parsed < 0:
        if strict:
            raise ValueError(f"Negative integer for {field_name}: {parsed} is not allowed.")
        return 0
    return parsed


def _coerce_non_negative_float(value: Any, *, field_name: str, strict: bool = False) -> float:
    """Normalize a finite float value to >= 0.0, rejecting invalid/negative values when strict."""
    if isinstance(value, bool):
        if strict:
            raise ValueError(f"Invalid float for {field_name}: bool is not allowed.")
        return 0.0
    if value is None:
        return 0.0
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        if strict:
            raise ValueError(f"Invalid float for {field_name}: {value!r}.") from exc
        return 0.0
    if not math.isfinite(parsed):
        if strict:
            raise ValueError(f"Non-finite float for {field_name}: {value!r}.")
        return 0.0
    if parsed < 0.0:
        if strict:
            raise ValueError(f"Negative float for {field_name}: {parsed} is not allowed.")
        return 0.0
    return parsed


def estimate_llm_cost_usd(
    model_used: str,
    input_tokens: int,
    output_tokens: int,
) -> float:
    """Estimate conservative FinOps USD cost from model family and token counts."""
    normalized_model = str(model_used or "").strip().lower()
    in_rate, out_rate = _DEFAULT_LLM_PRICING_PER_1M
    for tokens, rates in _LLM_PRICING_RULES_PER_1M:
        if all(tok in normalized_model for tok in tokens):
            in_rate, out_rate = rates
            break

    safe_input = _coerce_non_negative_int(input_tokens, field_name="input_tokens")
    safe_output = _coerce_non_negative_int(output_tokens, field_name="output_tokens")
    cost_usd = (safe_input * in_rate + safe_output * out_rate) / _TOKENS_PER_MILLION
    return round(cost_usd, 6)


def _parse_bool(value: Any) -> bool:
    """Parse boolean telemetry flags safely."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True
        if lowered in {"false", "0", "no", ""}:
            return False
    raise ValueError(f"Invalid boolean telemetry value: {value!r}.")


def _parse_utc_timestamp(timestamp_utc: str) -> datetime.datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime, or None if invalid."""
    raw = str(timestamp_utc or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=datetime.UTC)
    return parsed.astimezone(datetime.UTC)


@dataclass(frozen=True)
class AgentRunTelemetry:
    """Immutable per-run telemetry payload for ReAct and Fast Mode agent executions."""

    timestamp_utc: str
    game_id: str
    tool_backend: str
    model_used: str
    fallback_triggered: bool
    tool_calls_count: int
    bytes_billed_total: int
    elapsed_seconds: float
    security_violations: int = 0
    masked_pii_count: int = 0
    trace_id: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    llm_steps: int = 0
    failure_category: str = ""
    actor_id: str = ""
    is_byok: bool = False

    def to_sanitized_dict(self) -> dict[str, Any]:
        """Return a JSON-safe dictionary with all string fields PII-masked and numeric >= 0."""
        return {
            "timestamp_utc": _mask_text(self.timestamp_utc),
            "game_id": _mask_text(self.game_id),
            "tool_backend": _mask_text(self.tool_backend),
            "model_used": _mask_text(self.model_used),
            "fallback_triggered": bool(self.fallback_triggered),
            "tool_calls_count": _coerce_non_negative_int(
                self.tool_calls_count,
                field_name="tool_calls_count",
            ),
            "bytes_billed_total": _coerce_non_negative_int(
                self.bytes_billed_total,
                field_name="bytes_billed_total",
            ),
            "elapsed_seconds": _coerce_non_negative_float(
                self.elapsed_seconds,
                field_name="elapsed_seconds",
            ),
            "security_violations": _coerce_non_negative_int(
                self.security_violations,
                field_name="security_violations",
            ),
            "masked_pii_count": _coerce_non_negative_int(
                self.masked_pii_count,
                field_name="masked_pii_count",
            ),
            "trace_id": _mask_text(self.trace_id),
            "input_tokens": _coerce_non_negative_int(
                self.input_tokens,
                field_name="input_tokens",
            ),
            "output_tokens": _coerce_non_negative_int(
                self.output_tokens,
                field_name="output_tokens",
            ),
            "llm_steps": _coerce_non_negative_int(
                self.llm_steps,
                field_name="llm_steps",
            ),
            "failure_category": _mask_text(self.failure_category),
            "actor_id": _mask_text(self.actor_id),
            "is_byok": bool(self.is_byok),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AgentRunTelemetry:
        """Construct a sanitized AgentRunTelemetry instance from a mapping."""
        if not isinstance(data, Mapping):
            raise ValueError(f"Telemetry record must be a mapping, got {type(data).__name__}.")

        raw_ts = data.get("timestamp_utc")
        raw_game_id = data.get("game_id")
        if not isinstance(raw_ts, str) or not raw_ts.strip():
            raise ValueError("Telemetry record is missing a valid non-empty 'timestamp_utc'.")
        if not isinstance(raw_game_id, str) or not raw_game_id.strip():
            raise ValueError("Telemetry record is missing a valid non-empty 'game_id'.")

        return cls(
            timestamp_utc=_mask_text(raw_ts),
            game_id=_mask_text(raw_game_id),
            tool_backend=_mask_text(data.get("tool_backend") or "local"),
            model_used=_mask_text(data.get("model_used") or "unknown"),
            fallback_triggered=_parse_bool(data.get("fallback_triggered", False)),
            tool_calls_count=_coerce_non_negative_int(
                data.get("tool_calls_count", 0),
                field_name="tool_calls_count",
                strict=True,
            ),
            bytes_billed_total=_coerce_non_negative_int(
                data.get("bytes_billed_total", 0),
                field_name="bytes_billed_total",
                strict=True,
            ),
            elapsed_seconds=_coerce_non_negative_float(
                data.get("elapsed_seconds", 0.0),
                field_name="elapsed_seconds",
                strict=True,
            ),
            security_violations=_coerce_non_negative_int(
                data.get("security_violations", 0),
                field_name="security_violations",
                strict=True,
            ),
            masked_pii_count=_coerce_non_negative_int(
                data.get("masked_pii_count", 0),
                field_name="masked_pii_count",
                strict=True,
            ),
            trace_id=_mask_text(data.get("trace_id") or ""),
            input_tokens=_coerce_non_negative_int(
                data.get("input_tokens", 0),
                field_name="input_tokens",
                strict=True,
            ),
            output_tokens=_coerce_non_negative_int(
                data.get("output_tokens", 0),
                field_name="output_tokens",
                strict=True,
            ),
            llm_steps=_coerce_non_negative_int(
                data.get("llm_steps", 0),
                field_name="llm_steps",
                strict=True,
            ),
            failure_category=_mask_text(data.get("failure_category") or ""),
            actor_id=_mask_text(data.get("actor_id") or ""),
            is_byok=_parse_bool(data.get("is_byok", False)),
        )


@dataclass(frozen=True)
class ObservabilitySummary:
    """Aggregated FinOps and operational health metrics across telemetry runs."""

    total_runs: int
    avg_elapsed_seconds: float
    total_bytes_billed: int
    total_bytes_billed_mb: float
    fallback_count: int
    fallback_rate: float
    total_tool_calls: int
    total_security_violations: int
    total_masked_pii_count: int
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    estimated_llm_cost_usd: float = 0.0


class TelemetryStore:
    """Thread-safe, tenant-isolated JSONL telemetry store backed by WorkspaceStore."""

    def __init__(
        self,
        workspace_store: WorkspaceStore | None = None,
        local_dir: Path | None = None,
        max_entries: int = DEFAULT_MAX_TELEMETRY_ENTRIES,
    ) -> None:
        if workspace_store is not None and local_dir is not None:
            raise ValueError("Specify either workspace_store or local_dir, not both.")
        if isinstance(max_entries, bool) or int(max_entries) < 1:
            raise ValueError(f"max_entries must be a positive integer, got {max_entries!r}.")

        if workspace_store is not None:
            self._workspace_store = workspace_store
        elif local_dir is not None:
            self._workspace_store = WorkspaceStore(bucket_name="", local_dir=Path(local_dir))
        else:
            self._workspace_store = WorkspaceStore()

        self._max_entries = int(max_entries)
        self._lock = threading.Lock()

    @property
    def backend_name(self) -> str:
        """Return underlying storage backend name ('gcs' or 'local')."""
        return str(self._workspace_store.backend_name)

    @staticmethod
    def telemetry_relpath(game_id: str) -> str:
        """Return validated per-tenant relative JSONL path under observability/."""
        safe_game_id = _validate_game_id(game_id)
        return f"observability/{safe_game_id}/agent_runs.jsonl"

    def record(self, entry: AgentRunTelemetry) -> dict[str, Any]:
        """Mask PII, validate tenant path, append JSONL line, and retain at most max_entries."""
        if not isinstance(entry, AgentRunTelemetry):
            raise TypeError(
                f"entry must be an AgentRunTelemetry instance, got {type(entry).__name__}."
            )

        safe_game_id = _validate_game_id(entry.game_id)
        rel_path = f"observability/{safe_game_id}/agent_runs.jsonl"

        sanitized = entry.to_sanitized_dict()
        sanitized["game_id"] = safe_game_id

        raw_line = json.dumps(sanitized, ensure_ascii=False)
        safe_line, _ = mask_pii_data(raw_line)
        persisted_dict = json.loads(safe_line)

        with self._lock:
            existing_text = self._workspace_store._read_text(rel_path)
            lines = [line for line in (existing_text or "").splitlines() if line.strip()]
            lines.append(safe_line)
            if len(lines) > self._max_entries:
                lines = lines[-self._max_entries :]
            self._workspace_store._write_text(rel_path, "\n".join(lines) + "\n")

        return persisted_dict

    def load_recent(
        self,
        game_id: str,
        limit: int = 50,
        since_hours: float | None = None,
    ) -> list[AgentRunTelemetry]:
        """Load up to `limit` valid telemetry entries ordered newest-first.

        Ordering convention: reverse chronological by `timestamp_utc` (newest entry at index 0),
        breaking timestamp ties by reverse JSONL file order. Corrupted or non-conforming lines
        are skipped silently. When `since_hours` is provided, only entries with parseable UTC
        timestamps at or after `now - timedelta(hours=since_hours)` are returned.
        """
        rel_path = self.telemetry_relpath(game_id)
        resolved_limit = max(0, int(limit))
        if resolved_limit == 0:
            return []

        cutoff_utc: datetime.datetime | None = None
        if since_hours is not None:
            if isinstance(since_hours, bool):
                raise ValueError("since_hours must be a finite non-negative number.")
            hours_val = float(since_hours)
            if not math.isfinite(hours_val) or hours_val < 0.0:
                raise ValueError(f"since_hours must be finite and >= 0, got {since_hours!r}.")
            cutoff_utc = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=hours_val)

        with self._lock:
            raw_text = self._workspace_store._read_text(rel_path)

        if not raw_text:
            return []

        min_utc = datetime.datetime.min.replace(tzinfo=datetime.UTC)
        parsed_entries: list[tuple[datetime.datetime, int, AgentRunTelemetry]] = []

        for line_idx, raw_line in enumerate(raw_text.splitlines()):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                decoded = json.loads(stripped)
                entry = AgentRunTelemetry.from_dict(decoded)
            except (json.JSONDecodeError, ValueError, TypeError):
                continue

            ts_utc = _parse_utc_timestamp(entry.timestamp_utc)
            if cutoff_utc is not None:
                if ts_utc is None or ts_utc < cutoff_utc:
                    continue

            sort_ts = ts_utc if ts_utc is not None else min_utc
            parsed_entries.append((sort_ts, line_idx, entry))

        parsed_entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in parsed_entries[:resolved_limit]]


def summarize_telemetry(entries: Sequence[AgentRunTelemetry]) -> ObservabilitySummary:
    """Aggregate run count, latency, billing MB, fallback rate, tokens, cost, and security."""
    if not entries:
        return ObservabilitySummary(
            total_runs=0,
            avg_elapsed_seconds=0.0,
            total_bytes_billed=0,
            total_bytes_billed_mb=0.0,
            fallback_count=0,
            fallback_rate=0.0,
            total_tool_calls=0,
            total_security_violations=0,
            total_masked_pii_count=0,
            total_input_tokens=0,
            total_output_tokens=0,
            estimated_llm_cost_usd=0.0,
        )

    total_runs = len(entries)
    total_elapsed = 0.0
    total_bytes_billed = 0
    fallback_count = 0
    total_tool_calls = 0
    total_security_violations = 0
    total_masked_pii_count = 0
    total_input_tokens = 0
    total_output_tokens = 0
    total_estimated_cost_usd = 0.0

    for entry in entries:
        total_elapsed += _coerce_non_negative_float(
            entry.elapsed_seconds,
            field_name="elapsed_seconds",
        )
        total_bytes_billed += _coerce_non_negative_int(
            entry.bytes_billed_total,
            field_name="bytes_billed_total",
        )
        if entry.fallback_triggered:
            fallback_count += 1
        total_tool_calls += _coerce_non_negative_int(
            entry.tool_calls_count,
            field_name="tool_calls_count",
        )
        total_security_violations += _coerce_non_negative_int(
            entry.security_violations,
            field_name="security_violations",
        )
        total_masked_pii_count += _coerce_non_negative_int(
            entry.masked_pii_count,
            field_name="masked_pii_count",
        )
        entry_in_tokens = _coerce_non_negative_int(
            entry.input_tokens,
            field_name="input_tokens",
        )
        entry_out_tokens = _coerce_non_negative_int(
            entry.output_tokens,
            field_name="output_tokens",
        )
        total_input_tokens += entry_in_tokens
        total_output_tokens += entry_out_tokens
        total_estimated_cost_usd += estimate_llm_cost_usd(
            entry.model_used,
            entry_in_tokens,
            entry_out_tokens,
        )

    return ObservabilitySummary(
        total_runs=total_runs,
        avg_elapsed_seconds=total_elapsed / total_runs,
        total_bytes_billed=total_bytes_billed,
        total_bytes_billed_mb=total_bytes_billed / _BYTES_PER_MB,
        fallback_count=fallback_count,
        fallback_rate=fallback_count / total_runs,
        total_tool_calls=total_tool_calls,
        total_security_violations=total_security_violations,
        total_masked_pii_count=total_masked_pii_count,
        total_input_tokens=total_input_tokens,
        total_output_tokens=total_output_tokens,
        estimated_llm_cost_usd=round(total_estimated_cost_usd, 6),
    )


summarize_runs = summarize_telemetry


@dataclass(frozen=True)
class DailyQuotaStatus:
    """Evaluation result for platform-hosted daily query count and USD budget limits."""

    allowed: bool
    reason: str
    message_ja: str
    user_queries_today: int
    user_query_limit: int | None
    platform_cost_today_usd: float
    platform_budget_limit_usd: float | None
    date_jst: str


def get_daily_user_query_limit() -> int | None:
    """Parse optional DAILY_USER_QUERY_LIMIT positive integer env var (None = unlimited)."""
    raw = os.environ.get("DAILY_USER_QUERY_LIMIT", "").strip()
    if not raw:
        return None
    try:
        parsed = int(raw)
    except ValueError:
        print(
            f"[Quota Warning] Invalid DAILY_USER_QUERY_LIMIT={raw!r}; ignoring limit.",
            file=sys.stderr,
        )
        return None
    if parsed < 0:
        print(
            f"[Quota Warning] Negative DAILY_USER_QUERY_LIMIT={raw!r}; ignoring limit.",
            file=sys.stderr,
        )
        return None
    if parsed == 0:
        return None
    return parsed


def get_daily_platform_llm_budget_usd() -> float | None:
    """Parse optional DAILY_PLATFORM_LLM_BUDGET_USD positive float env var (None = unlimited)."""
    raw = os.environ.get("DAILY_PLATFORM_LLM_BUDGET_USD", "").strip()
    if not raw:
        return None
    try:
        parsed = float(raw)
    except ValueError:
        print(
            f"[Quota Warning] Invalid DAILY_PLATFORM_LLM_BUDGET_USD={raw!r}; ignoring limit.",
            file=sys.stderr,
        )
        return None
    if not math.isfinite(parsed):
        print(
            f"[Quota Warning] Non-finite DAILY_PLATFORM_LLM_BUDGET_USD={raw!r}; ignoring limit.",
            file=sys.stderr,
        )
        return None
    if parsed < 0.0:
        print(
            f"[Quota Warning] Negative DAILY_PLATFORM_LLM_BUDGET_USD={raw!r}; ignoring limit.",
            file=sys.stderr,
        )
        return None
    if parsed == 0.0:
        return None
    return parsed


def _normalize_now_utc(now_utc: datetime.datetime | None) -> datetime.datetime:
    """Return a timezone-aware UTC datetime, defaulting to current UTC time."""
    if now_utc is None:
        return datetime.datetime.now(datetime.UTC)
    if now_utc.tzinfo is None:
        return now_utc.replace(tzinfo=datetime.UTC)
    return now_utc.astimezone(datetime.UTC)


def _load_entries_across_games(
    store: Any,
    game_ids: Sequence[str],
) -> list[AgentRunTelemetry]:
    """Load recent telemetry across deduplicated valid game_ids without wall-clock filtering."""
    if store is None:
        return []
    entries: list[AgentRunTelemetry] = []
    seen_games: set[str] = set()
    fetch_limit = max(
        DEFAULT_MAX_TELEMETRY_ENTRIES, int(getattr(store, "_max_entries", 500) or 500)
    )
    for raw_gid in game_ids:
        gid = str(raw_gid or "").strip().lower()
        if not gid or gid in seen_games:
            continue
        if not _SAFE_GAME_ID_RE.fullmatch(gid):
            continue
        seen_games.add(gid)
        try:
            loaded = store.load_recent(gid, limit=fetch_limit, since_hours=None)
        except Exception as exc:
            print(
                f"[Observability Warning] Failed to load telemetry for quota/cost on {gid}: {exc}",
                file=sys.stderr,
            )
            continue
        entries.extend(loaded)
    return entries


def evaluate_daily_platform_quota(
    store: Any,
    *,
    actor_id: str,
    game_ids: Sequence[str],
    now_utc: datetime.datetime | None = None,
    is_byok: bool = False,
) -> DailyQuotaStatus:
    """Check JST calendar-day hosted query count and LLM USD budget limits."""
    resolved_now = _normalize_now_utc(now_utc)
    today_jst = resolved_now.astimezone(JST).date()
    date_jst_str = today_jst.isoformat()
    user_limit = get_daily_user_query_limit()
    budget_limit = get_daily_platform_llm_budget_usd()

    if is_byok:
        return DailyQuotaStatus(
            allowed=True,
            reason="byok_bypass",
            message_ja="",
            user_queries_today=0,
            user_query_limit=user_limit,
            platform_cost_today_usd=0.0,
            platform_budget_limit_usd=budget_limit,
            date_jst=date_jst_str,
        )

    safe_actor = _mask_text(actor_id) or "unknown"
    user_queries_today = 0
    platform_cost_today = 0.0

    for entry in _load_entries_across_games(store, game_ids):
        if entry.is_byok:
            continue
        ts_utc = _parse_utc_timestamp(entry.timestamp_utc)
        if ts_utc is None or ts_utc.astimezone(JST).date() != today_jst:
            continue
        entry_cost = estimate_llm_cost_usd(
            entry.model_used,
            entry.input_tokens,
            entry.output_tokens,
        )
        platform_cost_today += entry_cost
        entry_actor = _mask_text(entry.actor_id) or "unknown"
        if entry_actor == safe_actor:
            user_queries_today += 1

    rounded_cost = round(platform_cost_today, 6)

    if user_limit is not None and user_queries_today >= user_limit:
        return DailyQuotaStatus(
            allowed=False,
            reason="user_query_limit_exceeded",
            message_ja=(
                f"本日のプラットフォーム提供枠の上限（{user_queries_today} / {user_limit} 回）に"
                "達しました。明日 JST 0:00 に自動リセットされます。"
                "今すぐ続行する場合は、セッション限定 BYOK（ご自身の API キー）を入力して"
                "ご利用ください。"
            ),
            user_queries_today=user_queries_today,
            user_query_limit=user_limit,
            platform_cost_today_usd=rounded_cost,
            platform_budget_limit_usd=budget_limit,
            date_jst=date_jst_str,
        )

    if budget_limit is not None and rounded_cost >= budget_limit:
        return DailyQuotaStatus(
            allowed=False,
            reason="platform_budget_exceeded",
            message_ja=(
                f"本日のプラットフォーム全体 LLM 予算上限"
                f"（${rounded_cost:.4f} / ${budget_limit:.4f}）に達しました。"
                "明日 JST 0:00 に自動リセットされます。"
                "今すぐ続行する場合は、セッション限定 BYOK（ご自身の API キー）を入力して"
                "ご利用ください。"
            ),
            user_queries_today=user_queries_today,
            user_query_limit=user_limit,
            platform_cost_today_usd=rounded_cost,
            platform_budget_limit_usd=budget_limit,
            date_jst=date_jst_str,
        )

    return DailyQuotaStatus(
        allowed=True,
        reason="ok",
        message_ja="",
        user_queries_today=user_queries_today,
        user_query_limit=user_limit,
        platform_cost_today_usd=rounded_cost,
        platform_budget_limit_usd=budget_limit,
        date_jst=date_jst_str,
    )


def summarize_7d_cost_leaderboard(
    store: Any,
    game_ids: Sequence[str],
    *,
    now_utc: datetime.datetime | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Aggregate last 7 JST calendar days (inclusive of today) by game_id and masked actor_id."""
    resolved_now = _normalize_now_utc(now_utc)
    today_jst = resolved_now.astimezone(JST).date()
    start_date_jst = today_jst - datetime.timedelta(days=6)

    by_game: dict[str, dict[str, Any]] = {}
    by_actor: dict[str, dict[str, Any]] = {}

    for entry in _load_entries_across_games(store, game_ids):
        ts_utc = _parse_utc_timestamp(entry.timestamp_utc)
        if ts_utc is None:
            continue
        entry_date_jst = ts_utc.astimezone(JST).date()
        if entry_date_jst < start_date_jst or entry_date_jst > today_jst:
            continue

        entry_tokens = _coerce_non_negative_int(
            entry.input_tokens,
            field_name="input_tokens",
        ) + _coerce_non_negative_int(
            entry.output_tokens,
            field_name="output_tokens",
        )
        entry_cost = estimate_llm_cost_usd(
            entry.model_used,
            entry.input_tokens,
            entry.output_tokens,
        )
        hosted_flag = not bool(entry.is_byok)
        safe_game = _mask_text(entry.game_id) or "unknown"
        safe_actor = _mask_text(entry.actor_id) or "unknown"

        for bucket_map, id_key, id_val in (
            (by_game, "game_id", safe_game),
            (by_actor, "actor_id", safe_actor),
        ):
            row = bucket_map.setdefault(
                id_val,
                {
                    id_key: id_val,
                    "runs": 0,
                    "hosted_runs": 0,
                    "byok_runs": 0,
                    "total_tokens": 0,
                    "estimated_cost_usd": 0.0,
                    "hosted_cost_usd": 0.0,
                },
            )
            row["runs"] += 1
            if hosted_flag:
                row["hosted_runs"] += 1
                row["hosted_cost_usd"] += entry_cost
            else:
                row["byok_runs"] += 1
            row["total_tokens"] += entry_tokens
            row["estimated_cost_usd"] += entry_cost

    def _finalize(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for item in rows:
            item["estimated_cost_usd"] = round(float(item["estimated_cost_usd"]), 6)
            item["hosted_cost_usd"] = round(float(item["hosted_cost_usd"]), 6)
        rows.sort(
            key=lambda item: (
                item["estimated_cost_usd"],
                item["hosted_cost_usd"],
                item["total_tokens"],
                item["runs"],
            ),
            reverse=True,
        )
        return rows

    return {
        "by_game": _finalize(list(by_game.values())),
        "by_actor": _finalize(list(by_actor.values())),
    }


def build_telemetry_from_react_result(
    result: Mapping[str, Any],
    *,
    game_id: str,
    security_violations: int = 0,
    masked_pii_count: int = 0,
    actor_id: str | None = None,
    is_byok: bool | None = None,
) -> AgentRunTelemetry:
    """Build a sanitized AgentRunTelemetry from a run_react_agent() result mapping."""
    if not isinstance(result, Mapping):
        raise ValueError(f"result must be a mapping, got {type(result).__name__}.")

    raw_ts = str(result.get("timestamp_utc") or "").strip()
    timestamp_utc = (
        _mask_text(raw_ts) if raw_ts else datetime.datetime.now(datetime.UTC).isoformat()
    )

    raw_trace = result.get("tool_trace")
    if "tool_calls_count" in result and result.get("tool_calls_count") is not None:
        tool_calls_count = _coerce_non_negative_int(
            result.get("tool_calls_count"),
            field_name="tool_calls_count",
        )
    elif isinstance(raw_trace, Sequence) and not isinstance(raw_trace, (str, bytes, bytearray)):
        tool_calls_count = len(raw_trace)
    else:
        tool_calls_count = 0

    return AgentRunTelemetry(
        timestamp_utc=timestamp_utc,
        game_id=_mask_text(game_id),
        tool_backend=_mask_text(result.get("tool_backend") or "local"),
        model_used=_mask_text(result.get("model_used") or "unknown"),
        fallback_triggered=bool(result.get("fallback_triggered", False)),
        tool_calls_count=tool_calls_count,
        bytes_billed_total=_coerce_non_negative_int(
            result.get("bytes_billed_total", 0),
            field_name="bytes_billed_total",
        ),
        elapsed_seconds=_coerce_non_negative_float(
            result.get("elapsed_seconds", 0.0),
            field_name="elapsed_seconds",
        ),
        security_violations=_coerce_non_negative_int(
            security_violations,
            field_name="security_violations",
        ),
        masked_pii_count=_coerce_non_negative_int(
            masked_pii_count,
            field_name="masked_pii_count",
        ),
        trace_id=_mask_text(result.get("trace_id") or ""),
        input_tokens=_coerce_non_negative_int(
            result.get("input_tokens", 0),
            field_name="input_tokens",
        ),
        output_tokens=_coerce_non_negative_int(
            result.get("output_tokens", 0),
            field_name="output_tokens",
        ),
        llm_steps=_coerce_non_negative_int(
            result.get("llm_steps", 0),
            field_name="llm_steps",
        ),
        failure_category=_mask_text(result.get("failure_category") or ""),
        actor_id=_mask_text(actor_id if actor_id is not None else (result.get("actor_id") or "")),
        is_byok=bool(is_byok if is_byok is not None else result.get("is_byok", False)),
    )


__all__ = [
    "DEFAULT_MAX_TELEMETRY_ENTRIES",
    "JST",
    "AgentRunTelemetry",
    "DailyQuotaStatus",
    "ObservabilitySummary",
    "TelemetryStore",
    "build_telemetry_from_react_result",
    "estimate_llm_cost_usd",
    "evaluate_daily_platform_quota",
    "get_daily_platform_llm_budget_usd",
    "get_daily_user_query_limit",
    "summarize_7d_cost_leaderboard",
    "summarize_runs",
    "summarize_telemetry",
]
