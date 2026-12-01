"""댓글 규칙 검증기 — 글자수·구체성·중복·금지어·브랜드 유도·운영 한도를 코드로 강제한다.

이 모듈은 순수 함수만 담는다(네트워크·DB 없음). 그래서 단위 테스트로 규칙을 고정할 수 있고,
초안 생성(AI/로컬)과 게시 직전 검사가 **같은 함수**를 통과해야만 댓글이 달린다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Iterable

# ── 금지 패턴 ────────────────────────────────────────────────
URL_RE = re.compile(
    r"(https?://\S+|www\.\S+|"
    r"\b(?:[a-z0-9-]+\.)+(?:com|net|org|kr|co|io|ly|me|be|tv|gg|to|in|app|ai|dev|link|page|site|shop|store|xyz)\b)",
    re.IGNORECASE,
)
HASHTAG_RE = re.compile(r"[#＃]\s*\w+")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"0\d{1,2}[-.\s]?\d{3,4}[-.\s]?\d{4}")
REPEAT_RE = re.compile(r"(.)\1{5,}")

# '운명원을 직접 이용해 본 것처럼' 지어낸 후기 패턴
FAKE_REVIEW_PATTERNS = [
    r"(?:운명원|거기|거기서|그\s*곳|그곳)(?:에서|에|가서|통해|로|으로)?[^.!?\n]{0,14}(?:봤|보았|받았|받아|이용|결제|다녀|해봄)",
    r"(?:나|난|저|저도|저는|내가)\s*[^.!?\n]{0,12}(?:운명원|거기|거기서)[^.!?\n]{0,12}(?:봤|받았|이용|다녀|해봄)",
    r"(?:운명원|연애\s*사주)[^.!?\n]{0,10}(?:후기|리뷰|이용권|할인권|쿠폰|할인\s*코드)",
    r"(?:내|제)\s*(?:사주|연애\s*사주)[^.!?\n]{0,6}(?:봤|받았|보았|받아)",
    r"(?:다녀왔|다녀왔어요|상담\s*받았|상담\s*후)",
    r"(?:실제|직접)\s*(?:이용|사용|결제)\s*(?:후기|해봤)",
]
FAKE_REVIEW_RES = [re.compile(p) for p in FAKE_REVIEW_PATTERNS]

# 구체성 판정에서 빼는 흔한 말 (영상 '어디에나' 나올 수 있는 단어)
STOPWORDS = {
    "연애", "사랑", "사주", "운명", "사람", "생각", "진짜", "정말", "너무", "우리", "그냥", "요즘",
    "영상", "댓글", "오늘", "이거", "저거", "그거", "이런", "저런", "그런", "어떤", "무슨", "뭐가",
    "어떻게", "왜냐", "때문", "경우", "부분", "이야기", "얘기", "얼굴", "마음", "남자", "여자",
    "남자들", "여자들", "친구", "시간", "정도", "느낌", "기분", "다들", "여러분", "구독", "좋아요",
    "그리고", "그래서", "근데", "하지만", "그러면", "이렇게", "저렇게", "그렇게", "합니다", "하는",
    "있어", "없어", "같아", "같다", "한다", "했다", "나는", "내가", "너는", "니가", "제가", "저는",
    "대한", "위한", "있는", "없는", "많이", "조금", "완전", "항상", "계속", "다시", "이번", "지금",
    "여기", "거기", "저기", "이제", "아직", "벌써", "진짜로", "너네", "여러분들", "영상은", "댓글은",
    "운명원", "연애사주", "연애운", "사주팔자", "보세요", "보러", "가보", "가봐", "한번", "한 번",
    "절대", "제일", "때문", "정도", "현실", "이유", "방법", "기준", "장면", "표정", "분위기",
}

TOKEN_RE = re.compile(r"[가-힣A-Za-z0-9]{2,}")
# 앵커로 남겨도 되는 영문 약어(성격 유형 등). URL 조각·채널명은 걸러낸다.
ASCII_ALLOW = {
    "mbti", "intp", "intj", "istp", "isfp", "infp", "enfp", "entp", "estp", "esfp",
    "enfj", "infj", "isfj", "estj", "esfj", "entj", "istj",
}

# 앵커로 쓸 때 어색한 꼬리(조사·어미)를 떼어 낸다. 예: '연애랑' → '연애'(=흔한 말이라 탈락)
PARTICLE_SUFFIXES = (
    "이라는", "라는", "이라", "라고", "이랑", "랑", "으로", "로", "에서", "에게",
    "부터", "까지", "보다", "처럼", "한테", "께서", "은", "는", "이", "가", "을", "를",
    "의", "에", "도", "만", "과", "와", "께", "야",
)
ENDING_SUFFIXES = ("다", "요", "죠", "네", "까", "지", "게", "데", "면", "서", "고", "며", "나")


def _clean_token(token: str) -> str | None:
    """조사·어미를 떼고 앵커로 쓸 만한 단어만 남긴다."""
    token = token.strip()
    for suffix in PARTICLE_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 2:
            token = token[: -len(suffix)]
            break
    if len(token) < 2 or token in STOPWORDS:
        return None
    if token.isascii() and token.lower() not in ASCII_ALLOW:
        return None
    if len(token) >= 3 and token.endswith(ENDING_SUFFIXES):
        return None
    if token.isdigit():
        return None
    return token


@dataclass
class Check:
    key: str
    label: str
    ok: bool
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"key": self.key, "label": self.label, "ok": self.ok, "detail": self.detail}


@dataclass
class ValidationResult:
    ok: bool
    checks: list[Check] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def violations(self) -> list[str]:
        return [c.detail for c in self.checks if not c.ok]

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "checks": [c.as_dict() for c in self.checks],
            "violations": self.violations,
            "stats": self.stats,
        }


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def char_count(text: str) -> int:
    """공백 포함 글자수 (한글 1자 = 1)."""
    return len(normalize(text))


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


# ── 맥락에서 '구체성 앵커' 뽑기 ─────────────────────────────
def build_anchors(
    title: str = "",
    description: str = "",
    transcript_lines: Iterable[str] | None = None,
    comments: Iterable[str] | None = None,
    brand: str = "",
    limit: int = 40,
) -> list[str]:
    """영상 제목·설명·자막·댓글에서 '이 영상에만 나올 만한' 단어를 뽑는다.

    댓글이 이 중 하나라도 실제로 인용하면 '영상 속 구체적 장면/말'을 언급한 것으로 본다.
    """
    weights: dict[str, int] = {}

    def add(text: str, weight: int) -> None:
        for raw_token in TOKEN_RE.findall(text or ""):
            if brand and brand in raw_token:
                continue
            token = _clean_token(raw_token)
            if not token:
                continue
            weights[token] = weights.get(token, 0) + weight

    add(title, 4)                                    # 제목 단어가 가장 강한 앵커
    for line in list(transcript_lines or [])[:80]:
        add(line, 2)                                 # 자막 문장
    add(description, 1)
    for comment in list(comments or [])[:10]:
        add(comment, 1)

    ordered = sorted(weights.items(), key=lambda kv: (-kv[1], -len(kv[0])))
    anchors: list[str] = []
    seen: set[str] = set()
    for token, _score in ordered:
        if token in seen:
            continue
        # 짧은 토큰이 긴 토큰에 포함되면 중복으로 본다 (예: '연애상담' vs '연애상담소')
        if any(token in other for other in anchors):
            continue
        anchors.append(token)
        seen.add(token)
        if len(anchors) >= limit:
            break
    return anchors


def matched_anchors(text: str, anchors: Iterable[str]) -> list[str]:
    squashed = _squash(text)
    hits = [a for a in anchors if a and _squash(a) in squashed]
    # 긴 앵커 우선
    return sorted(set(hits), key=len, reverse=True)


# ── 개별 검사 ────────────────────────────────────────────────
def check_length(text: str, min_chars: int, max_chars: int) -> Check:
    length = char_count(text)
    ok = min_chars <= length <= max_chars
    if ok:
        detail = f"{length}자 (기준 {min_chars}~{max_chars}자)"
    elif length < min_chars:
        detail = f"{length}자 — {min_chars - length}자 부족합니다 (기준 {min_chars}~{max_chars}자)"
    else:
        detail = f"{length}자 — {length - max_chars}자 초과입니다 (기준 {min_chars}~{max_chars}자)"
    return Check("length", f"{min_chars}~{max_chars}자", ok, detail)


def check_specific(text: str, anchors: Iterable[str]) -> Check:
    anchors = list(anchors)
    if not anchors:
        return Check(
            "specific",
            "영상 속 장면·말 언급",
            False,
            "이 영상에서 인용할 소재를 찾지 못했습니다. 자막·설명·댓글이 있는 영상을 고르면 자동으로 채워집니다.",
        )
    hits = matched_anchors(text, anchors)
    if hits:
        return Check("specific", "영상 속 장면·말 언급", True, "인용: " + ", ".join(hits[:3]))
    return Check(
        "specific",
        "영상 속 장면·말 언급",
        False,
        "영상에만 나오는 장면이나 말(예: " + ", ".join(anchors[:3]) + ")을 한 군데 이상 넣어 주세요.",
    )


def check_unique(text: str, history: Iterable[str], threshold: float = 0.8) -> Check:
    target = _squash(text)
    if not target:
        return Check("unique", "영상마다 다른 문장", False, "내용이 비어 있습니다.")
    worst = 0.0
    for prev in history:
        prev_squashed = _squash(prev)
        if not prev_squashed:
            continue
        if prev_squashed == target:
            return Check("unique", "영상마다 다른 문장", False, "이전에 쓴 댓글과 완전히 같습니다.")
        ratio = SequenceMatcher(None, prev_squashed, target).ratio()
        if ratio > worst:
            worst = ratio
    if worst >= threshold:
        return Check(
            "unique",
            "영상마다 다른 문장",
            False,
            f"이전 댓글과 {int(worst * 100)}% 비슷합니다. 문장을 새로 써 주세요.",
        )
    if worst > 0:
        return Check("unique", "영상마다 다른 문장", True, f"이전 댓글과 가장 비슷한 정도 {int(worst * 100)}%")
    return Check("unique", "영상마다 다른 문장", True, "이전 댓글 없음")


def check_links(text: str) -> Check:
    match = URL_RE.search(text)
    if match:
        return Check("no_link", "링크 없음", False, f"링크는 넣을 수 없습니다: {match.group(0)}")
    return Check("no_link", "링크 없음", True, "")


def check_hashtags(text: str) -> Check:
    match = HASHTAG_RE.search(text)
    if match:
        return Check("no_hashtag", "해시태그 없음", False, f"해시태그는 넣을 수 없습니다: {match.group(0)}")
    return Check("no_hashtag", "해시태그 없음", True, "")


def check_fake_review(text: str) -> Check:
    for pattern in FAKE_REVIEW_RES:
        match = pattern.search(text)
        if match:
            return Check(
                "no_fake_review",
                "'운명원' 이용 후기 사칭 없음",
                False,
                f"직접 이용한 것처럼 읽히는 표현이 있습니다: '{match.group(0)}'",
            )
    return Check("no_fake_review", "'운명원' 이용 후기 사칭 없음", True, "")


def check_contact(text: str) -> Check:
    if EMAIL_RE.search(text) or PHONE_RE.search(text):
        return Check("no_contact", "연락처 없음", False, "이메일·전화번호는 넣을 수 없습니다.")
    if REPEAT_RE.search(text):
        return Check("no_contact", "연락처 없음", False, "같은 글자를 6번 이상 반복했습니다.")
    return Check("no_contact", "연락처 없음", True, "")


def check_brand(text: str, brand: str) -> Check:
    if not brand:
        return Check("brand", "브랜드 유도", True, "")
    if brand in _squash(text) or brand in text:
        return Check("brand", f"'{brand}' 유도", True, "")
    return Check("brand", f"'{brand}' 유도", False, f"댓글 어딘가에 '{brand}'가 자연스럽게 들어가야 합니다.")


# ── '사람이 쓴 것처럼' 보이는지 (AI 티 측정) ──────────────────
# 규칙 통과/탈락과는 별개로, 화면에 0~100 점수와 이유를 보여 주기 위한 휴리스틱이다.
# 점수 하나로 사람/봇을 판정하지 않고, '어디를 다듬으면 좋은지'를 알려 주는 용도다.
AI_TELL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"결론적으로|요약하자면|정리하자면"), "설명문 같은 접속어"),
    (re.compile(r"첫째|둘째|셋째"), "목록형 표현"),
    (re.compile(r"도움이\s*(많이\s*)?되었|유익한\s*(정보|영상)|좋은\s*정보\s*감사"), "정보글 상투어"),
    (re.compile(r"많은\s*분들께|여러분께\s*말씀"), "방송 멘트"),
    (re.compile(r"운명원[^.!?\n]{0,30}운명원"), "브랜드 이름 반복"),
    (re.compile(r"[!?]{2,}"), "문장부호 반복"),
    (re.compile(r"매우|굉장히|상당히|정말로"), "과한 부사"),
    (re.compile(r"라고\s*생각합니다|라고\s*느꼈습니다"), "보고서 말투"),
    (re.compile(r"인상적이(네요|에요|었)|인상\s*깊"), "감상문 말투"),
    (re.compile(r"다시\s*생각해\s*보게|생각하게\s*되(네요|었)"), "감상문 말투"),
    (re.compile(r"공감합니다|위로가\s*됩니다|많은\s*도움"), "감상문 말투"),
    (re.compile(r"어떨까요|어떠신가요|해\s*보시는\s*건"), "권유 말투"),
    (re.compile(r"유익한|좋은\s*정보|알찬\s*정보"), "정보글 말투"),
    (re.compile(r"요약하자면|정리하자면|마무리하자면"), "요약체"),
]
LAUGH_RE = re.compile(r"ㅋㅋ+|ㅎㅎ+|ㅠㅠ+|ㅜㅜ+")
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
FORMAL_END_RE = re.compile(r"(습니다|입니다|십시오|하겠습니다)")
SOFT_END_RE = re.compile(r"(어요|아요|네요|죠|거든요|는데요|더라고요|같아요)")


def human_likeness(
    text: str,
    *,
    brand: str = "운명원",
    anchors: Iterable[str] = (),
    min_chars: int = 40,
    max_chars: int = 120,
) -> dict[str, Any]:
    """'사람이 쓴 댓글처럼 보이는 정도'를 0~100으로 보여 준다.

    완벽한 판별기가 아니라 편집 가이드다. 감점 이유(notes)를 함께 돌려주어
    사용자가 어디를 고치면 좋을지 바로 알 수 있게 한다.
    """
    text = normalize(text)
    anchors = list(anchors)
    score = 76
    notes: list[str] = []
    length = char_count(text)

    if min_chars <= length <= max_chars:
        score += 5
    else:
        score -= 20
        notes.append("길이가 규칙 범위를 벗어났어요.")

    sentences = [s for s in re.split(r"[.!?…\n]+", text) if s.strip()]
    if 2 <= len(sentences) <= 4:
        score += 5
    elif len(sentences) == 1 and length > 60:
        score -= 8
        notes.append("한 문장이 길어요. 두세 번 끊으면 훨씬 자연스러워요.")

    laughs = LAUGH_RE.findall(text)
    emojis = EMOJI_RE.findall(text)
    if 1 <= len(laughs) + len(emojis) <= 2:
        score += 6
    elif len(laughs) + len(emojis) >= 4:
        score -= 9
        notes.append("ㅋㅋ·이모지가 많아 가볍게 보일 수 있어요.")

    brand_count = text.count(brand) if brand else 0
    if brand:
        if brand_count == 1:
            score += 4
        elif brand_count == 0:
            score -= 22
            notes.append(f"'{brand}'가 빠졌어요.")
        else:
            score -= 14
            notes.append(f"'{brand}'가 {brand_count}번 나와요. 한 번이면 충분해요.")

    if len(FORMAL_END_RE.findall(text)) >= 2:
        score -= 7
        notes.append("'~습니다'가 반복돼 보고서처럼 읽혀요. '~어요'로 풀어 보세요.")
    if SOFT_END_RE.search(text):
        score += 3
    if "…" in text or "..." in text:
        score += 3
    if "?" in text:
        score += 2
    if any(word in text for word in ("저도", "제가", "나는", "내가")):
        score += 2
    if anchors and matched_anchors(text, anchors):
        score += 4
    else:
        score -= 3

    for pattern, reason in AI_TELL_PATTERNS:
        if pattern.search(text):
            score -= 12
            notes.append(f"{reason}이 보여요.")

    # '~네요'만 세 번 이상 붙이면 오히려 AI 티가 난다
    if text.count("네요") >= 3:
        score -= 12
        notes.append("'~네요'가 세 번 이상 반복돼요.")

    if len(set(re.findall(r"[가-힣]{2,}", text))) <= 3 and length > 50:
        score -= 5
        notes.append("같은 단어가 반복돼요.")

    score = max(0, min(100, int(round(score))))
    if score >= 85:
        label = "사람 같아요"
    elif score >= 70:
        label = "거의 자연스러워요"
    elif score >= 50:
        label = "조금 더 다듬으면 좋아요"
    else:
        label = "AI 티가 나요"
    return {"score": score, "label": label, "notes": notes[:4]}


# ── 종합 ────────────────────────────────────────────────────
def find_evidence(text: str, sources: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Return an actual contiguous phrase and its source, excluding viewer comments."""
    text = normalize(text)
    best = {}
    for label, raw in sources:
        line = normalize(raw)
        if not line:
            continue
        match = SequenceMatcher(None, line, text, autojunk=False).find_longest_match()
        phrase = line[match.a:match.a + match.size].strip()
        if len(phrase) < 6 or (len(phrase.split()) < 2 and phrase != line):
            continue
        if len(phrase) > len(best.get("phrase", "")):
            best = {"source": label, "line": line, "phrase": phrase}
    return best


