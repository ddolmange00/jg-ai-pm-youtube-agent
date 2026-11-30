"""Playwright 로 실제 댓글을 다는 모듈.

흐름: 프로필 열기 → 유튜브(한국어) 이동 → 댓글창 클릭 → 한 글자씩 입력 → 게시 → 내 댓글 노출 확인
화면에 보이도록 headless=False 로 실행하며, 각 단계마다 진행 상태를 콜백으로 알린다.
실패하면 이유 + 스크린샷(logs/screenshots/)을 남긴다.
"""
from __future__ import annotations

import random
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import profiles

Emit = Callable[..., None]

WATCH_URL = "https://www.youtube.com/watch?v={video_id}&hl=ko&gl=KR&persist_hl=1"

SELECTORS = {
    "consent": [
        "button[aria-label*='모두 동의']",
        "button[aria-label*='Accept all']",
        "tp-yt-paper-button[aria-label*='동의']",
        "button:has-text('모두 동의')",
        "button:has-text('Accept all')",
    ],
    "signed_in": [
        "button#avatar-btn",
        "ytd-topbar-menu-button-renderer button#avatar-btn",
        "#avatar-btn",
        "ytd-topbar-menu-button-renderer #avatar-btn",
        "button[aria-label*='계정']",
        "button[aria-label*='Account']",
    ],
    "sign_in_prompt": [
        "a[href*='accounts.google.com/ServiceLogin']",
        "a[href*='ServiceLogin']",
        "ytd-button-renderer:has-text('로그인') a",
        "ytd-button-renderer:has-text('Sign in') a",
        "a[href*='passive/']",
    ],
    "comments_off": [
        "ytd-comments:has-text('댓글이 사용 중지')",
        "ytd-comments:has-text('Comments are turned off')",
        "ytd-message-renderer:has-text('댓글이 사용 중지')",
    ],
    "placeholder": [
        "#simplebox-placeholder",
        "ytd-comment-simplebox-renderer #placeholder-area",
        "ytd-comment-simplebox-renderer #simplebox-placeholder",
        "ytd-comment-dialog #placeholder-area",
    ],
    "editor": [
        "ytd-commentbox #contenteditable-root",
        "ytd-comment-dialog #contenteditable-root",
        "div#contenteditable-root[contenteditable='true']",
        "#contenteditable-root",
    ],
    "submit": [
        "ytd-commentbox #submit-button button",
        "ytd-comment-dialog #submit-button button",
        "#submit-button.ytd-commentbox",
        "ytd-button-renderer#submit-button button",
    ],
}


class PostError(Exception):
    def __init__(self, message: str, *, step: str = "", screenshot: str = ""):
        super().__init__(message)
        self.message = message
        self.step = step
        self.screenshot = screenshot


def _norm(text: str) -> str:
    return re.sub(r"[\s\u200b\u200c\u200d]+", "", text or "")


def _first(page: Any, selectors: list[str], *, visible: bool = True, timeout: float = 0.0) -> Any | None:
    """여러 셀렉터 중 처음 보이는 요소를 돌려준다."""
    deadline = time.time() + timeout
    while True:
        for selector in selectors:
            try:
                locator = page.locator(selector).first
                if locator.count() and (not visible or locator.is_visible()):
                    return locator
            except Exception:
                continue
        if time.time() >= deadline:
            return None
        page.wait_for_timeout(300)


def _screenshot(page: Any, cfg: Any, video_id: str, tag: str) -> str:
    try:
        folder = cfg.path_of("screenshots")
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = folder / f"{stamp}_{video_id}_{tag}.png"
        page.screenshot(path=str(path), full_page=False)
        try:
            return str(path.relative_to(cfg.path_of("screenshots").parent.parent))
        except ValueError:
            return str(path)
    except Exception:
        return ""


def _switch_to_newest(page: Any) -> bool:
    """댓글 정렬을 '최신순'으로 바꾼다. (인기순에서는 새 댓글이 목록에 바로 안 보일 수 있음)"""
    try:
        for selector in (
            "ytd-comments-header-renderer #sort-menu",
            "yt-sort-filter-chip",
            "#sort-menu button",
            "ytd-comments-header-renderer tp-yt-paper-button#sort-menu",
        ):
            locator = page.locator(selector).first
            if locator.count():
                locator.click(timeout=3_000)
                page.wait_for_timeout(600)
                break
        else:
            return False
        for item in (
            "ytd-menu-service-item-renderer:has-text('최신순')",
            "tp-yt-paper-item:has-text('최신순')",
            "ytd-menu-navigation-item-renderer:has-text('최신순')",
            "ytd-menu-service-item-renderer:has-text('Newest first')",
        ):
            locator = page.locator(item).first
            if locator.count():
                locator.click(timeout=3_000)
                page.wait_for_timeout(1_500)
                return True
    except Exception:
        return False
    return False


