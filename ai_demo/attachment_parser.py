"""Multimodal and document attachment parser with strict size, count, and PII guardrails."""

from __future__ import annotations

import csv
import io
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pypdf import PdfReader

if __package__:
    from .security_guardrails import mask_pii_data
else:
    _MODULE_DIR = Path(__file__).resolve().parent
    if str(_MODULE_DIR) not in sys.path:
        sys.path.insert(0, str(_MODULE_DIR))
    from security_guardrails import mask_pii_data

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_ATTACHMENTS_PER_MESSAGE = 3
MAX_PDF_PAGES = 30
MAX_CSV_PREVIEW_ROWS = 50
MAX_TEXT_CHARS = 12_000
MIN_PDF_TEXT_CHARS = 40

AttachmentKind = Literal["image", "pdf", "csv", "text"]

_EXTENSION_MAP: dict[str, tuple[AttachmentKind, str]] = {
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".webp": ("image", "image/webp"),
    ".pdf": ("pdf", "application/pdf"),
    ".csv": ("csv", "text/csv"),
    ".txt": ("text", "text/plain"),
    ".md": ("text", "text/markdown"),
}

SUPPORTED_EXTENSIONS: tuple[str, ...] = tuple(_EXTENSION_MAP.keys())
_TRUNCATION_SUFFIX = "\n...[truncated]"


@dataclass
class ParsedAttachment:
    """Normalized, PII-masked representation of an uploaded file attachment."""

    filename: str
    kind: AttachmentKind
    mime_type: str
    size_bytes: int
    text_context: str
    binary_bytes: bytes | None = None
    pii_masked_count: int = 0
    summary: str = ""
    warnings: tuple[str, ...] = ()


