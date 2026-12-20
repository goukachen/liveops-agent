"""Thread-safe, bounded, tenant- and actor-isolated background job manager for AI Copilot."""

from __future__ import annotations

import copy
import inspect
import os
import sys
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

if __package__:
    from .security_guardrails import mask_pii_data
else:
    _MODULE_DIR = Path(__file__).resolve().parent
    if str(_MODULE_DIR) not in sys.path:
        sys.path.insert(0, str(_MODULE_DIR))
    from security_guardrails import mask_pii_data

JobStatus = Literal["running", "completed", "failed"]

DEFAULT_MAX_WORKERS = 4
DEFAULT_MAX_JOBS = 128
DEFAULT_JOB_TTL_SECONDS = 3600.0
DEFAULT_QUESTION_PREVIEW_CHARS = 120
DEFAULT_MAX_PROGRESS_STEPS = 50
DEFAULT_MAX_ERROR_CHARS = 500
ENABLE_BACKGROUND_COPILOT_ENV = "ENABLE_BACKGROUND_COPILOT"


class DuplicateSessionJobError(RuntimeError):
    """Raised when attempting to start a second concurrent job for the same session."""

    def __init__(self, message: str, *, active_job_id: str = "") -> None:
        super().__init__(message)
        self.active_job_id = active_job_id


class DuplicateBqmlJobError(RuntimeError):
    """Raised when attempting to start a second concurrent BQML training job for one tenant."""

    def __init__(self, message: str, *, active_job_id: str = "") -> None:
        super().__init__(message)
        self.active_job_id = active_job_id


def is_background_copilot_enabled() -> bool:
    """Return True when ENABLE_BACKGROUND_COPILOT is enabled (defaults to True)."""
    raw = os.environ.get(ENABLE_BACKGROUND_COPILOT_ENV, "").strip().lower()
    if not raw or raw in {"true", "1", "yes", "on"}:
        return True
    if raw in {"false", "0", "no", "off"}:
        return False
    print(
        f"[Copilot Warning] Invalid {ENABLE_BACKGROUND_COPILOT_ENV}={raw!r}; defaulting to true.",
        file=sys.stderr,
    )
    return True


def _mask_and_truncate(
    text: str,
    *,
    max_chars: int,
    collapse_whitespace: bool = True,
) -> str:
    """Apply PII masking before truncating text so sensitive spans never leak."""
    raw = str(text or "")
    normalized = " ".join(raw.split()) if collapse_whitespace else raw.strip()
    if not normalized:
        return ""
    masked, _ = mask_pii_data(normalized)
    if len(masked) <= max_chars:
        return masked
    if max_chars <= 1:
        return masked[:max_chars]
    return masked[: max_chars - 1].rstrip() + "…"


