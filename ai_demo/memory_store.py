"""Dual-layer persistent workspace store (Session Store + Memory Store) for Chrono Quest."""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any

if __package__:
    from .security_guardrails import mask_pii_data
else:
    _MODULE_DIR = Path(__file__).resolve().parent
    if str(_MODULE_DIR) not in sys.path:
        sys.path.insert(0, str(_MODULE_DIR))
    from security_guardrails import mask_pii_data

MEMORY_CATEGORIES: tuple[str, ...] = (
    "definitions",
    "preferences",
    "workflows",
    "insights",
)
DEFAULT_ACTOR_ID = "default_operator"
DEFAULT_LOCAL_WORKSPACE_DIR = Path(__file__).resolve().parent.parent / "local_ai_workspace"
JST = datetime.timezone(datetime.timedelta(hours=9))

_SAFE_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


def _sanitize_identifier(value: str, label: str) -> str:
    """Validate an identifier to prevent path traversal or unsafe GCS object names."""
    if not isinstance(value, str):
        raise ValueError(f"Invalid {label}: expected string, got {type(value).__name__}.")
    cleaned = value.strip()
    if (
        not cleaned
        or ".." in cleaned
        or cleaned in {".", ".."}
        or not _SAFE_IDENTIFIER_RE.fullmatch(cleaned)
    ):
        raise ValueError(
            f"Invalid {label} {value!r}: must match ^[A-Za-z0-9_.-]{{1,80}}$ without '..'."
        )
    return cleaned


def _strip_binary_and_mask_attachment(att: Any) -> dict[str, Any]:
    """Return a JSON-safe attachment metadata copy without raw binary_bytes."""
    if not isinstance(att, dict):
        masked_text, _ = mask_pii_data(str(att))
        return {"summary": masked_text}

    sanitized: dict[str, Any] = {}
    for key, val in att.items():
        if key == "binary_bytes":
            continue
        if isinstance(val, bytes):
            continue
        if isinstance(val, str):
            masked_val, _ = mask_pii_data(val)
            sanitized[key] = masked_val
        elif isinstance(val, (list, tuple)):
            sanitized[key] = [
                mask_pii_data(str(item))[0] if isinstance(item, str) else item
                for item in val
                if not isinstance(item, bytes)
            ]
        else:
            sanitized[key] = val
    return sanitized


def _sanitize_message(msg: Any) -> dict[str, Any]:
    """Copy a chat message dict, mask PII in content, and strip attachment binaries."""
    if not isinstance(msg, dict):
        masked_text, _ = mask_pii_data(str(msg))
        return {"role": "user", "content": masked_text}

    cleaned = dict(msg)
    cleaned["role"] = str(msg.get("role", "user")).strip() or "user"
    raw_content = str(msg.get("content", ""))
    masked_content, _ = mask_pii_data(raw_content)
    cleaned["content"] = masked_content

    if "attachments" in cleaned and isinstance(cleaned["attachments"], list):
        cleaned["attachments"] = [
            _strip_binary_and_mask_attachment(item) for item in cleaned["attachments"]
        ]
    return cleaned


