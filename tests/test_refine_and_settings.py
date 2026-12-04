"""다듬기 버튼(반말/존댓말/짧게/과장 빼기)·모델 선택·추론 수준 설정 테스트.

API 키가 없는 상태(로컬 다듬기)에서도 지시한 톤이 실제로 문장에 반영되는지,
모델별 파라미터(reasoning_effort / thinkingConfig)가 올바르게 실리는지를 고정한다.
"""
from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import ai, rules
from app import main as main_module
from app import youtube

client = TestClient(main_module.app)
ROOT = Path(__file__).resolve().parents[1]


POLITE = (
    "영상에서 30대는 결혼이라는 단어가 계속 따라다닌다는 말이 기억에 남네요. "
    "저도 비슷한 자리에서 오래 서성였습니다. "
    "운명원 연애사주가 이런 걸 어떻게 볼지 궁금해지네요."
)
CASUAL = (
    "영상에서 30대는 결혼이라는 단어가 계속 따라다닌다는 말이 기억에 남더라. "
    "나도 비슷한 자리에서 오래 서성였어. "
    "운명원 연애사주가 이런 걸 어떻게 볼지 궁금하네."
)
CONTEXT = youtube.VideoContext(
    video_id="refinevid01",
    title="30대 직장인 연애 현실 [VLOG]",
    channel="솜찌",
    description="30대 연애의 기준이 어떻게 달라지는지 이야기합니다.",
    transcript_lines=["20대 때는 그냥 좋으면 만났는데 30대는 결혼이라는 단어가 계속 따라다녀요"],
    comments=[],
)


class FakeConfig:
    """ai 함수만 직접 부를 때 쓰는 최소 설정 대역."""

    def __init__(self, **overrides):
        self.values = {
            "comment.min_chars": 40,
            "comment.max_chars": 120,
            "comment.brand": "운명원",
            "ai.provider": "local",
            "ai.reasoning_level": "medium",
            "ai.openai_model": "gpt-4o-mini",
            "ai.gemini_model": "gemini-2.5-flash",
        }
        self.values.update(overrides)

    def get(self, key, default=None):
        return self.values.get(key, default)

    def secret(self, key):
        return ""


# ── 로컬 다듬기 ──────────────────────────────────────────────
def test_local_casual_strips_polite_endings():
    refined, notes = ai._humanize_local(POLITE, CONTEXT, FakeConfig(), instruction="반말로 바꿔 주세요.")
    assert refined != POLITE
    assert "남네요" not in refined and "습니다" not in refined
    assert "궁금해지네" in refined  # '궁금해지네요' → '궁금해지네'
    assert notes
    assert len(refined) >= 40


def test_local_formal_adds_polite_endings():
    refined, notes = ai._humanize_local(CASUAL, CONTEXT, FakeConfig(), instruction="차분한 존댓말로 바꿔 주세요.")
    assert refined != CASUAL
    assert refined.rstrip(" .").endswith(("요", "죠", "니다")) or "요" in refined
    assert "남더라고요" in refined
    assert "서성였어요" in refined
    assert "궁금하네요" in refined
    assert notes


def test_local_shorten_keeps_brand_and_min_length():
    refined, notes = ai._humanize_local(POLITE, CONTEXT, FakeConfig(), instruction="40~70자 정도로 짧게 줄여 주세요.")
    assert len(refined) < len(POLITE)
    assert 40 <= len(refined) <= 120
    assert "운명원" in refined
    assert notes


def test_local_calm_removes_emphasis():
    noisy = "아 진짜 너무 완전 웃프네요... 운명원 연애사주도 궁금하고요. 진짜 이런 장면 오래 남습니다!"
    refined, notes = ai._humanize_local(noisy, CONTEXT, FakeConfig(), instruction="과장된 표현을 줄이고 담담하게 다듬어 주세요.")
    assert "진짜" not in refined
    assert "완전" not in refined
    assert "..." not in refined
    assert notes


def test_local_no_change_reports_note():
    refined, notes = ai._humanize_local(POLITE, CONTEXT, FakeConfig(), instruction="")
    assert refined == rules.normalize(POLITE)
    assert any("그대로" in note for note in notes)