def validate_comment(
    text: str,
    *,
    anchors: Iterable[str] = (),
    history: Iterable[str] = (),
    brand: str = "운명원",
    min_chars: int = 40,
    max_chars: int = 120,
    extra_forbidden: Iterable[str] = (),
    uniqueness_threshold: float = 0.8,
    sources: Iterable[tuple[str, str]] | None = None,
) -> ValidationResult:
    text = normalize(text)
    checks = [
        check_length(text, min_chars, max_chars),
        check_specific(text, anchors),
        check_unique(text, history, uniqueness_threshold),
        check_links(text),
        check_hashtags(text),
        check_fake_review(text),
        check_contact(text),
        check_brand(text, brand),
    ]
    evidence = find_evidence(text, sources) if sources is not None else {}
    if sources is not None:
        checks[1] = Check(
            "specific", "영상 원문 근거", bool(evidence),
            f"{evidence['source']} · {evidence['phrase']}" if evidence else
            "자막·제목·설명에서 사용한 구체적인 구절을 확인해 주세요.",
        )
    extras = [w for w in extra_forbidden if w and w in text]
    if extras:
        checks.append(Check("extra_forbidden", "추가 금지어 없음", False, "금지어: " + ", ".join(extras)))
    stats = {
        "chars": char_count(text),
        "evidence": evidence,
        "anchors_matched": matched_anchors(text, anchors),
        "human": human_likeness(
            text,
            brand=brand,
            anchors=anchors,
            min_chars=min_chars,
            max_chars=max_chars,
        ),
    }
    return ValidationResult(ok=all(c.ok for c in checks), checks=checks, stats=stats)


# ── 게시 가능 여부 (중복·일일 상한) ─────────────────────────
@dataclass
class PostingDecision:
    ok: bool
    code: str = ""
    message: str = ""
    today_count: int = 0
    daily_max: int = 10


def evaluate_posting(
    *,
    video_id: str,
    already_posted: bool,
    today_count: int,
    daily_max: int,
) -> PostingDecision:
    if already_posted:
        return PostingDecision(
            ok=False,
            code="duplicate_video",
            message="이 영상은 게시됐거나 게시 확인 중입니다.",
            today_count=today_count,
            daily_max=daily_max,
        )
    if today_count >= daily_max:
        return PostingDecision(
            ok=False,
            code="daily_limit",
            message=f"오늘 게시 상한({daily_max}개)에 도달했습니다. 내일 다시 시도하세요.",
            today_count=today_count,
            daily_max=daily_max,
        )
    return PostingDecision(ok=True, today_count=today_count, daily_max=daily_max)
