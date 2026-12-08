"""Offline pytest unit tests for PR-4A multi-channel LiveOps alert notifier."""

from __future__ import annotations

import email.message
import io
import json
import socket
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml

import ai_demo.daily_report_agent as daily_report_agent
import ai_demo.notifier as notifier
from ai_demo.daily_report_agent import (
    DrilldownResult,
    build_daily_alert_summary,
    notify_daily_report,
)
from ai_demo.notifier import (
    DISCORD_SEVERITY_COLORS,
    AlertSummary,
    NotificationResult,
    build_webhook_payload,
    derive_alert_severity,
    extract_report_headline,
    send_liveops_alert,
    validate_webhook_url,
)
from ai_demo.text_to_sql_demo import DEFAULT_GEMINI_MODEL, LLMResult

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DAILY_WORKFLOW_PATH = PROJECT_ROOT / ".github" / "workflows" / "daily_liveops_report.yml"

PUBLIC_GETADDRINFO = [
    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
]


def _make_summary(**overrides: Any) -> AlertSummary:
    base: dict[str, Any] = {
        "game_id": "chrono_quest",
        "display_name": "Chrono Quest",
        "report_date_jst": "2026-12-08",
        "severity": "WARNING",
        "freshness_status": "WARNING",
        "anomaly_status": "OK",
        "headline": "DAU dropped by 16.5% vs 7d average on STG_12.",
        "highlights": (
            "Latest KPI (2026-12-08): DAU=8350, Revenue=1250000 JPY",
            "High-risk open CS tickets: 3",
        ),
        "report_url": "https://github.com/example-org/liveops-agent/actions/runs/987654",
    }
    base.update(overrides)
    return AlertSummary(**base)


