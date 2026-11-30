"""유튜브 데이터 수집.

- 목록: YouTube 검색 결과 HTML(ytInitialData)을 읽어 '최신순' 영상 카드를 만든다. (API 키 불필요)
- 맥락: yt-dlp 로 설명·자막·인기 댓글을 가져온다. (자막이 없으면 제목·설명으로 대체)
- 보조: YouTube Data API v3 키가 있으면 조회수/댓글을 API 로 받아 더 정확하게 만든다.

어떤 경로가 실패해도 예외를 던지지 않고 '무엇이 안 됐는지(notes)'를 남겨
대시보드가 사용자에게 정확히 알려줄 수 있게 한다.
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import requests

from . import rules

YOUTUBE_RESULTS = "https://www.youtube.com/results"
WATCH_URL = "https://www.youtube.com/watch?v={video_id}"
THUMB_URL = "https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
API_BASE = "https://www.googleapis.com/youtube/v3"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    " (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

KOREAN_VIEW_RE = re.compile(r"([\d,\.]+)\s*(억|만|천|K|M)?")
KOREAN_AGE_RE = re.compile(r"(\d+)\s*(초|분|시간|일|주|개월|달|년)\s*전")
SHORTS_RE = re.compile(r"/shorts/")


# ── 자료 구조 ───────────────────────────────────────────────
@dataclass
class VideoCard:
    video_id: str
    title: str
    channel: str = ""
    published_text: str = ""
    view_count: int | None = None
    duration_text: str = ""
    thumbnail: str = ""
    age_hours: float | None = None
    views_per_hour: float | None = None
    fresh: bool = False
    estimated: bool = True
    source: str = "search"

    @property
    def url(self) -> str:
        return WATCH_URL.format(video_id=self.video_id)

    def as_dict(self) -> dict[str, Any]:
        return {
            "video_id": self.video_id,
            "title": self.title,
            "channel": self.channel,
            "published_text": self.published_text,
            "view_count": self.view_count,
            "duration_text": self.duration_text,
            "thumbnail": self.thumbnail or THUMB_URL.format(video_id=self.video_id),
            "age_hours": round(self.age_hours, 2) if self.age_hours is not None else None,
            "views_per_hour": round(self.views_per_hour, 1) if self.views_per_hour is not None else None,
            "fresh": self.fresh,
            "estimated": self.estimated,
            "url": self.url,
        }


@dataclass
class VideoContext:
    video_id: str
    title: str
    channel: str = ""
    description: str = ""
    transcript_lines: list[str] = field(default_factory=list)
    comments: list[dict[str, Any]] = field(default_factory=list)
    view_count: int | None = None
    published_at: str = ""
    duration: int | None = None
    notes: list[str] = field(default_factory=list)
    sources: dict[str, bool] = field(default_factory=dict)

    @property
    def url(self) -> str:
        return WATCH_URL.format(video_id=self.video_id)

    @property
    def transcript_text(self) -> str:
        return "\n".join(self.transcript_lines)

    @property
    def top_comments(self) -> list[str]:
        return [c["text"] for c in self.comments[:8]]

    def evidence_sources(self) -> list[tuple[str, str]]:
        lines = [("자막", line) for line in self.transcript_lines[:60] if len(line.split()) >= 2]
        return lines or [("제목", self.title), ("설명", self.description[:600])]

    def anchors(self, brand: str = "") -> list[str]:
        return rules.build_anchors(
            title=self.title,
            description=self.description,
            transcript_lines=self.transcript_lines[:60],
            comments=self.top_comments,
            brand=brand,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "video_id": self.video_id,
            "title": self.title,
            "channel": self.channel,
            "url": self.url,
            "description": self.description[:2000],
            "transcript_available": bool(self.transcript_lines),
            "transcript_lines": self.transcript_lines[:120],
            "transcript_text": self.transcript_text[:4000],
            "comments": self.comments[:12],
            "view_count": self.view_count,
            "published_at": self.published_at,
            "duration": self.duration,
            "notes": self.notes,
            "sources": self.sources,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VideoContext":
        return cls(
            video_id=data.get("video_id", ""),
            title=data.get("title", ""),
            channel=data.get("channel", ""),
            description=data.get("description", ""),
            transcript_lines=data.get("transcript_lines", []) or [],
            comments=data.get("comments", []) or [],
            view_count=data.get("view_count"),
            published_at=data.get("published_at", ""),
            duration=data.get("duration"),
            notes=data.get("notes", []) or [],
            sources=data.get("sources", {}) or {},
        )


# ── URL · 숫자 파싱 ─────────────────────────────────────────
def parse_video_url(url: str) -> str | None:
    url = (url or "").strip()
    if not url:
        return None
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url):
        return url
    parsed = urllib.parse.urlparse(url if "//" in url else "https://" + url)
    host = (parsed.netloc or "").lower()
    if "youtu.be" in host:
        vid = parsed.path.strip("/").split("/")[0]
        return vid if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or "") else None
    if "youtube.com" in host:
        query = urllib.parse.parse_qs(parsed.query)
        if query.get("v"):
            vid = query["v"][0]
            return vid if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) else None
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live", "v"}:
            vid = parts[1]
            return vid if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) else None
    match = re.search(r"([A-Za-z0-9_-]{11})", url)
    return match.group(1) if match else None


def parse_views(text: str) -> int | None:
    if not text:
        return None
    cleaned = text.replace("조회수", "").replace("회", "").replace("views", "").replace("view", "")
    cleaned = cleaned.replace(" ", "").replace("시청", "")
    match = KOREAN_VIEW_RE.search(cleaned)
    if not match:
        return None
    number = match.group(1).replace(",", "")
    unit = match.group(2) or ""
    try:
        value = float(number)
    except ValueError:
        return None
    multiplier = {"억": 100_000_000, "만": 10_000, "천": 1_000, "K": 1_000, "M": 1_000_000}.get(unit, 1)
    return int(value * multiplier)


def parse_age_hours(text: str) -> float | None:
    if not text:
        return None
    if "방금" in text:
        return 1 / 60
    match = KOREAN_AGE_RE.search(text)
    if not match:
        return None
    amount = float(match.group(1))
    unit = match.group(2)
    hours = {
        "초": 1 / 3600,
        "분": 1 / 60,
        "시간": 1,
        "일": 24,
        "주": 24 * 7,
        "개월": 24 * 30,
        "달": 24 * 30,
        "년": 24 * 365,
    }.get(unit, 1)
    return amount * hours


# ── 검색 (HTML) ─────────────────────────────────────────────
def _session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": UA,
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.6",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
    )
    session.cookies.set("CONSENT", "YES+cb", domain=".youtube.com")
    session.cookies.set("SOCS", "CAI", domain=".youtube.com")
    session.cookies.set("PREF", "hl=ko&gl=KR", domain=".youtube.com")
    return session


def _extract_initial_data(html: str) -> dict[str, Any] | None:
    for needle in ("var ytInitialData = ", "ytInitialData = ", 'window["ytInitialData"] = '):
        index = html.find(needle)
        if index >= 0:
            start = index + len(needle)
            try:
                obj, _end = json.JSONDecoder().raw_decode(html[start:])
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue
    return None


def _walk(node: Any, key: str) -> Iterable[dict[str, Any]]:
    if isinstance(node, dict):
        if key in node and isinstance(node[key], dict):
            yield node[key]
        for value in node.values():
            yield from _walk(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value, key)


def _runs_text(node: dict[str, Any] | None) -> str:
    if not node:
        return ""
    if isinstance(node.get("simpleText"), str):
        return node["simpleText"]
    parts = [run.get("text", "") for run in node.get("runs", []) if isinstance(run, dict)]
    return "".join(parts)


def search_videos(
    keyword: str,
    limit: int = 12,
    *,
    region: str = "KR",
    lang: str = "ko",
    sort: str = "date",
    timeout: int = 20,
) -> list[VideoCard]:
    """검색 결과를 최신순으로 가져온다. (API 키 없이 동작)"""
    params = {
        "search_query": keyword,
        "hl": lang,
        "gl": region,
    }
    if sort == "date":
        params["sp"] = "CAI%3D"  # 업로드 날짜순

    response = _session().get(YOUTUBE_RESULTS, params=params, timeout=timeout)
    response.raise_for_status()
    data = _extract_initial_data(response.text)
    if not data:
        raise RuntimeError("유튜브 검색 결과를 해석하지 못했습니다. 잠시 후 다시 시도해 주세요.")

    cards: list[VideoCard] = []
    seen: set[str] = set()
    for renderer in _walk(data, "videoRenderer"):
        video_id = renderer.get("videoId")
        if not video_id or video_id in seen:
            continue
        seen.add(video_id)
        title = _runs_text(renderer.get("title"))
        if not title:
            continue
        published = _runs_text(renderer.get("publishedTimeText"))
        views_text = _runs_text(renderer.get("viewCountText"))
        duration = _runs_text(renderer.get("lengthText"))
        age_hours = parse_age_hours(published)
        views = parse_views(views_text)
        card = VideoCard(
            video_id=video_id,
            title=title,
            channel=_runs_text(renderer.get("ownerText")) or _runs_text(renderer.get("longBylineText")),
            published_text=published,
            view_count=views,
            duration_text=duration,
            thumbnail=THUMB_URL.format(video_id=video_id),
            age_hours=age_hours,
        )
        if views is not None and age_hours:
            card.views_per_hour = views / max(age_hours, 0.5)
        cards.append(card)
        if len(cards) >= limit:
            break
    return cards


def search_many(queries: Iterable[str], limit: int = 12, **kwargs: Any) -> list[VideoCard]:
    """여러 검색어를 돌려 중복 없이 합친다 (최신순)."""
    merged: list[VideoCard] = []
    seen: set[str] = set()
    for query in queries:
        query = (query or "").strip()
        if not query:
            continue
        try:
            for card in search_videos(query, limit=limit, **kwargs):
                if card.video_id in seen:
                    continue
                seen.add(card.video_id)
                merged.append(card)
        except Exception:
            continue
        if len(merged) >= limit * 2:
            break
    merged.sort(key=lambda c: (c.age_hours if c.age_hours is not None else 10**9))
    return merged[: max(limit * 2, limit)]


# ── yt-dlp 로 설명·자막·댓글 ────────────────────────────────
def _parse_vtt(path: Path) -> list[str]:
    lines: list[str] = []
    seen: set[str] = set()
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith(("WEBVTT", "Kind:", "Language:", "NOTE", "STYLE")):
            continue
        if "-->" in line or line.isdigit() or re.fullmatch(r"\d{2}:\d{2}:\d{2}\.\d{3}", line):
            continue
        line = re.sub(r"<[^>]+>", "", line)
        line = re.sub(r"\[[^\]]*\]", "", line).strip()
        line = re.sub(r"\s+", " ", line)
        if len(line) < 2 or line in seen:
            continue
        seen.add(line)
        lines.append(line)
    return lines


def _yt_dlp_info(video_id: str, cfg: Any, *, comments: bool = True, subtitles: bool = True) -> tuple[dict[str, Any] | None, list[str], list[str]]:
    """yt-dlp 추출. (info, 자막 줄, 메모)"""
    notes: list[str] = []
    try:
        import yt_dlp  # 지연 임포트: 설치 안 되어 있어도 앱이 뜨도록
    except ImportError:
        notes.append("yt-dlp가 설치되어 있지 않아 자막·댓글을 가져오지 못했습니다. (pip install -r requirements.txt)")
        return None, [], notes

    tmpdir = Path(tempfile.mkdtemp(prefix="jgyt-"))
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": int(cfg.get("youtube.timeout", 30)),
        "outtmpl": str(tmpdir / "%(id)s.%(ext)s"),
        "writesubtitles": subtitles,
        "writeautomaticsub": subtitles,
        "subtitleslangs": ["ko", "ko-orig"],
        "subtitlesformat": "vtt",
        "getcomments": comments,
        "extractor_args": {"youtube": {"comment_sort": ["top"], "max_comments": ["25", "all", "25"]}},
    }
    cookie_source = str(cfg.get("youtube.cookies_from_browser", "") or "").strip()
    if cookie_source:
        opts["cookiesfrombrowser"] = (cookie_source,)

    info: dict[str, Any] | None = None
    transcript: list[str] = []
    attempts: list[str | None] = [cookie_source or None]
    if not cookie_source:
        attempts.append("chrome")  # 봇 확인에 막히면 크롬 로그인 쿠키로 한 번 더 시도
    last_error = ""
    for cookie in attempts:
        attempt_opts = dict(opts)
        if cookie:
            attempt_opts["cookiesfrombrowser"] = (cookie,)
        else:
            attempt_opts.pop("cookiesfrombrowser", None)
        try:
            with yt_dlp.YoutubeDL(attempt_opts) as ydl:
                info = ydl.extract_info(WATCH_URL.format(video_id=video_id), download=False)
            if info:
                notes.append("yt-dlp" + (f" (cookies: {cookie})" if cookie else "") + " 로 영상 정보를 읽었습니다.")
                break
        except Exception as exc:  # noqa: BLE001 - 어떤 실패든 사용자에게 이유만 남긴다
            last_error = str(exc)
            continue
    if not info:
        message = last_error
        blocked = "Sign in to confirm" in message or "bot" in message.lower()
        if blocked:
            note = (
                "유튜브가 자동 요청을 봇으로 보고 막았습니다. "
                "크롬에서 유튜브에 로그인돼 있다면 설정의 'yt-dlp 크롬 쿠키'를 chrome 으로 두면 대부분 풀립니다. "
                "지금은 제목·설명만으로 초안을 만듭니다."
            )
            if len(attempts) > 1 and "cookies" in message.lower():
                note += f" (크롬 쿠키 재시도도 실패: {message.splitlines()[-1][:90]})"
            notes.append(note)
        elif message:
            notes.append(f"영상 정보를 가져오지 못했습니다: {message.splitlines()[0][:180]}")
    try:
        if info and subtitles:
            for path in list(tmpdir.glob(f"{video_id}*.vtt")) + list(tmpdir.glob(f"{video_id}*.ko.vtt")):
                transcript = _parse_vtt(path)
                if transcript:
                    break
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    if info and transcript:
        notes = [n for n in notes if not n.startswith("yt-dlp")]
    return info, transcript, notes


def _api_comments(video_id: str, api_key: str, timeout: int = 20) -> list[dict[str, Any]]:
    params = {
        "part": "snippet",
        "videoId": video_id,
        "order": "relevance",
        "maxResults": 20,
        "textFormat": "plainText",
        "key": api_key,
    }
    response = requests.get(f"{API_BASE}/commentThreads", params=params, timeout=timeout)
    response.raise_for_status()
    items = response.json().get("items", [])
    out = []
    for item in items:
        snippet = item.get("snippet", {}).get("topLevelComment", {}).get("snippet", {})
        out.append(
            {
                "author": snippet.get("authorDisplayName", ""),
                "text": (snippet.get("textDisplay") or snippet.get("textOriginal") or "").strip(),
                "likes": snippet.get("likeCount", 0),
                "published_at": snippet.get("publishedAt", ""),
                "source": "api",
            }
        )
    out.sort(key=lambda c: c.get("likes", 0), reverse=True)
    return out


def _api_video(video_id: str, api_key: str, timeout: int = 20) -> dict[str, Any]:
    params = {"part": "snippet,statistics,contentDetails", "id": video_id, "key": api_key}
    response = requests.get(f"{API_BASE}/videos", params=params, timeout=timeout)
    response.raise_for_status()
    items = response.json().get("items", [])
    return items[0] if items else {}


def fetch_context(video_id: str, cfg: Any, *, fallback_title: str = "", fallback_channel: str = "", use_api: bool = True) -> VideoContext:
    """영상 하나의 맥락(제목·설명·자막·인기 댓글)을 모은다."""
    ctx = VideoContext(video_id=video_id, title=fallback_title, channel=fallback_channel)
    api_key = cfg.youtube_api_key() if use_api else ""

    info, transcript, notes = _yt_dlp_info(video_id, cfg)
    ctx.notes.extend(notes)

    if info:
        ctx.title = info.get("title") or ctx.title
        ctx.channel = info.get("channel") or info.get("uploader") or ctx.channel
        ctx.description = info.get("description") or ""
        ctx.view_count = info.get("view_count")
        ctx.duration = info.get("duration")
        timestamp = info.get("timestamp") or info.get("release_timestamp")
        if timestamp:
            ctx.published_at = datetime.fromtimestamp(int(timestamp), tz=timezone.utc).astimezone().isoformat()
        raw_comments = []
        for comment in info.get("comments") or []:
            text = (comment.get("text") or "").strip()
            if not text:
                continue
            raw_comments.append(
                {
                    "author": comment.get("author", ""),
                    "text": text,
                    "likes": comment.get("like_count") or 0,
                    "published_at": comment.get("time_text", ""),
                    "source": "yt-dlp",
                }
            )
        raw_comments.sort(key=lambda c: c.get("likes", 0), reverse=True)
        ctx.comments = raw_comments[:20]
        ctx.sources["yt_dlp"] = True
    else:
        ctx.sources["yt_dlp"] = False

    ctx.transcript_lines = transcript
    ctx.sources["transcript"] = bool(transcript)

    # API 키가 있으면 조회수/댓글을 보강한다
    if api_key:
        try:
            if not ctx.comments:
                ctx.comments = _api_comments(video_id, api_key, int(cfg.get("youtube.timeout", 20)))
                if ctx.comments:
                    ctx.sources["comments_api"] = True
            if not ctx.title or ctx.view_count is None or not ctx.description:
                item = _api_video(video_id, api_key)
                snippet = item.get("snippet", {})
                ctx.title = ctx.title or snippet.get("title", "")
                ctx.channel = ctx.channel or snippet.get("channelTitle", "")
                ctx.description = ctx.description or snippet.get("description", "")
                stats = item.get("statistics", {})
                if stats.get("viewCount"):
                    ctx.view_count = int(stats["viewCount"])
                if snippet.get("publishedAt"):
                    ctx.published_at = snippet["publishedAt"]
        except Exception as exc:  # noqa: BLE001
            ctx.notes.append(f"YouTube API 보강에 실패했습니다: {str(exc)[:120]}")

    if not ctx.comments:
        ctx.notes.append("인기 댓글을 가져오지 못해 제목·설명만으로 초안을 만듭니다.")
    if not ctx.transcript_lines:
        ctx.notes.append("자막이 없어 제목·설명을 근거로 초안을 만듭니다.")

    return ctx


# ── '뜨기 직전' 필터 ────────────────────────────────────────
def fresh_filter(cards: Iterable[VideoCard], cfg: Any) -> list[VideoCard]:
    min_views = int(cfg.get("fresh.min_views", 1000))
    max_views = int(cfg.get("fresh.max_views", 5000))
    min_vph = float(cfg.get("fresh.min_views_per_hour", 150))
    max_age = float(cfg.get("fresh.max_age_hours", 72))

    out: list[VideoCard] = []
    for card in cards:
        if card.view_count is None or card.age_hours is None:
            continue
        if card.age_hours > max_age:
            continue
        if not (min_views <= card.view_count <= max_views):
            continue
        if card.views_per_hour is None:
            card.views_per_hour = card.view_count / max(card.age_hours, 0.5)
        if card.views_per_hour < min_vph:
            continue
        card.fresh = True
        out.append(card)
    out.sort(key=lambda c: -(c.views_per_hour or 0))
    return out


def refine_card(card: VideoCard, ctx: VideoContext) -> VideoCard:
    """yt-dlp 로 정확한 조회수·업로드 시각을 얻으면 추정치를 갱신한다."""
    changed = False
    if ctx.view_count and ctx.view_count != card.view_count:
        card.view_count = ctx.view_count
        changed = True
    if ctx.published_at:
        try:
            published = datetime.fromisoformat(ctx.published_at)
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            hours = (datetime.now(timezone.utc) - published.astimezone(timezone.utc)).total_seconds() / 3600
            card.age_hours = max(hours, 0.1)
            changed = True
        except ValueError:
            pass
    if changed and card.view_count and card.age_hours:
        card.views_per_hour = card.view_count / max(card.age_hours, 0.5)
        card.estimated = False
    return card
