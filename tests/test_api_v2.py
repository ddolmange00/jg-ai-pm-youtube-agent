"""댓글 스튜디오 v2 API 테스트 — 페르소나·3안·계정별 초안·다듬기·기록 필터·CSV.

네트워크·크롬 없이 TestClient 로만 돈다. 프로필 추가/수정/삭제는 임시 config.yaml
사본에 저장해 실제 설정 파일을 건드리지 않는다.
"""
from __future__ import annotations

import copy
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import ai as ai_module
from app import main as main_module
from app import profiles as profiles_module
from app import youtube

client = TestClient(main_module.app)

ROOT = Path(__file__).resolve().parents[1]

CONTEXT = youtube.VideoContext(
    video_id="freshvid001",
    title="30대 직장인 연애 현실 [VLOG]",
    channel="솜찌",
    description="30대 연애의 기준이 어떻게 달라지는지 이야기합니다.",
    transcript_lines=[
        "20대 때는 그냥 좋으면 만났는데 30대는 결혼이라는 단어가 계속 따라다녀요",
        "장기연애를 하다가도 상대가 결혼 생각이 없으면 흔들리더라고요",
        "저는 그때 잠수를 당했는데 그게 오래 남았어요",
    ],
    comments=[
        {"text": "저도 결혼 얘기 나오면 도망가고 싶어요", "likes": 210},
        {"text": "장기연애의 끝은 늘 애매하네요", "likes": 55},
    ],
    view_count=3217,
    sources={"yt_dlp": True, "transcript": True},
)

PERSONAS = [
    {"name": "유튜브1", "source_dir": "", "persona": "30대 초반 직장인, 담담한 존댓말"},
    {"name": "유튜브2", "source_dir": "", "persona": "20대 반말, 툴툴대는 친구"},
]


@pytest.fixture()
def env(monkeypatch, tmp_path):
    """가짜 유튜브 + 임시 config.yaml. 끝나면 설정·DB 흔적을 되돌린다."""
    monkeypatch.setattr(
        main_module.youtube,
        "fetch_context",
        lambda video_id, cfg, **kw: youtube.VideoContext.from_dict(CONTEXT.as_dict()),
    )
    monkeypatch.setattr(main_module.profiles, "assert_ready", lambda cfg, name: (True, "ok"))
    monkeypatch.setattr(profiles_module, "assert_ready", lambda cfg, name: (True, "ok"))
    main_module._contexts.clear()
    main_module._cards.clear()

    config_copy = tmp_path / "config.yaml"
    shutil.copy2(ROOT / "config.example.yaml", config_copy)
    original_items = copy.deepcopy(main_module.cfg.get("profiles.items", []))
    original_path = main_module.cfg.path
    monkeypatch.setattr(main_module.cfg, "path", config_copy)
    main_module.cfg.set("profiles.items", copy.deepcopy(PERSONAS), persist=True)
    main_module.cfg.set("limits.daily_max_comments", 10)

    yield {"config": config_copy}

    main_module.cfg.set("profiles.items", original_items, persist=False)
    main_module.cfg.path = original_path


# ── 상태 ────────────────────────────────────────────────────
def test_status_has_stats_and_persona(env):
    data = client.get("/api/status").json()
    assert "stats" in data and "by_day" in data["stats"]
    assert data["profile_stats"] == data["stats"]["by_profile"]
    personas = {p["name"]: p["persona"] for p in data["profiles"]}
    assert personas["유튜브1"].startswith("30대")


# ── 프로필 CRUD ─────────────────────────────────────────────
def test_profile_create_update_delete(env):
    created = client.post("/api/profiles", json={"name": "유튜브9", "persona": "  40대  차분한  존댓말 "})
    assert created.status_code == 200
    names = [p["name"] for p in created.json()["profiles"]]
    assert "유튜브9" in names
    # 공백 정리 + 파일에 실제로 저장됐는지
    saved = env["config"].read_text(encoding="utf-8")
    assert "유튜브9" in saved
    persona = next(p["persona"] for p in created.json()["profiles"] if p["name"] == "유튜브9")
    assert persona == "40대 차분한 존댓말"

    dup = client.post("/api/profiles", json={"name": "유튜브9"})
    assert dup.status_code == 400

    patched = client.patch("/api/profiles/유튜브9", json={"persona": "20대 반말"})
    assert patched.status_code == 200
    assert any(p["persona"] == "20대 반말" for p in patched.json()["profiles"])

    deleted = client.delete("/api/profiles/유튜브9")
    assert deleted.status_code == 200
    assert "유튜브9" not in [p["name"] for p in deleted.json()["profiles"]]


@pytest.mark.parametrize("name", ["", "a" * 21, "bad/name", "공백\t탭"])
def test_profile_create_rejects_bad_names(env, name):
    assert client.post("/api/profiles", json={"name": name}).status_code == 400


def test_profile_patch_and_delete_unknown(env):
    assert client.patch("/api/profiles/없는프로필", json={"persona": "x"}).status_code == 404
    assert client.delete("/api/profiles/없는프로필").status_code == 400
    assert client.post("/api/profiles/없는프로필/sync").status_code == 404
    assert client.post("/api/profiles/없는프로필/open").status_code == 400


