"""Autonomous session memory distiller with anti-hallucination and PII gates."""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path
from typing import Any

if __package__:
    from . import text_to_sql_demo
    from .memory_store import MEMORY_CATEGORIES
    from .security_guardrails import mask_pii_data
else:
    _MODULE_DIR = Path(__file__).resolve().parent
    if str(_MODULE_DIR) not in sys.path:
        sys.path.insert(0, str(_MODULE_DIR))
    import text_to_sql_demo
    from memory_store import MEMORY_CATEGORIES
    from security_guardrails import mask_pii_data

DISTILL_CONFIDENCE_THRESHOLD = 0.80


def _format_masked_messages(messages: list[dict[str, Any]]) -> str:
    """Format conversation messages into a PII-masked transcript for distillation."""
    lines: list[str] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user").strip().lower() or "user"
        raw_content = str(msg.get("content") or "").strip()
        if not raw_content:
            continue
        masked_content, _ = mask_pii_data(raw_content)
        lines.append(f"[{role}]: {masked_content}")
    return "\n\n".join(lines)


def build_distillation_prompt(
    messages: list[dict[str, Any]],
    existing_memory_index: str = "",
) -> str:
    """Build the anti-hallucination prompt to extract durable cross-session memories."""
    transcript = _format_masked_messages(messages)
    masked_index, _ = mask_pii_data((existing_memory_index or "").strip())
    index_block = masked_index if masked_index else "(none)"
    allowed_categories = ", ".join(MEMORY_CATEGORIES)

    return f"""You are a rigorous Memory Governance Analyst for the Chrono Quest LiveOps assistant.
Review the conversation transcript below and extract ONLY durable, cross-session knowledge
worth remembering for future conversations.

### Allowed Categories (`category`)
1. `definitions`: Confirmed business metric formulas, JST/currency conventions, table semantics,
   or domain terminology.
2. `preferences`: Persistent operator/team reporting style, language, KPI focus,
   or formatting preferences.
3. `workflows`: Repeatable investigation steps, operational SOPs, query patterns, or triage recipes.
4. `insights`: Verified, structural product/player patterns or recurring root causes backed by
   concrete session evidence.

### Strict Anti-Hallucination & Governance Rules
1. **Durable Knowledge Only**: NEVER store transient daily/weekly metrics or one-off numbers
   (for example: "昨日の売上は31万円" / "yesterday's revenue was 310,000 JPY" /
   "today's DAU was 4,200"). Only distill rules, definitions, workflows, preferences, or
   structural findings that remain valid across future sessions.
2. **Replace & Supersede**: Check the Existing Memory Index below. If a newly confirmed fact
   updates, refines, or contradicts an existing entry, you MUST set `"supersedes_id"` to that
   existing entry's `memory_id` (e.g. `"mem_..."`); otherwise set `"supersedes_id": null`.
3. **Verifiable Evidence & Zero PII**: Every candidate MUST include `"evidence"` grounded directly
   in this transcript. Strictly NEVER include PII (emails, phone numbers, IP addresses, or
   personal names).
4. **High Precision**: If no durable knowledge exists in this conversation,
   return `{{"candidates": []}}`. Never force or fabricate memories.
5. **Output Language & Japanese Mobile Gaming Community Terminology (Japanese ONLY)**:
   - Regardless of the language used in the conversation transcript (Japanese, Chinese, or
     English), `"title"`, `"content"`, and `"evidence"` for EVERY candidate MUST be written
     strictly in natural, professional business Japanese (Japanese ONLY). Standard English
     technical/KPI identifiers (e.g., `DAU`, `ARPPU`, `LTV`, `SLA`, `user_id`,
     `fct_daily_kpi_summary`) may be kept where appropriate, but NEVER output Chinese sentences
     or Chinese gaming slang.
   - Follow authentic Japanese mobile gaming (ソシャゲ / モバイルゲーム運営) terminology such as
     「虚無期間」「イベントの谷間（凪期間）」「ガチャ更新の端境期」「課金モチベーション / 課金控え」
     「高難度ステージでの詰まり」「離脱防止施策 / リテンション対策」「スタミナ消費先・周回目標」.
   - Strictly NEVER use Chinese community expressions or literal kanji calques such as
     「長草期」「长草期」「氪金」「劝退」「白嫖」「欧皇」.
6. **Strict Output Format**: Output ONLY a single JSON object matching this exact schema:
{{
  "candidates": [
    {{
      "category": "{allowed_categories}",
      "title": "簡潔で分かりやすい日本語タイトル",
      "content": "今後のセッションでも再利用可能なルール・設定・手順・知見（日本語のみ）",
      "evidence": "会話ログから直接確認できる根拠・数値参照（日本語のみ）",
      "confidence": 0.88,
      "supersedes_id": null
    }}
  ]
}}

### Existing Memory Index
{index_block}

### Conversation Transcript (PII-Masked)
{transcript}
""".strip()


