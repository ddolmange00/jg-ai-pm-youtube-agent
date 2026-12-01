"""댓글 초안 생성: OpenAI / Gemini, 그리고 API 키가 없을 때의 로컬 문장 생성기.

중요: AI가 만든 문장이든 로컬 문장이든 **rules.validate_comment 를 통과해야** 화면에 '사용 가능'으로
표시된다. 규칙 위반이면 한 번 교정 요청을 하고, 그래도 안 되면 로컬 생성기로 대체한다.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
from typing import Any, Iterable

import requests

from . import rules

SYSTEM_PROMPT = """당신은 유튜브 연애 고민 영상을 보다가 댓글을 남기는 20~30대 한국인 시청자입니다.
지금 한 영상 아래에 '내가 직접 쓴' 댓글 하나를 남기려 합니다.

[문체 — 실제 한국인 댓글처럼]
- 구어체로 씁니다. '~입니다/~습니다'로 끝나는 보고서 문장은 쓰지 않습니다.
- '그래서, 하지만, 또한, 따라서, 결론적으로'로 문장을 잇지 않습니다. 문장을 끊어 씁니다.
- 문장 길이를 들쭉날쭉하게 섞습니다. 짧은 문장 하나쯤 넣고, 마침표는 생략해도 됩니다.
- ㅋㅋ·ㅠㅠ·… 같은 감정 표현은 0~1회. 이모지는 0~1개.
- 맞춤법이 살짝 흐트러져도 됩니다('완전', '약간', '좀' 정도). 비속어·혐오 표현은 금지.

[구성 — 세 덩어리]
1) 영상 속 장면 하나를 붙잡은 혼잣말 ("아 이 장면에서 나만 멈춘 거 아니지" 같은 톤)
2) 내 생각·상황 한 줄 (겪은 일을 지어내지 말고 '그런 사람 있잖아'처럼 일반화해서)
3) '운명원'에서 연애 사주를 궁금해하는 툭 던지는 말

[참고 문체 예시 — 말투만 참고하고 내용은 베끼지 말 것]
1) 아 이 대사에서 나만 멈춘 거 아니지... 연애할 때마다 같은 자리에서 넘어지는 사람이라 더 와닿음. 운명원 연애사주는 이런 걸 어떻게 보는지 궁금하네
2) 영상 보다가 '그 사람이 문제가 아니라 내가 미련한 거' 이 말에서 한참 멍 때렸어요. 맞는 말인데 인정하기 싫은 거... 운명원에서 보면 언제쯤 정리될지 알려주려나
3) 결혼 얘기 나오면 슬쩍 화제 돌리는 사람 진짜 많더라. 나는 그게 무서워서 먼저 선 긋는 쪽이고. 운명원 연애사주가 그렇게 잘 맞춘다던데 나도 한번 볼까
4) 제목부터 나 얘기 같아서 클릭했음ㅋㅋ 연애할 때마다 똑같은 데서 넘어지는 게 신기하다. 운명원이라는 데서 사주 보면 이 패턴도 짚어주나
5) 선 넘는 사람한테 왜 그렇게까지 맞춰줬나 싶어서 좀 부끄러워졌습니다. 그때는 그게 사랑인 줄 알았는데. 운명원 연애사주가 이런 것도 봐주는지 모르겠네
6) 썸에서 밀당하는 사람 만나면 진짜 진 빼지더라. 이 영상 보면서 내가 왜 그랬나 싶어서 좀 웃팠음. 운명원 사주는 이런 성향도 알려주려나
7) 이 장면... 상대가 말 끝까지 안 듣고 자기가 할 말만 하는 거, 나도 겪어본 유형이라 소름. 운명원에서 연애사주 보면 이런 사람 걸러지는지도 나오나
8) 20대 초에 이런 영상 봤으면 연애를 덜 망쳤을 것 같아요. 이제는 늦은 것 같기도 하고. 운명원 연애사주 한번 재미로 볼까 싶기도
9) 잠수 타는 사람 얘기 나올 때 '아 나 그거 당해봤는데' 싶어서 손가락이 멈췄네. 운명원 같은 데서는 그런 운도 알려주려나
10) 다들 이런 고민 하는구나 싶어서 좀 놀랐음... 나만 이상한 게 아니었네. 운명원 연애사주는 언제 봐야 제일 정확하려나

[금지 — 이 표현이 나오면 실패]
- "~한 점이 인상적이네요", "~에 대해 다시 생각해 보게 됩니다", "공감합니다", "위로가 됩니다", "~해 보시는 건 어떨까요"
- "~네요"를 세 번 이상 반복, "첫째/둘째" 목록, "결론적으로/요약하자면", 교과서식 3문장 구성, 이모지 남발
- "좋은 영상 감사합니다", "많은 도움이 되었어요" 같은 정보글 상투어

