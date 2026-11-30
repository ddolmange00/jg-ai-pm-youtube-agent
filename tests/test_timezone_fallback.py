"""KST 시간대 폴백 테스트.

Windows 파이썬에는 tzdata 가 없어 ZoneInfo("Asia/Seoul") 가
ZoneInfoNotFoundError 로 죽는다. 그 상황을 모의해 UTC+9 폴백이 동작하고,
폴백 값이 Asia/Seoul 과 같은 시각을 내는지 확인한다.
"""
from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone

import pytest
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

import app.db as db


def test_kst_is_fixed_offset_plus9():
    assert db.KST.utcoffset(datetime(2026, 1, 1)) == timedelta(hours=9)
    assert db.KST.utcoffset(datetime(2026, 7, 1)) == timedelta(hours=9)


@pytest.mark.skipif(
    "Asia/Seoul" not in available_timezones(),
    reason="이 환경에 tzdata 가 없어 기준 시간대를 만들 수 없음",
)
def test_fallback_matches_asia_seoul():
    """tzdata 가 사라진 상황을 모의해도 KST 계산 결과가 같아야 한다."""
    seoul = ZoneInfo("Asia/Seoul")

    def boom(_key):
        raise ZoneInfoNotFoundError("No time zone found with key Asia/Seoul")

    original = db.ZoneInfo
    db.ZoneInfo = boom  # type: ignore[assignment]
    try:
        fallback = db._kst()
    finally:
        db.ZoneInfo = original  # type: ignore[assignment]

    assert fallback == timezone(timedelta(hours=9))
    for moment in (
        datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 7, 1, 15, 30, tzinfo=timezone.utc),
        datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc),
    ):
        assert moment.astimezone(fallback) == moment.astimezone(seoul)


def test_module_imports_without_tzdata(monkeypatch):
    """모듈을 새로 임포트하는 경로에서도 tzdata 부재로 죽지 않아야 한다."""
    import zoneinfo

    class MissingZoneInfo:
        def __init__(self, key, *args, **kwargs):
            raise ZoneInfoNotFoundError(f"No time zone found with key {key}")

    monkeypatch.setattr(zoneinfo, "ZoneInfo", MissingZoneInfo)
    reloaded = importlib.reload(db)
    try:
        assert reloaded.KST == timezone(timedelta(hours=9))
        assert reloaded.to_kst("2026-01-01T00:00:00+00:00").hour == 9
    finally:
        monkeypatch.undo()
        importlib.reload(db)
