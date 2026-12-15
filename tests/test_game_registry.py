"""Offline pytest unit tests for the non-sensitive multi-game registry."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = PROJECT_ROOT / "games" / "registry.yaml"

SNAKE_CASE_PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
REQUIRED_ENTRY_FIELDS = (
    "game_id",
    "display_name",
    "region",
    "enabled",
    "github_environment",
)
FORBIDDEN_KEY_SUBSTRINGS = (
    "project_id",
    "gcp_project",
    "api_key",
    "secret",
    "credentials",
    "service_account",
    "wif_provider",
    "private_key",
    "password",
    "access_token",
)
FORBIDDEN_RAW_SUBSTRINGS_CASE_INSENSITIVE = (
    "project_id",
    "gcp_project",
    "api_key",
    "credentials",
    "service_account",
    "wif_provider",
)
CREDENTIAL_SIGNATURES = (
    "AIza",
    "sk-",
    "-----BEGIN",
    "ghp_",
    "github_pat_",
    ".iam.gserviceaccount.com",
)
NON_SERVICE_NAME_SECRET_PATTERN = re.compile(r"secret(?!\s+manager\b)", re.IGNORECASE)


def _load_registry() -> tuple[Any, str]:
    """Read raw YAML text and parse it safely from games/registry.yaml."""
    raw_text = REGISTRY_PATH.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw_text)
    return parsed, raw_text


def _iter_yaml_keys_and_strings(node: Any) -> tuple[list[str], list[str]]:
    """Recursively collect all dictionary keys and scalar string values."""
    keys: list[str] = []
    strings: list[str] = []

    def _walk(item: Any) -> None:
        if isinstance(item, dict):
            for key, value in item.items():
                keys.append(str(key))
                _walk(value)
        elif isinstance(item, list):
            for element in item:
                _walk(element)
        elif isinstance(item, str):
            strings.append(item)

    _walk(node)
    return keys, strings


def _strip_yaml_comments(raw_text: str) -> str:
    """Remove YAML comments so non-comment content can be scanned strictly."""
    cleaned_lines: list[str] = []
    for line in raw_text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        cleaned_lines.append(line.split("#", 1)[0])
    return "\n".join(cleaned_lines)


def _assert_no_sensitive_content(parsed: Any, raw_text: str) -> None:
    """Enforce security redlines against parsed keys/values and raw YAML text."""
    keys, string_values = _iter_yaml_keys_and_strings(parsed)

    for key in keys:
        lowered_key = key.lower()
        for forbidden in FORBIDDEN_KEY_SUBSTRINGS:
            assert forbidden not in lowered_key, (
                f"Forbidden sensitive key pattern {forbidden!r} found in YAML key {key!r}"
            )

    for value in string_values:
        lowered_val = value.lower()
        for forbidden in FORBIDDEN_KEY_SUBSTRINGS:
            assert forbidden not in lowered_val, (
                f"Forbidden sensitive token {forbidden!r} found in YAML value {value!r}"
            )
        for signature in CREDENTIAL_SIGNATURES:
            assert signature not in value, f"Credential signature {signature!r} found in YAML value"

    for signature in CREDENTIAL_SIGNATURES:
        assert signature not in raw_text, (
            f"Credential signature {signature!r} found in raw registry text"
        )

    lowered_raw = raw_text.lower()
    for token in FORBIDDEN_RAW_SUBSTRINGS_CASE_INSENSITIVE:
        assert token not in lowered_raw, (
            f"Forbidden sensitive pattern {token!r} found in raw registry text"
        )

    assert not NON_SERVICE_NAME_SECRET_PATTERN.search(raw_text), (
        "Forbidden 'secret' pattern found in raw registry text"
    )

    non_comment_lower = _strip_yaml_comments(raw_text).lower()
    for forbidden in FORBIDDEN_KEY_SUBSTRINGS:
        assert forbidden not in non_comment_lower, (
            f"Forbidden sensitive field {forbidden!r} found in YAML body"
        )


def test_registry_file_exists_and_parses() -> None:
    """Ensure games/registry.yaml exists, parses with yaml.safe_load, and defines games."""
    assert REGISTRY_PATH.is_file(), f"Missing registry file: {REGISTRY_PATH}"
    parsed, _ = _load_registry()

    assert isinstance(parsed, dict)
    games = parsed.get("games")
    assert isinstance(games, list)
    assert len(games) > 0


def test_registry_contains_chrono_quest() -> None:
    """Verify the first onboarded tenant chrono_quest has the expected settings."""
    parsed, _ = _load_registry()
    games = parsed["games"]

    chrono_entries = [
        g for g in games if isinstance(g, dict) and g.get("game_id") == "chrono_quest"
    ]
    assert len(chrono_entries) == 1

    entry = chrono_entries[0]
    assert entry["display_name"] == "Chrono Quest"
    assert entry["region"] == "asia-northeast1"
    assert entry["enabled"] is True
    assert entry["github_environment"] == "chrono_quest"


def test_registry_contains_aether_chronicle() -> None:
    """Verify the second onboarded tenant aether_chronicle is enabled with expected settings."""
    parsed, _ = _load_registry()
    games = parsed["games"]

    aether_entries = [
        g for g in games if isinstance(g, dict) and g.get("game_id") == "aether_chronicle"
    ]
    assert len(aether_entries) == 1

    entry = aether_entries[0]
    assert entry["display_name"] == "Aether Chronicle"
    assert entry["region"] == "asia-northeast1"
    assert entry["enabled"] is True
    assert entry["github_environment"] == "aether_chronicle"


def test_all_game_entries_have_valid_schema_and_unique_ids() -> None:
    """Validate snake_case game_id, non-empty strings, boolean enabled, and uniqueness."""
    parsed, _ = _load_registry()
    games = parsed["games"]

    seen_ids: set[str] = set()
    for entry in games:
        assert isinstance(entry, dict)
        for field in REQUIRED_ENTRY_FIELDS:
            assert field in entry, f"Missing required field {field!r} in {entry!r}"

        game_id = entry["game_id"]
        assert isinstance(game_id, str) and SNAKE_CASE_PATTERN.fullmatch(game_id), (
            f"game_id must be lowercase snake_case, got {game_id!r}"
        )
        assert game_id not in seen_ids, f"Duplicate game_id detected: {game_id!r}"
        seen_ids.add(game_id)

        for str_field in ("display_name", "region", "github_environment"):
            val = entry[str_field]
            assert isinstance(val, str) and val.strip() != "", (
                f"{str_field} must be a non-empty string, got {val!r}"
            )

        assert isinstance(entry["enabled"], bool), (
            f"enabled must be a boolean, got {type(entry['enabled']).__name__}"
        )


def test_registry_security_redlines() -> None:
    """Recursively verify games/registry.yaml contains no secrets, IDs, or credentials."""
    parsed, raw_text = _load_registry()
    _assert_no_sensitive_content(parsed, raw_text)


@pytest.mark.parametrize(
    "malicious_yaml",
    [
        "games:\n  - game_id: g1\n    project_id: my-gcp-proj\n",
        "games:\n  - game_id: g1\n    gcp_project: my-gcp-proj\n",
        "games:\n  - game_id: g1\n    nested:\n      api_key: dummy\n",
        "games:\n  - game_id: g1\n    secret_name: my-secret\n",
        "games:\n  - game_id: g1\n    credentials: {}\n",
        "games:\n  - game_id: g1\n    service_account: sa@test.iam.gserviceaccount.com\n",
        "games:\n  - game_id: g1\n    wif_provider: projects/123/locations/global\n",
        "games:\n  - game_id: g1\n    note: AIzaSyDummyCredentialString123\n",
        "games:\n  - game_id: g1\n    note: sk-dummy-token-value\n",
    ],
)
def test_security_guard_rejects_sensitive_fields_and_tokens(malicious_yaml: str) -> None:
    """Ensure the security redline validator catches forbidden keys and credentials."""
    parsed = yaml.safe_load(malicious_yaml)
    with pytest.raises(AssertionError):
        _assert_no_sensitive_content(parsed, malicious_yaml)
