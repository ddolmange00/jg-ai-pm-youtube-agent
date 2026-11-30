"""API 통합 테스트 — 네트워크·크롬 없이 (검색/초안/규칙/중복/일일 상한/게시 작업)."""
from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app import profiles as profiles_module
from app import youtube

client = TestClient(main_module.app)

CARDS = [
    youtube.VideoCard(
        "freshvid001", "30대 직장인 연애 현실 [VLOG]", "솜찌",
        published_text="10시간 전", view_count=3217, age_hours=10, views_per_hour=321.7,
    ),
    youtube.VideoCard(
        "bigvid00001", "연애 상담 대형 채널", "김켄지",
        published_text="4일 전", view_count=280246, age_hours=96, views_per_hour=2919.2,
    ),
    youtube.VideoCard(
        "slowvid0001", "느리게 크는 영상", "테스트",
        published_text="2일 전", view_count=2000, age_hours=48, views_per_hour=41.6,
    ),
]

CONTEXT = youtube.VideoContext(
    video_id="freshvid001",
    title="30대 직장인 연애 현실 [VLOG]",
    channel="솜찌",
    description="30대 연애의 기준이 어떻게 달라지는지 이야기합니다.",
    transcript_lines=[
        "20대 때는 그냥 좋으면 만났는데 30대는 결혼이라는 단어가 계속 따라다녀요",
        "장기연애를 하다가도 상대가 결혼 생각이 없으면 흔들리더라고요",
    ],
    comments=[
        {"text": "저도 결혼 얘기 나오면 도망가고 싶어요", "likes": 210},
        {"text": "장기연애의 끝은 늘 애매하네요", "likes": 55},
    ],
    view_count=3217,
    sources={"yt_dlp": True, "transcript": True},
)


@pytest.fixture(autouse=True)
def patch_external(monkeypatch):
    """검색·영상 맥락·프로필·게시를 가짜로 바꿔 네트워크 없이 검증한다."""
    def fake_search(queries, limit=12, **kwargs):
        return list(CARDS)

    def fake_fetch_context(video_id, cfg, **kwargs):
        ctx = youtube.VideoContext.from_dict(CONTEXT.as_dict())
        ctx.video_id = video_id
        ctx.title = kwargs.get("fallback_title") or CONTEXT.title
        return ctx

    monkeypatch.setattr(main_module.youtube, "search_many", fake_search)
    monkeypatch.setattr(main_module.youtube, "fetch_context", fake_fetch_context)
    monkeypatch.setattr(
        main_module.profiles,
        "all_status",
        lambda cfg: [
            {"name": "유튜브1", "working_dir": "/tmp/u1", "source_dir": "", "ready": True,
             "logged_in": True, "message": "사용 가능"},
            {"name": "유튜브2", "working_dir": "/tmp/u2", "source_dir": "", "ready": False,
             "logged_in": None, "message": "크롬에 프로필이 없습니다."},
        ],
    )
    monkeypatch.setattr(profiles_module, "assert_ready", lambda cfg, name: (True, "ok"))
    main_module._contexts.clear()
    main_module._cards.clear()
    main_module.store.set_setting("rotation_index", 0)
    main_module.cfg.set("limits.daily_max_comments", 10)

    def fake_post(cfg, profile, video_id, text, emit):
        emit("launch", f"'{profile}' 프로필 여는 중", 5)
        emit("typing", "한 글자씩 입력 중 (5/40)", 60)
        return {
            "ok": True,
            "profile": profile,
            "video_id": video_id,
            "comment_url": f"https://www.youtube.com/watch?v={video_id}&lc=abc",
            "screenshots": ["logs/screenshots/x.png"],
            "verified": True,
        }

    main_module.runner.post_fn = fake_post
    yield
    main_module.runner.post_fn = main_module.post_comment


def test_health():
    assert client.get("/api/health").json()["ok"] is True


def test_index_served():
    response = client.get("/")
    assert response.status_code == 200
    assert "유튜브 댓글 에이전트" in response.text


def test_search_returns_cards_with_fresh_flags():
    res = client.post("/api/videos/search", json={"keyword": "연애", "limit": 12})
    assert res.status_code == 200
    data = res.json()
    assert data["count"] == 3
    fresh = {v["video_id"]: v["fresh"] for v in data["videos"]}
    assert fresh["freshvid001"] is True
    assert fresh["bigvid00001"] is False
    assert fresh["slowvid0001"] is False


def test_fresh_endpoint_filters_by_criteria():
    res = client.post("/api/videos/fresh", json={"keyword": "연애"})
    assert res.status_code == 200
    data = res.json()
    assert data["count"] == 1
    assert data["videos"][0]["video_id"] == "freshvid001"
    assert data["criteria"]["min_views_per_hour"] == 150


def test_from_url():
    res = client.post("/api/videos/from-url", json={"url": "https://youtu.be/freshvid001"})
    assert res.status_code == 200
    assert res.json()["video"]["video_id"] == "freshvid001"
    bad = client.post("/api/videos/from-url", json={"url": "https://example.com/nothing"})
    assert bad.status_code == 400


def test_context_endpoint():
    res = client.get("/api/videos/freshvid01/context")
    assert res.status_code == 200
    data = res.json()
    assert data["transcript_available"] is True
    assert len(data["comments"]) == 2
    assert "30대" in data["anchors"]


def test_draft_is_valid_and_unique():
    res = client.post("/api/draft", json={"video_id": "freshvid001"})
    assert res.status_code == 200
    data = res.json()
    assert data["validation"]["ok"] is True
    assert 40 <= len(data["comment"]) <= 120
    assert "운명원" in data["comment"]
    assert data["provider"] == "local"
    assert data["concern"]


