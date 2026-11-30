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


def test_sync_ignores_lock_files(cfg, tmp_path):
    """크롬이 켜져 있어 잠겨 있는 LevelDB LOCK 파일은 복사 대상에서 빠진다."""
    profile_dir = profiles.chrome_user_data_dir() / "Profile 5"
    (profile_dir / "Extension Rules").mkdir(parents=True)
    (profile_dir / "Extension Rules" / "LOCK").write_bytes(b"")
    (profile_dir / "Extension Rules" / "000003.log").write_text("rule", encoding="utf-8")
    (profile_dir / "Local Storage").mkdir()
    (profile_dir / "Local Storage" / "lock").write_bytes(b"")  # 소문자 변형도 무시

    result = profiles.sync_profile(cfg, "유튜브1")
    assert result["ok"] is True, result
    wdir = Path(cfg.path_of("profiles")) / "유튜브1"
    assert (wdir / "Default" / "Extension Rules" / "000003.log").exists()
    assert not (wdir / "Default" / "Extension Rules" / "LOCK").exists()
    assert not (wdir / "Default" / "Local Storage" / "lock").exists()


def _lock_only(monkeypatch, locked_names: set[str]) -> list[str]:
    """지정한 이름의 파일만 Windows 처럼 PermissionError 를 내도록 만든다."""
    real_copy2 = profiles.shutil.copy2
    attempted: list[str] = []

    def fake_copy2(src, dst, **kwargs):
        if Path(src).name in locked_names:
            attempted.append(Path(src).name)
            raise PermissionError(13, "Permission denied", str(src))
        return real_copy2(src, dst, **kwargs)

    monkeypatch.setattr(profiles.shutil, "copy2", fake_copy2)
    return attempted


def test_sync_completes_when_non_critical_file_locked(cfg, monkeypatch):
    """크롬 실행 중 잠긴 잡파일(PermissionError)은 건너뛰고 복사를 완주한다."""
    profile_dir = profiles.chrome_user_data_dir() / "Profile 5"
    (profile_dir / "Extension Rules").mkdir(parents=True)
    (profile_dir / "Extension Rules" / "000005.ldb").write_bytes(b"x")
    _lock_only(monkeypatch, {"000005.ldb"})

    result = profiles.sync_profile(cfg, "유튜브1")
    assert result["ok"] is True, result
    assert "건너뜀" in result["message"]
    wdir = Path(cfg.path_of("profiles")) / "유튜브1"
    assert (wdir / "Default" / "Preferences").exists()
    assert (wdir / "Default" / "Network" / "Cookies").exists()
    assert not (wdir / "Default" / "Extension Rules" / "000005.ldb").exists()
    assert profiles.profile_status(cfg, "유튜브1").ready is True


def test_sync_cookies_locked_asks_to_close_chrome(cfg, monkeypatch, tmp_path):
    """쿠키 DB 자체가 잠겼으면 실패로 돌리고 크롬을 닫으라고 안내한다."""
    attempted = _lock_only(monkeypatch, {"Cookies"})

    result = profiles.sync_profile(cfg, "유튜브1")
    assert attempted == ["Cookies"]
    assert result["ok"] is False
    assert "크롬" in result["message"] and "닫" in result["message"]
    profiles_root = Path(cfg.path_of("profiles"))
    assert not (profiles_root / "유튜브1").exists()
    assert not (profiles_root / "유튜브1.tmp").exists()
