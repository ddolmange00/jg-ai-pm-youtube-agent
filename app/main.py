"""FastAPI 앱: 대시보드 API + 정적 UI."""
from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import ai, profiles, rules, youtube
from .config import BASE_DIR, load_config
from .db import Store
from .jobs import JobRunner
from .poster import PostError, post_comment

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

cfg = load_config()
store = Store(cfg.path_of("db"))
runner = JobRunner(cfg, store, post_comment)

app = FastAPI(title="JG 유튜브 댓글 에이전트", docs_url="/api/docs", redoc_url=None)

_contexts: dict[str, youtube.VideoContext] = {}
_cards: dict[str, youtube.VideoCard] = {}
_context_locks: dict[str, threading.Lock] = {}
_context_guard = threading.Lock()
_rotation_lock = threading.Lock()


# ── 시작 시 저장된 런타임 설정 복원 ────────────────────────
def _restore_settings() -> None:
    daily = store.get_setting("daily_max_comments")
    if daily is not None:
        cfg.set("limits.daily_max_comments", int(daily))
    for key in ("comment.min_chars", "comment.max_chars"):
        value = store.get_setting(key)
        if value is not None:
            cfg.set(key, int(value))


_restore_settings()


# ── 요청 모델 ──────────────────────────────────────────────
class SearchRequest(BaseModel):
    keyword: str = ""
    limit: int = 12


class UrlRequest(BaseModel):
    url: str


class DraftRequest(BaseModel):
    video_id: str
    provider: str = ""
    previous: str = ""
    text: str = ""


class ValidateRequest(BaseModel):
    video_id: str
    text: str


class CommentRequest(BaseModel):
    video_id: str
    text: str
    profile: str = "auto"
    video_title: str = ""


class KeyRequest(BaseModel):
    provider: str  # openai | gemini | youtube
    key: str
    persist: bool = False


class ConfigRequest(BaseModel):
    daily_max_comments: int | None = None
    min_chars: int | None = None
    max_chars: int | None = None
    auto_rotate: bool | None = None
    keyword: str | None = None
    typing_delay_ms: int | None = None
    cookies_from_browser: str | None = None
    ai_provider: str | None = None


# ── 유틸 ───────────────────────────────────────────────────
def _lock_for(video_id: str) -> threading.Lock:
    with _context_guard:
        if video_id not in _context_locks:
            _context_locks[video_id] = threading.Lock()
        return _context_locks[video_id]


def _get_context_sync(
    video_id: str,
    *,
    fallback_title: str = "",
    fallback_channel: str = "",
    refresh: bool = False,
) -> youtube.VideoContext:
    card = _cards.get(video_id)
    title_hint = fallback_title or (card.title if card else "")
    channel_hint = fallback_channel or (card.channel if card else "")
    with _lock_for(video_id):
        ctx = None if refresh else _contexts.get(video_id)
        if ctx is None:
            cached = None if refresh else store.get_video(video_id)
            if cached:
                ctx = youtube.VideoContext.from_dict(cached)
            else:
                ctx = youtube.fetch_context(
                    video_id, cfg, fallback_title=title_hint, fallback_channel=channel_hint
                )
                # 제목·설명·자막·댓글 중 쓸 만한 게 있을 때만 캐시한다
                if ctx.transcript_lines or ctx.comments or ctx.description:
                    store.put_video(video_id, ctx.as_dict())
        if not ctx.title:
            ctx.title = title_hint
        if not ctx.channel:
            ctx.channel = channel_hint
        _contexts[video_id] = ctx
        if card:
            youtube.refine_card(card, ctx)
        return ctx


async def _context(video_id: str, **kwargs: Any) -> youtube.VideoContext:
    return await asyncio.to_thread(_get_context_sync, video_id, **kwargs)


def _card_dict(video_id: str) -> dict[str, Any]:
    card = _cards.get(video_id)
    if card:
        return card.as_dict()
    ctx = _contexts.get(video_id)
    if ctx:
        return youtube.VideoCard(
            video_id=video_id,
            title=ctx.title,
            channel=ctx.channel,
            view_count=ctx.view_count,
            thumbnail=youtube.THUMB_URL.format(video_id=video_id),
        ).as_dict()
    return {"video_id": video_id, "title": "", "url": youtube.WATCH_URL.format(video_id=video_id)}


