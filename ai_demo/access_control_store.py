"""Thread-safe persistent RBAC access control store (zero plaintext PII, zero Streamlit)."""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
import tempfile
import threading
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import Any

if __package__:
    from .memory_store import JST, WorkspaceStore
else:
    _MODULE_DIR = Path(__file__).resolve().parent
    if str(_MODULE_DIR) not in sys.path:
        sys.path.insert(0, str(_MODULE_DIR))
    from memory_store import JST, WorkspaceStore

RBAC_RELPATH = "access_control/rbac.json"
RBAC_SCHEMA_VERSION = 1
MAX_DYNAMIC_ADMINS = 50
MAX_STATIC_MEMBERS_PER_TENANT = 50
MAX_DISPLAY_HINTS = 500

PRINCIPAL_ID_RE = re.compile(r"^uid_[0-9a-f]{16}$")
GAME_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
_PLAINTEXT_EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")
_MASKED_EMAIL_RE = re.compile(r"^(?:[a-z0-9._%+-]\*\*\*|\*\*\*)@[a-z0-9.-]+\.[a-z]{2,}$")


def _validate_principal_id(value: Any, label: str = "principal_id") -> str:
    """Validate hashed principal ID against ^uid_[0-9a-f]{16}$ (never plaintext emails)."""
    if not isinstance(value, str):
        raise ValueError(f"Invalid {label} type: expected str, got {type(value).__name__}.")
    cleaned = value.strip()
    if not PRINCIPAL_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid {label} {value!r}: must match ^uid_[0-9a-f]{{16}}$.")
    return cleaned


def _validate_game_id(value: Any) -> str:
    """Validate tenant game_id against ^[a-z][a-z0-9_]{1,31}$."""
    if not isinstance(value, str):
        raise ValueError(f"Invalid game_id type: expected str, got {type(value).__name__}.")
    cleaned = value.strip().lower()
    if not GAME_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid game_id {value!r}: must match ^[a-z][a-z0-9_]{{1,31}}$.")
    return cleaned


def sanitize_masked_email(raw_value: Any) -> str:
    """Guarantee only masked email format (e.g. 'm***@example.com') or '***' is persisted."""
    cleaned = str(raw_value or "").strip().lower()
    if not cleaned or cleaned == "***":
        return "***"
    if _MASKED_EMAIL_RE.fullmatch(cleaned):
        return cleaned
    if _PLAINTEXT_EMAIL_RE.fullmatch(cleaned):
        local, domain = cleaned.split("@", maxsplit=1)
        return f"{local[0]}***@{domain}" if local else f"***@{domain}"
    return "***"


def _empty_state() -> dict[str, Any]:
    return {
        "version": RBAC_SCHEMA_VERSION,
        "dynamic_admins": [],
        "static_tenant_members": {},
        "member_display_hints": {},
        "updated_at_jst": "",
    }


def _sanitize_entry(raw_entry: Any) -> dict[str, str] | None:
    if not isinstance(raw_entry, dict):
        return None
    try:
        pid = _validate_principal_id(raw_entry.get("principal_id"))
    except ValueError:
        return None
    raw_added_by = str(raw_entry.get("added_by") or "").strip()
    added_by = raw_added_by if PRINCIPAL_ID_RE.fullmatch(raw_added_by) else ""
    return {
        "principal_id": pid,
        "masked_email": sanitize_masked_email(raw_entry.get("masked_email")),
        "added_by": added_by,
        "added_at_jst": str(raw_entry.get("added_at_jst") or "").strip(),
    }


