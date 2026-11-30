"""저장소(중복 방지·일일 상한·기록) 테스트."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.db import Store, utc_now_iso


def make_store(tmp_path):
    return Store(tmp_path / "test.db")


def test_attempt_lifecycle(tmp_path):
    store = make_store(tmp_path)
    attempt = store.create_attempt("vid1", "영상 제목", "유튜브1", "댓글 본문")
    assert store.has_success("vid1") is False
    store.finish_attempt(attempt, True, comment_url="https://youtu.be/x", screenshot="shots/a.png")
    assert store.has_success("vid1") is True
    rows = store.history()
    assert rows[0]["status"] == "success"
    assert rows[0]["comment_url"] == "https://youtu.be/x"
    assert rows[0]["created_at_kst"]


def test_failed_attempt_is_not_success(tmp_path):
    store = make_store(tmp_path)
    attempt = store.create_attempt("vid2", "t", "유튜브2", "본문")
    store.finish_attempt(attempt, False, reason="로그인 안 됨")
    assert store.has_success("vid2") is False
    assert store.success_count_today() == 0
    assert store.history()[0]["status"] == "failed"


def test_daily_count_uses_kst_day(tmp_path):
    store = make_store(tmp_path)
    attempt = store.create_attempt("vid3", "t", "유튜브1", "본문")
    store.finish_attempt(attempt, True)
    # 어제(KST)로 posted_at 을 되돌려 놓으면 오늘 카운트에서 빠져야 한다
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
    with store.connect() as conn:
        conn.execute("UPDATE comments SET posted_at=? WHERE id=?", (yesterday, attempt))
    assert store.success_count_today() == 0
    assert store.success_count_on(datetime.now(timezone.utc).date().isoformat()) in (0, 1)


def test_rotation_index_cycles(tmp_path):
    store = make_store(tmp_path)
    assert [store.next_rotation_index(3) for _ in range(4)] == [0, 1, 2, 0]


def test_recent_texts_include_pending(tmp_path):
    store = make_store(tmp_path)
    store.create_attempt("v", "t", "유튜브1", "첫 번째 문장")
    store.create_attempt("v2", "t", "유튜브2", "두 번째 문장")
    texts = store.recent_texts()
    assert "첫 번째 문장" in texts and "두 번째 문장" in texts


def test_video_cache_roundtrip(tmp_path):
    store = make_store(tmp_path)
    store.put_video("vid", {"video_id": "vid", "title": "t"})
    cached = store.get_video("vid")
    assert cached and cached["title"] == "t"
    assert store.get_video("vid", max_age_seconds=-1) is None


def test_settings_roundtrip(tmp_path):
    store = make_store(tmp_path)
    store.set_setting("daily_max_comments", 7)
    assert store.get_setting("daily_max_comments") == 7
    store.set_setting("daily_max_comments", 9)
    assert store.get_setting("daily_max_comments") == 9


def test_utc_now_iso_format():
    value = utc_now_iso()
    assert datetime.fromisoformat(value).tzinfo is not None


def test_parallel_requests_reserve_one_slot(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    store = make_store(tmp_path)
    with ThreadPoolExecutor(max_workers=6) as pool:
        attempts = list(pool.map(lambda i: store.reserve_attempt(str(i), "제목", "유튜브1", "본문", 1), range(6)))
    assert sum(decision.ok for decision, _ in attempts) == 1
    assert len(store.history()) == 1
    row = store.history()[0]
    store.finish_attempt(row["id"], False, unconfirmed=True)
    assert store.posting_decision(row["video_id"], 10).code == "duplicate_video"
    assert store.posting_decision("other", 1).code == "daily_limit"
