"""Multi-channel LiveOps alert notification engine with SSRF protection and PII masking."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

try:
    from ai_demo.security_guardrails import mask_pii_data
except ImportError:
    from security_guardrails import mask_pii_data

SUPPORTED_CHANNELS: tuple[str, ...] = ("slack", "discord", "teams", "generic")
VALID_SEVERITIES: tuple[str, ...] = ("OK", "WARNING", "CRITICAL")

DISCORD_SEVERITY_COLORS: dict[str, int] = {
    "OK": 0x2ECC71,
    "WARNING": 0xE67E22,
    "CRITICAL": 0xE74C3C,
}

_FORBIDDEN_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "metadata.google.internal",
        "metadata.goog",
    }
)
_FORBIDDEN_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
)
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_HORIZONTAL_RULE_RE = re.compile(r"^(?:[-*_]\s*){3,}$|^={3,}$")
_LEADING_MD_PREFIX_RE = re.compile(r"^(?:[#>]+|\s|[-*+](?=\s))+")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？])|(?<=[.!?])(?=\s|$)")
_WHITESPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class AlertSummary:
    """Normalized LiveOps alert summary payload prior to channel formatting."""

    game_id: str
    display_name: str
    report_date_jst: str
    severity: str
    freshness_status: str
    anomaly_status: str
    headline: str
    highlights: tuple[str, ...] = ()
    report_url: str = ""


@dataclass(frozen=True)
class NotificationResult:
    """Outcome of a single outbound LiveOps alert dispatch attempt."""

    sent: bool
    skipped: bool = False
    channel: str = ""
    status_code: int | None = None
    reason: str = ""
    masked_pii_count: int = 0


class _NoRedirectError(urllib.error.HTTPError):
    """Raised when a webhook endpoint responds with an HTTP 3xx redirect."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP 3xx redirects so SSRF / HTTPS checks cannot be bypassed."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        del req, msg, newurl
        raise _NoRedirectError(
            url="[REDACTED_WEBHOOK_URL]",
            code=code,
            msg=f"HTTP redirect ({code}) blocked for webhook security.",
            hdrs=headers,
            fp=fp,
        )


def derive_alert_severity(
    freshness: dict[str, Any] | None,
    anomalies: dict[str, Any] | None,
) -> str:
    """Derive overall alert severity from freshness gate and BigQuery anomaly statuses."""
    statuses = {
        str((freshness or {}).get("status") or "").strip().upper(),
        str((anomalies or {}).get("status") or "").strip().upper(),
    }
    if "CRITICAL" in statuses:
        return "CRITICAL"
    if "WARNING" in statuses:
        return "WARNING"
    return "OK"


def extract_report_headline(report_text: str, max_len: int = 220) -> str:
    """Extract, clean, mask, and truncate the first summary sentence from Markdown."""
    if not report_text or max_len <= 0:
        return ""

    without_comments = _HTML_COMMENT_RE.sub("", report_text)
    candidate = ""
    for raw_line in without_comments.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if _HORIZONTAL_RULE_RE.match(stripped):
            continue
        if stripped.startswith("```"):
            continue

        cleaned = _LEADING_MD_PREFIX_RE.sub("", stripped)
        cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
        cleaned = cleaned.replace("**", "").replace("__", "").replace("`", "")
        cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
        if cleaned:
            candidate = cleaned
            break

    if not candidate:
        return ""

    # Mask PII before sentence splitting and truncation so partial tokens cannot leak.
    masked_candidate, _ = mask_pii_data(candidate)
    first_sentence = _SENTENCE_SPLIT_RE.split(masked_candidate, maxsplit=1)[0].strip()
    headline = first_sentence or masked_candidate

    if len(headline) > max_len:
        if max_len <= 3:
            headline = headline[:max_len]
        else:
            headline = headline[: max_len - 3].rstrip() + "..."

    final_headline, _ = mask_pii_data(headline)
    return final_headline


def _ensure_public_ip(raw_ip: str) -> None:
    """Raise ValueError unless raw_ip represents a globally routable public IP address."""
    if "%" in raw_ip:
        raise ValueError("Webhook host resolved to a scoped non-public IP address.")
    ip_obj = ipaddress.ip_address(raw_ip)
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        _ensure_public_ip(str(ip_obj.ipv4_mapped))
        return
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    ):
        raise ValueError("Webhook target IP address must be a public IP address.")