@pytest.fixture(autouse=True)
def _isolate_notifier_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests strictly offline and clear webhook/CI env vars by default."""
    for env_key in (
        "ALERT_WEBHOOK_URL",
        "ALERT_CHANNEL",
        "GITHUB_SERVER_URL",
        "GITHUB_REPOSITORY",
        "GITHUB_RUN_ID",
        "GAME_ID",
    ):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setenv("GEMINI_API_KEY", "test-dummy-gemini-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-dummy-deepseek-key")
    monkeypatch.setenv("LLM_PROVIDER", "gemini")


def test_derive_alert_severity() -> None:
    """Verify CRITICAL > WARNING > OK precedence across freshness and anomalies."""
    assert derive_alert_severity({"status": "CRITICAL"}, {"status": "OK"}) == "CRITICAL"
    assert derive_alert_severity({"status": "OK"}, {"status": "CRITICAL"}) == "CRITICAL"
    assert derive_alert_severity({"status": "WARNING"}, {"status": "CRITICAL"}) == "CRITICAL"
    assert derive_alert_severity({"status": "warning"}, {"status": "ok"}) == "WARNING"
    assert derive_alert_severity({"status": "OK"}, {"status": "WARNING"}) == "WARNING"
    assert derive_alert_severity({"status": "OK"}, {"status": "OK"}) == "OK"
    assert derive_alert_severity(None, None) == "OK"


def test_extract_report_headline_cleans_markdown_masks_pii_and_truncates() -> None:
    """Verify HTML comments, rules, and markdown tokens are stripped and PII is masked."""
    markdown = (
        "<!-- Generated at 2026-12-08 09:00 JST | Model: gemini/gemini-3.8-flash -->\n"
        "<!-- multi-line\n"
        "comment -->\n\n"
        "---\n"
        "***\n\n"
        "# > **[WARNING] DAU dropped 18.5% for [VIP](https://example.com) "
        "alice@example.com from 203.0.113.9 (`090-1234-5678`).** Second sentence ignored.\n"
    )
    headline = extract_report_headline(markdown)
    assert "alice@example.com" not in headline
    assert "203.0.113.9" not in headline
    assert "090-1234-5678" not in headline
    assert "[MASKED_EMAIL]" in headline
    assert "[MASKED_IP]" in headline
    assert "[MASKED_PHONE]" in headline
    assert "18.5%" in headline
    assert "Second sentence ignored" not in headline
    assert not headline.startswith(("#", ">", "-", "*"))
    assert "**" not in headline
    assert "`" not in headline

    long_md = "Contact bob@example.com immediately " + ("x" * 250)
    truncated = extract_report_headline(long_md, max_len=40)
    assert len(truncated) <= 40
    assert truncated.endswith("...")
    assert "bob@example.com" not in truncated
    assert extract_report_headline("<!-- only comment -->\n\n---\n") == ""


@pytest.mark.parametrize("channel", ["slack", "SLACK", "discord", "Teams", "GENERIC"])
def test_build_webhook_payload_channels_and_severity_mapping(channel: str) -> None:
    """Verify Slack Block Kit, Discord Embed, Teams Adaptive Card v1.4, and Generic JSON."""
    summary = _make_summary()
    payload = build_webhook_payload(summary, channel=channel)
    norm = channel.lower()

    if norm == "slack":
        assert "Chrono Quest" in payload["text"]
        assert isinstance(payload["blocks"], list)
        block_types = [b["type"] for b in payload["blocks"]]
        assert block_types[0] == "header"
        assert "section" in block_types
        assert "actions" in block_types
        assert payload["blocks"][-1]["elements"][0]["url"] == summary.report_url
    elif norm == "discord":
        assert "Chrono Quest" in payload["content"]
        assert len(payload["embeds"]) == 1
        embed = payload["embeds"][0]
        assert embed["color"] == DISCORD_SEVERITY_COLORS["WARNING"]
        assert embed["description"] == summary.headline
        assert "title" in embed
        assert "fields" in embed and len(embed["fields"]) >= 5
        assert "footer" in embed
        assert embed["url"] == summary.report_url
    elif norm == "teams":
        assert payload["type"] == "message"
        attachment = payload["attachments"][0]
        assert attachment["contentType"] == "application/vnd.microsoft.card.adaptive"
        assert attachment["contentUrl"] is None
        card = attachment["content"]
        assert card["$schema"] == "http://adaptivecards.io/schemas/adaptive-card.json"
        assert card["type"] == "AdaptiveCard"
        assert card["version"] == "1.4"
        assert len(card["body"]) >= 3
        assert card["actions"][0]["type"] == "Action.OpenUrl"
        assert card["actions"][0]["url"] == summary.report_url
    else:
        assert payload["schema_version"] == "1.0"
        assert payload["game_id"] == "chrono_quest"
        assert payload["display_name"] == "Chrono Quest"
        assert payload["severity"] == "WARNING"
        assert payload["freshness_status"] == "WARNING"
        assert payload["anomaly_status"] == "OK"
        assert payload["headline"] == summary.headline
        assert payload["highlights"] == list(summary.highlights)
        assert payload["report_url"] == summary.report_url

    # Discord severity colors are distinct for OK (green), WARNING (orange), CRITICAL (red).
    ok_color = build_webhook_payload(_make_summary(severity="OK"), "discord")["embeds"][0]["color"]
    warn_color = build_webhook_payload(_make_summary(severity="WARNING"), "discord")["embeds"][0][
        "color"
    ]
    crit_color = build_webhook_payload(_make_summary(severity="CRITICAL"), "discord")["embeds"][0][
        "color"
    ]
    assert len({ok_color, warn_color, crit_color}) == 3
    assert ok_color == DISCORD_SEVERITY_COLORS["OK"]
    assert warn_color == DISCORD_SEVERITY_COLORS["WARNING"]
    assert crit_color == DISCORD_SEVERITY_COLORS["CRITICAL"]


def test_build_webhook_payload_omits_optional_actions_and_validates_inputs() -> None:
    """Verify optional report_url omission and ValueError on invalid channel/severity."""
    summary_no_url = _make_summary(report_url="", highlights=())
    slack_payload = build_webhook_payload(summary_no_url, "slack")
    assert all(b["type"] != "actions" for b in slack_payload["blocks"])

    teams_payload = build_webhook_payload(summary_no_url, "teams")
    assert "actions" not in teams_payload["attachments"][0]["content"]

    with pytest.raises(ValueError, match="Unsupported alert channel"):
        build_webhook_payload(summary_no_url, "pagerduty")

    with pytest.raises(ValueError, match="Invalid alert severity"):
        build_webhook_payload(_make_summary(severity="FATAL"), "slack")


@pytest.mark.parametrize("channel", ["slack", "discord", "teams", "generic"])
def test_build_webhook_payload_masks_all_pii_fields_across_channels(channel: str) -> None:
    """Ensure emails, IPv4s, and phone numbers are completely masked across all fields."""
    raw_pii_values = (
        "vip.alice@example.com",
        "ops-bob@example.co.jp",
        "198.51.100.42",
        "203.0.113.77",
        "090-1234-5678",
        "13812345678",
    )
    dirty_summary = AlertSummary(
        game_id="chrono_quest_vip.alice@example.com",
        display_name="Chrono Quest 198.51.100.42",
        report_date_jst="2026-12-08 090-1234-5678",
        severity="CRITICAL",
        freshness_status="CRITICAL ops-bob@example.co.jp",
        anomaly_status="WARNING 203.0.113.77",
        headline="Incident for vip.alice@example.com from 198.51.100.42 phone 090-1234-5678",
        highlights=(
            "Ticket owner ops-bob@example.co.jp / 13812345678",
            "Source IP 203.0.113.77 flagged",
        ),
        report_url="https://example.com/runs/198.51.100.42?contact=vip.alice@example.com",
    )

    payload = build_webhook_payload(dirty_summary, channel=channel)
    serialized = json.dumps(payload, ensure_ascii=False)

    for raw_pii in raw_pii_values:
        assert raw_pii not in serialized, f"Raw PII {raw_pii!r} leaked in {channel} payload!"
    assert "[MASKED_EMAIL]" in serialized
    assert "[MASKED_IP]" in serialized
    assert "[MASKED_PHONE]" in serialized


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "http://hooks.slack.com/services/T00/B00/TOKEN",
        "file:///etc/passwd",
        "https://user:pass@hooks.slack.com/services/T00/B00/TOKEN",
        "https://@hooks.slack.com/services/T00/B00/TOKEN",
        "https://localhost/webhook",
        "https://localhost./webhook",
        "https://sub.localhost/webhook",
        "https://printer.local/webhook",
        "https://service.internal/webhook",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://127.0.0.1/webhook",
        "https://[::1]/webhook",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/webhook",
        "https://172.16.0.1/webhook",
        "https://192.168.1.1/webhook",
        "https://0.0.0.0/webhook",
        "https://[::ffff:127.0.0.1]/webhook",
    ],
)
def test_validate_webhook_url_rejects_ssrf_and_unsafe_urls(bad_url: str) -> None:
    """Verify scheme, credentials, internal domains, and private/loopback/link-local IPs fail."""
    with pytest.raises(ValueError):
        validate_webhook_url(bad_url, resolve_dns=False)


def test_validate_webhook_url_checks_dns_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify DNS resolution rejects private/mixed IPs and gaierror while allowing public IPs."""
    # 1. DNS returns private IP (e.g., DNS rebinding to internal network)
    monkeypatch.setattr(
        notifier.socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443)),
        ],
    )
    with pytest.raises(ValueError, match="public IP"):
        validate_webhook_url("https://hooks.slack.com/services/T00/B00/TOKEN")

    # 2. DNS failure raises ValueError
    def _raise_gaierror(host: str, port: int, type: int = 0) -> list[Any]:
        raise socket.gaierror("Name or service not known")

    monkeypatch.setattr(notifier.socket, "getaddrinfo", _raise_gaierror)
    with pytest.raises(ValueError, match="DNS resolution failed"):
        validate_webhook_url("https://hooks.slack.com/services/T00/B00/TOKEN")

    # 3. Valid public DNS resolution passes
    monkeypatch.setattr(
        notifier.socket,
        "getaddrinfo",
        lambda host, port, type=0: PUBLIC_GETADDRINFO,
    )
    valid = "https://hooks.slack.com/services/T00/B00/TOKEN"
    assert validate_webhook_url(valid) == valid