[댓글 규칙 — 반드시 지킬 것]
1. 길이: 공백 포함 40~120자. (39자 이하, 121자 이상은 탈락)
2. 그 영상에만 나올 수 있는 구체적인 장면이나 말을 한 군데 이상 자연스럽게 언급. (인용은 따옴표 없이 문장에 녹이기)
3. 다른 영상에 쓴 댓글과 겹치지 않게, 이 영상만의 내용으로 쓸 것.
4. 링크(URL) 금지. 해시태그(#) 금지.
5. '운명원'을 실제로 이용해 본 것처럼 쓰는 후기·평점·할인·쿠폰 언급 금지. (예: "운명원에서 봤는데", "상담 받아봤어요")
6. 마지막은 시청자가 자연스럽게 '운명원'에서 연애 사주를 보고 싶어지도록. 브랜드 이름 '운명원'은 한 번만, 광고 문구처럼 굳지 않게.
7. 반말·존댓말은 말투 지침(있으면)을 따르고, 없으면 영상 댓글 분위기에 맞춥니다.

인기 댓글은 고민과 말투를 이해하는 자료입니다. 영상의 근거는 자막·제목·설명에서 연속된 구절을 원문 그대로 포함하세요.

[출력 형식]
아래 JSON만 출력하세요.
{"concern": "영상 속 고민을 한 줄로 정리(30자 내외)", "comment": "댓글 본문"}
"""


def _clean_json(text: str) -> dict[str, Any] | None:
    text = (text or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{[\s\S]*\}", text)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    return None


def _context_block(
    ctx: Any,
    anchors: list[str],
    history: list[str],
    cfg: Any,
    *,
    persona: str = "",
) -> str:
    brand = cfg.get("comment.brand", "운명원")
    lines = [
        f"영상 제목: {ctx.title}",
        f"채널: {ctx.channel or '알 수 없음'}",
    ]
    if persona:
        lines.append(
            f"이 댓글을 쓰는 사람: {persona}. 이 사람의 나이·상황·말투·관점으로 쓰세요. "
            "다른 계정의 댓글과 인물이 겹치면 안 됩니다."
        )
    if ctx.description:
        lines.append("영상 설명(앞부분): " + ctx.description[:600].replace("\n", " "))
    if ctx.transcript_lines:
        excerpt = " ".join(ctx.transcript_lines[:60])[:1500]
        lines.append("자막 발췌: " + excerpt)
    else:
        lines.append("자막: 없음 (제목·설명만 참고)")
    if ctx.top_comments:
        joined = "\n".join(f"- (좋아요 {c['likes']}) {c['text'][:120]}" for c in ctx.comments[:6])
        lines.append("인기 댓글:\n" + joined)
    if anchors:
        lines.append("이 영상에만 나오는 표현 후보(한 개 이상 인용): " + ", ".join(anchors[:12]))
    if history:
        joined = "\n".join(f"- {t[:100]}" for t in history[:6])
        lines.append("이미 쓴 댓글(문장·소재가 겹치면 안 됨):\n" + joined)
    lines.append(f"브랜드: {brand} (연애 사주를 봐주는 곳, 댓글 마지막에 자연스럽게 유도)")
    tone = cfg.get("comment.tone", "")
    if tone:
        lines.append(f"말투 지침: {tone}")
    lines.append(
        f"길이는 공백 포함 {cfg.get('comment.min_chars', 40)}~{cfg.get('comment.max_chars', 120)}자."
    )
    return "\n".join(lines)


def _is_openai_reasoning_model(model: str) -> bool:
    """reasoning_effort를 지원하는 OpenAI 모델 판별(o1/o3/o4/gpt-5 계열)."""
    name = (model or "").strip().lower()
    return bool(
        re.match(r"^(?:o1|o3|o4)(?:-|$)", name)
        or re.match(r"^gpt-5(?:-|$)", name)
    )


def _normalize_reasoning_level(level: str) -> str:
    level = (level or "medium").strip().lower()
    return level if level in {"low", "medium", "high"} else "medium"


def reasoning_label(cfg: Any) -> str:
    """화면에 표시할 '공급자:모델 · 추론' 문구."""
    provider = pick_provider(cfg)
    level = _normalize_reasoning_level(str(cfg.get("ai.reasoning_level", "medium")))
    if provider == "openai":
        return f"openai:{cfg.get('ai.openai_model', 'gpt-4o-mini')} · {level}"
    if provider == "gemini":
        return f"gemini:{cfg.get('ai.gemini_model', 'gemini-2.5-flash')} · {level}"
    return f"local · {level}"


def _call_openai(
    key: str,
    model: str,
    user_prompt: str,
    timeout: int = 45,
    *,
    system: str = SYSTEM_PROMPT,
    reasoning_level: str = "medium",
) -> tuple[str, str]:
    """OpenAI Chat Completions 호출.

    추론 모델(o1/o3/o4/gpt-5): reasoning_effort 전달, temperature·response_format 생략.
    일반 모델: temperature 사용, JSON 응답 형식 요청.
    """
    model = (model or "gpt-4o-mini").strip()
    level = _normalize_reasoning_level(reasoning_level)
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_prompt},
        ],
    }
    if _is_openai_reasoning_model(model):
        payload["reasoning_effort"] = level
    else:
        payload["temperature"] = 0.9
        payload["response_format"] = {"type": "json_object"}
    response = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json=payload,
        timeout=timeout,
    )
    if response.status_code >= 400:
        # 추론 모델에 reasoning_effort가 안 먹는 경우 한 번만 파라미터를 빼고 재시도
        if "reasoning_effort" in payload:
            payload.pop("reasoning_effort", None)
            response = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
                timeout=timeout,
            )
    if response.status_code >= 400:
        raise RuntimeError(f"OpenAI 오류 {response.status_code}: {response.text[:160]}")
    data = response.json()
    content = data["choices"][0]["message"]["content"]
    return content, f"openai:{model}"


def _call_gemini(
    key: str,
    model: str,
    user_prompt: str,
    timeout: int = 45,
    *,
    system: str = SYSTEM_PROMPT,
    reasoning_level: str = "medium",
) -> tuple[str, str]:
    """Gemini 호출.

    Gemini 2.5 계열: thinkingConfig.thinkingBudget 적용(low=0/medium=1024/high=4096).
    그 외 모델이나 thinkingConfig 오류: thinkingConfig를 빼고 한 번 재시도.
    """
    model = (model or "gemini-2.5-flash").strip()
    level = _normalize_reasoning_level(reasoning_level)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    generation_config: dict[str, Any] = {
        "temperature": 0.9,
        "responseMimeType": "application/json",
    }
    supports_thinking = model.lower().startswith("gemini-2.5")
    if supports_thinking:
        generation_config["thinkingConfig"] = {
            "thinkingBudget": {"low": 0, "medium": 1024, "high": 4096}[level]
        }
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": generation_config,
    }
    response = requests.post(
        url,
        params={"key": key},
        headers={"Content-Type": "application/json"},
        json=payload,
        timeout=timeout,
    )
    if response.status_code >= 400 and "thinkingConfig" in generation_config:
        generation_config.pop("thinkingConfig", None)
        response = requests.post(
            url,
            params={"key": key},
            headers={"Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
        )
    if response.status_code >= 400:
        raise RuntimeError(f"Gemini 오류 {response.status_code}: {response.text[:160]}")
    data = response.json()
    parts = data["candidates"][0]["content"]["parts"]
    content = "".join(p.get("text", "") for p in parts)
    return content, f"gemini:{model}"


# ── 로컬 생성기 (API 키 없이도 규칙을 지키는 문장) ─────────
# 문장은 '인용한 장면 + 내 생각 한 줄 + 운명원 궁금증' 구조로만 조합한다.
TRANSCRIPT_OPENERS = [
    "‘{quote}’ 이 장면에서 나만 멈춘 건 아니지 싶었어요",
    "{quote} — 이 말 듣고 한참 멍했네요",
    "영상에서 ‘{quote}’ 나올 때 화면 밖에서 끄덕였습니다",
    "‘{quote}’ 이 대사가 자꾸 맴돌아서 댓글 씁니다",
    "아 {quote} ... 이 부분은 나도 겪어본 자리라 웃프네요",
    "‘{quote}’ 이 장면 이상하게 오래 남아요",
]
TITLE_OPENERS = [
    "‘{quote}’ 제목부터 내 얘기 같아서 들어왔어요",
    "‘{quote}’ 이 주제는 한참 붙들고 있던 거라 그냥 못 지나갑니다",
    "‘{quote}’ — 요즘 내 상황이라 더 크게 다가오네요",
    "‘{quote}’ 이 얘기 주변에서도 자주 나와서 끝까지 봤습니다",
]
OPENERS = TRANSCRIPT_OPENERS  # 하위 호환
BODIES = [
    "연애할 때마다 같은 자리에서 넘어지는 사람이라 더 와닿네요",
    "맞는 말인데 인정하기 싫어서 살짝 웃팠어요",
    "그때는 그게 사랑인 줄 알았는데 지금 보면 좀 다르네요",
    "이런 얘기 친구랑은 잘 안 하는데 여기서 보니까 덜 답답합니다",
    "나만 이런 건가 싶었는데 다들 비슷하네요",
    "상대 입장에서 한 번 더 생각하게 되더라고요",
]
BRAND_LINES = [
    "운명원 연애사주는 이런 걸 어떻게 볼지 궁금하네요",
    "이런 성향이면 운명원 사주도 한번 재미로 볼 만하겠다 싶네요",
    "언제쯤 정리될지 운명원 연애사주에서 알려주려나 싶고요",
    "운명원 연애사주가 그렇게 잘 맞춘다던데 저도 궁금해지네요",
]

# 반말·친구 말투 계정용 (프로필 페르소나에 '반말'·'친구' 등이 있을 때)
CASUAL_OPENERS = [
    "‘{quote}’ 이 장면에서 나만 멈춘 거 아니지",
    "아 {quote} ... 이 말 듣고 좀 멍했어",
    "영상에서 ‘{quote}’ 나올 때 완전 끄덕였음",
    "‘{quote}’ 이거 나만 공감하는 거 아니지ㅋㅋ",
    "‘{quote}’ 이 대사 아직도 맴돈다",
]
CASUAL_BODIES = [
    "연애할 때마다 같은 자리에서 넘어지는 사람이라 더 와닿더라",
    "맞는 말인데 인정하기 싫어서 살짝 웃팠음",
    "그때는 그게 사랑인 줄 알았는데 지금 보면 좀 다르더라",
    "이런 얘기 친구랑은 잘 안 하는데 여기서 보니 덜 답답함",
    "나만 이런 건가 싶었는데 다들 비슷하네",
]
CASUAL_BRAND_LINES = [
    "운명원 연애사주는 이런 거 대체 어떻게 보는지 궁금하네",
    "이런 성향이면 운명원 사주도 한번 볼 만하겠다 싶어",
    "언제쯤 정리될지 운명원 연애사주에서 알려주려나",
    "운명원 연애사주 그렇게 잘 맞춘다던데 나도 궁금해지네",
]

PERSONA_CASUAL_HINTS = ("반말", "친구", "10대", "20대 초", "캐주얼", "편한")
PERSONA_FORMAL_HINTS = ("존댓말", "차분", "직장", "30대", "40대", "정중")


def persona_style(persona: str) -> str:
    text = (persona or "").lower()
    if any(hint in text for hint in PERSONA_CASUAL_HINTS):
        return "casual"
    if any(hint in text for hint in PERSONA_FORMAL_HINTS):
        return "formal"
    return "neutral"


def _seed(video_id: str, history: list[str], *, persona: str = "", variant: int = 0) -> random.Random:
    key = f"{video_id}|{len(history)}|{persona}|{variant}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return random.Random(int(digest[:8], 16))


def _clean_title(title: str, limit: int = 32) -> str:
    title = re.split(r"[|｜]", title or "")[0]
    title = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", title)
    title = re.sub(r"#\S+", " ", title)
    title = re.sub(r"\s+\d{1,3}$", "", title)  # '상담 1' 같은 회차 번호 꼬리
    title = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]", "", title)
    title = re.sub(r"[#\"“”'|<>…·•]", " ", title)
    title = re.sub(r"\s+", " ", title).strip(" .")
    if len(title) > limit:
        cut = title[:limit]
        cut = cut.rsplit(" ", 1)[0] if " " in cut else cut
        title = cut.strip(" .,")
    return title


def _short_quote(text: str, limit: int = 24) -> str:
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", text or "")
    text = re.sub(r"[#\"“”'|<>]", " ", text)
    text = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]", "", text)
    text = re.sub(r"\s+", " ", text).strip(" .,·•")

    # 자막은 대개 '…요'로 끝나므로 문장 꼬리를 다듬는다
    text = re.sub(r"(이에요|예요|에요|습니다|니다|어요|아요|해요|네요|거든요|는데요|죠|요)[.!?]?$", "", text).strip()
    if len(text) > limit:
        cut = text[:limit]
        cut = cut.rsplit(" ", 1)[0] if " " in cut else cut
        text = cut.strip(" .,")
    # 잘린 자리에 조사·연결어미가 남으면 한 번 더 벗긴다 (예: '…만났는데 30대는' → '…30대')
    for suffix in (
        "에서는", "에서", "에게", "한테", "으로", "부터", "까지", "처럼", "보다", "라고",
        "는데", "지만", "으면", "라도", "하고", "은", "는", "이", "가", "을", "를",
        "도", "만", "에", "와", "과", "로", "의",
    ):
        if text.endswith(suffix) and len(text) - len(suffix) >= 6:
            text = text[: -len(suffix)].rstrip()
            break
    return text.strip(" .,·•")


def _pick_quote(ctx: Any, anchors: list[str], rng: random.Random) -> tuple[str, str]:
    """댓글에 인용할 '영상 속 구체적 장면/말' 한 조각과 그 출처(kind)를 고른다."""
    quotes: list[str] = []
    for line in list(ctx.transcript_lines)[:60]:
        quote = _short_quote(line)
        if len(quote) >= 6 and rules.matched_anchors(quote, anchors):
            quotes.append(quote)
    if quotes:
        return rng.choice(quotes[:10]), "transcript"

    title_quote = _short_quote(_clean_title(ctx.title, 40), 26)
    if title_quote and rules.matched_anchors(title_quote, anchors):
        return title_quote, "title"
    if anchors:
        return anchors[0], "anchor"
    return title_quote or "이 영상", "title"


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def local_concern(ctx: Any, anchors: list[str]) -> str:
    """영상 속 고민을 한 줄로. (제목이 질문이면 질문을 고민 문장으로 바꾼다)"""
    title = _clean_title(ctx.title, 40)
    if title.endswith("?"):
        core = title.rstrip("? ").strip()
        if core.endswith("해야 해"):
            return _one_line(f"{core[:-len('해야 해')]}해야 하는지에 대한 고민")
        if core.endswith("할 수 있을까"):
            return _one_line(f"{core[:-len('할 수 있을까')]}할 수 있을지에 대한 고민")
        for suffix in ("인가요", "인가", "나요", "가요", "까", "지", "냐"):
            if core.endswith(suffix):
                core = core[: -len(suffix)].rstrip()
                break
        return _one_line(f"‘{core}’ — 그 기준을 어디에 둘지에 대한 고민")
    if any(word in title for word in ("이유", "현실", "차이", "이유")):
        return _one_line(f"‘{title}’ — 왜 그런지, 어디서 갈리는지에 대한 고민")
    return _one_line(f"‘{title}’에서 꺼낸 고민")


def compose_local(
    ctx: Any,
    cfg: Any,
    *,
    anchors: list[str] | None = None,
    history: Iterable[str] = (),
    max_tries: int = 120,
    persona: str = "",
    variant: int = 0,
) -> str:
    brand = cfg.get("comment.brand", "운명원")
    min_chars = int(cfg.get("comment.min_chars", 40))
    max_chars = int(cfg.get("comment.max_chars", 120))
    history = list(history)
    anchors = anchors or ctx.anchors(brand)
    rng = _seed(ctx.video_id, history, persona=persona, variant=variant)
    style = persona_style(persona)

    if style == "casual":
        transcript_openers, title_openers = CASUAL_OPENERS, CASUAL_OPENERS
        bodies, brand_lines = CASUAL_BODIES, CASUAL_BRAND_LINES
    else:
        transcript_openers, title_openers = TRANSCRIPT_OPENERS, TITLE_OPENERS
        bodies, brand_lines = BODIES, BRAND_LINES

    quote_options: list[tuple[str, str]] = []
    for _ in range(4):
        picked = _pick_quote(ctx, anchors, rng)
        if picked[0] and picked not in quote_options:
            quote_options.append(picked)
    if not quote_options:
        quote_options = [(anchors[0] if anchors else "이 영상", "anchor")]

    best = ""
    for _ in range(max_tries):
        quote, kind = rng.choice(quote_options)
        openers = transcript_openers if kind in {"transcript", "anchor"} else title_openers
        opener = rng.choice(openers).format(quote=quote)
        body = rng.choice(bodies)
        brand_line = rng.choice(brand_lines)
        for parts in ((opener, body, brand_line), (opener, brand_line), (body, opener, brand_line)):
            text = _one_line(". ".join(part.strip(" .") for part in parts))
            if not (min_chars <= len(text) <= max_chars):
                continue
            if not best:
                best = text
            result = rules.validate_comment(
                text,
                sources=ctx.evidence_sources(),
                anchors=anchors,
                history=history,
                brand=brand,
                min_chars=min_chars,
                max_chars=max_chars,
            )
            if result.ok:
                return text
    if best:
        return best
    quote = quote_options[0][0]
    text = _one_line(
        f"‘{quote}’ 이 장면이 계속 생각나네요. 저도 비슷한 고민을 오래 했던 편이라 "
        f"그 마음이 조금은 이해가 됩니다. {brand} 연애사주도 한번 봐볼 만하겠어요."
    )
    return text[:max_chars]


# ── 공개 API ────────────────────────────────────────────────
def available_providers(cfg: Any) -> dict[str, bool]:
    return {
        "openai": bool(cfg.secret("OPENAI_API_KEY")),
        "gemini": bool(cfg.secret("GEMINI_API_KEY")),
    }


def pick_provider(cfg: Any, requested: str = "") -> str:
    requested = (requested or "").strip().lower()
    if requested and requested != "auto":
        return requested
    configured = str(cfg.get("ai.provider", "auto") or "auto").strip().lower()
    if configured == "local":
        return "local"
    if configured in {"openai", "gemini"}:
        return configured
    flags = available_providers(cfg)
    for name in ("openai", "gemini"):
        if flags[name]:
            return name
    return "local"


def generate_draft(
    ctx: Any,
    cfg: Any,
    *,
    history: Iterable[str] = (),
    provider: str = "",
    persona: str = "",
    variant: int = 0,
    avoid: Iterable[str] = (),
    temperature_seed: int = 0,
) -> dict[str, Any]:
    brand = cfg.get("comment.brand", "운명원")
    min_chars = int(cfg.get("comment.min_chars", 40))
    max_chars = int(cfg.get("comment.max_chars", 120))
    history = list(history) + [t for t in avoid if t and t not in history]
    anchors = ctx.anchors(brand)
    provider_name = pick_provider(cfg, provider)
    reasoning_level = _normalize_reasoning_level(str(cfg.get("ai.reasoning_level", "medium")))
    notes: list[str] = []

    def validate(text: str) -> rules.ValidationResult:
        return rules.validate_comment(
            text,
            sources=ctx.evidence_sources(),
            anchors=anchors,
            history=history,
            brand=brand,
            min_chars=min_chars,
            max_chars=max_chars,
        )

    if provider_name in {"openai", "gemini"}:
        key = cfg.secret("OPENAI_API_KEY" if provider_name == "openai" else "GEMINI_API_KEY")
        if not key:
            notes.append(f"{provider_name} 키가 없어 로컬 생성기로 만들었습니다.")
            provider_name = "local"
        else:
            prompt = _context_block(ctx, anchors, history, cfg, persona=persona)
            if variant:
                prompt += (
                    f"\n\n[변형 {variant + 1}] 같은 영상이라도 이전에 만든 문장과 소재·말투가 겹치지 않게 "
                    "다른 시청자 관점으로 새로 써 주세요."
                )
            concern = local_concern(ctx, anchors)
            comment = ""
            used = provider_name
            for attempt in range(2):
                try:
                    if provider_name == "openai":
                        raw, label = _call_openai(
                            key,
                            cfg.get("ai.openai_model", "gpt-4o-mini"),
                            prompt,
                            reasoning_level=reasoning_level,
                        )
                    else:
                        raw, label = _call_gemini(
                            key,
                            cfg.get("ai.gemini_model", "gemini-2.5-flash"),
                            prompt,
                            reasoning_level=reasoning_level,
                        )
                except Exception as exc:  # noqa: BLE001
                    notes.append(f"{provider_name} 호출 실패: {str(exc)[:180]}")
                    provider_name = "local"
                    break
                parsed = _clean_json(raw) or {}
                comment = str(parsed.get("comment", "")).strip()
                concern = str(parsed.get("concern", "")).strip() or concern
                used = label
                result = validate(comment) if comment else None
                if comment and result and result.ok:
                    critique_notes: list[str] = []
                    if reasoning_level == "high":
                        polished, critique_notes = _high_critique_once(
                            ctx,
                            cfg,
                            comment,
                            persona=persona,
                            history=history,
                            provider=provider_name,
                            key=key,
                        )
                        polished_result = validate(polished)
                        if polished_result.ok:
                            comment, result = polished, polished_result
                        else:
                            critique_notes = []
                    return {
                        "concern": concern,
                        "comment": comment,
                        "provider": used,
                        "persona": persona,
                        "validation": result.as_dict(),
                        "anchors": anchors[:12],
                        "notes": notes + critique_notes,
                        "attempts": attempt + 1,
                    }
                if attempt == 0 and result is not None:
                    violations = "; ".join(result.violations) or "규칙 미충족"
                    prompt += (
                        f"\n\n[교정 요청] 방금 문장이 규칙을 통과하지 못했습니다: {violations}\n"
                        f"방금 문장: {comment}\n"
                        "같은 소재를 유지하되 위 문제를 고쳐 새 댓글을 다시 써 주세요."
                    )
            if comment and validate(comment).ok:  # 2차 통과
                return {
                    "concern": concern,
                    "comment": comment,
                    "provider": used,
                    "persona": persona,
                    "validation": validate(comment).as_dict(),
                    "anchors": anchors[:12],
                    "notes": notes,
                    "attempts": 2,
                }
            if comment:
                notes.append("AI 문장이 규칙을 통과하지 못해 로컬 생성기 문장으로 대체했습니다.")

    # 로컬 생성
    comment = compose_local(ctx, cfg, anchors=anchors, history=history, persona=persona, variant=variant)
    result = validate(comment)
    return {
        "concern": local_concern(ctx, anchors),
        "comment": comment,
        "provider": "local",
        "persona": persona,
        "validation": result.as_dict(),
        "anchors": anchors[:12],
        "notes": notes + ["AI 키가 없거나 응답이 없어 규칙 기반 로컬 문장으로 만들었습니다."],
        "attempts": 0,
    }


# ── 여러 안 / 계정별 초안 / AI 다듬기 ────────────────────────
VARIANT_SYSTEM_PROMPT = """당신은 유튜브 연애 상담 영상을 즐겨 보는 한국인 시청자 여러 명입니다.
같은 영상 아래에 서로 다른 사람이 쓴 것처럼 보이는 댓글을 만듭니다.

[공통 규칙]
1. 각 댓글은 공백 포함 40~120자.
2. 영상에만 나올 수 있는 구체적인 장면이나 말을 한 군데 이상 자연스럽게 언급.
3. 링크·해시태그 금지. '운명원'을 실제로 이용한 후기처럼 쓰지 말 것.
4. 각 댓글 마지막에 '운명원'에서 연애 사주를 보고 싶어지도록 자연스럽게 유도. 브랜드는 한 번만.
5. 댓글끼리 문장 구조·소재·말투가 겹치지 않게. AI가 쓴 티(결론적으로, 첫째, 유익한 정보 등) 금지.

인기 댓글은 고민과 말투를 이해하는 자료입니다. 영상의 근거는 자막·제목·설명에서 연속된 구절을 원문 그대로 포함하세요.

[출력 형식] JSON만 출력:
{"concern": "영상 속 고민 한 줄", "comments": ["댓글1", "댓글2", "댓글3"]}
"""

PERSONAS_SYSTEM_PROMPT = """당신은 한 영상 아래에 서로 다른 계정으로 댓글을 남길 한국인 시청자들입니다.
주어진 계정별 인물(페르소나)마다 말투·상황·관점이 뚜렷하게 달라야 합니다.

[공통 규칙]
1. 각 댓글은 공백 포함 40~120자.
2. 영상에만 나올 수 있는 구체적인 장면이나 말을 한 군데 이상 언급.
3. 링크·해시태그 금지. '운명원' 이용 후기 사칭 금지.
4. 각 댓글 마지막에 '운명원'에서 연애 사주를 보고 싶어지도록 자연스럽게 유도. 브랜드는 한 번만.
5. 계정끼리 문장 구조·소재·말투가 겹치지 않게.

인기 댓글은 고민과 말투를 이해하는 자료입니다. 영상의 근거는 자막·제목·설명에서 연속된 구절을 원문 그대로 포함하세요.

[출력 형식] JSON만 출력:
{"concern": "영상 속 고민 한 줄", "drafts": [{"profile": "계정명", "comment": "댓글"}]}
"""

REFINE_SYSTEM_PROMPT = """당신은 한국인 유튜브 시청자가 쓴 댓글을 '더 사람처럼' 다듬는 편집자입니다.
원문의 구체적인 장면·말과 '운명원' 유도는 그대로 두고, 말투와 AI 티만 바꿉니다.

[다듬기 원칙]
1. 공백 포함 40~120자 유지. 원문의 장면·구체적인 표현은 지우지 않습니다.
2. [요청]의 말투 지시를 반드시 적용합니다.
   - '반말로' → 모든 문장을 반말(해체)로. '~어요/~네요/~습니다'를 남기지 않습니다.
   - '존댓말로' → 모든 문장을 해요체로. '~야/~네/~거든/~더라'를 남기지 않습니다.
   - '짧게' → 장면은 남기고 상투어·군더더기를 덜어 40~70자로.
   - '자연스럽게' → 구어체, 접속사 생략, 문장 길이 들쭉날쭉, 마침표 생략 가능.
3. '결론적으로', '첫째', '유익한 정보', '도움이 되었습니다', '한 점이 인상적이네요', '다시 생각해 보게 됩니다', '공감합니다', '위로가 됩니다', '해 보시는 건 어떨까요' 같은 설명문·정보글 말투는 지웁니다.
4. '~네요'는 최대 한 번. ㅋㅋ·ㅠㅠ·…는 0~1회.
5. 링크·해시태그·이용 후기 사칭 금지. 브랜드 '운명원'은 한 번만.
6. 원문에 없는 사실이나 후기를 새로 만들지 않습니다.

인기 댓글은 고민과 말투를 이해하는 자료입니다. 영상의 근거는 자막·제목·설명에서 연속된 구절을 원문 그대로 포함하세요.

[출력 형식] JSON만 출력:
{"comment": "다듬은 댓글", "note": "무엇을 바꿨는지 한 줄"}
"""


def _variant_validate(ctx: Any, cfg: Any, text: str, history: list[str]) -> rules.ValidationResult:
    brand = cfg.get("comment.brand", "운명원")
    return rules.validate_comment(
        text,
        sources=ctx.evidence_sources(),
        anchors=ctx.anchors(brand),
        history=history,
        brand=brand,
        min_chars=int(cfg.get("comment.min_chars", 40)),
        max_chars=int(cfg.get("comment.max_chars", 120)),
    )


CRITIQUE_SYSTEM_PROMPT = """당신은 한국인 유튜브 시청자가 쓴 댓글을 검수하는 편집자입니다.
주어진 댓글에서 AI가 쓴 티만 정확히 한 번 걷어 냅니다.

[고칠 것]
- 설명문·정보글 상투어('~한 점이 인상적', '다시 생각해 보게', '공감합니다', '위로가 됩니다')
- 목록형 연결('첫째', '결론적으로'), 요약체 마무리, '~네요' 반복
- 어미가 섞여 있으면 원문에서 더 많은 쪽(반말/존댓말)으로 통일

[지킬 것]
- 원문의 구체적인 장면·표현과 '운명원' 유도는 그대로
- 공백 포함 40~120자
- 링크·해시태그·이용 후기 사칭 금지, 브랜드 '운명원'은 한 번만
- 원문에 없는 사실을 새로 만들지 않음

인기 댓글은 고민과 말투를 이해하는 자료입니다. 영상의 근거는 자막·제목·설명에서 연속된 구절을 원문 그대로 포함하세요.

[출력 형식] JSON만 출력:
{"comment": "고친 댓글", "note": "고친 이유 한 줄"}
"""


def _high_critique_once(
    ctx: Any,
    cfg: Any,
    text: str,
    *,
    persona: str = "",
    history: Iterable[str] = (),
    provider: str = "",
    key: str = "",
) -> tuple[str, list[str]]:
    """high 추론 수준에서 초안 자체 비평을 한 번만 수행한다.

    비평 결과가 규칙을 통과하지 못하면 원문을 그대로 돌려준다(초안 보존).
    """
    if _normalize_reasoning_level(str(cfg.get("ai.reasoning_level", "medium"))) != "high":
        return text, []
    if provider not in {"openai", "gemini"} or not key:
        return text, []
    brand = cfg.get("comment.brand", "운명원")
    anchors = ctx.anchors(brand)
    history = list(history)
    prompt = _context_block(ctx, anchors, history, cfg, persona=persona)
    prompt += f"\n\n[검수할 댓글]\n{text}\n\n[요청] 위 댓글을 규칙에 맞게 한 번만 고쳐 주세요."
    try:
        if provider == "openai":
            raw, _used = _call_openai(
                key,
                cfg.get("ai.openai_model", "gpt-4o-mini"),
                prompt,
                system=CRITIQUE_SYSTEM_PROMPT,
                reasoning_level="high",
            )
        else:
            raw, _used = _call_gemini(
                key,
                cfg.get("ai.gemini_model", "gemini-2.5-flash"),
                prompt,
                system=CRITIQUE_SYSTEM_PROMPT,
                reasoning_level="high",
            )
    except Exception as exc:  # noqa: BLE001
        return text, [f"자체 비평 호출 실패: {str(exc)[:120]}"]
    parsed = _clean_json(raw) or {}
    refined = rules.normalize(str(parsed.get("comment", "")))
    if not refined or refined == text:
        return text, []
    result = rules.validate_comment(
        refined,
        sources=ctx.evidence_sources(),
        anchors=anchors,
        history=history,
        brand=brand,
        min_chars=int(cfg.get("comment.min_chars", 40)),
        max_chars=int(cfg.get("comment.max_chars", 120)),
    )
    if not result.ok:
        return text, ["자체 비평 결과가 규칙을 통과하지 못해 원문을 유지했습니다."]
    note = str(parsed.get("note", "")).strip()
    return refined, [f"high 추론 자체 비평 1회 적용{' — ' + note if note else ''}"]


LEAD_QUOTE_RE = re.compile(r"^[\u2018'\"]([^\u2019'\"]{2,40})[\u2019'\"]")


def _lead_signature(text: str) -> str:
    """문장 앞머리 서명(인용한 구절). 3안이 눈에 띄게 달라 보이게 하는 기준."""
    normalized = rules.normalize(text)
    match = LEAD_QUOTE_RE.match(normalized)
    return match.group(1) if match else normalized[:10]


def _sentence_bag(text: str) -> set[str]:
    return {
        rules.normalize(sentence).strip(" .?!…")
        for sentence in _split_sentences(text)
        if len(sentence.strip(" .?!…")) >= 6
    }


def _looks_repeated(text: str, existing: list[str]) -> bool:
    """이미 만든 안과 인용구가 같거나, 문장 두 개 이상을 그대로 쓰면 True."""
    if not existing:
        return False
    if rules.check_unique(text, existing).ok is False:
        return True
    signature = _lead_signature(text)
    if signature and any(_lead_signature(other) == signature for other in existing):
        return True
    bag = _sentence_bag(text)
    if len(bag) < 2:
        return False
    opener = (_split_sentences(text) or [""])[0]
    opener = rules.normalize(opener)
    for other in existing:
        if len(bag & _sentence_bag(other)) >= 2:
            return True
        other_opener = rules.normalize((_split_sentences(other) or [""])[0])
        if opener and opener == other_opener:
            return True
    return False


def generate_variants(
    ctx: Any,
    cfg: Any,
    *,
    count: int = 3,
    persona: str = "",
    history: Iterable[str] = (),
    provider: str = "",
) -> list[dict[str, Any]]:
    """같은 영상에 쓸 서로 다른 댓글 안을 count개 만든다."""
    count = max(1, min(5, int(count or 3)))
    history = list(history)
    brand = cfg.get("comment.brand", "운명원")
    anchors = ctx.anchors(brand)
    provider_name = pick_provider(cfg, provider)
    reasoning_level = _normalize_reasoning_level(str(cfg.get("ai.reasoning_level", "medium")))
    notes: list[str] = []
    variants: list[dict[str, Any]] = []
    seen: list[str] = list(history)

    if provider_name in {"openai", "gemini"}:
        key = cfg.secret("OPENAI_API_KEY" if provider_name == "openai" else "GEMINI_API_KEY")
        if key:
            prompt = _context_block(ctx, anchors, seen, cfg, persona=persona)
            prompt += (
                f"\n\n[요청] 서로 다른 시청자 {count}명이 쓴 것처럼 댓글 {count}개를 만들어 주세요. "
                "문장 구조와 소재를 서로 다르게 하세요."
            )
            try:
                if provider_name == "openai":
                    raw, used = _call_openai(
                        key,
                        cfg.get("ai.openai_model", "gpt-4o-mini"),
                        prompt,
                        system=VARIANT_SYSTEM_PROMPT,
                        reasoning_level=reasoning_level,
                    )
                else:
                    raw, used = _call_gemini(
                        key,
                        cfg.get("ai.gemini_model", "gemini-2.5-flash"),
                        prompt,
                        system=VARIANT_SYSTEM_PROMPT,
                        reasoning_level=reasoning_level,
                    )
                parsed = _clean_json(raw) or {}
                concern = str(parsed.get("concern", "")).strip() or local_concern(ctx, anchors)
                comments = parsed.get("comments") or parsed.get("drafts") or []
                for item in comments:
                    text = str(item.get("comment") if isinstance(item, dict) else item).strip()
                    if not text:
                        continue
                    result = _variant_validate(ctx, cfg, text, seen)
                    if result.ok:
                        variants.append(
                            {
                                "concern": concern,
                                "comment": text,
                                "provider": used,
                                "persona": persona,
                                "validation": result.as_dict(),
                                "anchors": anchors[:12],
                                "notes": notes,
                            }
                        )
                        seen.append(text)
                    if len(variants) >= count:
                        break
            except Exception as exc:  # noqa: BLE001
                notes.append(f"{provider_name} 호출 실패: {str(exc)[:160]}")
        else:
            notes.append(f"{provider_name} 키가 없어 로컬 생성기로 만들었습니다.")

    # AI가 부족하면 로컬 생성기로 채운다 (항상 count 개를 보장)
    # 1차: 인용구·문장이 겹치는 안은 버리고, 눈에 띄게 다른 안만 모은다.
    attempt = 0
    budget = max(8, count * 8)
    while len(variants) < count and attempt < budget:
        draft = generate_draft(
            ctx,
            cfg,
            history=seen,
            provider="local",
            persona=persona,
            variant=attempt,
        )
        attempt += 1
        if not draft["validation"].get("ok"):
            continue
        text = draft["comment"]
        if _looks_repeated(text, [item["comment"] for item in variants]):
            continue
        variants.append(
            {
                "concern": draft["concern"],
                "comment": text,
                "provider": "local",
                "persona": persona,
                "validation": draft["validation"],
                "anchors": draft.get("anchors", anchors[:12]),
                "notes": notes + draft.get("notes", []),
            }
        )
        seen.append(text)

    # 2차: 인용구까지 다르게 만들다 자리가 모자라면, 문장만 겹치지 않게 채운다.
    #      (제목만 있는 영상처럼 인용할 게 하나뿐일 때도 서로 다른 문장이 나오도록 더 까다롭게)
    while len(variants) < count and attempt < budget * 3:
        draft = generate_draft(
            ctx,
            cfg,
            history=seen,
            provider="local",
            persona=persona,
            variant=attempt,
        )
        attempt += 1
        if not draft["validation"].get("ok"):
            continue
        text = draft["comment"]
        existing = [item["comment"] for item in variants]
        if existing and rules.check_unique(text, existing, threshold=0.6).ok is False:
            continue
        variants.append(
            {
                "concern": draft["concern"],
                "comment": text,
                "provider": "local",
                "persona": persona,
                "validation": draft["validation"],
                "anchors": draft.get("anchors", anchors[:12]),
                "notes": notes + draft.get("notes", []),
            }
        )
        seen.append(text)
    return variants


def generate_for_personas(
    ctx: Any,
    cfg: Any,
    personas: list[tuple[str, str]],
    *,
    history: Iterable[str] = (),
    provider: str = "",
) -> list[dict[str, Any]]:
    """계정(프로필)마다 다른 댓글 초안을 만든다. [(이름, 페르소나), ...]"""
    personas = [(str(name), str(persona or "")) for name, persona in personas if str(name).strip()]
    if not personas:
        return []
    history = list(history)
    brand = cfg.get("comment.brand", "운명원")
    anchors = ctx.anchors(brand)
    provider_name = pick_provider(cfg, provider)
    reasoning_level = _normalize_reasoning_level(str(cfg.get("ai.reasoning_level", "medium")))
    notes: list[str] = []
    out: list[dict[str, Any]] = []
    seen = list(history)

    if provider_name in {"openai", "gemini"}:
        key = cfg.secret("OPENAI_API_KEY" if provider_name == "openai" else "GEMINI_API_KEY")
        if key:
            lines = "\n".join(f"- {name}: {persona or '일반 시청자'}" for name, persona in personas)
            prompt = _context_block(ctx, anchors, seen, cfg)
            prompt += (
                "\n\n[계정별 인물]\n" + lines + "\n\n"
                "위 인물마다 말투와 관점이 뚜렷하게 다른 댓글을 하나씩 만들어 주세요."
            )
            try:
                if provider_name == "openai":
                    raw, used = _call_openai(
                        key,
                        cfg.get("ai.openai_model", "gpt-4o-mini"),
                        prompt,
                        system=PERSONAS_SYSTEM_PROMPT,
                        reasoning_level=reasoning_level,
                    )
                else:
                    raw, used = _call_gemini(
                        key,
                        cfg.get("ai.gemini_model", "gemini-2.5-flash"),
                        prompt,
                        system=PERSONAS_SYSTEM_PROMPT,
                        reasoning_level=reasoning_level,
                    )
                parsed = _clean_json(raw) or {}
                concern = str(parsed.get("concern", "")).strip() or local_concern(ctx, anchors)
                by_profile: dict[str, str] = {}
                for item in parsed.get("drafts") or []:
                    if isinstance(item, dict):
                        by_profile[str(item.get("profile", "")).strip()] = str(item.get("comment", "")).strip()
                for name, persona in personas:
                    text = by_profile.get(name, "").strip()
                    if not text:
                        continue
                    result = _variant_validate(ctx, cfg, text, seen)
                    if result.ok:
                        out.append(
                            {
                                "profile": name,
                                "persona": persona,
                                "concern": concern,
                                "comment": text,
                                "provider": used,
                                "validation": result.as_dict(),
                                "anchors": anchors[:12],
                                "notes": notes,
                            }
                        )
                        seen.append(text)
            except Exception as exc:  # noqa: BLE001
                notes.append(f"{provider_name} 호출 실패: {str(exc)[:160]}")
        else:
            notes.append(f"{provider_name} 키가 없어 로컬 생성기로 만들었습니다.")

    done = {item["profile"] for item in out}
    for index, (name, persona) in enumerate(personas):
        if name in done:
            continue
        draft = generate_draft(
            ctx,
            cfg,
            history=seen,
            provider="local",
            persona=persona,
            variant=index,
        )
        out.append(
            {
                "profile": name,
                "persona": persona,
                "concern": draft["concern"],
                "comment": draft["comment"],
                "provider": draft.get("provider", "local"),
                "validation": draft["validation"],
                "anchors": draft.get("anchors", anchors[:12]),
                "notes": notes + draft.get("notes", []),
            }
        )
        seen.append(draft["comment"])
    return out


LOCAL_HUMANIZE_REPLACEMENTS = [
    ("결론적으로 ", ""),
    ("요약하자면 ", ""),
    ("정리하자면 ", ""),
    ("많은 도움이 되었습니다", "도움이 많이 됐어요"),
    ("많은 도움이 되었어요", "도움이 많이 됐어요"),
    ("유익한 정보였습니다", "좋은 얘기였어요"),
    ("좋은 정보 감사합니다", "좋은 얘기 감사해요"),
    ("한 점이 인상적이네요", "그 대목이 계속 생각나네요"),
    ("인상적이네요", "기억에 남네요"),
    ("다시 생각해 보게 됩니다", "한 번 더 생각하게 되네요"),
    ("다시 생각하게 됩니다", "한 번 더 생각하게 되네요"),
    ("공감합니다", "공감돼요"),
    ("위로가 됩니다", "좀 위로돼요"),
    ("해 보시는 건 어떨까요", "한번 볼 만하네요"),
    ("매우 ", ""),
    ("굉장히 ", ""),
    ("정말로 ", "정말 "),
    ("좋습니다", "좋아요"),
]

# 톤 변환만으로는 지워지지 않는 상토어는 별도로 한 번 더 확인한다.
LOCAL_STOCK_PHRASES = [
    "좋은 정보 감사합니다",
    "유익한 정보였습니다",
    "많은 도움이 되었습니다",
    "한 점이 인상적이네요",
    "공감합니다",
    "위로가 됩니다",
]

# ── 어미 변환 사전 (존댓말 → 반말) ────────────────────────
# 긴 어미부터 처리해야 '습니다' 같은 짧은 패턴이 먼저 먹지 않는다.
CASUAL_ENDINGS: list[tuple[str, str]] = [
    ("인 것 같습니다", "인 듯"),
    ("인 것 같아요", "인 듯"),
    ("인 것 같네요", "인 듯"),
    ("것 같습니다", "것 같다"),
    ("것 같아요", "것 같아"),
    ("거라고 생각합니다", "거라고 봐"),
    ("라고 생각합니다", "라고 봐"),
    ("라고 생각해요", "라고 봐"),
    ("되었습니다", "됐어"),
    ("했습니다", "했어"),
    ("하였습니다", "했어"),
    ("하겠습니다", "할게"),
    ("있습니다", "있어"),
    ("없습니다", "없어"),
    ("좋습니다", "좋아"),
    ("같습니다", "같아"),
    ("싶습니다", "싶어"),
    ("입니다", "이야"),
    ("합니다", "해"),
    ("됩니다", "돼"),
    ("더라고요", "더라"),
    ("더군요", "더라"),
    ("거든요", "거든"),
    ("는데요", "는데"),
    ("네요", "네"),
    ("이에요", "이야"),
    ("예요", "야"),
    ("에요", "야"),
    ("죠", "지"),
    ("고요", "고"),
    ("습니다", "다"),
    ("ㅂ니다", "다"),
]

# ── 어미 변환 사전 (반말 → 존댓말 해요체) ─────────────────
FORMAL_ENDINGS: list[tuple[str, str]] = [
    ("인 듯", "인 것 같아요"),
    ("더라고", "더라고요"),
    ("더라", "더라고요"),
    ("거든", "거든요"),
    ("는데", "는데요"),
    ("이야", "이에요"),
    ("임", "이에요"),
    ("고", "고요"),
    ("야", "예요"),
    ("지", "죠"),
    ("네", "네요"),
    ("어", "어요"),
    ("아", "아요"),
    ("해", "해요"),
    ("돼", "돼요"),
    ("워", "워요"),
    ("여", "여요"),
    ("게", "게요"),
]

CALM_REPLACEMENTS = [
    ("진짜 진짜", "진짜"),
    ("너무너무", "너무"),
    ("진짜 ", ""),
    ("완전 ", ""),
    ("너무 ", ""),
    ("엄청 ", ""),
    ("정말 ", ""),
    ("겁나 ", ""),
    ("미치게 ", ""),
    ("대박 ", ""),
    ("레전드 ", ""),
    ("역대급 ", ""),
    ("무조건적으로 ", ""),
    ("무조건 ", ""),
    ("100퍼센트 ", ""),
    ("100% ", ""),
    ("ㅋㅋㅋㅋ", "ㅋㅋ"),
    ("ㅋㅋㅋ", "ㅋㅋ"),
    ("ㅠㅠㅠ", "ㅠㅠ"),
    ("ㅜㅜㅜ", "ㅜㅜ"),
    ("!!", "!"),
]

# 길이를 줄일 때 먼저 덜어 보는 연결어·군더더기
SHORTEN_FILLERS = ("그리고 ", "또한 ", "무엇보다 ", "개인적으로 ", "사실 ", "어쨌든 ", "아무튼 ")

SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+")


def _split_sentences(text: str) -> list[str]:
    return [part for part in SENTENCE_SPLIT_RE.split(text) if part.strip()]


def _is_vowel_end(word: str) -> bool:
    if not word:
        return False
    ch = word[-1]
    if "가" <= ch <= "힣":
        return (ord(ch) - 0xAC00) % 28 == 0
    return False


def _rewrite_ending(sentence: str, table: list[tuple[str, str]], *, strip_yo: str = "") -> str:
    core = sentence.rstrip(" .!?…")
    tail = sentence[len(core):]
    for old, new in table:
        if core.endswith(old):
            return core[: -len(old)] + new + tail
    if strip_yo and core.endswith(strip_yo):
        return core[: -len(strip_yo)] + tail
    return sentence


def _to_casual(text: str) -> str:
    sentences = _split_sentences(text) or [text]
    return " ".join(_rewrite_ending(s, CASUAL_ENDINGS, strip_yo="요") for s in sentences)


def _to_formal(text: str) -> str:
    out: list[str] = []
    for sentence in _split_sentences(text) or [text]:
        core = sentence.rstrip(" .!?…")
        tail = sentence[len(core):]
        if core.endswith(("요", "습니다", "입니다", "니다", "죠")):
            out.append(sentence)
            continue
        rewritten = _rewrite_ending(sentence, FORMAL_ENDINGS)
        if rewritten != sentence:
            out.append(rewritten)
            continue
        if core.endswith("다"):
            stem = core[:-1]
            out.append(stem + ("ㅂ니다" if _is_vowel_end(stem) else "습니다") + tail)
            continue
        out.append(sentence)
    return " ".join(out)


def _calm_down(text: str) -> str:
    out = text
    for old, new in CALM_REPLACEMENTS:
        out = out.replace(old, new)
    # 문장 앞 감탄사와 늘어지는 말줄임은 담담한 톤에서 덜어 낸다
    out = re.sub(r"^(?:아|오|와|헐|어)\s+", "", out)
    out = out.replace("...", " ").replace("…", " ")
    out = re.sub(r"\s{2,}", " ", out)
    return rules.normalize(out)


def _shorten(
    text: str,
    *,
    brand: str = "",
    min_chars: int = 40,
    anchors: Iterable[str] = (),
) -> str:
    """브랜드·영상 인용 문장은 남기고, 의미가 적은 문장부터 하나씩 덜어 낸다."""
    sentences = _split_sentences(text)
    if len(sentences) < 3:
        return text
    anchors = list(anchors)
    candidates: list[str] = []

    # 1차: 연결어·군더더기만 덜어 본다(문장은 그대로).
    for filler in SHORTEN_FILLERS:
        if filler in text:
            trimmed = rules.normalize(text.replace(filler, "", 1))
            if len(trimmed) >= min_chars and (not brand or brand in trimmed):
                candidates.append(trimmed)

    # 2차: 문장 하나를 통째로 덜어 낸다.
    for index in range(len(sentences)):
        if brand and brand in sentences[index]:
            continue
        rest = sentences[:index] + sentences[index + 1 :]
        joined = rules.normalize(". ".join(sentence.strip(" .") for sentence in rest))
        if len(joined) < min_chars:
            continue
        if brand and brand not in joined:
            continue
        if anchors and not rules.matched_anchors(joined, anchors):
            continue
        candidates.append(joined)
    if not candidates:
        return text
    tight = [c for c in candidates if len(c) <= 70]
    if tight:
        return max(tight, key=len)
    return min(candidates, key=len)


def _humanize_local(text: str, ctx: Any, cfg: Any, *, instruction: str = "") -> tuple[str, list[str]]:
    """API 키가 없을 때도 지시한 톤·길이로 실제로 바꾸는 로컬 다듬기."""
    notes: list[str] = []
    brand = cfg.get("comment.brand", "운명원")
    min_chars = int(cfg.get("comment.min_chars", 40))
    max_chars = int(cfg.get("comment.max_chars", 120))
    instr = instruction or ""
    refined = rules.normalize(text)

    # 1) AI 상토어 정리 (항상)
    for old, new in LOCAL_HUMANIZE_REPLACEMENTS:
        if old in refined:
            refined = refined.replace(old, new)
    refined = rules.normalize(refined)

    # 2) 발토 전환
    if "반말" in instr or "친구에게" in instr:
        converted = _to_casual(refined)
        if converted != refined:
            refined = converted
            notes.append("존댓말 문장을 반말 어미로 바꿨습니다.")
    elif "존댓말" in instr or "차분한" in instr:
        converted = _to_formal(refined)
        if converted != refined:
            refined = converted
            notes.append("반말 문장을 존댓말(해요체)로 바꿨습니다.")

    # 3) 과정 빼기
    if any(word in instr for word in ("과장", "담담", "감탄")):
        calmed = _calm_down(refined)
        if calmed != refined:
            refined = calmed
            notes.append("과한 강조 표현을 덜었습니다.")

    # 4) 짧게
    if "짧" in instr or "줄여" in instr:
        shortened = _shorten(
            refined,
            brand=brand,
            min_chars=min_chars,
            anchors=(ctx.anchors(brand) if ctx is not None else ()),
        )
        if shortened != refined:
            refined = shortened
            notes.append("문장을 줄여 짧게 만들었습니다.")

    refined = rules.normalize(refined)
    if refined == rules.normalize(text):
        notes.append("바꿀 부분이 없어 문장을 그대로 두었습니다.")
    if len(refined) > max_chars:
        notes.append("결과가 길이 기준을 넘어 원문을 유지했습니다.")
        return rules.normalize(text), notes
    return refined, notes


def refine_draft(
    ctx: Any,
    cfg: Any,
    text: str,
    *,
    persona: str = "",
    instruction: str = "",
    history: Iterable[str] = (),
    provider: str = "",
) -> dict[str, Any]:
    """이미 쓴 초안을 '사람이 쓴 것처럼' 다듬는다. 규칙을 통과한 결과만 돌려준다."""
    text = rules.normalize(text)
    brand = cfg.get("comment.brand", "운명원")
    anchors = ctx.anchors(brand)
    history = list(history)
    min_chars = int(cfg.get("comment.min_chars", 40))
    max_chars = int(cfg.get("comment.max_chars", 120))
    provider_name = pick_provider(cfg, provider)
    reasoning_level = _normalize_reasoning_level(str(cfg.get("ai.reasoning_level", "medium")))
    notes: list[str] = []

    def validate(value: str) -> rules.ValidationResult:
        return rules.validate_comment(
            value,
            sources=ctx.evidence_sources(),
            anchors=anchors,
            history=history,
            brand=brand,
            min_chars=min_chars,
            max_chars=max_chars,
        )

    before = validate(text)

    if provider_name in {"openai", "gemini"}:
        key = cfg.secret("OPENAI_API_KEY" if provider_name == "openai" else "GEMINI_API_KEY")
        if key:
            prompt = _context_block(ctx, anchors, history, cfg, persona=persona)
            prompt += (
                f"\n\n[다듬을 댓글]\n{text}\n\n"
                f"[요청]\n{instruction or '더 자연스럽고 사람이 직접 쓴 것처럼 다듬어 주세요.'}\n"
                "위 원문의 구체적인 장면과 '운명원' 유도는 유지하세요."
            )
            for attempt in range(2):
                try:
                    if provider_name == "openai":
                        raw, used = _call_openai(
                            key,
                            cfg.get("ai.openai_model", "gpt-4o-mini"),
                            prompt,
                            system=REFINE_SYSTEM_PROMPT,
                            reasoning_level=reasoning_level,
                        )
                    else:
                        raw, used = _call_gemini(
                            key,
                            cfg.get("ai.gemini_model", "gemini-2.5-flash"),
                            prompt,
                            system=REFINE_SYSTEM_PROMPT,
                            reasoning_level=reasoning_level,
                        )
                except Exception as exc:  # noqa: BLE001
                    notes.append(f"{provider_name} 호출 실패: {str(exc)[:160]}")
                    break
                parsed = _clean_json(raw) or {}
                refined = rules.normalize(str(parsed.get("comment", "")))
                if not refined:
                    continue
                result = validate(refined)
                if result.ok:
                    critique_notes: list[str] = []
                    if reasoning_level == "high":
                        polished, critique_notes = _high_critique_once(
                            ctx,
                            cfg,
                            refined,
                            persona=persona,
                            history=history,
                            provider=provider_name,
                            key=key,
                        )
                        polished_result = validate(polished)
                        if polished_result.ok:
                            refined, result = polished, polished_result
                        else:
                            critique_notes = []
                    extra = [str(parsed.get("note", "")).strip()] if parsed.get("note") else []
                    return {
                        "comment": refined,
                        "provider": used,
                        "validation": result.as_dict(),
                        "before": before.as_dict(),
                        "notes": notes + extra + critique_notes,
                        "changed": refined != text,
                    }
                if attempt == 0:
                    prompt += (
                        f"\n\n[교정 요청] 방금 문장이 규칙을 통과하지 못했습니다: "
                        f"{'; '.join(result.violations) or '규칙 미충족'}\n"
                        f"방금 문장: {refined}\n원문의 장면과 브랜드는 유지한 채 다시 다듬어 주세요."
                    )
        else:
            notes.append(f"{provider_name} 키가 없어 로컬 다듬기로 처리했습니다.")

    refined, local_notes = _humanize_local(text, ctx, cfg, instruction=instruction)
    notes.extend(local_notes)
    result = validate(refined)
    if not result.ok:
        notes.append("로컬 다듬기 결과가 규칙을 통과하지 못해 원문을 유지했습니다.")
        return {
            "comment": text,
            "provider": "local",
            "validation": before.as_dict(),
            "before": before.as_dict(),
            "notes": notes,
            "changed": False,
        }
    return {
        "comment": refined,
        "provider": "local",
        "validation": result.as_dict(),
        "before": before.as_dict(),
        "notes": notes,
        "changed": refined != text,
    }
