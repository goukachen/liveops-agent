"""Google OIDC authentication helpers and principal derivation (zero plaintext PII storage)."""

from __future__ import annotations

import hashlib
import os
import re
import sys
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import streamlit as st

try:
    from streamlit.errors import StreamlitAuthError, StreamlitMissingAuthlibError
except ImportError:  # pragma: no cover - defensive fallback for older Streamlit
    StreamlitAuthError = RuntimeError  # type: ignore[misc,assignment]
    StreamlitMissingAuthlibError = RuntimeError  # type: ignore[misc,assignment]

PRINCIPAL_ID_RE = re.compile(r"^uid_[0-9a-f]{16}$")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

StaticTenantAccessMode = Literal["admin_only", "all_readonly"]
AuthSource = Literal["oidc", "iap", "local"]
AppEditionSetting = Literal["auto", "user", "developer"]
AppEdition = Literal["user", "developer"]

SUPPORTED_STATIC_TENANT_ACCESS_MODES: tuple[StaticTenantAccessMode, ...] = (
    "admin_only",
    "all_readonly",
)
SUPPORTED_APP_EDITIONS: tuple[AppEditionSetting, ...] = (
    "auto",
    "user",
    "developer",
)


@dataclass(frozen=True)
class Principal:
    """Resolved non-sensitive identity derived from verified OIDC/IAP/local auth."""

    principal_id: str
    masked_email: str
    display_name: str
    is_admin: bool
    auth_source: AuthSource
    is_root: bool = False


def is_oidc_login_enabled() -> bool:
    """Return True when ENABLE_OIDC_LOGIN enables mandatory Google OIDC login."""
    raw = os.environ.get("ENABLE_OIDC_LOGIN", "").strip().lower()
    if raw in {"true", "1", "yes"}:
        return True
    if raw in {"", "false", "0", "no"}:
        return False
    print(
        f"[Auth Warning] Invalid ENABLE_OIDC_LOGIN={raw!r}; defaulting to false.",
        file=sys.stderr,
    )
    return False


def get_static_tenant_access_mode() -> StaticTenantAccessMode:
    """Return access mode for built-in static tenants ('admin_only' or 'all_readonly')."""
    raw = os.environ.get("STATIC_TENANT_ACCESS_MODE", "").strip().lower()
    if not raw or raw == "admin_only":
        return "admin_only"
    if raw == "all_readonly":
        return "all_readonly"
    print(
        f"[Auth Warning] Invalid STATIC_TENANT_ACCESS_MODE={raw!r}; defaulting to 'admin_only'.",
        file=sys.stderr,
    )
    return "admin_only"


def get_app_edition_setting() -> AppEditionSetting:
    """Return configured APP_EDITION setting ('auto', 'user', or 'developer')."""
    raw = os.environ.get("APP_EDITION", "").strip().lower()
    if not raw or raw == "auto":
        return "auto"
    if raw == "user":
        return "user"
    if raw == "developer":
        return "developer"
    print(
        f"[Auth Warning] Invalid APP_EDITION={raw!r}; defaulting to 'auto'.",
        file=sys.stderr,
    )
    return "auto"


def can_toggle_user_edition_preview(
    principal: Principal | None,
    *,
    oidc_enabled: bool | None = None,
) -> bool:
    """Return True when an authenticated admin can toggle user-edition preview."""
    edition_setting = get_app_edition_setting()
    if edition_setting == "user":
        return False
    effective_oidc = is_oidc_login_enabled() if oidc_enabled is None else bool(oidc_enabled)
    return effective_oidc and principal is not None and bool(principal.is_admin)


def resolve_app_edition(
    principal: Principal | None,
    *,
    oidc_enabled: bool | None = None,
    preview_user_edition: bool = False,
) -> AppEdition:
    """Resolve effective UI edition ('user' or 'developer') from env, OIDC, and role."""
    edition_setting = get_app_edition_setting()
    if edition_setting == "user":
        return "user"
    effective_oidc = is_oidc_login_enabled() if oidc_enabled is None else bool(oidc_enabled)
    if edition_setting == "developer":
        if preview_user_edition and effective_oidc and principal is not None and principal.is_admin:
            return "user"
        return "developer"
    if not effective_oidc:
        return "developer"
    if principal is not None and principal.is_admin:
        return "user" if preview_user_edition else "developer"
    return "user"