# ── 모델 호출 파라미터 ───────────────────────────────────────
class _Resp:
    status_code = 200
    text = ""

    def __init__(self, content: str = '{"comment": "테스트"}') -> None:
        self._content = content

    def json(self):
        return {
            "choices": [{"message": {"content": self._content}}],
            "candidates": [{"content": {"parts": [{"text": self._content}]}}],
        }


def test_openai_reasoning_model_gets_effort_without_temperature(monkeypatch):
    seen: list[dict] = []

    def fake_post(url, **kwargs):
        seen.append(kwargs["json"])
        return _Resp()

    monkeypatch.setattr(ai.requests, "post", fake_post)
    ai._call_openai("sk-test", "o3-mini", "prompt", reasoning_level="high")
    payload = seen[-1]
    assert payload["reasoning_effort"] == "high"
    assert "temperature" not in payload
    assert "response_format" not in payload


def test_openai_plain_model_keeps_temperature(monkeypatch):
    seen: list[dict] = []

    def fake_post(url, **kwargs):
        seen.append(kwargs["json"])
        return _Resp()

    monkeypatch.setattr(ai.requests, "post", fake_post)
    ai._call_openai("sk-test", "gpt-4o-mini", "prompt", reasoning_level="low")
    payload = seen[-1]
    assert payload["temperature"] == 0.9
    assert payload.get("response_format") == {"type": "json_object"}
    assert "reasoning_effort" not in payload


def test_gemini_25_sends_thinking_budget(monkeypatch):
    seen: list[dict] = []

    def fake_post(url, **kwargs):
        seen.append(kwargs["json"])
        return _Resp()

    monkeypatch.setattr(ai.requests, "post", fake_post)
    ai._call_gemini("key", "gemini-2.5-flash", "prompt", reasoning_level="low")
    assert seen[-1]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}
    ai._call_gemini("key", "gemini-2.5-pro", "prompt", reasoning_level="high")
    assert seen[-1]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 4096}


def test_gemini_other_model_has_no_thinking_config(monkeypatch):
    seen: list[dict] = []

    def fake_post(url, **kwargs):
        seen.append(kwargs["json"])
        return _Resp()

    monkeypatch.setattr(ai.requests, "post", fake_post)
    ai._call_gemini("key", "gemini-2.0-flash", "prompt", reasoning_level="high")
    assert "thinkingConfig" not in seen[-1]["generationConfig"]


def test_gemini_retries_without_thinking_config_on_error(monkeypatch):
    calls: list[dict] = []

    class _Bad:
        status_code = 400
        text = "unsupported thinkingConfig"

        def json(self):  # pragma: no cover - 오류 경로
            return {}

    def fake_post(url, **kwargs):
        calls.append(kwargs["json"])
        return _Bad() if "thinkingConfig" in kwargs["json"]["generationConfig"] else _Resp()

    monkeypatch.setattr(ai.requests, "post", fake_post)
    content, label = ai._call_gemini("key", "gemini-2.5-flash", "prompt")
    assert len(calls) == 2
    assert "thinkingConfig" not in calls[-1]["generationConfig"]
    assert label.startswith("gemini:")


def test_high_critique_skipped_below_high():
    text, notes = ai._high_critique_once(CONTEXT, FakeConfig(**{"ai.reasoning_level": "medium"}), POLITE, provider="openai", key="k")
    assert text == POLITE
    assert notes == []


def test_high_critique_skipped_without_key():
    text, notes = ai._high_critique_once(CONTEXT, FakeConfig(**{"ai.reasoning_level": "high"}), POLITE, provider="openai", key="")
    assert text == POLITE
    assert notes == []


# ── 규칙 점수 ───────────────────────────────────────────────
def test_human_likeness_penalises_new_ai_tells():
    tells = "이 장면은 정말 인상적이네요. 다시 생각해 보게 됩니다. 공감합니다. 운명원 연애사주도 궁금해지네요."
    clean = "연락 기다리는 장면에서 나만 멈춘 거 아니지 싶었어. 운명원 연애사주는 이런 거 어떻게 보려나."
    scored_tells = rules.human_likeness(tells)
    scored_clean = rules.human_likeness(clean)
    assert scored_tells["score"] < scored_clean["score"]
    assert any("감상문" in note or "반복" in note for note in scored_tells["notes"])