def _decode_text_bytes(raw_bytes: bytes) -> str:
    """Decode text bytes using UTF-8, then CP932, then Latin-1 with replacement."""
    for encoding in ("utf-8-sig", "utf-8", "cp932"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("latin-1", errors="replace")


def _truncate_text(text: str, limit: int = MAX_TEXT_CHARS) -> tuple[str, bool]:
    """Truncate text so its length never exceeds limit characters."""
    if len(text) <= limit:
        return text, False
    if limit <= len(_TRUNCATION_SUFFIX):
        return text[:limit], True
    return text[: limit - len(_TRUNCATION_SUFFIX)] + _TRUNCATION_SUFFIX, True


def parse_attachment(
    filename: str,
    raw_bytes: bytes,
    mime_type: str = "",
) -> ParsedAttachment:
    """Validate, parse, and PII-mask a single uploaded image, PDF, CSV, or text file."""
    clean_name = Path(str(filename or "")).name.strip()
    if not clean_name:
        raise ValueError("Attachment filename cannot be empty.")

    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ValueError(f"Attachment '{clean_name}' payload must be bytes.")
    payload = bytes(raw_bytes)
    size_bytes = len(payload)
    if size_bytes == 0:
        raise ValueError(f"Attachment '{clean_name}' is empty (0 bytes).")
    if size_bytes > MAX_ATTACHMENT_BYTES:
        raise ValueError(
            f"Attachment '{clean_name}' is {size_bytes:,} bytes, exceeding the "
            f"{MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB limit."
        )

    ext = Path(clean_name).suffix.lower()
    if ext not in _EXTENSION_MAP:
        supported = ", ".join(SUPPORTED_EXTENSIONS)
        raise ValueError(
            f"Unsupported attachment extension '{ext or '(none)'}' for '{clean_name}'. "
            f"Supported: {supported}."
        )

    kind, default_mime = _EXTENSION_MAP[ext]
    resolved_mime = (mime_type or "").strip() or default_mime
    warnings: list[str] = []

    if kind == "image":
        raw_context = (
            f"[Image Attachment] filename={clean_name} | mime_type={resolved_mime} | "
            f"size_bytes={size_bytes:,}"
        )
        masked_context, masked_count = mask_pii_data(raw_context)
        summary, _ = mask_pii_data(f"Image `{clean_name}` ({resolved_mime}, {size_bytes:,} bytes)")
        return ParsedAttachment(
            filename=clean_name,
            kind="image",
            mime_type=resolved_mime,
            size_bytes=size_bytes,
            text_context=masked_context,
            binary_bytes=payload,
            pii_masked_count=masked_count,
            summary=summary,
            warnings=(),
        )

    if kind == "pdf":
        try:
            reader = PdfReader(io.BytesIO(payload))
        except Exception as exc:
            raise ValueError(f"Failed to read PDF '{clean_name}': {exc}") from exc

        total_pages = len(reader.pages)
        pages_to_extract = min(total_pages, MAX_PDF_PAGES)
        if total_pages > MAX_PDF_PAGES:
            warnings.append(
                f"PDF has {total_pages} pages; truncated extraction to first {MAX_PDF_PAGES} pages."
            )

        page_blocks: list[str] = []
        for idx in range(pages_to_extract):
            page_text = (reader.pages[idx].extract_text() or "").strip()
            if page_text:
                page_blocks.append(f"[Page {idx + 1}]\n{page_text}")

        extracted_text = "\n\n".join(page_blocks)
        non_ws_count = len(re.sub(r"\s+", "", extracted_text))

        binary_out: bytes | None = None
        if non_ws_count < MIN_PDF_TEXT_CHARS:
            binary_out = payload
            warnings.append(
                f"Extracted only {non_ws_count} non-whitespace characters from PDF "
                f"(below {MIN_PDF_TEXT_CHARS}); likely a scanned PDF, retained raw bytes "
                "for Gemini multimodal fallback."
            )

        masked_text, masked_count = mask_pii_data(extracted_text)
        if not masked_text.strip():
            fallback_note, note_masked = mask_pii_data(
                f"[Scanned/Empty PDF Attachment] filename={clean_name} | "
                f"pages={total_pages} | size_bytes={size_bytes:,}"
            )
            masked_text = fallback_note
            masked_count += note_masked

        final_text, was_truncated = _truncate_text(masked_text, MAX_TEXT_CHARS)
        if was_truncated:
            warnings.append(f"PDF text context truncated to {MAX_TEXT_CHARS:,} characters.")

        mode_note = "multimodal raw-bytes fallback" if binary_out is not None else "text extracted"
        summary, _ = mask_pii_data(
            f"PDF `{clean_name}` ({total_pages} page(s), {non_ws_count:,} chars, {mode_note})"
        )
        return ParsedAttachment(
            filename=clean_name,
            kind="pdf",
            mime_type=resolved_mime,
            size_bytes=size_bytes,
            text_context=final_text,
            binary_bytes=binary_out,
            pii_masked_count=masked_count,
            summary=summary,
            warnings=tuple(warnings),
        )

    if kind == "csv":
        decoded = _decode_text_bytes(payload)
        rows = list(csv.reader(io.StringIO(decoded)))
        total_rows = len(rows)
        header = rows[0] if rows else []
        data_rows = rows[1:] if len(rows) > 1 else []
        num_cols = max((len(row) for row in rows), default=0)

        preview_rows = data_rows[:MAX_CSV_PREVIEW_ROWS]
        if len(data_rows) > MAX_CSV_PREVIEW_ROWS:
            warnings.append(
                f"CSV has {len(data_rows)} data rows; "
                f"preview capped at {MAX_CSV_PREVIEW_ROWS} rows."
            )

        lines: list[str] = [
            f"[CSV Attachment] filename={clean_name} | total_rows={total_rows} | "
            f"data_rows={len(data_rows)} | columns={num_cols}",
            f"Columns: {json.dumps(header, ensure_ascii=False)}",
        ]
        if preview_rows:
            lines.append("Preview Rows:")
            for row_idx, row in enumerate(preview_rows, start=1):
                lines.append(f"Row {row_idx}: {' | '.join(row)}")

        raw_csv_text = "\n".join(lines)
        masked_text, masked_count = mask_pii_data(raw_csv_text)
        final_text, was_truncated = _truncate_text(masked_text, MAX_TEXT_CHARS)
        if was_truncated:
            warnings.append(f"CSV preview truncated to {MAX_TEXT_CHARS:,} characters.")

        summary, _ = mask_pii_data(
            f"CSV `{clean_name}` ({total_rows} total rows, {num_cols} cols, "
            f"preview {len(preview_rows)} data rows)"
        )
        return ParsedAttachment(
            filename=clean_name,
            kind="csv",
            mime_type=resolved_mime,
            size_bytes=size_bytes,
            text_context=final_text,
            binary_bytes=None,
            pii_masked_count=masked_count,
            summary=summary,
            warnings=tuple(warnings),
        )

    # kind == "text" (.txt / .md)
    decoded = _decode_text_bytes(payload)
    masked_text, masked_count = mask_pii_data(decoded)
    final_text, was_truncated = _truncate_text(masked_text, MAX_TEXT_CHARS)
    if was_truncated:
        warnings.append(f"Text attachment truncated to {MAX_TEXT_CHARS:,} characters.")

    summary, _ = mask_pii_data(
        f"Text `{clean_name}` ({size_bytes:,} bytes, {len(final_text):,} chars)"
    )
    return ParsedAttachment(
        filename=clean_name,
        kind="text",
        mime_type=resolved_mime,
        size_bytes=size_bytes,
        text_context=final_text,
        binary_bytes=None,
        pii_masked_count=masked_count,
        summary=summary,
        warnings=tuple(warnings),
    )


def parse_attachments(
    files: list[tuple[str, bytes, str]] | list[tuple[str, bytes]],
) -> list[ParsedAttachment]:
    """Validate message-level attachment cap and parse all uploaded files."""
    if len(files) > MAX_ATTACHMENTS_PER_MESSAGE:
        raise ValueError(
            f"Too many attachments ({len(files)}); maximum allowed per message is "
            f"{MAX_ATTACHMENTS_PER_MESSAGE}."
        )

    parsed: list[ParsedAttachment] = []
    for item in files:
        if len(item) == 2:
            filename, raw_bytes = item
            mime_type = ""
        elif len(item) == 3:
            filename, raw_bytes, mime_type = item
        else:
            raise ValueError("Each attachment tuple must be (filename, raw_bytes[, mime_type]).")
        parsed.append(parse_attachment(filename=filename, raw_bytes=raw_bytes, mime_type=mime_type))
    return parsed


def to_session_metadata(attachments: list[ParsedAttachment]) -> list[dict[str, Any]]:
    """Serialize ParsedAttachment objects into JSON-safe metadata dicts without binary_bytes."""
    metadata: list[dict[str, Any]] = []
    for att in attachments:
        if isinstance(att, dict):
            filename = str(att.get("filename") or "")
            kind = str(att.get("kind") or "")
            mime_type = str(att.get("mime_type") or "")
            size_bytes = int(att.get("size_bytes") or 0)
            pii_masked_count = int(att.get("pii_masked_count") or 0)
            summary_raw = str(att.get("summary") or "")
            warnings_raw = list(att.get("warnings") or [])
            has_binary = bool(att.get("binary_bytes"))
        else:
            filename = att.filename
            kind = att.kind
            mime_type = att.mime_type
            size_bytes = att.size_bytes
            pii_masked_count = att.pii_masked_count
            summary_raw = att.summary
            warnings_raw = list(att.warnings)
            has_binary = att.binary_bytes is not None

        masked_summary, _ = mask_pii_data(summary_raw)
        masked_warnings = [mask_pii_data(str(w))[0] for w in warnings_raw]
        metadata.append(
            {
                "filename": mask_pii_data(filename)[0],
                "kind": kind,
                "mime_type": mime_type,
                "size_bytes": size_bytes,
                "pii_masked_count": pii_masked_count,
                "summary": masked_summary,
                "warnings": masked_warnings,
                "has_binary": has_binary,
            }
        )
    return metadata


__all__ = [
    "AttachmentKind",
    "MAX_ATTACHMENTS_PER_MESSAGE",
    "MAX_ATTACHMENT_BYTES",
    "MAX_CSV_PREVIEW_ROWS",
    "MAX_PDF_PAGES",
    "MAX_TEXT_CHARS",
    "MIN_PDF_TEXT_CHARS",
    "ParsedAttachment",
    "SUPPORTED_EXTENSIONS",
    "parse_attachment",
    "parse_attachments",
    "to_session_metadata",
]
