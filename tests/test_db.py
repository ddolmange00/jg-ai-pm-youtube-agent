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


def test_history_days_filter_counts_today_as_one_day(tmp_path):
    """'오늘'(days=1) 은 오늘 하루만, '7일' 은 오늘 포함 7일."""
    store = make_store(tmp_path)
    now = datetime.now(timezone.utc)

    def seed(video_id: str, days_ago: int) -> None:
        attempt = store.create_attempt(video_id, f"{video_id} 제목", "유튜브1", f"{video_id} 본문")
        store.finish_attempt(attempt, True)
        stamp = (now - timedelta(days=days_ago)).isoformat(timespec="seconds")
        with store.connect() as conn:
            conn.execute("UPDATE comments SET posted_at=? WHERE id=?", (stamp, attempt))

    seed("vid-today", 0)
    seed("vid-yesterday", 1)
    seed("vid-six-days", 6)
    seed("vid-ten-days", 10)

    today_only = [item["video_id"] for item in store.history(days=1)]
    assert today_only == ["vid-today"]

    week = [item["video_id"] for item in store.history(days=7)]
    assert set(week) == {"vid-today", "vid-yesterday", "vid-six-days"}

    assert len(store.history(days=0)) == 4


def test_history_filters_offset_and_search(tmp_path):
    store = make_store(tmp_path)
    for index in range(5):
        attempt = store.create_attempt(f"vid{index}", "영상 제목", "유튜브1", f"본문 {index}")
        store.finish_attempt(attempt, index % 2 == 0, reason="실패")
    assert len(store.history(limit=2)) == 2
    assert store.history(limit=2)[0]["video_id"] == "vid4"
    assert len(store.history(offset=3)) == 2
    assert len(store.history(status="failed")) == 2
    assert len(store.history(q="본문 3")) == 1
    assert store.history(q="없는말") == []


def test_history_stats_shape(tmp_path):
    store = make_store(tmp_path)
    attempt = store.create_attempt("vid-stats", "제목", "유튜브1", "본문")
    store.finish_attempt(attempt, True)
    stats = store.history_stats(7)
    assert stats["days"] == 7
    assert len(stats["by_day"]) == 7
    assert stats["by_day"][-1]["success"] >= 1
    assert stats["success"] >= 1
    assert stats["avg_chars"] >= 1
    assert stats["by_profile"][0]["name"] == "유튜브1"


def test_utc_now_iso_format():
    value = utc_now_iso()
    assert datetime.fromisoformat(value).tzinfo is not None


def test_concurrent_reservations_and_unconfirmed_attempt(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    store = Store(tmp_path / "reservations.db")
    with ThreadPoolExecutor(max_workers=6) as pool:
        requests = list(pool.map(lambda i: store.reserve_attempt(
            str(i % 2), "영상", "유튜브1", "댓글", 1), range(6)))
    assert sum(decision.ok for decision, _ in requests) == 1
    attempt = store.history()[0]
    store.finish_attempt(attempt["id"], False, unconfirmed=True)
    assert store.history(status="unconfirmed")[0]["id"] == attempt["id"]
    assert store.posting_decision(attempt["video_id"], 10).code == "duplicate_video"
    assert store.posting_decision("different", 1).code == "daily_limit"
