"""Structured stderr-only JSON audit logger for the LiveOps MCP server."""

from __future__ import annotations

import datetime
import json
import sys
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TextIO

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from ai_demo.security_guardrails import mask_pii_data  # noqa: E402

_MAX_DETAIL_CHARS = 500


def _sanitize_text(value: str | None) -> tuple[str, int]:
    """Normalize single-line text and mask PII using platform security guardrails."""
    if value is None:
        return "", 0
    cleaned = " ".join(str(value).splitlines()).strip()
    masked, count = mask_pii_data(cleaned)
    return masked, count


@dataclass(frozen=True)
class AuditRecord:
    """Immutable structured audit entry emitted to stderr per MCP tool call."""

    timestamp_utc: str
    game_id: str
    session_id: str
    tool_name: str
    status: str
    bytes_billed: int
    masked_pii_count: int
    elapsed_ms: float
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize record into a JSON-ready dictionary, omitting unset optional detail."""
        payload = asdict(self)
        if self.detail is None:
            payload.pop("detail", None)
        return payload


def build_audit_record(
    *,
    game_id: str,
    session_id: str,
    tool_name: str,
    status: str,
    bytes_billed: int = 0,
    masked_pii_count: int = 0,
    elapsed_ms: float = 0.0,
    detail: str | None = None,
    timestamp_utc: str | None = None,
) -> AuditRecord:
    """Build a PII-masked structured AuditRecord."""
    safe_game_id, game_masked = _sanitize_text(game_id)
    safe_session_id, session_masked = _sanitize_text(session_id)
    safe_tool_name, tool_masked = _sanitize_text(tool_name)
    safe_status, status_masked = _sanitize_text(status)

    safe_detail: str | None = None
    detail_masked = 0
    if detail is not None:
        masked_detail, detail_masked = _sanitize_text(detail)
        if len(masked_detail) > _MAX_DETAIL_CHARS:
            masked_detail = masked_detail[: _MAX_DETAIL_CHARS - 3] + "..."
        safe_detail = masked_detail

    total_masked = (
        max(0, int(masked_pii_count))
        + game_masked
        + session_masked
        + tool_masked
        + status_masked
        + detail_masked
    )
    resolved_ts = (
        timestamp_utc if timestamp_utc else datetime.datetime.now(datetime.UTC).isoformat()
    )

    return AuditRecord(
        timestamp_utc=resolved_ts,
        game_id=safe_game_id or "unknown",
        session_id=safe_session_id or "default",
        tool_name=safe_tool_name or "unknown",
        status=safe_status or "unknown",
        bytes_billed=max(0, int(bytes_billed)),
        masked_pii_count=total_masked,
        elapsed_ms=round(max(0.0, float(elapsed_ms)), 2),
        detail=safe_detail,
    )


class StderrAuditLogger:
    """Thread-safe JSON-lines audit logger writing exclusively to stderr."""

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream
        self._lock = threading.Lock()

    def emit(self, record: AuditRecord) -> dict[str, Any]:
        """Write one structured JSON audit record to stderr without touching stdout."""
        payload = record.to_dict()
        line = json.dumps(payload, ensure_ascii=False)
        target = self._stream if self._stream is not None else sys.stderr
        if target is sys.stdout:
            raise RuntimeError("Audit logger is strictly prohibited from writing to sys.stdout.")
        with self._lock:
            target.write(line + "\n")
            target.flush()
        return payload

    def log(
        self,
        *,
        game_id: str,
        session_id: str,
        tool_name: str,
        status: str,
        bytes_billed: int = 0,
        masked_pii_count: int = 0,
        elapsed_ms: float = 0.0,
        detail: str | None = None,
    ) -> dict[str, Any]:
        """Create and emit a PII-masked JSON audit record to stderr."""
        record = build_audit_record(
            game_id=game_id,
            session_id=session_id,
            tool_name=tool_name,
            status=status,
            bytes_billed=bytes_billed,
            masked_pii_count=masked_pii_count,
            elapsed_ms=elapsed_ms,
            detail=detail,
        )
        return self.emit(record)


__all__ = [
    "AuditRecord",
    "StderrAuditLogger",
    "build_audit_record",
]
