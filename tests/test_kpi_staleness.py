"""Offline tests: outdated KPI data must be reported as a freshness warning, never as OK."""

from __future__ import annotations

import datetime
from unittest.mock import MagicMock

import pytest

from ai_demo.security_guardrails import check_data_freshness

TODAY = datetime.date(2026, 12, 24)


def _client(latest_date: object, latest_dau: int = 427, prev_avg: float = 430.0) -> MagicMock:
    client = MagicMock()
    client.query.return_value.result.return_value = [
        {
            "total_rows": 90,
            "latest_date_jst": latest_date,
            "latest_dau": latest_dau,
            "prev_7d_avg_dau": prev_avg,
        }
    ]
    return client


def _check(client: MagicMock) -> dict:
    return check_data_freshness(client, "example-project", dau_drop_pct=15.0, today_jst=TODAY)


@pytest.mark.parametrize("latest", [datetime.date(2026, 12, 4), "2026-12-04"])
def test_twenty_day_old_kpis_warn_with_age(latest: object) -> None:
    result = _check(_client(latest))
    assert result["status"] == "WARNING"
    assert result["data_age_days"] == 20
    assert "2026-12-04" in result["summary"]
    assert "20 days" in result["summary"]


@pytest.mark.parametrize(
    ("latest", "expected"),
    [("2026-12-24", "OK"), ("2026-12-23", "OK"), ("2026-12-22", "WARNING")],
)
def test_yesterday_is_the_oldest_acceptable_date(latest: str, expected: str) -> None:
    assert _check(_client(latest))["status"] == expected


def test_stale_data_and_dau_drop_are_both_reported() -> None:
    result = _check(_client("2026-12-04", latest_dau=200))
    assert result["status"] == "WARNING"
    assert "20 days" in result["summary"]
    assert "dropped by" in result["summary"]


@pytest.mark.parametrize("latest", [None, "not-a-date"])
def test_unknown_latest_date_is_not_reported_as_ok(latest: object) -> None:
    result = _check(_client(latest))
    assert result["status"] == "WARNING"
    assert result["data_age_days"] is None