# ── API: 다듬기 버튼이 실제로 문장을 바꾼다 ─────────────────
@pytest.fixture()
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(
        main_module.youtube,
        "fetch_context",
        lambda video_id, cfg, **kw: youtube.VideoContext.from_dict(CONTEXT.as_dict()),
    )
    main_module._contexts.clear()
    main_module._cards.clear()
    config_copy = tmp_path / "config.yaml"
    shutil.copy2(ROOT / "config.example.yaml", config_copy)
    original_items = copy.deepcopy(main_module.cfg.get("profiles.items", []))
    original_path = main_module.cfg.path
    original_ai = copy.deepcopy(main_module.cfg.section("ai"))
    monkeypatch.setattr(main_module.cfg, "path", config_copy)
    main_module.cfg.set_secret("OPENAI_API_KEY", "", persist=False)
    main_module.cfg.set_secret("GEMINI_API_KEY", "", persist=False)
    main_module.cfg.set("ai.provider", "local")
    yield {"config": config_copy}
    main_module.cfg.set("profiles.items", original_items, persist=False)
    main_module.cfg.update({"ai": original_ai}, persist=False)
    main_module.cfg.path = original_path


@pytest.mark.parametrize(
    "instruction,must_not_contain",
    [
        ("원문의 뜻은 유지하되, 20대가 친구에게 말하듯 반말로 바꿔 주세요.", "습니다"),
        ("원문의 장면은 유지하고, 40~70자 정도로 짧고 힘 있게 줄여 주세요.", None),
    ],
)
def test_refine_endpoint_changes_text_without_keys(env, instruction, must_not_contain):
    res = client.post(
        "/api/draft/refine",
        json={"video_id": "refinevid01", "text": POLITE, "instruction": instruction, "provider": "local"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["changed"] is True
    assert body["comment"] != POLITE
    assert body["validation"]["ok"] is True
    if must_not_contain:
        assert must_not_contain not in body["comment"]


def test_refine_endpoint_formal_moves_casual_to_polite(env):
    res = client.post(
        "/api/draft/refine",
        json={"video_id": "refinevid01", "text": CASUAL, "instruction": "차분한 존댓말로 바꿔 주세요."},
    )
    body = res.json()
    assert body["changed"] is True
    assert body["comment"].rstrip(" .").endswith(("요", "죠"))


# ── API: 설정 저장·복원·별칭 ────────────────────────────────
def test_settings_endpoint_roundtrip_and_alias(env):
    saved = client.post(
        "/api/settings",
        json={
            "ai_provider": "gemini",
            "ai_gemini_model": "gemini-2.5-pro",
            "ai_openai_model": "o4-mini",
            "ai_reasoning_level": "high",
        },
    )
    assert saved.status_code == 200
    settings = saved.json()["settings"]
    assert settings["ai_provider"] == "gemini"
    assert settings["ai_gemini_model"] == "gemini-2.5-pro"
    assert settings["ai_openai_model"] == "o4-mini"
    assert settings["ai_reasoning_level"] == "high"
    assert "gemini:gemini-2.5-pro" in settings["ai_active"]

    # 파일에 실제로 남고, 두 경로(/api/config, /api/settings) 모두 같은 값을 본다
    text = env["config"].read_text(encoding="utf-8")
    assert "gemini-2.5-pro" in text and "reasoning_level: high" in text
    assert client.get("/api/settings").json()["ai_reasoning_level"] == "high"
    assert client.get("/api/config").json()["ai_gemini_model"] == "gemini-2.5-pro"
    status = client.get("/api/status").json()
    assert status["settings"]["ai_reasoning_level"] == "high"


def test_settings_endpoint_rejects_unknown_values(env):
    bad_provider = client.post("/api/settings", json={"ai_provider": "claude"})
    assert bad_provider.status_code == 400
    bad_level = client.post("/api/settings", json={"ai_reasoning_level": "max"})
    assert bad_level.status_code == 400


def test_config_defaults_include_ai_model_settings():
    data = json.loads(json.dumps(main_module.cfg.section("ai")))
    for key in ("provider", "openai_model", "gemini_model", "reasoning_level"):
        assert key in data
