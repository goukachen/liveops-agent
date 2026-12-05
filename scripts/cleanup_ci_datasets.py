"""Safely clean up ephemeral dbt Slim CI BigQuery datasets.

Only datasets strictly matching ``^ci_pr_[0-9]+_[a-z0-9_]+$`` are eligible for
deletion. Production and developer datasets (``raw_game_ops``, ``raw_market``,
``staging``, ``analytics_marts``, ``dev_*``) are unconditionally protected.
"""

from __future__ import annotations

import argparse
import datetime
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from google.api_core.exceptions import GoogleAPIError, NotFound
from google.cloud import bigquery

CI_DATASET_PATTERN = re.compile(r"^ci_pr_[0-9]+_[a-z0-9_]+$")
DEFAULT_STALE_HOURS = 72.0


@dataclass(frozen=True)
class CleanupSummary:
    """Execution summary for ephemeral CI dataset cleanup."""

    project_id: str
    mode: str
    targeted: tuple[str, ...]
    deleted: tuple[str, ...]
    failed: tuple[str, ...]
    dry_run: bool


def is_safe_ci_dataset(dataset_id: str) -> bool:
    """Return True only when dataset_id matches the strict CI ephemeral allowlist."""
    return isinstance(dataset_id, str) and bool(CI_DATASET_PATTERN.fullmatch(dataset_id))


def matches_pr_dataset(dataset_id: str, pr_number: int) -> bool:
    """Return True if dataset_id matches the allowlist and belongs to pr_number."""
    if pr_number < 0:
        raise ValueError(f"pr_number must be non-negative, got {pr_number}.")
    return is_safe_ci_dataset(dataset_id) and dataset_id.startswith(f"ci_pr_{pr_number}_")


def resolve_project_id(cli_project_id: str | None) -> str:
    """Resolve GCP project ID from CLI flag or GCP_PROJECT_ID environment variable."""
    raw = cli_project_id if cli_project_id is not None else os.environ.get("GCP_PROJECT_ID", "")
    project_id = raw.strip()
    if not project_id:
        raise ValueError(
            "GCP project ID is required via --project-id or the GCP_PROJECT_ID env var."
        )
    if any(ch.isspace() for ch in project_id):
        raise ValueError(f"Invalid GCP project ID (contains whitespace): {project_id!r}.")
    return project_id


