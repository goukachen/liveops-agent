"""Offline unit tests for workspace memory, attachment parser, distiller, and ReAct upgrades."""

from __future__ import annotations

import ast
import io
import json
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import ai_demo.app as app
import ai_demo.daily_report_agent as daily_report_agent
import ai_demo.react_liveops_agent as react_liveops_agent
import ai_demo.text_to_sql_demo as text_to_sql_demo
from ai_demo.attachment_parser import (
    MAX_ATTACHMENT_BYTES,
    MAX_ATTACHMENTS_PER_MESSAGE,
    MAX_CSV_PREVIEW_ROWS,
    MAX_PDF_PAGES,
    MAX_TEXT_CHARS,
    parse_attachment,
    parse_attachments,
    to_session_metadata,
)
from ai_demo.memory_distiller import (
    DISTILL_CONFIDENCE_THRESHOLD,
    build_distillation_prompt,
    distill_session_memories,
    parse_and_filter_candidates,
)
from ai_demo.memory_store import (
    WorkspaceStore,
)
from ai_demo.react_liveops_agent import (
    LiveOpsToolkit,
    _build_system_prompt,
    _ModelTurnOutput,
    run_react_agent,
)

DUMMY_PROJECT_ID = "test-gcp-project"
DUMMY_GEMINI_KEY = "test-dummy-gemini-key"
DUMMY_DEEPSEEK_KEY = "test-dummy-deepseek-key"


def _build_text_pdf_bytes(text: str, page_count: int = 1) -> bytes:
    """Create a real in-memory PDF with extractable text using pypdf.PdfWriter."""
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)

    safe_text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    for idx in range(page_count):
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        stream = DecodedStreamObject()
        stream.set_data(
            f"BT /F1 12 Tf 72 720 Td ({safe_text} [page {idx + 1}]) Tj ET".encode(
                "latin-1", errors="replace"
            )
        )
        page[NameObject("/Contents")] = writer._add_object(stream)

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_blank_pdf_bytes(page_count: int = 1) -> bytes:
    """Create an in-memory PDF with blank pages (simulating scanned/image-only PDF)."""
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=400, height=400)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class _FakeBlob:
    """In-memory fake GCS Blob supporting exists/upload/download/delete."""

    def __init__(self, bucket: _FakeBucket, name: str) -> None:
        self._bucket = bucket
        self.name = name

    def exists(self) -> bool:
        return self.name in self._bucket.objects

    def upload_from_string(self, data: str, content_type: str = "text/plain") -> None:
        self._bucket.uploaded_types[self.name] = content_type
        self._bucket.objects[self.name] = data

    def download_as_text(self, encoding: str = "utf-8") -> str:
        if self.name not in self._bucket.objects:
            raise FileNotFoundError(self.name)
        return self._bucket.objects[self.name]

    def delete(self) -> None:
        self._bucket.objects.pop(self.name, None)


class _FakeBucket:
    """In-memory fake GCS Bucket tracking object paths and payloads."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.objects: dict[str, str] = {}
        self.uploaded_types: dict[str, str] = {}

    def blob(self, blob_name: str) -> _FakeBlob:
        return _FakeBlob(self, blob_name)

    def list_blobs(self, prefix: str | None = None) -> list[_FakeBlob]:
        pref = prefix or ""
        return [_FakeBlob(self, key) for key in sorted(self.objects.keys()) if key.startswith(pref)]


class _FakeStorageClient:
    """In-memory fake google.cloud.storage.Client."""

    def __init__(self) -> None:
        self.buckets: dict[str, _FakeBucket] = {}

    def bucket(self, bucket_name: str) -> _FakeBucket:
        if bucket_name not in self.buckets:
            self.buckets[bucket_name] = _FakeBucket(bucket_name)
        return self.buckets[bucket_name]


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure deterministic offline test env vars with zero real secrets or buckets."""
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", DUMMY_GEMINI_KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", DUMMY_DEEPSEEK_KEY)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("AI_WORKSPACE_BUCKET", raising=False)


# ----------------------------------------------------------------------
# 1. WorkspaceStore Local Backend Tests
# ----------------------------------------------------------------------


