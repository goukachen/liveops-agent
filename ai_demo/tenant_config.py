"""Multi-tenant game configuration and knowledge base path resolver."""

from __future__ import annotations

import inspect
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

DEFAULT_GAME_ID = "chrono_quest"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SNAKE_CASE_GAME_ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
_DYNAMIC_GAME_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
_GCP_PROJECT_ID_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
_PRINCIPAL_ID_RE = re.compile(r"^uid_[0-9a-f]{16}$")

StaticTenantAccessMode = Literal["admin_only", "all_readonly"]
SUPPORTED_STATIC_TENANT_ACCESS_MODES: tuple[StaticTenantAccessMode, ...] = (
    "admin_only",
    "all_readonly",
)


@dataclass(frozen=True)
class TenantConfig:
    """Resolved non-sensitive configuration and knowledge base paths for one game tenant."""

    game_id: str
    display_name: str
    region: str
    enabled: bool
    github_environment: str
    base_currency: str
    timezone: str
    focus_stages: tuple[str, ...]
    alert_thresholds: dict[str, int | float]
    appstore_watchlist_keywords: tuple[str, ...]
    tenant_dir: Path
    config_path: Path
    knowledge_base_dir: Path
    game_ops_benchmarks_path: Path
    internal_docs_dir: Path
    auto_insights_log_path: Path
    auto_insights_log_relpath: str
    allow_external_llm_fallback: bool = True
    raw_config: dict[str, Any] = field(default_factory=dict, repr=False)
    gcp_project_id: str = ""
    bq_location: str = "asia-northeast1"
    is_dynamic: bool = False
    kb_docs_override: tuple[tuple[str, str], ...] | None = None
    owner_id: str = ""
    member_ids: tuple[str, ...] = ()
    enable_bqml: bool = True


def resolve_game_id(game_id: str | None = None) -> str:
    """Resolve and validate game_id from arg -> GAME_ID env var -> DEFAULT_GAME_ID."""
    if game_id is not None and not isinstance(game_id, str):
        raise ValueError(
            f"Invalid game_id type: expected str or None, got {type(game_id).__name__}."
        )
    raw_arg = (game_id or "").strip()
    raw_env = os.environ.get("GAME_ID", "").strip()
    candidate = (raw_arg or raw_env or DEFAULT_GAME_ID).lower()
    if not _SNAKE_CASE_GAME_ID_RE.fullmatch(candidate):
        raise ValueError(
            f"Invalid game_id {candidate!r}: must be a lowercase snake_case identifier."
        )
    return candidate


