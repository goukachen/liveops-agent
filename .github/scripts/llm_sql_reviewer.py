"""Automated LLM SQL governance reviewer (Gemini / DeepSeek) for GitHub Actions PRs."""

from __future__ import annotations

import os
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path

from google import genai
from openai import OpenAI

DEFAULT_PROVIDER = "gemini"
SUPPORTED_PROVIDERS: tuple[str, ...] = ("gemini", "deepseek")
# Note: gemini-2.5-flash is deprecated; use gemini-4-hydrogen as the current Gemini default
# while honoring explicit GEMINI_MODEL overrides when provided.
DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BASE_DELAY_SEC = 2.0
MAX_DIFF_CHARS = 25_000
SKIP_REVIEW_MESSAGE = "No SQL or YAML changes detected. Skipping LLM SQL Governance Review."

_TRANSIENT_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_TRANSIENT_STATUS_CODE_RE = re.compile(r"\b(?:429|500|502|503|504)\b")
_TRANSIENT_ERROR_TOKENS: tuple[str, ...] = (
    "UNAVAILABLE",
    "RESOURCE_EXHAUSTED",
    "HIGH DEMAND",
    "OVERLOADED",
    "RATE LIMIT",
    "RATE_LIMIT",
    "TOO MANY REQUESTS",
    "TIMED OUT",
    "TIMEOUT",
    "DEADLINE_EXCEEDED",
    "BAD GATEWAY",
    "GATEWAY TIMEOUT",
    "SERVICE UNAVAILABLE",
    "TRY AGAIN",
)

_PROVIDER_DISPLAY_NAMES: dict[str, str] = {
    "gemini": "Gemini",
    "deepseek": "DeepSeek",
}
_PROVIDER_ENV_KEYS: dict[str, str] = {
    "gemini": "GEMINI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
}
_FALLBACK_PROVIDERS: dict[str, str] = {
    "gemini": "deepseek",
    "deepseek": "gemini",
}


def build_review_prompt(agents_md: str, diff_content: str) -> str:
    """Build the governance review prompt from AGENTS.md and the PR SQL/YAML diff."""
    return f"""
你是一位资深 Google Cloud 数据架构师。请严格对照以下项目治理规范（AGENTS.md），
审查本次 Pull Request 中的 dbt SQL/YAML 变更。

### 项目治理规范 (AGENTS.md)
{agents_md}

### 本次 PR 代码变更 (Git Diff)
```diff
{diff_content[:MAX_DIFF_CHARS]}
```

请按以下结构输出简洁、可执行的中文审查意见（Markdown 格式）：
1. **总体结论**：`PASS` / `WARNING` / `BLOCK`
2. **合规性检查**：
   - 命名规范（`snake_case`、`*_at_jst`、禁止 `SELECT *`）
   - 数据质量门禁（主键 `unique`/`not_null`、枚举 `accepted_values`）
   - Mart 层日英双语 `description`（面向 AI/Text-to-SQL）
   - 安全与隐私合规（无硬编码 Project ID / 密钥、`mart_ai_*` 无 PII 暴露）
3. **具体修改建议**：如有问题请给出具体文件路径与修改建议；若仅包含注释或完全合规，请简明说明原因。
""".strip()


def resolve_provider(raw_provider: str | None = None) -> str:
    """Resolve and validate LLM_PROVIDER (case-insensitive, defaults to gemini)."""
    value = raw_provider if raw_provider is not None else os.environ.get("LLM_PROVIDER", "")
    provider = value.strip().lower() or DEFAULT_PROVIDER
    if provider not in SUPPORTED_PROVIDERS:
        supported = ", ".join(SUPPORTED_PROVIDERS)
        raise ValueError(f"Unsupported LLM_PROVIDER '{provider}'. Expected one of: {supported}.")
    return provider


def call_gemini(
    prompt: str,
    api_key: str,
    model_name: str | None = None,
) -> str:
    """Invoke Gemini API via google-genai SDK and return non-empty Markdown review text."""
    resolved_model = (
        model_name if model_name is not None else os.environ.get("GEMINI_MODEL", "")
    ).strip() or DEFAULT_GEMINI_MODEL

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=resolved_model,
        contents=prompt,
    )
    review_text = (getattr(response, "text", None) or "").strip()
    if not review_text:
        raise RuntimeError("Gemini API returned an empty review response.")
    return review_text


def call_deepseek(
    prompt: str,
    api_key: str,
    base_url: str | None = None,
    model_name: str | None = None,
) -> str:
    """Invoke DeepSeek API via OpenAI SDK and return non-empty Markdown review text."""
    resolved_base_url = (
        base_url if base_url is not None else os.environ.get("DEEPSEEK_BASE_URL", "")
    ).strip() or DEFAULT_DEEPSEEK_BASE_URL
    resolved_model = (
        model_name if model_name is not None else os.environ.get("DEEPSEEK_MODEL", "")
    ).strip() or DEFAULT_DEEPSEEK_MODEL

    client = OpenAI(base_url=resolved_base_url, api_key=api_key)
    response = client.chat.completions.create(
        model=resolved_model,
        messages=[{"role": "user", "content": prompt}],
    )
    if isinstance(response, str) or not getattr(response, "choices", None):
        raise RuntimeError(f"Unexpected response from DeepSeek API: {response!r}")

    review_text = (response.choices[0].message.content or "").strip()
    if not review_text:
        raise RuntimeError("DeepSeek API returned an empty review response.")
    return review_text


