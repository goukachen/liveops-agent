"""Offline pytest unit tests for scripts/generate_synthetic_game_data.py."""

from __future__ import annotations

import csv
import datetime
import hashlib
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from google.cloud import bigquery

from ai_demo.security_guardrails import mask_pii_data
from scripts import generate_synthetic_game_data as gen

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SEEDS_DIR = PROJECT_ROOT / "dbt_project" / "seeds"
DUMMY_PROJECT_ID = "test-gcp-project"
FIXED_END_DATE = "2026-12-02"
JST = datetime.timezone(datetime.timedelta(hours=9))


def _utc_iso_to_jst_date(utc_iso: str) -> datetime.date:
    assert utc_iso.endswith("Z"), f"Expected UTC ISO-8601 '...Z', got {utc_iso}"
    dt_utc = datetime.datetime.fromisoformat(utc_iso.replace("Z", "+00:00"))
    return dt_utc.astimezone(JST).date()


def test_deterministic_generation_matches_across_runs() -> None:
    """Identical seed and end_date must produce bit-for-bit identical datasets."""
    res1 = gen.generate_synthetic_game_data(days=35, users=120, seed=42, end_date=FIXED_END_DATE)
    res2 = gen.generate_synthetic_game_data(days=35, users=120, seed=42, end_date=FIXED_END_DATE)

    assert res1["metadata"] == res2["metadata"]
    assert res1["tables"] == res2["tables"]


def test_schema_enums_dirty_governance_and_zero_pii() -> None:
    """Verify table schemas, valid enums, controlled dirty rows, and zero PII."""
    result = gen.generate_synthetic_game_data(days=35, users=120, seed=42, end_date=FIXED_END_DATE)
    tables = result["tables"]

    assert set(tables.keys()) == set(gen.TABLE_ORDER)
    for table_name in gen.TABLE_ORDER:
        expected_cols = [f.name for f in gen.TABLE_SCHEMAS[table_name]]
        rows = tables[table_name]
        assert len(rows) > 0
        for row in rows:
            assert list(row.keys()) == expected_cols

    raw_users = tables["raw_users"]
    raw_events = tables["raw_events"]
    raw_payments = tables["raw_payments"]
    raw_cs_tickets = tables["raw_cs_tickets"]

    # Users: valid platforms + controlled test & Switch dirty rows
    assert len(raw_users) == 120
    assert any(u["is_test_account"] is True for u in raw_users)
    assert any(u["is_test_account"] is False for u in raw_users)
    assert any(u["platform"] == "Switch" for u in raw_users)
    assert {u["platform"] for u in raw_users}.issubset({"iOS", "Android", "PC", "Switch"})
    for user in raw_users:
        assert isinstance(user["is_test_account"], bool)
        _utc_iso_to_jst_date(user["created_at_utc"])
        _, masked_count = mask_pii_data(user["username"])
        assert masked_count == 0

    # Events: valid enums, nullable stage_id for login, duplicate event_id injected
    event_ids = [e["event_id"] for e in raw_events]
    assert len(event_ids) > len(set(event_ids)), "Expected ~0.5% duplicate event_id rows"
    for event in raw_events:
        assert event["event_type"] in {"login", "stage_clear", "stage_fail"}
        assert isinstance(event["duration_sec"], int)
        assert event["duration_sec"] >= 0
        if event["event_type"] == "login":
            assert event["stage_id"] is None
        else:
            assert isinstance(event["stage_id"], str) and event["stage_id"] != ""
        _utc_iso_to_jst_date(event["event_timestamp_utc"])

    # Payments: valid currencies, string NUMERIC amounts, negative refund anomalies
    has_negative = False
    for payment in raw_payments:
        assert payment["currency"] in {"JPY", "USD"}
        assert isinstance(payment["amount"], str)
        val = float(payment["amount"])
        if val < 0:
            has_negative = True
        else:
            assert val > 0
        _utc_iso_to_jst_date(payment["paid_at_utc"])
    assert has_negative, "Expected controlled negative-amount refund rows"

    # CS tickets: valid categories/statuses and strictly zero PII
    for ticket in raw_cs_tickets:
        assert ticket["category"] in {"bug_report", "billing", "account"}
        assert ticket["status"] in {"open", "in_progress", "resolved", "closed"}
        assert ticket["message"].strip() != ""
        _utc_iso_to_jst_date(ticket["created_at_utc"])
        _, masked_count = mask_pii_data(ticket["message"])
        assert masked_count == 0, f"PII detected in ticket message: {ticket['message']}"