def test_workspace_store_local_sessions_crud_pii_binary_strip_and_export(
    tmp_path: Path,
) -> None:
    store = WorkspaceStore(local_dir=tmp_path)
    assert store.backend_name == "local"

    s1 = store.save_session(
        "lead_jp",
        {
            "title": "VIP Check alice@example.com",
            "messages": [
                {
                    "role": "user",
                    "content": "Check user from 192.168.1.50 phone 090-1234-5678",
                    "attachments": [
                        {
                            "filename": "screenshot.png",
                            "kind": "image",
                            "binary_bytes": b"\x89PNG\r\n\x1a\nraw",
                            "text_context": "email bob@example.com",
                            "summary": "Image summary",
                        }
                    ],
                },
                {"role": "assistant", "content": "Responded within 2h SLA."},
            ],
            "attachments": [
                {"filename": "top.png", "binary_bytes": b"RAW_BYTES_SHOULD_BE_STRIPPED"}
            ],
        },
    )
    assert s1["session_id"].startswith("sess_")
    assert s1["created_at_jst"].endswith("+09:00")
    assert s1["updated_at_jst"].endswith("+09:00")
    assert "[MASKED_EMAIL]" in s1["title"]
    assert "alice@example.com" not in s1["title"]

    loaded = store.load_session("lead_jp", s1["session_id"])
    assert loaded is not None
    assert "[MASKED_IP]" in loaded["messages"][0]["content"]
    assert "[MASKED_PHONE]" in loaded["messages"][0]["content"]
    assert "192.168.1.50" not in loaded["messages"][0]["content"]
    assert "090-1234-5678" not in loaded["messages"][0]["content"]
    att_saved = loaded["messages"][0]["attachments"][0]
    assert "binary_bytes" not in att_saved
    assert "[MASKED_EMAIL]" in att_saved["text_context"]
    assert "binary_bytes" not in loaded["attachments"][0]

    # Save a second session and verify reverse chronological order
    store.save_session(
        "lead_jp",
        {
            "session_id": "sess_custom_002",
            "title": "Second Session",
            "messages": [{"role": "user", "content": "DAU check"}],
        },
    )
    listed = store.list_sessions("lead_jp")
    assert [item["session_id"] for item in listed] == [
        "sess_custom_002",
        s1["session_id"],
    ]
    assert listed[0]["message_count"] == 1
    assert listed[1]["message_count"] == 2

    # Export markdown
    md = store.export_session_markdown(loaded)
    assert "# VIP Check [MASKED_EMAIL]" in md
    assert s1["session_id"] in md
    assert "screenshot.png" in md
    assert "192.168.1.50" not in md

    # Delete session
    assert store.delete_session("lead_jp", s1["session_id"]) is True
    assert store.delete_session("lead_jp", s1["session_id"]) is False
    assert store.load_session("lead_jp", s1["session_id"]) is None


def test_workspace_store_local_memories_supersede_dedup_search_and_delete(
    tmp_path: Path,
) -> None:
    store = WorkspaceStore(local_dir=tmp_path)
    assert store.build_memory_index("lead_jp") == ""

    # Keep a session to verify delete_memory does NOT affect chat sessions
    sess = store.save_session(
        "lead_jp",
        {"session_id": "sess_keep", "messages": [{"role": "user", "content": "hi"}]},
    )

    m1 = store.upsert_memory(
        actor_id="lead_jp",
        category="definitions",
        title="ARPPU Definition",
        content="ARPPU is total JPY revenue divided by paying users; contact ops@example.com.",
        evidence="Confirmed by LiveOps lead in session 1.",
        confidence=0.92,
        source_session_id=sess["session_id"],
    )
    assert "[MASKED_EMAIL]" in m1["content"]
    assert "ops@example.com" not in m1["content"]

    # Deduplicate same normalized title in same category (in-place update)
    m1_updated = store.upsert_memory(
        actor_id="lead_jp",
        category="definitions",
        title="  arppu definition ",
        content="ARPPU uses 1 USD = 150 JPY conversion before dividing by paying users.",
        evidence="Updated after dbt review.",
        confidence=0.95,
    )
    assert m1_updated["memory_id"] == m1["memory_id"]
    assert m1_updated["created_at_jst"] == m1["created_at_jst"]
    assert len(store.list_memories("lead_jp", category="definitions")) == 1

    # Add preference memory
    m2 = store.upsert_memory(
        actor_id="lead_jp",
        category="preferences",
        title="Briefing Language",
        content="Always lead with one plain-language sentence before listing actions.",
        evidence="Operator requested concise executive summaries.",
        confidence=0.90,
    )

    # Replace & Supersede m1 (across categories or same category)
    m3 = store.upsert_memory(
        actor_id="lead_jp",
        category="workflows",
        title="Standardized ARPPU Query Recipe",
        content="Read arppu_jpy directly from fct_daily_kpi_summary instead of recomputing.",
        evidence="Confirmed in marts schema walkthrough.",
        confidence=0.96,
        supersedes_id=m1["memory_id"],
    )
    assert m3["supersedes_id"] == m1["memory_id"]
    assert m3["superseded_title"] == m1_updated["title"]
    assert store.list_memories("lead_jp", category="definitions") == []

    all_mems = store.list_memories("lead_jp")
    assert {m["memory_id"] for m in all_mems} == {m2["memory_id"], m3["memory_id"]}

    index_str = store.build_memory_index("lead_jp")
    assert f"- [workflows] ({m3['memory_id']}) Standardized ARPPU Query Recipe" in index_str
    assert f"- [preferences] ({m2['memory_id']}) Briefing Language" in index_str

    search_hit = store.search_memories("lead_jp", query="arppu_jpy")
    assert "Standardized ARPPU Query Recipe" in search_hit
    assert "Briefing Language" not in search_hit
    assert "Evidence" in search_hit
    assert "Updated (JST)" in search_hit

    assert store.search_memories("lead_jp", query="nonexistent_token_xyz") == ""

    # Delete memory independently without touching session
    assert store.delete_memory("lead_jp", m2["memory_id"]) is True
    assert store.delete_memory("lead_jp", m2["memory_id"]) is False
    assert len(store.list_memories("lead_jp")) == 1
    assert store.load_session("lead_jp", "sess_keep") is not None


