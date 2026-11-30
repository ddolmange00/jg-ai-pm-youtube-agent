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

SYSTEM_PROMPT = """당신은 유튜브 연애 상담 영상을 즐겨 보는 20~30대 한국인 시청자입니다.
지금 한 영상 아래에 '내가 직접 쓴' 댓글 하나를 남기려 합니다.

[댓글 규칙 — 반드시 지킬 것]
1. 길이: 공백 포함 40~120자. (39자 이하, 121자 이상은 탈락)
2. 그 영상에만 나올 수 있는 구체적인 장면이나 말을 한 군데 이상 자연스럽게 언급. (인용은 큰따옴표 없이 문장에 녹이기)
3. 다른 영상에 쓴 댓글과 겹치지 않게, 이 영상만의 내용으로 쓸 것.
4. 링크(URL) 금지. 해시태그(#) 금지.
5. '운명원'을 실제로 이용해 본 것처럼 쓰는 후기·평점·할인·쿠폰 언급 금지. (예: "운명원에서 봤는데", "상담 받아봤어요")
6. 마지막은 시청자가 자연스럽게 '운명원'에서 연애 사주를 보고 싶어지도록. 브랜드 이름 '운명원'은 한 번만, 광고 문구처럼 굳지 않게.
7. 이모지는 0~1개. 반말·존댓말은 영상 댓글 분위기에 맞게 자연스럽게.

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


def _call_openai(
    key: str, model: str, user_prompt: str, timeout: int = 45, *, system: str = SYSTEM_PROMPT
) -> tuple[str, str]:
    response = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "temperature": 0.9,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_prompt},
            ],
        },
        timeout=timeout,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"OpenAI 오류 {response.status_code}: {response.text[:160]}")
    data = response.json()
    content = data["choices"][0]["message"]["content"]
    return content, f"openai:{model}"


def _call_gemini(
    key: str, model: str, user_prompt: str, timeout: int = 45, *, system: str = SYSTEM_PROMPT
) -> tuple[str, str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    response = requests.post(
        url,
        params={"key": key},
        headers={"Content-Type": "application/json"},
        json={
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.9, "responseMimeType": "application/json"},
        },
        timeout=timeout,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Gemini 오류 {response.status_code}: {response.text[:160]}")
    data = response.json()
    parts = data["candidates"][0]["content"]["parts"]
    content = "".join(p.get("text", "") for p in parts)
    return content, f"gemini:{model}"


# ── 로컬 생성기 (API 키 없이도 규칙을 지키는 문장) ─────────
TRANSCRIPT_OPENERS = [
    "‘{quote}’ 이 부분에서 멈췄어요.",
    "{quote}… 이 말이 계속 남네요.",
    "영상에서 ‘{quote}’ 나올 때 화면 밖에서 끄덕였습니다.",
    "‘{quote}’ 짚어주신 대목은 저도 겪어봐서 웃프더라고요.",
    "{quote} — 이 장면은 이상하게 오래 기억에 남아요.",
    "‘{quote}’ 이 대사에서 저도 잠깐 멈칫했습니다.",
]
TITLE_OPENERS = [
    "‘{quote}’ 이 주제, 저도 한참 붙들고 있던 거라 그냥 지나칠 수 없었어요.",
    "‘{quote}’ 제목 보고 들어왔는데 하루 종일 생각나는 주제네요.",
    "‘{quote}’ — 이 질문이 요즘 제 상황이라 더 크게 다가왔어요.",
    "‘{quote}’ 이 얘기, 주변에서도 자주 나와서 끝까지 봤습니다.",
]
OPENERS = TRANSCRIPT_OPENERS  # 하위 호환
BODIES = [
    "비슷한 고민을 한참 붙들고 있었는데 남의 문제로 보니까 결이 다르게 느껴지네요.",
    "생각보다 단순한 문제가 아니라서 마음 정리에 시간이 좀 걸릴 것 같아요.",
    "이런 얘기는 친구랑은 잘 안 하게 되는데 영상으로 들으니 덜 답답하네요.",
    "저는 반대로 결정을 빨리 내리는 편이라 이런 경우엔 더 오래 흔들렸어요.",
    "그 장면에서 상대 입장을 한 번 더 생각하게 되더라고요.",
    "말로 꺼내기 전에 혼자 정리하는 시간이 필요한 쪽이라 더 와닿았습니다.",
]
BRAND_LINES = [
    "운명원 연애사주 한번 보러 가봐야겠다는 생각이 들었어요.",
    "이런 고민이면 운명원에서 연애사주 봐볼 만하겠다 싶네요.",
    "운명원 연애사주는 이런 부분을 어떻게 볼지 궁금해지네요.",
    "답이 안 보일 때는 운명원 연애사주도 한번 참고해볼 만하겠어요.",
]

# 반말·친구 말투 계정용 (프로필 페르소나에 '반말'·'친구' 등이 있을 때)
CASUAL_OPENERS = [
    "‘{quote}’ 이 부분 진짜 와닿더라.",
    "{quote}… 이 말 듣고 한참 멈췄어.",
    "영상에서 ‘{quote}’ 나올 때 완전 공감했어.",
    "‘{quote}’ 이거 나만 그런 거 아니지?",
    "‘{quote}’ 이 장면은 진짜 오래 남더라.",
]
CASUAL_BODIES = [
    "나도 비슷한 고민 한참 붙들고 있었는데 남 일로 보니까 좀 다르게 보이네.",
    "이런 얘기 친구랑은 잘 안 하게 되는데 영상으로 들으니까 덜 답답하다.",
    "생각보다 간단한 문제가 아니라서 마음 정리에 시간이 좀 걸릴 것 같아.",
    "그 장면에서 상대 입장을 한 번 더 생각하게 되더라.",
    "말로 꺼내기 전에 혼자 정리하는 편이라 더 와닿았어.",
]
CASUAL_BRAND_LINES = [
    "운명원 연애사주 한번 보러 가봐야겠다 싶어.",
    "이런 고민이면 운명원에서 연애사주 봐볼 만하겠다 싶네.",
    "운명원 연애사주는 이런 걸 어떻게 볼지 궁금해지더라.",
    "답이 안 보일 때는 운명원 연애사주도 한번 참고해볼 만하겠어.",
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
    title = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", title or "")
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
    text = re.sub(r"\s+", " ", text).strip(" .,·•")

    # 자막은 대개 '…요'로 끝나므로 문장 꼬리를 다듬는다
    text = re.sub(r"(이에요|예요|에요|습니다|니다|어요|아요|해요|네요|거든요|는데요|죠|요)[.!?]?$", "", text).strip()
    if len(text) > limit:
        cut = text[:limit]
        cut = cut.rsplit(" ", 1)[0] if " " in cut else cut
        text = cut.strip(" .,")
    return text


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
            text = _one_line(" ".join(parts))
            if not (min_chars <= len(text) <= max_chars):
                continue
            if not best:
                best = text
            result = rules.validate_comment(
                text,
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
    configured = str(cfg.get("ai.provider", "") or "").strip().lower()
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
    notes: list[str] = []

    def validate(text: str) -> rules.ValidationResult:
        return rules.validate_comment(
            text,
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
                        raw, label = _call_openai(key, cfg.get("ai.openai_model", "gpt-4o-mini"), prompt)
                    else:
                        raw, label = _call_gemini(key, cfg.get("ai.gemini_model", "gemini-2.5-flash"), prompt)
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
                    return {
                        "concern": concern,
                        "comment": comment,
                        "provider": used,
                        "persona": persona,
                        "validation": result.as_dict(),
                        "anchors": anchors[:12],
                        "notes": notes,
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

[출력 형식] JSON만 출력:
{"concern": "영상 속 고민 한 줄", "drafts": [{"profile": "계정명", "comment": "댓글"}]}
"""