def normalize_email(email: Any) -> str:
    """Validate and normalize an email address to lowercase trimmed form."""
    if not isinstance(email, str):
        raise ValueError(f"Invalid email type: expected str, got {type(email).__name__}.")
    cleaned = email.strip().lower()
    if not cleaned or ".." in cleaned or not _EMAIL_RE.fullmatch(cleaned):
        raise ValueError("Invalid email address format.")
    local_part, domain_part = cleaned.split("@", maxsplit=1)
    if (
        local_part.startswith(".")
        or local_part.endswith(".")
        or domain_part.startswith(".")
        or domain_part.endswith(".")
    ):
        raise ValueError("Invalid email address format.")
    return cleaned


def derive_principal_id(email: str) -> str:
    """Derive deterministic hashed principal_id ('uid_<sha256[:16]>') from an email."""
    normalized = normalize_email(email)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"uid_{digest}"


def mask_email_for_display(email: str) -> str:
    """Mask an email address for UI display (e.g., 'user@example.com' -> 'u***@example.com')."""
    cleaned = str(email or "").strip().lower()
    if "@" not in cleaned:
        return "***"
    local, domain = cleaned.split("@", maxsplit=1)
    if not domain:
        return "***"
    if not local:
        return f"***@{domain}"
    return f"{local[0]}***@{domain}"


def _parse_email_allowlist(env_name: str) -> frozenset[str]:
    """Parse a comma-separated email allowlist env var in memory (never persisted to disk)."""
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return frozenset()
    emails: set[str] = set()
    for token in raw.split(","):
        candidate = token.strip()
        if not candidate:
            continue
        try:
            emails.add(normalize_email(candidate))
        except ValueError:
            print(
                f"[Auth Warning] Ignoring malformed entry in {env_name}.",
                file=sys.stderr,
            )
    return frozenset(emails)


def get_admin_emails() -> frozenset[str]:
    """Parse comma-separated ADMIN_EMAILS allowlist in memory (never persisted to disk)."""
    return _parse_email_allowlist("ADMIN_EMAILS")


def get_root_admin_emails() -> frozenset[str]:
    """Parse ROOT_ADMIN_EMAILS allowlist; fall back to ADMIN_EMAILS when unset or blank."""
    if not os.environ.get("ROOT_ADMIN_EMAILS", "").strip():
        return get_admin_emails()
    return _parse_email_allowlist("ROOT_ADMIN_EMAILS")


def is_admin_email(email: str) -> bool:
    """Return True if normalized email is in ROOT_ADMIN_EMAILS or ADMIN_EMAILS."""
    try:
        normalized = normalize_email(email)
    except ValueError:
        return False
    return normalized in (get_root_admin_emails() | get_admin_emails())


def apply_dynamic_admins(
    principal: Principal | None,
    extra_admin_ids: AbstractSet[str] | None,
) -> Principal | None:
    """Promote principal to is_admin=True if in dynamic admin IDs (never modifies is_root)."""
    if principal is None or principal.is_admin or not extra_admin_ids:
        return principal
    if principal.principal_id in extra_admin_ids:
        return replace(principal, is_admin=True)
    return principal


def _read_user_claim(user_obj: Any, key: str) -> Any:
    """Safely read a claim from st.user (Mapping, UserInfoProxy, or mock object)."""
    if user_obj is None:
        return None
    try:
        if isinstance(user_obj, Mapping):
            return user_obj.get(key)
        return getattr(user_obj, key, None)
    except (AttributeError, KeyError, TypeError):
        return None


def _mask_display_name(raw_name: str) -> str:
    """Lazily import mask_pii_data to avoid circular imports with security_guardrails."""
    if __package__:
        from .security_guardrails import mask_pii_data
    else:
        module_dir = Path(__file__).resolve().parent
        if str(module_dir) not in sys.path:
            sys.path.insert(0, str(module_dir))
        from security_guardrails import mask_pii_data

    masked_name, _ = mask_pii_data(raw_name)
    return masked_name