@pytest.mark.parametrize(
    "bad_ident",
    [
        "../secret",
        "foo..bar",
        "dir/sub",
        "dir\\sub",
        "",
        "   ",
        "..",
        ".",
        "a" * 81,
    ],
)
def test_workspace_store_rejects_path_traversal_and_invalid_identifiers(
    tmp_path: Path,
    bad_ident: str,
) -> None:
    store = WorkspaceStore(local_dir=tmp_path)
    with pytest.raises(ValueError):
        store.save_session(bad_ident, {"messages": []})
    with pytest.raises(ValueError):
        store.load_session("valid_actor", bad_ident)
    with pytest.raises(ValueError):
        store.delete_memory("valid_actor", bad_ident)
    with pytest.raises(ValueError):
        store.upsert_memory("valid_actor", "invalid_category", "title", "content")


# ----------------------------------------------------------------------
# 2. WorkspaceStore GCS Backend Tests (Mocked storage.Client)
# ----------------------------------------------------------------------


def test_workspace_store_gcs_backend_paths_crud_and_lazy_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = _FakeStorageClient()
    store = WorkspaceStore(bucket_name="test-ai-workspace-bucket", storage_client=fake_client)
    assert store.backend_name == "gcs"

    # Save session -> exact object path chat_sessions/<actor>/<session>.json
    saved_sess = store.save_session(
        "ops_lead",
        {
            "session_id": "sess_gcs_01",
            "title": "GCS Session alice@example.com",
            "messages": [{"role": "user", "content": "Hello 10.0.0.1"}],
        },
    )
    expected_sess_path = "chat_sessions/ops_lead/sess_gcs_01.json"
    bucket = fake_client.buckets["test-ai-workspace-bucket"]
    assert expected_sess_path in bucket.objects
    assert bucket.uploaded_types[expected_sess_path] == "application/json"

    loaded = store.load_session("ops_lead", "sess_gcs_01")
    assert loaded is not None
    assert loaded["session_id"] == saved_sess["session_id"]
    assert "[MASKED_IP]" in loaded["messages"][0]["content"]
    assert len(store.list_sessions("ops_lead")) == 1

    # Save memory -> exact object path memory_store/<actor>/<category>.json
    mem = store.upsert_memory(
        actor_id="ops_lead",
        category="insights",
        title="Limited Gacha Day-4 Lull",
        content="DAU dips ~18% on Day 4 of limited banners.",
        evidence="Observed in postmortem.",
        confidence=0.91,
    )
    expected_mem_path = "memory_store/ops_lead/insights.json"
    assert expected_mem_path in bucket.objects
    stored_list = json.loads(bucket.objects[expected_mem_path])
    assert isinstance(stored_list, list) and stored_list[0]["memory_id"] == mem["memory_id"]

    assert store.delete_memory("ops_lead", mem["memory_id"]) is True
    assert store.list_memories("ops_lead") == []
    assert store.delete_session("ops_lead", "sess_gcs_01") is True
    assert expected_sess_path not in bucket.objects

    # Verify lazy import via AI_WORKSPACE_BUCKET when storage_client=None
    lazy_client = _FakeStorageClient()
    fake_storage_mod = types.ModuleType("google.cloud.storage")
    fake_storage_mod.Client = lambda: lazy_client  # type: ignore[attr-defined]
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "env-workspace-bucket")
    monkeypatch.setitem(sys.modules, "google.cloud.storage", fake_storage_mod)

    env_store = WorkspaceStore()
    assert env_store.backend_name == "gcs"
    env_store.save_session("env_actor", {"session_id": "sess_env", "messages": []})
    assert (
        "chat_sessions/env_actor/sess_env.json"
        in lazy_client.buckets["env-workspace-bucket"].objects
    )


# ----------------------------------------------------------------------
# 3. Attachment Parser Tests
# ----------------------------------------------------------------------


