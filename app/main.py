"""FastAPI 앱: 대시보드 API + 정적 UI."""
from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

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
    text: str = ""
    profile: str = ""
    variant: int = 0


class ValidateRequest(BaseModel):
    video_id: str
    text: str


class VariantsRequest(BaseModel):
    video_id: str
    profile: str = ""
    provider: str = ""
    count: int = 3


class AccountsDraftRequest(BaseModel):
    video_id: str
    profiles: list[str] = []
    provider: str = ""


class RefineRequest(BaseModel):
    video_id: str
    text: str
    profile: str = ""
    provider: str = ""
    instruction: str = ""


class ProfileCreate(BaseModel):
    name: str
    persona: str = ""
    open_window: bool = False


class ProfileUpdate(BaseModel):
    persona: str | None = None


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
    ai_openai_model: str | None = None
    ai_gemini_model: str | None = None
    ai_reasoning_level: str | None = None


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
        "ai_provider": str(cfg.get("ai.provider", "auto") or "auto"),
        "ai_openai_model": str(cfg.get("ai.openai_model", "gpt-4o-mini") or "gpt-4o-mini"),
        "ai_gemini_model": str(cfg.get("ai.gemini_model", "gemini-2.5-flash") or "gemini-2.5-flash"),
        "ai_reasoning_level": str(cfg.get("ai.reasoning_level", "medium") or "medium"),
        "ai_active": ai.reasoning_label(cfg),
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


def _persona(name: str) -> str:
    """프로필(계정)에 저장된 말투·페르소나. 설정 한 곳(profiles.items)만 본다."""
    if not name:
        return ""
    return profiles.profile_persona(cfg, name)


def _history_for(profile: str = "") -> list[str]:
    """이 계정의 최근 문장을 앞에 두고, 다른 계정 문장도 중복 검사에 포함한다."""
    all_texts = store.recent_texts(40)
    if not profile:
        return all_texts
    own = store.recent_texts(20, profile=profile)
    rest = [text for text in all_texts if text not in own]
    return own + rest


def _ready_profile_names() -> list[str]:
    statuses = profiles.all_status(cfg)
    ready = [p["name"] for p in statuses if p.get("ready") and p.get("logged_in") is not False]
    return ready or [p["name"] for p in statuses]


def _draft_view(video_id: str, ctx: youtube.VideoContext, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "video_id": video_id,
        "concern": result.get("concern", ""),
        "comment": result.get("comment", ""),
        "provider": result.get("provider", "local"),
        "persona": result.get("persona", ""),
        "validation": result.get("validation", {}),
        "anchors": result.get("anchors", []),
        "notes": result.get("notes", []),
        "transcript_available": bool(ctx.transcript_lines),
        "comments_used": len(ctx.comments),
        "context_notes": ctx.notes,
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
    stats = store.history_stats(7)
    return {
        "today_count": today,
        "daily_max": int(cfg.get("limits.daily_max_comments", 10)),
        "remaining": max(0, int(cfg.get("limits.daily_max_comments", 10)) - today),
        "profiles": profiles.all_status(cfg),
        "settings": _settings_view(),
        "stats": stats,
        "profile_stats": stats.get("by_profile", []),
        "active_job": runner.active(),
        "chrome_running": profiles.is_chrome_running(),
        "chrome_user_data": str(profiles.chrome_user_data_dir() or ""),
    }


@app.get("/api/config")
@app.get("/api/settings")
def get_config() -> dict[str, Any]:
    return _settings_view()


@app.post("/api/config")
@app.post("/api/settings")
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
        provider = payload.ai_provider.strip().lower() or "auto"
        if provider not in {"auto", "openai", "gemini", "local"}:
            raise HTTPException(status_code=400, detail="ai_provider 는 auto/openai/gemini/local 중 하나입니다.")
        cfg.set("ai.provider", provider, persist=True)
    if payload.ai_openai_model is not None:
        cfg.set("ai.openai_model", payload.ai_openai_model.strip() or "gpt-4o-mini", persist=True)
    if payload.ai_gemini_model is not None:
        cfg.set("ai.gemini_model", payload.ai_gemini_model.strip() or "gemini-2.5-flash", persist=True)
    if payload.ai_reasoning_level is not None:
        level = payload.ai_reasoning_level.strip().lower() or "medium"
        if level not in {"low", "medium", "high"}:
            raise HTTPException(status_code=400, detail="ai_reasoning_level 은 low/medium/high 중 하나입니다.")
        cfg.set("ai.reasoning_level", level, persist=True)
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
    if name not in profiles.profile_names(cfg):
        raise HTTPException(status_code=404, detail=f"'{name}' 프로필은 설정(config.yaml profiles.items)에 없습니다.")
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


@app.post("/api/profiles")
async def create_profile(payload: ProfileCreate) -> dict[str, Any]:
    result = profiles.add_profile(cfg, payload.name, payload.persona)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message", "프로필을 추가하지 못했습니다."))
    message = result.get("message", "")
    if payload.open_window:
        opened = await asyncio.to_thread(profiles.open_login_window, cfg, result["name"])
        if opened.get("ok"):
            message += " " + str(opened.get("message", ""))
        else:
            message += " " + str(opened.get("message", "크롬 창은 열지 못했습니다."))
    return {"ok": True, "message": message, "profiles": profiles.all_status(cfg)}


@app.patch("/api/profiles/{name}")
async def patch_profile(name: str, payload: ProfileUpdate) -> dict[str, Any]:
    result = profiles.update_profile(cfg, name, persona=payload.persona)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("message", "프로필을 찾지 못했습니다."))
    return {"ok": True, "message": result.get("message", ""), "profiles": profiles.all_status(cfg)}