def test_send_liveops_alert_skips_when_webhook_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify missing or blank ALERT_WEBHOOK_URL silently skips without network calls."""
    called = False

    def _unexpected_opener(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("HTTP opener must not be called when webhook is not configured")

    monkeypatch.setattr(notifier.urllib.request, "build_opener", _unexpected_opener)

    res_missing = send_liveops_alert(_make_summary())
    assert res_missing == NotificationResult(
        sent=False,
        skipped=True,
        channel="slack",
        status_code=None,
        reason="webhook_not_configured",
        masked_pii_count=0,
    )

    monkeypatch.setenv("ALERT_WEBHOOK_URL", "   ")
    monkeypatch.setenv("ALERT_CHANNEL", "Discord")
    res_blank = send_liveops_alert(_make_summary())
    assert res_blank.sent is False
    assert res_blank.skipped is True
    assert res_blank.channel == "discord"
    assert res_blank.reason == "webhook_not_configured"
    assert called is False


@pytest.mark.parametrize("channel", ["slack", "discord", "teams", "generic"])
def test_send_liveops_alert_success_via_mock_opener(
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
) -> None:
    """Verify successful offline POST across all 4 channels with PII counting and handler check."""
    monkeypatch.setattr(
        notifier.socket,
        "getaddrinfo",
        lambda host, port, type=0: PUBLIC_GETADDRINFO,
    )
    captured_requests: list[urllib.request.Request] = []
    captured_handlers: list[Any] = []

    class _FakeResponse:
        status = 200

        def __enter__(self) -> _FakeResponse:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            return b"ok"

    class _FakeOpener:
        def open(self, req: urllib.request.Request, timeout: float = 0.0) -> _FakeResponse:
            assert timeout == 7.5
            captured_requests.append(req)
            return _FakeResponse()

    def _fake_build_opener(*handlers: Any) -> _FakeOpener:
        captured_handlers.extend(handlers)
        return _FakeOpener()

    monkeypatch.setattr(notifier.urllib.request, "build_opener", _fake_build_opener)

    webhook_url = "https://hooks.example.com/services/T123/B456/SECRET_TOKEN_ABC"
    monkeypatch.setenv("ALERT_WEBHOOK_URL", webhook_url)
    monkeypatch.setenv("ALERT_CHANNEL", channel)

    summary = _make_summary(headline="Alert for alice@example.com on 198.51.100.1")
    result = send_liveops_alert(summary, timeout_seconds=7.5)

    assert result.sent is True
    assert result.skipped is False
    assert result.channel == channel
    assert result.status_code == 200
    assert result.reason == "ok"
    assert result.masked_pii_count == 2

    assert len(captured_handlers) == 1
    assert isinstance(captured_handlers[0], urllib.request.HTTPRedirectHandler)

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.full_url == webhook_url
    assert req.get_method() == "POST"
    assert req.headers["Content-type"] == "application/json; charset=utf-8"
    body_text = req.data.decode("utf-8")
    assert "alice@example.com" not in body_text
    assert "198.51.100.1" not in body_text
    parsed_body = json.loads(body_text)
    assert isinstance(parsed_body, dict)


def test_send_liveops_alert_blocks_302_redirect_without_leaking_secret(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify custom HTTPRedirectHandler blocks 302 redirects and keeps secret tokens hidden."""
    monkeypatch.setattr(
        notifier.socket,
        "getaddrinfo",
        lambda host, port, type=0: PUBLIC_GETADDRINFO,
    )
    redirect_target_called = False
    secret_token = "SUPER_SECRET_REDIRECT_TOKEN_999"
    webhook_url = f"https://hooks.example.com/services/T1/B2/{secret_token}"

    class _FakeRedirectHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> Any:
            if "169.254.169.254" in req.full_url:
                nonlocal redirect_target_called
                redirect_target_called = True
            headers = email.message.Message()
            headers["Location"] = "http://169.254.169.254/latest/meta-data/"
            resp = urllib.request.addinfourl(
                io.BytesIO(b""),
                headers,
                req.full_url,
                code=302,
            )
            resp.msg = "Found"
            return resp

    real_build_opener = urllib.request.build_opener

    def _opener_with_fake_https(*handlers: Any) -> urllib.request.OpenerDirector:
        return real_build_opener(_FakeRedirectHTTPSHandler(), *handlers)

    monkeypatch.setattr(notifier.urllib.request, "build_opener", _opener_with_fake_https)

    result = send_liveops_alert(
        _make_summary(),
        webhook_url=webhook_url,
        channel="slack",
    )
    captured = capsys.readouterr()

    assert redirect_target_called is False
    assert result.sent is False
    assert result.skipped is False
    assert result.status_code == 302
    assert result.reason == "redirect_blocked"
    assert secret_token not in result.reason
    assert secret_token not in captured.err
    assert webhook_url not in captured.err