def test_business_patterns_churn_balance_and_stg12_incident() -> None:
    """Verify full-window DAU coverage, balanced churn/retention, and STG_12 incident."""
    result = gen.generate_synthetic_game_data(days=35, users=120, seed=42, end_date=FIXED_END_DATE)
    tables = result["tables"]
    end_date = datetime.date.fromisoformat(FIXED_END_DATE)
    start_date = end_date - datetime.timedelta(days=34)

    valid_users = {
        u["user_id"]: _utc_iso_to_jst_date(u["created_at_utc"])
        for u in tables["raw_users"]
        if not u["is_test_account"] and u["platform"] in {"iOS", "Android", "PC"}
    }

    dau_by_date: dict[datetime.date, set[str]] = {}
    last_active_by_user: dict[str, datetime.date] = {}
    stg12_recent_fails = 0

    for event in tables["raw_events"]:
        uid = event["user_id"]
        if uid not in valid_users:
            continue
        ev_date = _utc_iso_to_jst_date(event["event_timestamp_utc"])
        if start_date <= ev_date <= end_date:
            dau_by_date.setdefault(ev_date, set()).add(uid)
        if uid not in last_active_by_user or ev_date > last_active_by_user[uid]:
            last_active_by_user[uid] = ev_date
        if (
            event["event_type"] == "stage_fail"
            and event["stage_id"] == "STG_12"
            and ev_date >= end_date - datetime.timedelta(days=1)
        ):
            stg12_recent_fails += 1

    # Every day in the 35-day window must have active valid users
    for offset in range(35):
        day = start_date + datetime.timedelta(days=offset)
        assert len(dau_by_date.get(day, set())) > 0, f"Zero DAU on {day}"

    # Balanced retention and churn samples (silent >= 10 days vs active in last 7 days)
    recent_active_users = {
        uid
        for uid, last_dt in last_active_by_user.items()
        if last_dt >= end_date - datetime.timedelta(days=6)
    }
    churned_silent_users = {
        uid
        for uid, last_dt in last_active_by_user.items()
        if last_dt <= end_date - datetime.timedelta(days=10)
    }
    assert len(recent_active_users) > 0, "Expected retained players active in last 7 days"
    assert len(churned_silent_users) > 0, "Expected churned players silent >= 10 days"

    # Last 2 days STG_12 Boss crash incident
    assert stg12_recent_fails >= 3
    recent_stg12_bug_tickets = [
        t
        for t in tables["raw_cs_tickets"]
        if t["category"] == "bug_report"
        and t["status"] == "open"
        and "STG_12" in t["message"]
        and _utc_iso_to_jst_date(t["created_at_utc"]) >= end_date - datetime.timedelta(days=1)
    ]
    assert len(recent_stg12_bug_tickets) >= 3


def test_local_csv_export_headers_match_dbt_seeds(tmp_path: Path) -> None:
    """Verify local CSV output writes 4 files with headers identical to dbt_project/seeds/."""
    gen.main(
        [
            "--mode",
            "local",
            "--days",
            "35",
            "--users",
            "120",
            "--seed",
            "42",
            "--end-date",
            FIXED_END_DATE,
            "--output-dir",
            str(tmp_path),
        ]
    )

    for table_name in gen.TABLE_ORDER:
        out_csv = tmp_path / f"{table_name}.csv"
        seed_csv = SEEDS_DIR / f"{table_name}.csv"
        assert out_csv.exists(), f"Missing output CSV {out_csv}"

        with out_csv.open("r", encoding="utf-8", newline="") as f_out:
            out_rows = list(csv.reader(f_out))
        with seed_csv.open("r", encoding="utf-8", newline="") as f_seed:
            seed_header = next(csv.reader(f_seed))

        assert len(out_rows) > 1
        assert out_rows[0] == seed_header


def test_load_tables_to_bigquery_idempotent_truncate() -> None:
    """Verify BigQuery loader configures WRITE_TRUNCATE, CREATE_IF_NEEDED, and waits on result()."""
    result = gen.generate_synthetic_game_data(days=35, users=120, seed=42, end_date=FIXED_END_DATE)
    tables = result["tables"]

    client = MagicMock()
    load_jobs = [MagicMock() for _ in gen.TABLE_ORDER]
    client.load_table_from_json.side_effect = load_jobs

    summary = gen.load_tables_to_bigquery(
        client=client,
        project_id=DUMMY_PROJECT_ID,
        tables=tables,
        dataset="raw_game_ops",
        location="asia-northeast1",
    )

    assert client.load_table_from_json.call_count == 4
    for idx, table_name in enumerate(gen.TABLE_ORDER):
        call_args, call_kwargs = client.load_table_from_json.call_args_list[idx]
        expected_dest = f"{DUMMY_PROJECT_ID}.raw_game_ops.{table_name}"
        assert call_args[0] == tables[table_name]
        assert call_args[1] == expected_dest
        assert call_kwargs["location"] == "asia-northeast1"

        job_config = call_kwargs["job_config"]
        assert job_config.write_disposition == bigquery.WriteDisposition.WRITE_TRUNCATE
        assert job_config.create_disposition == bigquery.CreateDisposition.CREATE_IF_NEEDED
        assert job_config.schema == gen.TABLE_SCHEMAS[table_name]
        load_jobs[idx].result.assert_called_once()
        assert summary[table_name] == {
            "destination": expected_dest,
            "row_count": len(tables[table_name]),
        }


def test_cli_bigquery_mode_exits_1_when_project_id_missing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify --mode bigquery exits 1 if neither --project-id nor GCP_PROJECT_ID is set."""
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    with pytest.raises(SystemExit) as exc_info:
        gen.main(["--mode", "bigquery", "--days", "35", "--users", "120"])

    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "GCP_PROJECT_ID" in captured.err


def test_bulk_output_is_unchanged() -> None:
    """The loaded history came from this generator, so refactors must not alter its output."""
    result = gen.generate_synthetic_game_data(days=35, users=120, seed=42, end_date=FIXED_END_DATE)
    payload = json.dumps(result, sort_keys=True, ensure_ascii=False).encode("utf-8")
    assert hashlib.sha256(payload).hexdigest() == (
        "7cf6558222f4fc2176d1dfcc9a922bc2b0e2477aec72eef76ebd0bdf2af145c2"
    )
