"""Multi-tenant game configuration and knowledge base path resolver."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_GAME_ID = "chrono_quest"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SNAKE_CASE_GAME_ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
_DYNAMIC_GAME_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")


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
                "enabled": getattr(record, "enabled", True),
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
    )


def list_available_tenants(
    registry_store: Any | None = None,
    *,
    project_root: Path | None = None,
    include_disabled_static: bool = False,
    ensure_game_id: str | None = None,
) -> list[dict[str, Any]]:
    """Merge static games/registry.yaml and dynamic TenantRegistryStore into a unified list."""
    resolved_root = (project_root or PROJECT_ROOT).resolve()
    registry_path = resolved_root / "games" / "registry.yaml"
    static_registry = load_registry(registry_path) if registry_path.is_file() else {}
    normalized_ensure = (ensure_game_id or "").strip().lower()

    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for gid, reg_entry in static_registry.items():
        is_enabled = bool(reg_entry.get("enabled", False))
        if not include_disabled_static and not is_enabled and gid != normalized_ensure:
            continue
        base_currency = "JPY"
        timezone = "Asia/Tokyo"
        display_name = str(reg_entry.get("display_name") or gid).strip()
        region = str(reg_entry.get("region") or "asia-northeast1").strip()
        try:
            static_cfg = load_tenant_config(gid, project_root=resolved_root)
            base_currency = static_cfg.base_currency
            timezone = static_cfg.timezone
            display_name = static_cfg.display_name
        except (FileNotFoundError, ValueError):
            pass
        seen_ids.add(gid)
        entries.append(
            {
                "game_id": gid,
                "display_name": display_name,
                "region": region,
                "bq_location": region or "asia-northeast1",
                "base_currency": base_currency,
                "timezone": timezone,
                "gcp_project_id": "",
                "enabled": is_enabled,
                "is_dynamic": False,
            }
        )

    if registry_store is not None:
        for dyn in registry_store.list_tenants():
            gid = str(getattr(dyn, "game_id", "") or "").strip().lower()
            if not gid or gid in static_registry or gid in seen_ids:
                continue
            seen_ids.add(gid)
            dyn_loc = str(getattr(dyn, "bq_location", "asia-northeast1") or "asia-northeast1")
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
                    "is_dynamic": True,
                }
            )

    return entries


def load_unified_tenant_config(
    game_id: str | None = None,
    *,
    registry_store: Any | None = None,
    project_root: Path | None = None,
) -> TenantConfig:
    """Resolve static or dynamic tenant config while preserving strict cross-tenant isolation."""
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

    if candidate in static_registry:
        return load_tenant_config(candidate, project_root=resolved_root)

    if registry_store is not None:
        dynamic_record = registry_store.get_tenant(candidate)
        if dynamic_record is not None:
            docs = registry_store.read_all_kb_docs(candidate)
            return build_dynamic_tenant_config(
                dynamic_record,
                kb_docs=docs,
                project_root=resolved_root,
            )

    raise ValueError(
        f"Unregistered game_id {candidate!r}: not found in {registry_path} or dynamic store."
    )


def resolve_effective_project_id(tenant_config: TenantConfig | None = None) -> str:
    """Return tenant BYOC gcp_project_id if configured, else GCP_PROJECT_ID env var."""
    if tenant_config is not None:
        custom_proj = str(getattr(tenant_config, "gcp_project_id", "") or "").strip()
        if custom_proj:
            return custom_proj
    return os.environ.get("GCP_PROJECT_ID", "").strip()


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
    "TenantConfig",
    "build_dynamic_tenant_config",
    "get_tenant_auto_insights_log_path",
    "get_tenant_auto_insights_log_relpath",
    "get_tenant_knowledge_base_dir",
    "list_available_tenants",
    "load_registry",
    "load_tenant_config",
    "load_unified_tenant_config",
    "resolve_allow_external_llm_fallback",
    "resolve_effective_bq_location",
    "resolve_effective_project_id",
    "resolve_game_id",
]