def test_send_liveops_alert_graceful_degradation_and_zero_token_leakage(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify HTTP 500, timeout, SSRF, and invalid channel degrade safely without leaking tokens."""
    secret_token = "TOP_SECRET_WEBHOOK_TOKEN_7777"
    webhook_url = f"https://hooks.example.com/webhooks/12345/{secret_token}"

    # 1. Invalid channel
    res_bad_channel = send_liveops_alert(
        _make_summary(),
        webhook_url=webhook_url,
        channel="invalid_channel",
    )
    err_bad_channel = capsys.readouterr().err
    assert res_bad_channel.sent is False
    assert res_bad_channel.reason == "unsupported_channel"
    assert secret_token not in res_bad_channel.reason
    assert secret_token not in err_bad_channel

    # 2. SSRF URL with secret token in path
    ssrf_url = f"https://127.0.0.1/hook/{secret_token}"
    res_ssrf = send_liveops_alert(_make_summary(), webhook_url=ssrf_url, channel="slack")
    err_ssrf = capsys.readouterr().err
    assert res_ssrf.sent is False
    assert res_ssrf.reason == "invalid_webhook_url"
    assert secret_token not in res_ssrf.reason
    assert secret_token not in err_ssrf

    monkeypatch.setattr(
        notifier.socket,
        "getaddrinfo",
        lambda host, port, type=0: PUBLIC_GETADDRINFO,
    )

    # 3. HTTP 500 error (even when exception contains full webhook URL)
    class _Http500Opener:
        def open(self, req: urllib.request.Request, timeout: float = 0.0) -> Any:
            raise urllib.error.HTTPError(
                url=req.full_url,
                code=500,
                msg=f"Internal Server Error at {req.full_url}",
                hdrs=email.message.Message(),
                fp=io.BytesIO(b"error"),
            )

    monkeypatch.setattr(
        notifier.urllib.request,
        "build_opener",
        lambda *handlers: _Http500Opener(),
    )
    res_500 = send_liveops_alert(_make_summary(), webhook_url=webhook_url, channel="discord")
    err_500 = capsys.readouterr().err
    assert res_500.sent is False
    assert res_500.status_code == 500
    assert res_500.reason == "http_error_500"
    assert secret_token not in res_500.reason
    assert secret_token not in err_500
    assert webhook_url not in err_500

    # 4. Timeout via URLError wrapping TimeoutError (with leaked token in reason text)
    class _TimeoutOpener:
        def open(self, req: urllib.request.Request, timeout: float = 0.0) -> Any:
            raise urllib.error.URLError(TimeoutError(f"Timed out calling {req.full_url}"))

    monkeypatch.setattr(
        notifier.urllib.request,
        "build_opener",
        lambda *handlers: _TimeoutOpener(),
    )
    res_timeout = send_liveops_alert(_make_summary(), webhook_url=webhook_url, channel="teams")
    err_timeout = capsys.readouterr().err
    assert res_timeout.sent is False
    assert res_timeout.reason == "request_timeout"
    assert secret_token not in res_timeout.reason
    assert secret_token not in err_timeout
    assert webhook_url not in err_timeout


def test_daily_report_agent_step_e_normal_critical_and_non_blocking(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify Step E integration in normal flow, CRITICAL freshness gate, and failure isolation."""
    # 1. build_daily_alert_summary report_url construction from GitHub env vars
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com/")
    monkeypatch.setenv("GITHUB_REPOSITORY", "org-name/liveops-agent")
    monkeypatch.setenv("GITHUB_RUN_ID", "424242")
    summary_with_url = build_daily_alert_summary(
        game_id="chrono_quest",
        display_name="Chrono Quest",
        report_date_jst="2026-12-08",
        freshness={"status": "OK", "summary": "Fresh"},
        anomalies={"status": "WARNING", "alerts": ["[Burst] Peak hourly jobs"]},
        report_text="# Daily Report\nDAU healthy at 12,000.",
        kpi_rows=[{"metric_date_jst": "2026-12-08", "dau": 12000, "total_revenue_jpy": 500000}],
        high_risk_rows=[{"user_id": "u_1"}],
        drilldown=DrilldownResult(needs_drilldown=True, reason="Check STG_12", executed=True),
        kb_proposed=True,
    )
    assert summary_with_url.severity == "WARNING"
    assert summary_with_url.report_url == (
        "https://github.com/org-name/liveops-agent/actions/runs/424242"
    )

    monkeypatch.delenv("GITHUB_RUN_ID")
    summary_without_url = build_daily_alert_summary(
        game_id="chrono_quest",
        display_name="Chrono Quest",
        report_date_jst="2026-12-08",
        freshness={"status": "OK", "summary": "Fresh"},
        anomalies={"status": "OK", "alerts": []},
        report_text="# Daily Report\nAll clear.",
    )
    assert summary_without_url.report_url == ""

    # 2. main() normal flow calls Step E send_liveops_alert and tolerates alert exceptions
    monkeypatch.setattr(daily_report_agent.bigquery, "Client", lambda **kwargs: MagicMock())
    monkeypatch.setattr(
        daily_report_agent,
        "check_bigquery_anomalies",
        lambda client, project_id, region="asia-northeast1": {
            "status": "OK",
            "alerts": [],
            "summary": "Healthy",
        },
    )
    monkeypatch.setattr(
        daily_report_agent,
        "fetch_baseline_data",
        lambda client, project_id: (
            [{"metric_date_jst": "2026-12-08", "dau": 1000, "total_revenue_jpy": 90000}],
            [],
            1024,
        ),
    )
    monkeypatch.setattr(
        daily_report_agent,
        "fetch_latest_market_ranking",
        lambda client, project_id, market_ingest_status="": {
            "source": "bigquery_mart",
            "has_prev_day_baseline": True,
            "latest_ranking_date_jst": "2026-12-08",
            "top10": [],
            "new_entries": [],
            "big_movers": [],
            "top5_movers": [],
            "bytes_billed": 0,
        },
    )
    monkeypatch.setattr(
        daily_report_agent,
        "fetch_ml_predictions",
        lambda client, project_id: {
            "available": False,
            "warning": "skipped",
            "kpi_forecast": [],
            "kpi_anomalies": [],
            "high_risk_churn_players": [],
            "bytes_billed": 0,
        },
    )
    monkeypatch.setattr(
        daily_report_agent,
        "run_autonomous_drilldown",
        lambda **kwargs: DrilldownResult(needs_drilldown=False, reason="OK", executed=False),
    )
    monkeypatch.setattr(
        daily_report_agent,
        "generate_daily_report",
        lambda **kwargs: LLMResult(
            text="# Daily Report\nDAU remained steady.",
            provider="gemini",
            model=DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        ),
    )
    monkeypatch.setattr(
        daily_report_agent,
        "save_report",
        lambda **kwargs: tmp_path / "daily_report.md",
    )
    monkeypatch.setattr(
        daily_report_agent,
        "extract_kb_insight",
        lambda **kwargs: {"should_update_kb": False},
    )
    monkeypatch.setattr(daily_report_agent, "propose_kb_update", lambda **kwargs: False)

    dispatched_summaries: list[AlertSummary] = []

    def _record_alert(summary: AlertSummary, **kwargs: Any) -> NotificationResult:
        del kwargs
        dispatched_summaries.append(summary)
        return NotificationResult(sent=True, channel="slack", status_code=200, reason="ok")

    monkeypatch.setattr(
        daily_report_agent,
        "check_data_freshness",
        lambda client, project_id, **kwargs: {"status": "OK", "summary": "Fresh"},
    )
    monkeypatch.setattr(notifier, "send_liveops_alert", _record_alert)

    daily_report_agent.main()
    assert len(dispatched_summaries) == 1
    assert dispatched_summaries[0].game_id == "chrono_quest"
    assert dispatched_summaries[0].severity == "OK"

    # 3. main() CRITICAL freshness gate calls Step E with severity=CRITICAL
    dispatched_summaries.clear()
    monkeypatch.setattr(
        daily_report_agent,
        "check_data_freshness",
        lambda client, project_id, **kwargs: {
            "status": "CRITICAL",
            "summary": "fct_daily_kpi_summary is empty",
        },
    )
    daily_report_agent.main()
    assert len(dispatched_summaries) == 1
    assert dispatched_summaries[0].severity == "CRITICAL"
    assert dispatched_summaries[0].freshness_status == "CRITICAL"

    # 4. Unexpected exception inside send_liveops_alert never blocks main() or leaks secret
    secret_token = "CRITICAL_BRANCH_SECRET_999"
    monkeypatch.setenv("ALERT_WEBHOOK_URL", f"https://hooks.example.com/hook/{secret_token}")

    def _boom(*args: Any, **kwargs: Any) -> NotificationResult:
        raise RuntimeError(f"boom https://hooks.example.com/hook/{secret_token}")

    monkeypatch.setattr(notifier, "send_liveops_alert", _boom)
    capsys.readouterr()
    daily_report_agent.main()
    err_out = capsys.readouterr().err
    assert "[Step E Warning]" in err_out
    assert secret_token not in err_out

    res_failed = notify_daily_report(
        game_id="chrono_quest",
        display_name="Chrono Quest",
        report_date_jst="2026-12-08",
        freshness={"status": "OK", "summary": "Fresh"},
        anomalies={"status": "OK", "alerts": []},
        report_text="All good.",
    )
    assert res_failed.sent is False
    assert res_failed.reason == "unexpected_notification_error"


def test_daily_liveops_report_workflow_passes_alert_env_vars() -> None:
    """Verify daily_liveops_report.yml forwards ALERT_WEBHOOK_URL and ALERT_CHANNEL."""
    wf = yaml.safe_load(DAILY_WORKFLOW_PATH.read_text(encoding="utf-8"))
    steps = wf["jobs"]["daily-liveops-report"]["steps"]
    agent_step = next(s for s in steps if s.get("name") == "Run Daily LiveOps Report Agent")
    env = agent_step["env"]
    assert env["ALERT_WEBHOOK_URL"] == "${{ secrets.ALERT_WEBHOOK_URL }}"
    assert env["ALERT_CHANNEL"] == "${{ vars.ALERT_CHANNEL || 'slack' }}"


@pytest.mark.parametrize(
    "malformed_url",
    [
        "https://[bad/SECRET_TOKEN_123",
        "https://foo]/SECRET_TOKEN_123",
        "https://[::1/SECRET_TOKEN_123",
    ],
)
def test_malformed_ipv6_urls_degrade_safely_without_raising_or_leaking(
    malformed_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify malformed bracketed URLs never crash urlsplit or leak secret tokens."""
    with pytest.raises(ValueError, match="malformed"):
        validate_webhook_url(malformed_url, resolve_dns=False)

    redacted = notifier._redact_secret_url(
        f"Failure calling {malformed_url} (token SECRET_TOKEN_123)",
        malformed_url,
    )
    assert "SECRET_TOKEN_123" not in redacted
    assert malformed_url not in redacted

    res_alert = send_liveops_alert(
        _make_summary(),
        webhook_url=malformed_url,
        channel="slack",
    )
    err_alert = capsys.readouterr().err
    assert res_alert.sent is False
    assert res_alert.skipped is False
    assert res_alert.reason == "invalid_webhook_url"
    assert "SECRET_TOKEN_123" not in res_alert.reason
    assert "SECRET_TOKEN_123" not in err_alert
    assert malformed_url not in err_alert

    res_daily = notify_daily_report(
        game_id="chrono_quest",
        display_name="Chrono Quest",
        report_date_jst="2026-12-08",
        freshness={"status": "CRITICAL", "summary": "Empty KPI table"},
        anomalies={"status": "OK", "alerts": []},
        report_text="# Critical Alert\nKPI missing.",
        webhook_url=malformed_url,
        channel="slack",
    )
    err_daily = capsys.readouterr().err
    assert res_daily.sent is False
    assert res_daily.skipped is False
    assert res_daily.reason == "invalid_webhook_url"
    assert "SECRET_TOKEN_123" not in res_daily.reason
    assert "SECRET_TOKEN_123" not in err_daily
    assert malformed_url not in err_daily


@pytest.mark.parametrize("channel", ["slack", "discord", "teams", "generic"])
def test_build_daily_alert_summary_masks_pii_crossing_truncation_boundaries(
    channel: str,
) -> None:
    """Verify PII straddling char 160/180 truncation boundaries is masked before slicing."""
    freshness_prefix = "F" * 172
    alert_prefix = "A" * 172
    drilldown_prefix = "D" * 152

    boundary_email = "boundary.vip@example.com"
    boundary_phone_jp = "090-1234-5678"
    boundary_phone_cn = "13812345678"

    summary = build_daily_alert_summary(
        game_id="chrono_quest",
        display_name="Chrono Quest",
        report_date_jst="2026-12-08",
        freshness={
            "status": "WARNING",
            "summary": f"{freshness_prefix}{boundary_email} trailing text",
        },
        anomalies={
            "status": "WARNING",
            "alerts": [f"{alert_prefix}{boundary_phone_jp} trailing text"],
        },
        report_text="# Daily Report\nDAU dipped on STG_12.",
        drilldown=DrilldownResult(
            needs_drilldown=True,
            reason=f"{drilldown_prefix}{boundary_phone_cn} trailing text",
            executed=True,
        ),
    )

    payload = build_webhook_payload(summary, channel=channel)
    serialized = json.dumps(payload, ensure_ascii=False)

    forbidden_fragments = (
        boundary_email,
        "boundary.vip",
        "@example",
        "example.com",
        boundary_phone_jp,
        "090-1234",
        "1234-5678",
        boundary_phone_cn,
        "13812345",
        "345678",
    )
    for fragment in forbidden_fragments:
        assert fragment not in serialized, (
            f"Boundary PII fragment {fragment!r} leaked in {channel} payload: {serialized}"
        )
