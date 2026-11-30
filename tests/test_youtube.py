"""유튜브 파싱·필터 단위 테스트 (네트워크 없이)."""
from __future__ import annotations

from app import youtube
from app.config import load_config


def test_parse_video_url_variants():
    assert youtube.parse_video_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert youtube.parse_video_url("https://youtu.be/dQw4w9WgXcQ?t=30") == "dQw4w9WgXcQ"
    assert youtube.parse_video_url("https://www.youtube.com/shorts/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert youtube.parse_video_url("https://www.youtube.com/embed/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert youtube.parse_video_url("dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert youtube.parse_video_url("https://example.com/abc") is None
    assert youtube.parse_video_url("") is None


def test_parse_views():
    assert youtube.parse_views("조회수 3,217회") == 3217
    assert youtube.parse_views("조회수 1.2만회") == 12000
    assert youtube.parse_views("조회수 3.4천회") == 3400
    assert youtube.parse_views("조회수 1.1억회") == 110000000
    assert youtube.parse_views("조회수 없음") is None


def test_parse_age_hours():
    assert youtube.parse_age_hours("10시간 전") == 10
    assert youtube.parse_age_hours("4일 전") == 96
    assert youtube.parse_age_hours("2주 전") == 336
    assert youtube.parse_age_hours("1개월 전") == 720
    assert youtube.parse_age_hours("30분 전") == 0.5
    assert youtube.parse_age_hours("방금 전") is not None
    assert youtube.parse_age_hours("") is None


def test_fresh_filter_rules():
    cfg = load_config()
    cards = [
        youtube.VideoCard("a", "뜨는 영상", view_count=3200, age_hours=10, views_per_hour=320),
        youtube.VideoCard("b", "너무 큼", view_count=9800, age_hours=3, views_per_hour=3266),
        youtube.VideoCard("c", "너무 작음", view_count=900, age_hours=2, views_per_hour=450),
        youtube.VideoCard("d", "느림", view_count=4000, age_hours=60, views_per_hour=66),
        youtube.VideoCard("e", "오래됨", view_count=3000, age_hours=200, views_per_hour=15),
        youtube.VideoCard("f", "딱 걸침", view_count=1500, age_hours=9, views_per_hour=166),
    ]
    picked = {c.video_id for c in youtube.fresh_filter(cards, cfg)}
    assert picked == {"a", "f"}


def test_refine_card_updates_estimates():
    card = youtube.VideoCard("x", "t", view_count=3217, age_hours=11, views_per_hour=292, estimated=True)
    ctx = youtube.VideoContext(
        video_id="x",
        title="t",
        view_count=5000,
        published_at="2026-11-30T12:00:00+00:00",
    )
    refined = youtube.refine_card(card, ctx)
    assert refined.view_count == 5000
    assert refined.estimated is False
    assert refined.views_per_hour is not None


def test_extract_initial_data_from_html():
    html = '<script>var ytInitialData = {"contents": {"a": 1}};</script>'
    data = youtube._extract_initial_data(html)
    assert data == {"contents": {"a": 1}}


def test_parse_vtt(tmp_path):
    vtt = tmp_path / "a.ko.vtt"
    vtt.write_text(
        "WEBVTT\nKind: captions\nLanguage: ko\n\n"
        "00:00:00.000 --> 00:00:02.000\n<c>안녕하세요</c>\n\n"
        "00:00:02.000 --> 00:00:04.000\n<c>안녕하세요</c>\n\n"
        "00:00:04.000 --> 00:00:06.000\n30대 연애 얘기입니다\n",
        encoding="utf-8",
    )
    lines = youtube._parse_vtt(vtt)
    assert lines == ["안녕하세요", "30대 연애 얘기입니다"]