def _settings_view() -> dict[str, Any]:
    providers = ai.available_providers(cfg)
    return {
        "daily_max_comments": int(cfg.get("limits.daily_max_comments", 10)),
        "min_chars": int(cfg.get("comment.min_chars", 40)),
        "max_chars": int(cfg.get("comment.max_chars", 120)),
        "brand": cfg.get("comment.brand", "운명원"),
        "auto_rotate": bool(cfg.get("profiles.auto_rotate", True)),
        "keyword": cfg.get("search.keyword", "연애"),
        "typing_delay_ms": int(cfg.get("profiles.typing_delay_ms", 90)),
        "cookies_from_browser": str(cfg.get("youtube.cookies_from_browser", "") or ""),
        "ai_provider": str(cfg.get("ai.provider", "") or ""),
        "ai_keys": providers,
        "youtube_api": bool(cfg.youtube_api_key()),
        "fresh": {
            "min_views": int(cfg.get("fresh.min_views", 1000)),
            "max_views": int(cfg.get("fresh.max_views", 5000)),
            "min_views_per_hour": int(cfg.get("fresh.min_views_per_hour", 150)),
            "max_age_hours": int(cfg.get("fresh.max_age_hours", 72)),
        },
        "config_path": str(cfg.path),
        "base_dir": str(BASE_DIR),
    }


# ── 화면 ───────────────────────────────────────────────────
@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "app": "jg-youtube-comment-agent"}


@app.get("/api/status")
def status() -> dict[str, Any]:
    today = store.posting_decision("", int(cfg.get("limits.daily_max_comments", 10))).today_count
    return {
        "today_count": today,
        "daily_max": int(cfg.get("limits.daily_max_comments", 10)),
        "remaining": max(0, int(cfg.get("limits.daily_max_comments", 10)) - today),
        "profiles": profiles.all_status(cfg),
        "settings": _settings_view(),
        "active_job": runner.active(),
        "chrome_running": profiles.is_chrome_running(),
        "chrome_user_data": str(profiles.chrome_user_data_dir() or ""),
    }


@app.get("/api/config")
def get_config() -> dict[str, Any]:
    return _settings_view()


@app.post("/api/config")
async def update_config(payload: ConfigRequest) -> dict[str, Any]:
    if payload.daily_max_comments is not None:
        value = max(1, min(100, int(payload.daily_max_comments)))
        cfg.set("limits.daily_max_comments", value)
        store.set_setting("daily_max_comments", value)
    if payload.min_chars is not None:
        cfg.set("comment.min_chars", max(10, int(payload.min_chars)))
        store.set_setting("comment.min_chars", int(payload.min_chars))
    if payload.max_chars is not None:
        cfg.set("comment.max_chars", max(20, int(payload.max_chars)))
        store.set_setting("comment.max_chars", int(payload.max_chars))
    if payload.auto_rotate is not None:
        cfg.set("profiles.auto_rotate", bool(payload.auto_rotate), persist=True)
    if payload.keyword:
        cfg.set("search.keyword", payload.keyword.strip(), persist=True)
    if payload.typing_delay_ms is not None:
        cfg.set("profiles.typing_delay_ms", max(0, int(payload.typing_delay_ms)), persist=True)
    if payload.cookies_from_browser is not None:
        cfg.set("youtube.cookies_from_browser", payload.cookies_from_browser.strip(), persist=True)
    if payload.ai_provider is not None:
        cfg.set("ai.provider", payload.ai_provider.strip(), persist=True)
    return {"ok": True, "settings": _settings_view()}


@app.post("/api/keys")
def set_keys(payload: KeyRequest) -> dict[str, Any]:
    env_key = {
        "openai": "OPENAI_API_KEY",
        "gemini": "GEMINI_API_KEY",
        "youtube": "YOUTUBE_API_KEY",
    }.get(payload.provider.lower())
    if not env_key:
        raise HTTPException(status_code=400, detail="provider 는 openai / gemini / youtube 중 하나입니다.")
    if not payload.key.strip():
        raise HTTPException(status_code=400, detail="빈 키입니다.")
    cfg.set_secret(env_key, payload.key.strip(), persist=payload.persist)
    return {"ok": True, "settings": _settings_view()}