def resolve_oidc_principal(
    extra_admin_ids: AbstractSet[str] | None = None,
) -> Principal | None:
    """Resolve authenticated Principal from st.user claims; return None when unauthenticated."""
    user_obj = getattr(st, "user", None)
    is_logged_in = _read_user_claim(user_obj, "is_logged_in")
    if is_logged_in is not True:
        return None

    raw_email = _read_user_claim(user_obj, "email")
    if not isinstance(raw_email, str) or not raw_email.strip():
        return None

    try:
        normalized_email = normalize_email(raw_email)
        principal_id = derive_principal_id(normalized_email)
    except ValueError:
        return None

    masked_email = mask_email_for_display(normalized_email)
    raw_name = _read_user_claim(user_obj, "name")
    if isinstance(raw_name, str) and raw_name.strip():
        candidate_name = raw_name.strip()
        if candidate_name.lower() == normalized_email:
            display_name = masked_email
        else:
            masked_name = _mask_display_name(candidate_name)
            display_name = masked_name.strip() or masked_email
    else:
        display_name = masked_email

    is_root = normalized_email in get_root_admin_emails()
    env_is_admin = is_root or (normalized_email in get_admin_emails())
    dynamic_is_admin = bool(extra_admin_ids and principal_id in extra_admin_ids)

    return Principal(
        principal_id=principal_id,
        masked_email=masked_email,
        display_name=display_name,
        is_admin=(env_is_admin or dynamic_is_admin),
        auth_source="oidc",
        is_root=is_root,
    )


def render_login_gate() -> Principal | None:
    """Enforce OIDC login when ENABLE_OIDC_LOGIN=true, blocking app execution until signed in."""
    if not is_oidc_login_enabled():
        return None

    principal = resolve_oidc_principal()
    if principal is not None:
        return principal

    with st.container(horizontal_alignment="center"):
        st.space("large")
        with st.container(border=True, width=520):
            st.badge("Google OIDC 認証", icon=":material/verified_user:", color="blue")
            st.title("LiveOps Agent プラットフォーム", anchor=False)
            st.markdown(
                "マルチゲーム運営 AI コパイロットおよび BigQuery データ分析"
                "ワークスペースへようこそ。"
            )
            st.info(
                "セキュリティとテナント分離保護のため、Google アカウントでのログインが必要です。"
                "メールアドレスは権限判定にのみメモリ上で使用され、保存領域にはハッシュ化 ID"
                "（`uid_...`）のみを記録します。",
                icon=":material/lock:",
            )
            if st.button(
                "Google アカウントでログイン",
                key="oidc_login_btn",
                type="primary",
                icon=":material/login:",
                width="stretch",
            ):
                try:
                    st.login()
                except (
                    StreamlitAuthError,
                    StreamlitMissingAuthlibError,
                    OSError,
                    RuntimeError,
                ) as exc:
                    print(f"[OIDC Error] Failed to initiate st.login(): {exc}", file=sys.stderr)
                    st.error(
                        "Google OIDC ログインを開始できませんでした。"
                        "`.streamlit/secrets.toml` の `[auth]` 設定および Authlib パッケージを"
                        "確認してください。",
                        title="OIDC 設定エラー",
                        icon=":material/error:",
                    )

    st.stop()
    return None


__all__ = [
    "PRINCIPAL_ID_RE",
    "SUPPORTED_APP_EDITIONS",
    "SUPPORTED_STATIC_TENANT_ACCESS_MODES",
    "AppEdition",
    "AppEditionSetting",
    "AuthSource",
    "Principal",
    "StaticTenantAccessMode",
    "apply_dynamic_admins",
    "can_toggle_user_edition_preview",
    "derive_principal_id",
    "get_admin_emails",
    "get_app_edition_setting",
    "get_root_admin_emails",
    "get_static_tenant_access_mode",
    "is_admin_email",
    "is_oidc_login_enabled",
    "mask_email_for_display",
    "normalize_email",
    "render_login_gate",
    "resolve_app_edition",
    "resolve_oidc_principal",
]