def load_registry(registry_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Parse games/registry.yaml and return tenant metadata indexed by game_id."""
    target_path = (registry_path or (PROJECT_ROOT / "games" / "registry.yaml")).resolve()
    if not target_path.is_file():
        raise FileNotFoundError(f"Game registry file not found: {target_path}")

    raw_data = yaml.safe_load(target_path.read_text(encoding="utf-8"))
    if not isinstance(raw_data, dict) or not isinstance(raw_data.get("games"), list):
        raise ValueError(
            f"Invalid game registry format in {target_path}: expected top-level 'games' list."
        )

    indexed: dict[str, dict[str, Any]] = {}
    for entry in raw_data["games"]:
        if not isinstance(entry, dict):
            raise ValueError(f"Invalid game registry entry in {target_path}: expected mapping.")
        raw_id = entry.get("game_id")
        if not isinstance(raw_id, str):
            raise ValueError(f"Invalid game_id {raw_id!r} in registry {target_path}.")
        norm_id = raw_id.strip().lower()
        if not _SNAKE_CASE_GAME_ID_RE.fullmatch(norm_id):
            raise ValueError(f"Invalid game_id {raw_id!r} in registry {target_path}.")
        if norm_id in indexed:
            raise ValueError(f"Duplicate game_id {norm_id!r} in registry {target_path}.")
        indexed[norm_id] = dict(entry)
    return indexed


def _parse_str_tuple(raw_value: Any, field_name: str, config_path: Path) -> tuple[str, ...]:
    """Validate and normalize an optional YAML list of non-empty strings."""
    if raw_value is None:
        return ()
    if not isinstance(raw_value, list):
        raise ValueError(f"Invalid '{field_name}' in {config_path}: expected list of strings.")
    items: list[str] = []
    for element in raw_value:
        if not isinstance(element, str) or not element.strip():
            raise ValueError(
                f"Invalid item in '{field_name}' in {config_path}: expected non-empty string."
            )
        items.append(element.strip())
    return tuple(items)


def _parse_thresholds(raw_value: Any, config_path: Path) -> dict[str, int | float]:
    """Validate and normalize numeric alert thresholds from tenant config."""
    if raw_value is None:
        return {}
    if not isinstance(raw_value, dict):
        raise ValueError(f"Invalid 'alert_thresholds' in {config_path}: expected mapping.")
    parsed: dict[str, int | float] = {}
    for key, value in raw_value.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"Invalid threshold key {key!r} in {config_path}.")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(
                f"Invalid threshold value for {key!r} in {config_path}: expected numeric."
            )
        parsed[key.strip()] = value
    return parsed


def load_tenant_config(
    game_id: str | None = None,
    *,
    project_root: Path | None = None,
) -> TenantConfig:
    """Resolve, validate, and load non-sensitive config and KB paths for a registered game."""
    resolved_game_id = resolve_game_id(game_id)
    resolved_root = (project_root or PROJECT_ROOT).resolve()
    registry_path = resolved_root / "games" / "registry.yaml"
    registry = load_registry(registry_path)

    if resolved_game_id not in registry:
        raise ValueError(
            f"Unregistered game_id {resolved_game_id!r}: not found in {registry_path}."
        )
    reg_entry = registry[resolved_game_id]

    games_root = (resolved_root / "games").resolve()
    tenant_dir = (games_root / resolved_game_id).resolve()
    if tenant_dir == games_root or not tenant_dir.is_relative_to(games_root):
        raise ValueError(f"Tenant directory {tenant_dir} escapes games root {games_root}.")

    config_path = tenant_dir / "config.yaml"
    if not config_path.is_file():
        raise FileNotFoundError(f"Tenant config file not found: {config_path}")

    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise ValueError(f"Invalid tenant config in {config_path}: expected YAML mapping.")

    cfg_game_id = cfg.get("game_id")
    if not isinstance(cfg_game_id, str) or cfg_game_id.strip().lower() != resolved_game_id:
        raise ValueError(
            f"Tenant config game_id mismatch in {config_path}: "
            f"expected {resolved_game_id!r}, got {cfg_game_id!r}."
        )

    kb_dir_raw = cfg.get("knowledge_base_dir", "knowledge_base")
    if not isinstance(kb_dir_raw, str) or not kb_dir_raw.strip():
        raise ValueError(
            f"Invalid 'knowledge_base_dir' in {config_path}: expected non-empty relative path."
        )
    kb_rel = Path(kb_dir_raw.strip())
    if kb_rel.is_absolute():
        raise ValueError(
            f"Invalid 'knowledge_base_dir' {kb_dir_raw!r} in {config_path}: "
            "absolute paths are not allowed."
        )
    knowledge_base_dir = (tenant_dir / kb_rel).resolve()
    if not knowledge_base_dir.is_relative_to(tenant_dir):
        raise ValueError(
            f"Invalid 'knowledge_base_dir' {kb_dir_raw!r} in {config_path}: "
            f"path escapes tenant directory {tenant_dir}."
        )

    display_name = str(
        cfg.get("display_name") or reg_entry.get("display_name") or resolved_game_id
    ).strip()
    region = str(reg_entry.get("region") or "").strip()
    enabled = bool(reg_entry.get("enabled", False))
    github_environment = str(reg_entry.get("github_environment") or resolved_game_id).strip()
    base_currency = str(cfg.get("base_currency") or "JPY").strip().upper()
    timezone = str(cfg.get("timezone") or "Asia/Tokyo").strip()
    focus_stages = _parse_str_tuple(cfg.get("focus_stages"), "focus_stages", config_path)
    alert_thresholds = _parse_thresholds(cfg.get("alert_thresholds"), config_path)
    appstore_watchlist_keywords = _parse_str_tuple(
        cfg.get("appstore_watchlist_keywords"),
        "appstore_watchlist_keywords",
        config_path,
    )

    if "allow_external_llm_fallback" in cfg:
        raw_fallback = cfg["allow_external_llm_fallback"]
        if not isinstance(raw_fallback, bool):
            raise ValueError(
                f"Invalid 'allow_external_llm_fallback' in {config_path}: "
                f"expected boolean, got {type(raw_fallback).__name__}."
            )
        allow_external_llm_fallback = raw_fallback
    else:
        allow_external_llm_fallback = True

    if "enable_bqml" in cfg:
        raw_bqml = cfg["enable_bqml"]
        if not isinstance(raw_bqml, bool):
            raise ValueError(
                f"Invalid 'enable_bqml' in {config_path}: "
                f"expected boolean, got {type(raw_bqml).__name__}."
            )
        enable_bqml = raw_bqml
    else:
        enable_bqml = True

    game_ops_benchmarks_path = knowledge_base_dir / "game_ops_benchmarks.md"
    internal_docs_dir = knowledge_base_dir / "internal_docs"
    auto_insights_log_path = internal_docs_dir / "auto_insights_log.md"
    auto_insights_log_relpath = auto_insights_log_path.relative_to(resolved_root).as_posix()

    return TenantConfig(
        game_id=resolved_game_id,
        display_name=display_name,
        region=region,
        enabled=enabled,
        github_environment=github_environment,
        base_currency=base_currency,
        timezone=timezone,
        focus_stages=focus_stages,
        alert_thresholds=alert_thresholds,
        appstore_watchlist_keywords=appstore_watchlist_keywords,
        tenant_dir=tenant_dir,
        config_path=config_path,
        knowledge_base_dir=knowledge_base_dir,
        game_ops_benchmarks_path=game_ops_benchmarks_path,
        internal_docs_dir=internal_docs_dir,
        auto_insights_log_path=auto_insights_log_path,
        auto_insights_log_relpath=auto_insights_log_relpath,
        allow_external_llm_fallback=allow_external_llm_fallback,
        raw_config=dict(cfg),
        enable_bqml=enable_bqml,
    )


def resolve_allow_external_llm_fallback(
    tenant_config: TenantConfig | None = None,
    *,
    game_id: str | None = None,
) -> bool:
    """Resolve whether external cross-border LLM fallback is enabled.

    Precedence: ALLOW_EXTERNAL_LLM_FALLBACK env var -> tenant_config -> loaded config -> True.
    """
    raw_env = os.environ.get("ALLOW_EXTERNAL_LLM_FALLBACK")
    if raw_env is not None and raw_env.strip():
        lowered = raw_env.strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True
        if lowered in {"false", "0", "no"}:
            return False
        raise ValueError(
            "Invalid ALLOW_EXTERNAL_LLM_FALLBACK value "
            f"{raw_env!r}: expected one of true/false/1/0/yes/no."
        )

    if tenant_config is not None:
        return bool(tenant_config.allow_external_llm_fallback)

    try:
        return bool(load_tenant_config(game_id=game_id).allow_external_llm_fallback)
    except (FileNotFoundError, ValueError):
        if game_id is not None:
            raise
        return True


def get_tenant_knowledge_base_dir(
    game_id: str | None = None,
    *,
    project_root: Path | None = None,
) -> Path:
    """Return the validated knowledge_base directory path for the resolved game tenant."""
    return load_tenant_config(game_id, project_root=project_root).knowledge_base_dir


def get_tenant_auto_insights_log_path(
    game_id: str | None = None,
    *,
    project_root: Path | None = None,
) -> Path:
    """Return the auto_insights_log.md path for the resolved game tenant."""
    return load_tenant_config(game_id, project_root=project_root).auto_insights_log_path


def get_tenant_auto_insights_log_relpath(
    game_id: str | None = None,
    *,
    project_root: Path | None = None,
) -> str:
    """Return the repo-relative POSIX path to auto_insights_log.md for PR bodies."""
    return load_tenant_config(game_id, project_root=project_root).auto_insights_log_relpath


def _normalize_kb_docs_override(
    kb_docs: Sequence[Mapping[str, str] | tuple[str, str]] | None,
) -> tuple[tuple[str, str], ...]:
    """Normalize dynamic KB docs sequence into an immutable tuple of (filename, content)."""
    if not kb_docs:
        return ()
    normalized: list[tuple[str, str]] = []
    for item in kb_docs:
        if isinstance(item, Mapping):
            fname = str(item.get("filename") or "").strip()
            content = str(item.get("content") or "").strip()
        elif isinstance(item, tuple) and len(item) == 2:
            fname = str(item[0] or "").strip()
            content = str(item[1] or "").strip()
        else:
            continue
        if fname and content:
            normalized.append((fname, content))
    return tuple(normalized)


def build_dynamic_tenant_config(
    record: Any,
    *,
    kb_docs: Sequence[Mapping[str, str] | tuple[str, str]] | None = None,
    project_root: Path | None = None,
) -> TenantConfig:
    """Build an isolated TenantConfig from a DynamicTenantRecord or mapping."""
    if isinstance(record, Mapping):
        raw_dict = dict(record)
    else:
        to_dict_fn = getattr(record, "to_dict", None)
        if callable(to_dict_fn):
            raw_dict = dict(to_dict_fn())
        else:
            raw_dict = {
                "game_id": getattr(record, "game_id", ""),
                "display_name": getattr(record, "display_name", ""),
                "gcp_project_id": getattr(record, "gcp_project_id", ""),
                "bq_location": getattr(record, "bq_location", "asia-northeast1"),
                "base_currency": getattr(record, "base_currency", "JPY"),
                "timezone": getattr(record, "timezone", "Asia/Tokyo"),
                "focus_stages": list(getattr(record, "focus_stages", ()) or ()),
                "alert_thresholds": dict(getattr(record, "alert_thresholds", {}) or {}),
                "appstore_watchlist_keywords": list(
                    getattr(record, "appstore_watchlist_keywords", ()) or ()
                ),
                "allow_external_llm_fallback": getattr(record, "allow_external_llm_fallback", True),
                "enable_bqml": getattr(record, "enable_bqml", True),
                "enabled": getattr(record, "enabled", True),
                "owner_id": getattr(record, "owner_id", ""),
                "member_ids": list(getattr(record, "member_ids", ()) or ()),
            }

    gid = str(raw_dict.get("game_id") or "").strip().lower()
    if not _DYNAMIC_GAME_ID_RE.fullmatch(gid):
        raise ValueError(f"Invalid dynamic game_id {gid!r}.")

    resolved_root = (project_root or PROJECT_ROOT).resolve()
    virtual_tenant_dir = (resolved_root / "local_ai_workspace" / "tenants" / gid).resolve()
    kb_dir = virtual_tenant_dir / "knowledge_base"
    internal_dir = kb_dir / "internal_docs"
    auto_log = internal_dir / "auto_insights_log.md"
    rel_auto_log = (
        f"local_ai_workspace/tenants/{gid}/knowledge_base/internal_docs/auto_insights_log.md"
    )

    bq_location = str(raw_dict.get("bq_location") or "asia-northeast1").strip() or "asia-northeast1"
    focus_stages = tuple(
        str(s).strip() for s in (raw_dict.get("focus_stages") or ()) if str(s).strip()
    )
    watchlist = tuple(
        str(s).strip()
        for s in (raw_dict.get("appstore_watchlist_keywords") or ())
        if str(s).strip()
    )
    thresholds: dict[str, int | float] = {}
    for k, v in (raw_dict.get("alert_thresholds") or {}).items():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            thresholds[str(k).strip()] = v

    owner_id = str(raw_dict.get("owner_id") or "").strip()
    member_ids = tuple(str(m).strip() for m in (raw_dict.get("member_ids") or ()) if str(m).strip())
    raw_enable_bqml = raw_dict.get("enable_bqml", True)
    if raw_enable_bqml is None:
        enable_bqml = True
    elif isinstance(raw_enable_bqml, bool):
        enable_bqml = raw_enable_bqml
    else:
        raise ValueError(
            f"Invalid 'enable_bqml' value: expected boolean, got {type(raw_enable_bqml).__name__}."
        )

    return TenantConfig(
        game_id=gid,
        display_name=str(raw_dict.get("display_name") or gid).strip() or gid,
        region=bq_location,
        enabled=bool(raw_dict.get("enabled", True)),
        github_environment=gid,
        base_currency=str(raw_dict.get("base_currency") or "JPY").strip().upper() or "JPY",
        timezone=str(raw_dict.get("timezone") or "Asia/Tokyo").strip() or "Asia/Tokyo",
        focus_stages=focus_stages,
        alert_thresholds=thresholds,
        appstore_watchlist_keywords=watchlist,
        tenant_dir=virtual_tenant_dir,
        config_path=virtual_tenant_dir / "config.json",
        knowledge_base_dir=kb_dir,
        game_ops_benchmarks_path=kb_dir / "game_ops_benchmarks.md",
        internal_docs_dir=internal_dir,
        auto_insights_log_path=auto_log,
        auto_insights_log_relpath=rel_auto_log,
        allow_external_llm_fallback=bool(raw_dict.get("allow_external_llm_fallback", True)),
        raw_config=raw_dict,
        gcp_project_id=str(raw_dict.get("gcp_project_id") or "").strip(),
        bq_location=bq_location,
        is_dynamic=True,
        kb_docs_override=_normalize_kb_docs_override(kb_docs),
        owner_id=owner_id,
        member_ids=member_ids,
        enable_bqml=enable_bqml,
    )


def resolve_static_tenant_access_mode(
    static_access_mode: str | None = None,
) -> StaticTenantAccessMode:
    """Resolve and validate static tenant access mode ('admin_only' or 'all_readonly')."""
    if static_access_mode is None:
        raw = os.environ.get("STATIC_TENANT_ACCESS_MODE", "").strip().lower()
        if not raw or raw == "admin_only":
            return "admin_only"
        if raw == "all_readonly":
            return "all_readonly"
        print(
            f"[Auth Warning] Invalid STATIC_TENANT_ACCESS_MODE={raw!r}; "
            "defaulting to 'admin_only'.",
            file=sys.stderr,
        )
        return "admin_only"
    cleaned = str(static_access_mode).strip().lower()
    if cleaned == "admin_only":
        return "admin_only"
    if cleaned == "all_readonly":
        return "all_readonly"
    raise ValueError(
        f"Unsupported static_access_mode {static_access_mode!r}: "
        "expected 'admin_only' or 'all_readonly'."
    )


def _can_access_static_tenant(
    principal_id: str | None,
    is_admin: bool,
    static_access_mode: str,
    *,
    game_id: str | None = None,
    static_member_map: Mapping[str, Sequence[str]] | None = None,
) -> bool:
    """Return True if principal/admin may access built-in static tenants under RBAC."""
    if is_admin:
        return True
    pid = str(principal_id or "").strip()
    if not pid or not _PRINCIPAL_ID_RE.fullmatch(pid):
        return False
    if static_access_mode == "all_readonly":
        return True
    if game_id and static_member_map:
        allowed_members = static_member_map.get(game_id.strip().lower(), ())
        return pid in {str(m).strip() for m in allowed_members if str(m).strip()}
    return False


def _can_view_dynamic_obj(
    dyn_obj: Any,
    principal_id: str | None,
    is_admin: bool,
) -> bool:
    """Defense-in-depth RBAC check on dynamic tenant records returned by any store."""
    if is_admin:
        return True
    pid = str(principal_id or "").strip()
    if not pid or not _PRINCIPAL_ID_RE.fullmatch(pid):
        return False
    owner_id = str(getattr(dyn_obj, "owner_id", "") or "").strip()
    if not owner_id:
        return False
    raw_members = getattr(dyn_obj, "member_ids", ()) or ()
    member_ids = {str(m).strip() for m in raw_members if str(m).strip()}
    return pid == owner_id or pid in member_ids


def _call_store_method(method: Any, *args: Any, **optional_kwargs: Any) -> Any:
    """Invoke a store method passing RBAC kwargs only if the implementation accepts them."""
    try:
        params = inspect.signature(method).parameters.values()
    except (TypeError, ValueError):
        return method(*args)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
    accepted = {
        p.name
        for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    filtered = {k: v for k, v in optional_kwargs.items() if has_var_kw or k in accepted}
    return method(*args, **filtered)


def list_available_tenants(
    registry_store: Any | None = None,
    *,
    project_root: Path | None = None,
    include_disabled_static: bool = False,
    ensure_game_id: str | None = None,
    principal_id: str | None = None,
    is_admin: bool = False,
    enforce_ownership: bool = False,
    static_access_mode: str | None = None,
    static_member_map: Mapping[str, Sequence[str]] | None = None,
) -> list[dict[str, Any]]:
    """Merge static games/registry.yaml and dynamic TenantRegistryStore into a unified list."""
    resolved_root = (project_root or PROJECT_ROOT).resolve()
    registry_path = resolved_root / "games" / "registry.yaml"
    static_registry = load_registry(registry_path) if registry_path.is_file() else {}
    normalized_ensure = (ensure_game_id or "").strip().lower()
    resolved_mode = resolve_static_tenant_access_mode(static_access_mode)

    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    project_overrides: dict[str, str] | None = None
    for gid, reg_entry in static_registry.items():
        if enforce_ownership and not _can_access_static_tenant(
            principal_id,
            is_admin,
            resolved_mode,
            game_id=gid,
            static_member_map=static_member_map,
        ):
            continue
        is_enabled = bool(reg_entry.get("enabled", False))
        if (
            not include_disabled_static
            and not is_enabled
            and (enforce_ownership or gid != normalized_ensure)
        ):
            continue
        if project_overrides is None:
            project_overrides = resolve_tenant_project_overrides()
        base_currency = "JPY"
        timezone = "Asia/Tokyo"
        display_name = str(reg_entry.get("display_name") or gid).strip()
        region = str(reg_entry.get("region") or "asia-northeast1").strip()
        enable_bqml = True
        try:
            static_cfg = load_tenant_config(gid, project_root=resolved_root)
            base_currency = static_cfg.base_currency
            timezone = static_cfg.timezone
            display_name = static_cfg.display_name
            enable_bqml = bool(getattr(static_cfg, "enable_bqml", True))
        except (FileNotFoundError, ValueError):
            pass
        raw_static_members = (static_member_map or {}).get(gid, ())
        static_members = tuple(
            dict.fromkeys(
                str(m).strip()
                for m in raw_static_members
                if str(m).strip() and _PRINCIPAL_ID_RE.fullmatch(str(m).strip())
            )
        )
        seen_ids.add(gid)
        entries.append(
            {
                "game_id": gid,
                "display_name": display_name,
                "region": region,
                "bq_location": region or "asia-northeast1",
                "base_currency": base_currency,
                "timezone": timezone,
                "gcp_project_id": project_overrides.get(gid, ""),
                "enabled": is_enabled,
                "enable_bqml": enable_bqml,
                "is_dynamic": False,
                "owner_id": "",
                "member_ids": static_members,
            }
        )

    if registry_store is not None:
        dynamic_list = _call_store_method(
            registry_store.list_tenants,
            principal_id=principal_id,
            is_admin=is_admin,
            enforce_ownership=enforce_ownership,
        )
        for dyn in dynamic_list:
            if enforce_ownership and not _can_view_dynamic_obj(dyn, principal_id, is_admin):
                continue
            gid = str(getattr(dyn, "game_id", "") or "").strip().lower()
            if not gid or gid in static_registry or gid in seen_ids:
                continue
            seen_ids.add(gid)
            dyn_loc = str(getattr(dyn, "bq_location", "asia-northeast1") or "asia-northeast1")
            dyn_members = tuple(
                str(m).strip() for m in (getattr(dyn, "member_ids", ()) or ()) if str(m).strip()
            )
            dyn_raw_bqml = getattr(dyn, "enable_bqml", True)
            entries.append(
                {
                    "game_id": gid,
                    "display_name": str(getattr(dyn, "display_name", gid) or gid).strip(),
                    "region": dyn_loc,
                    "bq_location": dyn_loc,
                    "base_currency": str(getattr(dyn, "base_currency", "JPY") or "JPY").upper(),
                    "timezone": str(getattr(dyn, "timezone", "Asia/Tokyo") or "Asia/Tokyo"),
                    "gcp_project_id": str(getattr(dyn, "gcp_project_id", "") or "").strip(),
                    "enabled": bool(getattr(dyn, "enabled", True)),
                    "enable_bqml": True if dyn_raw_bqml is None else bool(dyn_raw_bqml),
                    "is_dynamic": True,
                    "owner_id": str(getattr(dyn, "owner_id", "") or "").strip(),
                    "member_ids": dyn_members,
                }
            )

    return entries


def load_unified_tenant_config(
    game_id: str | None = None,
    *,
    registry_store: Any | None = None,
    project_root: Path | None = None,
    principal_id: str | None = None,
    is_admin: bool = False,
    enforce_ownership: bool = False,
    static_access_mode: str | None = None,
    static_member_map: Mapping[str, Sequence[str]] | None = None,
) -> TenantConfig:
    """Resolve static or dynamic tenant config while enforcing RBAC & cross-tenant isolation."""
    raw_arg = (game_id or "").strip() if game_id is not None else ""
    raw_env = os.environ.get("GAME_ID", "").strip()
    candidate = (raw_arg or raw_env or DEFAULT_GAME_ID).lower()
    if not (
        _SNAKE_CASE_GAME_ID_RE.fullmatch(candidate) or _DYNAMIC_GAME_ID_RE.fullmatch(candidate)
    ):
        raise ValueError(
            f"Invalid game_id {candidate!r}: must be a lowercase snake_case identifier."
        )

    resolved_root = (project_root or PROJECT_ROOT).resolve()
    registry_path = resolved_root / "games" / "registry.yaml"
    static_registry = load_registry(registry_path) if registry_path.is_file() else {}
    resolved_mode = resolve_static_tenant_access_mode(static_access_mode)

    if candidate in static_registry:
        if enforce_ownership and not _can_access_static_tenant(
            principal_id,
            is_admin,
            resolved_mode,
            game_id=candidate,
            static_member_map=static_member_map,
        ):
            raise PermissionError(
                f"Permission denied to access static built-in tenant {candidate!r}."
            )
        return load_tenant_config(candidate, project_root=resolved_root)

    if registry_store is not None:
        dynamic_record = _call_store_method(
            registry_store.get_tenant,
            candidate,
            principal_id=principal_id,
            is_admin=is_admin,
            enforce_ownership=enforce_ownership,
        )
        if dynamic_record is not None:
            if enforce_ownership and not _can_view_dynamic_obj(
                dynamic_record, principal_id, is_admin
            ):
                raise PermissionError(f"Permission denied to access dynamic tenant {candidate!r}.")
            docs = _call_store_method(
                registry_store.read_all_kb_docs,
                candidate,
                principal_id=principal_id,
                is_admin=is_admin,
                enforce_ownership=enforce_ownership,
            )
            return build_dynamic_tenant_config(
                dynamic_record,
                kb_docs=docs,
                project_root=resolved_root,
            )

    raise ValueError(
        f"Unregistered game_id {candidate!r}: not found in {registry_path} or dynamic store."
    )


def resolve_tenant_project_overrides() -> dict[str, str]:
    """Parse TENANT_PROJECT_OVERRIDES JSON env var into validated game_id -> project_id map."""
    raw = os.environ.get("TENANT_PROJECT_OVERRIDES", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(
            f"[Tenant Config Warning] Invalid TENANT_PROJECT_OVERRIDES JSON: {exc}",
            file=sys.stderr,
        )
        return {}
    if not isinstance(parsed, dict):
        print(
            "[Tenant Config Warning] TENANT_PROJECT_OVERRIDES must be a JSON object.",
            file=sys.stderr,
        )
        return {}

    overrides: dict[str, str] = {}
    for raw_key, raw_val in parsed.items():
        if not isinstance(raw_key, str):
            print(
                "[Tenant Config Warning] Skipping TENANT_PROJECT_OVERRIDES entry with "
                f"non-string game_id {raw_key!r}.",
                file=sys.stderr,
            )
            continue
        game_id = raw_key.strip()
        if not _SNAKE_CASE_GAME_ID_RE.fullmatch(game_id):
            print(
                "[Tenant Config Warning] Skipping invalid game_id "
                f"{raw_key!r} in TENANT_PROJECT_OVERRIDES.",
                file=sys.stderr,
            )
            continue
        if not isinstance(raw_val, str):
            print(
                "[Tenant Config Warning] Skipping TENANT_PROJECT_OVERRIDES entry for "
                f"{game_id!r}: expected string GCP Project ID.",
                file=sys.stderr,
            )
            continue
        project_id = raw_val.strip()
        if not _GCP_PROJECT_ID_RE.fullmatch(project_id):
            print(
                "[Tenant Config Warning] Skipping invalid GCP Project ID "
                f"{raw_val!r} for {game_id!r} in TENANT_PROJECT_OVERRIDES.",
                file=sys.stderr,
            )
            continue
        overrides[game_id] = project_id
    return overrides


def is_host_project_fallback_allowed(
    tenant_config: TenantConfig | None,
    *,
    is_admin: bool = True,
    enforce_ownership: bool = False,
) -> bool:
    """Return False when a non-admin OIDC user's dynamic tenant must not inherit host project."""
    if (
        enforce_ownership
        and not is_admin
        and tenant_config is not None
        and bool(getattr(tenant_config, "is_dynamic", False))
    ):
        return False
    return True


def resolve_effective_project_id(
    tenant_config: TenantConfig | None = None,
    *,
    allow_host_fallback: bool = True,
) -> str:
    """Return tenant BYOC gcp_project_id, TENANT_PROJECT_OVERRIDES, or GCP_PROJECT_ID."""
    if tenant_config is not None:
        custom_proj = str(getattr(tenant_config, "gcp_project_id", "") or "").strip()
        if custom_proj:
            return custom_proj
        game_id = str(getattr(tenant_config, "game_id", "") or "").strip().lower()
        if game_id:
            override_proj = resolve_tenant_project_overrides().get(game_id, "").strip()
            if override_proj:
                return override_proj
    if not allow_host_fallback:
        return ""
    return os.environ.get("GCP_PROJECT_ID", "").strip()


def is_kb_only_tenant(
    tenant_config: TenantConfig | None,
    *,
    is_admin: bool = True,
    enforce_ownership: bool = False,
) -> bool:
    """Return True when a dynamic tenant has no BigQuery project and runs in KB-only mode."""
    if tenant_config is None or not bool(getattr(tenant_config, "is_dynamic", False)):
        return False
    allow_fallback = is_host_project_fallback_allowed(
        tenant_config,
        is_admin=is_admin,
        enforce_ownership=enforce_ownership,
    )
    return resolve_effective_project_id(tenant_config, allow_host_fallback=allow_fallback) == ""


def is_bqml_enabled_tenant(
    tenant_config: TenantConfig | None,
    *,
    dynamic_record: Any = None,
    is_admin: bool = True,
    enforce_ownership: bool = False,
) -> bool:
    """Return False for KB-only tenants or when enable_bqml is explicitly disabled."""
    if tenant_config is None:
        if dynamic_record is None:
            return True
        raw_proj = str(getattr(dynamic_record, "gcp_project_id", "") or "").strip()
        if not raw_proj and not os.environ.get("GCP_PROJECT_ID", "").strip():
            return False
        raw_dyn_flag = getattr(dynamic_record, "enable_bqml", True)
        return True if raw_dyn_flag is None else bool(raw_dyn_flag)

    if is_kb_only_tenant(
        tenant_config,
        is_admin=is_admin,
        enforce_ownership=enforce_ownership,
    ):
        return False

    if dynamic_record is not None:
        raw_dyn_flag = getattr(dynamic_record, "enable_bqml", None)
        if raw_dyn_flag is not None:
            return bool(raw_dyn_flag)

    raw_cfg_flag = getattr(tenant_config, "enable_bqml", True)
    return True if raw_cfg_flag is None else bool(raw_cfg_flag)


def resolve_effective_bq_location(
    tenant_config: TenantConfig | None = None,
    default_location: str = "asia-northeast1",
) -> str:
    """Return tenant bq_location if configured, else BQ_LOCATION env var or default."""
    if tenant_config is not None:
        custom_loc = str(getattr(tenant_config, "bq_location", "") or "").strip()
        if custom_loc:
            return custom_loc
    return os.environ.get("BQ_LOCATION", "").strip() or default_location


__all__ = [
    "DEFAULT_GAME_ID",
    "PROJECT_ROOT",
    "SUPPORTED_STATIC_TENANT_ACCESS_MODES",
    "StaticTenantAccessMode",
    "TenantConfig",
    "build_dynamic_tenant_config",
    "get_tenant_auto_insights_log_path",
    "get_tenant_auto_insights_log_relpath",
    "get_tenant_knowledge_base_dir",
    "is_bqml_enabled_tenant",
    "is_host_project_fallback_allowed",
    "is_kb_only_tenant",
    "list_available_tenants",
    "load_registry",
    "load_tenant_config",
    "load_unified_tenant_config",
    "resolve_allow_external_llm_fallback",
    "resolve_effective_bq_location",
    "resolve_effective_project_id",
    "resolve_game_id",
    "resolve_static_tenant_access_mode",
    "resolve_tenant_project_overrides",
]