def _require_non_empty_id(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Invalid {label}: expected str, got {type(value).__name__}.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{label} must be non-empty.")
    return cleaned


def _accepts_progress_callback(worker_fn: Callable[..., Any]) -> bool:
    """Return True if worker_fn can accept at least one positional argument."""
    try:
        params = inspect.signature(worker_fn).parameters.values()
    except (TypeError, ValueError):
        return True
    for param in params:
        if param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            return True
    return False


@dataclass(frozen=True)
class CopilotJob:
    """Immutable snapshot of a background AI Copilot execution job."""

    job_id: str
    actor_id: str
    game_id: str
    session_id: str
    question_preview: str
    mode: str
    status: JobStatus
    started_at: float
    finished_at: float | None = None
    progress_steps: tuple[str, ...] = ()
    assistant_msg: dict[str, Any] | None = None
    error_message: str = ""
    saved_session: dict[str, Any] | None = None
    acknowledged: bool = False


@dataclass
class _MutableJobRecord:
    """Internal mutable job record guarded exclusively by CopilotJobManager._lock."""

    job_id: str
    actor_id: str
    game_id: str
    session_id: str
    question_preview: str
    mode: str
    status: JobStatus
    started_at: float
    finished_at: float | None = None
    progress_steps: list[str] = field(default_factory=list)
    assistant_msg: dict[str, Any] | None = None
    error_message: str = ""
    saved_session: dict[str, Any] | None = None
    acknowledged: bool = False
    done_event: threading.Event = field(default_factory=threading.Event)

    def to_snapshot(self) -> CopilotJob:
        """Return a deep-copied immutable CopilotJob snapshot."""
        return CopilotJob(
            job_id=self.job_id,
            actor_id=self.actor_id,
            game_id=self.game_id,
            session_id=self.session_id,
            question_preview=self.question_preview,
            mode=self.mode,
            status=self.status,
            started_at=self.started_at,
            finished_at=self.finished_at,
            progress_steps=tuple(self.progress_steps),
            assistant_msg=copy.deepcopy(self.assistant_msg),
            error_message=self.error_message,
            saved_session=copy.deepcopy(self.saved_session),
            acknowledged=self.acknowledged,
        )


@dataclass(frozen=True)
class BqmlTrainingJob:
    """Immutable snapshot of a background BigQuery ML training and scoring job."""

    job_id: str
    actor_id: str
    game_id: str
    project_id: str
    location: str
    status: JobStatus
    started_at: float
    finished_at: float | None = None
    progress_steps: tuple[str, ...] = ()
    result_summary: dict[str, Any] | None = None
    error_message: str = ""
    grant_command: str = ""
    acknowledged: bool = False


@dataclass
class _MutableBqmlJobRecord:
    """Internal mutable BQML training record guarded by CopilotJobManager._lock."""

    job_id: str
    actor_id: str
    game_id: str
    project_id: str
    location: str
    status: JobStatus
    started_at: float
    finished_at: float | None = None
    progress_steps: list[str] = field(default_factory=list)
    result_summary: dict[str, Any] | None = None
    error_message: str = ""
    grant_command: str = ""
    acknowledged: bool = False
    done_event: threading.Event = field(default_factory=threading.Event)

    def to_snapshot(self) -> BqmlTrainingJob:
        """Return a deep-copied immutable BqmlTrainingJob snapshot."""
        return BqmlTrainingJob(
            job_id=self.job_id,
            actor_id=self.actor_id,
            game_id=self.game_id,
            project_id=self.project_id,
            location=self.location,
            status=self.status,
            started_at=self.started_at,
            finished_at=self.finished_at,
            progress_steps=tuple(self.progress_steps),
            result_summary=copy.deepcopy(self.result_summary),
            error_message=self.error_message,
            grant_command=self.grant_command,
            acknowledged=self.acknowledged,
        )


class CopilotJobManager:
    """Process-level, bounded, thread-safe background job manager with strict actor isolation."""

    def __init__(
        self,
        *,
        max_workers: int = DEFAULT_MAX_WORKERS,
        max_jobs: int = DEFAULT_MAX_JOBS,
        job_ttl_seconds: float = DEFAULT_JOB_TTL_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if isinstance(max_workers, bool) or int(max_workers) < 1:
            raise ValueError(f"max_workers must be >= 1, got {max_workers!r}.")
        if isinstance(max_jobs, bool) or int(max_jobs) < 1:
            raise ValueError(f"max_jobs must be >= 1, got {max_jobs!r}.")
        if isinstance(job_ttl_seconds, bool) or float(job_ttl_seconds) <= 0:
            raise ValueError(f"job_ttl_seconds must be > 0, got {job_ttl_seconds!r}.")

        self._max_workers = int(max_workers)
        self._max_jobs = int(max_jobs)
        self._job_ttl_seconds = float(job_ttl_seconds)
        self._clock = clock if clock is not None else lambda: time.monotonic()
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=self._max_workers,
            thread_name_prefix="copilot-bg",
        )
        self._jobs: dict[str, _MutableJobRecord] = {}
        self._futures: dict[str, Future[Any]] = {}
        self._bqml_jobs: dict[str, _MutableBqmlJobRecord] = {}
        self._bqml_futures: dict[str, Future[Any]] = {}
        self._shutdown = False

    def _prune_expired_locked(self, now: float) -> None:
        expired_ids = [
            jid
            for jid, rec in self._jobs.items()
            if rec.status != "running"
            and rec.finished_at is not None
            and (now - rec.finished_at) >= self._job_ttl_seconds
        ]
        for jid in expired_ids:
            self._jobs.pop(jid, None)
            self._futures.pop(jid, None)

        expired_bqml_ids = [
            jid
            for jid, rec in self._bqml_jobs.items()
            if rec.status != "running"
            and rec.finished_at is not None
            and (now - rec.finished_at) >= self._job_ttl_seconds
        ]
        for jid in expired_bqml_ids:
            self._bqml_jobs.pop(jid, None)
            self._bqml_futures.pop(jid, None)

    def _evict_capacity_locked(self, now: float) -> None:
        self._prune_expired_locked(now)
        while len(self._jobs) + len(self._bqml_jobs) >= self._max_jobs:
            finished_candidates: list[tuple[str, float, float, str]] = [
                (
                    "copilot",
                    rec.finished_at if rec.finished_at is not None else rec.started_at,
                    rec.started_at,
                    rec.job_id,
                )
                for rec in self._jobs.values()
                if rec.status != "running"
            ] + [
                (
                    "bqml",
                    rec.finished_at if rec.finished_at is not None else rec.started_at,
                    rec.started_at,
                    rec.job_id,
                )
                for rec in self._bqml_jobs.values()
                if rec.status != "running"
            ]
            if not finished_candidates:
                raise RuntimeError(
                    "バックグラウンド分析キューが上限に達しています。実行中の完了をお待ちください。"
                )
            kind, _, _, oldest_id = min(finished_candidates, key=lambda item: (item[1], item[2]))
            if kind == "copilot":
                self._jobs.pop(oldest_id, None)
                self._futures.pop(oldest_id, None)
            else:
                self._bqml_jobs.pop(oldest_id, None)
                self._bqml_futures.pop(oldest_id, None)

    def _append_progress(self, job_id: str, step_text: str) -> None:
        masked_step = _mask_and_truncate(
            step_text,
            max_chars=240,
            collapse_whitespace=True,
        )
        if not masked_step:
            return
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None or rec.status != "running":
                return
            if rec.progress_steps and rec.progress_steps[-1] == masked_step:
                return
            rec.progress_steps.append(masked_step)
            if len(rec.progress_steps) > DEFAULT_MAX_PROGRESS_STEPS:
                del rec.progress_steps[: len(rec.progress_steps) - DEFAULT_MAX_PROGRESS_STEPS]

    def submit_job(
        self,
        *,
        actor_id: str,
        game_id: str,
        session_id: str,
        question: str,
        mode: str,
        worker_fn: Callable[..., dict[str, Any] | None],
        store: Any | None = None,
        base_session: dict[str, Any] | None = None,
    ) -> CopilotJob:
        """Submit one background Copilot turn, enforcing single active job per session."""
        clean_actor = _require_non_empty_id(actor_id, "actor_id")
        clean_game = _require_non_empty_id(game_id, "game_id")
        clean_session = _require_non_empty_id(session_id, "session_id")
        clean_mode = str(mode or "").strip() or "react"
        if not callable(worker_fn):
            raise TypeError("worker_fn must be callable.")

        preview = _mask_and_truncate(
            question,
            max_chars=DEFAULT_QUESTION_PREVIEW_CHARS,
            collapse_whitespace=True,
        )
        base_snapshot = copy.deepcopy(base_session) if isinstance(base_session, dict) else None
        accepts_progress = _accepts_progress_callback(worker_fn)

        now = self._clock()
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        record = _MutableJobRecord(
            job_id=job_id,
            actor_id=clean_actor,
            game_id=clean_game,
            session_id=clean_session,
            question_preview=preview,
            mode=clean_mode,
            status="running",
            started_at=now,
        )

        with self._lock:
            if self._shutdown:
                raise RuntimeError("CopilotJobManager has been shut down.")
            self._prune_expired_locked(now)
            for existing in self._jobs.values():
                if (
                    existing.actor_id == clean_actor
                    and existing.game_id == clean_game
                    and existing.session_id == clean_session
                    and existing.status == "running"
                ):
                    raise DuplicateSessionJobError(
                        "現在このセッションでは別の分析が実行中です。完了までお待ちください。",
                        active_job_id=existing.job_id,
                    )
            self._evict_capacity_locked(now)
            self._jobs[job_id] = record
            initial_snapshot = record.to_snapshot()

        def _on_progress(step_text: str) -> None:
            self._append_progress(job_id, step_text)

        def _execute() -> None:
            assistant_msg: dict[str, Any] | None = None
            saved_session: dict[str, Any] | None = None
            error_msg = ""
            final_status: JobStatus = "failed"
            try:
                raw_msg = worker_fn(_on_progress) if accepts_progress else worker_fn()
                if not isinstance(raw_msg, dict):
                    error_msg = "応答の生成を完了できませんでした。"
                else:
                    assistant_msg = copy.deepcopy(raw_msg)
                    if store is not None:
                        latest_sess: dict[str, Any] | None = None
                        load_fn = getattr(store, "load_session", None)
                        if callable(load_fn):
                            loaded = load_fn(clean_actor, clean_session)
                            if isinstance(loaded, dict):
                                latest_sess = copy.deepcopy(loaded)
                        if latest_sess is None:
                            latest_sess = (
                                copy.deepcopy(base_snapshot)
                                if base_snapshot is not None
                                else {
                                    "session_id": clean_session,
                                    "actor_id": clean_actor,
                                    "title": "",
                                    "created_at_jst": "",
                                    "updated_at_jst": "",
                                    "messages": [],
                                }
                            )
                        messages = list(latest_sess.get("messages") or [])
                        messages.append(copy.deepcopy(assistant_msg))
                        latest_sess["session_id"] = clean_session
                        latest_sess["actor_id"] = clean_actor
                        latest_sess["messages"] = messages
                        saved_session = store.save_session(clean_actor, latest_sess)
                    elif base_snapshot is not None:
                        updated = copy.deepcopy(base_snapshot)
                        messages = list(updated.get("messages") or [])
                        messages.append(copy.deepcopy(assistant_msg))
                        updated["session_id"] = clean_session
                        updated["actor_id"] = clean_actor
                        updated["messages"] = messages
                        saved_session = updated
                    final_status = "completed"
            except Exception as exc:
                error_msg = _mask_and_truncate(
                    str(exc) or type(exc).__name__,
                    max_chars=DEFAULT_MAX_ERROR_CHARS,
                    collapse_whitespace=False,
                )
                if not error_msg:
                    error_msg = type(exc).__name__
                assistant_msg = None
                saved_session = None
                final_status = "failed"
            finally:
                finished_at = self._clock()
                with self._lock:
                    rec = self._jobs.get(job_id)
                    if rec is not None:
                        rec.status = final_status
                        rec.finished_at = finished_at
                        rec.assistant_msg = assistant_msg
                        rec.saved_session = copy.deepcopy(saved_session)
                        rec.error_message = error_msg
                        rec.done_event.set()
                    else:
                        record.done_event.set()
                    self._futures.pop(job_id, None)

        try:
            future = self._executor.submit(_execute)
        except Exception as exc:
            finished_at = self._clock()
            masked_err = _mask_and_truncate(
                str(exc) or type(exc).__name__,
                max_chars=DEFAULT_MAX_ERROR_CHARS,
                collapse_whitespace=False,
            )
            with self._lock:
                rec = self._jobs.get(job_id)
                if rec is not None:
                    rec.status = "failed"
                    rec.finished_at = finished_at
                    rec.error_message = masked_err
                    rec.done_event.set()
            raise

        with self._lock:
            if job_id in self._jobs and self._jobs[job_id].status == "running":
                self._futures[job_id] = future

        return initial_snapshot

    def get_job(self, job_id: str, *, actor_id: str) -> CopilotJob | None:
        """Return job snapshot iff job exists and belongs strictly to actor_id."""
        clean_job = str(job_id or "").strip()
        clean_actor = str(actor_id or "").strip()
        if not clean_job or not clean_actor:
            return None
        now = self._clock()
        with self._lock:
            self._prune_expired_locked(now)
            rec = self._jobs.get(clean_job)
            if rec is None or rec.actor_id != clean_actor:
                return None
            return rec.to_snapshot()

    def get_active_job_for_session(
        self,
        *,
        actor_id: str,
        game_id: str,
        session_id: str,
    ) -> CopilotJob | None:
        """Return the currently running job for (actor_id, game_id, session_id), or None."""
        clean_actor = str(actor_id or "").strip()
        clean_game = str(game_id or "").strip()
        clean_session = str(session_id or "").strip()
        if not clean_actor or not clean_game or not clean_session:
            return None
        now = self._clock()
        with self._lock:
            self._prune_expired_locked(now)
            for rec in self._jobs.values():
                if (
                    rec.actor_id == clean_actor
                    and rec.game_id == clean_game
                    and rec.session_id == clean_session
                    and rec.status == "running"
                ):
                    return rec.to_snapshot()
            return None

    def list_jobs_for_actor(
        self,
        *,
        actor_id: str,
        game_id: str | None = None,
        include_acknowledged: bool = True,
    ) -> list[CopilotJob]:
        """List non-expired jobs belonging strictly to actor_id (newest first)."""
        clean_actor = str(actor_id or "").strip()
        if not clean_actor:
            return []
        clean_game = str(game_id).strip() if game_id is not None else None
        if game_id is not None and not clean_game:
            return []

        now = self._clock()
        with self._lock:
            self._prune_expired_locked(now)
            matches = [
                rec.to_snapshot()
                for rec in self._jobs.values()
                if rec.actor_id == clean_actor
                and (clean_game is None or rec.game_id == clean_game)
                and (include_acknowledged or not rec.acknowledged)
            ]
        matches.sort(key=lambda job: job.started_at, reverse=True)
        return matches

    def acknowledge_job(self, job_id: str, *, actor_id: str) -> CopilotJob | None:
        """Mark a finished job as acknowledged iff it belongs strictly to actor_id."""
        clean_job = str(job_id or "").strip()
        clean_actor = str(actor_id or "").strip()
        if not clean_job or not clean_actor:
            return None
        now = self._clock()
        with self._lock:
            self._prune_expired_locked(now)
            rec = self._jobs.get(clean_job)
            if rec is None or rec.actor_id != clean_actor:
                return None
            if rec.status == "running":
                return None
            rec.acknowledged = True
            return rec.to_snapshot()

    def wait_for_job(
        self,
        job_id: str,
        *,
        actor_id: str,
        timeout: float | None = None,
    ) -> CopilotJob | None:
        """Wait for a job belonging to actor_id to finish and return its latest snapshot."""
        clean_job = str(job_id or "").strip()
        clean_actor = str(actor_id or "").strip()
        if not clean_job or not clean_actor:
            return None
        with self._lock:
            rec = self._jobs.get(clean_job)
            if rec is None or rec.actor_id != clean_actor:
                return None
            event = rec.done_event
        event.wait(timeout=timeout)
        return self.get_job(clean_job, actor_id=clean_actor)

    def _append_bqml_progress(self, job_id: str, step_text: str) -> None:
        masked_step = _mask_and_truncate(
            step_text,
            max_chars=240,
            collapse_whitespace=True,
        )
        if not masked_step:
            return
        with self._lock:
            rec = self._bqml_jobs.get(job_id)
            if rec is None or rec.status != "running":
                return
            if rec.progress_steps and rec.progress_steps[-1] == masked_step:
                return
            rec.progress_steps.append(masked_step)
            if len(rec.progress_steps) > DEFAULT_MAX_PROGRESS_STEPS:
                del rec.progress_steps[: len(rec.progress_steps) - DEFAULT_MAX_PROGRESS_STEPS]

    def submit_bqml_job(
        self,
        *,
        actor_id: str,
        game_id: str,
        project_id: str,
        location: str = "asia-northeast1",
        worker_fn: Callable[..., dict[str, Any] | None],
        error_classifier: Callable[[BaseException], tuple[str, str]] | None = None,
    ) -> BqmlTrainingJob:
        """Submit one background BQML training job per (actor_id, game_id)."""
        clean_actor = _require_non_empty_id(actor_id, "actor_id")
        clean_game = _require_non_empty_id(game_id, "game_id")
        clean_project = _require_non_empty_id(project_id, "project_id")
        clean_location = str(location or "asia-northeast1").strip() or "asia-northeast1"
        if not callable(worker_fn):
            raise TypeError("worker_fn must be callable.")

        accepts_progress = _accepts_progress_callback(worker_fn)
        now = self._clock()
        job_id = f"bqml_{uuid.uuid4().hex[:12]}"
        record = _MutableBqmlJobRecord(
            job_id=job_id,
            actor_id=clean_actor,
            game_id=clean_game,
            project_id=clean_project,
            location=clean_location,
            status="running",
            started_at=now,
        )

        with self._lock:
            if self._shutdown:
                raise RuntimeError("CopilotJobManager has been shut down.")
            self._prune_expired_locked(now)
            for existing in self._bqml_jobs.values():
                if (
                    existing.actor_id == clean_actor
                    and existing.game_id == clean_game
                    and existing.status == "running"
                ):
                    raise DuplicateBqmlJobError(
                        "このテナントでは BigQuery ML の学習がすでに実行中です。"
                        "完了までお待ちください。",
                        active_job_id=existing.job_id,
                    )
            self._evict_capacity_locked(now)
            self._bqml_jobs[job_id] = record
            initial_snapshot = record.to_snapshot()

        def _on_progress(step_text: str) -> None:
            self._append_bqml_progress(job_id, step_text)

        def _execute_bqml() -> None:
            result_summary: dict[str, Any] | None = None
            error_msg = ""
            grant_cmd = ""
            final_status: JobStatus = "failed"
            try:
                raw_result = worker_fn(_on_progress) if accepts_progress else worker_fn()
                if not isinstance(raw_result, dict):
                    error_msg = "BigQuery ML 学習の完了結果を取得できませんでした。"
                else:
                    result_summary = copy.deepcopy(raw_result)
                    final_status = "completed"
            except Exception as exc:
                if callable(error_classifier):
                    try:
                        classified_msg, classified_cmd = error_classifier(exc)
                    except Exception:
                        classified_msg, classified_cmd = str(exc) or type(exc).__name__, ""
                else:
                    classified_msg, classified_cmd = str(exc) or type(exc).__name__, ""
                error_msg = _mask_and_truncate(
                    classified_msg or type(exc).__name__,
                    max_chars=DEFAULT_MAX_ERROR_CHARS,
                    collapse_whitespace=False,
                )
                if not error_msg:
                    error_msg = type(exc).__name__
                grant_cmd = str(classified_cmd or "").replace("\r", " ").replace("\n", " ").strip()
                result_summary = None
                final_status = "failed"
            finally:
                finished_at = self._clock()
                with self._lock:
                    rec = self._bqml_jobs.get(job_id)
                    if rec is not None:
                        rec.status = final_status
                        rec.finished_at = finished_at
                        rec.result_summary = result_summary
                        rec.error_message = error_msg
                        rec.grant_command = grant_cmd
                        rec.done_event.set()
                    else:
                        record.done_event.set()
                    self._bqml_futures.pop(job_id, None)

        try:
            future = self._executor.submit(_execute_bqml)
        except Exception as exc:
            finished_at = self._clock()
            masked_err = _mask_and_truncate(
                str(exc) or type(exc).__name__,
                max_chars=DEFAULT_MAX_ERROR_CHARS,
                collapse_whitespace=False,
            )
            with self._lock:
                rec = self._bqml_jobs.get(job_id)
                if rec is not None:
                    rec.status = "failed"
                    rec.finished_at = finished_at
                    rec.error_message = masked_err
                    rec.done_event.set()
            raise

        with self._lock:
            if job_id in self._bqml_jobs and self._bqml_jobs[job_id].status == "running":
                self._bqml_futures[job_id] = future

        return initial_snapshot

    def get_bqml_job(
        self,
        job_id: str,
        *,
        actor_id: str,
        game_id: str | None = None,
    ) -> BqmlTrainingJob | None:
        """Return BQML job snapshot iff owned by actor_id (and optional game_id)."""
        clean_job = str(job_id or "").strip()
        clean_actor = str(actor_id or "").strip()
        if not clean_job or not clean_actor:
            return None
        clean_game = str(game_id).strip() if game_id is not None else None
        if game_id is not None and not clean_game:
            return None
        now = self._clock()
        with self._lock:
            self._prune_expired_locked(now)
            rec = self._bqml_jobs.get(clean_job)
            if rec is None or rec.actor_id != clean_actor:
                return None
            if clean_game is not None and rec.game_id != clean_game:
                return None
            return rec.to_snapshot()

    def get_active_bqml_job(
        self,
        *,
        actor_id: str,
        game_id: str,
    ) -> BqmlTrainingJob | None:
        """Return the currently running BQML training job for (actor_id, game_id), or None."""
        clean_actor = str(actor_id or "").strip()
        clean_game = str(game_id or "").strip()
        if not clean_actor or not clean_game:
            return None
        now = self._clock()
        with self._lock:
            self._prune_expired_locked(now)
            for rec in self._bqml_jobs.values():
                if (
                    rec.actor_id == clean_actor
                    and rec.game_id == clean_game
                    and rec.status == "running"
                ):
                    return rec.to_snapshot()
            return None

    def list_bqml_jobs(
        self,
        *,
        actor_id: str,
        game_id: str | None = None,
        include_acknowledged: bool = True,
    ) -> list[BqmlTrainingJob]:
        """List non-expired BQML training jobs owned by actor_id (newest first)."""
        clean_actor = str(actor_id or "").strip()
        if not clean_actor:
            return []
        clean_game = str(game_id).strip() if game_id is not None else None
        if game_id is not None and not clean_game:
            return []
        now = self._clock()
        with self._lock:
            self._prune_expired_locked(now)
            matches = [
                rec.to_snapshot()
                for rec in self._bqml_jobs.values()
                if rec.actor_id == clean_actor
                and (clean_game is None or rec.game_id == clean_game)
                and (include_acknowledged or not rec.acknowledged)
            ]
        matches.sort(key=lambda job: job.started_at, reverse=True)
        return matches

    def acknowledge_bqml_job(
        self,
        job_id: str,
        *,
        actor_id: str,
        game_id: str | None = None,
    ) -> BqmlTrainingJob | None:
        """Mark a finished BQML job as acknowledged iff owned by actor_id (and game_id)."""
        clean_job = str(job_id or "").strip()
        clean_actor = str(actor_id or "").strip()
        if not clean_job or not clean_actor:
            return None
        clean_game = str(game_id).strip() if game_id is not None else None
        if game_id is not None and not clean_game:
            return None
        now = self._clock()
        with self._lock:
            self._prune_expired_locked(now)
            rec = self._bqml_jobs.get(clean_job)
            if rec is None or rec.actor_id != clean_actor or rec.status == "running":
                return None
            if clean_game is not None and rec.game_id != clean_game:
                return None
            rec.acknowledged = True
            return rec.to_snapshot()

    def wait_for_bqml_job(
        self,
        job_id: str,
        *,
        actor_id: str,
        timeout: float | None = None,
    ) -> BqmlTrainingJob | None:
        """Wait for a BQML job belonging to actor_id to finish and return its snapshot."""
        clean_job = str(job_id or "").strip()
        clean_actor = str(actor_id or "").strip()
        if not clean_job or not clean_actor:
            return None
        with self._lock:
            rec = self._bqml_jobs.get(clean_job)
            if rec is None or rec.actor_id != clean_actor:
                return None
            event = rec.done_event
        event.wait(timeout=timeout)
        return self.get_bqml_job(clean_job, actor_id=clean_actor)

    def shutdown(self, *, wait: bool = True, cancel_futures: bool = False) -> None:
        """Shut down the underlying ThreadPoolExecutor cleanly."""
        with self._lock:
            self._shutdown = True
            executor = self._executor
        executor.shutdown(wait=wait, cancel_futures=cancel_futures)


def _resolve_shared_manager_state() -> dict[str, Any]:
    """Share process-level singleton state across package and bare import paths."""
    sibling_name = (
        "background_jobs" if __name__ == "ai_demo.background_jobs" else "ai_demo.background_jobs"
    )
    sibling = sys.modules.get(sibling_name)
    if sibling is not None and hasattr(sibling, "_SHARED_MANAGER_STATE"):
        shared = sibling._SHARED_MANAGER_STATE
        if isinstance(shared, dict):
            return shared
    return {"lock": threading.Lock(), "manager": None}


_SHARED_MANAGER_STATE: dict[str, Any] = _resolve_shared_manager_state()


def get_copilot_job_manager() -> CopilotJobManager:
    """Return the process-wide CopilotJobManager singleton."""
    state_lock: threading.Lock = _SHARED_MANAGER_STATE["lock"]
    with state_lock:
        manager = _SHARED_MANAGER_STATE.get("manager")
        if manager is None:
            manager = CopilotJobManager()
            _SHARED_MANAGER_STATE["manager"] = manager
        return manager


def reset_copilot_job_manager(*, wait: bool = False) -> None:
    """Shut down and clear the process-wide CopilotJobManager singleton (for tests)."""
    state_lock: threading.Lock = _SHARED_MANAGER_STATE["lock"]
    with state_lock:
        prev: CopilotJobManager | None = _SHARED_MANAGER_STATE.get("manager")
        _SHARED_MANAGER_STATE["manager"] = None
    if prev is not None:
        prev.shutdown(wait=wait, cancel_futures=True)


__all__ = [
    "DEFAULT_JOB_TTL_SECONDS",
    "DEFAULT_MAX_JOBS",
    "DEFAULT_MAX_WORKERS",
    "ENABLE_BACKGROUND_COPILOT_ENV",
    "BqmlTrainingJob",
    "CopilotJob",
    "CopilotJobManager",
    "DuplicateBqmlJobError",
    "DuplicateSessionJobError",
    "JobStatus",
    "get_copilot_job_manager",
    "is_background_copilot_enabled",
    "reset_copilot_job_manager",
]
