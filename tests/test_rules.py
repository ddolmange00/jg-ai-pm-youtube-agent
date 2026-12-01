"""댓글 규칙 검증기 단위 테스트 — 글자수 / 금지어 / 구체성 / 중복 / 브랜드 / 운영 한도."""
from __future__ import annotations

import pytest

from app import rules

ANCHORS = ["30대", "20대", "장기연애", "결혼", "어장", "잠수"]


def validate(text: str, **kwargs):
    params = dict(
        anchors=ANCHORS,
        history=[],
        brand="운명원",
        min_chars=40,
        max_chars=120,
    )
    params.update(kwargs)
    return rules.validate_comment(text, **params)


GOOD = (
    "30대랑 20대 연애가 뭐가 다른지 궁금했는데, 결혼 얘기 나올 때 표정이 확 달라지더라고요. "
    "저도 그 지점에서 많이 멈췄어서 공감했어요. 운명원 연애사주도 한번 봐볼 만하겠네요."
)


def test_good_comment_passes():
    result = validate(GOOD)
    assert result.ok, result.violations
    assert result.stats["chars"] <= 120
    assert "30대" in result.stats["anchors_matched"]


def test_length_too_short():
    result = validate("30대 연애 얘기 공감돼요. 운명원도 궁금하네요.")
    assert not result.ok
    length_check = next(c for c in result.checks if c.key == "length")
    assert not length_check.ok
    assert "부족" in length_check.detail


def test_length_too_long():
    text = "30대 연애 얘기가 계속 생각나서 " * 8 + "운명원도 궁금하네요."
    result = validate(text)
    assert not result.ok
    assert any(c.key == "length" and not c.ok for c in result.checks)


def test_length_counts_spaces():
    text = "가" * 40
    assert rules.char_count(text) == 40
    assert validate(text).checks[0].ok
    assert rules.char_count("  가   나  ") == 3  # 앞뒤 공백 제거 + 내부 공백 1칸


@pytest.mark.parametrize(
    "text",
    [
        "30대 연애 얘기 공감돼요. 자세한 건 https://blog.naver.com/x 참고하세요. 운명원도 궁금하네요.",
        "30대 연애 얘기 공감돼요. 자세한 건 www.example.com 에 있어요. 운명원 연애사주 궁금하네요.",
        "30대 연애 얘기 공감돼요. detail은 youtu.be/abcd1234 봐주세요. 운명원 궁금합니다.",
    ],
)
def test_link_forbidden(text):
    result = validate(text)
    assert not result.ok
    assert any(c.key == "no_link" and not c.ok for c in result.checks)


def test_hashtag_forbidden():
    text = "30대 연애 얘기 공감돼요. #연애 #사주 이런 태그도 붙여볼까요? 운명원도 궁금하네요."
    result = validate(text)
    assert not result.ok
    assert any(c.key == "no_hashtag" and not c.ok for c in result.checks)


@pytest.mark.parametrize(
    "text",
    [
        "30대 연애 얘기 보다가 생각났는데 저는 운명원에서 연애사주 봤는데 진짜 잘 맞더라고요.",
        "20대 때 장기연애 하면서 운명원 사주 받아봤는데 결혼 시기 얘기 다 맞았어요 진짜.",
        "결혼 얘기 나와서 생각났는데 운명원 다녀왔어요. 30대 연애 고민 해결됐습니다.",
        "30대 연애 고민 있으면 운명원 후기 찾아보세요. 저는 만족했습니다.",
    ],
)
def test_fake_review_forbidden(text):
    result = validate(text)
    assert not result.ok
    assert any(c.key == "no_fake_review" and not c.ok for c in result.checks)


def test_brand_mention_required():
    text = "30대랑 20대 연애가 다르다는 얘기, 결혼 앞에서 더 크게 느껴지더라고요. 저도 비슷한 고민 했어요."
    result = validate(text)
    assert not result.ok
    assert any(c.key == "brand" and not c.ok for c in result.checks)