@app.delete("/api/profiles/{name}")
async def delete_profile(name: str, delete_folder: bool = False) -> dict[str, Any]:
    result = profiles.remove_profile(cfg, name, delete_folder=delete_folder)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message", "프로필을 삭제하지 못했습니다."))
    return {"ok": True, "message": result.get("message", ""), "profiles": profiles.all_status(cfg)}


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
    history = _history_for(payload.profile)
    persona = _persona(payload.profile)
    result = await asyncio.to_thread(
        ai.generate_draft,
        ctx,
        cfg,
        history=history,
        provider=payload.provider,
        persona=persona,
        variant=payload.variant,
    )
    if payload.text:
        validation = rules.validate_comment(
            payload.text,
            anchors=ctx.anchors(cfg.get("comment.brand", "운명원")),
            history=history,
            brand=cfg.get("comment.brand", "운명원"),
            min_chars=int(cfg.get("comment.min_chars", 40)),
            max_chars=int(cfg.get("comment.max_chars", 120)),
        )
        result["validation"] = validation.as_dict()
        result["comment"] = payload.text
    data = _draft_view(payload.video_id, ctx, result)
    data["profile"] = payload.profile
    return data


@app.post("/api/draft/variants")
async def make_variants(payload: VariantsRequest) -> dict[str, Any]:
    ctx = await _context(payload.video_id)
    history = _history_for(payload.profile)
    variants = await asyncio.to_thread(
        ai.generate_variants,
        ctx,
        cfg,
        count=max(2, min(5, payload.count or 3)),
        persona=_persona(payload.profile),
        history=history,
        provider=payload.provider,
    )
    return {
        "video_id": payload.video_id,
        "profile": payload.profile,
        "persona": _persona(payload.profile),
        "variants": variants,
        "anchors": ctx.anchors(cfg.get("comment.brand", "운명원"))[:12],
        "context_notes": ctx.notes,
    }