def _is_single_transient_error(exc: BaseException) -> bool:
    """Check whether a single exception instance represents a transient LLM error."""
    if isinstance(exc, TimeoutError):
        return True
    if any("timeout" in cls.__name__.lower() for cls in type(exc).__mro__):
        return True

    for attr in ("code", "status_code"):
        raw_code = getattr(exc, attr, None)
        if isinstance(raw_code, int) and raw_code in _TRANSIENT_STATUS_CODES:
            return True
        if isinstance(raw_code, str) and raw_code.strip().isdigit():
            if int(raw_code.strip()) in _TRANSIENT_STATUS_CODES:
                return True

    raw_status = getattr(exc, "status", None)
    if isinstance(raw_status, str) and raw_status.strip().upper() in _TRANSIENT_ERROR_TOKENS:
        return True

    err_upper = str(exc).upper()
    if _TRANSIENT_STATUS_CODE_RE.search(err_upper):
        return True
    return any(token in err_upper for token in _TRANSIENT_ERROR_TOKENS)


def is_transient_llm_error(exc: Exception) -> bool:
    """Return True for transient service-unavailable, rate-limit, or timeout errors."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if _is_single_transient_error(current):
            return True
        current = current.__cause__
    return False


def call_with_retry(
    fn: Callable[[], str],
    *,
    provider_label: str,
    max_retries: int | None = None,
    base_delay_sec: float | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> str:
    """Invoke fn with exponential backoff retries when encountering transient LLM errors."""
    retries = max(0, DEFAULT_MAX_RETRIES if max_retries is None else max_retries)
    base_delay = DEFAULT_RETRY_BASE_DELAY_SEC if base_delay_sec is None else base_delay_sec
    resolved_sleep = time.sleep if sleep_fn is None else sleep_fn

    for attempt in range(retries + 1):
        try:
            return fn()
        except Exception as exc:
            if attempt >= retries or not is_transient_llm_error(exc):
                raise
            delay = base_delay * (2**attempt)
            print(
                f"Warning: {provider_label} transient error ({exc}); "
                f"retrying in {delay:.1f}s (retry {attempt + 1}/{retries})...",
                file=sys.stderr,
            )
            resolved_sleep(delay)

    raise AssertionError("Unreachable")  # pragma: no cover


def _invoke_provider(provider: str, prompt: str, api_key: str) -> str:
    """Dispatch a review prompt to the requested LLM provider."""
    if provider == "gemini":
        return call_gemini(prompt, api_key=api_key)
    return call_deepseek(prompt, api_key=api_key)


def main(sleep_fn: Callable[[float], None] | None = None) -> None:
    """Read PR SQL/YAML diff, invoke configured LLM review, and write review_comment.md."""
    diff_path = Path("pr_diff.txt")
    if not diff_path.exists():
        print(SKIP_REVIEW_MESSAGE)
        return

    diff_content = diff_path.read_text(encoding="utf-8")
    if not diff_content.strip():
        print(SKIP_REVIEW_MESSAGE)
        return

    try:
        provider = resolve_provider()
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    agents_path = Path("AGENTS.md")
    agents_md = agents_path.read_text(encoding="utf-8") if agents_path.exists() else ""
    prompt = build_review_prompt(agents_md, diff_content)

    primary_env_key = _PROVIDER_ENV_KEYS[provider]
    primary_api_key = os.environ.get(primary_env_key, "").strip()
    if not primary_api_key:
        print(f"Error: {primary_env_key} environment variable is not set.", file=sys.stderr)
        sys.exit(1)

    primary_label = _PROVIDER_DISPLAY_NAMES[provider]
    active_provider = provider
    try:
        review_text = call_with_retry(
            lambda: _invoke_provider(provider, prompt, primary_api_key),
            provider_label=primary_label,
            sleep_fn=sleep_fn,
        )
    except Exception as primary_exc:
        fallback_provider = _FALLBACK_PROVIDERS[provider]
        fallback_env_key = _PROVIDER_ENV_KEYS[fallback_provider]
        fallback_api_key = os.environ.get(fallback_env_key, "").strip()

        if not is_transient_llm_error(primary_exc) or not fallback_api_key:
            print(f"Error: {primary_exc}", file=sys.stderr)
            sys.exit(1)

        fallback_label = _PROVIDER_DISPLAY_NAMES[fallback_provider]
        print(
            f"Warning: {primary_label} failed after retries with transient error "
            f"({primary_exc}). Falling back to {fallback_label}...",
            file=sys.stderr,
        )
        try:
            review_text = call_with_retry(
                lambda: _invoke_provider(fallback_provider, prompt, fallback_api_key),
                provider_label=fallback_label,
                sleep_fn=sleep_fn,
            )
            active_provider = fallback_provider
        except Exception as fallback_exc:
            print(
                f"Error: {primary_label} failed ({primary_exc}); "
                f"fallback {fallback_label} also failed ({fallback_exc}).",
                file=sys.stderr,
            )
            sys.exit(1)

    provider_label = _PROVIDER_DISPLAY_NAMES[active_provider]
    comment_body = f"## 🤖 LLM SQL Governance Review ({provider_label})\n\n{review_text}\n"
    Path("review_comment.md").write_text(comment_body, encoding="utf-8")
    print(f"Generated review_comment.md using provider '{provider_label}'.")


if __name__ == "__main__":
    main()