def _sanitize_loaded_state(parsed: Any) -> dict[str, Any]:
    """Validate and re-mask loaded RBAC JSON state, failing closed on malformed entries."""
    if not isinstance(parsed, dict):
        return _empty_state()

    admins: list[dict[str, str]] = []
    seen_admins: set[str] = set()
    raw_admins = parsed.get("dynamic_admins")
    if isinstance(raw_admins, list):
        for item in raw_admins:
            entry = _sanitize_entry(item)
            if entry is None or entry["principal_id"] in seen_admins:
                continue
            seen_admins.add(entry["principal_id"])
            admins.append(entry)
            if len(admins) >= MAX_DYNAMIC_ADMINS:
                break

    static_members: dict[str, list[dict[str, str]]] = {}
    raw_static = parsed.get("static_tenant_members")
    if isinstance(raw_static, dict):
        for raw_gid, raw_list in raw_static.items():
            try:
                gid = _validate_game_id(raw_gid)
            except ValueError:
                continue
            if not isinstance(raw_list, list):
                continue
            cleaned_list: list[dict[str, str]] = []
            seen_members: set[str] = set()
            for item in raw_list:
                entry = _sanitize_entry(item)
                if entry is None or entry["principal_id"] in seen_members:
                    continue
                seen_members.add(entry["principal_id"])
                cleaned_list.append(entry)
                if len(cleaned_list) >= MAX_STATIC_MEMBERS_PER_TENANT:
                    break
            if cleaned_list:
                static_members[gid] = cleaned_list

    hints: dict[str, str] = {}
    raw_hints = parsed.get("member_display_hints")
    if isinstance(raw_hints, dict):
        for raw_pid, raw_masked in raw_hints.items():
            try:
                pid = _validate_principal_id(raw_pid)
            except ValueError:
                continue
            masked = sanitize_masked_email(raw_masked)
            if masked != "***":
                hints[pid] = masked
                if len(hints) >= MAX_DISPLAY_HINTS:
                    break

    return {
        "version": RBAC_SCHEMA_VERSION,
        "dynamic_admins": admins,
        "static_tenant_members": static_members,
        "member_display_hints": hints,
        "updated_at_jst": str(parsed.get("updated_at_jst") or "").strip(),
    }