REFINE_SYSTEM_PROMPT = """당신은 한국인 유튜브 시청자가 쓴 댓글을 '더 사람처럼' 다듬는 편집자입니다.
원문의 구체적인 장면·말과 '운명원' 유도는 유지하면서, AI가 쓴 티만 걷어냅니다.

[다듬기 원칙]
1. 공백 포함 40~120자 유지.
2. '결론적으로', '첫째', '유익한 정보', '도움이 되었습니다' 같은 설명문·정보글 말투 제거.
3. '~습니다'가 반복되면 '~어요'로 풀어 쓰되, 원문의 존댓말/반말은 유지.
4. 문장을 2~3개로 끊고, 자연스러운 감정 표현(ㅋㅋ, ㅠㅠ, …)은 0~1개만.
5. 링크·해시태그·이용 후기 사칭 금지. 브랜드 '운명원'은 한 번만.
6. 원문에 없는 사실이나 후기를 새로 만들지 말 것.

[출력 형식] JSON만 출력:
{"comment": "다듬은 댓글", "note": "무엇을 바꿨는지 한 줄"}
"""


def _variant_validate(ctx: Any, cfg: Any, text: str, history: list[str]) -> rules.ValidationResult:
    brand = cfg.get("comment.brand", "운명원")
    return rules.validate_comment(
        text,
        anchors=ctx.anchors(brand),
        history=history,
        brand=brand,
        min_chars=int(cfg.get("comment.min_chars", 40)),
        max_chars=int(cfg.get("comment.max_chars", 120)),
    )


LEAD_QUOTE_RE = re.compile(r"^[\u2018'\"]([^\u2019'\"]{2,40})[\u2019'\"]")


def _lead_signature(text: str) -> str:
    """문장 앞머리 서명(인용한 구절). 3안이 눈에 띄게 달라 보이게 하는 기준."""
    normalized = rules.normalize(text)
    match = LEAD_QUOTE_RE.match(normalized)
    return match.group(1) if match else normalized[:10]