# ── 프로필 ─────────────────────────────────────────────────
@app.get("/api/profiles")
def get_profiles() -> dict[str, Any]:
    return {"profiles": profiles.all_status(cfg), "chrome_user_data": str(profiles.chrome_user_data_dir() or "")}


@app.post("/api/profiles/{name}/sync")
async def sync_profile(name: str, force: bool = False) -> dict[str, Any]:
    result = await asyncio.to_thread(profiles.sync_profile, cfg, name, force=force)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message", "프로필 복사에 실패했습니다."))
    return {"ok": True, "message": result.get("message", ""), "profiles": profiles.all_status(cfg)}


@app.post("/api/profiles/{name}/open")
async def open_profile(name: str) -> dict[str, Any]:
    """[창 열기(로그인)] — 앱 전용 프로필 폴더로 실제 크롬을 연다(자동화 플래그 없음).

    뜬 창에서 한 번 로그인해 두면 이후 Playwright 게시에도 그 로그인이 유지된다.
    """
    result = await asyncio.to_thread(profiles.open_login_window, cfg, name)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message", "크롬 창을 열지 못했습니다."))
    return {
        "ok": True,
        "message": result.get("message", ""),
        "chrome": result.get("chrome", ""),
        "working_dir": result.get("working_dir", ""),
        "command": result.get("command", []),
        "profiles": profiles.all_status(cfg),
    }


# ── 영상 ───────────────────────────────────────────────────
@app.post("/api/videos/search")
async def search(payload: SearchRequest) -> dict[str, Any]:
    keyword = (payload.keyword or cfg.get("search.keyword", "연애")).strip()
    limit = max(4, min(30, payload.limit or int(cfg.get("search.limit", 12))))
    queries = [keyword]
    for extra in cfg.get("search.queries", []) or []:
        extra = str(extra).strip()
        if extra and extra not in queries:
            queries.append(extra)
    try:
        cards = await asyncio.to_thread(
            youtube.search_many,
            queries,
            limit,
            region=cfg.get("search.region", "KR"),
            lang=cfg.get("search.lang", "ko"),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"유튜브 검색에 실패했습니다: {str(exc)[:200]}") from exc
    for card in cards:
        _cards[card.video_id] = card
    fresh_ids = {c.video_id for c in youtube.fresh_filter(cards, cfg)}
    videos = []
    for card in cards:
        item = card.as_dict()
        item["fresh"] = card.video_id in fresh_ids
        videos.append(item)
    videos.sort(key=lambda v: (v["age_hours"] if v["age_hours"] is not None else 1e9))
    return {"keyword": keyword, "count": len(videos), "videos": videos, "queries": queries}


@app.post("/api/videos/fresh")
async def fresh(payload: SearchRequest) -> dict[str, Any]:
    keyword = (payload.keyword or cfg.get("search.keyword", "연애")).strip()
    queries = [keyword] + [str(q) for q in (cfg.get("search.queries", []) or []) if str(q).strip()]
    limit = max(10, int(cfg.get("search.limit", 12)))
    try:
        cards = await asyncio.to_thread(
            youtube.search_many,
            queries,
            limit,
            region=cfg.get("search.region", "KR"),
            lang=cfg.get("search.lang", "ko"),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"유튜브 검색에 실패했습니다: {str(exc)[:200]}") from exc
    for card in cards:
        _cards.setdefault(card.video_id, card)
    candidates = youtube.fresh_filter(cards, cfg)
    max_candidates = int(cfg.get("fresh.max_candidates", 4))
    candidates = candidates[:max_candidates]
    return {
        "keyword": keyword,
        "criteria": _settings_view()["fresh"],
        "count": len(candidates),
        "scanned": len(cards),
        "videos": [c.as_dict() for c in candidates],
    }