def test_attachment_parser_image_pdf_csv_text_and_metadata() -> None:
    # Image
    png_bytes = b"\x89PNG\r\n\x1a\nfake_image_payload"
    img_att = parse_attachment("chart_alice@example.com.png", png_bytes, "image/png")
    assert img_att.kind == "image"
    assert img_att.mime_type == "image/png"
    assert img_att.binary_bytes == png_bytes
    assert "alice@example.com" not in img_att.text_context

    # Extractable Text PDF
    text_pdf_bytes = _build_text_pdf_bytes(
        "Chrono Quest VIP Revenue Analysis contact bob@example.com from 192.168.10.20"
    )
    pdf_att = parse_attachment("vip_report.pdf", text_pdf_bytes)
    assert pdf_att.kind == "pdf"
    assert pdf_att.binary_bytes is None  # enough text extracted -> no binary fallback needed
    assert "[MASKED_EMAIL]" in pdf_att.text_context
    assert "[MASKED_IP]" in pdf_att.text_context
    assert "bob@example.com" not in pdf_att.text_context
    assert pdf_att.pii_masked_count >= 2

    # Scanned / blank PDF (< 40 non-whitespace chars -> falls back to binary_bytes)
    blank_pdf_bytes = _build_blank_pdf_bytes(page_count=2)
    scanned_att = parse_attachment("scan.pdf", blank_pdf_bytes)
    assert scanned_att.kind == "pdf"
    assert scanned_att.binary_bytes == blank_pdf_bytes
    assert any("scanned PDF" in w for w in scanned_att.warnings)

    # > 30 page PDF truncation warning
    long_pdf_bytes = _build_blank_pdf_bytes(page_count=MAX_PDF_PAGES + 2)
    long_pdf_att = parse_attachment("long.pdf", long_pdf_bytes)
    assert any(f"first {MAX_PDF_PAGES} pages" in w for w in long_pdf_att.warnings)

    # CSV with > 50 rows + PII
    csv_lines = ["user_id,email,ip,phone,spend"]
    for i in range(MAX_CSV_PREVIEW_ROWS + 5):
        csv_lines.append(
            f"u_{i},user{i}@example.com,10.0.0.{i % 250 + 1},090-1111-{1000 + i},{i * 100}"
        )
    csv_att = parse_attachment("vip_tickets.csv", "\n".join(csv_lines).encode("utf-8"))
    assert csv_att.kind == "csv"
    assert csv_att.binary_bytes is None
    assert "[MASKED_EMAIL]" in csv_att.text_context
    assert "[MASKED_IP]" in csv_att.text_context
    assert "[MASKED_PHONE]" in csv_att.text_context
    assert "user0@example.com" not in csv_att.text_context
    assert csv_att.pii_masked_count >= MAX_CSV_PREVIEW_ROWS * 3
    assert any("50 rows" in w for w in csv_att.warnings)

    # TXT truncation to MAX_TEXT_CHARS
    huge_text = ("A" * (MAX_TEXT_CHARS + 500)).encode("utf-8")
    txt_att = parse_attachment("notes.txt", huge_text)
    assert txt_att.kind == "text"
    assert len(txt_att.text_context) <= MAX_TEXT_CHARS
    assert any("truncated" in w for w in txt_att.warnings)

    # to_session_metadata omits binary_bytes completely and is JSON-safe
    meta = to_session_metadata([img_att, scanned_att, csv_att])
    assert len(meta) == 3
    for entry in meta:
        assert "binary_bytes" not in entry
    serialized = json.dumps(meta)
    assert "binary_bytes" not in serialized


def test_attachment_parser_validation_limits() -> None:
    with pytest.raises(ValueError, match="empty"):
        parse_attachment("empty.txt", b"")

    with pytest.raises(ValueError, match="10 MB"):
        parse_attachment("too_big.txt", b"x" * (MAX_ATTACHMENT_BYTES + 1))

    with pytest.raises(ValueError, match="Unsupported"):
        parse_attachment("malware.exe", b"MZ...")

    too_many = [
        (f"note_{i}.txt", b"hello", "text/plain") for i in range(MAX_ATTACHMENTS_PER_MESSAGE + 1)
    ]
    with pytest.raises(ValueError, match="Too many attachments"):
        parse_attachments(too_many)


# ----------------------------------------------------------------------
# 4. Memory Distiller Tests
# ----------------------------------------------------------------------


def test_memory_distiller_parse_filter_pii_and_supersede() -> None:
    raw_llm_output = """Here are the extracted durable memories:
```json
{
  "candidates": [
    {
      "category": "definitions",
      "title": "Revenue Currency Normalization for alice@example.com",
      "content": "Convert USD purchases at 1 USD = 150 JPY; ignore 192.168.1.1 test traffic.",
      "evidence": "User confirmed in chat; reference contact 090-1234-5678.",
      "confidence": 0.91,
      "supersedes_id": "mem_old_001"
    },
    {
      "category": "insights",
      "title": "Low Confidence Guess",
      "content": "Maybe weekend DAU drops.",
      "evidence": "Vague remark.",
      "confidence": 0.79,
      "supersedes_id": null
    },
    {
      "category": "transient_daily_metric",
      "title": "Yesterday Revenue",
      "content": "Yesterday revenue was 310,000 JPY.",
      "evidence": "Reported in chat.",
      "confidence": 0.95,
      "supersedes_id": null
    },
    {
      "category": "preferences",
      "title": "Missing Evidence Should Drop",
      "content": "Use bullet points.",
      "evidence": "   ",
      "confidence": 0.95,
      "supersedes_id": null
    }
  ]
}
```"""
    candidates = parse_and_filter_candidates(raw_llm_output)
    assert len(candidates) == 1
    item = candidates[0]
    assert item["category"] == "definitions"
    assert item["confidence"] == pytest.approx(0.91)
    assert item["supersedes_id"] == "mem_old_001"
    assert "[MASKED_EMAIL]" in item["title"]
    assert "[MASKED_IP]" in item["content"]
    assert "[MASKED_PHONE]" in item["evidence"]
    assert "alice@example.com" not in item["title"]
    assert "192.168.1.1" not in item["content"]
    assert "090-1234-5678" not in item["evidence"]