def _looks_repeated(text: str, existing: list[str]) -> bool:
    """이미 만든 안과 인용구가 같거나 문장이 80% 이상 비슷하면 True."""
    if not existing:
        return False
    if rules.check_unique(text, existing).ok is False:
        return True
    signature = _lead_signature(text)
    return bool(signature) and any(_lead_signature(other) == signature for other in existing)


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
                        key, cfg.get("ai.openai_model", "gpt-4o-mini"), prompt, system=VARIANT_SYSTEM_PROMPT
                    )
                else:
                    raw, used = _call_gemini(
                        key, cfg.get("ai.gemini_model", "gemini-2.5-flash"), prompt, system=VARIANT_SYSTEM_PROMPT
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
                        key, cfg.get("ai.openai_model", "gpt-4o-mini"), prompt, system=PERSONAS_SYSTEM_PROMPT
                    )
                else:
                    raw, used = _call_gemini(
                        key, cfg.get("ai.gemini_model", "gemini-2.5-flash"), prompt, system=PERSONAS_SYSTEM_PROMPT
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
    ("유익한 정보였습니다", "좋은 얘기였어요"),
    ("좋은 정보 감사합니다", "좋은 얘기 감사해요"),
    ("매우 ", ""),
    ("굉장히 ", ""),
    ("정말로 ", "정말 "),
    ("좋습니다", "좋아요"),
    ("있습니다", "있어요"),
    ("없습니다", "없어요"),
    ("합니다", "해요"),
    ("됩니다", "돼요"),
    ("같습니다", "같아요"),
    ("싶습니다", "싶어요"),
    ("입니다", "이에요"),
]
LOCAL_FILLERS = [" 그 부분이 오래 남네요.", " 저도 비슷하게 느꼈어요.", " 요즘 이런 생각 많이 해요."]


def _humanize_local(text: str, ctx: Any, cfg: Any) -> tuple[str, list[str]]:
    """API 키가 없을 때도 'AI 티'만 가볍게 걷어내는 로컬 다듬기."""
    notes: list[str] = []
    refined = rules.normalize(text)
    for old, new in LOCAL_HUMANIZE_REPLACEMENTS:
        if old in refined:
            refined = refined.replace(old, new)
    refined = rules.normalize(refined)
    if refined == rules.normalize(text):
        brand = cfg.get("comment.brand", "운명원")
        max_chars = int(cfg.get("comment.max_chars", 120))
        filler = LOCAL_FILLERS[len(text) % len(LOCAL_FILLERS)]
        if len(refined) + len(filler) <= max_chars and brand in refined:
            refined = refined.rstrip(" .") + "." + filler
            notes.append("문장 끝에 자연스러운 여운을 조금 더했습니다.")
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
    provider_name = pick_provider(cfg, provider)
    notes: list[str] = []
    before = rules.validate_comment(
        text,
        anchors=anchors,
        history=history,
        brand=brand,
        min_chars=int(cfg.get("comment.min_chars", 40)),
        max_chars=int(cfg.get("comment.max_chars", 120)),
    )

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
                            key, cfg.get("ai.openai_model", "gpt-4o-mini"), prompt, system=REFINE_SYSTEM_PROMPT
                        )
                    else:
                        raw, used = _call_gemini(
                            key, cfg.get("ai.gemini_model", "gemini-2.5-flash"), prompt, system=REFINE_SYSTEM_PROMPT
                        )
                except Exception as exc:  # noqa: BLE001
                    notes.append(f"{provider_name} 호출 실패: {str(exc)[:160]}")
                    break
                parsed = _clean_json(raw) or {}
                refined = rules.normalize(str(parsed.get("comment", "")))
                if not refined:
                    continue
                result = rules.validate_comment(
                    refined,
                    anchors=anchors,
                    history=history,
                    brand=brand,
                    min_chars=int(cfg.get("comment.min_chars", 40)),
                    max_chars=int(cfg.get("comment.max_chars", 120)),
                )
                if result.ok:
                    return {
                        "comment": refined,
                        "provider": used,
                        "validation": result.as_dict(),
                        "before": before.as_dict(),
                        "notes": notes + ([str(parsed.get("note", "")).strip()] if parsed.get("note") else []),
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

    refined, local_notes = _humanize_local(text, ctx, cfg)
    notes.extend(local_notes)
    result = rules.validate_comment(
        refined,
        anchors=anchors,
        history=history,
        brand=brand,
        min_chars=int(cfg.get("comment.min_chars", 40)),
        max_chars=int(cfg.get("comment.max_chars", 120)),
    )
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
        "notes": notes + ["AI 키가 없어 문장부호·상투어만 가볍게 다듬었습니다."],
        "changed": refined != text,
    }