def _extract_json_payload(raw_text: str) -> Any:
    """Extract JSON payload defensively from raw or markdown-fenced LLM output."""
    cleaned = raw_text.strip()
    fence_match = re.search(
        r"```(?:json)?\s*\n?([\s\S]*?)\n?```",
        cleaned,
        re.IGNORECASE,
    )
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        obj_match = re.search(r"\{[\s\S]*\}", cleaned)
        if obj_match:
            return json.loads(obj_match.group(0))
        arr_match = re.search(r"\[[\s\S]*\]", cleaned)
        if arr_match:
            return json.loads(arr_match.group(0))
        raise


def parse_and_filter_candidates(
    raw_text: str,
    min_confidence: float = DISTILL_CONFIDENCE_THRESHOLD,
) -> list[dict[str, Any]]:
    """Parse distillation JSON and apply category, confidence, evidence, and PII gates."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        return []

    try:
        parsed = _extract_json_payload(raw_text)
    except (json.JSONDecodeError, ValueError) as exc:
        print(
            f"[Memory Distiller Warning] Failed to parse distillation JSON: {exc}",
            file=sys.stderr,
        )
        return []

    if isinstance(parsed, dict):
        raw_candidates = parsed.get("candidates")
    elif isinstance(parsed, list):
        raw_candidates = parsed
    else:
        return []

    if not isinstance(raw_candidates, list):
        return []

    filtered: list[dict[str, Any]] = []
    for item in raw_candidates:
        if not isinstance(item, dict):
            continue

        category = str(item.get("category") or "").strip()
        if category not in MEMORY_CATEGORIES:
            continue

        try:
            confidence = float(item.get("confidence", 0.0))
        except (TypeError, ValueError):
            continue
        if math.isnan(confidence) or math.isinf(confidence) or confidence < min_confidence:
            continue

        raw_title = str(item.get("title") or "").strip()
        raw_content = str(item.get("content") or "").strip()
        raw_evidence = str(item.get("evidence") or "").strip()
        if not raw_title or not raw_content or not raw_evidence:
            continue

        title, _ = mask_pii_data(raw_title)
        content, _ = mask_pii_data(raw_content)
        evidence, _ = mask_pii_data(raw_evidence)
        if not title.strip() or not content.strip() or not evidence.strip():
            continue

        raw_supersedes = item.get("supersedes_id")
        if raw_supersedes is None:
            supersedes_id: str | None = None
        else:
            sup_str = str(raw_supersedes).strip()
            if not sup_str or sup_str.lower() in {"none", "null", "n/a"}:
                supersedes_id = None
            else:
                supersedes_id = sup_str

        filtered.append(
            {
                "category": category,
                "title": title,
                "content": content,
                "evidence": evidence,
                "confidence": confidence,
                "supersedes_id": supersedes_id,
            }
        )

    return filtered


def distill_session_memories(
    messages: list[dict[str, Any]],
    existing_memory_index: str = "",
    provider: str | None = None,
) -> list[dict[str, Any]]:
    """Distill high-confidence durable memories from a conversation via LLM."""
    if not messages:
        return []

    masked_messages: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        raw_content = str(msg.get("content") or "").strip()
        if not raw_content:
            continue
        masked_content, _ = mask_pii_data(raw_content)
        masked_messages.append(
            {
                **msg,
                "role": str(msg.get("role") or "user").strip() or "user",
                "content": masked_content,
            }
        )

    if not masked_messages:
        return []

    masked_index, _ = mask_pii_data((existing_memory_index or "").strip())
    prompt = build_distillation_prompt(
        masked_messages,
        existing_memory_index=masked_index,
    )
    raw_response = text_to_sql_demo.call_llm(
        prompt,
        temperature=0.1,
        provider=provider,
    )
    return parse_and_filter_candidates(raw_response)


__all__ = [
    "DISTILL_CONFIDENCE_THRESHOLD",
    "build_distillation_prompt",
    "distill_session_memories",
    "parse_and_filter_candidates",
]
