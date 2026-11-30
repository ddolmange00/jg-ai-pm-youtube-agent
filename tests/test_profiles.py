"""크롬 프로필 탐색·복사 테스트 (실제 크롬 없이 가짜 크롬 폴더로)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from app import profiles
from app.config import DEFAULTS, Config


def make_fake_chrome(root: Path) -> Path:
    user_data = root / "User Data"
    profile_dir = user_data / "Profile 5"
    (profile_dir / "Network").mkdir(parents=True)
    local_state = {
        "profile": {
            "last_used": "Profile 5",
            "info_cache": {"Profile 5": {"name": "유튜브1"}, "Profile 6": {"name": "Person 1"}},
        }
    }
    (user_data / "Local State").write_text(json.dumps(local_state, ensure_ascii=False), encoding="utf-8")
    db = profile_dir / "Network" / "Cookies"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT)")
    conn.execute("INSERT INTO cookies VALUES ('.youtube.com', 'LOGIN_INFO')")
    conn.execute("INSERT INTO cookies VALUES ('.google.com', 'SID')")
    conn.commit()
    conn.close()
    (profile_dir / "Preferences").write_text("{}", encoding="utf-8")
    (profile_dir / "Cache").mkdir()
    (profile_dir / "Cache" / "big.bin").write_bytes(b"0" * 1024)
    return user_data


@pytest.fixture()
def cfg(tmp_path, monkeypatch):
    user_data = make_fake_chrome(tmp_path)
    monkeypatch.setattr(profiles, "chrome_user_data_dir", lambda: user_data)
    config = Config(
        {
            **DEFAULTS,
            "paths": {**DEFAULTS["paths"], "profiles": str(tmp_path / "profiles")},
            "profiles": {
                **DEFAULTS["profiles"],
                "items": [
                    {"name": "유튜브1", "source_dir": ""},
                    {"name": "유튜브2", "source_dir": ""},
                ],
            },
        }
    )
    return config


def test_read_chrome_profiles(cfg, monkeypatch):
    mapping = profiles.read_chrome_profiles(profiles.chrome_user_data_dir())
    assert mapping["유튜브1"] == "Profile 5"
    assert mapping["Person 1"] == "Profile 6"


def test_find_source_profile(cfg):
    source = profiles.find_source_profile("유튜브1", cfg)
    assert source is not None and source.name == "Profile 5"
    assert profiles.find_source_profile("유튜브3", cfg) is None


def test_status_before_sync(cfg):
    status = profiles.profile_status(cfg, "유튜브1")
    assert status.ready is False
    assert status.logged_in is True
    assert "복사" in status.message
    missing = profiles.profile_status(cfg, "유튜브3")
    assert missing.ready is False
    assert "없습니다" in missing.message


def test_sync_copies_profile(cfg, tmp_path):
    result = profiles.sync_profile(cfg, "유튜브1")
    assert result["ok"] is True, result
    wdir = Path(cfg.path_of("profiles")) / "유튜브1"
    assert (wdir / "Default" / "Preferences").exists()
    assert (wdir / "Default" / "Network" / "Cookies").exists()
    assert (wdir / "Local State").exists()
    # 무거운 캐시는 복사하지 않는다
    assert not (wdir / "Default" / "Cache").exists()
    state = json.loads((wdir / "Local State").read_text(encoding="utf-8"))
    assert state["profile"]["last_used"] == "Default"

    status = profiles.profile_status(cfg, "유튜브1")
    assert status.ready is True
    assert status.logged_in is True


def test_sync_twice_keeps_existing(cfg):
    profiles.sync_profile(cfg, "유튜브1")
    again = profiles.sync_profile(cfg, "유튜브1")
    assert again["ok"] is True
    assert "이미" in again["message"]
    forced = profiles.sync_profile(cfg, "유튜브1", force=True)
    assert forced["ok"] is True


def test_sync_missing_profile(cfg):
    result = profiles.sync_profile(cfg, "유튜브3")
    assert result["ok"] is False
    assert "찾지 못했습니다" in result["message"]


def test_launch_kwargs(cfg):
    kwargs = profiles.launch_kwargs(cfg, "유튜브1")
    assert kwargs["headless"] is False
    assert kwargs["channel"] == "chrome"
    assert kwargs["user_data_dir"].endswith("유튜브1")
    assert "--profile-directory=Default" in kwargs["args"]
    assert kwargs["locale"] == "ko-KR"


def test_assert_ready(cfg):
    ok, message = profiles.assert_ready(cfg, "유튜브1")
    assert ok is False
    profiles.sync_profile(cfg, "유튜브1")
    ok, message = profiles.assert_ready(cfg, "유튜브1")
    assert ok is True