@app.post("/api/videos/from-url")
async def from_url(payload: UrlRequest) -> dict[str, Any]:
    video_id = youtube.parse_video_url(payload.url)
    if not video_id:
        raise HTTPException(status_code=400, detail="유튜브 영상 주소를 해석하지 못했습니다. 예: https://youtu.be/XXXXXXXXXXX")
    card = _cards.get(video_id)
    if not card:
        ctx = await _context(video_id)
        card = youtube.VideoCard(
            video_id=video_id,
            title=ctx.title,
            channel=ctx.channel,
            view_count=ctx.view_count,
            thumbnail=youtube.THUMB_URL.format(video_id=video_id),
            published_text="직접 입력",
            estimated=False,
        )
        if ctx.published_at:
            try:
                from datetime import datetime

                published = datetime.fromisoformat(ctx.published_at)
                card.age_hours = max(
                    (datetime.now(published.tzinfo) - published).total_seconds() / 3600, 0.1
                )
                if ctx.view_count:
                    card.views_per_hour = ctx.view_count / max(card.age_hours, 0.5)
            except Exception:
                pass
        _cards[video_id] = card
    item = card.as_dict()
    item["fresh"] = False
    return {"video": item}


@app.get("/api/videos/{video_id}/context")
async def video_context(video_id: str, refresh: bool = False) -> dict[str, Any]:
    ctx = await asyncio.to_thread(_get_context_sync, video_id, refresh=refresh)
    card = _card_dict(video_id)
    return {
        "video": card,
        "title": ctx.title,
        "description": ctx.description[:600],
        "transcript_available": bool(ctx.transcript_lines),
        "transcript_excerpt": "\n".join(ctx.transcript_lines[:14])[:1400],
        "comments": ctx.comments[:8],
        "notes": ctx.notes,
        "view_count": ctx.view_count,
        "published_at": ctx.published_at,
        "anchors": ctx.anchors(cfg.get("comment.brand", "운명원")),
    }


# ── 초안 ───────────────────────────────────────────────────
@app.post("/api/draft")
async def make_draft(payload: DraftRequest) -> dict[str, Any]:
    ctx = await _context(payload.video_id)
    history = store.recent_texts(30)
    if payload.previous.strip():
        history = [payload.previous.strip(), *history]
    result = await asyncio.to_thread(
        ai.generate_draft, ctx, cfg, history=history, provider=payload.provider
    )
    if payload.text:
        validation = rules.validate_comment(
            payload.text,
            sources=ctx.evidence_sources(),
            anchors=ctx.anchors(cfg.get("comment.brand", "운명원")),
            history=history,
            brand=cfg.get("comment.brand", "운명원"),
            min_chars=int(cfg.get("comment.min_chars", 40)),
            max_chars=int(cfg.get("comment.max_chars", 120)),
        )
        result["validation"] = validation.as_dict()
        result["comment"] = payload.text
    return {
        "video_id": payload.video_id,
        "concern": result.get("concern", ""),
        "comment": result.get("comment", ""),
        "provider": result.get("provider", "local"),
        "validation": result.get("validation", {}),
        "anchors": result.get("anchors", []),
        "notes": result.get("notes", []),
        "transcript_available": bool(ctx.transcript_lines),
        "comments_used": len(ctx.comments),
        "context_notes": ctx.notes,
    }


@app.post("/api/draft/validate")
async def validate_draft(payload: ValidateRequest) -> dict[str, Any]:
    ctx = await _context(payload.video_id)
    result = rules.validate_comment(
        payload.text,
        sources=ctx.evidence_sources(),
        anchors=ctx.anchors(cfg.get("comment.brand", "운명원")),
        history=store.recent_texts(30),
        brand=cfg.get("comment.brand", "운명원"),
        min_chars=int(cfg.get("comment.min_chars", 40)),
        max_chars=int(cfg.get("comment.max_chars", 120)),
    )
    decision = store.posting_decision(payload.video_id, int(cfg.get("limits.daily_max_comments", 10)))
    return {"validation": result.as_dict(), "posting": decision.__dict__}


