"""Offline pytest unit tests for scripts/ingest_jp_appstore_ranking.py."""

from __future__ import annotations

import json
import urllib.error
from typing import Any
from unittest.mock import MagicMock

import pytest
from google.cloud import bigquery

from scripts import ingest_jp_appstore_ranking

DUMMY_PROJECT_ID = "test-gcp-project"


class _FakeHTTPResponse:
    """Minimal context-manager mock for urllib.request.urlopen responses."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def test_transform_entries_maps_fields_and_applies_fallbacks() -> None:
    """Verify rank ordering, full field mapping, and Unknown/Games fallbacks."""
    entries = [
        {
            "id": {"attributes": {"im:id": "100001"}},
            "im:name": {"label": "Chrono Quest"},
            "im:artist": {"label": "Chrono Studio"},
            "category": {"attributes": {"label": "Role Playing"}},
        },
        {
            "id": {"attributes": {"im:id": "100002"}},
            "im:name": {"label": "Mystery RPG"},
        },
    ]

    rows = ingest_jp_appstore_ranking.transform_entries(
        entries=entries,
        ranking_date_jst="2026-12-03",
        ingested_at_utc="2026-12-03T00:00:00+00:00",
    )

    assert len(rows) == 2
    assert rows[0] == {
        "ranking_date_jst": "2026-12-03",
        "rank": 1,
        "app_id": "100001",
        "app_name": "Chrono Quest",
        "publisher": "Chrono Studio",
        "category": "Role Playing",
        "ingested_at_utc": "2026-12-03T00:00:00+00:00",
    }
    assert rows[1] == {
        "ranking_date_jst": "2026-12-03",
        "rank": 2,
        "app_id": "100002",
        "app_name": "Mystery RPG",
        "publisher": "Unknown",
        "category": "Games",
        "ingested_at_utc": "2026-12-03T00:00:00+00:00",
    }


@pytest.mark.parametrize(
    "bad_entry",
    [
        {"im:name": {"label": "Missing ID Game"}},
        {"id": {"attributes": {"im:id": "999999"}}},
        {
            "id": {"attributes": {"im:id": "   "}},
            "im:name": {"label": "Blank ID Game"},
        },
    ],
)
def test_transform_entries_missing_required_fields_raises(
    bad_entry: dict[str, Any],
) -> None:
    """Verify missing im:id or im:name raises ValueError."""
    with pytest.raises(ValueError, match="missing required"):
        ingest_jp_appstore_ranking.transform_entries(
            entries=[bad_entry],
            ranking_date_jst="2026-12-03",
            ingested_at_utc="2026-12-03T00:00:00+00:00",
        )


def test_fetch_rss_entries_normalizes_single_dict_to_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify a single-entry dict payload is normalized into a 1-element list."""
    single_entry = {
        "id": {"attributes": {"im:id": "555555"}},
        "im:name": {"label": "Solo Hit RPG"},
    }
    monkeypatch.setattr(
        ingest_jp_appstore_ranking.urllib.request,
        "urlopen",
        lambda req, timeout=10: _FakeHTTPResponse({"feed": {"entry": single_entry}}),
    )

    entries = ingest_jp_appstore_ranking.fetch_rss_entries()

    assert isinstance(entries, list)
    assert entries == [single_entry]


def test_fetch_rss_entries_empty_raises_value_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify an empty RSS entry list raises ValueError."""
    monkeypatch.setattr(
        ingest_jp_appstore_ranking.urllib.request,
        "urlopen",
        lambda req, timeout=10: _FakeHTTPResponse({"feed": {"entry": []}}),
    )

    with pytest.raises(ValueError, match="no ranking entries"):
        ingest_jp_appstore_ranking.fetch_rss_entries()


def test_fetch_rss_entries_retries_transient_errors_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Transient HTTP 503 and URLError trigger exponential backoff retries and succeed."""
    expected_entry = {
        "id": {"attributes": {"im:id": "777777"}},
        "im:name": {"label": "Resilient RPG"},
    }
    err_503 = urllib.error.HTTPError(
        url=ingest_jp_appstore_ranking.JP_APPSTORE_RSS_URL,
        code=503,
        msg="Service Unavailable",
        hdrs=None,  # type: ignore[arg-type]
        fp=None,
    )
    err_url = urllib.error.URLError("temporary DNS failure")
    outcomes: list[Any] = [
        err_503,
        err_url,
        _FakeHTTPResponse({"feed": {"entry": [expected_entry]}}),
    ]
    timeouts: list[int] = []
    sleep_calls: list[float] = []

    def _fake_urlopen(req: Any, timeout: int = 10) -> Any:
        timeouts.append(timeout)
        item = outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(ingest_jp_appstore_ranking.urllib.request, "urlopen", _fake_urlopen)

    entries = ingest_jp_appstore_ranking.fetch_rss_entries(sleep_fn=sleep_calls.append)

    assert entries == [expected_entry]
    assert timeouts == [15, 15, 15]
    assert sleep_calls == [2.0, 4.0]
    stderr = capsys.readouterr().err
    assert "Transient HTTP 503" in stderr
    assert "URLError" in stderr


