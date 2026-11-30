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


# ── [창 열기(로그인)] ─────────────────────────────────────
class Recorder:
    """subprocess.Popen 대신 명령만 기록한다."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], Path]] = []
        self.pid = 4242

    def __call__(self, cmd: list[str], cwd: Path) -> "Recorder":
        self.calls.append((list(cmd), Path(cwd)))
        return self


def test_chrome_executable_from_config(cfg, tmp_path):
    fake = tmp_path / "chrome.exe"
    fake.write_bytes(b"")
    cfg.set("profiles.chrome_path", str(fake))
    assert profiles.chrome_executable(cfg) == fake


def test_chrome_executable_none_when_not_found(cfg, monkeypatch, tmp_path):
    cfg.set("profiles.chrome_path", "")
    monkeypatch.setattr(profiles.platform, "system", lambda: "Windows")
    for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        monkeypatch.setenv(key, str(tmp_path / key))
    assert profiles.chrome_executable(cfg) is None


def test_open_command_has_no_automation_flags(cfg, tmp_path):
    exe = tmp_path / "chrome.exe"
    wdir = tmp_path / "profiles" / "유튜브1"
    cmd = profiles.open_command(exe, wdir, profiles.LOGIN_URL)
    joined = " ".join(cmd)
    assert cmd[0] == str(exe)
    assert f"--user-data-dir={wdir}" in cmd
    assert "--profile-directory=Default" in cmd
    assert cmd[-1] == "https://www.youtube.com"
    # 자동화 플래그가 붙으면 구글 로그인이 차단된다
    assert "--enable-automation" not in joined
    assert "remote-debugging" not in joined


def test_open_login_window_creates_folder_and_spawns(cfg, tmp_path):
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    cfg.set("profiles.chrome_path", str(exe))
    recorder = Recorder()

    result = profiles.open_login_window(cfg, "유튜브1", launcher=recorder)

    assert result["ok"] is True, result
    assert len(recorder.calls) == 1
    cmd, cwd = recorder.calls[0]
    wdir = Path(cfg.path_of("profiles")) / "유튜브1"
    assert cwd == wdir
    assert cmd[0] == str(exe)
    assert f"--user-data-dir={wdir}" in cmd
    assert cmd[-1] == "https://www.youtube.com"
    assert result["pid"] == 4242
    # 폴더는 바로 만들어지되, 아직 '사용 가능'은 아니다(로그인 전)
    assert (wdir / "Default").exists()
    status = profiles.profile_status(cfg, "유튜브1")
    assert status.ready is False
    assert "창 열기" in status.message
    assert "로그인" in result["message"]


def test_open_login_window_after_login_marks_ready(cfg, tmp_path, monkeypatch):
    """창에서 로그인한 뒤(크롬이 쿠키를 쓴 뒤)에는 상태가 '로그인됨'으로 바뀐다."""
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    cfg.set("profiles.chrome_path", str(exe))
    recorder = Recorder()
    profiles.open_login_window(cfg, "유튜브1", launcher=recorder)

    pdir = Path(cfg.path_of("profiles")) / "유튜브1" / "Default"
    (pdir / "Preferences").write_text("{}", encoding="utf-8")
    (pdir / "Network").mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(pdir / "Network" / "Cookies")
    conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT)")
    conn.execute("INSERT INTO cookies VALUES ('.youtube.com', 'LOGIN_INFO')")
    conn.execute("INSERT INTO cookies VALUES ('.google.com', 'SID')")
    conn.commit()
    conn.close()

    status = profiles.profile_status(cfg, "유튜브1")
    assert status.ready is True
    assert status.logged_in is True
    assert profiles.assert_ready(cfg, "유튜브1")[0] is True


def test_open_login_window_without_chrome(cfg, monkeypatch, tmp_path):
    cfg.set("profiles.chrome_path", "")
    monkeypatch.setattr(profiles, "chrome_executable", lambda cfg=None: None)
    recorder = Recorder()
    result = profiles.open_login_window(cfg, "유튜브1", launcher=recorder)
    assert result["ok"] is False
    assert "크롬 실행 파일" in result["message"]
    assert recorder.calls == []


def test_open_login_window_unknown_profile(cfg, tmp_path):
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    cfg.set("profiles.chrome_path", str(exe))
    recorder = Recorder()
    result = profiles.open_login_window(cfg, "없는프로필", launcher=recorder)
    assert result["ok"] is False
    assert "설정" in result["message"]
    assert recorder.calls == []


def test_open_login_window_reports_spawn_error(cfg, tmp_path):
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    cfg.set("profiles.chrome_path", str(exe))

    def boom(cmd, cwd):
        raise OSError("cannot execute")

    result = profiles.open_login_window(cfg, "유튜브1", launcher=boom)
    assert result["ok"] is False
    assert "열지 못했습니다" in result["message"]


def test_assert_ready_blocks_when_logged_out(cfg):
    """폴더는 있지만 유튜브 로그인 쿠키가 없으면 게시 전에 막고 '창 열기'로 안내한다."""
    profiles.sync_profile(cfg, "유튜브1")
    pdir = Path(cfg.path_of("profiles")) / "유튜브1" / "Default"
    conn = sqlite3.connect(pdir / "Network" / "Cookies")
    conn.execute("DELETE FROM cookies")
    conn.commit()
    conn.close()

    ok, message = profiles.assert_ready(cfg, "유튜브1")
    assert ok is False
    assert "로그인" in message
