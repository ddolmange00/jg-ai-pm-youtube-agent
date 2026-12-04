"""SQLite 저장소: 실행 기록, 중복/일일 상한 판정, 영상 캐시, 런타임 설정."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from . import rules
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _kst() -> tzinfo:
    """한국 표준시.

    Windows 파이썬에는 tzdata 가 기본 포함되지 않아 ZoneInfo("Asia/Seoul") 가
    ZoneInfoNotFoundError 로 죽는다. 한국 표준시는 연중 UTC+9 고정이라
    timezone(timedelta(hours=9)) 와 완전히 동일하므로 그쪽으로 폴백한다.
    """
    try:
        return ZoneInfo("Asia/Seoul")
    except ZoneInfoNotFoundError:  # tzdata 미설치 (주로 Windows)
        return timezone(timedelta(hours=9))


KST = _kst()

SCHEMA = """
CREATE TABLE IF NOT EXISTS comments (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id     TEXT NOT NULL,
    video_title  TEXT NOT NULL DEFAULT '',
    profile      TEXT NOT NULL DEFAULT '',
    text         TEXT NOT NULL,
    status       TEXT NOT NULL,              -- pending | success | failed
    reason       TEXT NOT NULL DEFAULT '',
    screenshot   TEXT NOT NULL DEFAULT '',
    comment_url  TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,              -- UTC ISO8601
    posted_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_comments_video ON comments(video_id, status);
CREATE INDEX IF NOT EXISTS idx_comments_created ON comments(created_at);

CREATE TABLE IF NOT EXISTS videos (
    video_id   TEXT PRIMARY KEY,
    payload    TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def to_kst(iso_utc: str) -> datetime:
    dt = datetime.fromisoformat(iso_utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KST)


class Store:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.init_db()

    # ── 기본 ─────────────────────────────────────────────
    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=8000")
        return conn

    def init_db(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA)

    # ── 기록 ─────────────────────────────────────────────
    def create_attempt(self, video_id: str, video_title: str, profile: str, text: str) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO comments (video_id, video_title, profile, text, status, created_at)"
                " VALUES (?, ?, ?, ?, 'pending', ?)",
                (video_id, video_title, profile, text, utc_now_iso()),
            )
            return int(cur.lastrowid)

    def posting_decision(self, video_id: str, daily_max: int):
        with self.connect() as conn:
            return self._availability(conn, video_id, daily_max)

    @staticmethod
    def _availability(conn, video_id, daily_max):
        duplicate = conn.execute(
            "SELECT 1 FROM comments WHERE video_id=? AND status IN ('pending','success','unconfirmed') LIMIT 1",
            (video_id,),
        ).fetchone()
        start = datetime.now(KST).replace(hour=0, minute=0, second=0, microsecond=0)
        bounds = tuple(dt.astimezone(timezone.utc).isoformat(timespec="seconds")
                       for dt in (start, start + timedelta(days=1)))
        used = conn.execute(
            "SELECT COUNT(*) FROM comments WHERE status='pending' OR (status IN ('success','unconfirmed') "
            "AND COALESCE(posted_at,created_at) >= ? AND COALESCE(posted_at,created_at) < ?)", bounds,
        ).fetchone()[0]
        return rules.evaluate_posting(video_id=video_id, already_posted=bool(duplicate),
                                      today_count=used, daily_max=daily_max)

    def reserve_attempt(self, video_id, video_title, profile, text, daily_max):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            decision = self._availability(conn, video_id, daily_max)
            if not decision.ok:
                return decision, None
            row = conn.execute("INSERT INTO comments(video_id,video_title,profile,text,status,created_at) "
                               "VALUES (?,?,?,?,'pending',?)", (video_id, video_title, profile, text, utc_now_iso()))
            return decision, row.lastrowid

    def finish_attempt(
        self,
        attempt_id: int,
        ok: bool,
        *,
        unconfirmed: bool = False,
        reason: str = "",
        screenshot: str = "",
        comment_url: str = "",
        profile: str | None = None,
    ) -> None:
        with self.connect() as conn:
            if ok or unconfirmed:
                conn.execute(
                    "UPDATE comments SET status=?, reason=?, screenshot=?, comment_url=?,"
                    " posted_at=?, profile=COALESCE(?, profile) WHERE id=?",
                    ("unconfirmed" if unconfirmed else "success", reason, screenshot, comment_url, utc_now_iso(), profile, attempt_id),
                )
            else:
                conn.execute(
                    "UPDATE comments SET status='failed', reason=?, screenshot=?,"
                    " profile=COALESCE(?, profile) WHERE id=?",
                    (reason, screenshot, profile, attempt_id),
                )

    def has_success(self, video_id: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM comments WHERE video_id=? AND status='success' LIMIT 1", (video_id,)
            ).fetchone()
        return row is not None

    def videos_with_comments(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT video_id, video_title, text, status, created_at, comment_url FROM comments"
                " ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def success_count_today(self, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        day = now.astimezone(KST).date().isoformat()
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT posted_at FROM comments WHERE status='success' AND posted_at IS NOT NULL"
            ).fetchall()
        return sum(1 for r in rows if to_kst(r["posted_at"]).date().isoformat() == day)

    def success_count_on(self, day_iso: str) -> int:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT posted_at FROM comments WHERE status='success' AND posted_at IS NOT NULL"
            ).fetchall()
        return sum(1 for r in rows if to_kst(r["posted_at"]).date().isoformat() == day_iso)

    def recent_texts(self, limit: int = 40, profile: str = "") -> list[str]:
        with self.connect() as conn:
            if profile:
                rows = conn.execute(
                    "SELECT text FROM comments WHERE status IN ('success','pending','unconfirmed') AND profile=?"
                    " ORDER BY id DESC LIMIT ?",
                    (profile, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT text FROM comments WHERE status IN ('success','pending','unconfirmed')"
                    " ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [r["text"] for r in rows]

    def _all_history_rows(self, limit: int = 2000) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute(
                "SELECT id, video_id, video_title, profile, text, status, reason, screenshot,"
                " comment_url, created_at, posted_at FROM comments ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()

    @staticmethod
    def _history_item(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["created_at_kst"] = to_kst(row["created_at"]).strftime("%m-%d %H:%M:%S")
        item["posted_at_kst"] = (
            to_kst(row["posted_at"]).strftime("%m-%d %H:%M:%S") if row["posted_at"] else ""
        )
        item["created_date"] = to_kst(row["created_at"]).date().isoformat()
        item["posted_date"] = to_kst(row["posted_at"]).date().isoformat() if row["posted_at"] else ""
        item["url"] = f"https://www.youtube.com/watch?v={row['video_id']}"
        return item

    def history(
        self,
        limit: int = 60,
        *,
        offset: int = 0,
        status: str = "",
        profile: str = "",
        days: int = 0,
        q: str = "",
    ) -> list[dict[str, Any]]:
        """실행 기록. 필터는 로컬 규모(수천 건)에서 파이썬으로 처리해 시간대 계산을 단순하게 둔다."""
        rows = self._all_history_rows(limit=5000)
        items = [self._history_item(row) for row in rows]
        if status:
            items = [item for item in items if item["status"] == status]
        if profile:
            items = [item for item in items if item["profile"] == profile]
        if days and days > 0:
            # '오늘'=1일 은 오늘 하루만, '7일' 은 오늘 포함 7일. (집계와 같은 기준)
            cutoff = datetime.now(timezone.utc) - timedelta(days=days - 1)
            cutoff_date = cutoff.astimezone(KST).date().isoformat()
            items = [
                item
                for item in items
                if (item["posted_date"] or item["created_date"]) >= cutoff_date
            ]
        if q:
            needle = q.strip().lower()
            items = [
                item
                for item in items
                if needle in (item["video_title"] or "").lower()
                or needle in (item["text"] or "").lower()
                or needle in (item["video_id"] or "").lower()
            ]
        offset = max(0, int(offset or 0))
        return items[offset : offset + max(1, int(limit))]

    def history_stats(self, days: int = 7) -> dict[str, Any]:
        """대시보드 상단·기록 탭에 쓰는 집계. 오늘/최근 N일/프로필별 성과."""
        now = datetime.now(timezone.utc)
        today = now.astimezone(KST).date()
        cutoff = (now - timedelta(days=max(1, days) - 1)).astimezone(KST).date()
        rows = self._all_history_rows(limit=5000)
        items = [self._history_item(row) for row in rows]

        def day_of(item: dict[str, Any]) -> str:
            return item["posted_date"] or item["created_date"]

        success = [item for item in items if item["status"] == "success"]
        failed = [item for item in items if item["status"] == "failed"]
        pending = [item for item in items if item["status"] == "pending"]
        today_success = [item for item in success if day_of(item) == today.isoformat()]
        recent = [item for item in items if day_of(item) >= cutoff.isoformat()]
        recent_success = [item for item in recent if item["status"] == "success"]

        by_day: list[dict[str, Any]] = []
        for index in range(max(1, days) - 1, -1, -1):
            day = (now - timedelta(days=index)).astimezone(KST).date()
            day_items = [item for item in items if day_of(item) == day.isoformat()]
            by_day.append(
                {
                    "date": day.isoformat(),
                    "label": f"{day.month}/{day.day}",
                    "success": sum(1 for item in day_items if item["status"] == "success"),
                    "failed": sum(1 for item in day_items if item["status"] == "failed"),
                    "total": len(day_items),
                }
            )

        by_profile: dict[str, dict[str, Any]] = {}
        for item in items:
            name = item["profile"] or "미지정"
            bucket = by_profile.setdefault(
                name, {"name": name, "total": 0, "success": 0, "failed": 0, "today": 0, "last_at": ""}
            )
            bucket["total"] += 1
            if item["status"] == "success":
                bucket["success"] += 1
                if day_of(item) == today.isoformat():
                    bucket["today"] += 1
            elif item["status"] == "failed":
                bucket["failed"] += 1
            if not bucket["last_at"] or item["created_at"] > bucket["last_at"]:
                bucket["last_at"] = item["created_at"]

        attempted = len(success) + len(failed)
        return {
            "days": max(1, days),
            "total": len(items),
            "success": len(success),
            "failed": len(failed),
            "pending": len(pending),
            "unconfirmed": sum(item["status"] == "unconfirmed" for item in items),
            "today": len(today_success),
            "recent_total": len(recent),
            "recent_success": len(recent_success),
            "success_rate": round(len(success) / attempted * 100) if attempted else 0,
            "by_day": by_day,
            "by_profile": sorted(by_profile.values(), key=lambda p: -p["total"]),
            "avg_chars": round(sum(len(item["text"] or "") for item in success) / len(success)) if success else 0,
        }

    # ── 영상 캐시 ────────────────────────────────────────
    def put_video(self, video_id: str, payload: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO videos (video_id, payload, fetched_at) VALUES (?, ?, ?)"
                " ON CONFLICT(video_id) DO UPDATE SET payload=excluded.payload,"
                " fetched_at=excluded.fetched_at",
                (video_id, json.dumps(payload, ensure_ascii=False), utc_now_iso()),
            )

    def get_video(self, video_id: str, max_age_seconds: int = 6 * 3600) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT payload, fetched_at FROM videos WHERE video_id=?", (video_id,)).fetchone()
        if not row:
            return None
        age = (datetime.now(timezone.utc) - to_kst(row["fetched_at"]).astimezone(timezone.utc)).total_seconds()
        if age > max_age_seconds:
            return None
        try:
            return json.loads(row["payload"])
        except json.JSONDecodeError:
            return None

    # ── 설정 ─────────────────────────────────────────────
    def get_setting(self, key: str, default: Any = None) -> Any:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return row["value"]

    def set_setting(self, key: str, value: Any) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    def next_rotation_index(self, size: int) -> int:
        if size <= 0:
            return 0
        with self._lock:
            current = int(self.get_setting("rotation_index", 0) or 0)
            self.set_setting("rotation_index", (current + 1) % size)
            return current % size