@app.post("/api/draft/accounts")
async def make_account_drafts(payload: AccountsDraftRequest) -> dict[str, Any]:
    """계정(프로필)마다 말투가 다른 초안을 한 번에 만든다."""
    ctx = await _context(payload.video_id)
    names = [name for name in payload.profiles if name in profiles.profile_names(cfg)]
    if not names:
        names = _ready_profile_names()
    names = names[:6]
    personas = [(name, _persona(name)) for name in names]
    drafts = await asyncio.to_thread(
        ai.generate_for_personas,
        ctx,
        cfg,
        personas,
        history=store.recent_texts(40),
        provider=payload.provider,
    )
    return {
        "video_id": payload.video_id,
        "drafts": drafts,
        "anchors": ctx.anchors(cfg.get("comment.brand", "운명원"))[:12],
        "context_notes": ctx.notes,
    }


@app.post("/api/draft/refine")
async def refine(payload: RefineRequest) -> dict[str, Any]:
    if not str(payload.text or "").strip():
        raise HTTPException(status_code=400, detail="다듬을 댓글이 비어 있습니다.")
    ctx = await _context(payload.video_id)
    result = await asyncio.to_thread(
        ai.refine_draft,
        ctx,
        cfg,
        payload.text,
        persona=_persona(payload.profile),
        instruction=payload.instruction,
        history=_history_for(payload.profile),
        provider=payload.provider,
    )
    return {"video_id": payload.video_id, "profile": payload.profile, **result}


@app.post("/api/draft/validate")
async def validate_draft(payload: ValidateRequest) -> dict[str, Any]:
    ctx = await _context(payload.video_id)
    result = rules.validate_comment(
        payload.text,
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

    daily_max = int(cfg.get("limits.daily_max_comments", 10))
    availability = store.posting_decision(payload.video_id, daily_max)
    if not availability.ok:
        raise HTTPException(409, {"code": availability.code, "message": availability.message})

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
    decision, attempt_id = store.reserve_attempt(
        payload.video_id, ctx.title or payload.video_title, profile_name, text, daily_max
    )
    if not decision.ok:
        raise HTTPException(409, {"code": decision.code, "message": decision.message})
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
def history(
    limit: int = 60,
    offset: int = 0,
    status: str = "",
    profile: str = "",
    days: int = 0,
    q: str = "",
) -> dict[str, Any]:
    today = store.posting_decision("", int(cfg.get("limits.daily_max_comments", 10))).today_count
    status = status if status in {"success", "failed", "pending", "unconfirmed"} else ""
    items = store.history(
        limit=max(1, min(200, limit)),
        offset=max(0, offset),
        status=status,
        profile=profile,
        days=max(0, min(365, days)),
        q=q,
    )
    return {
        "history": items,
        "stats": store.history_stats(max(7, days or 7)),
        "today_count": today,
        "daily_max": int(cfg.get("limits.daily_max_comments", 10)),
        "filters": {"status": status, "profile": profile, "days": days, "q": q},
    }


@app.get("/api/history/export")
def history_export(
    status: str = "",
    profile: str = "",
    days: int = 0,
    q: str = "",
) -> Response:
    """실행 기록 CSV. 엑셀에서 한글이 깨지지 않도록 UTF-8 BOM 을 붙인다."""
    status = status if status in {"success", "failed", "pending", "unconfirmed"} else ""
    items = store.history(
        limit=5000,
        status=status,
        profile=profile,
        days=max(0, min(365, days)),
        q=q,
    )

    def cell(value: Any) -> str:
        text = str(value or "").replace('"', '""')
        return f'"{text}"'

    lines = ["시각,영상,프로필,댓글,결과,사유,댓글 링크,화면 캡처"]
    for item in items:
        lines.append(
            ",".join(
                cell(value)
                for value in (
                    item.get("posted_at_kst") or item.get("created_at_kst"),
                    item.get("video_title") or item.get("video_id"),
                    item.get("profile"),
                    item.get("text"),
                    {"success": "성공", "failed": "실패", "pending": "진행중", "unconfirmed": "확인 대기"}.get(item.get("status"), item.get("status")),
                    (item.get("reason") or "").split("\n")[0],
                    item.get("comment_url"),
                    item.get("screenshot"),
                )
            )
        )
    body = "\ufeff" + "\n".join(lines) + "\n"
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="jg-comment-history.csv"'},
    )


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