def validate_webhook_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate an outbound HTTPS webhook URL against SSRF and unsafe URL schemes."""
    if not isinstance(url, str):
        raise ValueError("Webhook URL must be a string.")
    candidate = url.strip()
    if not candidate:
        raise ValueError("Webhook URL must not be empty.")
    if any(ch.isspace() for ch in candidate):
        raise ValueError("Webhook URL must not contain whitespace.")

    try:
        parsed = urllib.parse.urlsplit(candidate)
    except ValueError as exc:
        raise ValueError("Webhook URL is malformed.") from exc
    if parsed.scheme.lower() != "https":
        raise ValueError("Webhook URL must use the https:// scheme.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Webhook URL must not contain embedded credentials.")

    raw_hostname = parsed.hostname
    if not raw_hostname:
        raise ValueError("Webhook URL must include a valid hostname.")

    hostname = raw_hostname.strip().rstrip(".").lower()
    if not hostname:
        raise ValueError("Webhook URL must include a valid hostname.")
    if "%" in hostname:
        raise ValueError("Webhook hostname must not contain a scoped IPv6 zone identifier.")

    try:
        port = 443 if parsed.port is None else parsed.port
    except ValueError as exc:
        raise ValueError("Webhook URL contains an invalid port.") from exc
    if port <= 0 or port > 65535:
        raise ValueError("Webhook URL contains an out-of-range port.")

    if hostname in _FORBIDDEN_HOSTNAMES or hostname.endswith(_FORBIDDEN_HOST_SUFFIXES):
        raise ValueError("Webhook hostname points to a forbidden local or internal domain.")

    is_ip_literal = False
    try:
        _ensure_public_ip(hostname)
        is_ip_literal = True
    except ValueError as exc:
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            is_ip_literal = False
        else:
            raise exc

    if resolve_dns:
        try:
            addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ValueError("Webhook hostname DNS resolution failed.") from exc
        if not addr_infos:
            raise ValueError("Webhook hostname DNS resolution returned no addresses.")
        for info in addr_infos:
            sockaddr = info[4]
            if not sockaddr:
                raise ValueError("Webhook hostname DNS resolution returned an invalid entry.")
            _ensure_public_ip(str(sockaddr[0]))
    elif not is_ip_literal and "." not in hostname:
        raise ValueError("Webhook hostname must be a fully qualified domain name.")

    return candidate


def _mask_summary(summary: AlertSummary) -> tuple[AlertSummary, int]:
    """Mask PII across every textual field in an AlertSummary."""
    total_masked = 0

    def _mask(value: str) -> str:
        nonlocal total_masked
        masked, count = mask_pii_data(str(value or ""))
        total_masked += count
        return masked

    masked_highlights = tuple(_mask(item) for item in summary.highlights)
    masked_summary = AlertSummary(
        game_id=_mask(summary.game_id),
        display_name=_mask(summary.display_name),
        report_date_jst=_mask(summary.report_date_jst),
        severity=summary.severity,
        freshness_status=_mask(summary.freshness_status),
        anomaly_status=_mask(summary.anomaly_status),
        headline=_mask(summary.headline),
        highlights=masked_highlights,
        report_url=_mask(summary.report_url).strip(),
    )
    return masked_summary, total_masked


def _build_webhook_payload_with_count(
    summary: AlertSummary,
    channel: str = "slack",
) -> tuple[dict[str, Any], int]:
    """Validate inputs, mask all PII fields, and build a channel-specific webhook payload."""
    normalized_channel = (channel or "").strip().lower()
    if normalized_channel not in SUPPORTED_CHANNELS:
        raise ValueError(
            f"Unsupported alert channel {channel!r}. Expected one of {SUPPORTED_CHANNELS}."
        )

    normalized_severity = (summary.severity or "").strip().upper()
    if normalized_severity not in VALID_SEVERITIES:
        raise ValueError(
            f"Invalid alert severity {summary.severity!r}. Expected one of {VALID_SEVERITIES}."
        )

    masked, masked_count = _mask_summary(summary)
    headline_text = masked.headline or "No summary headline available."

    if normalized_channel == "slack":
        header_text = (
            f"[{normalized_severity}] {masked.display_name} "
            f"LiveOps Alert ({masked.report_date_jst})"
        )[:150]
        blocks: list[dict[str, Any]] = [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": header_text, "emoji": True},
            },
            {
                "type": "section",
                "fields": [
                    {
                        "type": "mrkdwn",
                        "text": f"*Game:*\n{masked.display_name} (`{masked.game_id}`)",
                    },
                    {"type": "mrkdwn", "text": f"*Severity:*\n`{normalized_severity}`"},
                    {"type": "mrkdwn", "text": f"*Freshness:*\n`{masked.freshness_status}`"},
                    {"type": "mrkdwn", "text": f"*BQ Anomalies:*\n`{masked.anomaly_status}`"},
                    {
                        "type": "mrkdwn",
                        "text": f"*Report Date (JST):*\n{masked.report_date_jst}",
                    },
                ],
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Summary:*\n{headline_text}"},
            },
        ]
        if masked.highlights:
            bullet_lines = "\n".join(f"• {item}" for item in masked.highlights)
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"*Highlights:*\n{bullet_lines}"},
                }
            )
        if masked.report_url:
            blocks.append(
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "View Workflow Run"},
                            "url": masked.report_url,
                        }
                    ],
                }
            )
        fallback_text = (
            f"[{normalized_severity}] {masked.display_name} ({masked.game_id}) "
            f"LiveOps Daily Alert ({masked.report_date_jst}): {headline_text}"
        )
        return {"text": fallback_text, "blocks": blocks}, masked_count

    if normalized_channel == "discord":
        fields: list[dict[str, Any]] = [
            {
                "name": "Game",
                "value": f"{masked.display_name} ({masked.game_id})",
                "inline": True,
            },
            {"name": "Severity", "value": normalized_severity, "inline": True},
            {"name": "Report Date (JST)", "value": masked.report_date_jst, "inline": True},
            {"name": "Data Freshness", "value": masked.freshness_status, "inline": True},
            {"name": "BigQuery Anomalies", "value": masked.anomaly_status, "inline": True},
        ]
        if masked.highlights:
            fields.append(
                {
                    "name": "Highlights",
                    "value": "\n".join(f"- {item}" for item in masked.highlights),
                    "inline": False,
                }
            )
        if masked.report_url:
            fields.append({"name": "Report URL", "value": masked.report_url, "inline": False})

        embed: dict[str, Any] = {
            "title": (
                f"[{normalized_severity}] {masked.display_name} "
                f"LiveOps Alert ({masked.report_date_jst})"
            ),
            "description": headline_text,
            "color": DISCORD_SEVERITY_COLORS[normalized_severity],
            "fields": fields,
            "footer": {"text": f"LiveOps Agent | {masked.game_id} | {masked.report_date_jst}"},
        }
        if masked.report_url:
            embed["url"] = masked.report_url

        return {
            "content": (
                f"[{normalized_severity}] {masked.display_name} ({masked.game_id}) "
                f"LiveOps Daily Alert — {masked.report_date_jst}"
            ),
            "embeds": [embed],
        }, masked_count

    if normalized_channel == "teams":
        body: list[dict[str, Any]] = [
            {
                "type": "TextBlock",
                "size": "Large",
                "weight": "Bolder",
                "text": (
                    f"[{normalized_severity}] {masked.display_name} "
                    f"LiveOps Alert ({masked.report_date_jst})"
                ),
                "wrap": True,
            },
            {
                "type": "FactSet",
                "facts": [
                    {"title": "Game", "value": f"{masked.display_name} ({masked.game_id})"},
                    {"title": "Severity", "value": normalized_severity},
                    {"title": "Freshness", "value": masked.freshness_status},
                    {"title": "BQ Anomalies", "value": masked.anomaly_status},
                    {"title": "Report Date (JST)", "value": masked.report_date_jst},
                ],
            },
            {
                "type": "TextBlock",
                "text": headline_text,
                "wrap": True,
            },
        ]
        if masked.highlights:
            body.append(
                {
                    "type": "TextBlock",
                    "text": "\n".join(f"- {item}" for item in masked.highlights),
                    "wrap": True,
                }
            )
        card_content: dict[str, Any] = {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard",
            "version": "1.4",
            "body": body,
        }
        if masked.report_url:
            card_content["actions"] = [
                {
                    "type": "Action.OpenUrl",
                    "title": "View Workflow Run",
                    "url": masked.report_url,
                }
            ]
        return {
            "type": "message",
            "attachments": [
                {
                    "contentType": "application/vnd.microsoft.card.adaptive",
                    "contentUrl": None,
                    "content": card_content,
                }
            ],
        }, masked_count

    return {
        "schema_version": "1.0",
        "game_id": masked.game_id,
        "display_name": masked.display_name,
        "report_date_jst": masked.report_date_jst,
        "severity": normalized_severity,
        "freshness_status": masked.freshness_status,
        "anomaly_status": masked.anomaly_status,
        "headline": headline_text,
        "highlights": list(masked.highlights),
        "report_url": masked.report_url,
    }, masked_count


def build_webhook_payload(
    summary: AlertSummary,
    channel: str = "slack",
) -> dict[str, Any]:
    """Build a PII-masked, channel-formatted JSON payload for outbound webhook delivery."""
    payload, _ = _build_webhook_payload_with_count(summary, channel=channel)
    return payload


def _redact_secret_url(text: str, webhook_url: str) -> str:
    """Scrub webhook URLs, tokens, credentials, and PII from diagnostic log text."""
    if not text:
        return text

    sanitized = text
    if webhook_url:
        sanitized = sanitized.replace(webhook_url, "[REDACTED_WEBHOOK_URL]")
        try:
            parsed = urllib.parse.urlsplit(webhook_url)
        except ValueError:
            for token in re.split(r"(?::\/\/|[/?#@&=\[\]:\s]+)", webhook_url):
                if len(token) >= 4 and token.lower() not in {"http", "https"}:
                    sanitized = re.sub(
                        rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])",
                        "[REDACTED_TOKEN]",
                        sanitized,
                    )
        else:
            for secret_part in (parsed.password, parsed.username):
                if secret_part and len(secret_part) >= 2:
                    sanitized = sanitized.replace(secret_part, "[REDACTED]")
            if parsed.query and len(parsed.query) >= 2:
                sanitized = sanitized.replace(parsed.query, "[REDACTED_QUERY]")
            for _, q_val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
                if len(q_val) >= 4:
                    sanitized = sanitized.replace(q_val, "[REDACTED_TOKEN]")
            if parsed.path and len(parsed.path) > 1:
                sanitized = sanitized.replace(parsed.path, "/[REDACTED_PATH]")
                for segment in parsed.path.split("/"):
                    if len(segment) >= 4:
                        sanitized = re.sub(
                            rf"(?<![A-Za-z0-9]){re.escape(segment)}(?![A-Za-z0-9])",
                            "[REDACTED_TOKEN]",
                            sanitized,
                        )

    masked, _ = mask_pii_data(sanitized)
    return masked


def send_liveops_alert(
    summary: AlertSummary,
    webhook_url: str | None = None,
    channel: str | None = None,
    timeout_seconds: float = 10.0,
) -> NotificationResult:
    """Send a LiveOps alert payload to a validated HTTPS webhook without raising."""
    raw_channel = channel if channel is not None else os.environ.get("ALERT_CHANNEL", "")
    resolved_channel = raw_channel.strip().lower() or "slack"
    raw_url = webhook_url if webhook_url is not None else os.environ.get("ALERT_WEBHOOK_URL", "")
    resolved_url = raw_url.strip()

    if not resolved_url:
        return NotificationResult(
            sent=False,
            skipped=True,
            channel=resolved_channel,
            reason="webhook_not_configured",
        )

    if resolved_channel not in SUPPORTED_CHANNELS:
        print(
            "[Notifier Warning] Unsupported alert channel configured; skipping webhook delivery.",
            file=sys.stderr,
        )
        return NotificationResult(
            sent=False,
            skipped=False,
            channel=resolved_channel,
            reason="unsupported_channel",
        )

    masked_pii_count = 0
    try:
        payload, masked_pii_count = _build_webhook_payload_with_count(
            summary,
            channel=resolved_channel,
        )
    except ValueError as exc:
        safe_err = _redact_secret_url(str(exc), resolved_url)
        print(
            f"[Notifier Warning] Invalid alert summary (channel={resolved_channel}): {safe_err}",
            file=sys.stderr,
        )
        return NotificationResult(
            sent=False,
            skipped=False,
            channel=resolved_channel,
            reason="invalid_alert_summary",
            masked_pii_count=masked_pii_count,
        )

    try:
        validated_url = validate_webhook_url(resolved_url, resolve_dns=True)
    except ValueError as exc:
        safe_err = _redact_secret_url(str(exc), resolved_url)
        print(
            f"[Notifier Warning] Rejected webhook URL (channel={resolved_channel}): {safe_err}",
            file=sys.stderr,
        )
        return NotificationResult(
            sent=False,
            skipped=False,
            channel=resolved_channel,
            reason="invalid_webhook_url",
            masked_pii_count=masked_pii_count,
        )

    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or timeout_seconds <= 0
    ):
        print(
            f"[Notifier Warning] Invalid timeout_seconds for channel={resolved_channel}.",
            file=sys.stderr,
        )
        return NotificationResult(
            sent=False,
            skipped=False,
            channel=resolved_channel,
            reason="invalid_timeout",
            masked_pii_count=masked_pii_count,
        )

    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        validated_url,
        data=body_bytes,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "liveops-agent-notifier/1.0",
        },
        method="POST",
    )
    opener = urllib.request.build_opener(_NoRedirectHandler())

    try:
        with opener.open(request, timeout=float(timeout_seconds)) as response:
            raw_status = getattr(response, "status", None)
            if raw_status is None and hasattr(response, "getcode"):
                raw_status = response.getcode()
            status_code = int(raw_status) if raw_status is not None else 200
            if 300 <= status_code < 400:
                print(
                    f"[Notifier Warning] Redirect ({status_code}) blocked for "
                    f"channel={resolved_channel}.",
                    file=sys.stderr,
                )
                return NotificationResult(
                    sent=False,
                    skipped=False,
                    channel=resolved_channel,
                    status_code=status_code,
                    reason="redirect_blocked",
                    masked_pii_count=masked_pii_count,
                )
            if status_code >= 400:
                print(
                    f"[Notifier Warning] Webhook returned HTTP {status_code} "
                    f"(channel={resolved_channel}).",
                    file=sys.stderr,
                )
                return NotificationResult(
                    sent=False,
                    skipped=False,
                    channel=resolved_channel,
                    status_code=status_code,
                    reason=f"http_error_{status_code}",
                    masked_pii_count=masked_pii_count,
                )
            response.read()
            return NotificationResult(
                sent=True,
                skipped=False,
                channel=resolved_channel,
                status_code=status_code,
                reason="ok",
                masked_pii_count=masked_pii_count,
            )
    except _NoRedirectError as exc:
        if getattr(exc, "fp", None) is not None:
            exc.fp.close()
        print(
            f"[Notifier Warning] Redirect ({exc.code}) blocked for channel={resolved_channel}.",
            file=sys.stderr,
        )
        return NotificationResult(
            sent=False,
            skipped=False,
            channel=resolved_channel,
            status_code=exc.code,
            reason="redirect_blocked",
            masked_pii_count=masked_pii_count,
        )
    except urllib.error.HTTPError as exc:
        if getattr(exc, "fp", None) is not None:
            exc.fp.close()
        if 300 <= exc.code < 400:
            reason = "redirect_blocked"
        else:
            reason = f"http_error_{exc.code}"
        print(
            f"[Notifier Warning] Webhook HTTP failure (channel={resolved_channel}, "
            f"status={exc.code}, reason={reason}).",
            file=sys.stderr,
        )
        return NotificationResult(
            sent=False,
            skipped=False,
            channel=resolved_channel,
            status_code=exc.code,
            reason=reason,
            masked_pii_count=masked_pii_count,
        )
    except TimeoutError:
        print(
            f"[Notifier Warning] Webhook request timed out after {timeout_seconds}s "
            f"(channel={resolved_channel}).",
            file=sys.stderr,
        )
        return NotificationResult(
            sent=False,
            skipped=False,
            channel=resolved_channel,
            reason="request_timeout",
            masked_pii_count=masked_pii_count,
        )
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            reason = "request_timeout"
        else:
            reason = "network_error"
        safe_detail = _redact_secret_url(str(exc.reason), resolved_url)
        print(
            f"[Notifier Warning] Webhook request failed (channel={resolved_channel}, "
            f"reason={reason}): {safe_detail}",
            file=sys.stderr,
        )
        return NotificationResult(
            sent=False,
            skipped=False,
            channel=resolved_channel,
            reason=reason,
            masked_pii_count=masked_pii_count,
        )
    except Exception as exc:
        safe_detail = _redact_secret_url(str(exc), resolved_url)
        print(
            f"[Notifier Warning] Unexpected webhook error (channel={resolved_channel}): "
            f"{safe_detail}",
            file=sys.stderr,
        )
        return NotificationResult(
            sent=False,
            skipped=False,
            channel=resolved_channel,
            reason="unexpected_error",
            masked_pii_count=masked_pii_count,
        )


__all__ = [
    "AlertSummary",
    "DISCORD_SEVERITY_COLORS",
    "NotificationResult",
    "SUPPORTED_CHANNELS",
    "VALID_SEVERITIES",
    "build_webhook_payload",
    "derive_alert_severity",
    "extract_report_headline",
    "send_liveops_alert",
    "validate_webhook_url",
]
