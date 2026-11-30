"""로컬 생성기·AI 프롬프트 구성 테스트 — 키 없이도 규칙을 지키는 초안이 나오는지."""
from __future__ import annotations

import pytest

from app import ai, rules
from app.config import load_config
from app.youtube import VideoContext

CONFIGS = [
    VideoContext(
        video_id="vid001",
        title="30대 직장인 연애 현실 [VLOG]",
        channel="솜찌",
        description="30대가 되면 연애의 기준이 어떻게 달라지는지 이야기합니다.",
        transcript_lines=[
            "20대 때는 그냥 좋으면 만났는데 30대는 결혼이라는 단어가 계속 따라다녀요",
            "장기연애를 하다가도 상대가 결혼 생각이 없으면 흔들리더라고요",
            "저는 그때 잠수를 당했는데 그게 오래 남았어요",
        ],
        comments=[
            {"text": "저도 결혼 얘기 나오면 도망가고 싶어요", "likes": 210},
            {"text": "장기연애의 끝은 늘 애매하네요", "likes": 55},
        ],
    ),
    VideoContext(
        video_id="vid002",
        title="그런 사람 만나면서까지 연애해야 해? (연애고민상담 2편)",
        channel="홍주",
        description="어장인지 아닌지 헷갈리는 상황에서 기준을 잡는 방법.",
        transcript_lines=[
            "상대가 어장을 치는 건지 그냥 무심한 건지 구분이 안 될 때가 있어요",
            "잠수 타는 사람은 이유를 물어도 답이 없더라고요",
        ],
        comments=[{"text": "어장 관리 당해본 사람만 압니다", "likes": 1200}],
    ),
    VideoContext(
        video_id="vid003",
        title="20대 연애가 어려운 이유",
        channel="김켄지",
        description="",
        transcript_lines=[],
        comments=[],
    ),
    VideoContext(
        video_id="vid004",
        title="썸 탈 때 절대 하면 안 되는 말 3가지",
        channel="연애상담소",
        description="썸 기간에 실수하는 말들",
        transcript_lines=["썸 탈 때는 확신을 주는 말이 제일 중요해요", "밀당은 길어지면 그냥 끝이에요"],
        comments=[{"text": "밀당 하다가 진짜 끝났어요", "likes": 300}],
    ),
]


@pytest.fixture(scope="module")
def cfg():
    return load_config()


@pytest.mark.parametrize("ctx", CONFIGS, ids=[c.video_id for c in CONFIGS])
def test_local_draft_is_valid(ctx, cfg):
    text = ai.compose_local(ctx, cfg)
    result = rules.validate_comment(
        text,
        anchors=ctx.anchors(cfg.get("comment.brand", "운명원")),
        history=[],
        brand=cfg.get("comment.brand", "운명원"),
        min_chars=int(cfg.get("comment.min_chars", 40)),
        max_chars=int(cfg.get("comment.max_chars", 120)),
    )
    assert result.ok, (text, result.violations)
    assert 40 <= len(text) <= 120


def test_local_drafts_differ_between_videos(cfg):
    texts = [ai.compose_local(ctx, cfg) for ctx in CONFIGS]
    assert len(set(texts)) == len(texts)
    # 서로 80% 이상 비슷한 쌍이 없어야 한다
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            ratio = rules.SequenceMatcher(None, texts[i], texts[j]).ratio()
            assert ratio < 0.8, (texts[i], texts[j], ratio)


def test_local_draft_avoids_previous_text(cfg):
    ctx = CONFIGS[0]
    first = ai.compose_local(ctx, cfg)
    second = ai.compose_local(ctx, cfg, history=[first])
    ratio = rules.SequenceMatcher(None, first, second).ratio()
    assert ratio < 0.8, (first, second)


def test_generate_draft_without_key_falls_back_to_local(cfg):
    ctx = CONFIGS[0]
    result = ai.generate_draft(ctx, cfg, history=[], provider="openai")
    # 키가 없으므로 로컬 생성기 결과 + 안내 문구
    assert result["provider"] == "local"
    assert result["validation"]["ok"] is True
    assert any("로컬" in n or "키" in n for n in result["notes"])


def test_concern_is_one_line(cfg):
    ctx = CONFIGS[0]
    concern = ai.local_concern(ctx, ctx.anchors("운명원"))
    assert concern
    assert "\n" not in concern
    assert len(concern) <= 80


def test_prompt_contains_context_and_rules(cfg):
    ctx = CONFIGS[1]
    anchors = ctx.anchors("운명원")
    prompt = ai._context_block(ctx, anchors, ["이전 댓글입니다"], cfg)
    assert "그런 사람 만나면서까지" in prompt
    assert "운명원" in prompt
    assert "인기 댓글" in prompt
    assert "이미 쓴 댓글" in prompt
    assert "40~120자" in prompt


@pytest.mark.parametrize("ctx", CONFIGS)
def test_draft_points_at_actual_video_source(ctx, cfg):
    draft = ai.generate_draft(ctx, cfg, provider="local")
    evidence = draft["validation"]["stats"]["evidence"]
    assert evidence["source"] == ("자막" if ctx.transcript_lines else "제목")
    assert evidence["phrase"] in draft["comment"]
    assert (evidence["source"], evidence["line"]) in ctx.evidence_sources()


def test_audience_reaction_is_not_a_video_quote():
    ctx = CONFIGS[0]
    assert not rules.find_evidence(ctx.comments[0]["text"], ctx.evidence_sources())