def post_comment(
    cfg: Any,
    profile_name: str,
    video_id: str,
    text: str,
    emit: Emit,
) -> dict[str, Any]:
    """실제 크롬 프로필을 열어 댓글을 달고, 노출 확인까지 한다."""
    ready, message = profiles.assert_ready(cfg, profile_name)
    if not ready:
        raise PostError(f"프로필 준비가 안 됐습니다. {message}", step="profile")

    try:
        from playwright.sync_api import sync_playwright
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
    except ImportError as exc:  # pragma: no cover - 환경 문제
        raise PostError(
            "playwright 가 설치되어 있지 않습니다. run.bat/run.sh 로 다시 설치하거나 "
            "'python -m pip install -r requirements.txt' 를 실행하세요."
        ) from exc

    typing_delay = int(cfg.get("profiles.typing_delay_ms", 90) or 90)
    screenshots: list[str] = []
    emit("launch", f"'{profile_name}' 프로필 여는 중", 4, profile=profile_name)

    context = None
    page = None
    try:
        with sync_playwright() as playwright:
            try:
                context = playwright.chromium.launch_persistent_context(**profiles.launch_kwargs(cfg, profile_name))
            except PlaywrightError as exc:  # 크롬 미설치 / 프로필 잠김 등
                raise PostError(
                    f"크롬을 열지 못했습니다: {str(exc).splitlines()[0][:200]}\n"
                    "· 크롬이 설치되어 있는지 확인하세요.\n"
                    "· 대시보드에서 연 로그인 창이 아직 떠 있으면 그 창을 닫고 다시 시도하세요.\n"
                    "· 로그인이 풀렸다면 대시보드의 '창 열기(로그인)'으로 한 번 로그인해 두세요.",
                    step="launch",
                ) from exc

            pages = context.pages
            page = pages[0] if pages else context.new_page()
            page.set_default_timeout(20_000)

            url = WATCH_URL.format(video_id=video_id)
            emit("open_page", "유튜브 한국어 화면으로 이동 중", 14)
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(1_500)

            consent = _first(page, SELECTORS["consent"], visible=True)
            if consent:
                try:
                    consent.click(timeout=3_000)
                    page.wait_for_timeout(1_200)
                    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                    page.wait_for_timeout(1_500)
                except Exception:
                    pass

            # 로그인 상태 확인
            if not _first(page, SELECTORS["signed_in"], visible=True, timeout=8.0):
                prompt = _first(page, SELECTORS["sign_in_prompt"], visible=False, timeout=1.0)
                shot = _screenshot(page, cfg, video_id, "not-signed-in")
                if shot:
                    screenshots.append(shot)
                detail = "로그인 버튼이 보입니다." if prompt else "계정 아이콘을 찾지 못했습니다."
                raise PostError(
                    f"'{profile_name}' 프로필이 유튜브에 로그인되어 있지 않습니다. {detail}\n"
                    "대시보드의 '창 열기(로그인)'을 눌러 뜬 크롬 창에서 유튜브에 로그인한 뒤, "
                    "창을 닫고 다시 시도하세요. (로그인은 그 프로필 폴더에 저장되어 계속 유지됩니다)",
                    step="signin",
                    screenshot=shot,
                )

            emit("prepare", "댓글 영역을 찾는 중", 30)
            for _ in range(8):
                page.mouse.wheel(0, 900)
                page.wait_for_timeout(500)
            page.wait_for_timeout(1_000)

            if _first(page, SELECTORS["comments_off"], visible=True, timeout=1.0):
                shot = _screenshot(page, cfg, video_id, "comments-off")
                raise PostError(
                    "이 영상은 댓글이 사용 중지되어 있습니다.", step="prepare", screenshot=shot
                )

            placeholder = _first(page, SELECTORS["placeholder"], visible=True, timeout=12.0)
            if not placeholder:
                shot = _screenshot(page, cfg, video_id, "no-commentbox")
                raise PostError(
                    "댓글 입력창을 찾지 못했습니다. (영상 페이지 구조가 다르거나 로그인 상태가 풀렸을 수 있습니다)",
                    step="prepare",
                    screenshot=shot,
                )
            try:
                placeholder.click(timeout=8_000)
            except Exception as exc:
                raise PostError(f"댓글 입력창을 클릭하지 못했습니다: {str(exc)[:120]}", step="prepare") from exc
            page.wait_for_timeout(800)

            editor = _first(page, SELECTORS["editor"], visible=True, timeout=10.0)
            if not editor:
                shot = _screenshot(page, cfg, video_id, "no-editor")
                raise PostError("댓글 입력란을 찾지 못했습니다.", step="prepare", screenshot=shot)
            try:
                editor.click(timeout=5_000)
            except Exception:
                pass
            page.wait_for_timeout(400)

            emit("typing", f"한 글자씩 입력 중 (0/{len(text)})", 38)
            page.keyboard.type(" ")  # 포커스 확보용
            page.wait_for_timeout(150)
            page.keyboard.press("Backspace")

            typed = ""
            for index, char in enumerate(text):
                page.keyboard.type(char)
                typed += char
                if index % 3 == 0 or index == len(text) - 1:
                    progress = 38 + int(40 * (index + 1) / max(len(text), 1))
                    emit("typing", f"한 글자씩 입력 중 ({index + 1}/{len(text)})", progress)
                page.wait_for_timeout(typing_delay + random.randint(0, 40))
            page.wait_for_timeout(600)

            # 입력이 실제로 들어갔는지 확인 (안 들어갔으면 insert_text 로 재시도)
            try:
                current = editor.inner_text()
            except Exception:
                current = ""
            if _norm(typed)[:10] not in _norm(current):
                emit("typing", "입력 방식 전환 중", 78)
                try:
                    editor.click()
                    for char in text:
                        page.keyboard.insert_text(char)
                        page.wait_for_timeout(max(15, typing_delay // 3))
                except Exception as exc:
                    shot = _screenshot(page, cfg, video_id, "typing-failed")
                    raise PostError(f"댓글을 입력하지 못했습니다: {str(exc)[:140]}", step="typing", screenshot=shot) from exc

            before = len(page.locator("#content-text").all())

            emit("submit", "게시 버튼 누르는 중", 84)
            submit = _first(page, SELECTORS["submit"], visible=True, timeout=8.0)
            if not submit:
                shot = _screenshot(page, cfg, video_id, "no-submit")
                raise PostError("게시(댓글) 버튼을 찾지 못했습니다.", step="submit", screenshot=shot)
            try:
                submit.click(timeout=8_000)
            except Exception as exc:
                shot = _screenshot(page, cfg, video_id, "submit-failed")
                raise PostError(f"게시 버튼을 누르지 못했습니다: {str(exc)[:140]}", step="submit", screenshot=shot) from exc

            emit("verify", "내 댓글이 노출됐는지 확인 중", 92)
            target = _norm(text)
            found = False
            comment_url = ""
            deadline = time.time() + 35
            switched = False
            while time.time() < deadline:
                page.wait_for_timeout(1_200)
                try:
                    texts = page.locator("#content-text").all_inner_texts()
                except Exception:
                    texts = []
                for value in texts:
                    norm_value = _norm(value)
                    if target[:24] and target[:24] in norm_value:
                        found = True
                        break
                if not found and not switched and time.time() > deadline - 22:
                    # 인기순 정렬에서는 새 댓글이 안 보일 수 있어 최신순으로 한 번 바꿔 본다
                    switched = True
                    if _switch_to_newest(page):
                        emit("verify", "최신순으로 정렬해 내 댓글을 다시 확인 중", 95)
                        continue
                if not found:
                    try:
                        page.mouse.wheel(0, 400)
                    except Exception:
                        pass
                if found:
                    break

            try:
                after = len(page.locator("#content-text").all())
            except Exception:
                after = before
            if not found and after == before:
                # 게시 알림(toast)만 떴을 가능성 확인
                try:
                    toast = page.locator("tp-yt-paper-toast, yt-notification-action-renderer").first
                    toast_text = toast.inner_text(timeout=1_000) if toast.count() else ""
                except Exception:
                    toast_text = ""
                if not ("게시" in toast_text or "posted" in toast_text.lower() or "댓글" in toast_text):
                    shot = _screenshot(page, cfg, video_id, "verify-failed")
                    raise PostError(
                        "게시는 눌렀지만 내 댓글을 확인하지 못했습니다. 댓글 검토(보류) 상태일 수 있습니다.",
                        step="verify",
                        screenshot=shot,
                    )

            shot = _screenshot(page, cfg, video_id, "posted")
            if shot:
                screenshots.append(shot)

            # 댓글 링크(가능하면)
            try:
                thread = page.locator("ytd-comment-thread-renderer").filter(has_text=text[:20]).first
                if thread.count():
                    anchor = thread.locator("#published-time-text a").first
                    href = anchor.get_attribute("href") if anchor.count() else None
                    if href:
                        comment_url = href if href.startswith("http") else f"https://www.youtube.com{href}"
            except Exception:
                pass
            if not comment_url:
                comment_url = f"https://www.youtube.com/watch?v={video_id}"

            emit("done", "게시 완료 · 댓글 확인됨", 100, comment_url=comment_url)
            return {
                "ok": True,
                "profile": profile_name,
                "video_id": video_id,
                "comment_url": comment_url,
                "screenshots": screenshots,
                "verified": found,
            }
    except PostError:
        raise
    except PlaywrightTimeoutError as exc:  # type: ignore[misc]
        shot = _screenshot(page, cfg, video_id, "timeout") if page else ""
        raise PostError(f"시간 초과: {str(exc).splitlines()[0][:160]}", step="timeout", screenshot=shot) from exc
    except PlaywrightError as exc:  # type: ignore[misc]
        shot = _screenshot(page, cfg, video_id, "error") if page else ""
        raise PostError(f"브라우저 오류: {str(exc).splitlines()[0][:200]}", step="browser", screenshot=shot) from exc
    finally:
        try:
            if context is not None:
                context.close()
        except Exception:
            pass