# ── 초안·3안·계정별 초안·다듬기 ─────────────────────────────
def test_draft_carries_persona(env):
    data = client.post("/api/draft", json={"video_id": "freshvid001", "profile": "유튜브2"}).json()
    assert data["persona"].startswith("20대 반말")
    assert data["profile"] == "유튜브2"
    assert data["validation"]["ok"] is True
    assert "human" in data["validation"]["stats"]


def test_variants_are_three_distinct_valid_lines(env):
    data = client.post(
        "/api/draft/variants", json={"video_id": "freshvid001", "profile": "유튜브1", "count": 3}
    ).json()
    variants = data["variants"]
    assert len(variants) == 3
    assert all(v["validation"]["ok"] for v in variants)
    texts = [v["comment"] for v in variants]
    assert len(set(texts)) == 3
    assert len({ai_module._lead_signature(t) for t in texts}) == 3


def test_variants_count_is_clamped(env):
    data = client.post("/api/draft/variants", json={"video_id": "freshvid001", "count": 99}).json()
    assert len(data["variants"]) == 5


def test_account_drafts_differ_per_persona(env):
    data = client.post(
        "/api/draft/accounts",
        json={"video_id": "freshvid001", "profiles": ["유튜브1", "유튜브2"]},
    ).json()
    drafts = {d["profile"]: d for d in data["drafts"]}
    assert set(drafts) == {"유튜브1", "유튜브2"}
    assert drafts["유튜브1"]["comment"] != drafts["유튜브2"]["comment"]
    assert all(d["validation"]["ok"] for d in drafts.values())


def test_account_drafts_falls_back_to_configured_profiles(env):
    data = client.post("/api/draft/accounts", json={"video_id": "freshvid001", "profiles": []}).json()
    assert {d["profile"] for d in data["drafts"]} == {"유튜브1", "유튜브2"}


def test_refine_returns_valid_text_and_before_after(env):
    draft = client.post("/api/draft", json={"video_id": "freshvid001", "profile": "유튜브1"}).json()
    data = client.post(
        "/api/draft/refine",
        json={"video_id": "freshvid001", "text": draft["comment"], "profile": "유튜브1", "instruction": "짧게"},
    ).json()
    assert data["validation"]["ok"] is True
    assert "human" in data["validation"]["stats"]
    assert data["before"]["stats"]["human"]["score"] >= 0
    assert isinstance(data["changed"], bool)
    assert 40 <= len(data["comment"]) <= 120


def test_refine_rejects_empty_text(env):
    res = client.post("/api/draft/refine", json={"video_id": "freshvid001", "text": "   "})
    assert res.status_code == 400


def test_refine_keeps_original_when_it_cannot_improve(env):
    text = "짧은 문장이라 규칙을 못 지켜요."
    data = client.post("/api/draft/refine", json={"video_id": "freshvid001", "text": text}).json()
    assert data["comment"] == text
    assert data["changed"] is False


# ── 기록 ────────────────────────────────────────────────────
def _seed_history(rows):
    for video_id, profile, text, status in rows:
        attempt = main_module.store.create_attempt(video_id, f"{video_id} 제목", profile, text)
        ok = status == "success"
        main_module.store.finish_attempt(
            attempt, ok, reason="" if ok else "실패 사유", screenshot=""
        )


def test_history_filters_and_stats(env):
    _seed_history(
        [
            ("vidA0000001", "유튜브1", "첫 번째 댓글 문장입니다.", "success"),
            ("vidB0000001", "유튜브2", "두 번째 댓글 문장입니다.", "failed"),
        ]
    )
    all_rows = client.get("/api/history").json()
    assert all_rows["today_count"] >= 1
    assert {"days", "by_day", "by_profile", "success_rate"} <= set(all_rows["stats"])
    assert all_rows["stats"]["by_profile"]

    success = client.get("/api/history?status=success").json()["history"]
    assert success and all(item["status"] == "success" for item in success)

    by_profile = client.get("/api/history?profile=유튜브2").json()["history"]
    assert by_profile and all(item["profile"] == "유튜브2" for item in by_profile)

    searched = client.get("/api/history?q=두 번째").json()["history"]
    assert searched and "두 번째" in searched[0]["text"]

    # 잘못된 status·limit·offset 은 500 없이 무시/보정된다
    loose = client.get("/api/history?status=bogus&limit=0&offset=-5&days=9999")
    assert loose.status_code == 200
    assert len(loose.json()["history"]) >= 1


def test_history_export_csv(env):
    _seed_history([("vidC0000001", "유튜브1", '쉼표, 따옴표" 들어간 댓글', "success")])
    res = client.get("/api/history/export")
    assert res.status_code == 200
    assert res.content.startswith("\ufeff".encode("utf-8"))          # 엑셀 한글 깨짐 방지
    assert "text/csv" in res.headers["content-type"]
    assert "attachment" in res.headers["content-disposition"]
    body = res.text
    lines = body.splitlines()
    assert lines[0].endswith("화면 캡처")
    assert '따옴표""' in body                                        # CSV 이스케이프


def test_jobs_unknown_job_returns_404(env):
    assert client.get("/api/jobs/does-not-exist").status_code == 404
