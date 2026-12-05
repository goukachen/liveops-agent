"""Idempotent daily ingestion of Apple JP App Store Top 20 Grossing Games into BigQuery."""

from __future__ import annotations

import datetime
import json
import os
import sys
import urllib.request
from typing import Any

from google.cloud import bigquery

JP_APPSTORE_RSS_URL = (
    "https://itunes.apple.com/jp/rss/topgrossingapplications/limit=20/genre=6014/json"
)
REQUEST_TIMEOUT_SECONDS = 10
TARGET_DATASET = "raw_market"
TARGET_TABLE = "jp_appstore_daily_ranking"
TARGET_LOCATION = "asia-northeast1"
JST = datetime.timezone(datetime.timedelta(hours=9))

TABLE_SCHEMA = [
    bigquery.SchemaField("ranking_date_jst", "DATE", mode="REQUIRED"),
    bigquery.SchemaField("rank", "INT64", mode="REQUIRED"),
    bigquery.SchemaField("app_id", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("app_name", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("publisher", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("category", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("ingested_at_utc", "TIMESTAMP", mode="REQUIRED"),
]


def fetch_rss_entries(
    url: str = JP_APPSTORE_RSS_URL,
    timeout_seconds: int = REQUEST_TIMEOUT_SECONDS,
) -> list[dict[str, Any]]:
    """Fetch and parse Apple JP App Store Top Grossing Games RSS feed entries."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "ChronoQuestDataPlatform/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    entries = payload.get("feed", {}).get("entry", [])
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list) or not entries:
        raise ValueError("Apple RSS response contained no ranking entries.")
    return entries


def transform_entries(
    entries: list[dict[str, Any]],
    ranking_date_jst: str,
    ingested_at_utc: str,
) -> list[dict[str, Any]]:
    """Map raw Apple RSS JSON entries into BigQuery-ready structured records."""
    rows: list[dict[str, Any]] = []
    for idx, entry in enumerate(entries, start=1):
        app_id = str(entry.get("id", {}).get("attributes", {}).get("im:id", "")).strip()
        app_name = str(entry.get("im:name", {}).get("label", "")).strip()
        publisher = str(entry.get("im:artist", {}).get("label", "")).strip()
        category = str(
            entry.get("category", {}).get("attributes", {}).get("label", "Games")
        ).strip()

        if not app_id or not app_name:
            raise ValueError(f"Entry #{idx} is missing required 'im:id' or 'im:name' field.")

        rows.append(
            {
                "ranking_date_jst": ranking_date_jst,
                "rank": idx,
                "app_id": app_id,
                "app_name": app_name,
                "publisher": publisher or "Unknown",
                "category": category or "Games",
                "ingested_at_utc": ingested_at_utc,
            }
        )
    return rows


def load_partition_idempotent(
    client: bigquery.Client,
    project_id: str,
    rows: list[dict[str, Any]],
    ranking_date_jst: str,
) -> str:
    """Load rows into a single YYYYMMDD partition with WRITE_TRUNCATE (no DML)."""
    partition_suffix = ranking_date_jst.replace("-", "")
    destination = f"{project_id}.{TARGET_DATASET}.{TARGET_TABLE}${partition_suffix}"
    job_config = bigquery.LoadJobConfig(
        schema=TABLE_SCHEMA,
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
        create_disposition=bigquery.CreateDisposition.CREATE_IF_NEEDED,
        time_partitioning=bigquery.TimePartitioning(
            type_=bigquery.TimePartitioningType.DAY,
            field="ranking_date_jst",
        ),
    )
    load_job = client.load_table_from_json(
        rows,
        destination,
        location=TARGET_LOCATION,
        job_config=job_config,
    )
    load_job.result()
    return destination


def main() -> None:
    """Fetch JP App Store Top 20 games and write idempotently to BigQuery."""
    project_id = os.environ.get("GCP_PROJECT_ID", "").strip()
    if not project_id:
        print(
            "Error: Required environment variable 'GCP_PROJECT_ID' is not set.",
            file=sys.stderr,
        )
        sys.exit(1)

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_jst = now_utc.astimezone(JST)
    ranking_date_jst = now_jst.strftime("%Y-%m-%d")
    ingested_at_utc = now_utc.isoformat()

    try:
        entries = fetch_rss_entries()
        rows = transform_entries(entries, ranking_date_jst, ingested_at_utc)
        client = bigquery.Client(project=project_id, location=TARGET_LOCATION)
        destination = load_partition_idempotent(
            client=client,
            project_id=project_id,
            rows=rows,
            ranking_date_jst=ranking_date_jst,
        )
    except Exception as exc:
        print(
            f"Error ingesting JP App Store ranking for {ranking_date_jst}: {exc}",
            file=sys.stderr,
        )
        sys.exit(1)

    print(
        f"[OK] Loaded {len(rows)} rows into {destination} "
        f"(ranking_date_jst={ranking_date_jst}, location={TARGET_LOCATION})."
    )


if __name__ == "__main__":
    main()