def test_validate_rejects_short_text():
    res = client.post("/api/draft/validate", json={"video_id": "freshvid001", "text": "짧은 댓글"})
    assert res.status_code == 200
    data = res.json()
    assert data["validation"]["ok"] is False
    assert data["posting"]["ok"] is True


def test_comment_rejects_rule_violation():
    res = client.post(
        "/api/comments",
        json={"video_id": "freshvid001", "text": "짧아요", "profile": "auto"},
    )
    assert res.status_code == 422
    detail = res.json()["detail"]
    assert detail["code"] == "rule_violation"
    assert detail["validation"]["ok"] is False


def test_comment_job_success_and_history():
    draft = client.post("/api/draft", json={"video_id": "freshvid001"}).json()
    res = client.post(
        "/api/comments",
        json={"video_id": "freshvid001", "text": draft["comment"], "profile": "auto"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["profile"] in {"유튜브1", "유튜브2"}
    job_id = body["job_id"]

    job: dict[str, Any] = {}
    for _ in range(40):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] != "running":
            break
        time.sleep(0.05)
    assert job["status"] == "success", job
    assert job["progress"] == 100
    assert len(job["steps"]) >= 2

    history = client.get("/api/history").json()
    assert history["today_count"] == 1
    assert history["history"][0]["status"] == "success"
    assert history["history"][0]["video_id"] == "freshvid001"


def test_duplicate_video_blocked():
    draft = client.post("/api/draft", json={"video_id": "freshvid001"}).json()
    client.post("/api/comments", json={"video_id": "freshvid001", "text": draft["comment"]})
    for _ in range(40):
        if main_module.store.has_success("freshvid001"):
            break
        time.sleep(0.05)
    res = client.post(
        "/api/comments",
        json={"video_id": "freshvid001", "text": draft["comment"]},
    )
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "duplicate_video"


def test_daily_limit_blocked():
    main_module.cfg.set("limits.daily_max_comments", 1)
    main_module.store.set_setting("daily_max_comments", 1)
    first = client.post("/api/draft", json={"video_id": "freshvid001"}).json()
    client.post("/api/comments", json={"video_id": "freshvid001", "text": first["comment"]})
    for _ in range(40):
        if main_module.store.has_success("freshvid001"):
            break
        time.sleep(0.05)

    second_video = "bigvid00001"
    draft = client.post("/api/draft", json={"video_id": second_video}).json()
    res = client.post("/api/comments", json={"video_id": second_video, "text": draft["comment"]})
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "daily_limit"
    main_module.cfg.set("limits.daily_max_comments", 10)


def test_config_update_persists_limit():
    res = client.post("/api/config", json={"daily_max_comments": 3, "min_chars": 40, "max_chars": 120})
    assert res.status_code == 200
    assert res.json()["settings"]["daily_max_comments"] == 3
    status = client.get("/api/status").json()
    assert status["daily_max"] == 3
    client.post("/api/config", json={"daily_max_comments": 10})


def test_keys_never_returned():
    res = client.post("/api/keys", json={"provider": "openai", "key": "sk-test-1234", "persist": False})
    assert res.status_code == 200
    assert "sk-test-1234" not in res.text
    status = client.get("/api/status").json()
    assert status["settings"]["ai_keys"]["openai"] is True
    # 테스트 뒤 정리
    main_module.cfg.set_secret("OPENAI_API_KEY", "", persist=False)


# ── 프로필 '창 열기(로그인)' ──────────────────────────────
def test_profile_open_endpoint(monkeypatch):
    calls: list[str] = []

    def fake_open(cfg, name):
        calls.append(name)
        return {
            "ok": True,
            "message": f"'{name}' 크롬 창을 열었습니다.",
            "chrome": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            "working_dir": "/tmp/profiles/유튜브2",
            "command": ["chrome.exe", "--user-data-dir=/tmp/profiles/유튜브2"],
            "pid": 1234,
        }

    monkeypatch.setattr(main_module.profiles, "open_login_window", fake_open)
    res = client.post("/api/profiles/유튜브2/open")
    assert res.status_code == 200, res.text
    body = res.json()
    assert calls == ["유튜브2"]
    assert body["ok"] is True
    assert "크롬 창" in body["message"]
    assert body["chrome"].endswith("chrome.exe")
    assert "--user-data-dir" in body["command"][1]
    assert [p["name"] for p in body["profiles"]] == ["유튜브1", "유튜브2"]


def test_profile_open_endpoint_reports_failure(monkeypatch):
    monkeypatch.setattr(
        main_module.profiles,
        "open_login_window",
        lambda cfg, name: {"ok": False, "message": "크롬 실행 파일을 찾지 못했습니다."},
    )
    res = client.post("/api/profiles/유튜브1/open")
    assert res.status_code == 400
    assert "크롬 실행 파일" in res.json()["detail"]


def test_profile_open_endpoint_requires_configured_profile(monkeypatch):
    """설정에 없는 이름은 실제 프로필 모듈에서 걸러진다(가짜 런처 사용)."""
    spawned: list[list[str]] = []
    monkeypatch.setattr(profiles_module, "chrome_executable", lambda cfg=None: __import__("pathlib").Path("/bin/true"))
    monkeypatch.setattr(profiles_module, "_spawn", lambda cmd, cwd: spawned.append(cmd))
    res = client.post("/api/profiles/없는프로필/open")
    assert res.status_code == 400
    assert spawned == []