def test_distill_session_memories_masks_conversation_and_calls_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Empty conversation short-circuits without calling LLM
    monkeypatch.setattr(
        text_to_sql_demo,
        "call_llm",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Should not call LLM")),
    )
    assert distill_session_memories([]) == []
    assert distill_session_memories([{"role": "user", "content": "   "}]) == []

    captured_calls: list[dict[str, Any]] = []

    def _fake_call_llm(prompt: str, temperature: float = 0.0, provider: str | None = None) -> str:
        captured_calls.append({"prompt": prompt, "temperature": temperature, "provider": provider})
        return json.dumps(
            {
                "candidates": [
                    {
                        "category": "workflows",
                        "title": "VIP Ticket Triage Flow",
                        "content": "Check open_ticket_count > 0 alongside churn_probability first.",
                        "evidence": "Operator confirmed workflow for VIP retention.",
                        "confidence": 0.88,
                        "supersedes_id": "null",
                    }
                ]
            }
        )

    monkeypatch.setattr(text_to_sql_demo, "call_llm", _fake_call_llm)

    messages = [
        {
            "role": "user",
            "content": (
                "Remember to always check open tickets before churn score; "
                "email me at lead@example.com."
            ),
        },
        {
            "role": "assistant",
            "content": "Understood, I will prioritize open tickets and churn probability.",
        },
    ]
    existing_idx = "- [workflows] (mem_100) Old Triage Flow"
    res = distill_session_memories(
        messages,
        existing_memory_index=existing_idx,
        provider="deepseek",
    )

    assert len(captured_calls) == 1
    call = captured_calls[0]
    assert call["temperature"] == pytest.approx(0.1)
    assert call["provider"] == "deepseek"
    assert "lead@example.com" not in call["prompt"]
    assert "[MASKED_EMAIL]" in call["prompt"]
    assert existing_idx in call["prompt"]
    assert "昨日の売上は31万円" in call["prompt"]
    assert "昨天营收" not in call["prompt"]
    assert "transient daily/weekly metrics" in call["prompt"]

    assert len(res) == 1
    assert res[0]["category"] == "workflows"
    assert res[0]["supersedes_id"] is None
    assert res[0]["confidence"] >= DISTILL_CONFIDENCE_THRESHOLD


# ----------------------------------------------------------------------
# 5. ReAct LiveOps Agent Upgrades & Backward Compatibility Tests
# ----------------------------------------------------------------------


def test_react_system_prompt_plain_language_and_memory_index() -> None:
    prompt_no_mem = _build_system_prompt(DUMMY_PROJECT_ID)
    assert "一句话大白话结论" not in prompt_no_mem
    assert "最主要的劝退原因" not in prompt_no_mem
    assert "正常波动底线" not in prompt_no_mem
    assert "先做什么、再做什么" not in prompt_no_mem
    assert "EXACT SAME LANGUAGE" not in prompt_no_mem
    assert "Japanese ONLY" in prompt_no_mem
    assert "business Japanese" in prompt_no_mem
    assert "主な離脱要因" in prompt_no_mem
    assert "通常変動の下限" in prompt_no_mem
    assert "優先対応アクション" in prompt_no_mem
    assert "NEVER output Chinese" in prompt_no_mem
    assert "Durable User & Team Memory Index" not in prompt_no_mem

    prompt_with_mem = _build_system_prompt(
        DUMMY_PROJECT_ID,
        memory_index="- [preferences] (mem_1) Use JP market comps; owner alice@example.com",
    )
    assert "### Durable User & Team Memory Index" in prompt_with_mem
    assert "(mem_1)" in prompt_with_mem
    assert "[MASKED_EMAIL]" in prompt_with_mem
    assert "alice@example.com" not in prompt_with_mem