def test_fetch_rss_entries_raises_after_exhausting_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Persistent transient errors re-raise the original exception after max retries."""
    err_503 = urllib.error.HTTPError(
        url=ingest_jp_appstore_ranking.JP_APPSTORE_RSS_URL,
        code=503,
        msg="Service Unavailable",
        hdrs=None,  # type: ignore[arg-type]
        fp=None,
    )
    call_count = 0
    sleep_calls: list[float] = []

    def _fake_urlopen(req: Any, timeout: int = 10) -> Any:
        nonlocal call_count
        call_count += 1
        raise err_503

    monkeypatch.setattr(ingest_jp_appstore_ranking.urllib.request, "urlopen", _fake_urlopen)

    with pytest.raises(urllib.error.HTTPError) as exc_info:
        ingest_jp_appstore_ranking.fetch_rss_entries(sleep_fn=sleep_calls.append)

    assert exc_info.value is err_503
    assert call_count == ingest_jp_appstore_ranking.DEFAULT_MAX_RETRIES + 1
    assert sleep_calls == [2.0, 4.0, 8.0]


def test_fetch_rss_entries_non_transient_404_fails_immediately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-transient HTTP 404 fails on the first attempt without retrying."""
    err_404 = urllib.error.HTTPError(
        url=ingest_jp_appstore_ranking.JP_APPSTORE_RSS_URL,
        code=404,
        msg="Not Found",
        hdrs=None,  # type: ignore[arg-type]
        fp=None,
    )
    call_count = 0
    sleep_calls: list[float] = []

    def _fake_urlopen(req: Any, timeout: int = 10) -> Any:
        nonlocal call_count
        call_count += 1
        raise err_404

    monkeypatch.setattr(ingest_jp_appstore_ranking.urllib.request, "urlopen", _fake_urlopen)

    with pytest.raises(urllib.error.HTTPError) as exc_info:
        ingest_jp_appstore_ranking.fetch_rss_entries(sleep_fn=sleep_calls.append)

    assert exc_info.value is err_404
    assert call_count == 1
    assert sleep_calls == []


def test_load_partition_idempotent_configures_daily_truncate_load() -> None:
    """Verify partition decorator, WRITE_TRUNCATE, DAY partitioning, and job.result()."""
    client = MagicMock()
    load_job = MagicMock()
    client.load_table_from_json.return_value = load_job

    rows = [
        {
            "ranking_date_jst": "2026-12-03",
            "rank": 1,
            "app_id": "100001",
            "app_name": "Chrono Quest",
            "publisher": "Chrono Studio",
            "category": "Role Playing",
            "ingested_at_utc": "2026-12-03T00:00:00+00:00",
        }
    ]

    destination = ingest_jp_appstore_ranking.load_partition_idempotent(
        client=client,
        project_id=DUMMY_PROJECT_ID,
        rows=rows,
        ranking_date_jst="2026-12-03",
    )

    expected_dest = f"{DUMMY_PROJECT_ID}.raw_market.jp_appstore_daily_ranking$20261203"
    assert destination == expected_dest
    client.load_table_from_json.assert_called_once()
    call_args, call_kwargs = client.load_table_from_json.call_args
    assert call_args[0] == rows
    assert call_args[1] == expected_dest
    assert call_kwargs["location"] == "asia-northeast1"

    job_config = call_kwargs["job_config"]
    assert job_config.write_disposition == bigquery.WriteDisposition.WRITE_TRUNCATE
    assert job_config.create_disposition == bigquery.CreateDisposition.CREATE_IF_NEEDED
    assert job_config.time_partitioning.type_ == bigquery.TimePartitioningType.DAY
    assert job_config.time_partitioning.field == "ranking_date_jst"
    assert job_config.schema == ingest_jp_appstore_ranking.TABLE_SCHEMA
    load_job.result.assert_called_once()


def test_main_exits_with_code_1_when_gcp_project_id_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify main() exits with status code 1 if GCP_PROJECT_ID is unset."""
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    with pytest.raises(SystemExit) as exc_info:
        ingest_jp_appstore_ranking.main()

    assert exc_info.value.code == 1
