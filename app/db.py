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
            "SELECT COUNT(*) FROM comments WHERE status IN ('pending','success','unconfirmed') "
            "AND COALESCE(posted_at,created_at) >= ? AND COALESCE(posted_at,created_at) < ?", bounds,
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

    def recent_texts(self, limit: int = 40) -> list[str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT text FROM comments WHERE status IN ('success','pending')"
                " ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [r["text"] for r in rows]

    def history(self, limit: int = 60) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, video_id, video_title, profile, text, status, reason, screenshot,"
                " comment_url, created_at, posted_at FROM comments ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["created_at_kst"] = to_kst(row["created_at"]).strftime("%m-%d %H:%M:%S")
            item["posted_at_kst"] = (
                to_kst(row["posted_at"]).strftime("%m-%d %H:%M:%S") if row["posted_at"] else ""
            )
            item["url"] = f"https://www.youtube.com/watch?v={row['video_id']}"
            out.append(item)
        return out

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