def test_text_to_sql_and_daily_report_prompts_enforce_japanese_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_sql_prompts: list[str] = []

    def _fake_sql_call_llm_with_meta(
        prompt: str,
        temperature: float = 0.0,
        provider: str | None = None,
    ) -> text_to_sql_demo.LLMResult:
        del temperature, provider
        captured_sql_prompts.append(prompt)
        return text_to_sql_demo.LLMResult(
            text="直近7日間のARPPUは3,200円で推移しています。",
            provider="gemini",
            model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        )

    monkeypatch.setattr(text_to_sql_demo, "call_llm_with_meta", _fake_sql_call_llm_with_meta)
    monkeypatch.setattr(
        text_to_sql_demo,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Chrono Quest** — Studio (`Games`)",
    )

    sql_res = text_to_sql_demo.summarize_answer_with_meta(
        question="请用中文总结最近7天的ARPPU趋势，并给出运营建议。",
        sql="SELECT metric_date_jst, arppu_jpy FROM analytics_marts.fct_daily_kpi_summary",
        rows=[{"metric_date_jst": "2026-12-08", "arppu_jpy": 3200}],
    )
    assert sql_res.text == "直近7日間のARPPUは3,200円で推移しています。"
    assert len(captured_sql_prompts) == 1
    sql_prompt = captured_sql_prompts[0]
    assert "Japanese ONLY" in sql_prompt
    assert "business Japanese" in sql_prompt
    assert "NEVER output Chinese" in sql_prompt
    assert "社内の『VIP離脱防止SOP』(cs_vip_retention_sop.md) に基づき" in sql_prompt
    assert "EXACT SAME LANGUAGE" not in sql_prompt
    assert "参考内部《VIP 流失挽留 SOP》" not in sql_prompt
    assert "一句话大白话结论" not in sql_prompt

    captured_report_prompts: list[str] = []

    def _fake_report_call_llm_with_meta(
        prompt: str,
        temperature: float = 0.0,
        provider: str | None = None,
        timeout_seconds: float | None = None,
    ) -> text_to_sql_demo.LLMResult:
        del temperature, provider, timeout_seconds
        captured_report_prompts.append(prompt)
        return text_to_sql_demo.LLMResult(
            text="# Daily LiveOps Report",
            provider="gemini",
            model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        )

    monkeypatch.setattr(daily_report_agent, "call_llm_with_meta", _fake_report_call_llm_with_meta)
    monkeypatch.setattr(
        daily_report_agent,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Chrono Quest** — Studio (`Games`)",
    )

    report_res = daily_report_agent.generate_daily_report(
        report_date_jst="2026-12-08",
        generated_at_jst="2026-12-08 09:00 JST",
        kpi_rows=[{"metric_date_jst": "2026-12-08", "dau": 12000, "arppu_jpy": 3200}],
        high_risk_rows=[],
        drilldown=daily_report_agent.DrilldownResult(
            needs_drilldown=False,
            reason="KPIs stable",
            executed=False,
        ),
    )
    assert report_res.text == "# Daily LiveOps Report"
    assert len(captured_report_prompts) == 1
    report_prompt = captured_report_prompts[0]
    assert "Japanese ONLY" in report_prompt
    assert "standard English technical/KPI terms where helpful" in report_prompt
    assert "NEVER include Chinese headings or phrases" in report_prompt
    assert "エグゼクティブサマリー" in report_prompt
    assert "Chinese/English" not in report_prompt
    assert "核心結論" not in report_prompt
    assert "一句话大白话结论" not in report_prompt


def test_toolkit_search_internal_knowledge_merges_repo_and_workspace_memories(
    tmp_path: Path,
) -> None:
    store = WorkspaceStore(local_dir=tmp_path)
    store.upsert_memory(
        actor_id="lead_jp",
        category="preferences",
        title="VIP Retention Escalation Custom Note",
        content=(
            "For VIP compensation escalate to duty lead via Slack; never email bob@example.com."
        ),
        evidence="Team rule agreed on 2026-12-01.",
        confidence=0.95,
    )

    toolkit = LiveOpsToolkit(
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
        memory_store=store,
        actor_id="lead_jp",
    )
    merged = toolkit.search_internal_knowledge("VIP")
    assert "VIP" in merged
    assert "### Durable Workspace Memories" in merged
    assert "VIP Retention Escalation Custom Note" in merged
    assert "[MASKED_EMAIL]" in merged
    assert "bob@example.com" not in merged


def test_run_react_agent_history_multimodal_gemini_and_deepseek_graceful_skip(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    store = WorkspaceStore(local_dir=tmp_path)
    mem = store.upsert_memory(
        actor_id="op_alpha",
        category="preferences",
        title="Plain Language Briefings",
        content="Lead with a plain-language conclusion and action priority.",
        evidence="Operator preference.",
    )

    img_att = parse_attachment("kpi_chart.png", b"\x89PNG\r\n\x1a\nchartbytes", "image/png")
    csv_att = parse_attachment("summary.csv", b"user_id,email\nu1,test@example.com\n", "text/csv")

    # 14 messages (7 turns) -> only last 12 messages kept, PII masked
    long_history = [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"Msg[{i:02d}] secret@example.com",
        }
        for i in range(14)
    ]

    captured_gemini: dict[str, Any] = {}

    def _fake_step_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        captured_gemini["system_prompt"] = system_prompt
        captured_gemini["contents"] = gemini_contents
        return _ModelTurnOutput(
            text="Conclusion: Revenue dipped slightly; prioritize VIP bug triage first.",
            tool_calls=[],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)

    gemini_res = run_react_agent(
        question="Analyze this screenshot and CSV for alice@example.com.",
        provider="gemini",
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
        chat_history=long_history,
        attachments=[img_att, csv_att],
        memory_store=store,
        actor_id="op_alpha",
    )

    assert gemini_res["answer"].startswith("Conclusion:")
    assert f"({mem['memory_id']})" in captured_gemini["system_prompt"]
    first_parts = captured_gemini["contents"][0].parts
    assert len(first_parts) == 2  # text part + 1 binary image Part.from_bytes
    first_text = first_parts[0].text
    assert "Msg[00]" not in first_text
    assert "Msg[01]" not in first_text
    assert "Msg[02]" in first_text
    assert "Msg[13]" in first_text
    assert "secret@example.com" not in first_text
    assert "test@example.com" not in first_text
    assert "alice@example.com" not in first_text
    assert "[MASKED_EMAIL]" in first_text

    inline_data = getattr(first_parts[1], "inline_data", None)
    assert inline_data is not None
    assert inline_data.mime_type == "image/png"
    assert inline_data.data == b"\x89PNG\r\n\x1a\nchartbytes"

    # DeepSeek path: skips binary image gracefully with notice and does not crash
    captured_ds: dict[str, Any] = {}

    def _fake_step_deepseek(
        system_prompt: str,
        question: str,
        canonical_turns: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        force_final_instruction: str | None = None,
    ) -> _ModelTurnOutput:
        captured_ds["system_prompt"] = system_prompt
        captured_ds["question"] = question
        return _ModelTurnOutput(
            text="DeepSeek handled text context and skipped image cleanly.",
            tool_calls=[],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_deepseek", _fake_step_deepseek)

    ds_res = run_react_agent(
        question="Summarize the attached CSV and screenshot.",
        provider="deepseek",
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
        attachments=[img_att, csv_att],
        memory_store=store,
        actor_id="op_alpha",
    )
    assert ds_res["answer"] == "DeepSeek handled text context and skipped image cleanly."
    assert ds_res["model_used"].startswith("deepseek/")
    assert "kpi_chart.png" in captured_ds["question"]
    assert "skipped" in captured_ds["question"].lower()
    assert "[MASKED_EMAIL]" in captured_ds["question"]
    assert "test@example.com" not in captured_ds["question"]

    # Scanned PDF fallback: binary_bytes sent via Part.from_bytes on Gemini
    # and skipped safely on DeepSeek fallback
    scanned_pdf = parse_attachment("scanned_doc.pdf", _build_blank_pdf_bytes(1), "application/pdf")
    fallback_ds_questions: list[str] = []

    def _failing_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        parts = gemini_contents[0].parts
        assert len(parts) == 2
        assert getattr(parts[1], "inline_data", None).mime_type == "application/pdf"
        raise TimeoutError("503 Service Unavailable")

    def _fallback_deepseek(
        system_prompt: str,
        question: str,
        canonical_turns: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        force_final_instruction: str | None = None,
    ) -> _ModelTurnOutput:
        fallback_ds_questions.append(question)
        return _ModelTurnOutput(text="Fallback DeepSeek answered safely.", tool_calls=[])

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _failing_gemini)
    monkeypatch.setattr(react_liveops_agent, "_step_deepseek", _fallback_deepseek)

    fb_res = run_react_agent(
        question="Review scanned PDF.",
        provider="gemini",
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
        attachments=[scanned_pdf],
    )
    assert fb_res["fallback_triggered"] is True
    assert fb_res["answer"] == "Fallback DeepSeek answered safely."
    assert "scanned_doc.pdf" in fallback_ds_questions[0]
    assert "skipped" in fallback_ds_questions[0].lower()