def _ensure_utc(dt: datetime.datetime) -> datetime.datetime:
    """Normalize a naive or timezone-aware datetime to UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.UTC)
    return dt.astimezone(datetime.UTC)


def _extract_timestamp(obj: Any) -> datetime.datetime | None:
    """Extract created (or fallback modified) UTC datetime from a dataset object."""
    for attr in ("created", "modified"):
        val = getattr(obj, attr, None)
        if isinstance(val, datetime.datetime):
            return _ensure_utc(val)
    return None


def _get_dataset_timestamp(
    client: bigquery.Client,
    project_id: str,
    item: Any,
) -> datetime.datetime | None:
    """Resolve dataset creation/modification timestamp, fetching full metadata if needed."""
    direct_ts = _extract_timestamp(item)
    if direct_ts is not None:
        return direct_ts

    dataset_ref = getattr(item, "reference", None) or f"{project_id}.{item.dataset_id}"
    try:
        full_dataset = client.get_dataset(dataset_ref)
    except NotFound:
        print(
            f"[SKIP] Dataset '{project_id}.{item.dataset_id}' was already removed.",
            file=sys.stderr,
        )
        return None
    except (GoogleAPIError, Exception) as exc:
        print(
            f"[WARN] Failed to inspect dataset '{project_id}.{item.dataset_id}': {exc}",
            file=sys.stderr,
        )
        return None

    return _extract_timestamp(full_dataset)


def select_datasets_for_cleanup(
    client: bigquery.Client,
    project_id: str,
    *,
    pr_number: int | None = None,
    stale_hours: float = DEFAULT_STALE_HOURS,
    now_utc: datetime.datetime | None = None,
) -> list[str]:
    """List and filter ephemeral CI datasets eligible for deletion."""
    if pr_number is not None and pr_number < 0:
        raise ValueError(f"pr_number must be non-negative, got {pr_number}.")
    if pr_number is None and stale_hours < 0:
        raise ValueError(f"stale_hours must be non-negative, got {stale_hours}.")

    reference_now = (
        _ensure_utc(now_utc) if now_utc is not None else datetime.datetime.now(datetime.UTC)
    )
    cutoff_utc = reference_now - datetime.timedelta(hours=stale_hours)

    targets: list[str] = []
    for item in client.list_datasets(project=project_id):
        dataset_id = getattr(item, "dataset_id", "")
        if not is_safe_ci_dataset(dataset_id):
            continue

        if pr_number is not None:
            if matches_pr_dataset(dataset_id, pr_number):
                targets.append(dataset_id)
            continue

        dataset_ts = _get_dataset_timestamp(client, project_id, item)
        if dataset_ts is None:
            print(
                f"[SKIP] Dataset '{project_id}.{dataset_id}' has no timestamp; skipping.",
                file=sys.stderr,
            )
            continue
        if dataset_ts < cutoff_utc:
            targets.append(dataset_id)

    return sorted(targets)


def cleanup_ci_datasets(
    client: bigquery.Client,
    project_id: str,
    *,
    pr_number: int | None = None,
    stale_hours: float = DEFAULT_STALE_HOURS,
    dry_run: bool = False,
    now_utc: datetime.datetime | None = None,
) -> CleanupSummary:
    """Delete matched ephemeral CI datasets unless dry_run is enabled."""
    mode = f"pr:{pr_number}" if pr_number is not None else f"stale:{stale_hours}h"
    targets = select_datasets_for_cleanup(
        client,
        project_id,
        pr_number=pr_number,
        stale_hours=stale_hours,
        now_utc=now_utc,
    )

    if not targets:
        print(f"[OK] No CI datasets matched cleanup criteria (project={project_id}, mode={mode}).")
        return CleanupSummary(
            project_id=project_id,
            mode=mode,
            targeted=(),
            deleted=(),
            failed=(),
            dry_run=dry_run,
        )

    deleted: list[str] = []
    failed: list[str] = []

    for dataset_id in targets:
        # Defense-in-depth allowlist check right before deletion.
        if not is_safe_ci_dataset(dataset_id):
            raise ValueError(
                f"Security guardrail refused deletion of non-CI dataset '{dataset_id}'."
            )

        dataset_full_id = f"{project_id}.{dataset_id}"
        if dry_run:
            print(f"[DRY-RUN] Would delete CI dataset: {dataset_full_id}")
            continue

        try:
            client.delete_dataset(
                dataset_full_id,
                delete_contents=True,
                not_found_ok=True,
            )
        except (GoogleAPIError, Exception) as exc:
            print(
                f"[ERROR] Failed to delete CI dataset '{dataset_full_id}': {exc}",
                file=sys.stderr,
            )
            failed.append(dataset_id)
        else:
            print(f"[DELETED] Deleted CI dataset: {dataset_full_id}")
            deleted.append(dataset_id)

    return CleanupSummary(
        project_id=project_id,
        mode=mode,
        targeted=tuple(targets),
        deleted=tuple(deleted),
        failed=tuple(failed),
        dry_run=dry_run,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for CI dataset cleanup."""
    parser = argparse.ArgumentParser(
        description=(
            "Delete ephemeral dbt Slim CI BigQuery datasets matching "
            "^ci_pr_[0-9]+_[a-z0-9_]+$."
        )
    )
    parser.add_argument(
        "--project-id",
        type=str,
        default=None,
        help="GCP project ID (defaults to GCP_PROJECT_ID environment variable).",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--pr-number",
        type=int,
        default=None,
        help="PR number whose ephemeral ci_pr_<N>_* datasets should be deleted.",
    )
    mode_group.add_argument(
        "--stale-hours",
        type=float,
        default=None,
        help=(
            "Delete matching ci_pr_* datasets older than this many hours "
            f"(default: {int(DEFAULT_STALE_HOURS)})."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log matched datasets without deleting them.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint for cleaning up ephemeral BigQuery CI datasets."""
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    stale_hours = DEFAULT_STALE_HOURS if args.stale_hours is None else args.stale_hours

    try:
        project_id = resolve_project_id(args.project_id)
        if args.pr_number is not None and args.pr_number < 0:
            raise ValueError(f"--pr-number must be non-negative, got {args.pr_number}.")
        if args.pr_number is None and stale_hours < 0:
            raise ValueError(f"--stale-hours must be non-negative, got {stale_hours}.")
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    try:
        client = bigquery.Client(project=project_id)
        summary = cleanup_ci_datasets(
            client,
            project_id,
            pr_number=args.pr_number,
            stale_hours=stale_hours,
            dry_run=args.dry_run,
        )
    except (GoogleAPIError, Exception) as exc:
        print(f"Error cleaning up CI datasets in project '{project_id}': {exc}", file=sys.stderr)
        sys.exit(1)

    print(
        f"[SUMMARY] project={summary.project_id} mode={summary.mode} "
        f"dry_run={summary.dry_run} targeted={len(summary.targeted)} "
        f"deleted={len(summary.deleted)} failed={len(summary.failed)}"
    )
    if summary.failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
