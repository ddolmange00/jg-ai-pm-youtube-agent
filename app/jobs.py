"""게시 작업(job) 실행기.

[댓글 달기] 버튼 → job 생성 → 백그라운드 스레드에서 Playwright 실행 → 대시보드가 0.7초마다 상태를 읽는다.
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Job:
    id: str
    video_id: str
    video_title: str
    profile: str
    text: str
    attempt_id: int
    status: str = "running"          # running | success | failed
    step: str = "queued"
    progress: int = 0
    message: str = "대기 중"
    steps: list[dict[str, Any]] = field(default_factory=list)
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    screenshot: str = ""
    started_at: str = field(default_factory=_now)
    finished_at: str = ""

    def emit(self, step: str, message: str, progress: int, **extra: Any) -> None:
        self.step = step
        self.message = message
        self.progress = max(0, min(100, int(progress)))
        entry = {"step": step, "message": message, "progress": self.progress, "at": _now()}
        if self.steps and self.steps[-1]["step"] == step:
            self.steps[-1] = entry
        else:
            self.steps.append(entry)

    def as_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.id,
            "video_id": self.video_id,
            "video_title": self.video_title,
            "profile": self.profile,
            "text": self.text,
            "status": self.status,
            "step": self.step,
            "progress": self.progress,
            "message": self.message,
            "steps": self.steps[-24:],
            "result": self.result,
            "error": self.error,
            "screenshot": self.screenshot,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class JobRunner:
    def __init__(self, cfg: Any, store: Any, post_fn: Any):
        self.cfg = cfg
        self.store = store
        self.post_fn = post_fn
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._browser_lock = threading.Lock()

    def start(self, *, video_id: str, video_title: str, profile: str, text: str, attempt_id: int) -> Job:
        job = Job(
            id=uuid.uuid4().hex[:12],
            video_id=video_id,
            video_title=video_title,
            profile=profile,
            text=text,
            attempt_id=attempt_id,
        )
        with self._lock:
            self._jobs[job.id] = job
        thread = threading.Thread(target=self._run, args=(job,), daemon=True)
        thread.start()
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def recent(self, limit: int = 8) -> list[dict[str, Any]]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.started_at, reverse=True)
        return [j.as_dict() for j in jobs[:limit]]

    def active(self) -> dict[str, Any] | None:
        with self._lock:
            for job in self._jobs.values():
                if job.status == "running":
                    return job.as_dict()
        return None

    # ── 내부 ─────────────────────────────────────────────
    def _run(self, job: Job) -> None:
        with self._browser_lock:  # 크롬 창을 한 번에 하나만 띄운다
            job.emit("queued", "대기 중", 2)
            try:
                result = self.post_fn(
                    self.cfg,
                    job.profile,
                    job.video_id,
                    job.text,
                    job.emit,
                )
                verified = bool(result.get("verified"))
                job.result = result
                job.progress = 100
                job.step = "done"
                job.message = (
                    "게시 완료 · 내 댓글 확인됨"
                    if result.get("verified")
                    else "게시 요청됨 · 노출 확인 대기"
                )
                self.store.finish_attempt(
                    job.attempt_id,
                    verified,
                    unconfirmed=not verified,
                    reason="" if verified else job.message,
                    screenshot=(result.get("screenshots") or [""])[-1],
                    comment_url=result.get("comment_url", ""),
                    profile=job.profile,
                )
                job.status = "success" if verified else "unconfirmed"
            except Exception as exc:  # noqa: BLE001 - 실패 사유를 그대로 보여준다
                message = getattr(exc, "message", None) or str(exc)
                step = getattr(exc, "step", "") or "error"
                screenshot = getattr(exc, "screenshot", "") or ""
                uncertain = any(s["step"] == "dispatch" for s in job.steps)
                job.step = step or "error"
                job.error = message
                job.message = message.splitlines()[0][:180]
                job.screenshot = screenshot
                job.emit(job.step, job.message, job.progress)
                self.store.finish_attempt(
                    job.attempt_id,
                    False,
                    unconfirmed=uncertain,
                    reason=message[:500],
                    screenshot=screenshot,
                    profile=job.profile,
                )
                job.status = "unconfirmed" if uncertain else "failed"
            finally:
                job.finished_at = _now()