# ----------------------------------------------------------------------
# 6. Anti-Regression: Japanese UI, JP Gaming Terminology & KB Cleanliness
# ----------------------------------------------------------------------


def test_app_ui_strings_strictly_japanese_no_chinese_residuals() -> None:
    """Ensure ai_demo/app.py has zero Chinese UI strings and uses natural Japanese labels."""
    app_path = Path(app.__file__).resolve()
    app_source = app_path.read_text(encoding="utf-8")

    tree = ast.parse(app_source)
    string_literals = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    joined_literals = "\n".join(string_literals)

    forbidden_cn_phrases = (
        "提炼本对话",
        "欢迎使用",
        "新建对话",
        "导出 Markdown",
        "FinOps 与可观测性",
        "语义指标字典",
        "历史对话",
        "长期记忆",
        "已沉淀知识库",
        "技术细节",
        "附件解析失败",
        "附件读取失败",
        "已自动脱敏",
        "最近一次工具",
        "确认写入知识库",
        "待确认知识候选",
        "重点关卡失败率",
        "多币种汇率波动",
        "长草期",
        "長草期",
    )
    for phrase in forbidden_cn_phrases:
        assert phrase not in app_source, f"Forbidden Chinese UI phrase {phrase!r} in app.py"
        assert phrase not in joined_literals

    # Also block simplified-Chinese-only characters inside user-facing string literals.
    simplified_only_chars = set("这们为对设历记显获请暂删仅关卡币汇营长氪劝")
    for lit in string_literals:
        found = simplified_only_chars.intersection(lit)
        assert not found, f"Simplified Chinese char(s) {sorted(found)} in app.py literal: {lit!r}"

    expected_jp_ui = (
        "+ 新規チャット",
        "Markdown エクスポート",
        "セマンティック指標辞書 (Semantic Metrics)",
        "FinOps・オブザーバビリティ (24h Health & Session Budget)",
        "✨ この会話から有益な知見を抽出",
        "🧠 長期メモリライブラリ (Memory Store)",
        "エージェント思考・ツール実行ログ",
    )
    for jp_label in expected_jp_ui:
        assert jp_label in app_source, f"Missing Japanese UI label {jp_label!r} in app.py"