# ── 게시 ───────────────────────────────────────────────────
def _pick_profile(requested: str) -> str:
    statuses = profiles.all_status(cfg)
    # 폴더가 있고, 로그인이 '아니라고 확인된' 것이 아닌 프로필만 쓴다.
    usable = [p for p in statuses if p["ready"] and p.get("logged_in") is not False]
    if requested and requested != "auto":
        target = next((p for p in statuses if p["name"] == requested), None)
        if not target:
            raise HTTPException(status_code=400, detail=f"'{requested}' 프로필이 설정에 없습니다.")
        if not target["ready"]:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"'{requested}' 프로필이 아직 준비되지 않았습니다. 대시보드에서 "
                    f"'창 열기(로그인)'을 눌러 유튜브에 로그인해 주세요. ({target['message']})"
                ),
            )
        if target.get("logged_in") is False:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"'{requested}' 프로필이 유튜브에 로그인되어 있지 않습니다. "
                    "대시보드에서 '창 열기(로그인)'으로 크롬을 열어 로그인한 뒤 창을 닫고 다시 시도하세요."
                ),
            )
        return requested
    if not usable:
        raise HTTPException(
            status_code=409,
            detail=(
                "사용할 수 있는 크롬 프로필이 없습니다. 대시보드 ③에서 '창 열기(로그인)'을 누른 뒤 "
                "뜬 크롬 창에서 유튜브에 로그인하고, 창을 닫으면 바로 쓸 수 있습니다."
            ),
        )
    if bool(cfg.get("profiles.auto_rotate", True)):
        index = store.next_rotation_index(len(usable))
        return usable[index % len(usable)]["name"]
    return usable[0]["name"]


@app.post("/api/comments")
async def create_comment(payload: CommentRequest) -> dict[str, Any]:
    text = rules.normalize(payload.text)
    if not text:
        raise HTTPException(status_code=400, detail="댓글 내용이 비어 있습니다.")
    ctx = await _context(payload.video_id, fallback_title=payload.video_title)

    if store.has_success(payload.video_id):
        raise HTTPException(status_code=409, detail={"code": "duplicate_video", "message": "이미 게시한 영상입니다."})
    history = store.recent_texts(30)
    validation = rules.validate_comment(
        text,
        sources=ctx.evidence_sources(),
        anchors=ctx.anchors(cfg.get("comment.brand", "운명원")),
        history=history,
        brand=cfg.get("comment.brand", "운명원"),
        min_chars=int(cfg.get("comment.min_chars", 40)),
        max_chars=int(cfg.get("comment.max_chars", 120)),
        extra_forbidden=cfg.get("comment.extra_forbidden", []) or [],
    )
    if not validation.ok:
        raise HTTPException(
            status_code=422,
            detail={"code": "rule_violation", "message": "댓글 규칙을 통과하지 못했습니다.", "validation": validation.as_dict()},
        )

    profile_name = _pick_profile(payload.profile)
    decision, attempt_id = store.reserve_attempt(payload.video_id, ctx.title or payload.video_title,
                                                 profile_name, text, int(cfg.get("limits.daily_max_comments", 10)))
    if not decision.ok:
        raise HTTPException(status_code=409, detail={"code": decision.code, "message": decision.message})
    job = runner.start(
        video_id=payload.video_id,
        video_title=ctx.title or payload.video_title,
        profile=profile_name,
        text=text,
        attempt_id=attempt_id,
    )
    return {"job_id": job.id, "profile": profile_name, "status": job.as_dict()}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str) -> dict[str, Any]:
    job = runner.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    return job.as_dict()


@app.get("/api/jobs")
def jobs() -> dict[str, Any]:
    return {"jobs": runner.recent(), "active": runner.active()}


@app.get("/api/history")
def history(limit: int = 60) -> dict[str, Any]:
    today = store.posting_decision("", int(cfg.get("limits.daily_max_comments", 10))).today_count
    return {
        "history": store.history(limit=max(1, min(200, limit))),
        "today_count": today,
        "daily_max": int(cfg.get("limits.daily_max_comments", 10)),
    }


# ── 정적 파일 ──────────────────────────────────────────────
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

_shot_dir = cfg.path_of("screenshots")
_shot_dir.mkdir(parents=True, exist_ok=True)
_logs_root = _shot_dir.parent
_logs_root.mkdir(parents=True, exist_ok=True)
app.mount("/logs", StaticFiles(directory=str(_logs_root)), name="logs")


@app.exception_handler(PostError)
async def post_error_handler(_request: Any, exc: PostError) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": exc.message})