def test_specificity_required():
    text = "연애 얘기 진짜 공감돼요. 저도 비슷한 고민 했는데 마음이 좀 편해졌습니다. 운명원도 궁금하네요."
    result = validate(text)
    assert not result.ok
    assert any(c.key == "specific" and not c.ok for c in result.checks)


def test_specificity_without_context():
    result = validate(GOOD, anchors=[])
    assert not result.ok
    assert any(c.key == "specific" and not c.ok for c in result.checks)


def test_duplicate_history_blocked():
    result = validate(GOOD, history=[GOOD])
    assert not result.ok
    assert any(c.key == "unique" and not c.ok for c in result.checks)


def test_similar_history_blocked():
    near = GOOD.replace("한번", "한 번").replace("공감했어요", "공감했습니다")
    result = validate(GOOD, history=[near])
    assert not result.ok
    assert any(c.key == "unique" and not c.ok for c in result.checks)


def test_different_comment_allowed():
    other = (
        "잠수 타는 사람 붙잡는 장면에서 진짜 답답했어요. 20대 때 저도 똑같았는데 "
        "그때는 그게 사랑인 줄 알았네요. 운명원 연애사주도 궁금해집니다."
    )
    result = validate(other, history=[GOOD])
    assert result.ok, result.violations


def test_contact_and_repeat_blocked():
    assert any(
        c.key == "no_contact" and not c.ok
        for c in validate(GOOD + " 010-1234-5678").checks
    )
    assert any(
        c.key == "no_contact" and not c.ok
        for c in validate(GOOD + " ㅋㅋㅋㅋㅋㅋㅋㅋ").checks
    )


def test_extra_forbidden_words():
    result = validate(GOOD, extra_forbidden=["공감"])
    assert not result.ok
    assert any(c.key == "extra_forbidden" for c in result.checks)


# ── 운영 한도 (중복·일일 상한) ────────────────────────────
def test_posting_duplicate_video():
    decision = rules.evaluate_posting(
        video_id="abc", already_posted=True, today_count=0, daily_max=10
    )
    assert not decision.ok
    assert decision.code == "duplicate_video"


def test_posting_daily_limit():
    decision = rules.evaluate_posting(
        video_id="abc", already_posted=False, today_count=10, daily_max=10
    )
    assert not decision.ok
    assert decision.code == "daily_limit"


def test_posting_allowed():
    decision = rules.evaluate_posting(
        video_id="abc", already_posted=False, today_count=3, daily_max=10
    )
    assert decision.ok


# ── 앵커 추출 ─────────────────────────────────────────────
def test_build_anchors_skips_generic_words():
    anchors = rules.build_anchors(
        title="30대 직장인 연애 현실 [VLOG]",
        description="오늘은 연애 이야기를 합니다.",
        transcript_lines=["저는 20대 때 장기연애를 했어요", "결혼 얘기가 나오면 달라지죠"],
        comments=["공감돼요"],
        brand="운명원",
    )
    assert "30대" in anchors or "직장인" in anchors
    assert "연애" not in anchors
    assert "운명원" not in anchors


def test_evidence_requires_grounded_passage():
    sources = [("자막", "답장이 늦어지면 먼저 연락해도 될지 망설여져요")]
    text = "답장이 늦어지면 먼저 연락해도 될까요. 운명원에서는 이런 타이밍을 어떻게 볼지 궁금해요."
    result = rules.validate_comment(text, sources=sources)
    assert result.ok
    assert result.stats["evidence"]["phrase"] == "답장이 늦어지면 먼저 연락해도 될"
    unrelated = rules.validate_comment(
        "상대 마음이 오락가락하니 답답하네요. 이런 인연을 운명원에서는 어떻게 볼지 궁금해요.",
        anchors=["오락가락"], sources=sources,
    )
    assert not unrelated.ok
    assert not unrelated.stats["evidence"]