def test_distiller_and_agent_prompts_enforce_jp_native_gaming_terminology(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify distiller and agent prompts mandate natural JP mobile gaming terms and ban slang."""
    required_jp_terms = (
        "虚無期間",
        "イベントの谷間",
        "高難度ステージでの詰まり",
        "課金モチベーション",
    )
    forbidden_slang_examples = ("長草期", "长草期", "氪金", "劝退")

    distill_prompt = build_distillation_prompt(
        messages=[
            {"role": "user", "content": "イベント4日目のDAU低下について振り返りたい。"},
            {"role": "assistant", "content": "4日目以降の施策を整理します。"},
        ]
    )
    assert "昨日の売上は31万円" in distill_prompt
    assert "昨天营收" not in distill_prompt
    assert "Japanese ONLY" in distill_prompt
    assert "NEVER output Chinese" in distill_prompt
    assert "Strictly NEVER use" in distill_prompt
    for term in required_jp_terms:
        assert term in distill_prompt
    for slang in forbidden_slang_examples:
        assert slang in distill_prompt  # Explicitly listed inside the prohibition rule

    react_prompt = react_liveops_agent._build_system_prompt(DUMMY_PROJECT_ID)
    assert "Japanese Mobile Gaming Community Terminology" in react_prompt
    assert "Strictly NEVER use" in react_prompt
    for term in required_jp_terms:
        assert term in react_prompt
    for slang in forbidden_slang_examples:
        assert slang in react_prompt

    captured_sql_summary_prompts: list[str] = []
    monkeypatch.setattr(
        text_to_sql_demo,
        "call_llm_with_meta",
        lambda prompt, temperature=0.0, provider=None: (
            captured_sql_summary_prompts.append(prompt)
            or text_to_sql_demo.LLMResult(
                text="直近の傾向をまとめました。",
                provider="gemini",
                model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
                used_fallback=False,
            )
        ),
    )
    monkeypatch.setattr(
        text_to_sql_demo,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Chrono Quest** — Studio (`Games`)",
    )
    text_to_sql_demo.summarize_answer_with_meta(
        question="Summarize DAU trend.",
        sql="SELECT metric_date_jst, dau FROM analytics_marts.fct_daily_kpi_summary",
        rows=[{"metric_date_jst": "2026-12-08", "dau": 1000}],
    )
    assert len(captured_sql_summary_prompts) == 1
    sql_summary_prompt = captured_sql_summary_prompts[0]
    assert "Japanese Mobile Gaming Community Terminology" in sql_summary_prompt
    assert "Strictly NEVER use" in sql_summary_prompt
    for term in required_jp_terms:
        assert term in sql_summary_prompt
    for slang in forbidden_slang_examples:
        assert slang in sql_summary_prompt

    captured_daily_prompts: list[str] = []
    monkeypatch.setattr(
        daily_report_agent,
        "call_llm_with_meta",
        lambda prompt, temperature=0.0, provider=None, timeout_seconds=None: (
            captured_daily_prompts.append(prompt)
            or text_to_sql_demo.LLMResult(
                text="# Daily Report",
                provider="gemini",
                model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
                used_fallback=False,
            )
        ),
    )
    monkeypatch.setattr(
        daily_report_agent,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Chrono Quest** — Studio (`Games`)",
    )
    daily_report_agent.generate_daily_report(
        report_date_jst="2026-12-08",
        generated_at_jst="2026-12-08 09:00 JST",
        kpi_rows=[{"metric_date_jst": "2026-12-08", "dau": 1000}],
        high_risk_rows=[],
        drilldown=daily_report_agent.DrilldownResult(
            needs_drilldown=False,
            reason="Normal",
            executed=False,
        ),
    )
    assert len(captured_daily_prompts) == 1
    daily_prompt = captured_daily_prompts[0]
    assert "Japanese Mobile Gaming Community Terminology" in daily_prompt
    assert "Strictly NEVER use" in daily_prompt
    for term in required_jp_terms:
        assert term in daily_prompt
    for slang in forbidden_slang_examples:
        assert slang in daily_prompt


def test_chrono_quest_knowledge_base_has_no_lull_calques() -> None:
    """Verify all Markdown files in games/chrono_quest/knowledge_base/ omit 長草期 / 长草期."""
    kb_dir = Path(__file__).resolve().parent.parent / "games" / "chrono_quest" / "knowledge_base"
    md_files = sorted(kb_dir.rglob("*.md"))
    assert len(md_files) >= 5

    for md_path in md_files:
        text = md_path.read_text(encoding="utf-8")
        assert "長草期" not in text, f"Found '長草期' in {md_path}"
        assert "长草期" not in text, f"Found '长草期' in {md_path}"

    benchmarks_text = (kb_dir / "game_ops_benchmarks.md").read_text(encoding="utf-8")
    assert "虚無期間警報" in benchmarks_text

    postmortem_text = (kb_dir / "internal_docs" / "event_postmortem_limited_gacha.md").read_text(
        encoding="utf-8"
    )
    assert "虚無期間（イベントの谷間" in postmortem_text
    assert "历史限定卡池复盘报告" not in postmortem_text

    roadmap_text = (kb_dir / "internal_docs" / "liveops_roadmap_next_month.md").read_text(
        encoding="utf-8"
    )
    assert "虚無期間（イベントの谷間）" in roadmap_text
    assert "下月版本与活动排期备忘" not in roadmap_text

    insights_text = (kb_dir / "internal_docs" / "auto_insights_log.md").read_text(encoding="utf-8")
    for date_anchor in ("## [2026-12-01]", "## [2099-01-01]", "## [2026-12-06]", "## [2026-12-08]"):
        assert date_anchor in insights_text
    assert "限定卡池第4天进入长草期" not in insights_text
    assert "虚無期間（イベントの谷間）" in insights_text