class WorkspaceStore:
    """Persistent dual-layer store supporting GCS bucket and local filesystem fallback."""

    def __init__(
        self,
        bucket_name: str | None = None,
        local_dir: Path | None = None,
        storage_client: Any | None = None,
    ) -> None:
        resolved_bucket = (
            bucket_name if bucket_name is not None else os.environ.get("AI_WORKSPACE_BUCKET", "")
        ).strip()

        self._last_timestamp: datetime.datetime | None = None
        if resolved_bucket:
            self._backend_name = "gcs"
            self._bucket_name = resolved_bucket
            if storage_client is None:
                from google.cloud import storage

                storage_client = storage.Client()
            self._storage_client = storage_client
            self._bucket = self._storage_client.bucket(self._bucket_name)
            self._local_dir: Path | None = None
        else:
            self._backend_name = "local"
            self._bucket_name = ""
            self._storage_client = None
            self._bucket = None
            self._local_dir = (
                Path(local_dir) if local_dir is not None else DEFAULT_LOCAL_WORKSPACE_DIR
            )

    @property
    def backend_name(self) -> str:
        """Return active storage backend name ('gcs' or 'local')."""
        return self._backend_name

    def _now_jst(self) -> datetime.datetime:
        """Return monotonically increasing JST datetime to prevent rapid-save timestamp ties."""
        now = datetime.datetime.now(JST)
        if self._last_timestamp is not None and now <= self._last_timestamp:
            now = self._last_timestamp + datetime.timedelta(microseconds=1)
        self._last_timestamp = now
        return now

    def _now_jst_iso(self) -> str:
        """Return current JST ISO-8601 timestamp string."""
        return self._now_jst().isoformat()

    def _read_text(self, relative_path: str) -> str | None:
        """Read UTF-8 text from local directory or GCS object; return None if missing."""
        if self._backend_name == "local":
            assert self._local_dir is not None
            target = self._local_dir / relative_path
            if not target.is_file():
                return None
            return target.read_text(encoding="utf-8")

        assert self._bucket is not None
        blob = self._bucket.blob(relative_path)
        if not blob.exists():
            return None
        try:
            return blob.download_as_text(encoding="utf-8")
        except Exception as exc:
            if getattr(exc, "code", None) == 404:
                return None
            raise

    def _write_text(self, relative_path: str, text: str) -> None:
        """Write UTF-8 JSON text to local directory or GCS object."""
        if self._backend_name == "local":
            assert self._local_dir is not None
            target = self._local_dir / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            return

        assert self._bucket is not None
        blob = self._bucket.blob(relative_path)
        blob.upload_from_string(text, content_type="application/json")

    def _delete_object(self, relative_path: str) -> bool:
        """Delete local file or GCS object if it exists."""
        if self._backend_name == "local":
            assert self._local_dir is not None
            target = self._local_dir / relative_path
            if not target.is_file():
                return False
            target.unlink()
            return True

        assert self._bucket is not None
        blob = self._bucket.blob(relative_path)
        if not blob.exists():
            return False
        try:
            blob.delete()
            return True
        except Exception as exc:
            if getattr(exc, "code", None) == 404:
                return False
            raise

    def _list_json_paths(self, prefix: str) -> list[str]:
        """List relative JSON object paths under a given directory/object prefix."""
        if self._backend_name == "local":
            assert self._local_dir is not None
            target_dir = self._local_dir / prefix.rstrip("/")
            if not target_dir.is_dir():
                return []
            clean_prefix = prefix.rstrip("/")
            return [
                f"{clean_prefix}/{path.name}"
                for path in sorted(target_dir.glob("*.json"))
                if path.is_file()
            ]

        assert self._bucket is not None
        blobs = self._bucket.list_blobs(prefix=prefix)
        return [
            str(blob.name) for blob in blobs if str(getattr(blob, "name", "")).endswith(".json")
        ]

    # ------------------------------------------------------------------
    # Session Store (Episodic Memory)
    # ------------------------------------------------------------------

    @staticmethod
    def _session_path(actor_id: str, session_id: str) -> str:
        return f"chat_sessions/{actor_id}/{session_id}.json"

    def save_session(
        self,
        actor_id: str,
        session_data: dict[str, Any],
    ) -> dict[str, Any]:
        """Sanitize, strip attachment binaries, mask PII, and persist a chat session."""
        safe_actor = _sanitize_identifier(actor_id, "actor_id")
        if not isinstance(session_data, dict):
            raise ValueError("session_data must be a dictionary.")

        now = self._now_jst()
        now_iso = now.isoformat()
        raw_session_id = session_data.get("session_id")
        if raw_session_id is not None and str(raw_session_id).strip():
            safe_session_id = _sanitize_identifier(str(raw_session_id), "session_id")
        else:
            safe_session_id = f"sess_{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

        raw_messages = session_data.get("messages") or []
        sanitized_messages = [_sanitize_message(msg) for msg in raw_messages]

        raw_title = str(session_data.get("title") or "").strip()
        if not raw_title:
            first_user = next(
                (
                    msg["content"]
                    for msg in sanitized_messages
                    if msg.get("role") == "user" and msg.get("content", "").strip()
                ),
                "",
            )
            raw_title = first_user[:60].strip() or "Untitled Session"
        masked_title, _ = mask_pii_data(raw_title)

        created_at = str(session_data.get("created_at_jst") or "").strip() or now_iso

        payload = dict(session_data)
        payload["session_id"] = safe_session_id
        payload["actor_id"] = safe_actor
        payload["title"] = masked_title
        payload["created_at_jst"] = created_at
        payload["updated_at_jst"] = now_iso
        payload["messages"] = sanitized_messages

        if "attachments" in payload and isinstance(payload["attachments"], list):
            payload["attachments"] = [
                _strip_binary_and_mask_attachment(item) for item in payload["attachments"]
            ]

        self._write_text(
            self._session_path(safe_actor, safe_session_id),
            json.dumps(payload, ensure_ascii=False, indent=2),
        )
        return payload

    def load_session(self, actor_id: str, session_id: str) -> dict[str, Any] | None:
        """Load one persisted chat session JSON, or None if missing."""
        safe_actor = _sanitize_identifier(actor_id, "actor_id")
        safe_session = _sanitize_identifier(session_id, "session_id")
        raw = self._read_text(self._session_path(safe_actor, safe_session))
        if raw is None:
            return None
        loaded = json.loads(raw)
        return loaded if isinstance(loaded, dict) else None

    def list_sessions(self, actor_id: str, limit: int = 30) -> list[dict[str, Any]]:
        """List session summaries for an actor ordered by updated_at_jst descending."""
        safe_actor = _sanitize_identifier(actor_id, "actor_id")
        paths = self._list_json_paths(f"chat_sessions/{safe_actor}/")
        summaries: list[dict[str, Any]] = []
        for path in paths:
            raw = self._read_text(path)
            if not raw:
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            messages = data.get("messages") or []
            summaries.append(
                {
                    "session_id": str(data.get("session_id") or Path(path).stem),
                    "title": str(data.get("title") or "Untitled Session"),
                    "created_at_jst": str(data.get("created_at_jst") or ""),
                    "updated_at_jst": str(data.get("updated_at_jst") or ""),
                    "message_count": len(messages) if isinstance(messages, list) else 0,
                }
            )

        summaries.sort(key=lambda item: item.get("updated_at_jst", ""), reverse=True)
        resolved_limit = max(0, int(limit))
        return summaries[:resolved_limit]

    def delete_session(self, actor_id: str, session_id: str) -> bool:
        """Delete one persisted chat session; return True if deleted."""
        safe_actor = _sanitize_identifier(actor_id, "actor_id")
        safe_session = _sanitize_identifier(session_id, "session_id")
        return self._delete_object(self._session_path(safe_actor, safe_session))

    def export_session_markdown(self, session_data: dict[str, Any]) -> str:
        """Render a persisted or in-memory chat session dict as clean PII-masked Markdown."""
        title = str(session_data.get("title") or "Chrono Quest Session").strip()
        session_id = str(session_data.get("session_id") or "unsaved").strip()
        actor_id = str(session_data.get("actor_id") or DEFAULT_ACTOR_ID).strip()
        created_at = str(session_data.get("created_at_jst") or "N/A").strip()
        updated_at = str(session_data.get("updated_at_jst") or "N/A").strip()

        lines: list[str] = [
            f"# {title}",
            "",
            f"- **Session ID**: `{session_id}`",
            f"- **Actor ID**: `{actor_id}`",
            f"- **Created (JST)**: {created_at}",
            f"- **Updated (JST)**: {updated_at}",
            "",
            "---",
            "",
        ]

        messages = session_data.get("messages") or []
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "user").strip().capitalize()
            content = str(msg.get("content") or "").strip()
            lines.append(f"### {role}")
            lines.append("")
            lines.append(content if content else "_(empty)_")
            attachments = msg.get("attachments") or []
            if attachments:
                att_names = [
                    str(att.get("filename") or att.get("summary") or "attachment")
                    if isinstance(att, dict)
                    else str(att)
                    for att in attachments
                ]
                lines.append("")
                lines.append(f"- **Attachments**: {', '.join(att_names)}")
            lines.append("")

        raw_md = "\n".join(lines).strip() + "\n"
        masked_md, _ = mask_pii_data(raw_md)
        return masked_md

    # ------------------------------------------------------------------
    # Memory Store (Semantic + Procedural Memory)
    # ------------------------------------------------------------------

    @staticmethod
    def _memory_category_path(actor_id: str, category: str) -> str:
        return f"memory_store/{actor_id}/{category}.json"

    @staticmethod
    def _validate_category(category: str) -> str:
        cleaned = str(category or "").strip()
        if cleaned not in MEMORY_CATEGORIES:
            allowed = ", ".join(MEMORY_CATEGORIES)
            raise ValueError(f"Invalid memory category {category!r}; expected one of: {allowed}.")
        return cleaned

    def _load_category_memories(
        self,
        actor_id: str,
        category: str,
    ) -> list[dict[str, Any]]:
        raw = self._read_text(self._memory_category_path(actor_id, category))
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
        if isinstance(parsed, dict) and isinstance(parsed.get("memories"), list):
            return [item for item in parsed["memories"] if isinstance(item, dict)]
        return []

    def _save_category_memories(
        self,
        actor_id: str,
        category: str,
        items: list[dict[str, Any]],
    ) -> None:
        self._write_text(
            self._memory_category_path(actor_id, category),
            json.dumps(items, ensure_ascii=False, indent=2),
        )

    def list_memories(
        self,
        actor_id: str,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return durable memories for an actor (optionally filtered by category), newest first."""
        safe_actor = _sanitize_identifier(actor_id, "actor_id")
        categories = (
            (self._validate_category(category),) if category is not None else MEMORY_CATEGORIES
        )
        all_items: list[dict[str, Any]] = []
        for cat in categories:
            all_items.extend(self._load_category_memories(safe_actor, cat))

        all_items.sort(key=lambda item: str(item.get("updated_at_jst") or ""), reverse=True)
        return all_items

    def upsert_memory(
        self,
        actor_id: str,
        category: str,
        title: str,
        content: str,
        evidence: str = "",
        confidence: float = 0.9,
        supersedes_id: str | None = None,
        source_session_id: str | None = None,
    ) -> dict[str, Any]:
        """Insert, deduplicate-update, or supersede a durable PII-masked memory entry."""
        safe_actor = _sanitize_identifier(actor_id, "actor_id")
        safe_category = self._validate_category(category)

        clean_title, _ = mask_pii_data(str(title or "").strip())
        clean_content, _ = mask_pii_data(str(content or "").strip())
        clean_evidence, _ = mask_pii_data(str(evidence or "").strip())
        if not clean_title or not clean_content:
            raise ValueError("Memory title and content must be non-empty.")

        resolved_confidence = float(confidence)
        now = self._now_jst()
        now_iso = now.isoformat()
        clean_supersedes = (
            str(supersedes_id).strip()
            if supersedes_id is not None and str(supersedes_id).strip()
            else None
        )
        clean_source_session = (
            str(source_session_id).strip()
            if source_session_id is not None and str(source_session_id).strip()
            else None
        )

        superseded_title: str | None = None
        if clean_supersedes:
            for cat in MEMORY_CATEGORIES:
                cat_items = self._load_category_memories(safe_actor, cat)
                remaining: list[dict[str, Any]] = []
                removed = False
                for item in cat_items:
                    if item.get("memory_id") == clean_supersedes:
                        superseded_title = str(item.get("title") or "") or None
                        removed = True
                    else:
                        remaining.append(item)
                if removed:
                    self._save_category_memories(safe_actor, cat, remaining)

        target_items = self._load_category_memories(safe_actor, safe_category)
        norm_title = clean_title.strip().lower()

        if not clean_supersedes:
            for idx, existing in enumerate(target_items):
                if str(existing.get("title") or "").strip().lower() == norm_title:
                    updated = {
                        **existing,
                        "actor_id": safe_actor,
                        "category": safe_category,
                        "title": clean_title,
                        "content": clean_content,
                        "evidence": clean_evidence,
                        "confidence": resolved_confidence,
                        "updated_at_jst": now_iso,
                        "source_session_id": clean_source_session
                        or existing.get("source_session_id"),
                    }
                    target_items[idx] = updated
                    self._save_category_memories(safe_actor, safe_category, target_items)
                    return updated

        new_entry = {
            "memory_id": f"mem_{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}",
            "actor_id": safe_actor,
            "category": safe_category,
            "title": clean_title,
            "content": clean_content,
            "evidence": clean_evidence,
            "confidence": resolved_confidence,
            "created_at_jst": now_iso,
            "updated_at_jst": now_iso,
            "source_session_id": clean_source_session,
            "supersedes_id": clean_supersedes,
            "superseded_title": superseded_title,
        }
        target_items.append(new_entry)
        self._save_category_memories(safe_actor, safe_category, target_items)
        return new_entry

    def delete_memory(self, actor_id: str, memory_id: str) -> bool:
        """Delete a single long-term memory entry across categories without touching sessions."""
        safe_actor = _sanitize_identifier(actor_id, "actor_id")
        safe_memory_id = _sanitize_identifier(memory_id, "memory_id")

        for cat in MEMORY_CATEGORIES:
            items = self._load_category_memories(safe_actor, cat)
            remaining = [item for item in items if item.get("memory_id") != safe_memory_id]
            if len(remaining) != len(items):
                self._save_category_memories(safe_actor, cat, remaining)
                return True
        return False

    def build_memory_index(self, actor_id: str) -> str:
        """Build a compact multi-line memory index for lightweight system-prompt injection."""
        memories = self.list_memories(actor_id)
        if not memories:
            return ""
        lines = [
            f"- [{item.get('category', '')}] ({item.get('memory_id', '')}) {item.get('title', '')}"
            for item in memories
        ]
        masked, _ = mask_pii_data("\n".join(lines))
        return masked

    def search_memories(self, actor_id: str, query: str = "") -> str:
        """Search durable memories by keyword score and return formatted Markdown."""
        memories = self.list_memories(actor_id)
        if not memories:
            return ""

        clean_query = str(query or "").strip()
        if clean_query:
            terms = [t.lower() for t in re.split(r"[\s,、。/]+", clean_query) if t.strip()]
            scored: list[tuple[int, str, dict[str, Any]]] = []
            for item in memories:
                title = str(item.get("title") or "")
                content = str(item.get("content") or "")
                evidence = str(item.get("evidence") or "")
                cat = str(item.get("category") or "")
                haystack = f"{cat}\n{title}\n{content}\n{evidence}".lower()
                title_lower = title.lower()

                score = sum(haystack.count(term) for term in terms)
                score += sum(2 for term in terms if term in title_lower)
                if clean_query.lower() in haystack:
                    score += 5
                if score > 0:
                    scored.append((score, str(item.get("updated_at_jst") or ""), item))

            if not scored:
                return ""
            scored.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
            selected = [entry[2] for entry in scored]
        else:
            selected = memories

        blocks: list[str] = []
        for item in selected:
            evidence_str = str(item.get("evidence") or "").strip() or "N/A"
            confidence_val = float(item.get("confidence") or 0.0)
            updated_at = str(item.get("updated_at_jst") or "N/A")
            blocks.append(
                f"#### [{item.get('category', '')}] {item.get('title', '')} "
                f"(`{item.get('memory_id', '')}`)\n"
                f"{item.get('content', '')}\n"
                f"- **Evidence**: {evidence_str}\n"
                f"- **Confidence**: {confidence_val:.2f} | **Updated (JST)**: {updated_at}"
            )

        masked_md, _ = mask_pii_data("\n\n".join(blocks))
        return masked_md


__all__ = [
    "DEFAULT_ACTOR_ID",
    "DEFAULT_LOCAL_WORKSPACE_DIR",
    "JST",
    "MEMORY_CATEGORIES",
    "WorkspaceStore",
    "_sanitize_identifier",
]