class AccessControlStore:
    """Thread-safe dual-backend (local + GCS) RBAC store holding zero plaintext PII."""

    def __init__(
        self,
        workspace_store: WorkspaceStore | None = None,
        *,
        bucket_name: str | None = None,
        local_dir: Path | None = None,
        storage_client: Any | None = None,
    ) -> None:
        if workspace_store is not None and any(
            val is not None for val in (bucket_name, local_dir, storage_client)
        ):
            raise ValueError(
                "Specify either workspace_store or explicit bucket_name/local_dir/storage_client."
            )
        if workspace_store is not None:
            self._workspace_store = workspace_store
        else:
            self._workspace_store = WorkspaceStore(
                bucket_name=bucket_name,
                local_dir=local_dir,
                storage_client=storage_client,
            )
        self._lock = threading.RLock()
        self._last_timestamp: datetime.datetime | None = None

    @property
    def backend_name(self) -> str:
        """Return underlying storage backend ('gcs' or 'local')."""
        return str(self._workspace_store.backend_name)

    def _local_root_dir(self) -> Path | None:
        local_root = getattr(self._workspace_store, "local_root", None)
        if local_root is None:
            local_root = getattr(self._workspace_store, "_local_dir", None)
        return Path(local_root).resolve() if local_root is not None else None

    def _safe_local_target(self) -> Path:
        base_dir = self._local_root_dir()
        if base_dir is None:
            raise RuntimeError("Local workspace directory is not configured.")
        target = (base_dir / RBAC_RELPATH).resolve()
        if target == base_dir or not target.is_relative_to(base_dir):
            raise ValueError(f"Unsafe path escaping workspace root: {RBAC_RELPATH!r}.")
        return target

    def _now_jst_iso(self) -> str:
        now = datetime.datetime.now(JST)
        if self._last_timestamp is not None and now <= self._last_timestamp:
            now = self._last_timestamp + datetime.timedelta(microseconds=1)
        self._last_timestamp = now
        return now.isoformat()

    def _read_state_unlocked(self) -> dict[str, Any]:
        raw: str | None
        if self.backend_name == "local" and self._local_root_dir() is not None:
            target = self._safe_local_target()
            raw = target.read_text(encoding="utf-8") if target.is_file() else None
        else:
            raw = self._workspace_store._read_text(RBAC_RELPATH)
        if not raw:
            return _empty_state()
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            print(
                f"[AccessControl Warning] Malformed {RBAC_RELPATH}; failing closed: {exc}",
                file=sys.stderr,
            )
            return _empty_state()
        return _sanitize_loaded_state(parsed)

    def _write_state_unlocked(self, state: dict[str, Any]) -> None:
        sanitized = _sanitize_loaded_state(state)
        sanitized["updated_at_jst"] = self._now_jst_iso()
        payload = json.dumps(sanitized, ensure_ascii=False, indent=2)

        if self.backend_name == "local" and self._local_root_dir() is not None:
            target = self._safe_local_target()
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".tmp_",
                suffix=".part",
                dir=str(target.parent),
            )
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(payload)
                os.replace(tmp_path, target)
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            return

        bucket = getattr(self._workspace_store, "_bucket", None)
        if bucket is not None:
            blob = bucket.blob(RBAC_RELPATH)
            blob.upload_from_string(payload, content_type="application/json")
            return

        self._workspace_store._write_text(RBAC_RELPATH, payload)

    @staticmethod
    def _record_hint_in_state(state: dict[str, Any], pid: str, masked_email: str) -> bool:
        if masked_email == "***":
            return False
        hints: dict[str, str] = state["member_display_hints"]
        if hints.get(pid) == masked_email:
            return False
        if pid not in hints and len(hints) >= MAX_DISPLAY_HINTS:
            oldest_key = next(iter(hints))
            hints.pop(oldest_key, None)
        hints[pid] = masked_email
        return True

    # ------------------------------------------------------------------
    # Dynamic Administrators (Root-Admin Exclusive Mutations)
    # ------------------------------------------------------------------

    def list_dynamic_admins(self) -> list[dict[str, str]]:
        """Return copies of all UI-managed dynamic administrator entries."""
        with self._lock:
            state = self._read_state_unlocked()
            return [dict(item) for item in state["dynamic_admins"]]

    def list_admin_ids(self) -> frozenset[str]:
        """Return immutable set of hashed principal_ids granted dynamic admin access."""
        with self._lock:
            state = self._read_state_unlocked()
            return frozenset(item["principal_id"] for item in state["dynamic_admins"])

    def add_dynamic_admin(
        self,
        principal_id: str,
        *,
        masked_email: str,
        actor_id: str,
        actor_is_root: bool,
    ) -> dict[str, str]:
        """Grant dynamic admin role; strictly requires actor_is_root=True."""
        if not actor_is_root:
            raise PermissionError("Only root administrators can add administrators.")
        safe_pid = _validate_principal_id(principal_id, "principal_id")
        safe_actor_id = _validate_principal_id(actor_id, "actor_id")
        safe_masked = sanitize_masked_email(masked_email)

        with self._lock:
            state = self._read_state_unlocked()
            admins: list[dict[str, str]] = state["dynamic_admins"]
            if any(item["principal_id"] == safe_pid for item in admins):
                raise ValueError("This account is already registered as a dynamic administrator.")
            if len(admins) >= MAX_DYNAMIC_ADMINS:
                raise ValueError(
                    f"Dynamic administrator limit ({MAX_DYNAMIC_ADMINS}) has been reached."
                )
            entry = {
                "principal_id": safe_pid,
                "masked_email": safe_masked,
                "added_by": safe_actor_id,
                "added_at_jst": self._now_jst_iso(),
            }
            admins.append(entry)
            self._record_hint_in_state(state, safe_pid, safe_masked)
            self._write_state_unlocked(state)
            return dict(entry)

    def remove_dynamic_admin(
        self,
        principal_id: str,
        *,
        actor_id: str,
        actor_is_root: bool,
        protected_root_ids: AbstractSet[str] = frozenset(),
    ) -> bool:
        """Revoke dynamic admin role; forbids removing env-protected root administrators."""
        if not actor_is_root:
            raise PermissionError("Only root administrators can remove administrators.")
        safe_pid = _validate_principal_id(principal_id, "principal_id")
        _validate_principal_id(actor_id, "actor_id")
        if safe_pid in protected_root_ids:
            raise PermissionError("Environment root administrators cannot be removed.")

        with self._lock:
            state = self._read_state_unlocked()
            admins: list[dict[str, str]] = state["dynamic_admins"]
            remaining = [item for item in admins if item["principal_id"] != safe_pid]
            if len(remaining) == len(admins):
                return False
            state["dynamic_admins"] = remaining
            self._write_state_unlocked(state)
            return True

    # ------------------------------------------------------------------
    # Static Built-In Tenant Read-Only Members (Admin Mutations)
    # ------------------------------------------------------------------

    def get_static_member_map(self) -> dict[str, tuple[str, ...]]:
        """Return mapping of static game_id -> immutable tuple of allowed member principal_ids."""
        with self._lock:
            state = self._read_state_unlocked()
            return {
                gid: tuple(item["principal_id"] for item in members)
                for gid, members in state["static_tenant_members"].items()
                if members
            }

    def list_static_tenant_members(self, game_id: str) -> list[dict[str, str]]:
        """Return copies of read-only member entries for one built-in static tenant."""
        safe_gid = _validate_game_id(game_id)
        with self._lock:
            state = self._read_state_unlocked()
            return [dict(item) for item in state["static_tenant_members"].get(safe_gid, [])]

    def add_static_tenant_member(
        self,
        game_id: str,
        principal_id: str,
        *,
        masked_email: str,
        actor_id: str,
        actor_is_admin: bool,
    ) -> dict[str, str]:
        """Grant read-only access on a built-in static tenant; requires actor_is_admin=True."""
        if not actor_is_admin:
            raise PermissionError("Only administrators can add built-in tenant members.")
        safe_gid = _validate_game_id(game_id)
        safe_pid = _validate_principal_id(principal_id, "principal_id")
        safe_actor_id = _validate_principal_id(actor_id, "actor_id")
        safe_masked = sanitize_masked_email(masked_email)

        with self._lock:
            state = self._read_state_unlocked()
            members = list(state["static_tenant_members"].get(safe_gid, []))
            if any(item["principal_id"] == safe_pid for item in members):
                raise ValueError(
                    f"This account is already a member of built-in tenant {safe_gid!r}."
                )
            if len(members) >= MAX_STATIC_MEMBERS_PER_TENANT:
                raise ValueError(
                    f"Member limit ({MAX_STATIC_MEMBERS_PER_TENANT}) reached for {safe_gid!r}."
                )
            entry = {
                "principal_id": safe_pid,
                "masked_email": safe_masked,
                "added_by": safe_actor_id,
                "added_at_jst": self._now_jst_iso(),
            }
            members.append(entry)
            state["static_tenant_members"][safe_gid] = members
            self._record_hint_in_state(state, safe_pid, safe_masked)
            self._write_state_unlocked(state)
            return dict(entry)

    def remove_static_tenant_member(
        self,
        game_id: str,
        principal_id: str,
        *,
        actor_id: str,
        actor_is_admin: bool,
    ) -> bool:
        """Revoke read-only access on a built-in static tenant; requires actor_is_admin=True."""
        if not actor_is_admin:
            raise PermissionError("Only administrators can remove built-in tenant members.")
        safe_gid = _validate_game_id(game_id)
        safe_pid = _validate_principal_id(principal_id, "principal_id")
        _validate_principal_id(actor_id, "actor_id")

        with self._lock:
            state = self._read_state_unlocked()
            members = list(state["static_tenant_members"].get(safe_gid, []))
            remaining = [item for item in members if item["principal_id"] != safe_pid]
            if len(remaining) == len(members):
                return False
            if remaining:
                state["static_tenant_members"][safe_gid] = remaining
            else:
                state["static_tenant_members"].pop(safe_gid, None)
            self._write_state_unlocked(state)
            return True

    # ------------------------------------------------------------------
    # Masked Display Hints (Zero Plaintext PII)
    # ------------------------------------------------------------------

    def record_display_hint(self, principal_id: str, masked_email: str) -> None:
        """Persist a masked email hint (never plaintext) for display alongside uid_..."""
        safe_pid = _validate_principal_id(principal_id, "principal_id")
        safe_masked = sanitize_masked_email(masked_email)
        if safe_masked == "***":
            return
        with self._lock:
            state = self._read_state_unlocked()
            if self._record_hint_in_state(state, safe_pid, safe_masked):
                self._write_state_unlocked(state)

    def get_display_hints(self) -> dict[str, str]:
        """Return copy of masked email display hints indexed by principal_id."""
        with self._lock:
            state = self._read_state_unlocked()
            return dict(state["member_display_hints"])


__all__ = [
    "GAME_ID_RE",
    "MAX_DISPLAY_HINTS",
    "MAX_DYNAMIC_ADMINS",
    "MAX_STATIC_MEMBERS_PER_TENANT",
    "PRINCIPAL_ID_RE",
    "RBAC_RELPATH",
    "RBAC_SCHEMA_VERSION",
    "AccessControlStore",
    "sanitize_masked_email",
]
